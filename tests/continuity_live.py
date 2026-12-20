"""Opt-in, two synthetic requests to a configured ModelScope profile. No production DB."""

import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openfish import core, provider, store


async def probe():
    key = os.environ.get("OPENFISH_KEY_PROBE", "")
    if not key and os.environ.get("OPENFISH_PROBE_KEY_FILE"):
        key = Path(os.environ["OPENFISH_PROBE_KEY_FILE"]).read_text("utf-8-sig").strip()
    if not re.fullmatch(r"ms-[A-Za-z0-9_-]{20,120}", key):
        raise SystemExit("Missing test key. Use OPENFISH_KEY_PROBE or OPENFISH_PROBE_KEY_FILE")
    os.environ["OPENFISH_KEY_PROBE"] = key
    os.environ["OPENFISH_MODE"] = "companion"
    profile = provider.Profile(
        model="deepseek-ai/DeepSeek-V4.1-Flash-1017",
        url="https://api-inference.modelscope.cn/v1",
        tasks=["chat"],
        input_limit=8192,
        output_limit=1536,
        input_rate=0,
        output_rate=0,
        fixed_cap=10000,
        functions=True,
        streaming=False,
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = store.initialize(Path(tmp))
        code = "纸翼" + secrets.token_hex(3)
        with store.connect(root) as db:
            store.write_persona(db, "personal", "IDENTITY.md", "我叫星舟，是你的日常伙伴。")
            cfg = store.settings(db)["routes"]
            cfg["chat"] = ["probe"]
            db.execute("UPDATE settings SET v=? WHERE k='routes'", (json.dumps(cfg),))
            db.execute("UPDATE settings SET v='[]' WHERE k='tools'")
            db.execute("UPDATE settings SET v='20000' WHERE k='day'")
        reg = {"probe": profile}

        async def say(text):
            return (await core.chat(root, reg, "personal", text))["reply"]

        await say("请记住，我们约定的旅行暗号是" + code)
        assert "v2" in await say("/memory pin 1")
        await say("/new")
        assert len(core.context(root, "personal", "确认")) == 3
        store.initialize(root)
        reply = await say("你叫什么？我们约定的旅行暗号是什么？请只回复名字和完整暗号。")
        with store.connect(root) as db:
            calls = db.execute("SELECT count(*) FROM ledger WHERE state='settled'").fetchone()[0]
        print(
            json.dumps(
                {
                    "model": profile.model,
                    "settled": calls,
                    "name": "星舟" in reply,
                    "core_recall": code.lower() in reply.lower(),
                }
            )
        )
        assert calls == 2 and "星舟" in reply and code.lower() in reply.lower()


if __name__ == "__main__":
    try:
        asyncio.run(probe())
    except Exception as e:
        print("Probe failed", type(e).__name__, getattr(e, "status_code", ""))
        sys.exit(1)
