"""Model context budgets for the Linux Agent, independent of retained history."""
import functools
import json
import math
import os
import re

MAX_TOKENS = 1_048_576
MIN_OVERRIDE = 4096


def enabled():
    return os.environ.get("OPENFISH_MODE") == "companion" or (os.name != "nt" and os.environ.get("OPENFISH_MODE") == "linux-agent")


def known_window(profile):
    model = profile.model.casefold().partition(":")[0].rsplit("/", 1)[-1]
    if (
        model in {"deepseek-v4.1-flash", "deepseek-v4.1-flash-1017", "deepseek-flash"}
        and profile.url in {"https://api-inference.modelscope.cn/v1", "https://api.deepseek.com", "https://api.deepseek.com/v1"}
    ):
        return 1_000_000
    return None


def prompt_limit(profile, requested=0):
    window = known_window(profile)
    limit = min(profile.input_limit, max(1, window - profile.output_limit)) if window else profile.input_limit
    return min(limit, requested) if requested else limit


def override(root, owner):
    from .store import connect
    with connect(root) as db:
        row = db.execute("SELECT tokens FROM context_budget WHERE owner=?", (owner,)).fetchone()
    return row[0] if row else 0


def set_override(root, owner, tokens):
    from .store import connect
    with connect(root) as db:
        if not tokens:
            db.execute("DELETE FROM context_budget WHERE owner=?", (owner,))
        else:
            db.execute("INSERT OR REPLACE INTO context_budget VALUES(?,?)", (owner, tokens))


def parse_override(arg):
    if arg.lower() in ("auto", "default"):
        return 0
    if not re.fullmatch(r"[0-9]{1,7}[kK]?", arg):
        raise ValueError("token count")
    value = int(arg.rstrip("kK")) * (1000 if arg[-1:].lower() == "k" else 1)
    if not MIN_OVERRIDE <= value <= MAX_TOKENS:
        raise ValueError("outside context range")
    return value


@functools.lru_cache(maxsize=1)
def _tokenizer(path):
    if path:
        try:
            from tokenizers import Tokenizer
            return Tokenizer.from_file(path)
        except Exception:
            return None
    return None


def tokenizer_for(profile):
    return _tokenizer(os.environ.get("OPENFISH_DEEPSEEK_V41_TOKENIZER", "")) if profile and known_window(profile) else None


def text_tokens(text, tokenizer=None):
    if tokenizer:
        return len(tokenizer.encode(text, add_special_tokens=False).ids)
    # Estimate multilingual text conservatively; do not count base64 as tokens.
    ascii_chars = len(text.encode("ascii", errors="ignore"))
    return math.ceil(ascii_chars / 3) + (len(text) - ascii_chars)


def message_tokens(message, tokenizer=None):
    count = 8
    body = message.get("content")
    if isinstance(body, str):
        count += text_tokens(body, tokenizer)
    elif isinstance(body, list):
        for part in body:
            if part.get("type") == "image_url":
                count += 2048
            elif isinstance(part.get("text"), str):
                count += text_tokens(part["text"], tokenizer)
    if message.get("tool_calls"):
        count += text_tokens(json.dumps(message["tool_calls"], ensure_ascii=False), tokenizer)
    return count


def request_tokens(messages, tools, tokenizer=None):
    overhead = 64 + (text_tokens(json.dumps(tools, ensure_ascii=False), tokenizer) if tools else 0)
    return overhead + sum(message_tokens(item, tokenizer) for item in messages)


def _groups(messages):
    """Preserve entire tool exchanges and user/assistant pairs during trimming."""
    groups = []
    for item in messages:
        role = item["role"]
        last = groups[-1] if groups else []
        if role == "tool" and last and last[0].get("tool_calls"):
            last.append(item)
        elif role == "assistant" and not item.get("tool_calls") and last and last[0]["role"] == "user":
            last.append(item)
        else:
            groups.append([item])
    return groups


def fit(messages, tools, limit, tokenizer=None):
    # Core injects a trusted system guide and one personality/memory data message.
    prefix_len = 2 if len(messages) >= 3 and messages[0]["role"] == "system" and messages[1]["role"] == "user" else 0
    prefix = messages[:prefix_len]
    groups = _groups(messages[prefix_len:])
    prompt = next((i for i in range(len(groups) - 1, -1, -1) if groups[i][0]["role"] == "user"), -1)
    # The original task request, latest tool result and trusted instructions must survive.
    required = {j for j in (prompt, len(groups) - 1) if j >= 0}
    costs = [sum(message_tokens(m, tokenizer) for m in g) for g in groups]
    used = request_tokens(prefix, tools, tokenizer) + sum(costs[i] for i in required)
    if used > limit:
        return None, used
    for i in range(len(groups) - 1, -1, -1):
        if i in required:
            continue
        if used + costs[i] > limit:
            break
        required.add(i)
        used += costs[i]
    chosen = prefix + [item for i in sorted(required) for item in groups[i]]
    return chosen, used


def reserve_input(estimated, limit):
    # Allow for provider framing and image token accounting while keeping reservation
    # tied to what was sent instead of reserving an entire context on every round.
    return min(limit, math.ceil(estimated * 1.22) + 256)

