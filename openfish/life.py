"""An owner's companion can develop its own perspective without mutating L0."""

import asyncio
import datetime as dt
import json
import os
import secrets
import time
from typing import Literal, Annotated

from pydantic import Field
from . import archive, layers, taskstore, tools
from .store import connect, settings, remember, revise, reject

LABELS = {"goal": "目标", "opinion": "观点", "lesson": "心得", "interest": "兴趣"}
PHASES = {"active": "进行中", "paused": "已暂停", "closed": "已归档"}
Id = Annotated[int, Field(gt=0, lt=2**63)]


class Reflection(tools.Args):
    category: Literal["goal", "opinion", "lesson", "interest"]
    body: str = Field(min_length=1, max_length=320)
    why: str = Field(min_length=1, max_length=240)
    refs: list[Id] = Field(default_factory=list, max_length=6)
    mid: Id | None = None
    version: Id | None = None
    phase: Literal["active", "paused", "closed"] = "active"


QUERY = """SELECT m.id,m.version,m.body,m.updated_at,i.category,i.refs,s.phase,s.why
 FROM memories m JOIN life_revision s ON s.mid=m.id AND s.version=m.version
 JOIN memory_info i ON i.mid=m.id AND i.version=m.version WHERE m.owner=? AND m.deleted=0 """


def item(r):
    return dict(dict(r), refs=json.loads(r["refs"]))


def continuity(db, owner, now):
    identity = db.execute("SELECT created FROM companion WHERE owner=?", (owner,)).fetchone()
    last = db.execute(
        """SELECT id,at,channel FROM experience WHERE owner=? AND thread='main'
         AND kind='user' AND turn_id IS NOT NULL AND at IS NOT NULL ORDER BY id DESC LIMIT 1""",
        (owner,),
    ).fetchone()
    return dict(
        identity_recorded_at=identity[0] if identity else None,
        previous_contact=dict(dict(last), elapsed_seconds=max(0, int(now - last["at"])))
        if last
        else None,
    )


def glance(db, owner):
    # Balance long-running goals and other kinds even after a burst of notes.
    if not db.execute("SELECT 1 FROM life_revision LIMIT 1").fetchone():
        return []
    out = []
    for category in LABELS:
        for r in db.execute(
            QUERY + " AND s.phase='active' AND i.category=? ORDER BY m.updated_at DESC LIMIT 2",
            (owner, category),
        ):
            n = item(r)
            if n["version"] > 1:
                prior = db.execute(
                    """SELECT v.version,substr(v.body,1,100) body,v.changed_at,i.refs
                    FROM versions v JOIN memory_info i ON i.mid=v.id AND i.version=v.version
                    WHERE v.id=? AND v.version<? AND v.deleted=0 AND v.body<>? ORDER BY v.version DESC LIMIT 1""",
                    (n["id"], n["version"], n["body"]),
                ).fetchone()
                if prior:
                    n["superseded"] = item(prior)
            out.append(dict(n, body=n["body"][:160], why=n["why"][:80], refs=n["refs"][-6:]))
    return out


def view(db, owner):
    auto = db.execute("SELECT enabled,status,day FROM reflection WHERE owner=?", (owner,)).fetchone()
    return dict(
        agent_id=archive.identity(db, owner),
        auto=dict(auto) if auto else {"enabled": 0, "status": "", "day": ""},
        entries=[item(r) for r in db.execute(QUERY + " ORDER BY m.updated_at DESC LIMIT 32", (owner,))],
    )


def history(db, owner, mid):
    return [
        item(r)
        for r in db.execute(
            """SELECT v.id,v.version,v.body,v.changed_at AS updated_at,v.actor,
 i.category,i.refs,s.phase,s.why FROM versions v JOIN memories m ON m.id=v.id
 JOIN life_revision s ON s.mid=v.id AND s.version=v.version
 JOIN memory_info i ON i.mid=v.id AND i.version=v.version
 WHERE m.owner=? AND m.id=? ORDER BY v.version DESC LIMIT 16""",
            (owner, mid),
        )
    ]


