"""Telegram Bot API private incoming webhook with inline sendMessage response."""

import hmac
import os
import time
from fastapi import Depends, Request
from pydantic import BaseModel, Field, ConfigDict
from .store import connect, reject, record
from .core import chat
from . import database
from .store import claim_event


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    user_id: int = Field(gt=0, le=2**52)
    owner: str = Field(pattern="^[a-zA-Z0-9_-]{1,64}$")


def install(app, root, registry, admin):
    @app.post("/api/admin/telegram/bind")
    def bind(b: Binding, user=Depends(admin)):
        instance = os.environ.get("OPENFISH_TELEGRAM_ID", "")
        if not instance.isdecimal():
            reject(409, "Set Telegram bot ID first")
        with connect(root) as db:
            if not db.execute(
                "SELECT 1 FROM identities WHERE owner=? AND role='chat'", (b.owner,)
            ).fetchone():
                reject(404, "Unknown owner")
            channel = f"telegram:{instance}:{b.user_id}"
            if not db.execute(
                "INSERT OR IGNORE INTO bindings VALUES(?,?)", (channel, b.owner)
            ).rowcount:
                reject(409, "Already bound")
            record(db, "telegram_bound")
        return {"channel": channel}

    @app.post("/api/telegram")
    async def incoming(req: Request):
        secret = os.environ.get("OPENFISH_TELEGRAM_SECRET", "")
        instance = os.environ.get("OPENFISH_TELEGRAM_ID", "")
        if len(secret) < 24 or not instance.isdecimal():
            reject(404, "Channel disabled")
        if not hmac.compare_digest(
            secret, req.headers.get("x-telegram-bot-api-secret-token", "")
        ):
            reject(401, "Invalid webhook token")
        try:
            event = await req.json()
        except ValueError:
            reject(422, "Invalid event")
        if not isinstance(event, dict):
            reject(422, "Invalid event")
        msg = event.get("message")
        if not isinstance(msg, dict):
            return {}
        sender, room = msg.get("from"), msg.get("chat")
        if (
            not isinstance(sender, dict)
            or not isinstance(room, dict)
            or room.get("type") != "private"
            or sender.get("is_bot") is not False
        ):
            return {}
        uid = sender.get("id")
        if (
            type(uid) != int
            or uid != room.get("id")
            or type(event.get("update_id")) != int
        ):
            reject(422, "Invalid event identity")
        if type(msg.get("date")) != int or abs(time.time() - msg["date"]) > 120:
            reject(422, "Stale event")
        text = msg.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= 4096:
            return {}
        channel = f"telegram:{instance}:{uid}"
        owner=await database.call(claim_event,root,channel,f"tg:{instance}:{event['update_id']}")
        if owner is None:return {}
        result=await chat(root,registry,owner,text,source="telegram")
        return {"method": "sendMessage", "chat_id": uid, "text": result["reply"][:4096]}
