"""Owner-scoped, append-only until explicit erasure. Turns remain the canonical text."""

import asyncio
import contextlib
import contextvars
import hashlib
import json
import re
import sqlite3
import time
import uuid

from . import context_window as cw
from .store import connect, reject

channel = contextvars.ContextVar("channel", default="web")
locks = {}
_private = re.compile(
    r"(?i)(?:api[_-]?key|token|secret|password|passwd|authorization|cookie|密码|密钥|口令)"
)
_key = re.compile(
    r"""(?i)((?:api[_ -]?key|access[_ -]?token|token|(?:app|client)?secret|password|passwd|authorization|cookie|密码|密钥|口令)["']?\s*(?:[:=：]|是)\s*["']?(?:bearer\s+)?)[^"',\s，；。}]+"""
)
_token = re.compile(
    r"(?i)\b(?:sk-|ms-|gh[pousr]_|github_pat_|bearer\s+|AKIA)[\w./+=-]{10,}|-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)|data:[^;\s]+;base64,[\w+/=]+"
)
_link = re.compile(
    r"(https?://[^\s?\"'<>]+)\?[^\s\"'<>]*(?:sig(?:nature)?|auth|token|key|expires)=[^\s\"'<>]*", re.I
)


def clean(s):
    s = str(s)
    return _link.sub(r"\1?[hidden]", _key.sub(r"\1[hidden]", _token.sub("[hidden]", s)))


def safe(value):
    if isinstance(value, dict):
        return {
            k: "[hidden]"
            if _private.fullmatch(k) or k.lower().endswith(("_key", "_token", "_secret"))
            else safe(v)
            for k, v in value.items()
            if k not in ("reasoning_content", "chain_of_thought")
        }
    if isinstance(value, (list, tuple)):
        return [safe(v) for v in value]
    return clean(value) if isinstance(value, str) else value


def encode(value):
    return json.dumps(safe(value), ensure_ascii=False, separators=(",", ":"), default=str)


@contextlib.asynccontextmanager
async def serial(root, owner, source, text=""):
    """FIFO from admission through completion. Task control never waits on the task."""
    token = channel.set(source)
    key = (asyncio.get_running_loop(), str(root), owner)
    bypass = text.strip().split(" ", 1)[0].lower() in ("/stop", "/tasks", "/status")
    try:
        if not cw.enabled() or bypass:
            yield
        else:
            entry = locks.setdefault(key, [asyncio.Lock(), 0])
            entry[1] += 1
            try:
                async with entry[0]:
                    yield
            finally:
                entry[1] -= 1
                if not entry[1]:
                    locks.pop(key, None)
    finally:
        channel.reset(token)


