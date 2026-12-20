"""Deterministic, owner-scoped memory lifecycles. No extra inference in ordinary chat."""

import json
import re
import time
from .store import reject, remember, revise

SELECT = """SELECT m.*,i.category,i.importance,i.event_at,i.refs,i.proposal,i.slot FROM memories m
 LEFT JOIN memory_info i ON i.mid=m.id AND i.version=m.version """
CATEGORIES = {
    "event",
    "preference",
    "knowledge",
    "experience",
    "task",
    "summary",
    "conversation",
    "opinion",
    "goal",
    "relationship",
    "agreement",
}


def info(db, mid, version):
    r = db.execute("SELECT * FROM memory_info WHERE mid=? AND version=?", (mid, version)).fetchone()
    return dict(r) if r else {}


def annotate(db, mid, version, *, task="", rollback=None, **changes):
    r = db.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
    old = info(db, mid, rollback or version - 1)
    refs = json.loads(old.get("refs", "[]"))
    if task and not rollback:
        refs = [
            x[0]
            for x in db.execute(
                """SELECT id FROM experience WHERE owner=? AND task=? AND
             kind IN ('user','task_start','tool_request','tool_execute','tool_result','artifact') ORDER BY id""",
                (r["owner"], task),
            )
        ] or refs
    refs = changes.get("refs", refs)
    category = changes.get(
        "category",
        old.get("category")
        or {"semantic": "knowledge", "episodic": "event"}.get(r["kind"], "conversation"),
    )
    importance = changes.get("importance", old.get("importance", 90 if r["kind"] == "core" else 45))
    stamp = changes.get("event_at", old.get("event_at"))
    if refs and (not stamp or task):
        event = db.execute(
            "SELECT at FROM experience WHERE owner=? AND id=?", (r["owner"], refs[0])
        ).fetchone()
        if event:
            stamp = event[0]
    db.execute(
        "INSERT OR REPLACE INTO memory_info VALUES(?,?,?,?,?,?,?,?,?)",
        (
            mid,
            version,
            category,
            importance,
            stamp,
            json.dumps(refs),
            changes.get("proposal", old.get("proposal", "")),
            changes.get("slot", old.get("slot", "")),
            r["kind"],
        ),
    )


def core(db, owner):
    rows = db.execute(
        SELECT
        + """WHERE m.owner=? AND m.deleted=0 AND m.kind='core'
        AND m.provenance NOT IN ('model_inference','external_data','legacy_unverified')
        ORDER BY i.importance DESC,m.updated_at DESC LIMIT 24""",
        (owner,),
    )
    result, left = [], 4800
    for r in rows:
        if left < 1:
            break
        body = r["body"][: min(left, 700)]
        left -= len(body)
        result.append(
            dict(
                id=r["id"],
                version=r["version"],
                body=body,
                refs=json.loads(r["refs"] or "[]"),
                partial=len(body) < len(r["body"]),
            )
        )
    return result


def capacity(db, owner, mid, body):
    count, length = db.execute(
        """SELECT count(*),coalesce(sum(length(body)),0) FROM memories
                 WHERE owner=? AND deleted=0 AND kind='core' AND id!=?""",
        (owner, mid),
    ).fetchone()
    if count >= 24 or len(body) > 700 or length + len(body) > 4800:
        reject(409, "核心记忆容量已满或单条超过 700 字，请先精简或移回长期库")


def manage(db, owner, mid, version, action, target=None):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")

    def load(i):
        r = db.execute(SELECT + "WHERE m.owner=? AND m.id=? AND m.deleted=0", (owner, i)).fetchone()
        if not r:
            reject(404, "没有这条记忆")
        if db.execute("SELECT 1 FROM life_revision WHERE mid=?", (i,)).fetchone():
            reject(409,"个体记录单独管理，请使用 /self")
        return r

    r = load(mid)
    if action not in ("pin", "unpin", "dismiss", "merge"):
        reject(422, "未知操作")
    body, refs = r["body"], json.loads(r["refs"] or "[]")
    if action == "merge":
        if not target or target == mid:
            reject(422, "请指定另一条要合并的记忆")
        t = load(target)
        if t["body"] not in body:
            body += "\n" + t["body"]
        if len(body) > 4000:
            reject(422, "合并内容过长")
        refs = sorted(set(refs + json.loads(t["refs"] or "[]")))
        revise(db, owner, target, t["version"], deleted=1, agent_managed=True)
    kind = {"pin": "core", "unpin": "semantic"}.get(action, r["kind"])
    if kind == "core":
        capacity(db, owner, mid, body)
    db.execute("UPDATE memories SET kind=? WHERE id=?", (kind, mid))
    if action in ("pin", "merge"):
        db.execute("UPDATE memories SET provenance='user_fact' WHERE id=?", (mid,))
    v = revise(db, owner, mid, version, body if action == "merge" else None, agent_managed=True)
    db.execute("UPDATE versions SET action=? WHERE id=? AND version=?", (action, mid, v))
    annotate(
        db,
        mid,
        v,
        refs=refs,
        proposal="dismissed" if action == "dismiss" else "",
        importance=90 if kind == "core" else min(r["importance"] or 50, 75),
    )
    return v


