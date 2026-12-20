"""Race and permission checks using generated controls only."""

import asyncio
from dataclasses import replace
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from openfish import desktop as desk, provider, taskstore
from openfish.store import initialize
from openfish.window_policy import Region, Selection, classify, crop


class WindowPolicy(unittest.TestCase):
    def test_signed_coordinates_dpi_and_occlusion(self):
        left = Region(-1920, 40, 1800, 960)
        edit = Region(-1500, 100, 680, 52)
        self.assertEqual(crop(left, edit, (-1160, 130)), edit)
        self.assertTrue(edit.overlaps(Region(-821, 105, 12, 12)))
        self.assertFalse(edit.overlaps(Region(-820, 105, 12, 12)))
        for point in [(-820, 110), (-1500, 152), (1, 1)]:
            with self.assertRaises(ValueError):
                crop(left, edit, point)
        self.assertEqual(crop(left, left, (-980, 510)), Region(-1420, 330, 880, 360))

    def test_window_identity_and_authority(self):
        live = Selection(
            16, 410, 900, 211, 211, Region(-200, 0, 600, 150), 144, (-25, 45)
        )
        conditions = dict(
            foreground=True, visible=True, ordinary=True, unlocked=True, covered=False
        )
        live.validate(None, **conditions)
        replace(live, dpi=192).validate(live.identity, **conditions)
        for field in conditions:
            with self.assertRaises(ValueError):
                live.validate(
                    live.identity, **(conditions | {field: not conditions[field]})
                )
        for change in (
            {"birth": 901},
            {"process": 12},
            {"parent": 13},
            {"focused": 0},
            {"anchor": (-201, 20)},
            {"dpi": 0},
        ):
            with self.assertRaises(ValueError):
                replace(live, **change).validate(live.identity, **conditions)

    def test_ui_roles_and_sensitive_controls(self):
        valid = dict(
            password=False,
            enabled=True,
            offscreen=False,
            focus=True,
            action="fill",
            remote=False,
            empty=True,
        )
        for label in ("行程", "Weekend plans", "Ordinary note"):
            self.assertEqual(classify(50004, [label], **valid), "edit")
        for change in (
            {"password": True},
            {"offscreen": True},
            {"enabled": False},
            {"focus": False},
            {"empty": False},
        ):
            with self.assertRaises(ValueError):
                classify(50004, ["note"], **(valid | change))
        for caption in (
            "OpenFish · 工作台 - Browser",
            "登录",
            "ＰＡＳＳＷＯＲＤ",
            "安装",
            "验证码",
            "Payment",
            "Terminal",
            "security settings",
        ):
            with self.assertRaises(ValueError):
                classify(50004, [caption], **valid)
        for kind in (50000, 50005, 50025, 99999):
            with self.assertRaises(ValueError):
                classify(kind, ["ordinary"], **(valid | {"action": "click"}))
        for kind in (50007, 50019, 50024):
            self.assertTrue(
                classify(kind, ["普通项目"], **(valid | {"action": "click"}))
            )
            with self.assertRaises(ValueError):
                classify(
                    kind, ["普通项目"], **(valid | {"action": "click", "remote": True})
                )

    def test_explicit_scope_and_remote_opt_in(self):
        with self.assertRaises(ValueError):
            desk.Goal(target="window", model="fixture", action="observe")
        for extras in (
            {"x": 33},
            {"hwnd": 1},
            {"approved": True},
            {"remote_consent": 1},
        ):
            with self.assertRaises(ValueError):
                desk.Goal(target="window", model="mock", action="click", **extras)
        for action in ("scroll_up", "scroll_down"):
            desk.Goal(target="window", model="mock", action=action)


class Window(desk.Demo):
    def __init__(self):
        super().__init__()
        self.captures = 0
        self.cover = False
        self.block = False
        self.entered = asyncio.Event()

    def current(self):
        if self.cover:
            raise ValueError("Covered")
        return super().current()

    async def snapshot(self, point):
        self.captures += 1
        if point is not None and self.block:
            self.entered.set()
            await asyncio.sleep(5)
        return self.capture()


