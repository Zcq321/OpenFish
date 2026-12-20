"""Local-only profile editor. Directory traffic has no generation or fallback path."""

import asyncio
from collections import deque
import ctypes as c
import json
import os
import re
import socket
import stat
import tempfile
import time
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, PrivateAttr

from . import database, provider
from .store import connect, settings, reject, write_audit, digest
from .tools import public_ip, validate_url

PRESETS = {
    "modelscope": ("魔搭 ModelScope", "https://api-inference.modelscope.cn/v1"),
    "openai": ("OpenAI", "https://api.openai.com/v1"),
    "router": ("OpenRouter", "https://openrouter.ai/api/v1"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com"),
    "beijing": (
        "阿里云百炼 · 北京",
        "https://{space}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
    ),
    "singapore": (
        "阿里云百炼 · 新加坡",
        "https://{space}.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
    ),
    "custom": ("其他 OpenAI 兼容服务", ""),
}
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_:/+.\-]{0,127}")
NAME = r"^[a-z][a-z0-9_]{0,31}$"


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vendor: str = Field(max_length=32)
    space: str = Field(default="", max_length=60)
    base: str = Field(default="", max_length=240)
    retain: str = Field(default="", max_length=32)
    key: SecretStr = Field(default=SecretStr(""), max_length=512)
    loopback: bool = False

    def resolve(self):
        if self.vendor not in PRESETS:
            reject(422, "请选择服务商")
        url = PRESETS[self.vendor][1]
        if "{space}" in url:
            if not re.fullmatch("[a-z0-9][a-z0-9-]{0,58}[a-z0-9]", self.space):
                reject(422, "请填写百炼业务空间 ID")
            url = url.format(space=self.space)
        elif self.space:
            reject(422, "当前服务商不使用业务空间")
        if self.vendor == "custom":
            url = self.base.rstrip("/")
        elif self.base:
            reject(422, "预设地址不能更改")
        try:
            u = urlsplit(url)
            if not re.fullmatch(r"(?:/[A-Za-z0-9_.~-]+)*", u.path) or any(
                k in (".", "..") for k in u.path.split("/")
            ):
                raise ValueError
            if self.loopback:
                if (
                    self.vendor != "custom"
                    or not re.fullmatch(
                        r"http://127\.0\.0\.1:[1-9][0-9]{0,4}(?:/[^?#]*)?", url
                    )
                    or not u.port
                ):
                    raise ValueError
            else:
                validate_url(url, {u.hostname})
                if url != "https://" + u.hostname + u.path or not all(
                    re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x)
                    for x in u.hostname.split(".")
                ):
                    raise ValueError
        except (ValueError, TypeError):
            reject(
                422,
                "请使用公网 HTTPS 基址，或显式勾选本机并指定 http://127.0.0.1:端口/v1",
            )
        return url


class Save(Source):
    name: str = Field(pattern=NAME)
    model: str = Field(max_length=128)
    tasks: list[str] = Field(min_length=1, max_length=7)
    streaming: bool
    functions: bool
    input_limit: int
    output_limit: int
    input_rate: int
    output_rate: int
    fixed_cap: int
    free: bool = False


class Managed(provider.Profile):
    _auth: SecretStr = PrivateAttr()
    _source: dict = PrivateAttr()


def checked(req, secret):
    url = req.resolve()
    key = secret.get_secret_value()
    if key and not re.fullmatch(r"[!-~]{5,512}", key):
        reject(422, "请检查 API Key，不可包含空格或换行")
    if key and key in url:
        reject(422, "请勿在地址中包含密钥")
    return url, key


def prepare(req, secret):
    url, key = checked(req, secret)
    if not MODEL.fullmatch(req.model) or (
        key and (key in req.model or key in req.name)
    ):
        reject(422, "请检查模型 ID 和配置名")
    if not req.free and not (req.input_rate or req.output_rate or req.fixed_cap):
        reject(422, "请填写价格或明确确认免费")
    try:
        p = Managed(
            url=url,
            **req.model_dump(include=set(provider.Profile.model_fields) - {"url"}),
        )
    except ValueError:
        reject(422, "请检查任务、价格和用量上限")
    p._auth = secret
    p._source = req.model_dump(include={"vendor", "space", "base", "loopback", "free"})
    return p