SCHEMA = """
CREATE TABLE IF NOT EXISTS companion(owner TEXT PRIMARY KEY, uid TEXT UNIQUE NOT NULL, created REAL);
CREATE TABLE IF NOT EXISTS experience(
 id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, at REAL, kind TEXT NOT NULL,
 channel TEXT NOT NULL, thread TEXT NOT NULL, task TEXT NOT NULL DEFAULT '',
 turn_id INTEGER UNIQUE, body TEXT, state TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}',
 event_key TEXT, UNIQUE(owner,event_key));
CREATE INDEX IF NOT EXISTS xp_owner ON experience(owner,id);
CREATE INDEX IF NOT EXISTS xp_task ON experience(owner,task,id);
CREATE INDEX IF NOT EXISTS xp_kind ON experience(owner,kind,id);
CREATE INDEX IF NOT EXISTS xp_time ON experience(owner,at);
CREATE INDEX IF NOT EXISTS xp_thread ON experience(owner,thread,id);
CREATE VIEW IF NOT EXISTS experience_text AS SELECT x.id,x.owner,x.at,x.kind,x.channel,x.thread,x.task,
 x.turn_id,coalesce(x.body,t.body,'') AS body,x.state,x.meta FROM experience x LEFT JOIN turns t ON t.id=x.turn_id AND t.owner=x.owner;
CREATE TABLE IF NOT EXISTS memory_info(
 mid INTEGER,version INTEGER,category TEXT,importance INTEGER,event_at REAL,refs TEXT,proposal TEXT,slot TEXT,memory_kind TEXT,
 PRIMARY KEY(mid,version));
CREATE TABLE IF NOT EXISTS life_revision(mid INTEGER,version INTEGER,phase TEXT,why TEXT,PRIMARY KEY(mid,version));
CREATE TRIGGER IF NOT EXISTS drop_life AFTER DELETE ON memories BEGIN
 DELETE FROM life_revision WHERE mid=OLD.id;
END;
CREATE INDEX IF NOT EXISTS xp_reflection ON experience(owner,id) WHERE thread='main' AND kind='user';
CREATE TABLE IF NOT EXISTS reflection(owner TEXT PRIMARY KEY,enabled INTEGER DEFAULT 0,cursor INTEGER DEFAULT 0,
 day TEXT DEFAULT '',status TEXT DEFAULT '',token TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS intake(owner TEXT,request TEXT,task TEXT,PRIMARY KEY(owner,request));
CREATE TABLE IF NOT EXISTS turn_image(owner TEXT, task TEXT, image TEXT, at REAL, PRIMARY KEY(owner,task));
CREATE TABLE IF NOT EXISTS continuity_schema(version INTEGER PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS xp_transition AFTER UPDATE OF status ON agent_task
WHEN NEW.status<>OLD.status BEGIN
 INSERT INTO experience(owner,at,kind,channel,thread,task,state,body)
 VALUES(NEW.owner,(julianday('now')-2440587.5)*86400,'task_state','system',NEW.thread,NEW.id,NEW.status,'');
END;
CREATE TRIGGER IF NOT EXISTS xp_delivery AFTER UPDATE OF push_state ON notices WHEN NEW.push_state<>OLD.push_state BEGIN
 INSERT INTO experience(owner,at,kind,channel,thread,state,meta)
 VALUES(NEW.owner,(julianday('now')-2440587.5)*86400,'delivery','heartbeat','main',NEW.push_state,json_object('notice',NEW.id));
END;
"""
INDEXES = ("experience", "memory_info", "intake", "life_revision")
FIELDS = "id,at,kind,channel,thread,task,turn_id,state,meta"


def identity(db, owner):
    row = db.execute("SELECT uid FROM companion WHERE owner=?", (owner,)).fetchone()
    if not row:
        db.execute(
            "INSERT OR IGNORE INTO companion VALUES(?,?,?)", (owner, uuid.uuid4().hex, time.time())
        )
        return db.execute("SELECT uid FROM companion WHERE owner=?", (owner,)).fetchone()[0]
    return row[0]


def event(
    db,
    owner,
    kind,
    body="",
    *,
    task="",
    thread="main",
    state="",
    meta=None,
    source=None,
    at=-1,
    turn=None,
    key=None,
):
    text = None if body is None else clean(body) if isinstance(body, str) else encode(body)
    cur = db.execute(
        """INSERT INTO experience(owner,at,kind,channel,thread,task,turn_id,body,state,meta,event_key)
        VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(owner,event_key) DO NOTHING""",
        (
            owner,
            time.time() if at == -1 else at,
            kind,
            source or channel.get(),
            thread,
            task or "",
            turn,
            text,
            state,
            encode(meta or {}),
            key,
        ),
    )
    if cur.rowcount:
        return cur.lastrowid
    return db.execute(
        "SELECT id FROM experience WHERE owner=? AND event_key=?", (owner, key)
    ).fetchone()[0]


def log(root, owner, kind, *args, **kwargs):
    if cw.enabled():
        with connect(root) as db:
            return event(db, owner, kind, *args, **kwargs)


def link(db, owner, role, tid, thread, turn, body, **options):
    if tid and role == "user":
        row = db.execute(
            "SELECT id,body FROM experience WHERE owner=? AND event_key=? AND turn_id IS NULL",
            (owner, ("in:" if thread == "main" else "start:") + tid),
        ).fetchone()
        if row:
            db.execute(
                "UPDATE experience SET turn_id=?,body=? WHERE id=?",
                (turn, None if body == row["body"] else row["body"], row["id"]),
            )
            return row["id"]
    return event(
        db,
        owner,
        role,
        None if clean(body) == body else clean(body),
        task=tid,
        thread=thread,
        turn=turn,
        **options,
    )


