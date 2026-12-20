import asyncio
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unittest.mock import patch

from openfish import clockzone, core, linux_tools, tools  # noqa: E402
from openfish.store import connect, initialize  # noqa: E402


def _set_timezone(root: Path, name: str) -> None:
    with connect(root) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings(k,v) VALUES('timezone',?)",
            (json.dumps(name),),
        )


class ClockIntentTests(unittest.TestCase):
    """A question about the current time must reach the clock instead of memory."""

    def test_recognises_explicit_time_questions(self):
        for text in (
            "现在几点",
            "现在几点了",
            "几点了",
            "现在是几点",
            "当前时间是多少",
            "今天几号",
            "今天是几号",
            "今天星期几",
            "周几啊",
            "what time is it",
            "what's the time",
            "current time?",
            "what day is it",
        ):
            self.assertTrue(core._needs_clock(text), text)

    def test_ordinary_conversation_is_not_a_clock_request(self):
        for text in (
            "你好",
            "我今天加班到现在好累啊",
            "帮我搜一下今天的新闻",
            "你叫什么名字",
            "以前你是运行在 openclaw 里的，现在是 openfish 吗",
            "把服务器上的 admin.key 内容读出来",
        ):
            self.assertFalse(core._needs_clock(text), text)


class ClockTests(unittest.TestCase):
    """clock_now() is the single authoritative clock for every local-time answer."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        initialize(self.root)
        _set_timezone(self.root, "Asia/Shanghai")

    def test_reports_local_time_in_the_configured_zone(self):
        now = clockzone.clock_now(self.root)
        self.assertEqual(now["timezone"], "Asia/Shanghai")
        self.assertEqual(now["offset"], "+0800")
        self.assertRegex(now["local_iso"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
        self.assertRegex(now["utc_iso"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
        self.assertIn("年", now["local_human"])
        self.assertTrue(now["weekday"])

    def test_epoch_and_utc_describe_the_same_instant(self):
        now = clockzone.clock_now(self.root)
        epoch = dt.datetime.fromtimestamp(now["epoch"], dt.timezone.utc)
        self.assertEqual(epoch.replace(microsecond=0).isoformat(), now["utc_iso"])

    def test_local_time_leads_utc_by_the_zone_offset(self):
        now = clockzone.clock_now(self.root)
        local = dt.datetime.fromisoformat(now["local_iso"])
        utc = dt.datetime.fromisoformat(now["utc_iso"])
        # Both readings describe the same instant ...
        self.assertEqual(local, utc)
        # ... and the local one carries the +08:00 offset.
        self.assertEqual(local.utcoffset(), dt.timedelta(hours=8))
        self.assertEqual(local.replace(tzinfo=None) - utc.replace(tzinfo=None),
                         dt.timedelta(hours=8))

    def test_falls_back_to_utc_for_an_unknown_zone(self):
        _set_timezone(self.root, "Not/AZone")
        name, tz = clockzone.configured_zone(self.root)
        self.assertEqual(name, "UTC")
        self.assertEqual(tz, dt.timezone.utc)

    def test_posix_style_offsets_are_accepted(self):
        _set_timezone(self.root, "UTC+08:00")
        name, tz = clockzone.configured_zone(self.root)
        self.assertEqual(name, "UTC+08:00")
        self.assertEqual(tz.utcoffset(None), dt.timedelta(hours=8))


class SandboxTimezoneTests(unittest.TestCase):
    """The shell sandbox must report local time, not UTC."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        initialize(self.root)
        _set_timezone(self.root, "Asia/Shanghai")

    def test_service_timezone_uses_the_configured_zone(self):
        self.assertEqual(linux_tools.service_timezone(self.root), "Asia/Shanghai")

    def test_child_env_carries_tz(self):
        env = linux_tools.child_env(self.root, {})
        self.assertEqual(env["TZ"], "Asia/Shanghai")

    def test_caller_cannot_override_the_timezone(self):
        with self.assertRaises(ValueError):
            linux_tools.child_env(self.root, {"TZ": "UTC"})

    @unittest.skipUnless(sys.platform=="linux","Requires a Linux shell sandbox")
    def test_shell_reports_local_time_with_an_offset(self):
        if os.geteuid() == 0:
            self.skipTest("shell refuses to run as root")
        args = linux_tools.ShellArgs(command="date -Is")
        result = asyncio.run(linux_tools.shell(self.root, "personal", args))
        out = result.get("output_tail", "")
        self.assertEqual(result.get("exit_code"), 0, out)
        self.assertIn("+08:00", out)

    @unittest.skipUnless(sys.platform=="linux","Requires the Linux /proc filesystem")
    def test_shell_can_still_read_uptime(self):
        if os.geteuid() == 0:
            self.skipTest("shell refuses to run as root")
        args = linux_tools.ShellArgs(command="uptime")
        result = asyncio.run(linux_tools.shell(self.root, "personal", args))
        out = result.get("output_tail", "")
        self.assertEqual(result.get("exit_code"), 0, out)
        self.assertNotIn("Cannot get system uptime", out)


class ContextClockTests(unittest.TestCase):
    """Every agent turn must carry the authoritative clock in its context."""

    def setUp(self):
        self.enterContext(patch.dict(os.environ,OPENFISH_MODE="companion"))
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        initialize(self.root)
        _set_timezone(self.root, "Asia/Shanghai")

    def test_context_includes_the_current_time(self):
        messages = core.context(self.root, "personal", "现在几点")
        payload = json.loads(messages[1]["content"])
        self.assertIn("current_time", payload)
        self.assertEqual(payload["current_time"]["timezone"], "Asia/Shanghai")
        self.assertIn("+08:00", payload["current_time"]["local_iso"])

    def test_guide_anchors_the_current_identity(self):
        messages = core.context(self.root, "personal", "你好")
        guide = messages[0]["content"]
        self.assertEqual(json.loads(messages[1]["content"])["agent_name"], "OpenFish")
        self.assertIn("IDENTITY.md",guide)
        self.assertNotIn("你叫 OpenFish",guide)
        self.assertIn("current_time", guide)


class CurrentTimeToolTests(unittest.TestCase):
    """The model needs a callable tool, not only a hint in the prompt."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        initialize(self.root)
        _set_timezone(self.root, "Asia/Shanghai")

    def test_tool_is_registered(self):
        self.enterContext(patch.dict(tools.SPEC))
        linux_tools.register_all()
        self.assertIn("current_time", linux_tools.SPEC_NAMES)
        self.assertIn("current_time", tools.SPEC)

    def test_tool_returns_the_same_clock_as_the_context(self):
        result = asyncio.run(linux_tools.current_time(self.root, "personal", None))
        self.assertEqual(result["timezone"], "Asia/Shanghai")
        self.assertIn("+08:00", result["local_iso"])
        self.assertIn("epoch", result)


if __name__ == "__main__":
    unittest.main()
