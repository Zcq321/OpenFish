from . import context_window as cw, database

"""Configured provider destinations are separate from web-tool egress."""

import asyncio
import contextvars
import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from . import events
from .store import reserve, settle, reject, settings, connect, record

TASKS = {"chat", "reason", "organize", "vision", "asr", "tts", "embedding"}

# Why the last model request of this task failed. "No provider completed the
# request" alone left two stopped production tasks and nothing to diagnose.
failure = contextvars.ContextVar("openfish_provider_failure", default="")


async def note_failure(root, name, reason):
    failure.set(reason)
    if not reason:
        return

    def write(root):
        with connect(root) as db:
            record(db, "provider_failed", name + " · " + reason[:200])

    try:
        await database.call(write, root)
    except Exception:
        pass  # The audit note is diagnostics; it must not change the outcome.


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: str
    model: str = Field(min_length=1, max_length=128)
    tasks: list[str]
    input_limit: int = Field(ge=64, le=cw.MAX_TOKENS)
    output_limit: int = Field(ge=1, le=65536)
    input_rate: int = Field(ge=0, le=10000000)
    output_rate: int = Field(ge=0, le=10000000)
    fixed_cap: int = Field(ge=0, le=1000000000)
    functions: bool = False
    streaming: bool = False

    @field_validator("url")
    @classmethod
    def endpoint(cls, v):
        u = urlsplit(v)
        local = u.hostname in ("localhost", "127.0.0.1", "::1")
        if (
            not u.hostname
            or u.username
            or u.password
            or u.query
            or u.fragment
            or (u.scheme != "https" and not (local and u.scheme == "http"))
        ):
            raise ValueError("Explicit HTTPS endpoint or HTTP loopback required")
        return v.rstrip("/")

    @model_validator(mode="after")
    def caps(self):
        if not self.tasks or set(self.tasks) - TASKS:
            raise ValueError("Invalid task")
        return self

    def price(self, i, o):
        return (i * self.input_rate + 999) // 1000 + (
            o * self.output_rate + 999
        ) // 1000

    def cap(self):
        return self.fixed_cap + self.price(self.input_limit, self.output_limit)


def profiles():
    result = {
        "mock": Profile(
            url="http://127.0.0.1",
            model="local-mock",
            tasks=sorted(TASKS),
            input_limit=100000,
            output_limit=512,
            input_rate=0,
            output_rate=0,
            fixed_cap=0,
            functions=True,
            streaming=True,
        )
    }
    path = os.environ.get("OPENFISH_PROFILES")
    if path:
        raw = json.loads(Path(path).read_text())
        for name, spec in raw.items():
            if not re.fullmatch("[a-z][a-z0-9_]{0,31}", name) or name == "mock":
                raise ValueError("Invalid profile name")
            result[name] = Profile.model_validate(spec)
    return result


def candidates(root, registry, task, streaming=False):
    with connect(root) as db:
        route = settings(db)["routes"].get(task, [])
    found = [
        (n, registry[n])
        for n in route
        if n in registry
        and task in registry[n].tasks
        and (not streaming or registry[n].streaming)
    ]
    if not found:
        reject(503, "No enabled capable route")
    return found[:3]


async def status_reason(response):
    """The provider's own explanation of a failed request, read while the response is still open."""
    detail = ""
    try:
        await response.aread()
        body = response.json()
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            detail = " ".join(str(error[k]) for k in ("type", "code", "message") if error.get(k) is not None)
        elif isinstance(error, str):
            detail = error
    except (ValueError, AttributeError):
        pass
    from .archive import clean

    detail = " ".join(clean(detail)[:160].split())
    return "model service answered HTTP " + str(response.status_code) + (": " + detail if detail else "")


async def checked_status(response):
    if response.status_code < 400:
        return
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        # Kept on the exception because the response is closed by the time the caller handles it.
        exc.provider_reason = await status_reason(response)
        raise


async def bounded(response, limit):
    await checked_status(response)
    if response.headers.get("content-encoding", "identity") != "identity":
        raise ValueError("Compressed provider response")
    data = bytearray()
    async for chunk in response.aiter_bytes(16384):
        data.extend(chunk)
        if len(data) > limit:
            raise ValueError("response limit")
    return bytes(data)


def client(name):
    key = os.environ.get("OPENFISH_KEY_" + name.upper())
    return httpx.AsyncClient(
        timeout=httpx.Timeout(55, connect=4),
        trust_env=False,
        follow_redirects=False,
        headers={
            "Accept-Encoding": "identity",
            **({"Authorization": "Bearer " + key} if key else {}),
        },
    )


