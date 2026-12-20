"""Exercise the native adapter with synthetic Win32 handles, never a live window."""

import ctypes
import importlib
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from openfish import desktop
from openfish.window_policy import Selection, Region


class WindowBridge(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Load the actual adapter while replacing only the external DLL boundary.
        import openfish

        saved = {
            k: sys.modules.get(k)
            for k in ("openfish.winwindow", "openfish.winpad", "openfish.winprobe")
        }

        def restore():
            for key, module in saved.items():
                if module is None:
                    sys.modules.pop(key, None)
                    openfish.__dict__.pop(key.split(".")[-1], None)
                else:
                    sys.modules[key] = module

        self.addCleanup(restore)
        with (
            patch.object(
                ctypes, "WinDLL", create=True, side_effect=lambda *a, **kw: MagicMock()
            ),
            patch.object(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, create=True),
            patch.object(ctypes, "OleDLL", create=True, return_value=MagicMock()),
        ):
            self.w = importlib.import_module("openfish.winwindow")
            self.probe = importlib.import_module("openfish.winprobe")
        self.area = Region(-800, 280, 320, 60)
        self.selection = Selection(
            23, 22, 21, 24, 24, Region(-950, 200, 760, 540), 144, (-675, 304)
        )
        self.goal = desktop.Goal(
            target="window", model="mock", action="fill", text="春天🌻"
        )
        self.device = self.w.SelectedWindow.__new__(self.w.SelectedWindow)
        self.device.goal = self.goal
        self.device.panel = 1
        self.device.invalid = False
        self.device.identity = None
        self.device.selection = None
        self.device.bound = None
        self.device.clicked = False
        self.device.inspecting = None
        self.device.last = None
        self.device.destination = "mock"
        self.device.description = ""
        self.session = desktop.Session(
            None, None, self.goal, "task", self.device, {}, 9999999999
        )
        self.change("visible", return_value=True)
        self.change("foreground", return_value=23)
        self.change("label", return_value=True)
        self.change("clock", return_value=200)
        self.events = self.change("pump_messages", return_value=[])
        self.inspect = self.change(
            "inspect_target", return_value=(self.selection, "fixture.exe")
        )
        self.cover = self.change("verify_uncovered")
        self.change(
            "probe",
            new_callable=AsyncMock,
            return_value={"identity": "token", "role": "edit", "area": vars(self.area)},
        )

    def change(self, name, **kwargs):
        return self.enterContext(patch.object(self.w, name, **kwargs))

    async def choose(self):
        self.device.pump(self.session)
        self.events.return_value = [(6, 900)]
        self.device.pump(self.session)
        await self.device.inspecting
        self.assertEqual(self.session.state, "ready")
        self.assertEqual(self.device.identity, self.selection.identity)
        self.assertEqual(self.device.current().left, -800)
        self.events.return_value = []

    async def test_local_selection_and_stale_key(self):
        await self.choose()
        self.events.return_value = [(8, 150)]
        self.device.pump(self.session)
        self.assertEqual(self.session.state, "ready")
        self.events.return_value = [(8, 1000)]
        self.device.pump(self.session)
        self.assertEqual(self.session.state, "busy")
        self.events.return_value = [(10, 1500)]
        self.device.pump(self.session)
        self.assertEqual(self.session.state, "paused")
        self.assertIsNone(self.device.bound)
        self.assertTrue(self.session.inbox.empty())
        await self.choose()
        self.events.return_value = [(11, 2200)]
        self.device.pump(self.session)
        self.assertTrue(self.session.ended)

    async def test_occlusion_and_event_hooks(self):
        await self.choose()
        self.cover.side_effect = ValueError("Covered")
        self.device.pump(self.session)
        self.assertEqual(self.session.state, "paused")
        self.cover.side_effect = None
        await self.choose()
        self.device.on_event(None, 3, 17, None, None, None, None)
        self.device.pump(self.session)
        self.assertEqual(self.session.state, "paused")
        self.assertIsNone(self.device.bound)

    async def test_exact_screen_coordinates_and_overlay(self):
        await self.choose()
        hit = self.change("at", return_value=24)
        screen = self.device.checked_point(self.device.bound, (50, 12))
        self.assertEqual((screen.x, screen.y), (-750, 292))
        hit.return_value = self.device.panel
        with self.assertRaises(ValueError):
            self.device.checked_point(self.device.bound, (50, 12))
        with self.assertRaises(ValueError):
            self.device.checked_point(self.device.bound, (320, 12))

    async def test_unicode_and_wheel_message_target(self):
        await self.choose()
        self.change("at", return_value=24)
        self.change("name", return_value="fixture")
        self.change("key_state", return_value=0)
        self.change("peek", return_value=0)
        sender = self.change("message")
        self.device.clicked = True
        self.device.apply(self.device.bound, (50, 12), self.goal.text)
        units = b"".join(
            item.args[2].to_bytes(2, "little") for item in sender.call_args_list
        )
        self.assertEqual(units.decode("utf-16-le"), self.goal.text)
        self.assertTrue(all(m.args[:2] == (24, 0x102) for m in sender.call_args_list))
        sender.reset_mock()
        self.device.scroll(self.device.bound, (50, 12), -1)
        self.assertEqual(
            sender.call_args.args,
            (24, 0x20A, (-120 & 65535) << 16, (-750 & 65535) | (292 << 16)),
        )

    async def test_uia_rejects_password_before_metadata(self):
        p = self.probe
        request = {"pid": 22}

        def number(element, slot):
            return {20: 22, 21: 50004, 35: 1}[slot]

        with (
            patch.object(p, "result", return_value=ctypes.c_void_p(1)),
            patch.object(p, "number", side_effect=number),
            patch.object(p, "release"),
            patch.object(p, "string") as text,
        ):
            with self.assertRaises(ValueError):
                p.inspect(None, request, (2, 3))
            text.assert_not_called()

    async def test_reject_credential_focus_even_when_pointer_is_elsewhere(self):
        p = self.probe
        for properties in ({20: 22, 35: 1}, {20: 123}, {20: 22, 35: 0, 21: 50004}):
            with (
                patch.object(p, "result", return_value=ctypes.c_void_p(1)),
                patch.object(p, "number", side_effect=lambda e, slot: properties[slot]),
                patch.object(p, "not_password", return_value=False),
                patch.object(p, "release"),
                self.assertRaises(ValueError),
            ):
                p.verify_focus(None, 22)