def timestamp(stamp, cst=False):
    import datetime as dt

    if not stamp:
        return None
    try:
        number = float(stamp)
        if number > 1e11:
            number /= 1000
        return number if 0 < number < 253402214400 else None
    except (ValueError, TypeError):
        try:
            parsed = dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if not parsed.tzinfo:
                if not cst:
                    return None
                parsed = parsed.replace(tzinfo=dt.timezone(dt.timedelta(hours=8)))
            return parsed.timestamp()
        except (ValueError, OSError, OverflowError):
            return None


def notice(db, owner, nid, body, now):
    event(
        db,
        owner,
        "notice",
        body,
        source="heartbeat",
        at=now,
        state="pending",
        meta={"notice": nid},
        key="notice:" + nid,
    )


def initialize(db, rebuild=False):
    if not rebuild:
        db.executescript(SCHEMA)
        if "memory_kind" not in {r[1] for r in db.execute("PRAGMA table_info(memory_info)")}:
            db.execute("ALTER TABLE memory_info ADD COLUMN memory_kind TEXT")
        if db.execute("SELECT 1 FROM continuity_schema WHERE version=1").fetchone():
            return
        try:
            db.executescript("""
            CREATE VIRTUAL TABLE IF NOT EXISTS note_fts USING fts5(body,content='memories',content_rowid='id',tokenize='trigram');
            CREATE TRIGGER IF NOT EXISTS idx_notes AFTER INSERT ON memories BEGIN
             INSERT INTO note_fts(rowid,body) VALUES(NEW.id,NEW.body);
            END;
            CREATE TRIGGER IF NOT EXISTS idx_notes_drop BEFORE DELETE ON memories BEGIN
             INSERT INTO note_fts(note_fts,rowid,body) VALUES('delete',OLD.id,OLD.body);
            END;
            CREATE TRIGGER IF NOT EXISTS idx_notes_update AFTER UPDATE OF body ON memories BEGIN
             INSERT INTO note_fts(note_fts,rowid,body) VALUES('delete',OLD.id,OLD.body);
             INSERT INTO note_fts(rowid,body) VALUES(NEW.id,NEW.body);
            END;
            INSERT INTO note_fts(note_fts) VALUES('rebuild');
            CREATE VIRTUAL TABLE IF NOT EXISTS xp_fts USING fts5(body,content='experience_text',content_rowid='id',tokenize='trigram');
            CREATE TRIGGER IF NOT EXISTS xp_index AFTER INSERT ON experience BEGIN
             INSERT INTO xp_fts(rowid,body) SELECT id,body FROM experience_text WHERE id=NEW.id;
            END;
            CREATE TRIGGER IF NOT EXISTS xp_drop BEFORE DELETE ON experience BEGIN
             INSERT INTO xp_fts(xp_fts,rowid,body) SELECT 'delete',id,body FROM experience_text WHERE id=OLD.id;
            END;
            """)
        except sqlite3.OperationalError as e:
            if not any(s in str(e) for s in ("no such module", "tokenizer")):
                raise
    identity(db, "personal")
    previous = db.execute("SELECT 1 FROM sqlite_master WHERE name='restored_openclaw_event'").fetchone()
    for r in db.execute("""SELECT t.*,a.created AS task_time FROM turns t LEFT JOIN agent_task a ON
             a.id=t.task_id AND a.owner=t.owner WHERE NOT EXISTS
             (SELECT 1 FROM experience x WHERE x.turn_id=t.id) ORDER BY t.id"""):
        item = dict(r)
        stamp = (
            item.get("created_at")
            or item.get("timestamp")
            or item.get("at")
            or item.get("created")
            or item.get("date")
            or None
        )
        origin = item.get("channel") or item.get("source") or "legacy"
        meta = {"task_created": r["task_time"]}
        if previous:
            ext = db.execute(
                "SELECT original_timestamp,source_event FROM restored_openclaw_event WHERE turn_id=? AND thread=?",
                (r["id"], r["thread"]),
            ).fetchone()
            if ext:
                origin = "openclaw-qq"
                stamp = ext[0]
                meta["source_event"] = ext[1]
        meta["original_timestamp"] = stamp
        link(
            db,
            r["owner"],
            r["role"],
            r["task_id"],
            r["thread"],
            r["id"],
            r["body"],
            source=clean(origin),
            at=timestamp(stamp, origin == "openclaw-qq"),
            state="legacy",
            meta=meta,
        )
    if not rebuild:
        for r in db.execute(
            "SELECT id,owner,thread,created,prompt,status,trace,reply FROM agent_task ORDER BY created"
        ):
            kw = dict(task=r["id"], thread=r["thread"], source="legacy")
            event(
                db, r["owner"], "task_start", r["prompt"], at=r["created"], key="start:" + r["id"], **kw
            )
            event(
                db,
                r["owner"],
                "legacy_trace",
                {"trace": r["trace"], "reply": r["reply"]},
                at=None,
                state=r["status"],
                key="trace:" + r["id"],
                **kw,
            )
        for r in db.execute(
            "SELECT a.owner,a.thread,b.* FROM task_attempt b JOIN agent_task a ON a.id=b.task ORDER BY a.created,b.seq"
        ):
            event(
                db,
                r["owner"],
                "legacy_attempt",
                r["outcome"],
                task=r["task"],
                thread=r["thread"],
                source="legacy",
                at=None,
                state=r["status"],
                meta={"seq": r["seq"], "name": r["name"]},
                key=f"attempt:{r['task']}:{r['seq']}",
            )
        for n in db.execute("SELECT * FROM notices"):
            event(
                db,
                n["owner"],
                "notice",
                n["body"],
                source="legacy",
                at=n["created"],
                state=n["push_state"],
                meta={"notice": n["id"]},
                key="notice:" + n["id"],
            )
        db.execute("INSERT INTO continuity_schema VALUES(1)")
    db.execute("""INSERT OR IGNORE INTO memory_info SELECT id,version,kind,
               CASE WHEN kind='core' THEN 90 ELSE 40 END,null,'[]','','',kind FROM memories""")


