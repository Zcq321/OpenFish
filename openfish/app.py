import asyncio
import contextlib
import json
import os
import re
from pathlib import Path
import secrets
import time
from typing import Literal

from fastapi import Query, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from . import core, progress, jobs, provider, tools, engine, taskstore, taskapi
from .clockzone import zone
from . import database
from .store import write_audit, claim_event, setting
from .channels import onebot
from .persona import pack, unpack

from .store import (
    PERSONA,
    backup,
    connect,
    digest,
    initialize,
    persona,
    persona_history,
    recall,
    record,
    reject,
    remember,
    restore,
    revise,
    write_persona as write_persona_record,
    settings,
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Chat(Input):
    request_id: str = Field(default="",max_length=128)
    text: str = Field(min_length=1, max_length=32768)
    task: Literal["chat", "reason", "organize"] = "chat"


class ModelOutput(Input):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    model: str = Field(min_length=1, max_length=128)
    tokens: int = Field(ge=0, le=65536)


class Memory(Input):
    kind: Literal["episodic", "semantic", "core", "external"]
    body: str = Field(min_length=1, max_length=8192)
    source: str = Field(default="manual", min_length=1, max_length=200)


class Revision(Input):
    expected: int = Field(ge=1)
    body: str | None = Field(default=None, min_length=1, max_length=8192)
    deleted: bool = False
    rollback: int | None = Field(default=None, ge=1)


class Config(Input):
    timezone: str = Field(default="UTC", min_length=1, max_length=80)
    agent: taskstore.Policy = Field(default_factory=taskstore.Policy)
    day: int = Field(ge=0, le=100000000000)
    month: int = Field(ge=0, le=1000000000000)
    routes: dict[str, list[str]]
    tools: list[str]
    qq_bot: str = Field(pattern="^([0-9]{1,20})?$")
    backup_hours: int = Field(ge=0, le=168)
    quiet_start: int = Field(ge=0, le=23)
    quiet_end: int = Field(ge=0, le=23)


class Binding(Input):
    qq_user: str = Field(pattern="^[0-9]{1,20}$")
    owner: str = Field(pattern="^[a-zA-Z0-9_-]{1,64}$")


class Job(Input):
    body: str = Field(min_length=1, max_length=1000)
    due: int = Field(gt=0, le=253402300799)


class Document(Input):
    body: str = Field(max_length=16000)


def _process_tree_metrics(root_pid):
    parents, rss = {}, {}
    try:
        entries = Path("/proc").iterdir()
        for entry in entries:
            if not entry.name.isdecimal():
                continue
            pid = int(entry.name)
            try:
                stat = (entry / "stat").read_text()
                fields = stat[stat.rfind(")") + 2:].split()
                parents[pid] = int(fields[1])
                for line in (entry / "status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        rss[pid] = int(line.split()[1])
                        break
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        return {}
    children = {}
    for pid, parent in parents.items():
        children.setdefault(parent, []).append(pid)
    pending, members = [root_pid], []
    while pending:
        pid = pending.pop()
        if pid in members:
            continue
        members.append(pid)
        pending.extend(children.get(pid, ()))
    if root_pid not in parents:
        return {}
    core_rss = rss.get(root_pid, 0)
    descendants_rss = sum(rss.get(pid, 0) for pid in members if pid != root_pid)
    return {
        "process_tree_count": len(members),
        "core_rss_kib": core_rss,
        "task_subprocess_rss_kib": descendants_rss,
        "process_tree_rss_kib": core_rss + descendants_rss,
    }


def memstats():
    if os.name == "nt":
        from .winmetrics import memory

        return memory()
    result = {}
    try:
        for line in Path("/proc/self/smaps_rollup").read_text().splitlines():
            if line.startswith(("Rss:", "Pss:")):
                k, v, _ = line.split()
                result[k[:-1].lower() + "_kib"] = int(v)
    except OSError:
        pass
    result.update(_process_tree_metrics(os.getpid()))
    try:
        cgroup = next(line.split(":", 2)[2].strip() for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
        cgroup_dir = (Path("/sys/fs/cgroup") / cgroup.lstrip("/")).resolve()
        cgroup_root = Path("/sys/fs/cgroup").resolve()
        if cgroup_dir == cgroup_root or cgroup_root in cgroup_dir.parents:
            for name in ("memory.current", "memory.max", "cpu.max"):
                try:
                    result[name] = (cgroup_dir / name).read_text().strip()
                except OSError:
                    pass
    except (OSError, StopIteration):
        pass
    return result


class Limits:
    def __init__(self, app, max_active=8):
        self.app, self.max_active, self.active = app, max_active, 0
        self.maintenance = False
        self.count = 0
        self.rejected = 0
        self.total_ms = 0.0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def error(code):
            return await Response(
                status_code=code,
                headers={"Retry-After": "1"} if code in (429, 503) else {},
            )(scope, receive, send)

        if self.maintenance:
            return await error(503)
        # Keep two bounded slots for stopping work when normal requests fill the service.
        control = scope.get("method") == "POST" and re.fullmatch(
            r"/api/(desktop/command|tasks/[a-f0-9]{24}/cancel|proposals/[A-Za-z0-9_-]{24}/decline)",
            scope.get("path", ""),
        )
        if self.active >= self.max_active + (2 if control else 0):
            self.rejected += 1
            return await error(429)
        started = time.perf_counter()
        meter = taskstore.scope.set(secrets.token_hex(12))
        self.active += 1
        scope["openfish_limits"] = self
        try:
            body = bytearray()
            try:
                async with asyncio.timeout(10):
                    while True:
                        msg = await receive()
                        if msg["type"] == "http.disconnect":
                            return
                        body.extend(msg.get("body", b""))
                        if len(body) > 1500000:
                            return await error(413)
                        if not msg.get("more_body", False):
                            break
            except TimeoutError:
                return await error(408)
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            await self.app(scope, replay, send)
        finally:
            self.active -= 1
            self.count += 1
            self.total_ms += (time.perf_counter() - started) * 1000
            taskstore.scope.reset(meter)


def create_app(root=None, *, desktop_mode=None):
    if os.name != "nt" and os.environ.get("OPENFISH_MODE") == "linux-agent" and os.geteuid() == 0:
        raise RuntimeError("Linux Agent mode refuses to run as root; use a dedicated unprivileged service account")
    root = initialize(root or os.environ.get("OPENFISH_STATE", "state"))
    if os.name != "nt" and os.environ.get("OPENFISH_MODE") == "linux-agent":
        from . import linux_tools
        linux_tools.register_all()
        linux_tools.initialize(root)
    if os.environ.get("OPENFISH_MODE")=="companion":
        from .linux_tools import register_companion_reads
        register_companion_reads()
    registry = provider.profiles()
    official = None
    if os.name != "nt" and os.environ.get("OPENFISH_MODE") == "linux-agent":
        from . import qq_official

        credentials = qq_official.config()
        if credentials:
            qq_official.initialize(root)
            official = qq_official.OfficialBot(root, registry, *credentials)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        lock = database.instance_lock(root)
        await asyncio.to_thread(database.open_lane, root)
        await database.call(taskstore.recover, root)
        if os.name != "nt" and os.environ.get("OPENFISH_MODE") == "linux-agent":
            with connect(root) as db:
                db.execute("UPDATE notices SET push_state='uncertain' WHERE push_state='sending'")
                db.execute("UPDATE checkin SET token='',status='interrupted' WHERE token<>''")
        worker = jobs.worker(root, registry, app) if os.name != "nt" and os.environ.get("OPENFISH_MODE") == "linux-agent" else jobs.worker(root)
        job = asyncio.create_task(worker)
        if official:
            qq_official.CLIENTS[root] = official
        gateway_task = asyncio.create_task(official.run()) if official else None
        try:
            yield
        finally:
            if gateway_task:
                gateway_task.cancel()
                await asyncio.gather(gateway_task, return_exceptions=True)
                qq_official.CLIENTS.pop(root, None)
        if os.name != "nt" and os.environ.get("OPENFISH_MODE") == "linux-agent":
            for (task_root, tid), runner in list(engine.LIVE.items()):
                if task_root == root and not runner.done():
                    try:
                        owner = await database.call(taskstore.owner_for_task, root, tid)
                        if owner:
                            await engine.pause(root, owner, tid)
                        else:
                            runner.cancel()
                    except Exception:
                        runner.cancel()
            await asyncio.gather(*[r for (rroot, _), r in list(engine.LIVE.items()) if rroot == root], return_exceptions=True)
        for task in list(app.state.background):
            task.cancel()
        await asyncio.gather(*list(app.state.background), return_exceptions=True)
        job.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await job
        await database.close_lane(root)
        lock.close()

    app = FastAPI(
        title="OpenFish",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.background = set()
    app.add_middleware(
        Limits, max_active=int(os.environ.get("OPENFISH_CONCURRENCY", "8"))
    )

    async def audit_denial(req, status):
        route = req.scope.get("route")
        # Only registered templates reach the audit. Never record caller-controlled
        # path components, submitted fields, Authorization, or provider responses.
        template = getattr(route, "path", "")
        if template.startswith("/api/"):
            await database.call(
                write_audit, root, "request_denied", f"{status} {template}"
            )

    @app.exception_handler(HTTPException)
    async def http_error(req, exc):
        from fastapi.responses import JSONResponse

        await audit_denial(req, exc.status_code)
        headers = dict(exc.headers or {})
        if exc.status_code == 429:
            headers.setdefault("Retry-After", "1")
        return JSONResponse(
            {"detail": exc.detail}, status_code=exc.status_code, headers=headers
        )

    @app.exception_handler(TimeoutError)
    async def timeout(req, exc):
        return Response("Request deadline", status_code=504)

    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def invalid(req, exc):
        await audit_denial(req, 422)
        return Response("Invalid request fields", status_code=422)

    def identity(req: Request):
        token = req.headers.get("authorization", "")
        if not token.startswith("Bearer ") or len(token) > 160:
            reject(401, "Login required")
        with connect(root) as db:
            row = db.execute(
                "SELECT owner,role FROM identities WHERE token=?", (digest(token[7:]),)
            ).fetchone()
        if not row:
            reject(401, "Invalid login")
        return dict(row)

    def chat_user(user=Depends(identity)):
        if user["role"] != "chat":
            reject(403, "Chat login required")
        return user["owner"]

    def admin(user=Depends(identity)):
        if user["role"] != "admin":
            reject(403, "Admin login required")
        return user["owner"]

    @app.get("/api/admin/qq-official")
    def qq_official_status(user=Depends(admin)):
        if not official:
            return {"configured": False, "connected": False, "paired": False}
        return {"configured": True, "connected": official.ready,
                "paired": bool(qq_official.recipient(root, user, official.appid))}

    @app.post("/api/admin/qq-official/pair")
    async def qq_official_pair(response: Response, user=Depends(admin)):
        if not official:
            reject(404, "Official QQ bot not configured")
        response.headers["Cache-Control"] = "no-store"
        return await database.call(qq_official.issue_pairing, root, official.appid, user)

    from . import catalog
    from . import history_api
    history_api.install(app,root,registry,chat_user)
    catalog.install(app,root,registry,admin)

    # Bind an output override to one endpoint and model. Never rewrite the original profile.
    static = {n: p for n, p in registry.items() if n != "mock" and not isinstance(p, catalog.Managed)}
    def endpoint_id(profile):
        return digest(profile.url + "\n" + profile.model)

    with connect(root) as db:
        choices = settings(db).get("model_outputs", {})
    for name, p in static.items():
        entry = choices.get(name, {})
        cap = entry.get("tokens")
        if entry.get("destination") == endpoint_id(p) and type(cap) is int and 1 <= cap <= 65536:
            registry[name] = p.model_copy(update={"output_limit": cap})

    @app.put("/api/admin/output")
    async def output_limit(m: ModelOutput, user=Depends(admin)):
        async with app.state.profile_lock:
            p = static.get(m.name)
            if p is None or m.model != p.model:
                reject(409, "模型已变化，请刷新后重试")
            with connect(root) as db:
                db.execute("BEGIN IMMEDIATE")
                choices = settings(db).get("model_outputs", {})
                if m.tokens:
                    choices[m.name] = {"tokens": m.tokens, "destination": endpoint_id(p)}
                else:
                    choices.pop(m.name, None)
                db.execute("INSERT OR REPLACE INTO settings VALUES('model_outputs',?)", (json.dumps(choices),))
                record(db, "model_output_saved", m.name)
            registry[m.name] = p.model_copy(update={"output_limit": m.tokens or p.output_limit})
            return {"output_limit": registry[m.name].output_limit}


    @app.get("/")
    async def index():
        return FileResponse(
            Path(__file__).with_name("index.html"),
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            },
        )

    @app.get("/ui/{name}")
    async def asset(name: str):
        if name not in ("app.js", "style.css", "models.js", "agent.css", "agent.js"):
            reject(404, "Unknown asset")
        return FileResponse(Path(__file__).with_name(name))

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/api/me")
    async def me(user=Depends(identity)):
        if user == {"owner": "personal", "role": "chat"} and getattr(
            app.state, "desktop", False
        ):
            return user | {"desktop": True}
        return user

    @app.post("/api/chat")
    async def chat(c: Chat, owner=Depends(chat_user), thread: str = Query("main", pattern="^(main|[a-f0-9]{32})$")):
        return await core.chat(root, registry, owner, c.text, c.task, thread=thread,request_id=c.request_id)

    @app.post("/api/chat/live")
    async def chat_live(c: Chat, owner=Depends(chat_user), thread: str = Query("main", pattern="^(main|[a-f0-9]{32})$")):
        return progress.stream(root, owner, lambda: core.chat(
            root, registry, owner, c.text, c.task, thread=thread, request_id=c.request_id))

    @app.get("/api/files/{name}")
    async def download(name: str, user=Depends(identity)):
        """Hand a file the agent produced back to the browser.

        The name is an opaque token from the private outbox, never a path, so
        the endpoint cannot be used to read arbitrary files off the machine.
        """
        from . import attachments

        path = attachments.stored_path(root, name)
        if path is None:
            reject(404, "File not found")
        owner = attachments.owner_of(name)
        if owner and owner != user["owner"] and user["role"] != "admin":
            reject(403, "This file belongs to another account")
        response = FileResponse(
            path,
            filename=attachments.original_name(path.name),
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
        return response

    @app.get("/api/threads")
    def threads(owner=Depends(chat_user)):
        with connect(root) as db:
            items = [dict(row) for row in db.execute(
                """SELECT t.thread,substr(t.body,1,32) AS title FROM turns t JOIN
                (SELECT thread,min(id) AS first,max(id) AS last FROM turns
                WHERE owner=? AND role='user' GROUP BY thread) g ON g.first=t.id
                ORDER BY g.last DESC""", (owner,)
            )]
            names = settings(db)["routes"].get("chat", [])
            label = next((registry[n].model for n in names if n in registry), "未配置模型")
            from . import archive,active,context_window as cw
            if cw.enabled():
                from .commands import get_selection
                selected=core.selected_profile(root,registry,"chat",get_selection(root,owner))
                return {"model":selected.model if selected else label,"items":items,
                        "agent_id":archive.identity(db,owner),"name":active.name(persona(db,owner)["IDENTITY.md"])}
            return {"model": label, "items": items}

    @app.post("/api/stream")
    async def stream(c: Chat, owner=Depends(chat_user)):
        from . import archive, taskstore
        async def events():
            import secrets
            async with archive.serial(root,owner,"web",c.text):
                tid=secrets.token_hex(12)
                token=taskstore.scope.set(tid)
                try:
                    async for chunk in send_stream(tid):
                        yield chunk
                finally:
                    taskstore.scope.reset(token)

        async def send_stream(tid):
            chunks = []
            try:
                from . import context_window as cw
                options = {}
                if cw.enabled():
                    # Legacy clients receive only the reviewed response. Keep all task,
                    # budget, source and deduplication checks identical to /chat/live.
                    result = await core.chat(root, registry, owner, c.text, c.task,
                                             request_id=c.request_id, locked=True)
                    yield json.dumps({"delta": result["reply"]}, ensure_ascii=False) + "\n"
                    yield '{"done":true}\n'
                    return
                else:
                    messages = await asyncio.to_thread(core.context, root, owner, c.text)
                async with contextlib.aclosing(
                    provider.tokens(root, registry, c.task, messages, **options)
                ) as upstream:
                    async for piece in upstream:
                        chunks.append(piece)
                        yield json.dumps({"delta": piece}) + "\n"
                await asyncio.to_thread(
                    core.save_turn, root, owner, c.text, "".join(chunks)
                )
                yield '{"done":true}\n'
            except HTTPException as exc:
                if cw.enabled():
                    await database.call(archive.log,root,owner,"interrupted","".join(chunks),task=tid,state="partial")
                yield (
                    json.dumps({"error": exc.detail, "status": exc.status_code}) + "\n"
                )

        return StreamingResponse(events(), media_type="application/x-ndjson")

    @app.get("/api/memory")
    def memory(q: str = "", owner=Depends(chat_user)):
        with connect(root) as db:
            return recall(db, owner, q[:256], 100)

    @app.post("/api/memory")
    def add(m: Memory, owner=Depends(chat_user)):
        with connect(root) as db:
            return {"id": remember(db, owner, m.kind, m.source, m.body)}

    @app.patch("/api/memory/{mid}")
    def edit(mid: int, m: Revision, owner=Depends(chat_user)):
        with connect(root) as db:
            return {
                "version": revise(
                    db, owner, mid, m.expected, m.body, int(m.deleted), m.rollback,
                    actor="user",
                    agent_managed=os.environ.get("OPENFISH_MODE") in ("linux-agent","companion"),
                )
            }

    @app.get("/api/memory/{mid}/versions")
    def versions(mid: int, owner=Depends(chat_user)):
        with connect(root) as db:
            return [
                dict(r)
                for r in db.execute(
                    """SELECT v.*,i.category,i.importance,i.event_at,i.refs,i.proposal FROM versions v JOIN memories m USING(id) LEFT JOIN memory_info i ON v.id=i.mid AND v.version=i.version WHERE v.id=? AND m.owner=? ORDER BY v.version DESC""",
                    (mid, owner),
                )
            ]

    @app.get("/api/history")
    async def history(owner=Depends(chat_user), thread: str = Query("main", pattern="^(main|[a-f0-9]{32})$")):
        return await asyncio.to_thread(engine.history, root, owner, thread)

    @app.get("/api/persona")
    def read_persona(owner=Depends(chat_user)):
        with connect(root) as db:
            return persona(db, owner)

    @app.put("/api/persona/{name}")
    def write_persona(name: str, m: Document, owner=Depends(chat_user)):
        if name not in PERSONA or len(m.body.encode()) > 16384:
            reject(422, "Invalid Markdown file")
        with connect(root) as db:
            return write_persona_record(db, owner, name, m.body, source="web-ui", actor="user")

    @app.get("/api/persona/{name}/versions")
    def persona_versions(name: str, owner=Depends(chat_user)):
        with connect(root) as db:
            return persona_history(db, owner, name)

    @app.post("/api/persona-import")
    async def imp(req: Request, owner=Depends(chat_user)):
        files = unpack(await req.body())

        def write(root):
            with connect(root) as db:
                return [
                    write_persona_record(db, owner, n, b, source="persona-import", actor="user")
                    for n, b in files.items()
                ]

        await database.call(write, root)
        return {"imported": list(files)}

    @app.get("/api/persona-export")
    def exp(owner=Depends(chat_user)):
        with connect(root) as db:
            return Response(pack(persona(db, owner)), media_type="application/zip")

    @app.get("/api/jobs")
    def list_jobs(owner=Depends(chat_user)):
        with connect(root) as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM jobs WHERE owner=? ORDER BY due DESC LIMIT 100",
                    (owner,),
                )
            ]

    @app.post("/api/jobs")
    def new_job(m: Job, owner=Depends(chat_user)):
        jid = secrets.token_hex(12)
        with connect(root) as db:
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,0)", (jid, owner, m.due, m.body)
            )
        return {"id": jid}

    @app.delete("/api/jobs/{jid}")
    def cancel(jid: str, owner=Depends(chat_user)):
        with connect(root) as db:
            db.execute(
                "DELETE FROM jobs WHERE id=? AND owner=? AND delivered=0", (jid, owner)
            )
        return {"ok": True}

    @app.get("/api/inbox")
    def inbox(owner=Depends(chat_user)):
        with connect(root) as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM notices WHERE owner=? ORDER BY created DESC,rowid DESC LIMIT 100",
                    (owner,),
                )
            ]

    @app.get("/api/proposals")
    def proposals(owner=Depends(chat_user)):
        with connect(root) as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT id,name,args,expires FROM pending WHERE owner=? AND expires>=?",
                    (owner, int(time.time())),
                )
            ]

    @app.post("/api/confirm/{pid}")
    async def confirm(pid: str, req: Request, owner=Depends(chat_user)):
        agent = getattr(app.state, "local_agent", None)
        return await engine.confirm(root, registry, owner, pid, agent.for_request(req) if agent else None)

    @app.get("/api/admin")
    def dashboard(req: Request, user=Depends(admin)):
        lm = req.scope["openfish_limits"]
        with connect(root) as db:
            cfg = settings(db)
            return {
                "settings": {k: v for k, v in cfg.items() if k in Config.model_fields},
                "billing_frozen": cfg.get("billing_frozen", False),
                "profiles": {
                    n: {"model": p.model, "tasks": p.tasks, "cap_micro_usd": p.cap(),
                        "input_limit": p.input_limit, "output_limit": p.output_limit,
                        "configured_output": static[n].output_limit if n in static else None}
                    for n, p in registry.copy().items()
                },
                "allowed_tools": list(tools.SPEC),
                "runtime": memstats()
                | {
                    "requests": lm.count,
                    "active": lm.active,
                    "rejected": lm.rejected,
                    "mean_ms": round(lm.total_ms / max(1, lm.count), 2),
                },
                "freeze_id": cfg.get("freeze_id"),
                "task_counts": dict(
                    db.execute("SELECT status,count(*) FROM agent_task GROUP BY status")
                ),
                "memory_count": db.execute(
                    "SELECT count(*) FROM memories WHERE deleted=0"
                ).fetchone()[0],
                "usage": [
                    dict(r)
                    for r in db.execute(
                        "SELECT day,model,state,count(*) AS calls,sum(cost) AS micro_usd,sum(input) AS input_tokens,sum(output) AS output_tokens FROM ledger GROUP BY day,model,state ORDER BY day DESC LIMIT 100"
                    )
                ],
                "bindings": [dict(r) for r in db.execute("SELECT * FROM bindings")],
                "backups": [
                    p.name
                    for p in sorted((root / "backups").glob("*.sqlite"), reverse=True)
                ],
                "log": [
                    dict(r)
                    for r in db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 40")
                ],
            }

    @app.put("/api/admin/settings")
    async def config(m: Config, user=Depends(admin)):
        async with app.state.profile_lock:
            return await database.call(apply_settings,root,m)

    def apply_settings(root,m):
        zone(m.timezone)
        if set(m.tools) - tools.SPEC.keys() or m.routes.keys() - provider.TASKS:
            reject(422, "Unknown tool or task")
        for task, names in m.routes.items():
            if (
                len(names) > 3
                or len(set(names)) != len(names)
                or any(
                    n not in registry or task not in registry[n].tasks for n in names
                )
            ):
                reject(422, "Invalid route")
        with connect(root) as db:
            db.executemany(
                "UPDATE settings SET v=? WHERE k=?",
                [
                    (json.dumps(v), k)
                    for k, v in m.model_dump(exclude_unset=True).items()
                ],
            )
            record(db, "settings_saved")
        return {"ok": True}

    @app.post("/api/admin/identity")
    def issue(user=Depends(admin)):
        owner, token = secrets.token_hex(8), secrets.token_urlsafe(32)
        with connect(root) as db:
            db.execute(
                "INSERT INTO identities VALUES(?,?,'chat')", (digest(token), owner)
            )
        return {"owner": owner, "chat_token": token}

    @app.post("/api/admin/bind")
    def bind(b: Binding, user=Depends(admin)):
        with connect(root) as db:
            bot = settings(db)["qq_bot"]
            if not bot:
                reject(409, "Set bot ID first")
            if not db.execute(
                "SELECT 1 FROM identities WHERE owner=? AND role='chat'", (b.owner,)
            ).fetchone():
                reject(404, "Unknown chat owner")
            channel = f"qq:{bot}:{b.qq_user}"
            if db.execute(
                "SELECT 1 FROM bindings WHERE channel=?", (channel,)
            ).fetchone():
                reject(409, "Unbind existing channel first")
            db.execute("INSERT INTO bindings VALUES(?,?)", (channel, b.owner))
            record(db, "qq_bound")
        return {"bound": channel}

    @app.delete("/api/admin/bind/{channel}")
    def unbind(channel: str, user=Depends(admin)):
        with connect(root) as db:
            db.execute("DELETE FROM bindings WHERE channel=?", (channel,))
        return {"ok": True}

    @app.post("/api/onebot")
    async def qq(req: Request):
        bot = await database.call(setting, root, "qq_bot")
        event = onebot(await req.body(), req.headers.get("x-signature", ""), bot)
        if not event:
            return {}
        channel, key, text = event
        owner = await database.call(claim_event, root, channel, key)
        if owner is None:
            return {}
        result = await core.chat(root, registry, owner, text, source="onebot")
        return {
            "reply": [{"type": "text", "data": {"text": result["reply"]}}],
            "auto_escape": True,
        }

    @app.post("/api/admin/backup")
    async def snapshot(user=Depends(admin)):
        name = await asyncio.to_thread(backup, root)
        await database.call(write_audit, root, "backup", name)
        return {"snapshot": name}

    @app.post("/api/admin/restore/{name}")
    async def recover(name: str, req: Request, user=Depends(admin)):
        if req.scope["openfish_limits"].active > 1:
            reject(409, "Wait for active requests to finish")
        lm = req.scope["openfish_limits"]
        if app.state.background:
            reject(409, "Wait for tasks to finish")
        lm.maintenance = True
        try:
            await asyncio.to_thread(restore, root, name)
        finally:
            lm.maintenance = False
        return {"restored": name}

    from .media import install

    install(app, root, registry, chat_user)
    from . import greetings

    greetings.install(app, root, registry, chat_user)
    from . import outreach
    outreach.install(app, root, chat_user)
    from . import telegram

    telegram.install(app, root, registry, admin)
    taskapi.install(app, root, registry, chat_user, admin, Chat)
    mode = desktop_mode or os.getenv("OPENFISH_DESKTOP")
    if mode == "mock" or (desktop_mode == "windows" and os.name == "nt"):
        from . import desktop

        app.state.desktop = True
        desktop.install(app, root, registry, chat_user, mode)
    return app
