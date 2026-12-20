from . import database

"""Small owner-scoped tool registry with per-tool approval policies."""

import asyncio
import functools
import ipaddress
import json
import os
import re
import socket
import time
from dataclasses import dataclass
from collections.abc import Callable, Awaitable
from typing import Literal
from urllib.parse import urljoin, urlsplit, urlencode

import aiohttp
from aiohttp.abc import AbstractResolver
from pydantic import BaseModel, ConfigDict, Field
from .store import connect, settings, recall, remember, record, reject, revise


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Query(Args):
    query: str = Field(min_length=1, max_length=180)


class Address(Args):
    url: str = Field(min_length=9, max_length=2048)


class Note(Args):
    text: str = Field(min_length=1, max_length=2048)


class Edit(Note):
    memory_id: int = Field(gt=0)
    version: int = Field(gt=0)


class Weather(Args):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class Reminder(Note):
    due: int = Field(gt=0)


class File(Note):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}\.txt$")


class PlanStep(Args):
    key: str = Field(pattern="^[a-zA-Z0-9_-]{1,32}$")
    text: str = Field(min_length=1, max_length=256)
    state: Literal["planned", "running", "done"]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: type[Args]
    run: Callable[..., Awaitable[dict]] | None = None
    commit: Callable | None = None
    permission: Literal["read", "task", "confirmed"] = "read"
    parallel: bool = False
    idempotent: bool = False
    timeout: float = 60
    retries: int = 0
    exclusive_resource: str = ""

    @property
    def confirmation(self):
        return self.permission == "confirmed"


SPEC = {}


def register(tool):
    if (
        not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", tool.name)
        or tool.name in SPEC
        or not issubclass(tool.parameters, Args)
        or tool.permission not in ("read", "task", "confirmed")
        or not 0 < tool.timeout <= 180
        or not 0 <= tool.retries <= 2
        or (tool.parallel or tool.retries)
        and (tool.permission != "read" or not tool.idempotent)
        or tool.confirmation != bool(tool.commit)
        or bool(tool.run) == bool(tool.commit)
    ):
        raise ValueError("Invalid or duplicate tool definition")
    SPEC[tool.name] = tool
    return tool


@functools.lru_cache(maxsize=128)
def _schema(parameters):
    # Cache only static metadata. Each request gets a fresh object and tool list.
    return json.dumps(parameters.model_json_schema(), ensure_ascii=False)


def definitions(enabled):
    result = []
    for name in enabled:
        if name not in SPEC:
            continue
        t = SPEC[name]
        schema = json.loads(_schema(t.parameters))
        schema["properties"]["_after"] = {
            "type": "array",
            "maxItems": 8,
            "items": {"type": "string"},
            "description": "Optional earlier call IDs in this batch that must succeed first. Use a later turn for values from their results.",
        }
        result.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": t.description,
                    "parameters": schema,
                },
            }
        )
    return result


# Said to the model when its tool-call arguments stop in the middle of a
# value. The 2048-game trace on record shows what happens otherwise: ten
# identical retries, each answered "Invalid dependency", until the task ran
# out of rounds.
ARGUMENTS_CUT = (
    "工具参数不完整：输出在参数写完之前就结束了，通常是一次写入的内容太长，达到了模型的输出上限。"
    "这次调用没有执行，也没有产生任何结果。请把内容拆小后重新调用：长文本分段写入，每段都要能独立完成，下一段用 file_edit 追加或更换已有内容。"
)


def truncated_arguments(raw):
    """True when the argument text stops in the middle of a value, i.e. the model ran out of output."""
    if not isinstance(raw, str):
        return False
    try:
        json.loads(raw)
    except RecursionError:
        return False
    except ValueError as exc:
        if getattr(exc, "msg", "").startswith("Unterminated string"):
            return True
        position = getattr(exc, "pos", None)
        if getattr(exc, "msg", "") == "Expecting value" and isinstance(position, int):
            tail = raw[position:].strip()
            return not tail or tail in ("-", "n", "nu", "nul", "t", "tr", "tru", "f", "fa", "fal", "fals")
        if getattr(exc, "msg", "").startswith("Invalid \\u") and isinstance(position, int):
            return len(raw) - position < 5
        return isinstance(position, int) and position >= len(raw.rstrip()) - 1 and getattr(exc, "msg", "").startswith(
            ("Expecting ',' delimiter", "Expecting property name")
        )
    return False


