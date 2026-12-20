"""Deterministic, source-tagged episodic digests from locally completed chats."""

import re
from .store import remember


def consolidate(db):
    from . import context_window as cw
    if cw.enabled():
        return organize(db)
    owners = db.execute("""SELECT t.owner FROM turns t LEFT JOIN consolidation c ON c.owner=t.owner
        WHERE t.role='user' AND t.id>coalesce(c.upto,0)
        GROUP BY t.owner HAVING count(*)>=4 ORDER BY min(t.id) LIMIT 8""").fetchall()
    for (owner,) in owners:
        rows = db.execute(
            """SELECT id,body FROM turns WHERE owner=? AND role='user' AND
            id>coalesce((SELECT upto FROM consolidation WHERE owner=?),0) ORDER BY id LIMIT 4""",
            (owner, owner),
        ).fetchall()
        body = "对话摘录\n" + "\n".join("· " + r["body"][:160] for r in rows)
        remember(
            db,
            owner,
            "episodic",
            f"local-digest:turns:{rows[0]['id']}-{rows[-1]['id']}",
            body, provenance="task_event", actor="system",
        )
        db.execute(
            "INSERT OR REPLACE INTO consolidation VALUES(?,?)", (owner, rows[-1]["id"])
        )


def organize(db):
    """Batch explicit human statements into a sourced, non-authoritative index."""
    from . import layers
    owners=db.execute("""SELECT t.owner FROM turns t LEFT JOIN consolidation c ON c.owner=t.owner
        WHERE t.role='user' AND t.thread='main' AND t.id>coalesce(c.upto,0)
        GROUP BY t.owner HAVING count(*)>=12 ORDER BY min(t.id) LIMIT 8""").fetchall()
    for (owner,) in owners:
        rows=db.execute("""SELECT t.id,x.id eid,x.body FROM turns t JOIN experience_text x ON x.turn_id=t.id
           WHERE t.owner=? AND t.thread='main' AND x.kind='user' AND x.state!='legacy' AND
           t.id>coalesce((SELECT upto FROM consolidation WHERE owner=?),0) ORDER BY t.id LIMIT 12""",(owner,owner)).fetchall()
        if rows:
            # Reference the original words, never turn assistant claims into events.
            refs=[r["eid"] for r in rows if "[hidden]" not in r["body"] and "\n" not in r["body"]]
            if refs:
                mid=remember(db,owner,"episodic",f"local-digest:turns:{rows[0]['id']}-{rows[-1]['id']}",
                    "阶段对话索引 "+" ".join("#"+str(i) for i in refs),provenance="task_event",actor="system")
                layers.annotate(db,mid,1,category="summary",refs=refs,importance=25)
            upto=rows[-1]["id"]
        else:
            upto=db.execute("SELECT max(id) FROM turns WHERE owner=? AND thread='main'",(owner,)).fetchone()[0]
        db.execute("INSERT OR REPLACE INTO consolidation VALUES(?,?)",(owner,upto))


def relevant(db, owner, query, limit=4):
    """Literal SQLite substring matching, including Chinese bigrams."""
    terms = []
    for token in re.findall(r"[\u3400-\u9fff]+|[\w-]{2,}", query.lower()):
        parts = (
            [token]
            if not "\u3400" <= token[0] <= "\u9fff"
            else [token[i : i + 2] for i in range(max(1, len(token) - 1))]
        )
        terms.extend(t for t in parts if t not in terms)
        if len(terms) >= 8:
            break
    terms = terms[:8]
    score = "+".join("(instr(lower(body),?)>0)" for _ in terms) or "0"
    return [
        dict(row)
        for row in db.execute(
            f"""SELECT id,kind,source,body,provenance,version,created_at,updated_at,
            ({score}) AS score FROM memories
            WHERE owner=? AND deleted=0 AND score>0
            ORDER BY score DESC,(kind='core') DESC,id DESC LIMIT ?""",
            (*terms, owner, limit),
        )
    ]
