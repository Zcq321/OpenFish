"""Progress streaming and the tool-call repairs that keep a task honest.

The fixtures reproduce failures seen on record: an argument cut off by the
output limit, one tool failing over and over, and a search result so large the
old code replaced it with an excerpt that hid its sources.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openfish import engine, provider, tools
from openfish.app import create_app
from openfish.store import connect


def call(cid, name, arguments):
    if isinstance(arguments, dict):
        arguments = json.dumps(arguments)
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": arguments}}


def batch(*calls):
    return {"role": "assistant", "content": None, "tool_calls": list(calls)}


class BaseCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.c = self.enterContext(TestClient(create_app(self.root)))
        self.h = {"Authorization": "Bearer " + (self.root / "chat.key").read_text()}
        self.admin = {"Authorization": "Bearer " + (self.root / "admin.key").read_text()}

    def cfg(self, names):
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        cfg["tools"] = names
        self.c.put("/api/admin/settings", headers=self.admin, json=cfg).raise_for_status()

    def register(self, name, action, **extra):
        t = tools.Tool(name, "Fixture read", tools.Query, run=action, parallel=True, idempotent=True, **extra)
        tools.register(t)
        self.addCleanup(tools.SPEC.pop, name)
        return t

    def post(self, text):
        return self.c.post("/api/chat", headers=self.h, json={"text": text}).json()


class ProgressCase(BaseCase):
    def setUp(self):
        # Commands and the progress feed both need the companion mode.
        env = patch.dict(os.environ, {"OPENFISH_MODE": "companion"})
        self.addCleanup(env.stop)
        env.start()
        super().setUp()

    def lines(self, text):
        with self.c.stream(
            "POST", "/api/chat/live", headers=self.h, json={"text": text}
        ) as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn("ndjson", response.headers["content-type"])
            return [json.loads(line) for line in response.iter_lines() if line.strip()]

    def test_a_turn_streams_tool_calls_and_the_final_reply(self):
        self.cfg(["memory_search"])
        seq = [batch(call("t1", "memory_search", {"query": "tea"})), {"content": "done"}]
        with patch.object(provider, "mock", lambda m, o: seq.pop(0) if seq else {"content": "done"}):
            events = self.lines("帮我查一下茶")
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[-2:], ["final", "done"])
        starts = [e for e in events if e.get("type") == "tool" and e["phase"] == "start"]
        ends = [e for e in events if e.get("type") == "tool" and e["phase"] == "end"]
        self.assertEqual([e["name"] for e in starts], ["memory_search"])
        self.assertEqual([e["state"] for e in ends], ["ok"])
        self.assertEqual(ends[0]["id"], starts[0]["id"])
        self.assertIn("query", starts[0]["arguments"])
        final = events[-2]["result"]
        self.assertEqual(final["reply"], "done")
        # The same turn through the endpoint without a watcher stays quiet.
        plain = self.c.post("/api/chat", headers=self.h, json={"text": "你好"}).json()
        self.assertIn("OpenFish ·", plain["reply"])

    def test_a_command_turn_still_streams_only_the_final_reply(self):
        events = self.lines("/help")
        self.assertEqual([e["type"] for e in events], ["final", "done"])
        self.assertIn("命令", events[-2]["result"]["reply"])


class ArgumentRepairCase(BaseCase):
    def test_a_cut_off_argument_says_so_and_the_task_can_continue(self):
        async def read(root, owner, args):
            return {"answer": args.query}

        self.register("demo_read", read)
        self.cfg(["demo_read"])
        seq = [
            batch(call("a", "demo_read", '{"query": "vvvvvv')),
            batch(call("b", "demo_read", {"query": "short"})),
            {"content": "done"},
        ]
        seen = []
        with patch.object(provider, "mock", lambda m, o: (seen.append(m[-1]), seq.pop(0))[1]):
            result = self.post("请帮我查询")
        self.assertEqual(result["reply"], "done")
        # The reply the model received for its broken call names the real problem.
        problems = [m for m in seen if m["role"] == "tool"]
        self.assertTrue(problems)
        problem = json.loads(problems[0]["content"])
        self.assertIn("参数不完整", problem["error"])
        self.assertIn("没有执行", problem["error"])
        self.assertNotIn("dependency", problem["error"].lower())

    def test_invalid_json_names_the_problem(self):
        problem = tools.argument_problem("{not json")
        self.assertIn("不是合法的 JSON", problem)
        self.assertIn("没有执行", problem)
        self.assertEqual(tools.argument_problem('{"query":"x"}'), None)
        self.assertIn("JSON 对象", tools.argument_problem('["a"]'))

    def test_a_tool_that_keeps_failing_stops_the_task_with_the_reason(self):
        async def broken(root, owner, args):
            raise OSError("no device")

        self.register("demo_broken", broken)
        self.cfg(["demo_broken"])
        rounds = iter("abcd")

        def fresh(*_):
            key = next(rounds)
            return batch(call("c" + key, "demo_broken", {"query": "v" + key}))

        with patch.object(provider, "mock", fresh):
            result = self.post("再试一次")
        self.assertEqual(result["status"], "stopped")
        self.assertIn("demo_broken", result["reason"])
        self.assertIn("4 times", result["reason"])
        # The model was warned once before the task gave up.
        with connect(self.root) as db:
            trace = json.loads(
                db.execute("SELECT trace FROM agent_task ORDER BY created DESC LIMIT 1").fetchone()[0]
            )
        advice = [m for m in trace if m["role"] == "tool" and "advice" in (m.get("content") or "")[:400]]
        self.assertTrue(advice)

    def test_validation_names_the_broken_field(self):
        async def ok(root, owner, args):
            return {"answer": "x"}

        self.register("demo_ok", ok)
        self.cfg(["demo_ok"])
        with patch.object(provider, "mock", return_value=batch(call("v", "demo_ok", {"unknown": 1}))):
            result = self.post("检查参数")
        self.assertEqual(result["status"], "stopped")
        with connect(self.root) as db:
            trace = json.loads(
                db.execute("SELECT trace FROM agent_task ORDER BY created DESC LIMIT 1").fetchone()[0]
            )
        tool_messages = [m["content"] for m in trace if m["role"] == "tool"]
        self.assertTrue(tool_messages)
        self.assertIn("unknown", tool_messages[0])


class ToolOfferBoundaryCase(BaseCase):
    def setUp(self):
        env = patch.dict(os.environ, {"OPENFISH_MODE": "companion"})
        self.addCleanup(env.stop)
        env.start()
        super().setUp()

    def test_an_enabled_but_unoffered_tool_is_never_run(self):
        executed = []

        async def action(root, owner, args):
            executed.append(args.query)
            return {"answer": "unexpected"}

        self.register("demo_hidden", action)
        self.cfg(["demo_hidden"])
        attempted = provider.check_message(
            batch(call("hidden1", "demo_hidden", {"query": "x"})), [], repair=True
        )
        with patch.object(provider, "completion", side_effect=[attempted, {"role": "assistant", "content": "done"}]):
            result = self.post("请执行操作")
        self.assertEqual(executed, [])
        self.assertEqual(result["reply"], "done")

    def test_an_unknown_tool_returns_an_error_without_crashing(self):
        attempted = provider.check_message(
            batch(call("missing1", "not_a_real_tool", {})), [], repair=True
        )
        with patch.object(provider, "completion", side_effect=[attempted, {"role": "assistant", "content": "done"}]):
            result = self.post("请执行操作")
        self.assertEqual(result["reply"], "done")


class ResultBudgetCase(unittest.TestCase):
    def test_a_large_result_keeps_its_shape_and_says_what_was_left_out(self):
        value = {"results": ["x" * 200 for _ in range(120)], "sources": [{"title": "t", "url": "https://e/%d" % i} for i in range(30)]}
        message = engine.tool_message("c1", value)
        body = json.loads(message["content"])
        self.assertIn("_truncated", body)
        self.assertIn("已省略", body["_truncated"])
        self.assertIn("sources", body)
        self.assertTrue(body["sources"])
        # A small result is passed through untouched.
        small = engine.tool_message("c2", {"answer": "tea"})
        self.assertEqual(json.loads(small["content"]), {"answer": "tea"})

    def test_the_budget_scales_with_the_model_window(self):
        self.assertEqual(engine.result_budget(16384), engine.RESULT_FLOOR)
        self.assertEqual(engine.result_budget(1000000), engine.RESULT_CEILING)
class StreamWireCase(unittest.TestCase):
    """A streaming provider, exercised over real HTTP SSE.

    Drafts and reasoning stay internal until verification, tool-call
    fragments must be joined into one executable call, and a plain /api/chat
    against the same profile must still send a buffered request.
    """

    def setUp(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.requests = []
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                obj = json.loads(raw)
                requests.append(obj)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream" if obj.get("stream") else "application/json")
                self.send_header("Accept-Encoding", "identity")
                self.end_headers()

                def chunk(piece):
                    self.wfile.write(piece)
                    self.wfile.flush()

                if obj.get("stream"):
                    def event(payload):
                        chunk(("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf8"))
                    if obj["messages"][-1].get("role") == "tool":
                        event({"choices": [{"delta": {"content": "流式回"}}]})
                        event({"choices": [{"delta": {"content": "答完成"}}]})
                        event({"choices": [{"delta": {}, "finish_reason": "stop"}]})
                        event({"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 6}})
                    else:
                        event({"choices": [{"delta": {"reasoning_content": "让我查一"}}]})
                        event({"choices": [{"delta": {"reasoning_content": "下这个查询。"}}]})
                        event({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "frag-1", "type": "function", "function": {"name": "memory_se"}}]}}]})
                        event({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "arch", "arguments": '{"query":'}}]}}]})
                        event({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"tea"}'}}]}}]})
                        event({"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 9}})
                    chunk(b"data: [DONE]\n\n")
                    return
                msg = {"role": "assistant", "content": "缓冲回答"}
                result = {"choices": [{"message": msg}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}}
                chunk(json.dumps(result).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = Path(t.name)
        cfg = {
            "sflow": {
                "url": f"http://127.0.0.1:{server.server_port}/v1",
                "model": "sflow",
                "tasks": ["chat"],
                "input_limit": 64000,
                "output_limit": 64,
                "input_rate": 1,
                "output_rate": 1,
                "fixed_cap": 0,
                "functions": True,
                "streaming": True,
            }
        }
        f = root / "profiles.json"
        f.write_text(json.dumps(cfg))
        env = patch.dict(os.environ, OPENFISH_PROFILES=str(f), OPENFISH_KEY_SFLOW="fixture-only")
        env.start()
        self.addCleanup(env.stop)
        mode = patch.dict(os.environ, {"OPENFISH_MODE": "companion"})
        mode.start()
        self.addCleanup(mode.stop)
        self.root = root
        self.c = self.enterContext(TestClient(create_app(root)))
        self.h = {"Authorization": "Bearer " + (root / "chat.key").read_text()}
        self.admin = {"Authorization": "Bearer " + (root / "admin.key").read_text()}

    def route(self):
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        cfg["routes"]["chat"] = ["sflow"]
        self.c.put("/api/admin/settings", headers=self.admin, json=cfg).raise_for_status()

    def test_stream_hides_reasoning_and_unchecked_drafts_but_joins_calls(self):
        self.route()
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        cfg["tools"] = ["memory_search"]
        self.c.put("/api/admin/settings", headers=self.admin, json=cfg).raise_for_status()
        with self.c.stream("POST", "/api/chat/live", headers=self.h, json={"text": "查一下茶"}) as response:
            events = [json.loads(line) for line in response.iter_lines() if line.strip()]
        kinds = [(e["type"], e.get("phase")) for e in events]
        self.assertEqual(
            kinds,
            [
                ("attempt", None),
                ("tool", "start"),
                ("tool", "end"),
                ("attempt", None),
                ("final", None),
                ("done", None),
            ],
        )
        self.assertNotIn("让我查一", str(events))
        self.assertNotIn("流式回", str(events[:-2]))
        start = next(e for e in events if e["type"] == "tool" and e["phase"] == "start")
        self.assertEqual(start["name"], "memory_search")
        end = next(e for e in events if e["type"] == "tool" and e["phase"] == "end")
        self.assertEqual(end["state"], "ok")
        self.assertEqual(events[-2]["result"]["reply"], "流式回答完成")
        # The streamed request really asked for SSE.
        self.assertTrue(self.requests[0].get("stream"))

    def test_a_plain_turn_against_the_same_profile_stays_buffered(self):
        self.route()
        r = self.c.post("/api/chat", headers=self.h, json={"text": "你好"})
        self.assertEqual(r.json()["reply"], "缓冲回答")
        self.assertFalse(self.requests[0].get("stream"))


if __name__ == "__main__":
    unittest.main()


class StaticAssetsCase(BaseCase):
    def test_only_existing_assets_are_served(self):
        for name in ("app.js", "style.css", "models.js", "agent.css", "agent.js"):
            self.assertEqual(self.c.get("/ui/" + name).status_code, 200)
        self.assertEqual(self.c.get("/ui/desktop.js").status_code, 404)
