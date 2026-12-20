"""Bounded media for the official QQ private transport."""
import asyncio
import io
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, urljoin, urlsplit
import wave

import aiohttp
from fastapi import HTTPException
from PIL import Image

from . import attachments, database, media, provider
from .tools import Resolver, validate_url

QQ_AUTH_CDN = {"multimedia.nt.qq.com.cn", "multimedia.nt.qq.com"}
QQ_CDN = ("qq.com", "multimedia.nt.qq.com.cn", "ugcimg.cn", "qpic.cn", "gtimg.cn", "qlogo.cn")
_ASR_SLOT = asyncio.Semaphore(1)
STICKERS = {
    "打招呼": "13N11_ciallo",
    "疑惑": "10N05_怎么个事",
    "赞同": "12N01_猫刻章",
    "感谢": "14N04_好人喵",
    "疲惫": "10N03_苏醒",
    "开心": "10N07_杂技猫",
    "卖萌": "12N08_汉皮",
}
MAX_AUDIO = 2_500_000
MAX_IMAGE = 5_000_000
# A received file is held in memory while it downloads and the service runs
# under a small memory cap, so anything larger is refused before it is fetched.
MAX_FILE = 20 * 1024 * 1024
# Code and data formats the hand-over list does not cover. A file the user
# sends is only ever parked in the workspace for the agent to read, so the
# list can be wider on this side.
CODE_SUFFIXES = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".css", ".java", ".c", ".h", ".cpp",
    ".go", ".rs", ".rb", ".php", ".sql", ".sh", ".ini", ".toml", ".log", ".tsv",
}
INBOX_SUFFIXES = attachments.ALLOWED_SUFFIXES | CODE_SUFFIXES


class UnsupportedFile(ValueError):
    """The user sent a format the agent does not accept."""


class FileTooLarge(ValueError):
    """The user sent a file above the size the agent will take."""


def sticker_request(text):
    match = re.fullmatch(r"/sticker(?:\s+(\S+))?", text, re.I)
    if match or re.fullmatch(r"(?:请)?(?:给我|发我|来|发|送我)(?:一[张个])?[^。？！\n]{0,14}表情包[。！!~～]?", text):
        arg = match[1] if match else text
        return next((mood for mood in STICKERS if mood in (arg or "")), "卖萌")
    return None


def attachment_kind(part):
    if not isinstance(part, dict):
        return ""
    kind = str(part.get("content_type") or "").lower().split(";", 1)[0]
    suffix = Path(str(part.get("filename") or "")).suffix.lower()
    if kind.startswith("image/") or kind == "image":
        return "image"
    if kind == "voice" or kind.startswith("audio/") or part.get("voice_wav_url") or part.get("asr_refer_text"):
        return "voice"
    if suffix in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
        return "image"
    if suffix in (".amr", ".silk", ".slk", ".slac"):
        return "voice"
    # A file card carries its own name whatever content type the platform
    # guessed for it, so the name decides whether the agent takes it.
    if suffix in INBOX_SUFFIXES:
        return "file"
    return ""


async def download(url, domains, limit, *, media_token=None, timeout=9):
    if not isinstance(url, str) or len(url) > 4096:
        raise ValueError("Invalid media URL")
    if url.startswith("//"):
        url = "https:" + url
    connector = aiohttp.TCPConnector(resolver=Resolver(), use_dns_cache=False)
    async with aiohttp.ClientSession(connector=connector, trust_env=False, auto_decompress=False,
                                    timeout=aiohttp.ClientTimeout(total=timeout)) as client:
        for _ in range(3):
            host = urlsplit(url).hostname or ""
            if not any(host == d or host.endswith("." + d) for d in domains):
                raise ValueError("Media host not allowed")
            validate_url(url, {host})
            headers = {"Accept-Encoding": "identity"}
            if media_token is not None and host in QQ_AUTH_CDN:
                headers["Authorization"] = "QQBot " + await media_token()
            async with client.get(url, allow_redirects=False, headers=headers) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, resp.headers["Location"])
                    continue
                resp.raise_for_status()
                if resp.status != 200 or resp.headers.get("Content-Encoding", "identity") != "identity":
                    raise ValueError("Unexpected media response")
                if resp.content_length is not None and resp.content_length > limit:
                    raise ValueError("Media too large")
                data = bytearray()
                async for chunk in resp.content.iter_chunked(32768):
                    if len(data) + len(chunk) > limit:
                        raise ValueError("Media too large")
                    data.extend(chunk)
                if not data:
                    raise ValueError("Empty media")
                return bytes(data)
    raise ValueError("Too many media redirects")


