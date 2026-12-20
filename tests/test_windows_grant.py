"""Real grant state machine with synthetic Win32 observations, no desktop access."""

import asyncio
import ctypes
import importlib
import sys
import unittest
from unittest.mock import patch
from openfish import desktop as d, provider
from . import test_win_adapter as bridge


class GrantBoundary(unittest.IsolatedAsyncioTestCase):
    change = bridge.WindowBridge.change

    def setUp(self):
        bridge.WindowBridge.setUp(self)
        import openfish

        def clean():
            sys.modules.pop("openfish.winassist", None)
            openfish.__dict__.pop("winassist", None)

        self.addCleanup(clean)
        with (
            patch.object(ctypes, "WinDLL", create=True, return_value=self.w.U),
            patch.object(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, create=True),
        ):
            self.module = a = importlib.import_module("openfish.winassist")
        dev = a.AssistedWindow.__new__(a.AssistedWindow)
        dev.__dict__.update(self.device.__dict__)
        dev.goal = d.Goal(
            target="window", model="mock", action="observe", automatic=True
        )
        self.device = dev
        self.s = d.Automatic(
            None, provider.profiles(), dev.goal, "tmp", dev, {}, 9999999999
        )

        def stub(name, value):
            return self.enterContext(patch.object(a, name, return_value=value))

        stub("clock", 500)
        stub("visible", 1)
        stub("foreground", 23)
        stub("label", 1)
        stub("message", 0)
        self.keyboard = stub("key_state", 0)
        self.keys = stub("pump_messages", [])
        self.tick()

    def tick(self, *keys):
        self.keys.return_value = [(n, 1500) for n in keys]
        self.device.pump(self.s)

    async def authorized(self):
        self.tick(8)
        self.assertIsNone(self.s.allowed)
        self.tick(6)
        await self.device.inspecting
        self.assertEqual(self.s.state, "ready")
        self.tick(8)
        self.assertIsNone(self.s.allowed)
        self.tick()
        self.assertIsNotNone(self.s.allowed)
        self.assertEqual(self.s.inbox.qsize(), 1)
        self.tick(8)
        self.assertEqual(self.s.inbox.qsize(), 1)

    async def test_two_separate_mouse_clicks_select_then_grant(self):
        self.tick("up")
        self.assertEqual(self.s.state, "select")
        self.tick("down", "up")
        await self.device.inspecting
        self.assertTrue(self.inspect.call_args_list[0].kwargs["focused_edit"])
        self.tick("up")
        self.assertEqual(self.s.state, "ready")
        self.assertIsNone(self.s.allowed)
        self.tick("down", "up")
        self.assertIsNone(self.s.allowed)
        self.tick()
        self.assertIsNotNone(self.s.allowed)
        self.tick(11)
        self.assertEqual(self.s.state, "cancelled")

    async def test_pad_refocus_never_replays_confirmation(self):
        dev = self.device
        dev.goal = d.Goal(target="pad", action="fill", text="草稿", model="mock", automatic=True)
        dev.pad, dev.edit = 23, 24
        self.enterContext(patch.object(self.module, "exists", return_value=True))
        self.enterContext(patch.object(dev, "current", side_effect=ValueError("covered")))
        self.tick("down", "up")
        self.assertEqual(self.s.handoff, "refocus")
        self.assertFalse(self.s.ended)
        self.tick()
        self.assertIsNone(dev.pending)
        self.assertIsNone(self.s.allowed)
        self.assertTrue(self.s.inbox.empty())
        self.tick(11)
        self.assertEqual(self.s.state, "cancelled")

    async def test_client_selection_no_second_grant(self):
        self.device.client_mode=True
        self.device.panel=None
        self.tick()
        self.assertIsNone(self.s.allowed)
        self.tick(6)
        await self.device.inspecting
        self.assertEqual(self.s.state,"ready")
        self.tick()
        self.assertIsNotNone(self.s.allowed)
        self.assertEqual(self.s.inbox.qsize(),1)
        self.tick(11)
        self.assertEqual(self.s.state,"cancelled")

    async def test_local_chord_and_priority_stop(self):
        await self.authorized()
        self.tick(8, 11)
        self.assertEqual(self.s.state, "cancelled")
        with self.assertRaises(ValueError):
            self.s.authorize()

    async def test_ordinary_keys_do_not_cancel_pending_work(self):
        await self.authorized()
        self.keyboard.side_effect = lambda key: 0 if key == 0x7A else 0x8000
        self.tick()
        self.s.check()
        self.assertFalse(self.s.ended)

    async def test_pointer_is_not_required_after_selection(self):
        await self.authorized()
        with patch.object(self.w, "get_cursor", side_effect=AssertionError()):
            self.tick()
            self.s.check()
        self.assertEqual(self.inspect.call_args.args[2], self.selection.anchor)
        self.assertFalse(self.s.ended)

    async def test_overlay_and_focus_hooks_terminate_grant(self):
        await self.authorized()
        self.device.on_event(None, 3, 17, None, None, None, None)
        await asyncio.wait_for(self.s.monitor(), 1)
        self.assertTrue(self.s.ended)
        self.assertEqual(self.s.state, "stopped")

    async def test_unrelated_edit_and_automatic_fill_denied(self):
        self.device.goal = d.Goal(
            target="window", model="mock", action="click", automatic=True
        )
        self.enterContext(
            patch.object(self.module, "name", return_value="unclassified")
        )
        self.tick(6)
        await self.device.inspecting
        self.assertTrue(self.s.ended)
        self.assertIsNone(self.s.allowed)

    async def test_external_fill_bound_to_one_draft_and_rejects_nonempty(self):
        goal = d.Goal(
            target="window", model="mock", action="fill", text="周末散步 🌙",
            automatic=True, external_fill=True,
        )
        dev = self.device
        dev.goal = goal
        self.s = d.Automatic(None, provider.profiles(), goal, "tmp", dev, {}, 9999999999)
        self.enterContext(patch.object(self.module, "name", return_value="edit"))
        self.enterContext(patch.object(self.module, "style", return_value=0))
        self.change("at", return_value=24)
        sender = self.change("message", return_value=0)

        def convert(handle, pos):
            pos._obj.x = pos._obj.y = 10
            return True

        self.change("to_client", side_effect=convert)
        self.tick()
        await self.authorized()
        original = dev.bound
        dev.apply(original, (10, 10), "")
        self.assertIs(dev.bound, original)
        with self.assertRaises(ValueError):
            dev.apply(original, (10, 10), "替换后的内容")
        self.module.message.side_effect = lambda h, code: int(code == 14)
        with self.assertRaises(ValueError):
            dev.apply(original, (10, 10), goal.text)
        self.assertNotIn(0xC2, [call.args[1] for call in sender.call_args_list])