def public(p):
    return (
        p.model_dump(exclude={"url"})
        | p._source
        | {"has_key": bool(p._auth.get_secret_value()), "endpoint": p.url}
    )


def protect(data, reading):
    if os.name != "nt":
        return data

    class Blob(c.Structure):
        _fields_ = [("size", c.c_uint32), ("ptr", c.c_void_p)]

    buf = c.create_string_buffer(data)
    src = Blob(len(data), c.addressof(buf))
    out = Blob()
    dll = c.WinDLL("crypt32")
    fn = dll.CryptUnprotectData if reading else dll.CryptProtectData
    if not fn(c.byref(src), None, None, None, None, 1, c.byref(out)):
        raise OSError("DPAPI unavailable")
    try:
        return c.string_at(out.ptr, out.size)
    finally:
        c.WinDLL("kernel32").LocalFree(c.c_void_p(out.ptr))


def read_vault(root, registry):
    path = root / "providers.private"
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return
    try:
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_nlink != 1
            or meta.st_size > 262144
            or getattr(meta, "st_file_attributes", 0) & 1024
            or (
                os.name != "nt" and (meta.st_mode & 0o077 or meta.st_uid != os.getuid())
            )
        ):
            raise ValueError
        items = json.loads(protect(path.read_bytes(), True))
        if len(items) > 32:
            raise ValueError
        for raw in items:
            s = Save.model_validate(raw)
            if s.name in registry:
                raise ValueError
            registry[s.name] = prepare(s, s.key)
    except Exception:
        raise RuntimeError(
            "本地模型配置不可读、权限不安全或名称冲突。请检查 state/providers.private。"
        ) from None


def write_vault(root, items):
    if len(items) > 32:
        reject(422, "最多保存 32 个模型")
    payload = [
        public(p) | {"name": name, "key": p._auth.get_secret_value()}
        for name, p in items.items()
    ]
    for item in payload:
        item.pop("has_key")
        item.pop("endpoint")
    data = protect(json.dumps(payload).encode(), False)
    if len(data) > 262144:
        reject(422, "配置文件过大")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as fp:
        path = fp.name
        try:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
            fp.close()
            os.replace(path, root / "providers.private")
        finally:
            fp.close()
            if os.path.exists(path):
                os.unlink(path)


class Pinned(httpx.AsyncHTTPTransport):
    """One origin per short-lived client. Validate all answers and connect by numeric address."""

    def __init__(self, base, check=None):
        super().__init__(trust_env=False, retries=0)
        self.base = httpx.URL(base)
        self.check = check

    async def handle_async_request(self, request):
        host = self.base.host
        if (
            request.url.copy_with(path="/", query=None)
            != self.base.copy_with(path="/", query=None)
            or request.headers.get("host") != self.base.netloc.decode()
            or request.url.query
        ):
            raise ValueError("Endpoint changed")
        if host != "127.0.0.1":
            try:
                answers = await asyncio.get_running_loop().getaddrinfo(
                    host, 443, type=socket.SOCK_STREAM
                )
            except OSError:
                raise httpx.ConnectError("Model endpoint resolution failed") from None
            ips = [public_ip(row[4][0]) for row in answers]
            if not ips:
                raise ValueError("No public address")
            ip = next((addr for addr in ips if ":" not in addr), ips[0])
            request.url = request.url.copy_with(host=ip)
            request.extensions["sni_hostname"] = host
        if self.check:
            self.check()
        return await super().handle_async_request(request)


def client(url, secret, check=None):
    key = secret.get_secret_value()
    return httpx.AsyncClient(
        transport=Pinned(url, check),
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(55, connect=4),
        headers={
            "Accept-Encoding": "identity",
            **({"Authorization": "Bearer " + key} if key else {}),
        },
    )