def _decode_arguments(raw):
    """Return (object, problem). `problem` says what is wrong so the model can repair the call instead of guessing."""
    if not isinstance(raw, str):
        return None, "工具参数必须是 JSON 对象文本，这次调用没有执行。"
    try:
        obj = json.loads(raw)
    except RecursionError:
        return None, "工具参数嵌套过深，不是合法的 JSON，这次调用没有执行。"
    except ValueError as exc:
        if truncated_arguments(raw):
            return None, ARGUMENTS_CUT
        position = getattr(exc, "pos", None)
        where = f"（第 {position + 1} 个字符处：{getattr(exc, 'msg', '')}）" if isinstance(position, int) else ""
        return None, (
            "工具参数不是合法的 JSON" + where + "，这次调用没有执行。参数必须是一个 JSON 对象："
            "字符串里的换行写成 \\n，双引号写成 \\\"。"
        )
    if not isinstance(obj, dict):
        return None, f"工具参数必须是一个 JSON 对象（花括号括起的字段集合），而不是 {type(obj).__name__}，这次调用没有执行。"
    deps = obj.get("_after", [])
    if not isinstance(deps, list) or len(deps) > 8 or not all(isinstance(v, str) and len(v) <= 128 for v in deps):
        return None, "_after 必须是最多 8 个调用 ID 组成的数组，这次调用没有执行。"
    return obj, None


def argument_problem(raw):
    """Why a tool call's arguments cannot be used, or None when they can."""
    return _decode_arguments(raw)[1]


def split_arguments(raw):
    obj, problem = _decode_arguments(raw)
    if problem:
        return raw, [], False
    deps = obj.pop("_after", [])
    return json.dumps(obj, ensure_ascii=False), deps, True


def public_ip(address):
    ip = ipaddress.ip_address(address)
    if (
        not ip.is_global
        or ip.is_multicast
        or (
            ip.version == 6
            and (
                ip.ipv4_mapped
                or ip.sixtofour
                or ip.teredo
                or ip in ipaddress.ip_network("64:ff9b::/96")
                or ip in ipaddress.ip_network("64:ff9b:1::/48")
            )
        )
    ):
        raise ValueError("Non-public address")
    return str(ip)


class Resolver(AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=family, type=socket.SOCK_STREAM
        )
        return [
            dict(
                hostname=host,
                host=public_ip(addr[0]),
                port=port,
                family=af,
                proto=proto,
                flags=socket.AI_NUMERICHOST,
            )
            for af, _, proto, _, addr in infos
        ]

    async def close(self):
        pass


def validate_url(url, allowed):
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or u.port not in (None, 443)
        or u.username is not None
        or u.password is not None
        or (u.hostname not in allowed and "*" not in allowed)
        or not re.fullmatch(r"[a-z][a-z0-9.-]*\.[a-z]{2,}", u.hostname or "")
        or "\\" in url
        or any(ord(c) < 33 for c in url)
    ):
        raise ValueError("URL outside approved public hosts")


async def fetch(url, hosts, types):
    connector = aiohttp.TCPConnector(resolver=Resolver(), use_dns_cache=False)
    async with aiohttp.ClientSession(
        connector=connector,
        trust_env=False,
        auto_decompress=False,
        timeout=aiohttp.ClientTimeout(total=6),
        headers={
            "User-Agent": "OpenFish/0.4 (personal assistant)",
            "Accept-Encoding": "identity",
        },
    ) as http:
        for _ in range(3):
            validate_url(url, hosts)
            async with http.get(url, allow_redirects=False) as r:
                if r.status in (301, 302, 303, 307, 308):
                    url = urljoin(str(r.url), r.headers["Location"])
                    continue
                if (
                    r.status != 200
                    or r.content_type not in types
                    or r.headers.get("Content-Encoding", "identity") != "identity"
                ):
                    raise ValueError("Unsupported upstream response")
                buf = bytearray()
                async for chunk in r.content.iter_chunked(8192):
                    buf.extend(chunk)
                    if len(buf) > 196608:
                        raise ValueError("Page too large")
                return buf.decode("utf-8", "replace"), str(r.url)
    raise ValueError("Redirect limit")