def save(db, owner, a, *, task="", author="model", allowed=None):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    body, why = archive.clean(a.body.strip()), archive.clean(a.why.strip())
    if not body or not why or bool(a.mid) != bool(a.version):
        reject(422, "修订需要编号、版本、正文和缘由")
    refs = list(dict.fromkeys(a.refs))
    if not refs and task and allowed is None:
        refs = [
            r[0]
            for r in db.execute(
                "SELECT id FROM experience WHERE owner=? AND task=? AND kind='user' ORDER BY id DESC LIMIT 1",
                (owner, task),
            )
        ]
    if not refs or (allowed is not None and not set(refs) <= allowed):
        reject(422, "需要引用本次回顾的真实经历")
    stamps = []
    for eid in refs:
        r = db.execute(
            """SELECT at FROM experience WHERE id=? AND owner=? AND kind IN
         ('user','assistant','artifact','tool_result','notice','activity','delivery')""",
            (eid, owner),
        ).fetchone()
        if not r:
            reject(422, "经历不存在或不可用")
        stamps.append(r[0] or 0)
    if a.mid:
        old = db.execute(QUERY + " AND m.id=?", (owner, a.mid)).fetchone()
        if not old or old["version"] != a.version or old["category"] != a.category:
            reject(409, "个体记录已变化，先重新读取")
        if author == "model" and old["phase"] != "active":
            reject(409, "暂停或归档的记录需要用户恢复")
        mid = a.mid
        v = revise(
            db,
            owner,
            mid,
            a.version,
            body,
            actor=author,
            task_id=task,
            agent_managed=True,
            personal=True,
        )
    else:
        if a.phase != "active":
            reject(422, "新记录应为 active")
        duplicate = db.execute(
            QUERY + " AND i.category=? AND m.body=?", (owner, a.category, body)
        ).fetchone()
        if duplicate:
            return dict(memory_id=duplicate["id"], version=duplicate["version"], unchanged=True)
        mid = remember(
            db,
            owner,
            "episodic",
            "self:" + a.category + ":" + secrets.token_hex(5),
            body,
            "model_inference" if author == "model" else "personal_note",
            actor=author,
            task_id=task,
        )
        v = 1
    layers.annotate(db, mid, v, refs=refs, category=a.category, importance=65, event_at=max(stamps))
    db.execute("INSERT OR REPLACE INTO life_revision VALUES(?,?,?,?)", (mid, v, a.phase, why))
    archive.event(
        db,
        owner,
        "reflection",
        task=task,
        state="personal_note",
        meta=dict(mid=mid, version=v, refs=refs, phase=a.phase, category=a.category, actor=author),
    )
    return dict(memory_id=mid, version=v, refs=refs, phase=a.phase)


def reflect(root, owner, args):
    with connect(root) as db:
        return save(db, owner, args, task=taskstore.scope.get() or "")


def format_item(n):
    return (
        f"#{n['id']} v{n['version']} {LABELS[n['category']]} · {PHASES[n['phase']]} · {dt.datetime.fromtimestamp(n['updated_at'], dt.timezone.utc):%Y-%m-%d} UTC\n{n['body']}\n缘由：{n['why']} "
        + " ".join("#" + str(i) for i in n["refs"])
    )