def prepare_image(data, fmt="JPEG"):
    # Only the first frame is needed for vision; QQ stickers are sent as standard PNG.
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "GIF", "WEBP"]) as image:
        if image.width * image.height > 24_000_000:
            raise ValueError("Image dimensions too large")
        if image.format == "JPEG":
            image.draft("RGB", (1536, 1536))
        image.seek(0)
        image.thumbnail((768, 768))
        target = io.BytesIO()
        if fmt == "PNG":
            image.convert("RGBA").save(target, "PNG")
        else:
            image.convert("RGB").save(target, "JPEG", quality=80)
        return target.getvalue()


async def image_input(part, media_token=None):
    raw = await download(part.get("url"), QQ_CDN, MAX_IMAGE, media_token=media_token)
    still = await asyncio.to_thread(prepare_image, raw)
    return await asyncio.to_thread(media.clean_image, still)


def inbox(root):
    """Where files the user sends are parked for the agent to read."""
    from . import linux_tools

    base = linux_tools.workspace(root) / "inbox"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base


def stored_name(filename):
    """A workspace-safe name that keeps the suffix the user sent."""
    raw = Path(str(filename or "").replace("\\", "/")).name
    suffix = Path(raw).suffix.lower()
    if suffix not in INBOX_SUFFIXES:
        raise UnsupportedFile("Unsupported file type")
    return (attachments.safe_name(Path(raw).stem) or "file")[:100] + suffix


def free_path(base, name):
    """A path in the inbox that leaves an earlier file of the same name alone."""
    target = base / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    for index in range(2, 100):
        candidate = base / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
    raise ValueError("Too many files with this name")


async def receive_file(root, part, media_token=None):
    """Download a file the user sent and park it in the workspace inbox."""
    name = stored_name(part.get("filename"))
    declared = part.get("size")
    if isinstance(declared, str) and declared.isdecimal():
        declared = int(declared)
    if isinstance(declared, int) and not isinstance(declared, bool) and declared > MAX_FILE:
        raise FileTooLarge("File too large")
    raw = await download(part.get("url"), QQ_CDN, MAX_FILE, media_token=media_token, timeout=60)
    target = free_path(inbox(root), name)
    await asyncio.to_thread(target.write_bytes, raw)
    os.chmod(target, 0o600)
    attachments.note_inbound(target.name)
    return {"name": target.name, "path": "inbox/" + target.name, "size": len(raw)}


async def sticker(mood):
    file = STICKERS[mood]
    cached = os.environ.get("OPENFISH_QQ_STICKER_DIR", "")
    if cached:
        path = Path(cached) / (file + ".gif")
        if path.is_file() and path.stat().st_size <= MAX_IMAGE:
            raw = await asyncio.to_thread(path.read_bytes)
            return await asyncio.to_thread(prepare_image, raw, "PNG")
    url = "https://kiriyuki.com/media/gif/" + quote("大肥鱼") + "/" + quote(file) + ".gif"
    raw = await download(url, ("kiriyuki.com",), MAX_IMAGE)
    return await asyncio.to_thread(prepare_image, raw, "PNG")


def _silk_bytes(raw, *, encode):
    import pilk
    with tempfile.TemporaryDirectory(prefix="openfish-audio-") as temp:
        source, destination = Path(temp) / "in", Path(temp) / "out"
        source.write_bytes(raw)
        if encode:
            pilk.encode(str(source), str(destination), pcm_rate=24000, tencent=True)
        else:
            pilk.decode(str(source), str(destination), pcm_rate=16000)
        result = destination.read_bytes()
    if not result:
        raise ValueError("Empty SILK conversion")
    return result