def search(
    db,
    owner,
    q="",
    *,
    kind="",
    task="",
    thread="",
    source="",
    since=0,
    until=0,
    before=0,
    limit=30,
    full=False,
):
    terms, params = ["owner=?"], [owner]
    for expr, value in [
        ("kind=?", kind),
        ("task=?", task),
        ("thread=?", thread),
        ("channel=?", source),
        ("at>=?", since),
        ("at<?", until),
        ("id<?", before),
    ]:
        if value:
            terms.append(expr)
            params.append(value)
    if q:
        if len(q) >= 3 and db.execute("SELECT 1 FROM sqlite_master WHERE name='xp_fts'").fetchone():
            terms.append("id IN (SELECT rowid FROM xp_fts WHERE xp_fts MATCH ?)")
            params.append('"' + q.replace('"', '""') + '"')
        else:
            terms.append("instr(lower(body),lower(?))>0")
            params.append(q)
    projection = "body" if full else "substr(body,1,320) AS body,length(body) AS size"
    return [
        dict(r)
        for r in db.execute(
            f"SELECT {FIELDS},{projection} FROM experience_text WHERE "
            + " AND ".join(terms)
            + " ORDER BY id DESC LIMIT ?",
            (*params, min(limit, 100)),
        )
    ]


def read(db, owner, eid, offset=0, size=8000):
    r = db.execute(
        f"SELECT {FIELDS},substr(body,?,?) AS body,length(body) AS size FROM experience_text WHERE owner=? AND id=?",
        (offset + 1, size, owner, eid),
    ).fetchone()
    if not r:
        reject(404, "找不到这条经历")
    return dict(r)


