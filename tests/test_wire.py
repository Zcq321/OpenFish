"""Loopback protocol fixture. No API credentials or internet needed."""

import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
from openfish.app import create_app
from openfish.media import mock_audio, mock_vectors


class WireCase(unittest.TestCase):
    def setUp(self):
        self.calls = []
        calls = self.calls

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, body, status=200, content_type="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                obj = {} if self.path.endswith("transcriptions") else json.loads(raw)
                calls.append(
                    (
                        self.path,
                        obj.get("model"),
                        self.headers.get("Authorization") == "Bearer fixture-only",
                    )
                )
                if self.path.endswith("embeddings"):
                    result = {
                        "data": [
                            {"index": i, "embedding": v}
                            for i, v in enumerate(mock_vectors(obj["input"]))
                        ]
                    }
                elif self.path.endswith("speech"):
                    self.send(mock_audio(), content_type="audio/wav")
                    return
                elif self.path.endswith("transcriptions"):
                    if b"recording.wav" not in raw:
                        return self.send(b"{}", 400)
                    result = {"text": "wire transcript"}
                elif obj.get("model") == "unavailable":
                    self.send(b"{}", 503)
                    return
                elif obj.get("stream"):
                    delta = b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
                    end = b'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":2}}\n\ndata: [DONE]\n\n'
                    self.send(
                        delta + (b"" if obj["model"] == "partial" else end),
                        content_type="text/event-stream",
                    )
                    return
                else:
                    if obj.get("tools") and obj["messages"][-1]["role"] != "tool":
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "wire-tool",
                                    "type": "function",
                                    "function": {
                                        "name": "memory_search",
                                        "arguments": '{"query":"tea"}',
                                    },
                                }
                            ],
                        }
                    else:
                        msg = {"role": "assistant", "content": "wire answer"}
                    result = {
                        "choices": [{"message": msg}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                    }
                self.send(json.dumps(result).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = {}
        for name in ("good", "partial", "unavailable"):
            cfg[name] = {
                "url": f"http://127.0.0.1:{server.server_port}/v1",
                "model": name,
                "tasks": ["chat", "vision", "asr", "tts", "embedding"],
                "input_limit": 64000,
                "output_limit": 64,
                "input_rate": 1,
                "output_rate": 2,
                "fixed_cap": 3,
                "functions": True,
                "streaming": True,
            }
        f = root / "profiles.json"
        f.write_text(json.dumps(cfg))
        env = patch.dict(
            os.environ, OPENFISH_PROFILES=str(f), OPENFISH_KEY_GOOD="fixture-only"
        )
        env.start()
        self.addCleanup(env.stop)
        self.c = TestClient(create_app(root))
        self.addCleanup(self.c.close)
        self.h = {"Authorization": "Bearer " + (root / "chat.key").read_text()}
        self.a = {"Authorization": "Bearer " + (root / "admin.key").read_text()}

    def route(self, names, **updates):
        cfg = self.c.get("/api/admin", headers=self.a).json()["settings"]
        cfg["routes"].update(
            {t: ["good"] for t in ("asr", "tts", "embedding", "vision")}
        )
        cfg["routes"]["chat"] = names
        self.c.put(
            "/api/admin/settings", headers=self.a, json=cfg | updates
        ).raise_for_status()

    def test_preforward_failover_and_accounting(self):
        self.route(["unavailable", "good"], tools=["memory_search"])
        r = self.c.post("/api/chat", headers=self.h, json={"text": "tea"})
        self.assertEqual(r.json()["reply"], "wire answer")
        self.assertEqual(
            [x[1] for x in self.calls], ["unavailable", "good", "unavailable", "good"]
        )
        self.assertTrue(all(k for _, m, k in self.calls if m == "good"))
        d = self.c.get("/api/admin", headers=self.a)
        self.assertNotIn("fixture-only", d.text)
        used = {r["state"]: r["micro_usd"] for r in d.json()["usage"]}
        self.assertEqual(used, {"uncertain": 136, "settled": 10})

    def test_stream_no_replay(self):
        self.route(["partial", "good"])
        data = [
            json.loads(s)
            for s in self.c.post(
                "/api/stream", headers=self.h, json={"text": "one"}
            ).text.splitlines()
        ]
        self.assertEqual(data[0], {"delta": "first"})
        self.assertEqual(data[-1]["status"], 502)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.c.get("/api/history", headers=self.h).json(), [])
        self.route(["good"])
        self.assertTrue(
            json.loads(
                self.c.post(
                    "/api/stream", headers=self.h, json={"text": "two"}
                ).text.splitlines()[-1]
            )["done"]
        )

    def test_wire_media_and_budget(self):
        self.route(["good"])
        self.assertEqual(
            self.c.post("/api/asr", headers=self.h, content=mock_audio()).json()[
                "text"
            ],
            "wire transcript",
        )
        self.assertEqual(
            self.c.post("/api/tts", headers=self.h, json={"text": "test"}).content[:4],
            b"RIFF",
        )
        self.c.post("/api/files/paper.txt", headers=self.h, content="notes")
        self.assertTrue(
            self.c.post("/api/semantic", headers=self.h, json={"text": "notes"}).json()
        )
        buf = io.BytesIO()
        Image.new("RGB", (8, 8)).save(buf, format="PNG")
        self.assertEqual(
            self.c.post("/api/vision", headers=self.h, content=buf.getvalue()).json()[
                "reply"
            ],
            "wire answer",
        )
        before = len(self.calls)
        self.route(["good"], day=0)
        self.assertEqual(
            self.c.post("/api/chat", headers=self.h, json={"text": "hi"}).status_code,
            402,
        )
        self.assertEqual(len(self.calls), before)