async def post_json(url, hosts, payload, *, headers=None, timeout=20, limit=262144):
    """POST a JSON body to an approved public host.

    The endpoint is never model-controlled. It shares the DNS resolver of
    fetch(), so every answer must resolve to a public address before the
    connection is made.
    """
    connector = aiohttp.TCPConnector(resolver=Resolver(), use_dns_cache=False)
    async with aiohttp.ClientSession(
        connector=connector,
        trust_env=False,
        auto_decompress=False,
        timeout=aiohttp.ClientTimeout(total=timeout),
        headers={
            "User-Agent": "OpenFish/0.4 (personal assistant)",
            "Accept-Encoding": "identity",
            **(headers or {}),
        },
    ) as http:
        validate_url(url, hosts)
        async with http.post(url, json=payload, allow_redirects=False) as r:
            if (
                r.status != 200
                or "json" not in r.headers.get("content-type", "").lower()
                or r.headers.get("Content-Encoding", "identity") != "identity"
            ):
                raise ValueError("Unsupported upstream response")
            buf = bytearray()
            async for chunk in r.content.iter_chunked(8192):
                buf.extend(chunk)
                if len(buf) > limit:
                    raise ValueError("Response too large")
            return json.loads(buf.decode("utf-8", "replace"))


def field_problems(exc):
    """One clause per broken field: its name and the rule it broke, never the value that was sent."""
    lines = []
    for item in exc.errors():
        field = ".".join(str(part) for part in item.get("loc", ())) or "arguments"
        lines.append(field + ": " + str(item.get("msg", "invalid")).removeprefix("Value error, "))
    return "; ".join(lines)[:1200]


def validate(root, owner, name, raw):
    from pydantic import ValidationError
    from .taskstore import active, scope

    with connect(root) as db:
        if (
            scope.get()
            and db.execute(
                "SELECT 1 FROM agent_task WHERE id=?", (scope.get(),)
            ).fetchone()
        ):
            active(db, scope.get())
        if name not in settings(db)["tools"] or name not in SPEC:
            reject(403, "Tool disabled")
        try:
            args = SPEC[name].parameters.model_validate_json(raw)
        except ValidationError as exc:
            # Name the field and the rule it broke. "Invalid tool arguments"
            # gave the model nothing to correct, so it guessed at new values.
            reject(422, "Invalid tool arguments. " + field_problems(exc))
        except (ValueError, TypeError):
            reject(422, "Invalid tool arguments")
        if name == "memory_edit":
            constraint = " AND kind='semantic'" if SPEC[name].confirmation else ""
            if not db.execute(
                "SELECT 1 FROM memories WHERE owner=? AND id=? AND deleted=0"+constraint,
                (owner, args.memory_id),
            ).fetchone():
                reject(403, "Only an active memory owned by this account may be edited")
    return args


async def memory_search(root, owner, args):
    def read():
        with connect(root) as db:
            return {"records": recall(db, owner, args.query, 6)}

    return await asyncio.to_thread(read)


async def task_step(root, owner, args):
    from .taskstore import plan, scope

    return await database.call(plan, root, scope.get(), args)