def erase(db, owner, eid):
    """Erase a complete exchange/task, plus derivatives. Never infer ownership from a task ID."""
    db.execute("BEGIN IMMEDIATE")
    r = read(db, owner, eid)
    if r["task"]:
        task = r["task"]
        # Do not race a pending request that has not yet committed a turn.
        if any(key[2] == owner and state[0].locked() for key, state in list(locks.items())):
            reject(409, "请等当前对话结束后再删除")
        if db.execute(
            "SELECT 1 FROM agent_task WHERE owner=? AND id=? AND status IN ('waiting','running','paused','interrupted')",
            (owner, task),
        ).fetchone():
            reject(409, "请先停止这个任务")
        db.execute("DELETE FROM intake WHERE owner=? AND task=?", (owner, task))
        db.execute(
            "DELETE FROM task_attempt WHERE task IN (SELECT id FROM agent_task WHERE owner=? AND id=?)",
            (owner, task),
        )
        db.execute("DELETE FROM agent_task WHERE owner=? AND id=?", (owner, task))
        cond, value = "task=?", task
    else:
        cond, value = "id=?", eid
    db.execute("CREATE TEMP TABLE IF NOT EXISTS purge AS SELECT id,turn_id FROM experience LIMIT 0")
    db.execute("DELETE FROM purge")
    db.execute(
        "INSERT INTO purge SELECT id,turn_id FROM experience WHERE owner=? AND " + cond, (owner, value)
    )
    count = db.execute("SELECT count(*) FROM purge").fetchone()[0]
    db.execute(
        """DELETE FROM memories WHERE owner=? AND id IN (
       SELECT mid FROM memory_info,json_each(memory_info.refs) j WHERE j.value IN (SELECT id FROM purge))""",
        (owner,),
    )
    db.execute("DELETE FROM memory_info WHERE mid NOT IN (SELECT id FROM memories)")
    db.execute("DELETE FROM versions WHERE id NOT IN (SELECT id FROM memories)")
    db.execute(
        "DELETE FROM turn_image WHERE owner=? AND task IN (SELECT task FROM experience WHERE id IN (SELECT id FROM purge))",
        (owner,),
    )
    # Forget the related unsent follow-up too. A pending decision loses its
    # lease so it cannot quote deleted data after a slow model response.
    db.execute("UPDATE checkin SET token='',status='cancelled' WHERE owner=? AND token<>''", (owner,))
    db.execute("""DELETE FROM notices WHERE owner=? AND id LIKE 'checkin:%' AND id IN
        (SELECT json_extract(meta,'$.notice') FROM experience WHERE owner=? AND kind='notice'
         AND (id IN (SELECT id FROM purge) OR json_extract(meta,'$.ref') IN (SELECT id FROM purge)))""", (owner,owner))
    db.execute("""DELETE FROM experience WHERE owner=? AND kind='notice' AND json_extract(meta,'$.kind')='checkin'
                  AND json_extract(meta,'$.ref') IN (SELECT id FROM purge)""", (owner,))
    db.execute("DELETE FROM experience WHERE id IN (SELECT id FROM purge)")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='restored_openclaw_event'").fetchone():
        db.execute("DELETE FROM restored_openclaw_event WHERE turn_id IN (SELECT turn_id FROM purge)")
    db.execute("DELETE FROM turns WHERE id IN (SELECT turn_id FROM purge)")
    db.execute("UPDATE reflection SET token='' WHERE owner=?", (owner,))
    db.execute("UPDATE context_session SET summary='' WHERE owner=?", (owner,))
    return count


def recall_command(db, owner, arg):
    import datetime as dt
    from .clockzone import zone
    from .store import settings

    tz = zone(settings(db)["timezone"])
    m = re.fullmatch(r"#(\d{1,16})(?:\s+(\d{1,10}))?", arg)
    if m:
        from fastapi import HTTPException

        offset = int(m[2] or 0)
        try:
            item = read(db, owner, int(m[1]), offset, 1100)
        except HTTPException:
            return "未找到这条经历。"
        more = f"\n继续 /recall #{m[1]} {offset + 1100}" if item["size"] > offset + 1100 else ""
        return f"#{m[1]} · {item['kind']} · {item['state']} · {item['channel']}\n" + item["body"] + more
    filters, words = {}, []
    for term in arg.split():
        key, sep, value = term.partition(":")
        if sep and key in ("task", "kind", "thread", "source"):
            filters[key] = value
        elif sep and key in ("from", "to"):
            try:
                day = dt.date.fromisoformat(value) + dt.timedelta(days=int(key == "to"))
            except (ValueError, OverflowError):
                return "日期请使用 YYYY-MM-DD 格式。"
            filters["since" if key == "from" else "until"] = dt.datetime.combine(
                day, dt.time(), tz
            ).timestamp()
        else:
            words.append(term)
    rows = search(db, owner, " ".join(words)[:256], limit=10, **filters)
    lines = []
    for r in rows:
        when = (
            dt.datetime.fromtimestamp(r["at"], tz).strftime("%Y-%m-%d %H:%M")
            if isinstance(r["at"], (int, float))
            else "时间未知"
        )
        lines.append(f"#{r['id']} {when} {r['channel']} · {r['kind']} {r['state']}\n{r['body'][:96]}")
    return "\n".join(lines) + "\n用 /recall #编号 回看原文。" if lines else "没有找到符合条件的经历。"


