"""OneBot 11 HTTP POST private friend messages. Use fast reply."""

import hashlib
import hmac
import json
import os
import time
from .store import reject


def onebot(raw, signature, bot):
    secret = os.environ.get("OPENFISH_QQ_SECRET", "")
    if not bot or len(secret) < 24:
        reject(404, "Channel disabled")
    expected = "sha1=" + hmac.new(secret.encode(), raw, hashlib.sha1).hexdigest()
    if not hmac.compare_digest(expected, signature):
        reject(401, "Invalid gateway signature")
    try:
        event = json.loads(raw)
    except ValueError:
        reject(422, "Invalid event")
    if not isinstance(event, dict):
        reject(422, "Invalid event")
    if str(event.get("self_id")) != bot:
        reject(403, "Wrong bot")
    if (
        event.get("post_type") != "message"
        or event.get("message_type") != "private"
        or event.get("sub_type") != "friend"
    ):
        return None
    if type(event.get("time")) != int or abs(time.time() - event["time"]) > 120:
        reject(422, "Stale event")
    if type(event.get("message_id")) != int or type(event.get("user_id")) != int:
        reject(422, "Invalid identity")
    parts = event.get("message")
    if not isinstance(parts, list) or not all(
        isinstance(s, dict)
        and s.get("type") == "text"
        and isinstance(s.get("data"), dict)
        and isinstance(s["data"].get("text"), str)
        for s in parts
    ):
        return None
    text = "".join(s["data"]["text"] for s in parts)
    if not 1 <= len(text) <= 4096:
        reject(422, "Invalid message length")
    channel = f"qq:{bot}:{event['user_id']}"
    return channel, f"{channel}:{event['message_id']}", text