def connection(name,p,check=None):
    if hasattr(p,"_auth"):
        from .catalog import client as secured
        return secured(p.url,p._auth,check)
    return client(name)


def account(root, rid, p, usage):
    if not isinstance(usage, dict):
        settle(root, rid)
        return
    i, o = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if type(i) != int or type(o) != int or min(i, o) < 0:
        settle(root, rid)
    else:
        if i > p.input_limit or o > p.output_limit:
            settle(
                root,
                rid,
                min(10**15, max(p.cap(), p.fixed_cap + p.price(i, o))),
                (min(i, 10**15), min(o, 10**15)),
                "bound_exceeded",
            )
            reject(503, "Provider exceeded configured usage limit")
        settle(root, rid, p.fixed_cap + p.price(i, o), (i, o), "settled")


def mock(messages, tools):
    latest = messages[-1]
    if latest["role"] == "tool":
        return {"content": "工具结果 · " + str(latest["content"])[:2400]}
    body = latest["content"]
    if isinstance(body, list):
        return {"content": "模拟视觉 · 已收到图片。"}
    if tools and body.startswith("/tool "):
        _, name, args = body.split(" ", 2)
        return {
            "content": None,
            "tool_calls": [
                {
                    "type": "function",
                    "id": "fixture1",
                    "function": {"name": name, "arguments": args},
                }
            ],
        }
    return {"content": "OpenFish · " + body[:1200]}


def check_message(msg, offered, repair=False):
    """Accept one model message that may carry tool calls.

    With `repair` a well-formed call to a name that was not offered still
    reaches the executor, which answers it with an error the model can act on.
    Without it such a call stops the whole task.
    """
    if not isinstance(msg, dict):
        raise ValueError("Invalid response")
    calls = msg.get("tool_calls")
    if not calls:
        if not isinstance(msg.get("content"), str):
            raise ValueError("Missing reply")
        if not cw.enabled():
            msg["content"] = msg["content"][:8192]
        # A provider may send "tool_calls": null. `get(key, [])` keeps that
        # None, which later breaks iteration in guarded_batch. Normalise here
        # so a no-tool reply never carries a null tool_calls key downstream.
        msg.pop("tool_calls", None)
        return msg
    if not isinstance(calls, list) or not 1 <= len(calls) <= 100:
        reject(422, "Invalid tool batch")
    ids = set()
    clean = []
    unoffered = set()
    allowed = {t["function"]["name"] for t in offered}
    for call in calls:
        if (
            not isinstance(call, dict)
            or call.get("type") != "function"
            or not isinstance(call.get("function"), dict)
        ):
            raise ValueError("Malformed function call")
        function = call["function"]
        name, raw, cid = function.get("name"), function.get("arguments"), call.get("id")
        if not isinstance(name, str) or (
            name not in allowed and not (repair and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name))
        ):
            reject(403, "Function was not offered for this request")
        if name not in allowed:
            unoffered.add(name)
        if not isinstance(raw, str):
            raise ValueError("Malformed tool arguments")
        if len(raw.encode()) > 256 * 1024:
            if repair:
                return {"role": "assistant", "content": "", "truncated_tool": True}
            reject(422, "Tool arguments exceed 256 KiB")
        if (
            not isinstance(cid, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cid)
            or cid in ids
        ):
            # Some gateways leave the ID out or reuse one across calls. The
            # executor and every later request need one handle per call, so the
            # call is given one here; nothing else about it changes.
            cid = "call_" + secrets.token_hex(8)
        ids.add(cid)
        clean.append(
            {
                "type": "function",
                "id": cid,
                "function": {"name": name, "arguments": raw},
            }
        )
    return {
        **({"_unoffered": sorted(unoffered)} if unoffered else {}),
        "role": "assistant",
        "content": (msg.get("content") or "")[:None if cw.enabled() else 2048]
        if isinstance(msg.get("content"), str)
        else None,
        "tool_calls": clean,
    }


def guarded_batch(message):
    """Keep unoffered calls in the transcript, but never execute them."""
    blocked = set(message.pop("_unoffered", ()))
    return [dict(call, _not_offered=True) if call["function"]["name"] in blocked else call
            for call in (message.get("tool_calls") or [])]


def join_continuation(prefix, suffix):
    """Join a bounded number of answer segments without replaying an overlapped sentence."""
    if not prefix or not suffix:
        return prefix + suffix
    if suffix.startswith(prefix):
        return suffix
    for n in range(min(len(prefix), len(suffix), 512), 7, -1):
        if prefix.endswith(suffix[:n]):
            return prefix + suffix[n:]
    return prefix + suffix