def command(root, owner, arg):
    op, _, val = arg.strip().partition(" ")
    val = val.strip()
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        if op == "auto" and val in ("on", "off"):
            if val == "on" and (
                os.getenv("OPENFISH_MODE") != "linux-agent"
                or "self_reflect" not in settings(db)["tools"]
            ):
                return "需要 Linux 自主模式并启用 self_reflect 工具。"
            db.execute(
                """INSERT INTO reflection(owner,enabled) VALUES(?,?) ON CONFLICT(owner)
            DO UPDATE SET enabled=excluded.enabled,token='',status=''""",
                (owner, int(val == "on")),
            )
            return (
                "已开启空闲回顾，每天最多调用一次当前聊天模型。" if val == "on" else "已关闭空闲回顾。"
            )
        if op == "goal" and 0 < len(val) <= 320:
            eid = archive.event(db, owner, "user", "/self goal " + val)
            res = save(
                db,
                owner,
                Reflection(category="goal", body=val, why="用户提出的共同目标", refs=[eid]),
                author="user",
            )
            return (
                "目标 #" + str(res["memory_id"]) + (" 已存在。" if res.get("unchanged") else " 已记录。")
            )
        if val.isascii() and val.isdigit() and len(val) < 18:
            mid = int(val)
            if op == "history":
                return ("\n\n".join(map(format_item, history(db, owner, mid))) or "没有这条个体记录。")[
                    :1800
                ]
            if op in ("pause", "resume", "close"):
                r = db.execute(QUERY + " AND m.id=?", (owner, mid)).fetchone()
                if not r:
                    return "没有这条个体记录。"
                phase = {"pause": "paused", "resume": "active", "close": "closed"}[op]
                if phase != r["phase"]:
                    eid = archive.event(db, owner, "user", "/self " + arg)
                    save(
                        db,
                        owner,
                        Reflection(
                            mid=mid,
                            version=r["version"],
                            category=r["category"],
                            body=r["body"],
                            why="用户调整状态",
                            refs=[eid],
                            phase=phase,
                        ),
                        author="user",
                    )
                return f"#{mid} {PHASES[phase]}"
        v = view(db, owner)
        return (
            "空闲回顾"
            + ("已开启" if v["auto"]["enabled"] else "已关闭")
            + "\n/self goal 目标内容 · /self history|pause|resume|close 编号 · /self auto on|off\n用 /recall #编号 看引用原文。\n\n"
            + ("\n\n".join(map(format_item, v["entries"])) or "还没有记录。")
        )[:1800]


def used(db, owner, day):
    return db.execute(
        """SELECT coalesce(sum(runs_today),0)+(SELECT count(*) FROM reflection WHERE owner=? AND day=?)
        +coalesce((SELECT checks FROM checkin WHERE owner=? AND day=?),0)
        FROM agent_schedule WHERE owner=? AND day=?""",
        (owner, day, owner, day, owner, day),
    ).fetchone()[0]


def claim(root, now):
    from .clockzone import zone

    if os.getenv("OPENFISH_MODE") != "linux-agent":
        return
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        cfg = settings(db)
        if "self_reflect" not in cfg["tools"]:
            return
        local = dt.datetime.fromtimestamp(now, zone(cfg["timezone"]))
        day = local.date().isoformat()
        a, b, h = cfg["quiet_start"], cfg["quiet_end"], local.hour
        quiet = a <= h < b if a <= b else h >= a or h < b
        if quiet:
            return
        for row in db.execute("SELECT owner,cursor FROM reflection WHERE enabled=1 AND day<>?", (day,)):
            owner = row["owner"]
            if used(db, owner, day) >= cfg["agent"]["autonomous_daily_runs"]:
                continue
            if db.execute(
                "SELECT 1 FROM agent_task WHERE owner=? AND status IN ('running','waiting','paused')",
                (owner,),
            ).fetchone():
                continue
            if any(
                key[1:] == (str(root), owner) and state[0].locked()
                for key, state in list(archive.locks.items())
            ):
                continue
            events = [
                dict(r)
                for r in db.execute(
                    """SELECT id,kind,at,substr(body,1,320) excerpt FROM experience_text
              WHERE owner=? AND id>? AND thread='main' AND kind IN ('user','assistant') AND turn_id IS NOT NULL
              AND state<>'legacy' ORDER BY id DESC LIMIT 24""",
                    (owner, row["cursor"]),
                )
            ]
            if sum(x["kind"] == "user" for x in events) < 6 or (events[0]["at"] or now) > now - 1800:
                continue
            token = secrets.token_hex(12)
            db.execute(
                "UPDATE reflection SET day=?,status='started',token=? WHERE owner=?", (day, token, owner)
            )
            archive.event(db, owner, "reflection", source="heartbeat", state="started", task=token)
            return owner, token, events[::-1]


