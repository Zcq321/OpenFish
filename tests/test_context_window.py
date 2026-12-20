import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openfish import commands, context_window as cw, core, provider
from openfish.store import connect, initialize, settings


class TokenContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = initialize(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.object(cw, "enabled", return_value=True))
        self.enterContext(patch.object(commands, "enabled", return_value=True))
        self.registry = provider.profiles()

    async def test_keeps_more_than_eighty_short_messages_and_scopes_new(self):
        with connect(self.root) as db:
            for i in range(50):
                core.write_turn(db, "personal", f"question{i}", f"answer{i}", thread="chat1")
            core.write_turn(db, "personal", "other thread", "reply", thread="chat2")
        profile = self.registry["mock"]
        messages = core.context(self.root, "personal", "next", "chat1", profile, 4096)
        self.assertEqual(len(messages), 103)
        self.assertIn("question0", [m["content"] for m in messages])
        await commands.dispatch(self.root, self.registry, "personal", "/new", thread="chat1")
        self.assertEqual(len(core.context(self.root, "personal", "next", "chat1", profile, 4096)), 3)
        self.assertEqual(len(core.context(self.root, "personal", "next", "chat2", profile, 4096)), 5)
        with connect(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 102)

    async def test_context_override_and_status(self):
        reply = await commands.dispatch(self.root, self.registry, "personal", "/context 16k")
        self.assertIn("16,000", reply["reply"])
        self.assertEqual(cw.override(self.root, "personal"), 16000)
        status = await commands.dispatch(self.root, self.registry, "personal", "/status")
        self.assertIn("输入 Token", status["reply"])
        self.assertNotIn("8 条", status["reply"])
        await commands.dispatch(self.root, self.registry, "personal", "/context auto")
        self.assertEqual(cw.override(self.root, "personal"), 0)

    async def test_budget_lists_and_sets_limits(self):
        listing = await commands.dispatch(self.root, self.registry, "personal", "/budget")
        self.assertIn("单任务上限：100,000", listing["reply"])
        self.assertIn("今日：0 / 100,000", listing["reply"])
        self.assertIn("/budget task|day|month", listing["reply"])
        await commands.dispatch(self.root, self.registry, "personal", "/budget task 2500000")
        await commands.dispatch(self.root, self.registry, "personal", "/budget day 20m")
        with connect(self.root) as db:
            cfg = settings(db)
        self.assertEqual(cfg["agent"]["micro_usd"], 2500000)
        self.assertEqual(cfg["agent"]["iterations"], 50)
        self.assertEqual(cfg["day"], 20000000)
        self.assertIn("用法", (await commands.dispatch(self.root, self.registry, "personal", "/budget month abc"))["reply"])
        self.assertIn("上限", (await commands.dispatch(self.root, self.registry, "personal", "/budget task 999999999999"))["reply"])
        with connect(self.root) as db:
            self.assertEqual(settings(db)["agent"]["micro_usd"], 2500000)

    def test_fit_preserves_request_image_and_complete_tool_exchange(self):
        prefix = [{"role":"system","content":"guide"},{"role":"user","content":"persona"}]
        history = [{"role":"user","content":"x"*800},{"role":"assistant","content":"y"*800}]
        prompt = {"role":"user","content":[{"type":"text","text":"work"},{"type":"image_url","image_url":{"url":"x"*20000}}]}
        trace = [{"role":"assistant","content":None,"tool_calls":[{"id":"a"}]},
                 {"role":"tool","tool_call_id":"a","content":"done"}]
        result, used = cw.fit(prefix+history+[prompt]+trace, [], 2300)
        self.assertEqual(result, prefix+[prompt]+trace)
        self.assertLessEqual(used,2300)

    def test_model_ceiling_and_output_reservation(self):
        profile = self.registry["mock"].model_copy(update={
            "url":"https://api-inference.modelscope.cn/v1","model":"deepseek-ai/DeepSeek-V4.1-Flash-1017",
            "input_limit":1_000_000,"output_limit":4096})
        self.assertEqual(cw.prompt_limit(profile), 995904)
        self.assertEqual(cw.prompt_limit(profile, 64000), 64000)
        self.assertLess(cw.reserve_input(2000,cw.prompt_limit(profile)), 3000)
        official = self.registry["mock"].model_copy(update={
            "url":"https://api.deepseek.com","model":"deepseek-flash",
            "input_limit":1_000_000,"output_limit":4096})
        self.assertEqual(cw.prompt_limit(official), 995904)
        other = self.registry["mock"].model_copy(update={
            "url":"https://api.deepseek.com","model":"deepseek-v4-pro",
            "input_limit":1_000_000,"output_limit":4096})
        self.assertEqual(cw.prompt_limit(other), 1_000_000)

