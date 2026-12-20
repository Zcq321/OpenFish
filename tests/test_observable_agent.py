"""Observable task reports, privacy, cancellation and desktop-compatible history."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from openfish import archive, core, events, outreach, progress, provider, qq_official, store, taskstore
from openfish.app import create_app
from tests.test_evidence import msg


class Observable(unittest.IsolatedAsyncioTestCase):
    async def test_live_summary_uses_events_and_not_model_claims(self):
        async def work():
            events.emit("reasoning",delta="private")
            events.emit("text",delta="unverified")
            events.emit("attempt")
            for i in ("a","b","c"):
                events.emit("tool",id=i,name="file_write",phase="start",task_id="t")
            events.emit("verified",id="a",name="file_write",task_id="t")
            events.emit("tool",id="a",name="file_write",phase="end",state="ok")
            events.emit("tool",id="b",name="file_write",phase="end",state="error")
            await asyncio.sleep(.085)
            events.emit("tool",id="c",name="file_write",phase="end",state="ok")
            return {"reply":"final answer"}
        stream=[json.loads(line) async for line in progress.watch(work,.01,ping=.05)]
        self.assertNotIn("private",str(stream))
        self.assertNotIn("unverified",str(stream))
        self.assertEqual([e["type"] for e in stream][-2:],["final","done"])
        first=next(e for e in stream if e["type"]=="progress")
        self.assertEqual((first["active"],first["completed"],first["failed"]),(1,1,1))
        self.assertIn("已核验 1 次文件变更",first["summary"])
        self.assertEqual(stream[-2]["result"]["reply"],"final answer")

    async def test_optional_keepalive_and_failure(self):
        async def work():
            await asyncio.sleep(.06)
            raise HTTPException(409,{"reason":"任务中止 password=abcde"})
        stream=[json.loads(line) async for line in progress.watch(work,0,ping=.01)]
        self.assertIn("ping",[e["type"] for e in stream])
        self.assertNotIn("progress",[e["type"] for e in stream])
        self.assertEqual(stream[-2]["status"],409)
        self.assertNotIn("abcde",str(stream))

    async def test_disconnect_never_leaks_an_orphan_task_or_observer(self):
        ended=asyncio.Event()
        async def work():
            try:
                events.emit("attempt")
                await asyncio.Event().wait()
            finally:ended.set()
        gen=progress.watch(work,0)
        self.assertIn("attempt",await anext(gen))
        await gen.aclose()
        self.assertTrue(ended.is_set())
        self.assertIsNone(events.current.get())

    async def test_parallel_streams_are_isolated(self):
        async def feed(label):
            async def work():
                events.emit("tool",phase="start",id=label,name="file_read")
                await asyncio.sleep(.002)
                events.emit("tool",phase="end",id=label,name="file_read",state="ok")
                return {"reply":label}
            return "".join([part async for part in progress.watch(work,0)])
        a,b=await asyncio.gather(feed("alice-id"),feed("bob-id"))
        self.assertIn("alice-id",a)
        self.assertNotIn("alice-id",b)
        self.assertNotIn("bob-id",a)

    def test_previews_never_contain_arbitrary_environment_values_or_known_secret_patterns(self):
        x=progress.preview({"command":"python read.py --password fixture012345","env":{"CUSTOM":"private!"},
                            "headers":{"authorization":"Bearer other1234567890"},"reasoning_content":"private!"})
        for bad in ["private!","fixture012345","other1234567890"]:
            self.assertNotIn(bad,x)

    async def test_qq_reports_only_for_opted_in_users_and_reserve_final_slots(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,OPENFISH_MODE="companion"):
            root=store.initialize(Path(tmp))
            qq_official.initialize(root)
            bot=qq_official.OfficialBot(root,{}, "100","fixture")
            bot.send=AsyncMock()
            receipt=qq_official.issue_pairing(root,"100")
            self.assertTrue(qq_official.redeem_pairing(root,"100","owner",receipt["code"]))
            async def model(*args,**kwargs):
                events.emit("tool",phase="start",id="a",name="shell")
                await asyncio.sleep(.20)
                return {"reply":"测试结果"*2500}
            with patch.object(core,"chat",side_effect=model),patch.object(progress,"qq_interval",return_value=.01):
                await bot.handle("owner","1","查询",False)
                self.assertEqual(bot.send.await_count,5)
                self.assertNotIn("正在执行命令",bot.send.await_args_list[0].args[1])
                bot.send.reset_mock()
                outreach.save_preferences(root,"personal",outreach.Preferences(qq_progress=True))
                await bot.handle("owner","2","查询",False)
                self.assertEqual([c.kwargs["seq"] for c in bot.send.await_args_list],[1,2,3,4,5])
                self.assertTrue(all(c.kwargs["mid"]=="2" for c in bot.send.await_args_list))
                self.assertIn("正在执行命令",bot.send.await_args_list[0].args[1])
                self.assertIn("完整回答",bot.send.await_args_list[-1].args[1])


class ProgressAPI(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,OPENFISH_MODE="companion"))
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.c=self.enterContext(TestClient(create_app(self.root)))
        self.h={"Authorization":"Bearer "+(self.root/"chat.key").read_text()}
        with store.connect(self.root) as db:
            db.execute("UPDATE settings SET v=? WHERE k='tools'",(json.dumps(["memory_search"]),))

    def test_file_chat_stream_and_task_records_survive_refresh(self):
        draft=msg("memory_search",{"query":"tea"})
        draft["content"]="我已经建好了一个假的文件"
        with patch.object(provider,"mock",side_effect=[draft,{"content":"这是附件的摘要。"}]):
            response=self.c.post("/api/chat/file?live=1",headers=self.h,json={
                "name":"note.md","text":"概括附件。","content":"tea "*5000})
        response.raise_for_status()
        data=[json.loads(e) for e in response.text.splitlines()]
        self.assertEqual(data[-2]["result"]["reply"],"这是附件的摘要。")
        tid=data[-2]["result"]["task_id"]
        history=self.c.get("/api/history",headers=self.h).json()
        self.assertNotIn("假的文件",str(history))
        self.assertEqual([e["role"] for e in history],["user","assistant","tool","assistant"])
        self.assertEqual(history[2]["state"],"ok")
        records=self.c.get("/api/tasks/"+tid+"/progress",headers=self.h).json()
        self.assertIn("tea",records["records"][0]["arguments"])
        self.assertIn("tokens",records["usage"])
        self.assertNotIn("trace",records)
        with self.assertRaises(HTTPException) as error:progress.snapshot(self.root,"somebody",tid)
        self.assertEqual(error.exception.status_code,404)

    def test_unfinished_tasks_stay_in_their_original_place(self):
        tid=taskstore.create(self.root,"personal","earlier task","chat")
        taskstore.stop(self.root,"personal",tid,"stopped","limit")
        core.save_turn(self.root,"personal","later user","later reply")
        hist=progress.history(self.root,"personal","main")
        self.assertEqual(hist[0]["content"],"earlier task")
        self.assertEqual(hist[-1]["content"],"later reply")
        self.assertEqual(sum(e["content"]=="earlier task" for e in hist),1)

    def test_authenticated_task_preview_and_verification_link(self):
        tid=taskstore.create(self.root,"personal","work","chat")
        with store.connect(self.root) as db:
            db.execute("INSERT INTO task_attempt(task,seq,name,status,outcome) VALUES(?,1,'file_write','ok',?)",
                       (tid,'{"saved":true}'))
            for kind,state,body in [("tool_request","proposed",{"path":"demo.txt"}),("tool_result","ok",""),
                                    ("artifact","verified","")]:
                archive.event(db,"personal",kind,body,state=state,task=tid,meta={"call":"x","seq":1})
        record=progress.snapshot(self.root,"personal",tid)["records"][0]
        self.assertIn("demo.txt",record["arguments"])
        self.assertTrue(record["verified"])