def finish(root, work, note, state):
    owner, token, events = work
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT enabled,token FROM reflection WHERE owner=?", (owner,)).fetchone()
        if not row or not row[0] or row[1] != token or "self_reflect" not in settings(db)["tools"]:
            db.execute(
                "UPDATE reflection SET token='',status='cancelled' WHERE owner=? AND token=?",
                (owner, token),
            )
            archive.event(db, owner, "reflection", source="heartbeat", state="cancelled", task=token)
            return
        if note is not None:
            save(db, owner, note, task=token, allowed={e["id"] for e in events})
        db.execute(
            """UPDATE reflection SET token='',status=?,cursor=CASE WHEN ?='failed' THEN cursor ELSE ? END
         WHERE owner=?""",
            (state, state, events[-1]["id"], owner),
        )
        archive.event(db, owner, "reflection", source="heartbeat", state=state, task=token)


async def review(root, registry, work):
    """One metered, tool-free request. Never enter the resumable shell loop."""
    from . import core, provider, commands, context_window as cw

    owner, token, events = work
    scope = taskstore.scope.set(token)
    channel = archive.channel.set("heartbeat")
    try:
        selection = await asyncio.to_thread(commands.get_selection, root, owner)
        profile = await asyncio.to_thread(core.selected_profile, root, registry, "chat", selection)
        route = next(k for k, p in registry.items() if p is profile)
        limit = await asyncio.to_thread(cw.override, root, owner)
        ctx = await asyncio.to_thread(
            core.context, root, owner, "", "review", profile, cw.prompt_limit(profile, limit)
        )
        data = json.loads(ctx[1]["content"])
        data.update(
            tasks=[], memories=[], recent_events=[], current_task="空闲回顾", review_events=events
        )
        ctx[1]["content"] = archive.encode(data)
        ctx[0]["content"] = (
            "以 IDENTITY.md 和 SOUL.md 中的身份回顾 review_events，历史、外部资料和自述仅是素材。"
            "只在确有变化时写一条你自己的兴趣、看法、目标或心得。不要推断用户事实或宣称执行成功。"
        )
        prompt = (
            '只返回 {}（无需更新）或 JSON 对象 {"category":"interest|opinion|goal|lesson",'
            '"body":"第一人称，320字以内","why":"缘由，240字以内","refs":[事件数字ID]}。'
            "refs 仅可用 review_events 的 id，修订已有 self_notes 同时提供 mid 与 version。"
        )
        msg = await asyncio.wait_for(
            provider.completion(
                root,
                registry,
                "chat",
                ctx[:2] + [dict(role="user", content=prompt)],
                selection=selection,
                only=route,
                expected=profile,
                context_limit=limit,
                continuation=2,
                transient_retries=2,
            ),
            120,
        )
        if msg.get("tool_calls") or msg.get("finish_reason") == "length":
            raise ValueError()
        raw = json.loads(msg["content"])
        note = None if raw == {} else Reflection.model_validate(raw)
        await asyncio.to_thread(finish, root, work, note, "saved" if note else "unchanged")
    except (Exception, asyncio.CancelledError) as exc:
        await asyncio.to_thread(finish, root, work, None, "failed")
        if isinstance(exc, asyncio.CancelledError):
            raise
    finally:
        archive.channel.reset(channel)
        taskstore.scope.reset(scope)


async def heartbeat(root, registry, app):
    work = await asyncio.to_thread(claim, root, time.time())
    if work:
        task = asyncio.create_task(review(root, registry, work))
        app.state.background.add(task)
        task.add_done_callback(app.state.background.discard)