async def pcm(raw, rate=24000):
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
        "-threads", "1", "-i", "pipe:0", "-t", "25", "-ar", str(rate), "-ac", "1",
        "-f", "s16le", "pipe:1", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    try:
        data, _ = await asyncio.wait_for(proc.communicate(raw), 10)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode or not data:
        raise ValueError("Unsupported audio")
    return data


def wav(raw, rate):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(raw[:rate * 2 * 25])
    return buffer.getvalue()


async def local_asr(wave_data, binary, model):
    async with _ASR_SLOT:
        with tempfile.TemporaryDirectory(prefix="openfish-asr-") as tmp:
            source = Path(tmp) / "voice.wav"
            target = Path(tmp) / "transcript"
            source.write_bytes(wave_data)
            child_env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "OMP_NUM_THREADS": "1"}
            libs = os.environ.get("OPENFISH_QQ_WHISPER_LIB", "")
            if libs:
                child_env["LD_LIBRARY_PATH"] = libs
            proc = await asyncio.create_subprocess_exec(
                binary, "-m", model, "-f", str(source), "-l", "zh", "-t", "1",
                "-ng", "-np", "-oj", "-of", str(target),
                env=child_env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                code = await asyncio.wait_for(proc.wait(), 25)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            output = target.with_suffix(".json")
            if code or not output.is_file() or output.stat().st_size > 64000:
                raise ValueError("Local speech recognition failed")
            rows = json.loads(output.read_text(encoding="utf-8")).get("transcription", [])
            return "".join(row["text"] for row in rows).strip()[:2000]


async def transcribe(root, registry, part, media_token=None):
    refer = part.get("asr_refer_text")
    if isinstance(refer, str) and refer.strip():
        return refer.strip()[:2000]
    binary = os.environ.get("OPENFISH_QQ_WHISPER_BIN", "")
    model = os.environ.get("OPENFISH_QQ_WHISPER_MODEL", "")
    local = bool(binary and model)
    try:
        routes = await database.call(provider.candidates, root, registry, "asr")
    except HTTPException as exc:
        if exc.status_code != 503 or not local:
            raise
        routes = []
    remote = any(name != "mock" for name, _ in routes)
    if not (remote or local):
        raise ValueError("QQ transcript absent and ASR not configured")
    url = part.get("voice_wav_url") or part.get("url")
    raw = await download(url, QQ_CDN, MAX_AUDIO, media_token=media_token)
    if raw.startswith((b"\x02#!SILK_V3", b"#!SILK_V3")):
        normalized = await asyncio.to_thread(_silk_bytes, raw, encode=False)
    else:
        normalized = await pcm(raw, rate=16000)
    audio = wav(normalized, 16000)
    if local:
        try:
            text = await local_asr(audio, binary, model)
            if text:
                return text
        except (ValueError, OSError, TimeoutError):
            if not remote:
                raise
    if remote:
        return (await media.media_call(root, registry, "asr", audio, allow_mock=False)).strip()[:2000]
    return ""


async def _edge(text, voice):
    import edge_tts
    result = bytearray()
    async with asyncio.timeout(15):
        async for chunk in edge_tts.Communicate(text, voice).stream():
            if chunk["type"] == "audio":
                result.extend(chunk["data"])
                if len(result) > MAX_AUDIO:
                    raise ValueError("Synthesized audio too large")
    return bytes(result)


async def speak(root, registry, text):
    say = re.sub(r"https?://\S+|[\U0001f300-\U0001faff]|[\[\]#*_>~]", "", text).strip()[:220]
    if not say:
        raise ValueError("Nothing to synthesize")
    try:
        audio = await media.media_call(root, registry, "tts", say, allow_mock=False)
    except HTTPException as exc:
        voice = os.environ.get("OPENFISH_QQ_EDGE_VOICE", "")
        if exc.status_code not in (502, 503) or not voice:
            raise
        audio = await _edge(say, voice)
    silk = await asyncio.to_thread(_silk_bytes, await pcm(audio), encode=True)
    if not silk.startswith(b"\x02#!SILK_V3"):
        raise ValueError("Expected QQ SILK audio")
    return silk

