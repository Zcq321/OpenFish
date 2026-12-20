"""Regression: a provider reply with tool_calls:null must not break the turn.

Some OpenAI-compatible endpoints return ``"tool_calls": null`` on a plain
text reply instead of omitting the key. ``check_message`` used to pass that
null through, and ``guarded_batch`` then iterated it, raising
``TypeError: 'NoneType' object is not iterable``. That swallowed the final
reply, marked the task failed, and (over QQ) hid the error behind a bare
"message handling failed (TypeError)".
"""

import unittest

from openfish import provider


class NullToolCallsTest(unittest.TestCase):
    def test_check_message_drops_null_tool_calls(self):
        msg = {"role": "assistant", "content": "done", "tool_calls": None}
        checked = provider.check_message(msg, [], repair=False)
        self.assertEqual(checked["content"], "done")
        self.assertNotIn("tool_calls", checked)

    def test_guarded_batch_handles_missing_tool_calls(self):
        self.assertEqual(provider.guarded_batch({"content": "done"}), [])

    def test_guarded_batch_handles_null_tool_calls(self):
        # Defensive: even a null that slips through must not raise.
        self.assertEqual(provider.guarded_batch({"content": "done", "tool_calls": None}), [])

    def test_full_no_tool_reply_survives(self):
        # The exact sequence that used to crash: check_message then guarded_batch.
        msg = {"role": "assistant", "content": "修好了", "tool_calls": None}
        checked = provider.check_message(msg, [], repair=False)
        calls = provider.guarded_batch(checked)
        self.assertEqual(calls, [])
        self.assertEqual(checked["content"], "修好了")

    def test_real_tool_calls_still_work(self):
        msg = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "type": "function",
                    "id": "c1",
                    "function": {"name": "current_time", "arguments": "{}"},
                }
            ],
        }
        offered = [{"type": "function", "function": {"name": "current_time", "parameters": {}}}]
        checked = provider.check_message(msg, offered, repair=False)
        calls = provider.guarded_batch(checked)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["function"]["name"], "current_time")


if __name__ == "__main__":
    unittest.main()
