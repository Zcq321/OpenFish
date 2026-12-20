"""Explicitly enrolled local greetings, delivered at most once per UTC date."""

import datetime as dt
from fastapi import Depends
from pydantic import BaseModel, Field, ConfigDict
from .store import connect, UTC


class Greeting(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    hour: int = Field(ge=0, le=23)
    body: str = Field(min_length=1, max_length=500)
    enabled: bool = True


def deliver(db, now, quiet,local=None):
    local=local or dt.datetime.fromtimestamp(now,UTC)
    day=local.date().isoformat()
    hour=local.hour
    for row in db.execute(
        "SELECT * FROM greetings WHERE enabled=1 AND hour=? AND last_day!=?",
        (hour, day),
    ).fetchall():
        if not quiet:
            nid = f"greeting:{row['owner']}:{day}"
            db.execute(
                "INSERT OR IGNORE INTO notices(id,owner,body,created) VALUES(?,?,?,?)",
                (nid, row["owner"], row["body"], now),
            )
            from .archive import notice
            notice(db,row["owner"],nid,row["body"],now)
        db.execute("UPDATE greetings SET last_day=? WHERE owner=?", (day, row["owner"]))


def install(app, root, registry, chat_user):
    @app.get("/api/greeting")
    def get(owner=Depends(chat_user)):
        with connect(root) as db:
            r = db.execute(
                "SELECT hour,body,enabled FROM greetings WHERE owner=?", (owner,)
            ).fetchone()
        return (
            dict(r)
            if r
            else {"enabled": False, "hour": 9, "body": "早上好，今天想一起做点什么？"}
        )

    @app.put("/api/greeting")
    def put(g: Greeting, owner=Depends(chat_user)):
        with connect(root) as db:
            db.execute(
                """INSERT INTO greetings VALUES(?,?,?,?,'') ON CONFLICT(owner) DO UPDATE SET
                         hour=excluded.hour,body=excluded.body,enabled=excluded.enabled""",
                (owner, g.hour, g.body, int(g.enabled)),
            )
        return {"saved": True}