async def completion(
    root, registry, task, messages, tools=(), *, only=None, before_send=None, expected=None,
    selection="", continuation=0, transient_retries=0, context_limit=0, observe=False, repair=False,
    output_cap=None
):
    """Complete one model turn.

    `observe` streams reasoning and answer text to the attached observer when
    the profile supports streaming. `repair` lets the executor, rather than a
    stopped task, answer a call to a tool that was not offered.
    """
    if selection:
        # Explicit choice from the local personal client. No fallback to another host.
        name, url, model = json.loads(selection)
        profile = registry.get(name)
        if not profile or (profile.url, profile.model) != (url, model) or task not in profile.tasks:
            reject(409, "Selected model changed")
        choices = [(name, profile)]
    else:
        choices = await database.call(candidates, root, registry, task)
    if only is not None:
        choices = [pair for pair in choices if pair[0] == only][:1]
    for name, p in choices:
        if expected is not None and p is not expected: reject(409,"Destination changed")
        if output_cap is not None:
            p = p.model_copy(update={"output_limit": min(p.output_limit, max(1, int(output_cap)))})
        spec = {"model": p.model, "messages": messages, "max_tokens": p.output_limit}
        if tools and p.functions:
            spec["tools"] = tools
        # Short outreach decisions have no tools and need the same direct-answer mode.
        if "tools" in spec or output_cap is not None:
            if (selection or os.environ.get("OPENFISH_MODE") == "linux-agent") and p.url == "https://api-inference.modelscope.cn/v1" and p.model.startswith("deepseek-ai/DeepSeek-V4"):
                # Tool turns are replayed without private reasoning.
                spec["enable_thinking"] = False
            elif (selection or os.environ.get("OPENFISH_MODE") == "linux-agent") and p.url in ("https://api.deepseek.com", "https://api.deepseek.com/v1"):
                # The official endpoint ignores enable_thinking, and with
                # reasoning on it spends the whole output budget thinking and
                # the tool call never arrives.
                spec["thinking"] = {"type": "disabled"}
        charged_input = p.input_limit
        if cw.enabled():
            limit = cw.prompt_limit(p, context_limit)
            from . import active
            if "tools" in spec:
                query = next((m["content"] for m in reversed(messages[2:]) if m["role"]=="user" and isinstance(m["content"],str)), "")
                selected=await asyncio.to_thread(active.bounded_tools,tools,limit,query,cw.tokenizer_for(p))
                if selected:
                    spec["tools"]=selected
                else:
                    spec.pop("tools")
            sent, size = await asyncio.to_thread(active.request, messages, spec.get("tools", []),
                                                  limit, cw.tokenizer_for(p), p, name, root)
            if sent is None:
                await note_failure(root, name, "the request is larger than this model's context window")
                continue
            spec["messages"] = sent
            charged_input = cw.reserve_input(size, limit)
        else:
            size = len(json.dumps(spec, ensure_ascii=False).encode())
            if size + 128 > p.input_limit:
                await note_failure(root, name, "the request is larger than this model's context window")
                continue
        cap = p.fixed_cap + p.price(charged_input, p.output_limit)
        rid = await database.call(
            reserve, root, name, cap, token_cap=charged_input + p.output_limit
        )
        try:
            # The answer is not streamed, so one read covers the whole
            # generation: a long file written in a single tool call used to hit
            # the 55s read timeout and pause the task with "provider
            # unavailable". Give the call room for a full output budget.
            async with asyncio.timeout(360):
                if before_send is not None:
                    before_send()
                if name == "mock":
                    await asyncio.sleep(0.012)
                    msg = mock(spec["messages"], spec.get("tools",[]))
                    if observe:
                        # The fixture streams the way a live provider would, so the
                        # progress feed can be exercised without a network model.
                        events.emit("attempt")
                        if isinstance(msg.get("content"), str):
                            for piece in (msg["content"][:12], msg["content"][12:]):
                                if piece:
                                    events.emit("text", delta=piece)
                    await database.call(
                        account,
                        root,
                        rid,
                        p,
                        {
                            "prompt_tokens": size,
                            "completion_tokens": min(p.output_limit, len(str(msg))),
                        },
                    )
                    return check_message(msg, spec.get("tools", []), repair=repair)
                live = observe and p.streaming and events.current.get() is not None
                if observe:
                    # Every round tells the watching client a model call began,
                    # even when the profile answers in one buffered response.
                    events.emit("attempt")
                async with (
                    connection(name,p,before_send) as http,
                    http.stream(
                        "POST", p.url + "/chat/completions",
                        json=spec | ({"stream": True, "stream_options": {"include_usage": True}} if live else {}),
                        timeout=httpx.Timeout(300, connect=4),
                    ) as r,
                ):
                    if live:
                        obj = await stream_response(r)
                    else:
                        obj = json.loads(await bounded(r, 2 * 1024 * 1024))
                choice = obj["choices"][0]
                msg = choice["message"]
                finish_reason = choice.get("finish_reason")
                await database.call(account, root, rid, p, obj.get("usage"))
                if finish_reason == "length" and continuation < 2:
                    # Discard incomplete tool calls. Only a complete follow-up response can reach the executor.
                    if msg.get("tool_calls"):
                        follow = messages + [
                            {"role": "assistant", "content": "The previous response reached the output limit. Its incomplete tool calls were discarded and none were executed."},
                            {"role": "user", "content": "Continue the task. Re-issue only complete, valid tool calls; first inspect state before repeating any operation."},
                        ]
                    else:
                        partial = msg.get("content") if isinstance(msg.get("content"), str) else ""
                        follow = messages + [{"role": "assistant", "content": partial[-16000:]}, {"role": "user", "content": "Continue exactly where the answer was cut off. Do not repeat text or claim an operation succeeded without its result."}]
                    events.emit("stage", stage="split" if msg.get("tool_calls") else "continue")
                    rest = await completion(root, registry, task, follow, tools, only=name, before_send=before_send, expected=expected, selection=selection, continuation=continuation + 1, context_limit=context_limit, observe=observe, repair=repair, output_cap=output_cap)
                    if not msg.get("tool_calls") and not rest.get("tool_calls") and not rest.get("truncated_tool"):
                        rest = dict(rest, content=join_continuation(partial, rest["content"]))
                    return rest
                if finish_reason == "length" and msg.get("tool_calls"):
                    return {
                        "role": "assistant",
                        "content": "模型未能在输出上限内生成完整的工具参数，截断的操作未执行。",
                        "finish_reason": "length",
                        "truncated_tool": True,
                    }
                checked = check_message(msg, spec.get("tools", []), repair=repair)
                if not checked.get("tool_calls") and finish_reason == "length":
                    checked["finish_reason"] = "length"
                return checked
        except httpx.HTTPStatusError as exc:
            await note_failure(root, name, await failure_reason(exc))
            if (cw.enabled() and len(choices)==1 and transient_retries < 2
                    and exc.response.status_code in (429, 502, 503, 504)):
                await database.call(settle, root, rid)
                try:
                    delay = min(30, max(2, int(exc.response.headers.get("Retry-After", ""))))
                except ValueError:
                    delay = 2 ** (transient_retries + 1)
                events.emit("stage", stage="retry", seconds=delay)
                await asyncio.sleep(delay)
                return await completion(
                    root, registry, task, messages, tools, only=name, before_send=before_send,
                    expected=expected, selection=selection, continuation=continuation,
                    transient_retries=transient_retries + 1, context_limit=context_limit,
                    observe=observe, repair=repair, output_cap=output_cap,
                )
            continue
        except (httpx.HTTPError, ValueError, TypeError, IndexError, KeyError, TimeoutError) as exc:
            await note_failure(root, name, await failure_reason(exc))
            continue
        finally:
            await database.call(settle, root, rid)
    reject(502, "No provider completed the request")


