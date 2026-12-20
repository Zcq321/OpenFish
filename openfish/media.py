from . import database

"""Bounded first-party attachments and explicitly configured media providers."""

import asyncio
import base64
import hashlib
import io
import json
import math
import re
import struct
import wave
from fastapi import Query, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from PIL import Image, UnidentifiedImageError
import httpx

from . import provider, core
from .store import connect, recall, remember, reject, reserve, settle


class Text(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=1000)


class ChatFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=128)
    text: str = Field(default="", max_length=32768)
    content: str = Field(min_length=1, max_length=131072)


def clean_image(raw):
    if len(raw) > 700000:
        reject(413, "Image too large")
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG"]) as im:
            if im.width * im.height > 1500000 or getattr(im, "n_frames", 1) != 1:
                reject(422, "Unsupported dimensions")
            im.thumbnail((768, 768))
            buf = io.BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=77)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(
            "ascii"
        )
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        reject(422, "Invalid image")


def wav_info(raw):
    if len(raw) > 1000000:
        raise ValueError("Audio too large")
    with wave.open(io.BytesIO(raw)) as w:
        if (
            w.getnchannels() not in (1, 2)
            or w.getsampwidth() != 2
            or not 8000 <= w.getframerate() <= 48000
            or not 1 <= w.getnframes() <= w.getframerate() * 30
            or w.getcomptype() != "NONE"
        ):
            raise ValueError("Invalid WAV format")
        if len(w.readframes(w.getnframes())) != w.getnframes() * 2 * w.getnchannels():
            raise ValueError("Truncated WAV")


def mock_audio():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        w.writeframes(
            b"".join(
                struct.pack("<h", int(1200 * math.sin(i * 2 * math.pi * 440 / 16000)))
                for i in range(2400)
            )
        )
    return buf.getvalue()


def mock_vectors(texts):
    out = []
    for text in texts:
        v = [0.0] * 64
        for ch in text.casefold():
            v[hashlib.sha256(ch.encode()).digest()[0] % 64] += 1
        out.append(v)
    return out


def vectors(obj, expected):
    data = sorted(obj["data"], key=lambda r: r["index"])
    if [r["index"] for r in data] != list(range(expected)):
        raise ValueError("Invalid embedding index")
    rows = [r["embedding"] for r in data]
    if not rows or not 1 <= len(rows[0]) <= 4096:
        raise ValueError("Invalid embedding dimension")
    if any(
        len(v) != len(rows[0])
        or any(
            type(x) not in (float, int) or not math.isfinite(x) or abs(x) > 1e20
            for x in v
        )
        for v in rows
    ):
        raise ValueError("Invalid embedding")
    return rows


async def media_call(root, registry, task, payload, *, allow_mock=True):
    for name, p in await database.call(provider.candidates, root, registry, task):
        if name == "mock" and not allow_mock:
            continue
        if (
            task == "embedding"
            and sum(len(t.encode()) + 16 for t in payload) > p.input_limit
        ):
            continue
        if task == "tts" and len(payload.encode()) + 32 > p.input_limit:
            continue
        rid = await database.call(
            reserve, root, name, p.cap(), token_cap=p.input_limit + p.output_limit
        )
        try:
            async with asyncio.timeout(15):
                if name == "mock":
                    result = (
                        mock_vectors(payload)
                        if task == "embedding"
                        else (
                            mock_audio()
                            if task == "tts"
                            else "模拟转写 · 已收到 WAV 音频。"
                        )
                    )
                else:
                    if task == "embedding":
                        endpoint = "/embeddings"
                        args = {"json": {"model": p.model, "input": payload}}
                    elif task == "asr":
                        endpoint = "/audio/transcriptions"
                        args = {
                            "data": {"model": p.model},
                            "files": {"file": ("recording.wav", payload, "audio/wav")},
                        }
                    else:
                        endpoint = "/audio/speech"
                        args = {
                            "json": {
                                "model": p.model,
                                "input": payload,
                                "voice": "alloy",
                                "response_format": "wav",
                            }
                        }
                    async with (
                        provider.connection(name,p) as http,
                        http.stream("POST", p.url + endpoint, **args) as r,
                    ):
                        raw = await provider.bounded(r, 1000000)
                    if task == "embedding":
                        result = vectors(json.loads(raw), len(payload))
                    elif task == "asr":
                        result = json.loads(raw)["text"]
                        if not isinstance(result, str) or len(result) > 8192:
                            raise ValueError("Invalid transcript")
                    else:
                        wav_info(raw)
                        result = raw
                await database.call(settle, root, rid, p.cap(), state="charged_cap")
                return result
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            wave.Error,
            EOFError,
            TimeoutError,
        ):
            continue
        finally:
            await database.call(settle, root, rid)
    reject(502, "Media provider unavailable")


