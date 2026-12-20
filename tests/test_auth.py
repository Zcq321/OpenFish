import asyncio
import tempfile
from pathlib import Path
from unittest import TestCase
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openfish.app import create_app
from openfish.provider import check_message
from openfish.store import initialize, connect
from openfish.provider import tokens, profiles


class AuthorizationCase(TestCase):
    def test_rotation_and_tool_offer(self):
        with tempfile.TemporaryDirectory() as temp:
            root = initialize(Path(temp))
            old = (root / "chat.key").read_text()
            (root / "chat.key").write_text("replacement-for-private-fixture-only-123")
            with TestClient(create_app(root)) as c:
                self.assertEqual(
                    c.get(
                        "/api/me", headers={"Authorization": "Bearer " + old}
                    ).status_code,
                    401,
                )
            call = {
                "type": "function",
                "id": "x",
                "function": {"name": "memory_search", "arguments": "{}"},
            }
            with self.assertRaises(HTTPException):
                check_message({"tool_calls": [call]}, [])
            with self.assertRaises(ValueError):
                check_message({"content": None, "tool_calls": []}, [])

    def test_consumer_closes_stream(self):
        with tempfile.TemporaryDirectory() as temp:
            root = initialize(Path(temp))

            async def read_one():
                stream = tokens(
                    root, profiles(), "chat", [{"role": "user", "content": "demo"}]
                )
                self.assertTrue(await anext(stream))
                await stream.aclose()

            asyncio.run(read_one())
            with connect(root) as db:
                self.assertEqual(
                    db.execute("SELECT state FROM ledger").fetchone()[0], "uncertain"
                )