def extract(db, owner, text, eid, thread):
    """Only direct first-person declarations. Never mine tool output or assistant prose."""
    if (
        thread != "main"
        or len(text) > 500
        or "[hidden]" in text
        or "\n" in text
        or re.search(r"[?？]|https?://", text)
    ):
        return
    text = re.sub(r"^【QQ 语音转写】", "", text.strip())
    explicit = re.match(r"^(?:请|帮我|一定要)?(?:长期|永远)?记住[，,：: ]*", text)
    fact = text[explicit.end() :] if explicit else text
    correction = re.match(r"^(?:纠正一下|更正|纠正|改一下|更新|其实|以后|现在)[，,：: ]*", fact)
    if correction:
        fact = fact[correction.end() :]
    if not fact:
        return
    category, slot = "conversation", ""
    pref = re.fullmatch(r"我(?:现在)?最喜欢的([一-龥]{1,10})是[^。！？]{1,60}[。！!]?", fact)
    if pref:
        category = "preference"
        slot = "favorite-color" if pref[1] == "颜色" else "favorite-" + pref[1]
    elif re.match(
        r"^我(?:现在|最|更|一直|不再|不|以后|很|特别|的)?(?:喜欢|爱吃|讨厌|偏好|爱喝|不喜欢)", fact
    ):
        category = "preference"
        if re.fullmatch(
            r"我(?:现在|最|更|一直|以后|特别)?喜欢(?:的颜色是)?[一-龥]{1,5}色[。！!]?", fact
        ):
            slot = "favorite-color"
    elif re.match(r"^(?:我的(?:长期)?目标是|我打算长期)", fact):
        category = "goal"
    elif re.match(r"^(?:我们约定|说好了)", fact):
        category = "agreement"
    elif re.fullmatch(r"(?:我叫|请叫我|叫我|我的名字是).{1,24}", fact):
        category, slot = "relationship", "preferred-name"
    elif not explicit:
        return
    key = fact.rstrip(" 。！!")
    existing = db.execute(
        SELECT
        + """WHERE m.owner=? AND m.deleted=0 AND m.provenance='user_fact'
        AND (rtrim(m.body,' 。！!')=? OR (?!='' AND i.slot=?)) ORDER BY (m.kind='core') DESC,m.updated_at DESC LIMIT 1""",
        (owner, key, slot, slot),
    ).fetchone()
    if existing and existing["body"].rstrip(" 。！!") == key:
        refs = json.loads(existing["refs"] or "[]")
        if eid not in refs:
            db.execute(
                "UPDATE memory_info SET refs=? WHERE mid=? AND version=?",
                (json.dumps((refs + [eid])[-32:]), existing["id"], existing["version"]),
            )
        return
    if (
        existing
        and slot
        and (correction or explicit or "现在" in fact or slot == "preferred-name" or "最喜欢" in fact)
    ):
        mid = existing["id"]
        if existing["kind"] == "core":
            from fastapi import HTTPException

            try:
                capacity(db, owner, mid, fact)
            except HTTPException:
                # Keep a correction available even when the core is full.
                db.execute("UPDATE memories SET kind='semantic' WHERE id=?", (mid,))
        v = revise(db, owner, mid, existing["version"], fact, agent_managed=True)
    else:
        prior = db.execute(
            SELECT
            + """WHERE m.owner=? AND m.deleted=0 AND m.provenance='model_inference'
             AND NOT EXISTS(SELECT 1 FROM life_revision s WHERE s.mid=m.id)
             AND m.body=? AND EXISTS(SELECT 1 FROM json_each(i.refs) WHERE value=?)""",
            (owner, fact, eid),
        ).fetchone()
        if prior:
            mid = prior["id"]
            v = revise(db, owner, mid, prior["version"], fact, actor="user", agent_managed=True)
        else:
            mid = remember(db, owner, "semantic", "direct:" + str(eid), fact, actor="user")
            v = 1
    annotate(
        db,
        mid,
        v,
        refs=[eid],
        slot=slot,
        event_at=time.time(),
        category=category,
        importance=90 if explicit else 70,
        proposal="pending" if not existing or existing["kind"] != "core" else "",
    )

    if re.match(r"^(?:请|帮我)?(?:长期|永远)记住", text) and (
        not existing or existing["kind"] != "core"
    ):
        from fastapi import HTTPException

        try:
            manage(db, owner, mid, v, "pin")
        except HTTPException as exc:
            if exc.status_code != 409:
                raise


def search_condition(db, q):
    if len(q) >= 3 and db.execute("SELECT 1 FROM sqlite_master WHERE name='note_fts'").fetchone():
        return "m.id IN (SELECT rowid FROM note_fts WHERE note_fts MATCH ?)", '"' + q.replace(
            '"', '""'
        ) + '"'
    return "instr(lower(m.body),lower(?))>0", q


def relevant(db, owner, query, limit=6):
    from .consolidate import relevant as matches

    items = []
    for r in matches(db, owner, query, limit * 3):
        if r["kind"] == "core" or db.execute("SELECT 1 FROM life_revision WHERE mid=?", (r["id"],)).fetchone():
            continue
        data = info(db, r["id"], r["version"])
        items.append({**r, **data, "refs": json.loads(data.get("refs", "[]"))})
        if len(items) >= limit:
            break
    return items


def task_result(db, owner, tid, thread):
    if thread == "main":
        return
    evidence = db.execute(
        """SELECT id,kind,state,meta FROM experience WHERE owner=? AND task=? AND
              kind IN ('artifact','tool_result','task_start') ORDER BY id""",
        (owner, tid),
    ).fetchall()
    report = []
    for e in evidence:
        meta = json.loads(e["meta"])
        if e["kind"] == "artifact":
            report.append("已核验 " + meta.get("path", ""))
        elif e["kind"] == "tool_result":
            report.append(f"{meta.get('name', '')} {e['state']} #{e['id']}")
    if not report:
        return
    body = "任务 " + tid + " 执行记录\n" + "\n".join(report[-12:])
    mid = remember(db, owner, "episodic", "task:" + tid, body, "task_event", actor="system", task_id=tid)
    annotate(db, mid, 1, category="task", refs=[e["id"] for e in evidence], importance=60)
