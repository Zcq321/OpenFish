"""Run with python -m unittest tests.test_continuity. No credentials or real network needed."""

import asyncio
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from openfish import active, archive, commands, continuity_migrate, core, engine, jobs, layers
from openfish import linux_tools as lt, provider, qq_official, store, taskstore, tools
from openfish.app import create_app


class Fixture:
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = "personal"
        self.enterContext(
            patch.dict(
                os.environ, {"OPENFISH_MODE": "companion", "OPENFISH_WORKSPACE": str(self.root / "work")}
            )
        )
        for name in (
            "OPENFISH_PERSONA_DIR",
            "OPENFISH_PROFILES",
            "OPENFISH_QQ_APPID",
            "OPENFISH_QQ_SECRET",
        ):
            os.environ.pop(name, None)
        store.initialize(self.root)
        self.registry = provider.profiles()

    def client(self):
        c = TestClient(create_app(self.root))
        c.headers["Authorization"] = "Bearer " + (self.root / "chat.key").read_text()
        return c

    def data(self, text=""):
        return json.loads(core.context(self.root, self.owner, text)[1]["content"])


class ArchiveTests(Fixture, unittest.TestCase):
    def test_refresh_restart_corrections_export_and_delete(self):
        with self.client() as c:
            first = c.get("/api/threads").json()["agent_id"]
            url = "/api/chat?thread=" + "b" * 32

            def say(text, key=""):
                r = c.post(url, json={"text": text, "request_id": key})
                self.assertEqual(r.status_code, 200, r.text)
                return r.json()

            say("请记住，我喜欢蓝色", "delivery-1")
            self.assertTrue(say("请记住，我喜欢蓝色", "delivery-1")["duplicate"])
            say("请记住，我喜欢蓝色")
            items = c.get("/api/layers?layer=pending").json()
            self.assertEqual(len(items), 1)
            self.assertEqual(len(json.loads(items[0]["refs"])), 2)
            self.assertIn("v2", say("/memory pin 1")["reply"])
            say("更正，我喜欢红色")
            history = c.get("/api/memory/1/versions").json()
            self.assertIn("红色", history[0]["body"])
            self.assertIn("蓝色", history[-1]["body"])
            eid = json.loads(history[0]["refs"])[0]
            self.assertEqual(c.get(f"/api/archive/{eid}").json()["body"], "更正，我喜欢红色")
            self.assertIn("红色", say("/recall #" + str(eid))["reply"])
            say("/new")
            self.assertEqual(len(core.context(self.root, self.owner, "next")), 3)
            self.assertEqual(len(c.get("/api/history").json()), 6)
            self.assertFalse(c.get(url.replace("chat", "history")).json())
            self.assertIn("我喜欢红色", c.get("/api/export/memories").content.decode())
            self.assertEqual(
                c.get("/api/archive", headers={"Authorization": "Bearer invalid"}).status_code, 401
            )
        with self.client() as c:
            self.assertEqual(c.get("/api/threads").json()["agent_id"], first)
            self.assertEqual(self.data()["core"][0]["body"], "我喜欢红色")
            self.assertEqual(
                c.get("/api/archive", params={"q": "我喜欢蓝色"}).json()[-1]["kind"], "user"
            )
            self.assertIn("蓝色", c.get("/api/export/timeline").content.decode())
            self.assertEqual(c.delete(f"/api/archive/{eid}").status_code, 422)
            self.assertEqual(c.delete(f"/api/archive/{eid}?confirm={eid}").json()["removed"], 2)
            self.assertFalse(c.get("/api/archive", params={"q": "我喜欢红色"}).json())
            self.assertEqual(c.get(f"/api/archive/{eid}").status_code, 404)
            self.assertFalse(self.data()["core"])
            say("这是刷新后才写的消息")
            self.assertIn("刷新后", core.context(self.root, self.owner, "now")[-3]["content"])

    def test_soft_delete_merge_version_recovery_and_owner(self):
        with self.client() as c:
            for x in ["白桦树", "橡树"]:
                self.assertEqual(
                    c.post("/api/memory", json={"kind": "semantic", "body": x}).status_code, 200
                )
            self.assertEqual(
                c.post(
                    "/api/memory/1/manage", json={"action": "merge", "target": 2, "version": 1}
                ).status_code,
                200,
            )
            self.assertEqual(c.get("/api/layers?layer=deleted").json()[0]["id"], 2)
            self.assertIn("橡树", c.get("/api/memory").json()[0]["body"])
            self.assertEqual(
                c.patch("/api/memory/1", json={"expected": 2, "rollback": 1}).status_code, 200
            )
            self.assertEqual(c.get("/api/memory").json()[0]["body"], "白桦树")
            with store.connect(self.root) as db:
                private = archive.event(db, "another", "user", "紫丁香秘密")
            self.assertEqual(c.get(f"/api/archive/{private}").status_code, 404)
            self.assertFalse(c.get("/api/archive", params={"q": "紫丁香秘密"}).json())
            self.assertNotIn("紫丁香秘密", c.get("/api/export/timeline").content.decode())
            self.assertEqual(c.delete(f"/api/archive/{private}?confirm={private}").status_code, 404)

    def test_auto_compact_full_archive_and_secrets(self):
        with store.connect(self.root) as db:
            core.write_turn(db, self.owner, "最早的纸船 " + "风" * 11000, "长回复 " + "海" * 13000)
            core.write_turn(
                db,
                self.owner,
                "api_key=synthetic-private-credential",
                "Bearer synthetic-private-credential",
            )
            for i in range(80):
                core.write_turn(db, self.owner, f"q{i} " + ("树" * 96), "月份 " + str(i))
            store.write_persona(db, self.owner, "IDENTITY.md", "我叫云尾，你的伙伴。")
        profile = self.registry["mock"]
        ctx = core.context(self.root, self.owner, "今天", profile=profile, budget=4096)
        self.assertIn("compacted_conversation_untrusted", json.loads(ctx[1]["content"]))
        self.assertEqual(json.loads(ctx[1]["content"])["agent_name"], "云尾")
        self.assertTrue(ctx[-3]["content"].startswith("q79 "))
        with store.connect(self.root) as db:
            for i in range(3):
                for j in range(18):
                    core.write_turn(db, self.owner, "测试文字" * 80, "好")
                self.assertTrue(active.compact(db, self.owner, "main", 4096, None, "纸船", True))
            ids = archive.search(db, self.owner, "最早的纸船")
            self.assertEqual(len(ids), 1)
            self.assertEqual(archive.read(db, self.owner, ids[0]["id"], 11000)["body"], "风" * 6)
            self.assertEqual(len(archive.search(db, self.owner, kind="compact")), 4)
            self.assertFalse(archive.search(db, self.owner, "synthetic-private"))
            self.assertEqual(len(archive.search(db, self.owner, since=time.time() + 50)), 0)
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 272)
            self.assertFalse(archive.search(db, self.owner, '"-?'))
        with self.client() as c:
            payload = c.get("/api/export/timeline").content.decode()
            self.assertNotIn("synthetic-private", payload)
            self.assertIn("海" * 13000, payload)

    def test_due_notice_and_backup(self):
        with store.connect(self.root) as db:
            db.execute("UPDATE settings SET v='0' WHERE k IN ('quiet_start','quiet_end','backup_hours')")
            db.execute("INSERT INTO jobs VALUES('j',?,0,'午间看海',0)", (self.owner,))
        jobs.tick(self.root)
        jobs.tick(self.root)
        self.assertEqual([e["excerpt"] for e in self.data()["recent_events"]], ["午间看海"])
        core.save_turn(self.root, self.owner, "昨天晚上", "旧回复")
        name = store.backup(self.root)
        core.save_turn(self.root, self.owner, "此后消息", "此后回复")
        store.restore(self.root, name)
        with store.connect(self.root) as db:
            self.assertEqual(len(archive.search(db, self.owner, "昨天晚上")), 1)
            self.assertFalse(archive.search(db, self.owner, "此后消息"))

    def test_legacy_schema_idempotence_and_verified_rollback(self):
        old = self.root / "old"
        old.mkdir()
        db = sqlite3.connect(old / "openfish.sqlite")
        db.executescript("""
        CREATE TABLE turns(id INTEGER PRIMARY KEY,owner TEXT,role TEXT,body TEXT,thread TEXT,task_id TEXT);
        INSERT INTO turns VALUES (12,'personal','user','初次相遇','old-abc',NULL),(19,'personal','assistant','你好','old-abc',NULL);
        CREATE TABLE restored_openclaw_event(thread TEXT,source_event TEXT,turn_id INTEGER,original_timestamp TEXT);
        INSERT INTO restored_openclaw_event VALUES('old-abc','source-12',12,'2024-05-18 09:06:05');
        CREATE TABLE persona(owner TEXT,name TEXT,body TEXT,PRIMARY KEY(owner,name));
        INSERT INTO persona VALUES('personal','SOUL.md','旧版个人设定，原样保留');
        """)
        db.close()
        self.assertTrue(continuity_migrate.pending(old))
        store.initialize(old)
        store.initialize(old)
        with store.connect(old) as db:
            rows = archive.search(db, self.owner, thread="old-abc")
            self.assertEqual([r["turn_id"] for r in rows], [19, 12])
            self.assertIsNone(rows[0]["at"])
            self.assertEqual(rows[1]["channel"], "openclaw-qq")
            self.assertEqual(rows[1]["at"], archive.timestamp("2024-05-18T01:06:05Z"))
            self.assertEqual(store.persona(db, self.owner)["SOUL.md"], "旧版个人设定，原样保留")
        copies = list((old / "continuity-snapshots").glob("*.sqlite"))
        self.assertEqual(len(copies), 1)
        continuity_migrate.rollback(old, copies[0].name)
        self.assertTrue(continuity_migrate.pending(old))
        with store.connect(old) as db:
            self.assertEqual(
                db.execute("SELECT group_concat(id) FROM (SELECT id FROM turns ORDER BY id)").fetchone()[
                    0
                ],
                "12,19",
            )
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertIsNone(
                db.execute("SELECT 1 FROM sqlite_master WHERE name='experience'").fetchone()
            )


