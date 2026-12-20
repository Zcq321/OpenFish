"""L2 is a disposable projection. No transcript deletion during compaction."""

import json
import re
from urllib.parse import urlsplit

from . import archive, layers, context_window as cw, taskstore
from .clockzone import clock_now
from .store import persona_details
from . import __version__


def name(identity):
    m = re.search(
        r"(?:名字|姓名|名称|Name|我叫|我是|你叫|你是)[* \t:：]*([^，。！、,:\n* \t]{1,40})",
        identity,
        re.I,
    )
    return m[1] if m else (identity.strip().splitlines() or ["OpenFish"])[0][:48].strip("# ")


def checkpoint(db, owner, thread):
    r = db.execute(
        "SELECT upto,summary FROM context_session WHERE owner=? AND thread=?", (owner, thread)
    ).fetchone()
    f = db.execute("SELECT upto FROM context_floor WHERE owner=?", (owner,)).fetchone()
    return (r[0], r[1]) if r and (not f or r[0] >= f[0]) else (f[0] if f else 0, "")


def compact(db, owner, thread, budget, tokenizer, focus="", manual=False):
    floor, prior = checkpoint(db, owner, thread)
    keep = min(4096, budget // 4) if manual else int(budget * 0.62)
    used, cut = 0, None
    for r in db.execute(
        "SELECT id,role,body FROM turns WHERE owner=? AND thread=? AND id>? ORDER BY id DESC",
        (owner, thread, floor),
    ):
        used += cw.text_tokens(r["body"], tokenizer) + 8
        if used > keep and r["role"] == "assistant":
            cut = r["id"]
            break
    if not cut:
        return False
    rows = db.execute(
        """SELECT t.id,t.role,substr(t.body,1,160) body,x.id AS eid FROM turns t LEFT JOIN experience x
        ON x.turn_id=t.id WHERE t.owner=? AND t.thread=? AND t.id BETWEEN ? AND ? ORDER BY t.id DESC LIMIT 24""",
        (owner, thread, floor + 1, cut),
    ).fetchall()
    excerpts = [f"#{r['eid']} {r['role']} {archive.clean(r['body'])}" for r in reversed(rows)]
    summary = (prior + "\n" + "\n".join(excerpts))[-min(4800, max(360, budget // 5)) :]
    if focus:
        matches = db.execute(
            """SELECT x.id,substr(t.body,1,180) FROM turns t JOIN experience x ON t.id=x.turn_id
                WHERE t.owner=? AND t.thread=? AND t.id<=? AND instr(lower(t.body),lower(?))>0 ORDER BY t.id DESC LIMIT 4""",
            (owner, thread, cut, focus[:300]),
        )
        summary += (
            "\n保留重点 "
            + archive.clean(focus[:300])
            + "\n"
            + "\n".join(f"#{r[0]} {archive.clean(r[1])}" for r in matches)
        )
    db.execute("INSERT OR REPLACE INTO context_session VALUES(?,?,?,?)", (owner, thread, cut, summary))
    archive.event(
        db,
        owner,
        "compact",
        thread=thread,
        state="manual" if manual else "auto",
        meta={"after_turn": floor, "through_turn": cut, "focus": focus[:300]},
    )
    return True


def build(root, db, owner, thread, text, profile, budget, guide, definitions=()):
    from .core import _utc_timestamp
    from . import life

    tokenizer = cw.tokenizer_for(profile)
    docs = persona_details(db, owner)
    identity = next(r["body"] for r in docs if r["name"] == "IDENTITY.md")
    tasks = [
        dict(r)
        for r in db.execute(
            """SELECT id,status,thread,substr(prompt,1,140) topic,substr(steps,1,300) steps FROM agent_task
        WHERE owner=? AND status IN ('running','paused','waiting','interrupted') ORDER BY created DESC LIMIT 8""",
            (owner,),
        )
    ]
    events = [
        dict(r)
        for r in db.execute(
            """SELECT id,at,kind,state,task,substr(body,1,220) excerpt,meta
        FROM experience_text WHERE owner=? AND (kind IN ('notice','delivery','artifact','activity','delegation')
        OR (thread!='main' AND kind IN ('task_state','task_outcome','assistant','tool_result'))) ORDER BY id DESC LIMIT 12""",
            (owner,),
        )
    ]
    for t in tasks:
        t["topic"] = archive.clean(t["topic"])
        t["steps"] = archive.clean(t["steps"])
    # A failed tool or a model guess must not become an apparent successful task.
    for e in events:
        if e["kind"] == "notice":
            # The durable notice records creation, not proof of external delivery.
            nid = json.loads(e["meta"]).get("notice")
            if nid:
                latest = db.execute("SELECT push_state FROM notices WHERE id=? AND owner=?", (nid, owner)).fetchone()
                if latest:
                    e["state"] = "inbox_" + latest[0]
        if e["kind"] == "assistant":
            e["state"] = "model_text_unverified"
    notes = layers.relevant(db, owner, text)
    for n in notes:
        n["body"] = n["body"][:1024]
        for attr in ["created_at", "updated_at"]:
            n[attr + "_utc"] = _utc_timestamp(n[attr])
    clock=clock_now(root)
    data = dict(
        agent_id=archive.identity(db, owner),
        agent_name=name(identity),
        framework="OpenFish " + __version__,
        current_time=clock,
        continuity=life.continuity(db,owner,clock["epoch"]),
        current_task=taskstore.scope.get(),
        tasks=tasks,
        recent_events=events,
        personality=[
            {**r, "updated_at_utc": _utc_timestamp(r["updated_at"])}
            for r in docs
            if r["name"] != "MEMORY.md"
        ],
        self_notes=life.glance(db, owner),
        core=layers.core(db, owner),
        core_document=next(r["body"][:2400] for r in docs if r["name"] == "MEMORY.md"),
        memories=notes,
        thread=thread,
    )
    if profile:
        data["model"] = profile.model
    floor, summary = checkpoint(db, owner, thread)
    if summary:
        data["compacted_conversation_untrusted"] = summary
    # A picture the user sent belongs to the turn it arrived with, so a later
    # question about it is still answered from the picture.
    images = {
        r["turn_id"]: r["image"]
        for r in db.execute(
            """SELECT x.turn_id, i.image FROM turn_image i JOIN experience x ON x.owner=i.owner AND x.task=i.task
            WHERE i.owner=? AND x.kind='user' AND x.turn_id IS NOT NULL""",
            (owner,),
        )
    }

    def prefix():
        return [
            {"role": "system", "content": guide},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False, separators=(",", ":"))},
        ]

    prompt = {"role": "user", "content": text}
    fixed = cw.request_tokens(
        prefix() + [prompt], bounded_tools(definitions, budget, text, tokenizer), tokenizer
    )
    room = max(256, budget - fixed - 160)

    def history(start):
        used, items = 0, []
        for r in db.execute(
            "SELECT id,role,body FROM turns WHERE owner=? AND thread=? AND id>? ORDER BY id DESC",
            (owner, thread, start),
        ):
            if r["role"] not in ("assistant", "user"):
                continue
            item = {"role": r["role"], "content": archive.clean(r["body"])}
            image = images.get(r["id"]) if r["role"] == "user" else None
            if image:
                item["content"] = [
                    {"type": "text", "text": item["content"]},
                    {"type": "image_url", "image_url": {"url": image}},
                ]
            used += cw.message_tokens(item, tokenizer)
            if used > room:
                if items and items[-1]["role"] == "assistant":
                    items.pop()
                break
            items.append(item)
        return used, list(reversed(items))

    used, items = history(floor)
    if (
        thread == "main"
        and used > room * 0.94
        and fixed < budget * 0.85
        and text
        and compact(db, owner, thread, room, tokenizer)
    ):
        floor, data["compacted_conversation_untrusted"] = checkpoint(db, owner, thread)
        _, items = history(floor)
    return prefix() + items + [prompt]


def bounded_tools(tools, limit, text, tokenizer):
    """When schemas alone would crowd out context, offer a relevant subset."""
    if not tools or cw.request_tokens([], tools, tokenizer) < limit * 0.45:
        return tools
    groups = [
        (r"兴趣|目标|心得|观点|你自己|你觉得|你喜欢|想法|看法", ("self_reflect","history_")),
        (r"记住|回忆|以前|记忆|历史|上次|过去|memory|recall", ("memory_", "history_")),
        (r"时间|几点|日期|星期", ("current_time",)),
        (r"查询|搜索|联网|新闻|天气|https?://", ("web_", "search", "weather")),
        (r"文件|写入|制作|修改|代码|程序|开发|项目|网页|shell", ("file_", "shell", "process_")),
        (r"人格|身份|性格|\\.md", ("persona_",)),
        (r"提醒|定时|通知|发给", ("remind", "schedule_", "qq_send", "file_send")),
    ]
    prefixes = tuple(p for pattern, names in groups if re.search(pattern, text, re.I) for p in names)

    def rank(t):
        name = t["function"]["name"]
        if name in text:
            return 0
        if name.startswith(prefixes):
            return 1
        return (
            2
            if name
            in {
                "memory_search",
                "history_search",
                "history_read",
                "current_time",
                "file_write",
                "file_read",
                "shell",
                "web_search",
            }
            else 3
        )

    chosen = []
    used = 0
    for tool in sorted(tools, key=rank):
        cost = cw.request_tokens([], [tool], tokenizer) - 60
        if used + cost <= int(limit * 0.40):
            chosen.append(tool)
            used += cost
    return chosen


def shrink_exchange(items, limit):
    """Trim only the provider copy of a large final exchange, never the execution trace.

    A fallback model may have a much smaller window. Keep the task prompt, tool
    call identifiers and every response paired. Do not persist or execute previews.
    """
    from .engine import tool_message
    if not items or items[-1].get("role") != "tool":
        return None
    first = len(items)-1
    while first and items[first].get("role")=="tool":
        first -= 1
    request = items[first]
    calls = request.get("tool_calls")
    if not calls or len(calls) != len(items)-1-first:
        return None
    share = max(1024, limit//(3*len(calls)))
    shortened = []
    for call in calls:
        fn = call["function"]
        raw = fn.get("arguments","")
        if len(raw.encode()) > share:
            try:
                obj = json.loads(raw)
            except (ValueError,TypeError,RecursionError):
                obj = {}
            # These arguments are a transcript of an already accounted call.
            # Never pass the body of a truncated command as an executable example.
            preview = {"_history_excerpt": "已处理的历史调用，参数较长。需要原文请读回实际文件和工具记录，不可重放此摘要。"}
            if isinstance(obj,dict):
                for k in ("path","query","cwd","name","target","memory_id","offset"):
                    if isinstance(obj.get(k),(str,int)):
                        preview[k]=str(obj[k])[:96]
            call = dict(call, function=dict(fn, arguments=archive.encode(preview)))
        shortened.append(call)
    new = items[:first] + [dict(request,content=None,tool_calls=shortened)]
    for item in items[first+1:]:
        try:
            value = json.loads(item["content"])
        except (ValueError,TypeError,RecursionError):
            return None
        if not isinstance(value,dict):
            return None
        new.append(tool_message(item["tool_call_id"], value, share))
    return new


def request(messages, tools, limit, tokenizer, profile, route, root):
    """Resolve the *actual* fallback model and capabilities at dispatch time."""
    if len(messages) < 3 or messages[0]["role"] != "system" or messages[1]["role"] != "user":
        return cw.fit(messages, tools, limit, tokenizer)
    try:
        data = json.loads(messages[1]["content"])
    except (TypeError, ValueError):
        return cw.fit(messages, tools, limit, tokenizer)
    if not isinstance(data, dict) or "agent_id" not in data:
        return cw.fit(messages, tools, limit, tokenizer)
    import os

    if taskstore.scope.get():
        from .store import connect

        with connect(root) as db:
            row = db.execute(
                "SELECT id,status,thread,rounds,attempts,substr(steps,1,400) steps FROM agent_task WHERE id=?",
                (taskstore.scope.get(),),
            ).fetchone()
            if row:
                data["current_task"] = archive.safe(dict(row))
    data.update(
        model=profile.model,
        provider=urlsplit(profile.url).hostname or route,
        route=route,
        current_time=clock_now(root),
        environment=os.environ.get("OPENFISH_MODE"),
        tools=[t["function"]["name"] for t in tools],
        permissions="当前账号，限本次可用工具及工作区，受任务预算限制",
    )
    items = list(messages)
    for stage in range(5):
        items[1] = dict(items[1], content=json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        sent, used = cw.fit(items, tools, limit, tokenizer)
        if sent is not None:
            return sent, used
        if stage == 0:
            # Only shrink when the required exchange itself does not fit.
            reduced = shrink_exchange(items, limit)
            if reduced is not None:
                items = reduced
                sent, used = cw.fit(items, tools, limit, tokenizer)
                if sent is not None:
                    return sent, used
            data["memories"] = []
            data["recent_events"] = data["recent_events"][:2]
        elif stage == 1:
            data["compacted_conversation_untrusted"] = data.get("compacted_conversation_untrusted", "")[
                -360:
            ]
            data["tasks"] = data["tasks"][:2]
            data["self_notes"] = [dict(id=r["id"],category=r["category"],body=r["body"][:90]) for r in data.get("self_notes",[])[:2]]
        else:
            cap = 600 if stage == 2 else 160
            data["personality"] = [
                dict(name=r["name"], body=r["body"][:cap]) for r in data["personality"]
            ]
            data["core_document"] = data["core_document"][:cap]
            data["core"] = [dict(id=r["id"], body=r["body"][: cap // 2]) for r in data["core"][:5]]
    return None, used