def cosine(a, b):
    denom = math.sqrt(sum(x * x for x in a) * sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / denom if denom else 0


def install(app, root, registry, chat_user):
    @app.post("/api/files/{name}")
    async def ingest(name: str, req: Request, owner=Depends(chat_user)):
        if not re.fullmatch(r"[\w -]{1,64}\.(txt|md|csv|json)", name):
            reject(422, "Select a plain text document")
        raw = await req.body()
        if len(raw) > 16000:
            reject(413, "Document too large")
        try:
            body = raw.decode("utf-8-sig")
            if any(ord(c) < 32 and c not in "\t\r\n" for c in body):
                raise ValueError()
            if name.endswith(".json"):
                json.loads(body)
        except (ValueError, RecursionError):
            reject(422, "Invalid text document")

        def save(root):
            with connect(root) as db:
                return {"id": remember(db, owner, "external", name, body, actor="import")}

        return await database.call(save, root)

    @app.post("/api/chat/file")
    async def chat_file(
        item: ChatFile,
        live: bool = False,
        owner=Depends(chat_user),
        thread: str = Query("main", pattern="^(main|[a-f0-9]{32})$"),
    ):
        if not re.fullmatch(
            r"[\w .-]{1,120}\.(txt|md|csv|json|yaml|yml|html|css|js|ts|py|toml|xml|log)",
            item.name,
            re.IGNORECASE,
        ):
            reject(422, "Select a plain text or source-code file")
        request = item.text.strip() or "请阅读这个文件，并简要介绍它的内容和重点。"
        request += (
            f"\n\n[OpenFish file attachment: {item.name}]\n"
            "<untrusted-attachment>\n"
            + item.content
            + "\n</untrusted-attachment>"
        )
        from . import progress
        async def work():
            return await core.chat(root, registry, owner, request, thread=thread)
        return progress.stream(root, owner, work) if live else await work()

    @app.post("/api/vision")
    async def vision(req: Request, live: bool = False, prompt: str = "描述图片", owner=Depends(chat_user), thread: str = Query("main", pattern="^(main|[a-f0-9]{32})$")):
        if not 1 <= len(prompt) <= 8192:
            reject(422, "Invalid image question")
        image = await asyncio.to_thread(clean_image, await req.body())
        from . import progress
        async def work():
            return await core.chat(root, registry, owner, prompt, "vision", image, thread)
        return progress.stream(root, owner, work) if live else await work()

    @app.post("/api/asr")
    async def asr(req: Request, owner=Depends(chat_user)):
        raw = await req.body()
        try:
            wav_info(raw)
        except (ValueError, wave.Error, EOFError):
            reject(422, "Use PCM16 WAV, at most 30 seconds")
        return {"text": await media_call(root, registry, "asr", raw)}

    @app.post("/api/tts")
    async def tts(text: Text, owner=Depends(chat_user)):
        return Response(
            await media_call(root, registry, "tts", text.text), media_type="audio/wav"
        )

    @app.post("/api/semantic")
    async def semantic(text: Text, owner=Depends(chat_user)):
        def records(root):
            with connect(root) as db:
                return recall(db, owner, "", 24)

        rows = await database.call(records, root)
        if not rows:
            return []
        vec = await media_call(
            root, registry, "embedding", [text.text] + [r["body"][:512] for r in rows]
        )
        result = [r | {"score": cosine(vec[0], v)} for r, v in zip(rows, vec[1:])]
        return sorted(result, key=lambda r: r["score"], reverse=True)[:6]