class Handoff(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = initialize(self.enterContext(tempfile.TemporaryDirectory()))

    def start(self, action):
        goal = desk.Goal(
            target="window",
            model="mock",
            action=action,
            text="游园 🌻" if action == "fill" else "",
        )
        tid = taskstore.create(self.root, "personal", "Desktop", "desktop")
        task = taskstore.fetch(self.root, "personal", tid)
        self.device = Window()
        s = desk.Session(
            self.root,
            provider.profiles(),
            goal,
            tid,
            self.device,
            task["policy"],
            task["deadline"],
        )
        self.job = asyncio.create_task(s.run())
        self.addAsyncCleanup(self.finish, s)
        return s

    async def finish(self, s):
        s.stop()
        await asyncio.wait_for(self.job, 2)

    async def wait(self, s, state):
        for _ in range(250):
            if s.state == state:
                return
            await asyncio.sleep(0.005)
        self.fail(f"wanted {state}, got {s.state}")

    async def test_manual_edit_reacquisition_and_progress(self):
        s = self.start("fill")
        s.event("share", s.key)
        await self.wait(s, "approve")
        s.event("approve", s.key)
        await self.wait(s, "ready")
        self.assertEqual(s.last, "click")
        s.event("share", s.key)
        await self.wait(s, "approve")
        old = s.key
        self.device.cover = True
        await self.wait(s, "paused")
        self.assertIsNone(s.frame)
        self.assertIsNone(s.point)
        self.device.cover = False
        self.device.surface = replace(
            self.device.surface, left=-700, width=600, dpi=144
        )
        await asyncio.sleep(0.06)
        self.assertEqual(s.state, "paused")
        self.assertEqual(self.device.captures, 3)
        with self.assertRaises(HTTPException):
            s.event("approve", old)
        s.event("share", s.key)
        await self.wait(s, "approve")
        self.assertEqual(s.phase, "fill")
        self.assertEqual(s.point, (300, 48))
        s.event("approve", s.key)
        await self.job
        self.assertEqual(self.device.value, "游园 🌻")
        self.assertEqual(len(self.device.clicks), 1)

    async def test_handoff_revokes_approval_in_flight(self):
        s = self.start("click")
        s.event("share", s.key)
        await self.wait(s, "approve")
        old = s.key
        self.device.block = True
        s.event("approve", old)
        await asyncio.wait_for(self.device.entered.wait(), 2)
        s.event("pause", old)
        self.assertEqual(s.state, "paused")
        self.device.block = False
        s.event("share", s.key)
        await self.wait(s, "approve")
        self.assertFalse(self.device.clicks)
        with self.assertRaises(HTTPException):
            s.event("approve", old)
        s.event("approve", s.key)
        await self.job
        self.assertEqual(len(self.device.clicks), 1)
        attempts = taskstore.fetch(self.root, "personal", s.id)["records"]
        self.assertEqual([r["status"] for r in attempts], ["interrupted", "ok"])

    async def test_late_model_reply_after_takeover(self):
        entered = asyncio.Event()
        attempts = []

        async def delayed(*args):
            attempts.append(1)
            if len(attempts) == 1:
                entered.set()
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    return desk.Decision(action="click", x=50, y=20)
            return desk.Decision(action="click", x=75, y=20)

        with patch.object(desk, "suggest", delayed):
            s = self.start("click")
            s.event("share", s.key)
            await asyncio.wait_for(entered.wait(), 2)
            s.event("pause", s.key)
            s.event("share", s.key)
            await self.wait(s, "approve")
            self.assertEqual(s.point, (75, 20))
            self.assertEqual(self.device.captures, 2)
            s.event("decline", s.key)
            await self.job
            self.assertEqual(s.state, "declined")
            self.assertFalse(self.device.clicks)

    async def test_stop_before_queued_capture(self):
        s = self.start("click")
        s.event("share", s.key)
        s.event("pause", s.key)
        await asyncio.sleep(0.05)
        self.assertEqual(self.device.captures, 0)
        self.assertEqual(s.state, "paused")
        s.event("stop", s.key)
        await self.job
        self.assertFalse(self.device.clicks)

    async def test_focus_loss_while_capturing(self):
        s = self.start("click")
        s.event("share", s.key)
        await self.wait(s, "approve")
        self.device.block = True
        s.event("approve", s.key)
        await asyncio.wait_for(self.device.entered.wait(), 2)
        self.device.focused = False
        await self.wait(s, "paused")
        self.device.focused = True
        await asyncio.sleep(0.06)
        self.assertFalse(self.device.clicks)
        self.assertEqual(s.state, "paused")

    async def test_uncertain_effect_is_terminal(self):
        s = self.start("click")

        def uncertain(*args):
            self.device.clicks.append("attempt")
            raise ValueError("lost local receipt")

        self.device.apply = uncertain
        s.event("share", s.key)
        await self.wait(s, "approve")
        s.event("approve", s.key)
        await self.job
        self.assertEqual(s.state, "stopped")
        with self.assertRaises(HTTPException):
            s.event("share", s.key)
        self.assertEqual(self.device.clicks, ["attempt"])

    async def test_single_scroll_no_replay(self):
        for name, direction in (("scroll_up", 1), ("scroll_down", -1)):
            s = self.start(name)
            s.event("share", s.key)
            await self.wait(s, "approve")
            old = s.key
            s.event("approve", old)
            await self.job
            self.assertEqual(self.device.scrolls, [((240, 48), direction)])
            with self.assertRaises(HTTPException):
                s.event("approve", old)
