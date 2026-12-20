"""Outbound private messages through an explicitly configured OneBot 11 API."""
import asyncio
import base64
import logging
import os
from urllib.parse import urlsplit

import httpx

from .store import connect

LOG = logging.getLogger("uvicorn.error")


def _endpoint():
    value = os.environ.get("OPENFISH_ONEBOT_API", "").rstrip("/")
    u = urlsplit(value)
    local_http = u.hostname in ("localhost", "127.0.0.1", "::1") and u.scheme == "http"
    if not u.hostname or not (u.scheme == "https" or local_http) or u.username or u.password or u.query or u.fragment:
        raise RuntimeError("Set OPENFISH_ONEBOT_API to HTTPS or a loopback HTTP OneBot endpoint")
    return value


def bound_user(root, owner):
    with connect(root) as db:
        rows = db.execute("SELECT channel FROM bindings WHERE owner=? AND channel LIKE 'qq:%'", (owner,)).fetchall()
    if len(rows) != 1:
        raise RuntimeError("QQ push needs exactly one QQ account bound to this identity")
    try:
        return int(rows[0][0].rsplit(":", 1)[1])
    except (ValueError, IndexError):
        raise RuntimeError("Bound QQ identity is invalid") from None


async def send_private(root, owner, text: str, image: bytes | None = None, mime="image/png",
                       file: str | None = None, filename: str | None = None):
    """Send a private message, optionally carrying an image or a file.

    ``file`` is a path rather than bytes: QQ accepts files far larger than the
    1.5 MB image limit and the official transport uploads those in chunks, so
    the bytes must not be pulled into memory here.
    """
    from .qq_official import CLIENTS, recipient

    official = CLIENTS.get(root)
    LOG.info("send_private: official=%s bound=%s", bool(official), bool(official and official.ready))
    if official:
        openid = await asyncio.to_thread(recipient, root, owner, official.appid)
        if openid:
            if not official.ready:
                raise RuntimeError("Official QQ gateway is not ready")
            return await official.send(openid, text[:1600], image=image, file=file,
                                       filename=filename)
    endpoint = _endpoint()
    user_id = bound_user(root, owner)
    message = []
    if text:
        message.append({"type": "text", "data": {"text": text[:1800]}})
    if image is not None:
        if len(image) > 1_500_000 or mime not in ("image/png", "image/jpeg"):
            raise RuntimeError("Only PNG/JPEG images up to 1.5 MB are supported")
        message.append({"type": "image", "data": {"file": "base64://" + base64.b64encode(image).decode("ascii")}})
    if file is not None:
        from pathlib import Path

        path = Path(file)
        payload = path.read_bytes()
        if len(payload) > 30_000_000:
            raise RuntimeError("OneBot file uploads are limited to 30 MB")
        segment = {"type": "file",
                   "data": {"file": "base64://" + base64.b64encode(payload).decode("ascii")}}
        if filename:
            segment["data"]["name"] = filename
        message.append(segment)
    if not message:
        raise RuntimeError("Message is empty")
    headers = {"Authorization": "Bearer " + os.environ["OPENFISH_ONEBOT_TOKEN"]} if os.environ.get("OPENFISH_ONEBOT_TOKEN") else {}
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=3), trust_env=False, follow_redirects=False) as client:
        response = await client.post(endpoint + "/send_private_msg", json={"user_id": user_id, "message": message}, headers=headers)
        response.raise_for_status()
        result = response.json()
    if not isinstance(result, dict) or result.get("status") not in ("ok", None) or result.get("retcode", 0) != 0:
        raise RuntimeError("OneBot rejected the private message")
    return {"sent": True, "user_id": user_id, "message_id": result.get("data", {}).get("message_id")}