async def failure_reason(exc):
    """A short, credential-free reason a model request failed, for the audit log and the task record."""
    reason = getattr(exc, "provider_reason", None)
    if reason:
        return reason
    if isinstance(exc, httpx.HTTPStatusError):
        return "model service answered HTTP " + str(exc.response.status_code)
    if isinstance(exc, TimeoutError):
        return "the model service did not answer in time"
    if isinstance(exc, httpx.HTTPError):
        return "the connection to the model service failed"
    return "the model service returned a response that could not be read"


async def stream_response(response):
    """Read one server-sent-event completion into the shape of a buffered response.

    Reasoning and answer text are forwarded as they arrive. Tool calls arrive
    in fragments and are joined by their index before anything is executed.
    """
    await checked_status(response)
    if response.headers.get("content-encoding", "identity") != "identity":
        raise ValueError("Compressed provider stream")
    pending, total, usage, finish, ended = b"", 0, None, None, False
    text, reasoning, calls = [], [], {}
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > 16 * 1024 * 1024:
            raise ValueError("stream too long")
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                ended = True
                break
            obj = json.loads(data)
            if (
                not isinstance(obj, dict)
                or obj.get("error")
                or not isinstance(obj.get("choices"), list)
            ):
                raise ValueError("Invalid stream event")
            usage = obj.get("usage") or usage
            for choice in obj["choices"]:
                if not isinstance(choice, dict) or not isinstance(choice.get("delta"), dict):
                    raise ValueError("Invalid stream delta")
                finish = choice.get("finish_reason") or finish
                delta = choice["delta"]
                thought = delta.get("reasoning_content")
                if not isinstance(thought, str):
                    thought = delta.get("reasoning")
                if isinstance(thought, str) and thought:
                    reasoning.append(thought)
                    events.emit("reasoning", delta=thought)
                piece = delta.get("content")
                if piece:
                    if not isinstance(piece, str):
                        raise ValueError("invalid delta")
                    text.append(piece)
                    events.emit("text", delta=piece)
                for part in delta.get("tool_calls") or []:
                    if not isinstance(part, dict):
                        raise ValueError("Invalid tool call delta")
                    slot = calls.setdefault(part.get("index", 0), {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                    if isinstance(part.get("id"), str) and part["id"]:
                        slot["id"] = part["id"]
                    function = part.get("function")
                    if not isinstance(function, dict):
                        continue
                    for key in ("name", "arguments"):
                        fragment = function.get(key)
                        if fragment:
                            if not isinstance(fragment, str):
                                raise ValueError("Invalid tool call delta")
                            slot["function"][key] += fragment
        if ended:
            break
    if not ended:
        raise ValueError("incomplete stream")
    message = {"role": "assistant", "content": "".join(text)}
    if reasoning:
        message["reasoning_content"] = "".join(reasoning)
    if calls:
        message["tool_calls"] = [calls[index] for index in sorted(calls)]
    return {"choices": [{"message": message, "finish_reason": finish}], "usage": usage}


async def tokens(root, registry, task, messages, *, selection="", context_limit=0):
    choices = await database.call(candidates, root, registry, task, True)
    if selection:
        name, url, model = json.loads(selection)
        choices = [(n, p) for n, p in choices if n == name and (p.url, p.model) == (url, model)]
    for name, p in choices:
        spec = {
            "model": p.model,
            "messages": messages,
            "max_tokens": p.output_limit,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        charged_input = p.input_limit
        if cw.enabled():
            limit = cw.prompt_limit(p, context_limit)
            from . import active
            sent, size = await asyncio.to_thread(active.request, messages, [], limit, cw.tokenizer_for(p), p, name, root)
            if sent is None:
                continue
            spec["messages"] = sent
            charged_input = cw.reserve_input(size, limit)
        elif len(json.dumps(spec, ensure_ascii=False).encode()) + 128 > p.input_limit:
            continue
        rid = await database.call(
            reserve, root, name, p.fixed_cap + p.price(charged_input, p.output_limit),
            token_cap=charged_input + p.output_limit
        )
        forwarded = False
        try:
            async with asyncio.timeout(16):
                if name == "mock":
                    for piece in ("OpenFish · ", messages[-1]["content"][:1200]):
                        forwarded = True
                        yield piece
                    await database.call(settle, root, rid, 0, state="settled")
                    return
                async with (
                    connection(name,p) as http,
                    http.stream("POST", p.url + "/chat/completions", json=spec) as r,
                ):
                    r.raise_for_status()
                    if r.headers.get("content-encoding", "identity") != "identity":
                        raise ValueError("Compressed provider stream")
                    pending = b""
                    total = 0
                    usage = None
                    async for chunk in r.aiter_bytes():
                        total += len(chunk)
                        if total > 262144:
                            raise ValueError("stream too long")
                        pending += chunk
                        while b"\n" in pending:
                            line, pending = pending.split(b"\n", 1)
                            if not line.startswith(b"data:"):
                                continue
                            data = line[5:].strip()
                            if data == b"[DONE]":
                                await database.call(account, root, rid, p, usage)
                                return
                            obj = json.loads(data)
                            if (
                                not isinstance(obj, dict)
                                or obj.get("error")
                                or not isinstance(obj.get("choices"), list)
                            ):
                                raise ValueError("Invalid stream event")
                            usage = obj.get("usage") or usage
                            for choice in obj.get("choices", []):
                                if not isinstance(choice, dict) or not isinstance(
                                    choice.get("delta"), dict
                                ):
                                    raise ValueError("Invalid stream delta")
                                piece = choice.get("delta", {}).get("content")
                                if piece:
                                    if not isinstance(piece, str):
                                        raise ValueError("invalid delta")
                                    forwarded = True
                                    yield piece
                    raise ValueError("incomplete stream")
        except (httpx.HTTPError, ValueError, TypeError, KeyError, TimeoutError):
            if forwarded:
                reject(502, "Stream interrupted")
        finally:
            await database.call(settle, root, rid)
    reject(502, "No provider completed the stream")
