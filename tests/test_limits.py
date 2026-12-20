import asyncio
import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from openfish.app import create_app
from openfish.jobs import tick
from openfish.store import connect, reserve, settle, UTC, settings
from openfish.tools import fetch


class LimitsCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.c = TestClient(create_app(self.root))
        self.addCleanup(self.c.close)
        self.h = {"Authorization": "Bearer " + (self.root / "chat.key").read_text()}

    def test_opt_in_greeting(self):
        with connect(self.root) as db:
            db.execute("UPDATE settings SET v='0' WHERE k='backup_hours'")
        tick(self.root, 10 * 3600)
        self.assertFalse(self.c.get("/api/inbox", headers=self.h).json())
        self.c.put(
            "/api/greeting", headers=self.h, json={"hour": 10, "body": "morning"}
        ).raise_for_status()
        tick(self.root, 10 * 3600)
        tick(self.root, 10 * 3600)
        tick(self.root, 34 * 3600)
        self.assertEqual(len(self.c.get("/api/inbox", headers=self.h).json()), 2)
        self.c.put(
            "/api/greeting", headers=self.h, json={"hour": 23, "body": "skip"}
        ).raise_for_status()
        tick(self.root, 47 * 3600)
        self.assertEqual(len(self.c.get("/api/inbox", headers=self.h).json()), 2)
        with connect(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM ledger").fetchone()[0], 0)

    def test_overrun_and_uncertain(self):
        fixed = dt.datetime(2026, 1, 1, 12, tzinfo=UTC)
        rid = reserve(self.root, "unexpected", 5, fixed)
        settle(self.root, rid, 6, (23, 2), "settled")
        with connect(self.root) as db:
            self.assertTrue(settings(db)["billing_frozen"])
            self.assertEqual(
                tuple(db.execute("SELECT cost,state FROM ledger").fetchone()),
                (6, "bound_exceeded"),
            )
        from fastapi import HTTPException

        with self.assertRaises(HTTPException):
            reserve(self.root, "unexpected", 1, fixed)

    def test_fetch_policy(self):
        class Content:
            def __init__(self, body):
                self.body = body

            async def iter_chunked(self, n):
                for i in range(0, len(self.body), n):
                    yield self.body[i : i + n]

        class Response:
            def __init__(self, status, ctype, body, headers=None):
                self.status, self.content_type, self.content = (
                    status,
                    ctype,
                    Content(body),
                )
                self.headers = headers or {}
                self.url = "https://docs.example/page"

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        class Session:
            def __init__(self, **opts):
                self.connector = opts["connector"]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                await self.connector.close()

            def get(self, *args, **kwargs):
                return resp

        with patch("openfish.tools.aiohttp.ClientSession", Session):
            for resp in [
                Response(
                    302,
                    "text/plain",
                    b"",
                    {"Location": "https://elsewhere.example/page"},
                ),
                Response(200, "application/octet-stream", b"data"),
                Response(200, "text/plain", b"a" * 196609),
            ]:
                with self.assertRaises(ValueError):
                    asyncio.run(
                        fetch(
                            "https://docs.example/page",
                            {"docs.example"},
                            {"text/plain"},
                        )
                    )
            resp = Response(200, "text/plain", b"hello")
            self.assertEqual(
                asyncio.run(
                    fetch("https://docs.example/page", {"docs.example"}, {"text/plain"})
                )[0],
                "hello",
            )
