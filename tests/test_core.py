import concurrent.futures
import datetime as dt
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openfish.app import create_app
from openfish.store import reserve, settle, UTC
from openfish.jobs import tick


class AppCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client = TestClient(create_app(self.root))
        self.addCleanup(self.client.close)
        self.chat = {"Authorization": "Bearer " + (self.root / "chat.key").read_text()}
        self.admin = {
            "Authorization": "Bearer " + (self.root / "admin.key").read_text()
        }

    def req(self, method, path, user=None, **kwargs):
        return self.client.request(
            method,
            "/api/" + path,
            headers=self.chat if user is None else user,
            **kwargs,
        )

    def cfg(self, **updates):
        cfg = self.req("GET", "admin", self.admin).json()["settings"] | updates
        r = self.req("PUT", "admin/settings", self.admin, json=cfg)
        self.assertEqual(r.status_code, 200, r.text)

    def second(self):
        token = self.req("POST", "admin/identity", self.admin).json()["chat_token"]
        return {"Authorization": "Bearer " + token}

    def test_entry_and_roles(self):
        self.assertIn("OpenFish", self.client.get("/").text)
        self.assertEqual(self.req("GET", "admin", {}).status_code, 401)
        self.assertEqual(self.req("GET", "admin").status_code, 403)
        self.assertEqual(
            self.req("POST", "chat", self.admin, json={"text": "Hi"}).status_code, 403
        )
        self.assertIn(
            "hello", self.req("POST", "chat", json={"text": "hello"}).json()["reply"]
        )
        lines = self.req("POST", "stream", json={"text": "fish"}).text.splitlines()
        self.assertTrue(json.loads(lines[-1])["done"])
        self.assertEqual(len(self.req("GET", "history").json()), 4)

    def test_memory_version_isolation(self):
        self.req("POST", "chat", json={"text": "记住：周五去散步"})
        self.assertEqual(self.req("GET", "memory").json()[0]["kind"], "episodic")
        m = {"kind": "external", "source": "notes.md", "body": "周五去散步"}
        mid = self.req("POST", "memory", json=m).json()["id"]
        self.assertEqual(self.req("POST", "memory", json=m).json()["id"], mid)
        other = self.second()
        self.assertEqual(self.req("GET", "memory", other).json(), [])
        self.assertEqual(
            self.req(
                "PATCH", f"memory/{mid}", other, json={"expected": 1, "body": "x"}
            ).status_code,
            404,
        )
        for payload in (
            {"expected": 1, "body": "other"},
            {"expected": 2, "deleted": True},
            {"expected": 3, "rollback": 1},
        ):
            self.assertEqual(
                self.req("PATCH", f"memory/{mid}", json=payload).status_code, 200
            )
        self.assertEqual(
            self.req(
                "PATCH", f"memory/{mid}", json={"expected": 1, "body": "old"}
            ).status_code,
            409,
        )
        self.assertEqual(self.req("GET", "memory").json()[0]["kind"], "external")

    def test_personality_zip(self):
        raw = self.req("GET", "persona-export").content
        self.assertEqual(len(zipfile.ZipFile(io.BytesIO(raw)).namelist()), 5)
        for name, mode in (
            ("../SOUL.md", stat.S_IFREG),
            ("SOUL.md", stat.S_IFLNK),
            ("routes.json", stat.S_IFREG),
        ):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                member = zipfile.ZipInfo(name)
                member.external_attr = mode << 16
                z.writestr(member, "text")
            self.assertEqual(
                self.req("POST", "persona-import", content=buf.getvalue()).status_code,
                422,
            )
        self.req("PUT", "persona/SOUL.md", json={"body": "Hello"})
        self.assertEqual(self.req("GET", "persona").json()["SOUL.md"], "Hello")
        self.assertEqual(
            self.req("POST", "persona-import", content=raw).status_code, 200
        )
        self.assertNotEqual(self.req("GET", "persona").json()["SOUL.md"], "Hello")

    def test_qq_private_fixture(self):
        self.cfg(qq_bot="100")
        self.req(
            "POST",
            "admin/bind",
            self.admin,
            json={"qq_user": "200", "owner": "personal"},
        )
        msg = {
            "post_type": "message",
            "message_type": "private",
            "sub_type": "friend",
            "self_id": 100,
            "user_id": 200,
            "time": int(time.time()),
            "message_id": 8,
            "message": [{"type": "text", "data": {"text": "hello qq"}}],
        }

        def post(msg):
            raw = json.dumps(msg).encode()
            sig = hmac.new(b"q" * 32, raw, hashlib.sha1).hexdigest()
            return self.client.post(
                "/api/onebot", content=raw, headers={"x-signature": "sha1=" + sig}
            )

        with patch.dict(os.environ, OPENFISH_QQ_SECRET="q" * 32):
            self.assertEqual(
                self.client.post("/api/onebot", content=b"{}").status_code, 401
            )
            self.assertEqual(post(msg | {"message_type": "group"}).json(), {})
            self.assertEqual(post(msg | {"user_id": 201}).status_code, 403)
            self.assertIn("hello qq", post(msg).json()["reply"][0]["data"]["text"])
            self.assertEqual(post(msg).json(), {})
        self.assertEqual(len(self.req("GET", "history").json()), 2)

    def test_exact_confirm(self):
        self.cfg(tools=["memory_add"])
        p = self.req(
            "POST", "chat", json={"text": '/tool memory_add {"text":"tea"}'}
        ).json()["proposal"]
        self.assertEqual(self.req("GET", "memory").json(), [])
        path = "confirm/" + p["confirmation"]
        self.assertEqual(self.req("POST", path, self.second()).status_code, 404)
        self.assertEqual(self.req("POST", path).status_code, 200)
        self.assertEqual(self.req("POST", path).status_code, 404)
        self.assertEqual(self.req("GET", "memory").json()[0]["body"], "tea")

    def test_backup_restore_and_scheduler(self):
        self.cfg(quiet_start=0, quiet_end=0, backup_hours=1)
        self.req("POST", "memory", json={"body": "old", "kind": "core"})
        tick(self.root, 1700000000)
        name = self.req("GET", "admin", self.admin).json()["backups"][0]
        self.req("POST", "memory", json={"body": "new", "kind": "core"})
        self.req("POST", "jobs", json={"body": "stretch", "due": 1})
        tick(self.root)
        tick(self.root)
        self.assertEqual(len(self.req("GET", "inbox").json()), 1)
        self.cfg(day=200)
        self.assertEqual(
            self.req("POST", "admin/restore/" + name, self.admin).status_code, 200
        )
        self.assertEqual(len(self.req("GET", "memory").json()), 1)
        self.assertEqual(len(self.req("GET", "inbox").json()), 1)
        self.assertEqual(
            self.req("GET", "admin", self.admin).json()["settings"]["day"], 200
        )

    def test_budget_atomic_periods(self):
        self.cfg(day=10, month=15)
        t = dt.datetime(2026, 1, 1, 12, tzinfo=UTC)

        def call(_):
            try:
                return reserve(self.root, "paid", 10, t)
            except HTTPException as e:
                return e.status_code

        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            results = list(pool.map(call, range(6)))
        self.assertEqual(results.count(402), 5)
        rid = next(x for x in results if isinstance(x, str))
        settle(self.root, rid, 5, (2, 1), "settled")
        rid = reserve(self.root, "paid", 10, t + dt.timedelta(days=1))
        settle(self.root, rid)
        with self.assertRaises(HTTPException):
            reserve(self.root, "paid", 1, t + dt.timedelta(days=2))
        with self.assertRaises(HTTPException):
            reserve(self.root, "paid", 0, t.replace(hour=23, minute=59, second=45))
        self.assertTrue(reserve(self.root, "paid", 10, t.replace(month=2)))
