"""Official QQ Bot private transport. Only paired owners may invoke the agent."""
import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from fastapi import HTTPException

from . import database
from .attachments import file_digests
from .store import claim_event, connect, digest, record

API = "https://api.sgroup.qq.com"
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
OPENID = re.compile(r"[A-Za-z0-9_-]{1,128}")
INTENTS = 1 << 25
LOG = logging.getLogger("uvicorn.error")
CLIENTS = {}
# The platform refuses a direct base64 upload above 5 MB; larger files take
# the chunked path. The default block size matches the one it hands back.
DIRECT_UPLOAD_LIMIT = 5 * 1024 * 1024
DEFAULT_BLOCK_SIZE = 5 * 1024 * 1024
# Formats QQ renders inline instead of as a downloadable card.
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def config():
    appid = os.environ.get("OPENFISH_QQ_APP_ID", "").strip()
    secret = os.environ.get("OPENFISH_QQ_APP_SECRET", "").strip()
    if not (appid or secret):
        return None
    if not re.fullmatch(r"\d{1,20}", appid) or not 8 <= len(secret) <= 512:
        raise RuntimeError("Invalid official QQ bot configuration")
    return appid, secret


def initialize(root):
    with connect(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS qq_pairing(
            appid TEXT PRIMARY KEY, owner TEXT NOT NULL, code_hash TEXT NOT NULL, expires INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS qq_sessions(
            channel TEXT PRIMARY KEY, owner TEXT NOT NULL, thread TEXT NOT NULL)""")


def issue_pairing(root, appid, owner="personal"):
    code = secrets.token_urlsafe(18)
    expires = int(time.time()) + 900
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM qq_pairing WHERE expires<=?", (int(time.time()),))
        db.execute("INSERT OR REPLACE INTO qq_pairing VALUES(?,?,?,?)",
                   (appid, owner, digest(code), expires))
        record(db, "qq_pairing_issued")
    return {"code": code, "expires": expires}


def redeem_pairing(root, appid, openid, code):
    if not OPENID.fullmatch(openid) or not OPENID.fullmatch(code):
        return False
    channel = f"qqofficial:{appid}:{openid}"
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT owner,code_hash,expires FROM qq_pairing WHERE appid=?", (appid,)).fetchone()
        if not row or row["expires"] <= time.time() or not hmac.compare_digest(row["code_hash"], digest(code)):
            return False
        prior = db.execute("SELECT owner FROM bindings WHERE channel=?", (channel,)).fetchone()
        if prior and prior[0] != row["owner"]:
            return False
        db.execute("DELETE FROM bindings WHERE owner=? AND channel LIKE ?", (row["owner"], f"qqofficial:{appid}:%"))
        db.execute("INSERT INTO bindings VALUES(?,?)", (channel, row["owner"]))
        db.execute("DELETE FROM qq_pairing WHERE appid=?", (appid,))
        record(db, "qq_paired")
    return True


def recipient(root, owner, appid):
    with connect(root) as db:
        rows = db.execute("SELECT channel FROM bindings WHERE owner=? AND channel LIKE ?",
                          (owner, f"qqofficial:{appid}:%")).fetchall()
    if len(rows) != 1:
        return None
    openid = rows[0][0].rsplit(":", 1)[1]
    return openid if OPENID.fullmatch(openid) else None


def active_thread(root, owner, channel):
    with connect(root) as db:
        row = db.execute(
            "SELECT thread FROM qq_sessions WHERE channel=? AND owner=?",
            (channel, owner),
        ).fetchone()
    return row[0] if row else "main"


def session_rows(root, owner, channel):
    from .context_window import enabled
    current = "main" if enabled() else active_thread(root, owner, channel)
    with connect(root) as db:
        rows = [dict(row) for row in db.execute(
            """SELECT thread,
                      (SELECT substr(first.body,1,64) FROM turns AS first
                       WHERE first.owner=turns.owner AND first.thread=turns.thread
                         AND first.role='user' ORDER BY first.id LIMIT 1) AS title,
                      max(id) AS last_id
               FROM turns WHERE owner=? AND role='user'
               GROUP BY thread ORDER BY last_id DESC LIMIT 15""",
            (owner,),
        )]
    if not any(row["thread"] == current for row in rows):
        rows.insert(0, {"thread": current, "title": "（当前会话暂无消息）", "last_id": 0})
    return rows[:15], current


def switch_thread(root, owner, channel, key):
    rows, current = session_rows(root, owner, channel)
    key = key.strip()
    if key.isdecimal():
        index = int(key) - 1
        target = rows[index]["thread"] if 0 <= index < len(rows) else ""
    else:
        matches = [row["thread"] for row in rows
                   if row["thread"] == key or row["thread"].startswith(key)]
        target = matches[0] if len(matches) == 1 else ""
    if not target:
        return None, current
    with connect(root) as db:
        exists = target == "main" or db.execute(
            "SELECT 1 FROM turns WHERE owner=? AND thread=? LIMIT 1",
            (owner, target),
        ).fetchone()
        if not exists:
            return None, current
        from .context_window import enabled
        if enabled():
            return target,current
        db.execute(
            """INSERT INTO qq_sessions(channel,owner,thread) VALUES(?,?,?)
               ON CONFLICT(channel) DO UPDATE SET owner=excluded.owner,thread=excluded.thread""",
            (channel, owner, target),
        )
    return target, current


def format_sessions(root, owner, channel):
    rows, current = session_rows(root, owner, channel)
    from .context_window import enabled
    lines = ["历史会话 · /switch 编号 回看，日常消息统一进入主对话" if enabled() else "最近会话（用 /switch 编号 切换）："]
    for index, row in enumerate(rows, 1):
        title = " ".join((row["title"] or "新会话").split())[:48]
        marker = " · 当前" if row["thread"] == current else ""
        lines.append(f"{index}. {title or '新会话'}{marker} · ID {row['thread']}")
    return "\n".join(lines)


def chat_event(event):
    if event.get("t") != "C2C_MESSAGE_CREATE" or not isinstance(event.get("d"), dict):
        return None
    data = event["d"]
    author = data.get("author")
    if not isinstance(author, dict) or author.get("bot"):
        return None
    openid, mid, content = author.get("user_openid"), data.get("id"), data.get("content", "")
    if content is None:
        content = ""
    if not isinstance(openid, str) or not OPENID.fullmatch(openid):
        return None
    if not isinstance(mid, str) or not 1 <= len(mid) <= 512:
        return None
    if not isinstance(content, str) or len(content) > 4096:
        return None
    files = data.get("attachments")
    assets = tuple(part for part in files[:4] if isinstance(part, dict)) if isinstance(files, list) else ()
    if not (content.strip() or assets):
        return None
    return openid, mid, content.strip(), assets


def record_media(root, event, detail=""):
    with connect(root) as db:
        record(db, "qq_" + event, detail)


class Reconnect(Exception):
    pass


class OfficialBot:
    def __init__(self, root, registry, appid, secret):
        self.root, self.registry, self.appid = root, registry, appid
        self.secret = secret
        self.token, self.expires = "", 0
        self.token_lock = asyncio.Lock()
        self.session_id, self.sequence = None, None
        self.pending = set()
        self.ready = False
        self.http = None

    async def access_token(self):
        async with self.token_lock:
            if time.monotonic() >= self.expires:
                async with self.http.post(TOKEN_URL, json={"appId": self.appid, "clientSecret": self.secret}, allow_redirects=False) as response:
                    response.raise_for_status()
                    obj = await response.json()
                token = obj.get("access_token")
                if not isinstance(token, str) or not token:
                    raise ValueError("QQ token unavailable")
                self.token = token
                self.expires = time.monotonic() + max(1, int(obj["expires_in"]) - 60)
            return self.token

    async def api(self, method, route, payload=None):
        token = await self.access_token()
        async with self.http.request(method, API + route, headers={"Authorization": "QQBot " + token}, json=payload, allow_redirects=False) as response:
            if response.status == 401:
                self.expires = 0
            response.raise_for_status()
            return await response.json()

    async def upload_file(self, openid, path, filename, file_type=4):
        """Upload a file to the private media endpoint and return its file_info.

        Small files go up as one base64 body. The platform refuses direct
        uploads above 5 MB, so anything larger uses the chunked flow:
        upload_prepare hands back an upload id, the block size and one
        presigned URL per chunk, each chunk is PUT to its URL and confirmed
        with upload_part_finish, and the merge is the upload endpoint again
        carrying the upload id.
        """
        path = Path(path)
        size = path.stat().st_size
        if size <= DIRECT_UPLOAD_LIMIT:
            payload = {
                "file_type": file_type,
                "file_data": base64.b64encode(path.read_bytes()).decode("ascii"),
                "srv_send_msg": False,
            }
            if file_type == 4:
                payload["file_name"] = filename
            upload = await self.api("POST", f"/v2/users/{openid}/files", payload)
            info = upload.get("file_info")
            if not isinstance(info, str) or not info:
                raise ValueError("QQ media reference missing")
            return info
        md5, sha1 = file_digests(path)
        md5_10m, _ = file_digests(path, limit=10002432)
        prepare = await self.api("POST", f"/v2/users/{openid}/upload_prepare", {
            "file_type": file_type,
            "file_size": str(size),
            "file_name": filename,
            "md5": md5,
            "sha1": sha1,
            "md5_10m": md5_10m,
        })
        upload_id = prepare.get("upload_id")
        parts = prepare.get("parts") or []
        if not isinstance(upload_id, str) or not upload_id or not parts:
            raise ValueError("QQ upload preparation failed")
        block = int(prepare.get("block_size") or DEFAULT_BLOCK_SIZE)
        with open(path, "rb") as fh:
            for part in sorted(parts, key=lambda p: int(p.get("index", 0))):
                index = int(part.get("index", 0))
                url = part.get("presigned_url")
                if not isinstance(url, str) or not url:
                    raise ValueError("QQ upload part is missing its URL")
                fh.seek(index * block)
                chunk = fh.read(block)
                async with self.http.request("PUT", url, data=chunk,
                                             headers={"Content-Type": "application/octet-stream"},
                                             allow_redirects=False) as response:
                    if response.status >= 400:
                        raise ValueError(f"QQ rejected upload chunk {index}")
                await self.api("POST", f"/v2/users/{openid}/upload_part_finish", {
                    "upload_id": upload_id,
                    "part_index": index,
                    "block_size": str(len(chunk)),
                    "md5": hashlib.md5(chunk).hexdigest(),
                })
        upload = await self.api("POST", f"/v2/users/{openid}/files", {
            "file_type": file_type,
            "upload_id": upload_id,
        })
        info = upload.get("file_info")
        if not isinstance(info, str) or not info:
            raise ValueError("QQ media reference missing")
        return info

    async def send(self, openid, text="", *, mid=None, seq=1, image=None, voice=None,
                   file=None, filename=None):
        if not OPENID.fullmatch(openid):
            raise ValueError("Invalid QQ identity")
        if image is not None and voice is not None:
            raise ValueError("One media item per QQ message")
        asset = image if image is not None else voice
        if file is not None:
            # A file is its own message kind: QQ shows a downloadable card for
            # it and the pictures go up as images so they render inline.
            if asset is not None:
                raise ValueError("One media item per QQ message")
            file_type = 1 if Path(filename or "").suffix.lower() in IMAGE_SUFFIXES else 4
            info = await self.upload_file(openid, file, filename or Path(file).name, file_type)
            payload = {"msg_type": 7, "media": {"file_info": info}}
            if text.strip():
                payload["content"] = text
        elif asset is not None:
            if not 0 < len(asset) <= 1_500_000:
                raise ValueError("Media size exceeds the upload limit")
            if voice is not None and not voice.startswith(b"\x02#!SILK_V3"):
                raise ValueError("QQ voice must be Tencent SILK")
            upload = await self.api("POST", f"/v2/users/{openid}/files", {
                "file_type": 1 if image is not None else 3,
                "file_data": base64.b64encode(asset).decode("ascii"),
                "srv_send_msg": False,
            })
            info = upload.get("file_info")
            if not isinstance(info, str) or not info:
                raise ValueError("QQ media reference missing")
            payload = {"msg_type": 7, "media": {"file_info": info}}
            if text.strip():
                payload["content"] = text
        else:
            if not text.strip():
                raise ValueError("Empty QQ reply")
            payload = {"content": text, "msg_type": 0}
        if mid:
            payload.update(msg_id=mid, msg_seq=seq)
        obj = await self.api("POST", f"/v2/users/{openid}/messages", payload)
        if not isinstance(obj.get("id"), str) or not obj["id"]:
            raise ValueError("QQ did not return a message ID")
        return {"sent": True, "message_id": obj["id"]}

    async def handle(self, openid, mid, text, attachments):
        from . import core, qq_media, archive, context_window as cw

        channel = f"qqofficial:{self.appid}:{openid}"
        try:
            if text.startswith("/pair "):
                if await database.call(redeem_pairing, self.root, self.appid, openid, text.partition(" ")[2].strip()):
                    await self.send(openid, "绑定成功。发 /status 查看状态，或直接和鱼鱼聊天。", mid=mid)
                return
            try:
                owner = await database.call(claim_event, self.root, channel, f"{channel}:{mid}")
            except HTTPException as exc:
                if exc.status_code == 403:
                    return
                raise
            if owner is None:
                return
            attachments = attachments or ()
            if not attachments and text == "/sessions":
                listing = await database.call(format_sessions, self.root, owner, channel)
                await self.send(openid, listing, mid=mid)
                return
            if not attachments and (text == "/switch" or text.startswith("/switch ")):
                key = text.partition(" ")[2].strip()
                if not key:
                    await self.send(openid, "用法：/switch 会话编号或ID。先发送 /sessions 查看列表。", mid=mid)
                    return
                target, current = await database.call(
                    switch_thread, self.root, owner, channel, key
                )
                if target and cw.enabled():
                    with connect(self.root) as db:
                        samples=archive.search(db,owner,thread=target,limit=5)
                    preview="\n".join(f"#{e['id']} {e['kind']} · {e['body'][:160]}" for e in reversed(samples))
                    await self.send(openid,"历史回看 · 新消息仍在主对话\n"+preview,mid=mid)
                    return
                if target:
                    rows, _ = await database.call(session_rows, self.root, owner, channel)
                    title = next((r["title"] for r in rows if r["thread"] == target), "新会话")
                    await self.send(openid, f"已切换到「{' '.join((title or '新会话').split())[:48]}」。后续消息会继续这个会话。", mid=mid)
                else:
                    await self.send(openid, "没有找到这个会话。发送 /sessions 查看可用编号和ID。", mid=mid)
                return
            async with archive.serial(self.root,owner,"qq",text if not attachments else ""):
                thread = "main" if cw.enabled() else await database.call(active_thread, self.root, owner, channel)
                routing = {"locked":True} if cw.enabled() else ({"thread":thread} if thread!="main" else {})
                mood = qq_media.sticker_request(text) if not attachments else None
                if mood:
                    try:
                        await self.send(openid, mid=mid, image=await qq_media.sticker(mood))
                        await database.call(record_media, self.root, "sticker_sent")
                        await database.call(archive.log,self.root,owner,"activity",text,state="sticker_sent",meta={"mood":mood})
                    except Exception as exc:
                        LOG.warning("Official QQ sticker failed (%s)", type(exc).__name__)
                        await self.send(openid, "这张表情包暂时发不出去，稍后再试。", mid=mid, seq=2)
                    return
                explicit_voice = text == "/voice" or text.startswith("/voice ")
                if explicit_voice:
                    text = text.partition(" ")[2].strip()
                    if not text and not attachments:
                        await self.send(openid, "用法：/voice 加上想聊的话，或直接发一条 QQ 语音。", mid=mid)
                        return
                report = None
                try:
                    image = None
                    voice = False
                    image_part = next((p for p in attachments if qq_media.attachment_kind(p) == "image"), None)
                    audio_part = next((p for p in attachments if qq_media.attachment_kind(p) == "voice"), None)
                    file_parts = [p for p in attachments if qq_media.attachment_kind(p) == "file"]
                    if audio_part:
                        try:
                            transcript = await qq_media.transcribe(self.root, self.registry, audio_part, self.access_token)
                            if not transcript:
                                raise ValueError("Empty transcript")
                        except Exception as exc:
                            LOG.warning("Official QQ transcription unavailable (%s)", type(exc).__name__)
                            await self.send(openid, "这一条语音暂时没能转成文字，可以重发或打字告诉我。", mid=mid)
                            return
                        voice = True
                        # An ASR transcript is conversation content and cannot invoke slash commands.
                        text = (text + "\n" if text else "") + "【QQ 语音转写】" + transcript
                        await database.call(record_media, self.root, "voice_transcribed")
                    received = []
                    for part in file_parts:
                        try:
                            received.append(await qq_media.receive_file(self.root, part, self.access_token))
                        except qq_media.FileTooLarge:
                            await self.send(openid, "这个文件超过 20 MB 了，我收不下。压缩后再发，或只发需要我看的那部分。", mid=mid)
                            return
                        except qq_media.UnsupportedFile:
                            await self.send(openid, "这个格式我暂时收不了。可以发图片、语音，或文档、表格、压缩包、代码这类常见文件。", mid=mid)
                            return
                        except Exception as exc:
                            LOG.warning("Official QQ file unavailable (%s)", type(exc).__name__)
                            await self.send(openid, "这个文件暂时下载不下来，可以重发一次。", mid=mid)
                            return
                    if received:
                        await database.call(record_media, self.root, "file_received",
                                            ", ".join(item["name"] for item in received))
                        lines = ["【收到文件】用户通过 QQ 发送的文件已由传输层放进工作区："]
                        lines += [f"- {item['path']}（{item['size']} 字节）" for item in received]
                        lines.append("要读内容就调用 file_read；压缩包、Office 文档、PDF 这类二进制格式可用 shell 工具处理。")
                        if not text.strip():
                            text = "用户只发了文件，没有附文字。先读取它，再简单说说里面是什么。"
                        elif text.startswith("/"):
                            text = "【文件附言】" + text
                        text = text + "\n" + "\n".join(lines)
                    if image_part:
                        try:
                            image = await qq_media.image_input(image_part, self.access_token)
                        except Exception as exc:
                            host = urlsplit(image_part.get("url") or "").hostname or ""
                            host = host if re.fullmatch(r"[a-z0-9.-]{1,100}", host) else "unknown"
                            LOG.warning("Official QQ image unavailable (%s, host=%s, status=%s)",
                                        type(exc).__name__, host, getattr(exc, "status", None))
                            await self.send(openid, "这张图暂时读不了，可以试着重新发送一张图片。", mid=mid)
                            return
                        if not text:
                            text = "看看这张图，告诉我你看到了什么。"
                        elif text.startswith("/"):
                            text = "【图片附言】" + text
                    elif attachments and not voice and not received:
                        await self.send(openid, "目前能读取 QQ 图片、语音气泡和常见文件，其它类型请换一种方式发送。", mid=mid)
                        return
                    if image:
                        result = await core.chat(self.root, self.registry, owner, text, task="vision", image=image, **routing)
                        await database.call(record_media, self.root, "image_described")
                    elif voice or explicit_voice or attachments or not cw.enabled():
                        result = await core.chat(self.root, self.registry, owner, text, **routing)
                    else:
                        from . import progress
                        async with progress.qq_reports(self.root, owner, lambda body, seq:
                                self.send(openid, body, mid=mid, seq=seq)) as report:
                            result = await core.chat(self.root, self.registry, owner, text, **routing)
                    reply = result["reply"].strip() or "这次模型没有返回文字，请再试一次。"
                    if (voice or explicit_voice) and not result.get("command"):
                        try:
                            audio = await qq_media.speak(self.root, self.registry, reply)
                            await self.send(openid, mid=mid, voice=audio)
                            await database.call(record_media, self.root, "voice_sent")
                            if len(reply) <= 220:
                                return
                            for index, offset in enumerate(range(0, min(len(reply), 6400), 1600), 2):
                                await self.send(openid, reply[offset:offset + 1600], mid=mid, seq=index)
                            return
                        except Exception as exc:
                            LOG.warning("Official QQ voice reply failed (%s)", type(exc).__name__)
                            reply = "这次语音回复发送失败，先把文字发给你：\n" + reply[:6300]
                            for index, offset in enumerate(range(0, len(reply), 1600), 2):
                                await self.send(openid, reply[offset:offset + 1600], mid=mid, seq=index)
                            return
                except HTTPException as exc:
                    if exc.status_code == 402 and exc.detail == "Task budget exhausted":
                        reply = "这个任务把单次任务的调用额度用完了。发送 /budget 查看或调高上限。"
                    elif exc.status_code == 402 and exc.detail == "Local budget exhausted":
                        reply = "本地日或月的调用预算用完了。发送 /budget 查看或调高上限。"
                    else:
                        reply = {
                            402: "达到本地调用预算了。发送 /budget 查看用量与上限。",
                            429: "当前任务队列已满，请稍后再试。",
                            502: "模型暂时没有响应，请稍后再试。",
                        }.get(exc.status_code, "这次没有处理完，请查看 /tasks 或稍后再试。")
                used = report.sent if report else 0
                capacity = (5 - used) * 1600
                if len(reply) > capacity:
                    reply = reply[:capacity-36] + "…\n完整回答请在 Web 对话里查看。"
                for index, start in enumerate(range(0, len(reply), 1600), 1 + used):
                    await self.send(openid, reply[start:start + 1600], mid=mid, seq=index)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.warning("Official QQ message handling failed (%s)", type(exc).__name__)

    async def heartbeat(self, ws, interval, ack):
        while True:
            await asyncio.sleep(interval)
            if not ack.is_set():
                await ws.close()
                return
            ack.clear()
            await ws.send_json({"op": 1, "d": self.sequence})

    async def gateway(self):
        obj = await self.api("GET", "/gateway/bot")
        url = obj["url"]
        endpoint = urlsplit(url)
        if (endpoint.scheme != "wss" or endpoint.hostname not in {"api.sgroup.qq.com", "api.bot.qq.com"}
            or endpoint.username or endpoint.password or endpoint.port not in (None, 443)):
            raise ValueError("Unexpected QQ gateway address")
        token = await self.access_token()
        async with self.http.ws_connect(url, max_msg_size=1 << 20, autoping=True) as ws:
            hello = await ws.receive_json(timeout=15)
            if hello.get("op") != 10:
                raise Reconnect()
            interval = int(hello["d"]["heartbeat_interval"]) / 1000
            if not 1 <= interval <= 120:
                raise Reconnect()
            auth = {"token": "QQBot " + token}
            if self.session_id and self.sequence is not None:
                await ws.send_json({"op": 6, "d": auth | {"session_id": self.session_id, "seq": self.sequence}})
            else:
                await ws.send_json({"op": 2, "d": auth | {"intents": INTENTS, "shard": [0, 1]}})
            ack = asyncio.Event()
            ack.set()
            heartbeat = asyncio.create_task(self.heartbeat(ws, interval, ack))
            try:
                while True:
                    message = await ws.receive_json(timeout=max(30, interval * 2))
                    op = message.get("op")
                    if op == 11:
                        ack.set()
                    elif op == 1:
                        await ws.send_json({"op": 1, "d": self.sequence})
                    elif op in (7, 9):
                        if op == 9:
                            self.session_id, self.sequence = None, None
                        raise Reconnect()
                    elif op == 0:
                        if type(message.get("s")) is int:
                            self.sequence = message["s"]
                        if message.get("t") in {"READY", "RESUMED"}:
                            if message["t"] == "READY":
                                self.session_id = message["d"]["session_id"]
                            self.ready = True
                            LOG.info("Official QQ private gateway ready")
                        event = chat_event(message)
                        if event and len(self.pending) < 12:
                            task = asyncio.create_task(self.handle(*event))
                            self.pending.add(task)
                            task.add_done_callback(self.pending.discard)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

    async def run(self):
        pause = 2
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), trust_env=False) as http:
            self.http = http
            try:
                while True:
                    try:
                        await self.gateway()
                    except (Reconnect, aiohttp.ClientError, OSError, ValueError, KeyError, TypeError) as exc:
                        LOG.warning("Official QQ gateway reconnecting (%s)", type(exc).__name__)
                    if self.ready:
                        pause = 2
                    self.ready = False
                    await asyncio.sleep(pause)
                    pause = min(pause * 2, 60)
            finally:
                self.ready = False
                jobs = list(self.pending)
                for task in jobs:
                    task.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
                self.http = None

