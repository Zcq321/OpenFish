from . import database
import asyncio
import os
from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field
from . import engine, taskstore as ts
from .store import connect, record, reject, settings


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    freeze_id: str = Field(pattern="^[a-f0-9]{32}$")
    reviewed: bool


def install(app, root, registry, chat_user, admin, Chat):
    @app.get("/api/tasks")
    def tasks(brief: bool = False, owner=Depends(chat_user)):
        from . import archive
        prompt = "substr(prompt,1,180) AS prompt" if brief else "prompt"
        with connect(root) as db:
            return [
                archive.safe(dict(r))
                for r in db.execute(
                    f"SELECT id,{prompt},status,rounds,attempts,created,deadline,reason,proposal FROM agent_task WHERE owner=? ORDER BY created DESC LIMIT 40",
                    (owner,),
                )
            ]

    @app.get("/api/tasks/{tid}")
    def task(tid: str, owner=Depends(chat_user)):
        return ts.fetch(root, owner, tid)

    @app.get("/api/tasks/{tid}/progress")
    def progress_report(tid: str, owner=Depends(chat_user)):
        from . import progress
        return progress.snapshot(root, owner, tid)

    @app.post("/api/tasks", status_code=202)
    async def start(m: Chat, owner=Depends(chat_user)):
        selection = ""
        if os.environ.get("OPENFISH_MODE") == "linux-agent":
            from .commands import get_selection
            selection = await database.call(get_selection, root, owner)
        import secrets
        from . import context_window as cw
        tid = secrets.token_hex(12)
        thread = "task_"+tid if cw.enabled() else "main"
        tid = await database.call(ts.create, root, owner, m.text, m.task, tid, thread=thread,selection=selection)

        async def execute():
            try:
                await engine.drive(root, registry, owner, tid)
            except Exception:
                pass  # drive records the terminal state; HTTP receipt is already returned.

        job = asyncio.create_task(execute())
        app.state.background.add(job)
        job.add_done_callback(app.state.background.discard)
        return {"task_id": tid}

    @app.post("/api/tasks/{tid}/cancel")
    async def cancel(tid: str, owner=Depends(chat_user)):
        return await engine.cancel(root, owner, tid)

    @app.post("/api/tasks/{tid}/pause")
    async def pause(tid: str, owner=Depends(chat_user)):
        return await engine.pause(root, owner, tid)

    @app.post("/api/tasks/{tid}/resume")
    async def resume(tid: str, owner=Depends(chat_user)):
        return await engine.resume(root, registry, owner, tid)

    @app.post("/api/proposals/{pid}/decline")
    def decline(pid: str, owner=Depends(chat_user)):
        with connect(root) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(
                "DELETE FROM pending WHERE id=? AND owner=?", (pid, owner)
            ).rowcount:
                reject(404, "Unknown proposal")
            db.execute(
                "UPDATE agent_task SET status='cancelled',reason='Approval declined' WHERE owner=? AND proposal=? AND status='waiting'",
                (owner, pid),
            )
            record(db, "approval_declined")
        return {"ok": True}

    @app.post("/api/admin/unfreeze")
    def unfreeze(m: Review, user=Depends(admin)):
        with connect(root) as db:
            db.execute("BEGIN IMMEDIATE")
            cfg = settings(db)
            if (
                not m.reviewed
                or not cfg.get("billing_frozen")
                or m.freeze_id != cfg.get("freeze_id")
            ):
                reject(409, "Review current incident before unfreezing")
            db.execute("UPDATE settings SET v='false' WHERE k='billing_frozen'")
            record(db, "billing_reviewed", m.freeze_id)
        return {"ok": True}
