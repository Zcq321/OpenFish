"""Small authenticated projections for history and memory. No new service or index daemon."""

import json
import contextlib
import sqlite3

from fastapi import Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from . import archive, context_window as cw, database, layers
from .store import connect, reject


class Management(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: str = Field(max_length=16)
    version: int = Field(gt=0, le=2**31)
    target: int | None = Field(default=None, gt=0, le=2**63 - 1)


class Similar(BaseModel):
    q: str = Field(min_length=1, max_length=256)
    since: int = Field(default=0, ge=0, le=9999999999)
    until: int = Field(default=0, ge=0, le=9999999999)
    before: int = Field(default=0, ge=0, le=2**63 - 1)
    task: str = Field(default="", max_length=128)
    kind: str = Field(default="", max_length=64)
    source: str = Field(default="", max_length=64)
    thread: str = Field(default="", max_length=128)


def export(root, owner, section):
    """One consistent SQLite read snapshot, constant Python working set."""
    with contextlib.closing(sqlite3.connect(root / "openfish.sqlite", check_same_thread=False)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if section == "timeline":
            queries = [("L4", "SELECT * FROM experience_text WHERE owner=? ORDER BY id")]
        elif section == "identity":
            queries = [("L0", "SELECT * FROM persona_versions WHERE owner=? ORDER BY name,version")]
        else:
            queries = [
                ("L1/L3", layers.SELECT + "WHERE m.owner=? ORDER BY m.id"),
                (
                    "revision",
                    """SELECT v.*,i.refs,i.category,i.importance,i.event_at,i.memory_kind,s.phase,s.why FROM versions v LEFT JOIN life_revision s ON v.id=s.mid AND v.version=s.version
                      JOIN memories m ON m.id=v.id LEFT JOIN memory_info i ON i.mid=v.id AND i.version=v.version
                      WHERE m.owner=? ORDER BY v.id,v.version""",
                ),
                ("L2", "SELECT thread,upto,summary FROM context_session WHERE owner=?"),
            ]
        for tag, sql in queries:
            for r in db.execute(sql, (owner,)):
                item = dict(r)
                if "meta" in item:
                    item["meta"] = json.loads(item["meta"])
                yield (archive.encode({"layer": tag, **item}) + "\n").encode()


def install(app, root, registry, chat_user):
    if not cw.enabled():
        return

    @app.get("/api/self")
    def introspect(owner=Depends(chat_user)):
        from . import life
        with connect(root) as db:
            return life.view(db,owner)

    @app.get("/api/self/{mid}")
    def perspective(mid:int,owner=Depends(chat_user)):
        from . import life
        with connect(root) as db:
            return life.history(db,owner,mid)

    @app.get("/api/archive")
    def history(
        q: str = Query("", max_length=256),
        kind: str = "",
        task: str = "",
        thread: str = "",
        source: str = "",
        since: int = Query(0, ge=0, le=9999999999),
        until: int = Query(0, ge=0, le=9999999999),
        before: int = Query(0, ge=0, le=2**63 - 1),
        owner=Depends(chat_user),
    ):
        with connect(root) as db:
            return archive.search(
                db,
                owner,
                q,
                kind=kind,
                task=task,
                thread=thread,
                source=source,
                since=since,
                until=until,
                before=before,
            )

    @app.get("/api/export/{section}")
    def download(section: str, owner=Depends(chat_user)):
        if section not in {"timeline", "memories", "identity"}:
            reject(404, "Unknown export")
        # A synchronous StreamingResponse can change worker threads between chunks.
        # Use a single producer connection, not a per-thread database lane.
        return StreamingResponse(
            export(root, owner, section),
            media_type="application/x-ndjson",
            headers={
                "Content-Disposition": f'attachment; filename="openfish-{section}.jsonl"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/archive/semantic")
    async def similar(req: Similar, owner=Depends(chat_user)):
        from .media import media_call, cosine

        def candidates(root):
            with connect(root) as db:
                return archive.search(db, owner, limit=24, **req.model_dump(exclude={"q"}))

        rows = await database.call(candidates, root)
        if not rows:
            return []
        vec = await media_call(
            root, registry, "embedding", [req.q] + [r["body"] or r["kind"] for r in rows]
        )
        return sorted(
            [r | {"score": cosine(vec[0], v)} for r, v in zip(rows, vec[1:])],
            key=lambda r: r["score"],
            reverse=True,
        )

    @app.get("/api/archive/{eid}")
    def original(eid: int, offset: int = Query(0, ge=0, le=2**31), owner=Depends(chat_user)):
        if not 0 < eid < 2**63:
            reject(404, "Unknown event")
        with connect(root) as db:
            return archive.read(db, owner, eid, offset)

    @app.delete("/api/archive/{eid}")
    def erase(eid: int, confirm: int = 0, owner=Depends(chat_user)):
        if not 0 < eid < 2**63 or confirm != eid:
            reject(422, "Confirm event id")
        with connect(root) as db:
            return {"removed": archive.erase(db, owner, eid)}

    @app.post("/api/memory/{mid}/manage")
    def update(mid: int, req: Management, owner=Depends(chat_user)):
        if not 0 < mid < 2**63:
            reject(404, "Unknown memory")
        with connect(root) as db:
            return {"version": layers.manage(db, owner, mid, req.version, req.action, req.target)}

    @app.get("/api/layers")
    def catalog(
        q: str = Query("", max_length=256),
        layer: str = "",
        since: int = Query(0, ge=0, le=9999999999),
        until: int = Query(0, ge=0, le=9999999999),
        offset: int = Query(0, ge=0, le=2**31),
        owner=Depends(chat_user),
    ):
        where = ["m.owner=?", "m.deleted=?"]
        params = [owner, int(layer == "deleted")]
        if layer == "core":
            where.append("m.kind='core'")
        elif layer == "long":
            where.append("m.kind!='core'")
        elif layer == "pending":
            where.append("i.proposal='pending'")
        for expr, ts in ((">=", since), ("<", until)):
            if ts:
                where.append("coalesce(i.event_at,m.created_at)" + expr + "?")
                params.append(ts)
        with connect(root) as db:
            cond, term = layers.search_condition(db, q)
            where.append(cond)
            params.append(term)
            return [
                dict(r)
                for r in db.execute(
                    layers.SELECT
                    + " WHERE "
                    + " AND ".join(where)
                    + " ORDER BY (m.kind='core') DESC,m.updated_at DESC,m.id DESC LIMIT 50 OFFSET ?",
                    (*params, offset),
                )
            ]
