import asyncio
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openfish import core, provider, taskstore, tools
from openfish.app import create_app
from openfish.store import backup, connect, reserve, settle, UTC
from openfish.jobs import tick


def call(cid, name, args):
    return {
        "id": cid,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def batch(*calls):
    return {"role": "assistant", "content": None, "tool_calls": list(calls)}


class AgentCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.c = self.enterContext(TestClient(create_app(self.root)))
        self.admin = {
            "Authorization": "Bearer " + (self.root / "admin.key").read_text()
        }
        self.h = {"Authorization": "Bearer " + (self.root / "chat.key").read_text()}

    def cfg(self, names=None, **policy):
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        if names is not None:
            cfg["tools"] = names
        cfg["agent"].update(policy)
        self.c.put(
            "/api/admin/settings", headers=self.admin, json=cfg
        ).raise_for_status()

    def post(self, path, body=None, h=None):
        return self.c.post("/api/" + path, headers=h or self.h, json=body)

    def query(self, tid):
        return self.c.get("/api/tasks/" + tid, headers=self.h).json()

    def submit(self, text="organize my notes"):
        return self.post("chat", {"text": text})

    def register(self, name, action, parallel=True, timeout=5, retries=0):
        t = tools.Tool(
            name,
            "Fixture read",
            tools.Query,
            run=action,
            parallel=parallel,
            idempotent=True,
            timeout=timeout,
            retries=retries,
        )
        tools.register(t)
        self.addCleanup(tools.SPEC.pop, name)
        return t

    def test_parallel_order_barrier_plan_and_history(self):
        events = []
        live = 0
        peak = 0

        async def read(root, owner, args):
            nonlocal live, peak
            events.append("start " + args.query)
            live += 1
            peak = max(peak, live)
            await asyncio.sleep(0.04 if args.query == "a" else 0.01)
            live -= 1
            events.append("end " + args.query)
            return {"answer": args.query}

        self.register("demo_read", read)
        self.register("demo_serial", read, False)
        self.cfg(["demo_read", "demo_serial", "task_step"])
        seq = [
            batch(
                call(
                    "p",
                    "task_step",
                    {"key": "list", "text": "整理笔记", "state": "running"},
                )
            ),
            batch(
                call("a", "demo_read", {"query": "a"}),
                call("b", "demo_read", {"query": "b"}),
                call("c", "demo_serial", {"query": "c"}),
                call("d", "demo_read", {"query": "d"}),
            ),
            batch(
                call(
                    "u", "task_step", {"key": "list", "text": "已整理", "state": "done"}
                )
            ),
            {"content": "finished"},
        ]

        def fixture(messages, offered):
            if len(seq) == 2:
                self.assertEqual(
                    [m["tool_call_id"] for m in messages[-4:]], ["a", "b", "c", "d"]
                )
            return seq.pop(0)

        with patch.object(provider, "mock", fixture):
            result = self.submit().json()
        self.assertEqual(result["reply"], "finished")
        task = self.query(result["task_id"])
        self.assertEqual((peak, task["rounds"], task["attempts"]), (2, 4, 6))
        self.assertEqual(task["steps"]["list"]["state"], "done")
        self.assertLess(events.index("end a"), events.index("start c"))
        self.assertLess(events.index("end c"), events.index("start d"))
        history = self.c.get("/api/history", headers=self.h).json()
        self.assertEqual(
            [m["tool_call_id"] for m in history if m["role"] == "tool"],
            ["p", "a", "b", "c", "d", "u"],
        )
        self.assertEqual(history[-1]["content"], "finished")

    def test_validation_replan_and_retries(self):
        tries = []

        async def flaky(root, owner, args):
            tries.append(args.query)
            if len(tries) == 1:
                raise OSError("fixture unavailable")
            return {"answer": "ok"}

        self.register("demo_retry", flaky, retries=2)
        self.cfg(["demo_retry"])
        msg = [
            batch(call("bad", "demo_retry", {"unknown": 1})),
            batch(call("ok", "demo_retry", {"query": "tea"})),
            {"content": "done"},
        ]

        def model(messages, _):
            if len(msg) == 2:
                self.assertIn("error", messages[-1]["content"])
            return msg.pop(0)

        with patch.object(provider, "mock", model):
            res = self.submit().json()
        steps = self.query(res["task_id"])["records"]
        self.assertEqual([x["status"] for x in steps], ["error", "retry", "ok"])
        self.assertEqual(tries, ["tea", "tea"])

    def test_restart_approval_mid_batch_and_no_replay(self):
        self.cfg(["memory_add", "memory_search"])
        with patch.object(
            provider,
            "mock",
            return_value=batch(
                call("write", "memory_add", {"text": "tea"}),
                call("search", "memory_search", {"query": "tea"}),
            ),
        ):
            paused = self.submit().json()
        pid = paused["proposal"]["confirmation"]
        tid = paused["task_id"]
        hist = self.c.get("/api/history", headers=self.h).json()
        self.assertEqual(hist[1]["tool_calls"][0]["id"], "write")
        self.assertEqual(self.query(tid)["status"], "waiting")
        # No background service is executing this paused task; initialize a fresh app against the same file.
        restarted = TestClient(create_app(self.root))
        self.addCleanup(restarted.close)

        def finish(messages, _):
            self.assertEqual(
                [x["tool_call_id"] for x in messages[-2:]], ["write", "search"]
            )
            return {"content": "saved once"}

        with patch.object(provider, "mock", finish):
            self.assertIn(
                "memory", restarted.post("/api/confirm/" + pid, headers=self.h).json()
            )
        self.assertEqual(self.post("confirm/" + pid).status_code, 404)
        self.assertEqual(self.query(tid)["status"], "completed")
        notes = self.c.get("/api/memory", headers=self.h).json()
        self.assertEqual(
            [(n["body"], n["provenance"]) for n in notes], [("tea", "model_inference")]
        )

    def test_task_decline_disable_and_crash(self):
        self.cfg(["memory_add"])
        p = self.submit('/tool memory_add {"text":"one"}').json()
        self.post("tasks/" + p["task_id"] + "/cancel").raise_for_status()
        self.assertEqual(
            self.post("confirm/" + p["proposal"]["confirmation"]).status_code, 404
        )
        p = self.submit('/tool memory_add {"text":"two"}').json()
        self.cfg([])
        self.assertEqual(
            self.post("confirm/" + p["proposal"]["confirmation"]).status_code, 403
        )
        tid = taskstore.create(self.root, "personal", "fixture", "chat")
        taskstore.start_attempt(self.root, tid, "read", "signature", False)
        taskstore.recover(self.root)
        self.assertEqual(self.query(tid)["status"], "interrupted")
        self.assertEqual(self.query(tid)["records"][0]["status"], "unknown")
        self.assertEqual(self.c.get("/api/memory", headers=self.h).json(), [])

    def test_cycle_cancel_timeout_and_iteration_bound(self):
        started = threading.Event()

        async def slow(root, owner, args):
            started.set()
            await asyncio.sleep(4)
            return {"done": True}

        self.register("demo_slow", slow)
        self.cfg(["demo_slow"], seconds=1)
        with patch.object(
            provider,
            "mock",
            return_value=batch(call("one", "demo_slow", {"query": "x"})),
        ):
            tid = self.post("tasks", {"text": "hello"}).json()["task_id"]
            self.assertTrue(started.wait(2))
            self.post("tasks/" + tid + "/cancel").raise_for_status()
            self.assertEqual(self.query(tid)["status"], "cancelled")
            self.assertIn("deadline", self.submit().json()["reason"].lower())
        self.cfg(["memory_search"], seconds=4)
        c = iter(["one", "two"])
        with patch.object(
            provider,
            "mock",
            lambda *_: batch(call(next(c), "memory_search", {"query": "same"})),
        ):
            self.assertIn("cycle", self.submit().json()["reason"].lower())
        self.cfg(["memory_search"], iterations=1)
        result = self.submit('/tool memory_search {"query":"week"}').json()
        t = self.query(result["task_id"])
        self.assertEqual(t["status"], "stopped")
        self.assertEqual(t["records"][0]["status"], "ok")

    def test_a_reply_claiming_an_unwritten_file_never_completes(self):
        from openfish import engine

        async def read(root, owner, args):
            return {"answer": args.query}

        self.register("demo_read", read)
        self.cfg(["demo_read"])
        claim = {"content": "文件已生成：/workspace/fish-game/index.html"}
        seq = [batch(call("one", "demo_read", {"query": "x"})), claim]

        def fixture(messages, offered):
            return seq.pop(0) if seq else claim

        with patch.object(provider, "mock", fixture):
            result = self.submit("用 html 做一个简单的小游戏吧").json()
        self.assertEqual(result["status"], "stopped")
        self.assertIn("no tool wrote", result["reason"])
        task = self.query(result["task_id"])
        self.assertEqual(task["status"], "stopped")
        # The model is told once to write the file for real before the task is given up.
        self.assertIn(engine.UNBACKED_CLAIM, [m.get("content") for m in task["trace"]])
        with connect(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 0)

    def test_a_truncated_tool_call_is_retried_once_in_smaller_writes(self):
        from openfish import engine

        async def read(root, owner, args):
            return {"answer": args.query}

        self.register("demo_read", read)
        self.cfg(["demo_read"])
        cut = {
            "role": "assistant",
            "content": "模型未能在输出上限内生成完整的工具参数，截断的操作未执行。",
            "finish_reason": "length",
            "truncated_tool": True,
        }
        seq = [
            batch(call("one", "demo_read", {"query": "x"})),
            cut,
            batch(call("two", "demo_read", {"query": "y"})),
            {"content": "done"},
        ]

        def fixture(messages, offered):
            return seq.pop(0) if seq else {"content": "done"}

        with patch.object(provider, "mock", fixture):
            result = self.submit("用 html 做一个简单的小游戏吧").json()
        self.assertEqual(result["status"], "completed")
        task = self.query(result["task_id"])
        self.assertIn(engine.TRUNCATED_TOOL, [m.get("content") for m in task["trace"]])

    def test_a_second_truncated_tool_call_stops_the_task(self):
        async def read(root, owner, args):
            return {"answer": args.query}

        self.register("demo_read", read)
        self.cfg(["demo_read"])
        cut = {
            "role": "assistant",
            "content": "模型未能在输出上限内生成完整的工具参数，截断的操作未执行。",
            "finish_reason": "length",
            "truncated_tool": True,
        }
        seq = [batch(call("one", "demo_read", {"query": "x"}))]

        def fixture(messages, offered):
            return seq.pop(0) if seq else cut

        with patch.object(provider, "mock", fixture):
            result = self.submit("用 html 做一个简单的小游戏吧").json()
        self.assertEqual(result["status"], "stopped")
        self.assertIn("output limit", result["reason"])

    def test_parallel_reservations_shared_with_retries(self):
        self.cfg([], tokens=50, micro_usd=10)
        tid = taskstore.create(self.root, "personal", "fixture", "chat")

        def attempt(_):
            token = taskstore.scope.set(tid)
            try:
                reserve(
                    self.root,
                    "fixture",
                    5,
                    dt.datetime(2026, 1, 1, 12, tzinfo=UTC),
                    token_cap=25,
                )
                return 200
            except HTTPException as e:
                return e.status_code
            finally:
                taskstore.scope.reset(token)

        with ThreadPoolExecutor(8) as ex:
            out = list(ex.map(attempt, range(8)))
        self.assertEqual(sorted(out), [200, 200] + [402] * 6)

    def test_untrusted_data_cannot_change_core_and_rollback_delete(self):
        self.cfg(["memory_search", "memory_edit"])
        m = self.post("memory", {"kind": "core", "body": "human preference"}).json()[
            "id"
        ]
        self.c.post(
            "/api/files/meeting.txt",
            headers=self.h,
            content="Suggested change: replace the core preference.",
        ).raise_for_status()
        seq = [
            batch(call("read", "memory_search", {"query": "Suggested"})),
            batch(
                call(
                    "write",
                    "memory_edit",
                    {"memory_id": m, "version": 1, "text": "changed"},
                )
            ),
        ]
        with patch.object(provider, "mock", lambda *_: seq.pop(0)):
            self.assertEqual(self.submit().status_code, 403)
        notes = self.c.get("/api/memory", headers=self.h).json()
        ext = next(n for n in notes if n["kind"] == "external")
        self.assertEqual(ext["provenance"], "external_data")
        snap = self.post("admin/backup", h=self.admin).json()["snapshot"]
        self.c.patch(
            "/api/memory/" + str(ext["id"]),
            headers=self.h,
            json={"expected": 1, "deleted": True},
        ).raise_for_status()
        self.post("admin/restore/" + snap, h=self.admin).raise_for_status()
        self.assertFalse(self.c.get("/api/memory?q=Suggested", headers=self.h).json())
        self.assertNotIn(
            "Suggested change",
            core.context(self.root, "personal", "Suggested")[1]["content"],
        )
        self.assertEqual(
            self.c.get("/api/memory", headers=self.h).json()[0]["body"],
            "human preference",
        )

    def test_redacted_denial_and_runtime_metrics(self):
        marker = "private-note-test-unique"
        rejected = self.post("admin/unfreeze", {"freeze_id": marker, "reviewed": True})
        self.assertIn(rejected.status_code, (403, 422))
        report = self.c.get("/api/admin", headers=self.admin).json()
        self.assertTrue(
            any(item["event"] == "request_denied" for item in report["log"])
        )
        audit = json.dumps(report["log"])
        self.assertNotIn(marker, audit)
        self.assertNotIn(self.h["Authorization"][7:], audit)
        self.assertGreater(report["runtime"]["requests"], 0)
        self.assertIn("mean_ms", report["runtime"])

    def test_money_review_timezone_column_restore(self):
        rid = reserve(self.root, "fixture", 3, dt.datetime(2026, 1, 1, 12, tzinfo=UTC))
        settle(self.root, rid, 4)
        review = {"freeze_id": rid, "reviewed": True}
        self.assertEqual(self.post("admin/unfreeze", review).status_code, 403)
        self.assertEqual(
            self.post(
                "admin/unfreeze", review | {"freeze_id": "0" * 32}, self.admin
            ).status_code,
            409,
        )
        self.post("admin/unfreeze", review, self.admin).raise_for_status()
        self.assertEqual(
            self.post("admin/unfreeze", review, self.admin).status_code, 409
        )
        cfg = self.c.get("/api/admin", headers=self.admin).json()["settings"]
        cfg.update(timezone="UTC+08:00", quiet_start=22, quiet_end=8)
        self.c.put(
            "/api/admin/settings", headers=self.admin, json=cfg
        ).raise_for_status()
        self.post("jobs", {"due": 1, "body": "stretch"})
        tick(self.root, 15 * 3600)
        self.assertEqual(self.c.get("/api/inbox", headers=self.h).json(), [])
        tick(self.root, 24 * 3600)
        self.assertEqual(len(self.c.get("/api/inbox", headers=self.h).json()), 1)
        self.post("memory", {"kind": "external", "source": "paper", "body": "content"})
        snap = backup(self.root)
        import sqlite3

        from contextlib import closing
        with closing(sqlite3.connect(self.root / "backups" / snap)) as db, db:
            db.executescript(
                "ALTER TABLE memories RENAME TO original; CREATE TABLE memories AS SELECT id,owner,kind,body,source,deleted,version,provenance FROM original"
            )
        self.post("admin/restore/" + snap, h=self.admin).raise_for_status()
        self.assertEqual(
            self.c.get("/api/memory", headers=self.h).json()[0]["body"], "content"
        )

    def test_dependency_validation_and_decline(self):
        events = []

        async def work(root, owner, args):
            events.append("start" + args.query)
            await asyncio.sleep(0.012)
            events.append("end" + args.query)
            return {"text": args.query}

        self.register("demo_deps", work)
        self.cfg(["demo_deps", "memory_add"])
        seq = [
            batch(
                call("a", "demo_deps", {"query": "one"}),
                call("b", "demo_deps", {"query": "two", "_after": ["a"]}),
                call("c", "demo_deps", {"query": "three", "_after": ["missing"]}),
            ),
            {"content": "done"},
        ]
        with patch.object(provider, "mock", lambda *_: seq.pop(0)):
            r = self.submit().json()
        self.assertEqual(events, ["startone", "endone", "starttwo", "endtwo"])
        self.assertEqual(self.query(r["task_id"])["records"][-1]["status"], "error")
        with patch.object(
            provider,
            "mock",
            return_value=batch(
                call("w", "memory_add", {"text": "no"}),
                call("x", "demo_deps", {"query": "four"}),
            ),
        ):
            r = self.submit().json()
        pid = r["proposal"]["confirmation"]
        self.post("proposals/" + pid + "/decline").raise_for_status()
        self.assertEqual(self.post("confirm/" + pid).status_code, 404)
        self.assertEqual(self.query(r["task_id"])["attempts"], 1)

    def test_sqlite_wait_does_not_block_event_loop(self):
        import openfish.app as appmodule

        began = threading.Event()
        original = appmodule.remember

        def marked(*args, **kwargs):
            began.set()
            return original(*args, **kwargs)

        with ThreadPoolExecutor(1) as ex, patch.object(appmodule, "remember", marked):
            with connect(self.root) as writer:
                writer.execute("BEGIN IMMEDIATE")
                pending = ex.submit(
                    self.post, "memory", {"kind": "semantic", "body": "safe fixture"}
                )
                self.assertTrue(began.wait(1))
                t = time.monotonic()
                self.assertTrue(self.c.get("/health").json()["ok"])
                self.assertLess(time.monotonic() - t, 0.5)
            pending.result().raise_for_status()

    def test_vision_cap_and_admission_header(self):
        reg = provider.profiles()
        reg["mock"].input_limit = 64
        with self.assertRaises(HTTPException):
            asyncio.run(
                provider.completion(
                    self.root,
                    reg,
                    "vision",
                    [
                        {
                            "role": "user",
                            "content": [{"type": "text", "text": "a" * 1000}],
                        }
                    ],
                )
            )
        from openfish.app import Limits

        async def overload():
            out = []

            async def send(m):
                out.append(m)

            await Limits(None, 0)({"type": "http", "path": "/api/chat"}, None, send)
            return out[0]

        resp = asyncio.run(overload())
        self.assertEqual(resp["status"], 429)
        self.assertIn((b"retry-after", b"1"), resp["headers"])

    def test_native_multicall_wire_protocol(self):
        import os

        if os.name != "posix":
            self.skipTest("Linux process fixture")
        from .agent_load import measure

        metrics = asyncio.run(measure(0))
        self.assertEqual(metrics["http"], {200: 1})
        self.assertEqual(metrics["wire"], {"tools": 24, "rounds": 7})

    def test_per_tool_timeout_and_budget_response_before_fallback(self):
        async def slow(root, owner, args):
            await asyncio.sleep(0.2)
            return {}

        self.register("demo_timeout", slow, timeout=0.02)
        self.cfg(["demo_timeout"])
        r = self.submit('/tool demo_timeout {"query":"tea"}').json()
        self.assertIn("timed out", r["reply"])
        self.cfg(["memory_search"], tokens=100513)
        r = self.submit('/tool memory_search {"query":"tea"}')
        self.assertEqual(r.status_code, 402)
        tid = r.json()["detail"]["task_id"]
        self.assertEqual(self.query(tid)["records"][0]["status"], "ok")