def admit(root, owner, tid, text, request_id="", image=None):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        if request_id:
            key = hashlib.sha256((channel.get() + "|" + request_id).encode()).hexdigest()
            if not db.execute("INSERT OR IGNORE INTO intake VALUES(?,?,?)", (owner, key, tid)).rowcount:
                row = db.execute(
                    """SELECT x.body FROM experience_text x JOIN intake i ON x.owner=i.owner AND i.task=x.task
                    WHERE x.owner=? AND i.request=? AND x.kind='assistant' ORDER BY x.id DESC LIMIT 1""",
                    (owner, key),
                ).fetchone()
                return {
                    "reply": row[0] if row else "这条消息已接收，未重复执行。",
                    "sources": [],
                    "duplicate": True,
                }
        meta = (
            {
                "image_sha256": hashlib.sha256(
                    image.encode() if isinstance(image, str) else image
                ).hexdigest()
            }
            if image
            else {}
        )
        event(db, owner, "user", text, task=tid, key="in:" + tid, meta=meta)
        if isinstance(image, str) and image.startswith("data:image/"):
            # The picture stays with its own turn so a later question about it
            # is still answered from the picture instead of from memory.
            db.execute(
                "INSERT OR REPLACE INTO turn_image VALUES(?,?,?,?)",
                (owner, tid, image, time.time()),
            )
            db.execute(
                """DELETE FROM turn_image WHERE owner=? AND task NOT IN
                (SELECT task FROM turn_image WHERE owner=? ORDER BY at DESC LIMIT 8)""",
                (owner, owner),
            )


def task_log(root, tid, kind, body, state, meta):
    with connect(root) as db:
        r = db.execute("SELECT owner,thread FROM agent_task WHERE id=?", (tid,)).fetchone()
        if not r:
            return
        eid = event(db, r[0], kind, body, task=tid, thread=r[1], source="engine", state=state, meta=meta)
        if (
            kind == "tool_result"
            and state == "ok"
            and meta.get("name", "").startswith("memory_")
            and isinstance(body, dict)
        ):
            mid = body.get("memory_id")
            if type(mid) is int:
                db.execute(
                    """UPDATE memory_info SET refs=json_insert(refs,'$[#]',?) WHERE mid=? AND
                           version=(SELECT version FROM memories WHERE id=? AND owner=?) AND EXISTS
                           (SELECT 1 FROM versions v WHERE v.id=mid AND v.version=memory_info.version AND v.task_id=?)""",
                    (eid, mid, mid, r[0], tid),
                )


def verify(root, tid, name, args, value, call=""):
    if (
        name not in ("file_write", "file_edit", "file_patch")
        or not isinstance(value, dict)
        or "error" in value
    ):
        return
    if name == "file_patch":
        names = re.findall(r"^\+\+\+\s+[^/\r\n]+/([^\t\r\n]+)", args.patch, re.M)
    else:
        names = [args.path]
    verified = [_verify_one(root, tid, name, args, filename, call) for filename in dict.fromkeys(names)]
    return bool(verified) and all(verified)


def _verify_one(root, tid, name, args, filename, call=""):
    from .linux_tools import safe_path

    try:
        path = safe_path(root, filename, allow_root=False)
        if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
            return
        with path.open("rb") as f:
            checksum = hashlib.file_digest(f, "sha256").hexdigest()
        if name == "file_write" and checksum != hashlib.sha256(args.content.encode()).hexdigest():
            return
        task_log(
            root,
            tid,
            "artifact",
            "",
            "verified",
            dict(call=call, name=name, path=filename, sha256=checksum, size=path.stat().st_size),
        )
        return True
    except (ValueError, OSError, AttributeError):
        return
