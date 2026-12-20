import io
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from PIL import Image
from openfish.app import create_app
from openfish.media import mock_audio
from openfish.provider import Profile
from openfish.tools import public_ip, validate_url


class MediaCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.root = root
        self.c = TestClient(create_app(root))
        self.addCleanup(self.c.close)
        admin = {"Authorization": "Bearer " + (root / "admin.key").read_text()}
        self.h = {"Authorization": "Bearer " + (root / "chat.key").read_text()}
        cfg = self.c.get("/api/admin", headers=admin).json()["settings"]
        cfg["routes"].update(
            {t: ["mock"] for t in ["vision", "embedding", "asr", "tts"]}
        )
        self.c.put("/api/admin/settings", headers=admin, json=cfg).raise_for_status()

    def test_chat_and_image_thread_isolation_after_reopen(self):
        from openfish.core import context
        from openfish.store import initialize

        a, b = "a" * 32, "b" * 32
        self.c.post("/api/chat", params={"thread": a}, headers=self.h,
                    json={"text": "水杯放在窗台"}).raise_for_status()
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), "teal").save(buf, format="PNG")
        self.c.post("/api/vision", params={"thread": b, "prompt": "看一下这张图"},
                    headers=self.h, content=buf.getvalue()).raise_for_status()
        initialize(self.root)
        with TestClient(create_app(self.root)) as client:
            rows = client.get("/api/threads", headers=self.h).json()["items"]
            self.assertEqual([row["thread"] for row in rows], [b, a])
            for uid, expected in [(a, "水杯放在窗台"), (b, "看一下这张图")]:
                hist = client.get("/api/history", params={"thread": uid}, headers=self.h).json()
                self.assertEqual([x["body"] for x in hist if x["role"]=="user"], [expected])
                ctx = context(self.root, "personal", "继续", uid)
                self.assertEqual(ctx[2]["content"], expected)
                self.assertEqual(len(ctx), 5)
            self.assertEqual(client.get("/api/history", headers=self.h).json(), [])

    def test_media(self):
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), "teal").save(buf, format="PNG")
        r = self.c.post("/api/vision", headers=self.h, content=buf.getvalue())
        self.assertIn("图片", r.json()["reply"])
        self.assertEqual(
            self.c.post("/api/asr", headers=self.h, content=mock_audio()).status_code,
            200,
        )
        self.assertEqual(
            self.c.post("/api/tts", headers=self.h, json={"text": "你好"}).content[:4],
            b"RIFF",
        )
        for url in ("asr", "vision"):
            self.assertEqual(
                self.c.post(
                    "/api/" + url, headers=self.h, content=b"not media"
                ).status_code,
                422,
            )

    def test_document_semantic(self):
        for name, doc in [
            ("walk.txt", "walk in the park"),
            ("food.md", "coffee coffee"),
        ]:
            self.c.post(
                "/api/files/" + name, headers=self.h, content=doc
            ).raise_for_status()
        rows = self.c.post(
            "/api/semantic", headers=self.h, json={"text": "coffee"}
        ).json()
        self.assertEqual(rows[0]["source"], "food.md")
        self.assertEqual(rows[0]["kind"], "external")

    def test_resource_and_policy(self):
        self.assertEqual(
            self.c.post(
                "/api/files/me.txt", headers=self.h, content=b"a" * 1500001
            ).status_code,
            413,
        )
        self.assertEqual(
            self.c.post(
                "/api/files/me.sqlite", headers=self.h, content=b"text"
            ).status_code,
            422,
        )
        with self.assertRaises(ValueError):
            public_ip("127.0.0.1")
        with self.assertRaises(ValueError):
            public_ip("169.254.169.254")
        with self.assertRaises(ValueError):
            validate_url("https://unlisted.example/doc", {"allowed.example"})
        self.assertEqual(public_ip("93.184.216.34"), "93.184.216.34")
        with self.assertRaises(ValueError):
            Profile.model_validate(
                {"url": "https://example.com", "model": "test", "tasks": ["chat"]}
            )