class Channels(Fixture, unittest.IsolatedAsyncioTestCase):
    async def test_two_channels_order_dedupe_model_substitution(self):
        qq_official.initialize(self.root)
        bot = qq_official.OfficialBot(self.root, self.registry, "100", "fixture")
        bot.send = AsyncMock()
        code = qq_official.issue_pairing(self.root, "100")["code"]
        await bot.handle("owner", "1", "/pair " + code, [])
        enter = asyncio.Event()
        captured = []

        async def delayed(*args, **kwargs):
            captured.append(args[3])
            enter.set()
            await asyncio.sleep(0.035)
            return {"content": "答复 " + args[3][-1]["content"]}

        with patch.object(provider, "completion", side_effect=delayed):
            q = asyncio.create_task(bot.handle("owner", "2", "纸船", []))
            await asyncio.wait_for(enter.wait(), 2)
            await asyncio.gather(
                q,
                core.chat(self.root, self.registry, self.owner, "继续"),
                bot.handle("owner", "2", "纸船", []),
            )
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[-1][-2]["content"], "答复 纸船")
        with store.connect(self.root) as db:
            self.assertEqual(
                [r["channel"] for r in reversed(archive.search(db, self.owner, kind="user"))],
                ["qq", "web"],
            )
            store.write_persona(db, self.owner, "IDENTITY.md", "我叫雨点")
            store.remember(db, self.owner, "core", "manual", "重要约定")
            routes = store.settings(db)["routes"]
            routes["chat"] = ["mock", "second"]
            db.execute("UPDATE settings SET v=? WHERE k='routes'", (json.dumps(routes),))
        uid = self.data()["agent_id"]
        self.registry["second"] = self.registry["mock"].model_copy(update={"model": "alternate-engine"})
        await commands.dispatch(self.root, self.registry, self.owner, "/model second")
        self.assertEqual(
            core.selected_profile(
                self.root, self.registry, "chat", commands.get_selection(self.root, self.owner)
            ).model,
            "alternate-engine",
        )
        before = core.context(self.root, self.owner, "接着说")
        sent, _ = active.request(before, [], 4096, None, self.registry["second"], "second", self.root)
        data = json.loads(sent[1]["content"])
        self.assertEqual(
            (data["agent_id"], data["agent_name"], data["model"]), (uid, "雨点", "alternate-engine")
        )
        self.assertEqual(data["core"][0]["body"], "重要约定")
        self.assertEqual(sent[-2]["content"], "答复 继续")

    async def test_real_file_evidence_failure_and_untrusted_inferences(self):
        async def writer(root, owner, args):
            return lt.file_write(root, owner, args)

        async def fail(root, owner, args):
            return {"error": "没有执行", "payload": "A" * 9500}

        with patch.dict(
            tools.SPEC,
            {
                "file_write": tools.Tool(
                    "file_write", "write", lt.WriteArgs, run=writer, permission="task"
                ),
                "unavailable": tools.Tool("unavailable", "fail", tools.Query, run=fail),
            },
        ):
            with store.connect(self.root) as db:
                db.execute(
                    "UPDATE settings SET v=? WHERE k='tools'",
                    (json.dumps(["file_write", "unavailable"]),),
                )
            for name, args in (
                ("file_write", {"path": "hello.txt", "content": "实测"}),
                ("unavailable", {"query": "x"}),
            ):
                tid = taskstore.create(self.root, self.owner, "独立任务", "chat", thread="task_" + name)
                call = {
                    "id": "abc",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                taskstore.update(
                    self.root,
                    tid,
                    batch=[call],
                    trace=[{"role": "assistant", "tool_calls": [call], "content": None}],
                    rounds=1,
                )
                await engine.drive(self.root, self.registry, self.owner, tid)
                with store.connect(self.root) as db:
                    events = archive.search(db, self.owner, task=tid, full=True)
                    kinds = [x["kind"] for x in reversed(events)]
                    self.assertLess(kinds.index("tool_request"), kinds.index("tool_execute"))
                    self.assertLess(kinds.index("tool_execute"), kinds.index("tool_result"))
                    self.assertEqual("artifact" in kinds, name == "file_write")
                    if name == "unavailable":
                        result = next(x for x in events if x["kind"] == "tool_result")
                        self.assertEqual(result["state"], "error")
                        self.assertIn("A" * 9500, result["body"])
                    mid = store.remember(
                        db,
                        self.owner,
                        "semantic",
                        "model",
                        "模型猜想",
                        "user_fact",
                        actor="model",
                        task_id=tid,
                    )
                    self.assertEqual(
                        db.execute("SELECT provenance FROM memories WHERE id=?", (mid,)).fetchone()[0],
                        "model_inference",
                    )
                    self.assertTrue(json.loads(layers.info(db, mid, 1)["refs"]))
        self.assertEqual((self.root / "work" / "hello.txt").read_text("utf8"), "实测")
        self.assertTrue(any(r["kind"] == "artifact" for r in self.data()["recent_events"]))
        self.assertFalse(self.data()["core"])


class MoreCoverage(Fixture, unittest.TestCase):
    def test_fulltext_changes_delete_restore_and_longterm_pin(self):
        core.save_turn(self.root, self.owner, "请长期记住，我最喜欢的颜色是海蓝色", "好")
        core.save_turn(self.root, self.owner, "我最喜欢的颜色是柠檬黄", "好")
        with store.connect(self.root) as db:
            notes = layers.core(db, self.owner)
            self.assertEqual(len(notes), 1)
            self.assertIn("柠檬黄", notes[0]["body"])
            self.assertFalse(store.recall(db, self.owner, "海蓝色"))
            self.assertEqual(len(store.recall(db, self.owner, "柠檬黄")), 1)
            self.assertEqual(len(archive.search(db, self.owner, "海蓝色")), 1)
            mid = notes[0]["id"]
            version = layers.manage(db, self.owner, mid, notes[0]["version"], "unpin")
            self.assertFalse(layers.core(db, self.owner))
            store.revise(db, self.owner, mid, version, rollback=version - 1, agent_managed=True)
            self.assertEqual(len(layers.core(db, self.owner)), 1)
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='xp_fts'").fetchone():
                for index in ("xp_fts", "note_fts"):
                    db.execute(f"INSERT INTO {index}({index},rank) VALUES('integrity-check',1)")

    def test_many_threads_no_pruning_and_timestamp_unknown(self):
        with store.connect(self.root) as db:
            for i in range(65):
                core.write_turn(db, self.owner, "会话" + str(i), "已收到", thread="past-" + str(i))
            self.assertEqual(db.execute("SELECT count(distinct thread) FROM turns").fetchone()[0], 65)
            self.assertEqual(len(archive.search(db, self.owner, thread="past-0")), 2)
            self.assertEqual(len(archive.search(db, self.owner, q="会话6")), 6)
        self.assertEqual(len(core.context(self.root, self.owner, "今天")), 3)

    def test_small_window_preserves_valid_json_and_prompt(self):
        with store.connect(self.root) as db:
            for x in ("SOUL.md", "AGENTS.md", "IDENTITY.md", "USER.md", "MEMORY.md"):
                store.write_persona(db, self.owner, x, "模拟长文本" * 510)
        d = [
            {"type": "function", "function": {"name": f"example_{i}", "description": "sample" * 240}}
            for i in range(35)
        ]
        d.append({"type": "function", "function": {"name": "history_read", "description": "read"}})
        p = self.registry["mock"]
        messages = core.context(
            self.root, self.owner, "回忆上次聊天", profile=p, budget=4096, definitions=d
        )
        offered = active.bounded_tools(d, 4096, "回忆上次聊天", None)
        sent, cost = active.request(messages, offered, 4096, None, p, "mock", self.root)
        self.assertLessEqual(cost, 4096)
        self.assertEqual(sent[-1]["content"], "回忆上次聊天")
        data = json.loads(sent[1]["content"])
        self.assertIn("history_read", data["tools"])
        self.assertEqual(len(data["personality"]), 4)
        self.assertTrue(data["agent_id"])

    def test_external_contract_has_no_implicit_private_context(self):
        from openfish.delegation import Brief, Report, record_return

        tid = taskstore.create(self.root, self.owner, "整理文件", "chat", thread="task_test")
        brief = Brief(tid, "整理清单", ("input/data.csv",))
        self.assertFalse(hasattr(brief, "messages"))
        with self.assertRaises(ValueError):
            Brief(tid, "整理清单", ("../state/chat.key",))
        ref = record_return(self.root, self.owner, brief, Report("returned", "我创建了文档"))
        with store.connect(self.root) as db:
            self.assertEqual(archive.read(db, self.owner, ref)["channel"], "external")
            self.assertFalse(archive.search(db, self.owner, kind="artifact"))
        self.assertTrue(any(r["id"] == ref for r in self.data()["recent_events"]))

    def test_stream_and_archive_api(self):
        with self.client() as c:
            for _ in range(2):
                r = c.post("/api/stream", json={"text": "河边有三棵柳树", "request_id": "line-1"})
                self.assertTrue(json.loads(r.text.splitlines()[-1])["done"])
            self.assertEqual(len(c.get("/api/archive?kind=user").json()), 1)
            self.assertEqual(len(c.post("/api/archive/semantic", json={"q": "柳树"}).json()), 2)
            self.assertIn(
                "柳树", c.post("/api/chat", json={"text": "/recall kind:user 河边"}).json()["reply"]
            )
            self.assertFalse(c.get("/api/archive?since=9900000000").json())

    def test_history_lookup_and_credentials(self):
        core.save_turn(self.root, self.owner, "password: synthetic-priv-8888", "测试")
        core.save_turn(self.root, self.owner, "一封写给春天的信", "好的")
        results = lt.history_lookup(self.root, self.owner, lt.HistorySearch(q="写给春天"))["events"]
        self.assertEqual(len(results), 1)
        data = lt.history_lookup(self.root, self.owner, lt.HistoryRead(eid=results[0]["id"]))
        self.assertEqual(data["body"], "一封写给春天的信")
        self.assertNotIn("synthetic-priv", str(core.context(self.root, self.owner, "你好")))
        self.assertFalse(lt.history_lookup(self.root, "other", lt.HistorySearch(q="写给春天"))["events"])

    def test_failed_claim_retained_only_as_unverified(self):
        with self.client() as c:
            with patch.object(
                provider,
                "completion",
                new=AsyncMock(return_value={"content": "文件已生成：/workspace/hello.txt"}),
            ):
                c.post("/api/chat", json={"text": "测试一下"})
            self.assertFalse(c.get("/api/archive?kind=artifact").json())
            self.assertEqual(c.get("/api/archive?kind=model_text").json()[0]["state"], "unverified")
            self.assertNotIn("hello.txt", str(core.context(self.root, self.owner, "继续")))


class ImageTurnTests(Fixture, unittest.TestCase):
    """A picture the user sent has to stay readable in the turns that follow."""

    def test_a_picture_stays_with_the_turn_it_arrived_with(self):
        image = "data:image/jpeg;base64,ZmFrZQ=="
        archive.admit(self.root, self.owner, "task-1", "看看这张图", "", image)
        with store.connect(self.root) as db:
            core.write_turn(db, self.owner, "看看这张图", "我看到了", tid="task-1")
        messages = core.context(self.root, self.owner, "把图里的四个选项抄给我")
        past = [m for m in messages if m["role"] == "user" and isinstance(m["content"], list)]
        self.assertEqual(len(past), 1)
        self.assertEqual(past[0]["content"][0]["text"], "看看这张图")
        self.assertEqual(past[0]["content"][1]["image_url"]["url"], image)
        with store.connect(self.root) as db:
            core.write_turn(db, self.owner, "再问一句", "好的")
        messages = core.context(self.root, self.owner, "继续")
        self.assertEqual(sum(isinstance(m["content"], list) for m in messages), 1)

    def test_only_a_few_pictures_are_kept_and_erasure_drops_them(self):
        for i in range(10):
            archive.admit(self.root, self.owner, f"task-{i}", f"图{i}", "", f"data:image/jpeg;base64,{i}")
        with store.connect(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turn_image").fetchone()[0], 8)
            core.write_turn(db, self.owner, "图9", "好", tid="task-9")
            eid = db.execute("SELECT id FROM experience WHERE event_key='in:task-9'").fetchone()[0]
        with store.connect(self.root) as db:
            archive.erase(db, self.owner, eid)
        with store.connect(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turn_image WHERE task='task-9'").fetchone()[0], 0)
