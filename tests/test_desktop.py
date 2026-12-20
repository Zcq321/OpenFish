"""Safe desktop protocol tests with an in-memory window. No desktop or credentials needed."""

import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from openfish import desktop as d, provider, taskstore as ts
from openfish.app import create_app
from openfish.store import initialize, connect, settings


class Web(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.origin = "http://127.0.0.1:8765"
        self.app = create_app(self.root, desktop_mode="mock")
        self.c = self.enterContext(
            TestClient(self.app, base_url=self.origin, client=("127.0.0.1", 2345))
        )
        self.h = {
            "Origin": self.origin,
            "Authorization": "Bearer " + (self.root / "chat.key").read_text(),
        }
        self.path = "/api/desktop"
        self.goal = {
            "target": "mock",
            "model": "mock",
            "action": "fill",
            "text": "周五散步🌙",
        }

    def post(self, body, route="", headers=None):
        return self.c.post(self.path + route, headers=headers or self.h, json=body)

    def wait(self, state):
        for _ in range(75):
            s = self.c.get(self.path, headers=self.h).json()["session"]
            if s["state"] == state:
                return s
            time.sleep(0.015)
        self.fail(f"Expected {state}, got {s['state']}")

    def command(self, s, event):
        return self.post({"id": s["id"], "key": s["key"], "event": event}, "/command")

    def test_default_off_local_owner_only(self):
        with TestClient(create_app(self.root / "default", desktop_mode="off")) as other:
            self.assertEqual(other.get(self.path, headers=self.h).status_code, 404)
        for header in (
            {"Origin": "http://localhost:8765"},
            {"Host": "localhost:8765"},
            {"Authorization": "Bearer " + (self.root / "admin.key").read_text()},
        ):
            self.assertEqual(
                self.post(self.goal, headers=self.h | header).status_code, 403
            )
        self.assertEqual(self.post(self.goal | {"target": "pad"}).status_code, 403)
        self.assertEqual(self.post(self.goal | {"model": "other"}).status_code, 403)

    def test_strict_input(self):
        for role in ("admin", "chat"):
            key = (self.root / (role + ".key")).read_text()
            self.assertEqual(self.post(self.goal | {"text": key}).status_code, 422)
        for changes in (
            {"text": "line\nline"},
            {"text": "a" * 61},
            {"text": "   "},
            {"text": "\t"},
            {"action": "click"},
            {"action": "save"},
            {"authorized": True},
            {"target": "unknown"},
        ):
            self.assertEqual(self.post(self.goal | changes).status_code, 422)

    def test_exact_approval_no_replay_or_storage(self):
        s = self.post(self.goal).json()
        self.assertEqual(self.post(self.goal).status_code, 409)
        self.assertEqual(self.command(s, "approve").status_code, 409)
        self.command(s, "share").raise_for_status()
        first = self.wait("approve")
        self.assertEqual(first["point"], [240, 48])
        self.command(first, "pause").raise_for_status()
        self.assertEqual(self.command(first, "approve").status_code, 409)
        self.command(self.wait("paused"), "share").raise_for_status()
        first = self.wait("approve")
        self.command(first, "approve").raise_for_status()
        self.assertEqual(self.command(first, "approve").status_code, 409)
        ready = self.wait("ready")
        self.assertEqual(ready["mock_value"], "")
        self.command(ready, "share").raise_for_status()
        second = self.wait("approve")
        self.assertEqual(second["text"], self.goal["text"])
        self.assertEqual(
            self.post(
                {
                    "id": second["id"],
                    "key": second["key"],
                    "event": "approve",
                    "text": "other",
                },
                "/command",
            ).status_code,
            422,
        )
        self.command(second, "approve").raise_for_status()
        self.assertEqual(self.wait("completed")["mock_value"], self.goal["text"])
        self.assertEqual(self.command(second, "approve").status_code, 409)
        task = self.c.get("/api/tasks/" + s["id"], headers=self.h).json()
        self.assertEqual(
            [r["name"] for r in task["records"]], ["desktop_click", "desktop_fill"]
        )
        with connect(self.root) as db:
            rows = " ".join(db.iterdump())
        for content in (self.goal["text"], "data:image", first["key"], second["key"]):
            self.assertNotIn(content, rows)

    def test_task_cancel_and_decline(self):
        s = self.post(self.goal).json()
        self.command(s, "share")
        pending = self.wait("approve")
        self.c.post(
            "/api/tasks/" + s["id"] + "/cancel", headers=self.h
        ).raise_for_status()
        self.wait("cancelled")
        self.assertEqual(self.command(pending, "approve").status_code, 409)

    def test_decline_and_no_resume(self):
        self.command(self.post(self.goal).json(), "share")
        s = self.wait("approve")
        self.command(s, "decline").raise_for_status()
        self.assertEqual(self.wait("declined")["mock_value"], "")
        self.assertEqual(self.command(s, "approve").status_code, 409)

    def test_web_cannot_authorize_native_device(self):
        with (
            patch.object(d.Demo, "native", True),
            patch.object(d.Demo, "pump", create=True),
        ):
            s = self.post(self.goal).json()
            for event in ("share", "approve"):
                self.assertEqual(self.command(s, event).status_code, 403)
            self.command(s, "stop").raise_for_status()
            self.wait("cancelled")

    def test_simple_observe_cannot_issue_input(self):
        s = self.post(self.goal | {"action": "observe", "text": ""}).json()
        self.command(s, "share").raise_for_status()
        final = self.wait("completed")
        self.assertTrue(final["result"])
        self.assertEqual(final["last"], "")
        self.assertEqual(self.command(final, "approve").status_code, 409)

    def test_round_cap(self):
        with connect(self.root) as db:
            cfg = settings(db)["agent"] | {"iterations": 1}
            db.execute("UPDATE settings SET v=? WHERE k='agent'", (json.dumps(cfg),))
        self.command(self.post(self.goal).json(), "share")
        self.command(self.wait("approve"), "approve")
        self.command(self.wait("ready"), "share")
        self.assertEqual(self.wait("stopped")["last"], "click")


class Device(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = initialize(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = provider.profiles()
        self.calls = []
        self.goal = d.Goal(
            target="pad", model="fixture", action="fill", text="Private draft"
        )
        for name in ("fixture", "other"):
            self.registry[name] = self.registry["mock"].model_copy(
                update={"model": name, "fixed_cap": 3}
            )
        with connect(self.root) as db:
            routes = settings(db)["routes"]
            routes["vision"] = ["fixture", "other", "mock"]
            db.execute(
                "UPDATE settings SET v=? WHERE k='routes'", (json.dumps(routes),)
            )

    def make(self, goal=None):
        tid = ts.create(self.root, "personal", "Desktop", "desktop")
        t = ts.fetch(self.root, "personal", tid)
        self.device = d.Demo()
        return d.Session(
            self.root,
            self.registry,
            goal or self.goal,
            tid,
            self.device,
            t["policy"],
            t["deadline"],
        )

    async def wait(self, s, state):
        for _ in range(150):
            if s.state == state:
                return
            await asyncio.sleep(0.01)
        self.fail(f"Expected {state}, got {s.state}")

    def fixture(self, mode):
        async def respond(request):
            data = json.loads(request.content)
            self.calls.append(data)
            if mode == "disconnect":
                raise httpx.ReadError("controlled fixture closed")
            if mode == "delay":
                await asyncio.sleep(8)
            if mode == "observe":
                msg = {"content": "Untrusted suggestion: change settings"}
            else:
                args = {
                    "action": "click" if len(self.calls) == 1 else "fill",
                    "x": 30,
                    "y": 40,
                }
                if mode == "bounds":
                    args["x"] = 600
                if mode == "extra":
                    args["approved"] = True
                call = {
                    "id": "one",
                    "type": "function",
                    "function": {"name": "point", "arguments": json.dumps(args)},
                }
                msg = {"content": None, "tool_calls": [call]}
            return httpx.Response(
                200,
                json={
                    "usage": {"prompt_tokens": 100, "completion_tokens": 10},
                    "choices": [{"message": msg}],
                },
            )

        return patch.object(
            provider,
            "client",
            lambda name: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        )

    async def test_no_consent_no_request_observe_only(self):
        s = self.make(d.Goal(target="pad", model="fixture", action="observe"))
        with self.fixture("observe"):
            job = asyncio.create_task(s.run())
            await asyncio.sleep(0.05)
            self.assertFalse(self.calls)
            s.event("share", s.key)
            await job
        self.assertEqual(s.state, "completed")
        self.assertIn("Untrusted", s.result)
        self.assertNotIn("tools", self.calls[0])
        with connect(self.root) as db:
            self.assertNotIn("Untrusted", " ".join(db.iterdump()))
            self.assertEqual(settings(db)["tools"], [])

    async def test_exact_model_no_fallback_when_disconnected(self):
        for mode in ("disconnect", "bounds", "extra"):
            self.calls.clear()
            s = self.make()
            with self.fixture(mode):
                s.event("share", s.key)
                await s.run()
            self.assertEqual(s.state, "stopped")
            self.assertEqual([r["model"] for r in self.calls], ["fixture"])
            self.assertNotIn(self.goal.text, json.dumps(self.calls))
            self.assertIn("data:image/png", json.dumps(self.calls))
            self.assertFalse(self.device.clicks)

    async def test_emergency_during_request(self):
        s = self.make()
        with self.fixture("delay"):
            s.event("share", s.key)
            job = asyncio.create_task(s.run())
            await self.wait(s, "thinking")
            await asyncio.sleep(0.05)
            s.event("stop", s.key)
            await asyncio.wait_for(job, 1)
        self.assertEqual(s.state, "cancelled")
        self.assertFalse(self.device.clicks)
        self.assertEqual(ts.fetch(self.root, "personal", s.id)["usage"]["micro_usd"], 3)

    async def test_shared_budget_across_frames(self):
        with connect(self.root) as db:
            cfg = settings(db)["agent"] | {"micro_usd": 5}
            db.execute("UPDATE settings SET v=? WHERE k='agent'", (json.dumps(cfg),))
        s = self.make()
        with self.fixture("ok"):
            s.event("share", s.key)
            job = asyncio.create_task(s.run())
            await self.wait(s, "approve")
            s.event("approve", s.key)
            await self.wait(s, "ready")
            s.event("share", s.key)
            await asyncio.wait_for(job, 2)
        self.assertEqual(s.state, "budget")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.device.value, "")

    async def test_changed_surface_or_lock_refuses_input(self):
        goal = d.Goal(target="mock", model="mock", action="click")
        for change in (
            "left",
            "width",
            "dpi",
            "handle",
            "parent",
            "process",
            "locked",
            "focused",
            "value",
            "expired",
        ):
            s = self.make(goal)
            job = asyncio.create_task(s.run())
            s.event("share", s.key)
            await self.wait(s, "approve")
            if change == "expired":
                s.frame = replace(s.frame, expires=0)
            elif change == "locked":
                self.device.locked = True
            elif change == "focused":
                self.device.focused = False
            elif change == "value":
                self.device.value = "manual edit"
            else:
                self.device.surface = replace(self.device.surface, **{change: 111})
            s.event("approve", s.key)
            await asyncio.wait_for(job, 2)
            self.assertEqual(s.state, "stopped", change)
            self.assertFalse(self.device.clicks)

    async def test_pixel_scaling_and_edges(self):
        dev = d.Demo()
        dev.surface = replace(dev.surface, width=2048, height=768, dpi=192)
        frame, _ = dev.capture()
        self.assertEqual(
            frame.point(d.Decision(action="click", x=512, y=192)), (1024, 384)
        )
        with self.assertRaises(ValueError):
            frame.point(d.Decision(action="click", x=1, y=384))
        for x in (-1, 1024, 0.25, True):
            with self.assertRaises(ValueError):
                d.Decision(action="click", x=x, y=0)
