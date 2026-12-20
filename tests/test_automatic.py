"""One-shot grants, terminal takeover and bounded effects on synthetic devices."""

import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from openfish import desktop as d, taskstore as ts, provider
from openfish.store import initialize, connect
from openfish.app import create_app
from openfish.window_policy import classify, allow_automatic


class PublicSession(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        origin = "http://127.0.0.1:8758"
        self.c = self.enterContext(
            TestClient(
                create_app(self.root, desktop_mode="mock"),
                base_url=origin,
                client=("127.0.0.1", 3278),
            )
        )
        self.h = {
            "Authorization": "Bearer " + (self.root / "chat.key").read_text(),
            "Origin": origin,
        }
        self.path = "/api/desktop"
        self.body = dict(
            target="mock",
            model="mock",
            automatic=True,
            action="fill",
            text="绿色草稿 🌱",
            permit=self.info()["permits"]["mock"],
        )

    def info(self):
        return self.c.get(self.path, headers=self.h).json()

    def post(self, body):
        return self.c.post(self.path, json=body, headers=self.h)

    def wait(self, state):
        for i in range(200):
            row = self.info()["session"]
            if row["state"] == state:
                return row
            time.sleep(0.02)
        self.fail(row)

    def test_two_steps_one_permit_and_fresh_start(self):
        self.assertEqual(self.post(self.body | {"permit": ""}).status_code, 409)
        first = self.post(self.body).json()
        self.assertEqual(self.post(self.body).status_code, 409)
        self.assertEqual(
            self.c.post(
                self.path + "/command",
                headers=self.h,
                json=dict(id=first["id"], key=first["key"], event="approve"),
            ).status_code,
            409,
        )
        row = self.wait("completed")
        self.assertEqual(
            (row["done"], row["rounds"], row["mock_value"]), (2, 2, self.body["text"])
        )
        self.assertEqual(self.post(self.body).status_code, 409)
        with connect(self.root) as db:
            self.assertNotIn(self.body["text"], " ".join(db.iterdump()))
        new = self.post(
            self.body
            | dict(
                action="scroll_down",
                text="",
                count=3,
                permit=self.info()["permits"]["mock"],
            )
        ).json()
        self.assertNotEqual(first["id"], new["id"])
        self.assertEqual(self.wait("completed")["done"], 3)

    def test_model_stop_is_distinct_from_focus_loss(self):
        with patch.object(d, "suggest", return_value=d.Decision(action="stop", x=0, y=0)):
            self.post(self.body).raise_for_status()
            row = self.wait("stopped")
        self.assertEqual((row["handoff"], row["done"], row["mock_value"]), ("model_stop", 0, ""))

    def test_stop_after_click_is_terminal(self):
        s = self.post(self.body).json()
        for _ in range(100):
            if self.info()["session"]["done"] == 1:
                break
            time.sleep(0.01)
        r = self.c.post(
            self.path + "/command",
            headers=self.h,
            json=dict(id=s["id"], key=s["key"], event="stop"),
        )
        self.assertEqual(r.json()["state"], "cancelled")
        time.sleep(0.58)
        row = self.info()["session"]
        self.assertEqual((row["done"], row["mock_value"]), (1, ""))

    def test_unknown_actions_and_credentials(self):
        for changes in [
            dict(text="验证码 000000"),
            dict(target="window"),
            dict(count=2),
            dict(action="submit"),
        ]:
            self.assertEqual(self.post(self.body | changes).status_code, 422)
        for word in [
            "远程桌面",
            "下载",
            "发布",
            "覆盖",
            "付款",
            "DevTools",
            "Remote Desktop",
            "PowerShell",
            "login",
            "password",
            "address bar",
            "终端",
            "安装",
        ]:
            with self.assertRaises(ValueError):
                classify(
                    50004,
                    [word],
                    password=False,
                    enabled=True,
                    offscreen=False,
                    focus=True,
                    action="click",
                    remote=False,
                )
        for role in ["tab", "tree", "item", "text", "document"]:
            with self.assertRaises(ValueError):
                allow_automatic(role, "click", True)
        with self.assertRaises(ValueError):
            allow_automatic("edit", "click", False)
        allow_automatic("edit", "click", True)


class Races(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = initialize(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.registry = provider.profiles()

    def make(self):
        tid = ts.create(self.root, "personal", "desktop", "desktop")
        row = ts.fetch(self.root, "personal", tid)
        dev = d.Demo()
        goal = d.Goal(automatic=True, target="mock", model="mock", action="click")
        s = d.Automatic(
            self.root, self.registry, goal, tid, dev, row["policy"], row["deadline"]
        )
        s.authorize()
        job = asyncio.create_task(s.run())
        return s, dev, job

    async def test_scope_deadline_and_changed_endpoint(self):
        for change in ("scope", "until", "endpoint", "focus", "control"):
            s, dev, job = self.make()
            if change == "scope":
                dev.surface = replace(dev.surface, left=80)
            if change == "until":
                s.until = 0
            if change == "endpoint":
                self.registry["mock"] = self.registry["mock"].model_copy()
            if change == "focus":
                dev.focused = False
            if change == "control":
                dev.control = "new"
            await asyncio.wait_for(job, 1)
            self.assertEqual(s.state, "stopped")
            self.assertEqual(dev.clicks, [])

    async def test_cancel_during_observation_or_final_repaint(self):
        for call in (1, 2):
            s, dev, job = self.make()
            started = asyncio.Event()
            count = 0

            async def capture(point=None):
                nonlocal count
                count += 1
                if count == call:
                    started.set()
                    try:
                        await asyncio.sleep(5)
                    except asyncio.CancelledError:
                        pass
                return dev.capture()

            s.capture = capture
            await asyncio.wait_for(started.wait(), 2)
            s.stop()
            await asyncio.wait_for(job, 1)
            self.assertFalse(dev.clicks)
            self.assertIsNone(s.frame)

    async def test_late_model_result_and_budget_revocation(self):
        for signal in ("cancel", "budget"):
            s, dev, job = self.make()
            entered = asyncio.Event()
            done = asyncio.Event()

            async def slow(*args):
                entered.set()
                try:
                    await done.wait()
                except asyncio.CancelledError:
                    pass
                return d.Decision(action="click", x=10, y=15)

            with patch.object(d, "suggest", slow):
                await asyncio.wait_for(entered.wait(), 2)
                if signal == "cancel":
                    s.stop()
                else:
                    with connect(self.root) as db:
                        db.execute(
                            "INSERT OR REPLACE INTO settings VALUES('billing_frozen','true')"
                        )
                    done.set()
                await asyncio.wait_for(job, 1)
            self.assertFalse(dev.clicks)
            self.assertEqual(s.state, "cancelled" if signal == "cancel" else "budget")


class ScopedTransport(unittest.IsolatedAsyncioTestCase):
    from tests.test_desktop import Device as Fixture

    fixture = Fixture.fixture
    setUp = Fixture.setUp

    async def execute(self, mode):
        tid = ts.create(self.root, "personal", "Desktop", "desktop")
        row = ts.fetch(self.root, "personal", tid)
        self.device = d.Demo()
        goal = d.Goal(
            target="pad",
            model="fixture",
            action="fill",
            text="Private draft",
            automatic=True,
            remote_consent=True,
        )
        s = d.Automatic(
            self.root,
            self.registry,
            goal,
            tid,
            self.device,
            row["policy"],
            row["deadline"],
        )
        with self.fixture(mode):
            s.authorize()
            await asyncio.wait_for(s.run(), 3)
        return s

    async def test_one_destination_and_no_draft_in_payload(self):
        s = await self.execute("ok")
        self.assertEqual(
            (s.state, s.done, self.device.value), ("completed", 2, "Private draft")
        )
        self.assertEqual([c["model"] for c in self.calls], ["fixture", "fixture"])
        self.assertNotIn("Private draft", str(self.calls))
        self.assertEqual(ts.fetch(self.root, "personal", s.id)["usage"]["micro_usd"], 6)

    async def test_second_frame_denied_when_task_budget_consumed(self):
        import json
        from openfish.store import settings

        with connect(self.root) as db:
            cfg = settings(db)["agent"] | {"micro_usd": 5}
            db.execute("UPDATE settings SET v=? WHERE k='agent'", (json.dumps(cfg),))
        s = await self.execute("ok")
        self.assertEqual(
            (s.state, len(self.calls), s.done, self.device.value), ("budget", 1, 1, "")
        )

    async def test_disconnected_provider_stops_no_switch(self):
        s = await self.execute("disconnect")
        self.assertEqual((s.state, len(self.calls), s.done), ("stopped", 1, 0))