async def fetch_models(source, secret):
    base, key = checked(source, secret)
    ali = source.vendor in {"beijing", "singapore"}
    url = (
        base.removesuffix("/compatible-mode/v1") + "/api/v1/models"
        if ali
        else base + "/models"
    )
    try:
        async with (
            asyncio.timeout(8),
            client(base, secret) as http,
            http.stream("GET", url) as r,
        ):
            if r.status_code in (401, 403):
                reject(502, "目录拒绝访问，请检查密钥、地域和权限。也可手填模型 ID")
            if (
                r.status_code != 200
                or "json" not in r.headers.get("content-type", "").lower()
            ):
                raise ValueError
            obj = json.loads(await provider.bounded(r, 4194304))
        rows = obj["output"]["models"] if ali else obj["data"]
        if not isinstance(rows, list):
            raise ValueError
        field = "model" if ali else "id"
        ids = sorted(
            {
                x[field]
                for x in rows[:2048]
                if isinstance(x, dict)
                and isinstance(x.get(field), str)
                and MODEL.fullmatch(x[field])
                and not (key and key in x[field])
            }
        )
        if not ids:
            raise ValueError
        return {"ids": ids, "partial": ali or len(rows) > 2048, "source": "live"}
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
        httpx.HTTPError,
        TimeoutError,
        OSError,
    ):
        reject(502, "未获取可用目录，请检查地址或手填模型 ID。没有调用生成接口")


def install(app, root, registry, admin):
    read_vault(root, registry)
    changes = asyncio.Lock()
    app.state.profile_lock = changes
    hits = deque()
    slot = asyncio.Lock()

    def local(req: Request, response: Response, user=Depends(admin)):
        host = req.headers.get("host", "")
        server = req.scope.get("server")
        if (
            not req.client
            or req.client.host != "127.0.0.1"
            or not server
            or server[0] != "127.0.0.1"
            or host != "127.0.0.1:" + str(server[1])
            or (req.method != "GET" and req.headers.get("origin") != "http://" + host)
        ):
            reject(403, "请通过 127.0.0.1 本机管理页面配置模型")
        response.headers["Cache-Control"] = "no-store"

    def owned():
        return {k: p for k, p in registry.copy().items() if isinstance(p, Managed)}

    def check_key(root, secret):
        key = secret.get_secret_value()
        if key:
            with connect(root) as db:
                if db.execute(
                    "SELECT 1 FROM identities WHERE token=?", (digest(key),)
                ).fetchone():
                    reject(422, "不能使用本机登录密钥")

    def auth(body):
        if not body.retain:
            return body.key
        prev = owned().get(body.retain)
        if (
            not prev
            or prev.url != body.resolve()
            or prev._source["vendor"] != body.vendor
        ):
            reject(409, "接收地址已更改，请新建配置并重新输入密钥")
        return body.key if body.key.get_secret_value() else prev._auth

    @app.get("/api/admin/providers")
    async def listing(user=Depends(local)):
        return {"presets": PRESETS, "items": {k: public(v) for k, v in owned().items()}}

    @app.post("/api/admin/providers/list")
    async def discover(body: Source, user=Depends(local)):
        secret = auth(body)
        checked(body, secret)
        await database.call(check_key, root, secret)
        now = time.monotonic()
        while hits and now - hits[0] > 60:
            hits.popleft()
        if len(hits) >= 8 or slot.locked():
            reject(429, "目录请求过于频繁，请稍后重试")
        hits.append(now)
        async with slot:
            await database.call(write_audit, root, "models_list", body.vendor)
            return await fetch_models(body, secret)

    def check_routes(root, name, p):
        with connect(root) as db:
            for task, names in settings(db)["routes"].items():
                if name in names and (not p or task not in p.tasks):
                    reject(409, "请先在下方路由移除此模型并保存配置")

    async def commit(name, p):
        items = owned()
        if p:
            items[name] = p
        else:
            items.pop(name)
        await database.call(check_routes, root, name, p)
        try:
            await asyncio.to_thread(write_vault, root, items)
        except OSError:
            reject(503, "无法安全保存本机配置")
        if p:
            registry[name] = p
        else:
            del registry[name]
        await database.call(
            write_audit, root, "profile_saved" if p else "profile_removed", name
        )
        return {"ok": True}

    @app.put("/api/admin/providers")
    async def save(body: Save, user=Depends(local)):
        async with changes:
            if (body.name in registry and body.name != body.retain) or (
                body.retain and body.retain != body.name
            ):
                reject(409, "名称已使用，或原配置已更改")
            secret = auth(body)
            await database.call(check_key, root, secret)
            p = prepare(body, secret)
            return await commit(body.name, p)

    @app.delete("/api/admin/providers/{name}")
    async def remove(name: str, user=Depends(local)):
        async with changes:
            if name not in owned():
                reject(404, "没有可删除的本机模型")
            return await commit(name, None)