async def external(root, owner, args):
    if isinstance(args, Weather):
        query = urlencode(
            {
                "latitude": args.latitude,
                "longitude": args.longitude,
                "current": "temperature_2m,relative_humidity_2m",
                "timezone": "UTC",
            }
        )
        raw, url = await fetch(
            "https://api.open-meteo.com/v1/forecast?" + query,
            {"api.open-meteo.com"},
            {"application/json"},
        )
        data = json.loads(raw)
        return {
            "source": url,
            "weather": data["current"],
            "units": data["current_units"],
        }
    if isinstance(args, Query):
        # A configured search backend serves first; Wikipedia stays the fallback.
        from . import tavily

        if tavily.configured():
            try:
                return await tavily.search(args.query, max_results=5)
            except Exception:
                pass
        url = "https://en.wikipedia.org/w/api.php?" + urlencode(
            {"action": "opensearch", "search": args.query, "limit": 5, "format": "json"}
        )
        raw, _ = await fetch(url, {"en.wikipedia.org"}, {"application/json"})
        obj = json.loads(raw)
        return {
            "sources": [
                {"title": t[:260], "url": u[:2048]}
                for t, u in zip(obj[1][:5], obj[3][:5])
            ]
        }
    text, url = await fetch(
        args.url,
        set(os.environ.get("OPENFISH_READ_HOSTS", "").split(",")),
        {"text/plain", "text/html"},
    )
    from html.parser import HTMLParser

    class Extract(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts = []

        def handle_data(self, data):
            self.parts.append(data)

    parser = Extract()
    parser.feed(text)
    body = " ".join(parser.parts)
    return {"source": url, "untrusted_text": body[:48000], "truncated": len(body) > 48000}


def save_note(db, owner, args, pid):
    return {
        "memory": remember(
            db,
            owner,
            "semantic",
            "confirmed-tool",
            args.text,
            provenance="model_inference",
            actor="model",
        )
    }


def edit_note(db, owner, args, pid):
    row = db.execute(
        "SELECT kind,deleted FROM memories WHERE id=? AND owner=?",
        (args.memory_id, owner),
    ).fetchone()
    if not row or row["kind"] != "semantic" or row["deleted"]:
        reject(403, "Only active semantic memory can be edited")
    version = revise(db, owner, args.memory_id, args.version, args.text, actor="model")
    db.execute(
        "UPDATE memories SET provenance='model_inference' WHERE id=?", (args.memory_id,)
    )
    return {"version": version}


def schedule(db, owner, args, pid):
    db.execute("INSERT INTO jobs VALUES(?,?,?,?,0)", (pid, owner, args.due, args.text))
    return {"job": pid}


def download(db, owner, args, pid):
    return {"filename": args.name, "text": args.text}


for name, desc, model, run in (
    ("memory_search", "Search personal memory", Query, memory_search),
    ("search", "Search the web and return titles and source URLs. Call this whenever the user asks you to look something up, including when the same query was searched earlier in the conversation — each request wants fresh results rather than a repeat of an old answer.", Query, external),
    ("web_read", "Read a permitted public HTTPS page", Address, external),
    ("weather", "Weather for specified coordinates. Call this whenever the user asks about current or forecast weather, including when it was checked earlier in the conversation — each request wants fresh readings.", Weather, external),
):
    register(
        Tool(name, desc, model, run=run, parallel=True, idempotent=True, retries=2)
    )
register(
    Tool(
        "task_step",
        "Create or update one step of this task plan",
        PlanStep,
        run=task_step,
        permission="task",
    )
)
for name, desc, model, commit in (
    ("memory_add", "Propose an inferred note", Note, save_note),
    ("memory_edit", "Propose a semantic note edit", Edit, edit_note),
    ("remind", "Propose a reminder for this user's inbox", Reminder, schedule),
    ("file_create", "Propose a text download", File, download),
):
    register(Tool(name, desc, model, commit=commit, permission="confirmed"))


def confirm_tx(db, owner, pid):
    row = db.execute(
        "SELECT * FROM pending WHERE id=? AND owner=? AND expires>?",
        (pid, owner, time.time()),
    ).fetchone()
    if not row:
        reject(404, "No live proposal")
    t = SPEC.get(row["name"])
    if not t or not t.confirmation or t.name not in settings(db)["tools"]:
        reject(403, "Tool disabled")
    args = t.parameters.model_validate_json(row["args"])
    result = t.commit(db, owner, args, pid)
    db.execute("DELETE FROM pending WHERE id=?", (pid,))
    record(db, "tool_confirmed", t.name)
    return result
