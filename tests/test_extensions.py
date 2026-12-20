import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, AsyncMock
from fastapi.testclient import TestClient
from openfish.app import create_app
from openfish.jobs import tick
from openfish.store import connect, initialize, settings
from openfish.sync import sync
from openfish import tools


class ExtensionCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name)
        self.root = initialize(self.base / "state")
        self.c = TestClient(create_app(self.root))
        self.addCleanup(self.c.close)
        self.admin = {
            "Authorization": "Bearer " + (self.root / "admin.key").read_text()
        }
        self.user = {"Authorization": "Bearer " + (self.root / "chat.key").read_text()}

    def test_markdown_hotload(self):
        p = self.base / "personality"
        p.mkdir()
        (p / "SOUL.md").write_text("Morning")
        (p / "settings.json").write_text('{"day":0}')
        with patch.dict(os.environ, OPENFISH_PERSONA_DIR=str(p)):
            tick(self.root)
            self.assertEqual(
                self.c.get("/api/persona", headers=self.user).json()["SOUL.md"],
                "Morning",
            )
            (p / "SOUL.md").write_text("Evening")
            tick(self.root)
            self.assertEqual(
                self.c.get("/api/persona", headers=self.user).json()["SOUL.md"],
                "Evening",
            )
        (p / "USER.md").symlink_to(p / "SOUL.md")
        with self.assertRaises(OSError):
            sync(self.root, p)
        link = self.base / "alias"
        link.symlink_to(p, target_is_directory=True)
        with self.assertRaises(OSError):
            sync(self.root, link)
        with connect(self.root) as db:
            self.assertNotEqual(settings(db)["day"], 0)

    def test_telegram_fixture(self):
        with patch.dict(
            os.environ, OPENFISH_TELEGRAM_ID="1001", OPENFISH_TELEGRAM_SECRET="f" * 32
        ):
            self.c.post(
                "/api/admin/telegram/bind",
                headers=self.admin,
                json={"user_id": 321, "owner": "personal"},
            ).raise_for_status()
            msg = {
                "update_id": 111,
                "message": {
                    "chat": {"type": "private", "id": 321},
                    "from": {"is_bot": False, "id": 321},
                    "date": int(time.time()),
                    "text": "telegram hello",
                },
            }
            self.assertEqual(self.c.post("/api/telegram", json=msg).status_code, 401)
            h = {"X-Telegram-Bot-Api-Secret-Token": "f" * 32}
            self.assertEqual(
                self.c.post("/api/telegram", headers=h, json=msg).json()["chat_id"], 321
            )
            self.assertEqual(
                self.c.post("/api/telegram", headers=h, json=msg).json(), {}
            )

    def test_tool_source_and_edit(self):
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        cfg["tools"] = ["search", "memory_edit", "web_read", "weather"]
        self.c.put(
            "/api/admin/settings", headers=self.admin, json=cfg
        ).raise_for_status()
        with patch.object(
            tools,
            "fetch",
            AsyncMock(
                return_value=(
                    '["fish",["Fish"],[""],["https://en.wikipedia.org/wiki/Fish"]]',
                    "https://en.wikipedia.org/w/api.php",
                )
            ),
        ):
            res = self.c.post(
                "/api/chat",
                headers=self.user,
                json={"text": '/tool search {"query":"fish"}'},
            ).json()
            self.assertEqual(
                res["sources"][0]["url"], "https://en.wikipedia.org/wiki/Fish"
            )
        mid = self.c.post(
            "/api/memory", headers=self.user, json={"kind": "semantic", "body": "hello"}
        ).json()["id"]
        raw = json.dumps({"memory_id": mid, "version": 1, "text": "world"})
        res = self.c.post(
            "/api/chat", headers=self.user, json={"text": "/tool memory_edit " + raw}
        ).json()
        pid = res["proposal"]["confirmation"]
        self.assertEqual(
            self.c.post("/api/confirm/" + pid, headers=self.user).json(), {"version": 2}
        )

    def test_quiet_and_restart(self):
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        cfg.update(quiet_start=22, quiet_end=7, backup_hours=0)
        self.c.put(
            "/api/admin/settings", headers=self.admin, json=cfg
        ).raise_for_status()
        self.c.post("/api/jobs", headers=self.user, json={"body": "walk", "due": 1})
        tick(self.root, 23 * 3600)
        self.assertEqual(self.c.get("/api/inbox", headers=self.user).json(), [])
        tick(self.root, 32 * 3600)
        with TestClient(create_app(self.root)) as restarted:
            self.assertEqual(
                len(restarted.get("/api/inbox", headers=self.user).json()), 1
            )

    def test_confirmed_file_and_reminder(self):
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        cfg["tools"] = ["file_create", "remind"]
        self.c.put(
            "/api/admin/settings", headers=self.admin, json=cfg
        ).raise_for_status()
        for name, args in [
            ("file_create", {"text": "shopping list", "name": "list.txt"}),
            ("remind", {"text": "tea break", "due": 2000000000}),
        ]:
            reply = self.c.post(
                "/api/chat",
                headers=self.user,
                json={"text": "/tool " + name + " " + json.dumps(args)},
            ).json()
            proposal = reply["proposal"]
            self.assertEqual(proposal["arguments"], args)
            result = self.c.post(
                "/api/confirm/" + proposal["confirmation"],
                headers=self.user,
                json={"text": "changed"},
            ).json()
            if name == "file_create":
                self.assertEqual(
                    result, {"filename": "list.txt", "text": "shopping list"}
                )
            else:
                self.assertEqual(
                    self.c.get("/api/jobs", headers=self.user).json()[0]["body"],
                    "tea break",
                )

    def test_web_and_weather_fixtures(self):
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        cfg["tools"] = ["web_read", "weather"]
        self.c.put(
            "/api/admin/settings", headers=self.admin, json=cfg
        ).raise_for_status()
        for name, args, doc, url in [
            (
                "web_read",
                {"url": "https://docs.example/info"},
                "<p>Public timetable</p>",
                "https://docs.example/info",
            ),
            (
                "weather",
                {"latitude": 31.2, "longitude": 121.5},
                '{"current":{"temperature_2m":20},"current_units":{"temperature_2m":"C"}}',
                "https://api.open-meteo.com/v1/forecast",
            ),
        ]:
            with patch.object(tools, "fetch", AsyncMock(return_value=(doc, url))):
                response = self.c.post(
                    "/api/chat",
                    headers=self.user,
                    json={"text": "/tool " + name + " " + json.dumps(args)},
                ).json()
                self.assertEqual(response["sources"], [{"url": url}])
