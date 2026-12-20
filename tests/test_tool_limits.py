"""Configurable limits are checked at the provider boundary and again before execution."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
from pydantic import ValidationError

from openfish import active, engine, linux_tools, provider, store, taskstore, tools
from openfish.app import create_app

BASE=dict(url="https://model.example.invalid/v1",model="test",tasks=["chat"],
          input_limit=1000000,output_limit=16384,input_rate=0,output_rate=0,fixed_cap=0,functions=True)


def call(i,body):
    return {"type":"function","id":"c"+str(i),"function":{"name":"memory_search","arguments":body}}


def request(*args):
    return {"role":"assistant","content":None,"tool_calls":[call(i,x) for i,x in enumerate(args)]}


class Limits(unittest.TestCase):
    def test_default_caps_and_large_chars(self):
        cfg=taskstore.Policy().model_dump()
        self.assertEqual(cfg["tool_result_kib"],128)
        self.assertEqual(engine.result_budget(950000),128*1024)
        self.assertGreater(engine.result_budget(0),6500)
        self.assertEqual(engine.result_budget(950000,256),256*1024)
        for value in (7,257):
            with self.assertRaises(ValidationError):taskstore.Policy(tool_input_kib=value)
            with self.assertRaises(ValidationError):taskstore.Policy(tool_result_kib=value)
        self.assertEqual(linux_tools.ReadArgs(limit=65536).limit,65536)
        self.assertEqual(len(linux_tools.ShellArgs(command="a"*32000).command),32000)
        self.assertEqual(len(linux_tools.WriteArgs(content="中"*96000).content),96000)
        data=json.dumps({"content":"中"*40000},ensure_ascii=False)
        self.assertFalse(engine.batch_issue(request(data),cfg))
        self.assertEqual(engine.batch_issue(request(data,data,data,data,data),cfg),"oversize")
        data=json.dumps({"content":"中"*45000},ensure_ascii=False)
        self.assertEqual(engine.batch_issue(request(data),cfg),"oversize")
        self.assertFalse(engine.batch_issue(request(data),{"tool_input_kib":256}))
        enormous=request("x"*262145)
        self.assertTrue(provider.check_message(enormous,tools.definitions(["memory_search"]),repair=True)["truncated_tool"])

    def test_incomplete_json_blocks_the_whole_batch(self):
        for raw in ('{"q":"hello','{"a":','{"b":tru','{"p":"\\u1','{"z":123','{"a":[','{"abc":"x",'):
            self.assertEqual(engine.batch_issue(request("{}",raw),{}),"split",raw)
        self.assertFalse(engine.batch_issue(request('{"x":"value"}'),{}))

    def test_bounded_json_survives_escape_heavy_output(self):
        for limit in (1024, 6500, 8192, 65536, 131072):
            for value in ({"content":"脑"*99000,"sources":[{"url":"https://example.org/a"}]},
                          {"many":{"x"+str(i):"中文\0\\\""*20 for i in range(700)},"error":"failure\0"*300},
                          {"hits":[{"content":"\x07"*2000} for _ in range(100)]}):
                payload=engine.tool_message("k",value,limit)["content"]
                self.assertLessEqual(len(payload.encode()),limit)
                parsed=json.loads(payload)
                self.assertIn("_truncated",parsed)
                if "error" in value:self.assertIn("error",parsed)
                if "sources" in value:self.assertEqual(parsed["sources"],value["sources"])
        large="茶"*32000
        self.assertEqual(json.loads(engine.tool_message("r",{"content":large},131072)["content"])["content"],large)

    def test_wire_copy_of_parallel_calls_preserves_failures_and_original_trace(self):
        wire=[{"role":"user","content":"original question"},request('{"content":"'+"a"*50000+'"}',"{}"),
              engine.tool_message("c0",{"content":"x"*20000},65536),
              engine.tool_message("c1",{"content":"z"*21000,"error":"failed"},65536)]
        compact=active.shrink_exchange(wire,12000)
        self.assertEqual(compact[0],wire[0])
        self.assertEqual([r["tool_call_id"] for r in compact[2:]],["c0","c1"])
        self.assertIn("failed",compact[3]["content"])
        self.assertLess(len(json.dumps(compact)),8000)
        self.assertIn("_history_excerpt",compact[1]["tool_calls"][0]["function"]["arguments"])
        self.assertNotIn("_history_excerpt",str(wire))
        self.assertGreater(len(wire[2]["content"]),19999)

    def test_overlap_no_loss(self):
        self.assertEqual(provider.join_continuation("返回的前缀"+"abcdefghij","abcdefghij后面的文字"),
                         "返回的前缀abcdefghij后面的文字")
        self.assertEqual(provider.join_continuation("abcd","abcdef"),"abcdef")
        self.assertEqual(provider.join_continuation("","一句话"),"一句话")


class Settings(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file=self.root/"profiles.json"
        self.file.write_text(json.dumps({"example":BASE}))
        self.enterContext(patch.dict(os.environ,OPENFISH_MODE="companion",OPENFISH_PROFILES=str(self.file)))
        store.initialize(self.root)
        self.chat={"Authorization":"Bearer "+(self.root/"chat.key").read_text()}
        self.admin={"Authorization":"Bearer "+(self.root/"admin.key").read_text()}

    def test_override_persist_and_invalidate_on_destination_change(self):
        body={"model":"test","tokens":32768,"name":"example"}
        def view(client):
            return client.get("/api/admin",headers=self.admin).json()["profiles"]["example"]
        with TestClient(create_app(self.root)) as c:
            self.assertEqual(view(c)["output_limit"],16384)
            self.assertIn(c.put("/api/admin/output",json=body,headers=self.chat).status_code,(401,403))
            self.assertEqual(c.put("/api/admin/output",json=body|{"tokens":65537},headers=self.admin).status_code,422)
            self.assertEqual(c.put("/api/admin/output",json=body|{"model":"other"},headers=self.admin).status_code,409)
            c.put("/api/admin/output",json=body,headers=self.admin).raise_for_status()
            self.assertEqual(view(c)["output_limit"],32768)
            self.assertEqual(view(c)["configured_output"],16384)
            cfg=c.get("/api/admin",headers=self.admin).json()["settings"]
            cfg["agent"].update(tool_input_kib=160,tool_result_kib=96,seconds=300)
            c.put("/api/admin/settings",headers=self.admin,json=cfg).raise_for_status()
        self.assertEqual(json.loads(self.file.read_text())["example"]["output_limit"],16384)
        with TestClient(create_app(self.root)) as c:
            self.assertEqual(view(c)["output_limit"],32768)
            self.assertEqual(c.get("/api/admin",headers=self.admin).json()["settings"]["agent"],cfg["agent"])
        self.file.write_text(json.dumps({"example":BASE|{"url":"https://next.invalid/v1"}}))
        with TestClient(create_app(self.root)) as c:
            self.assertEqual(view(c)["output_limit"],16384)
            c.put("/api/admin/output",json=body,headers=self.admin).raise_for_status()
            c.put("/api/admin/output",json=body|{"tokens":0},headers=self.admin).raise_for_status()
            self.assertEqual(view(c)["output_limit"],16384)

    def test_oversize_sibling_never_runs(self):
        with TestClient(create_app(self.root)) as c:
            cfg=c.get("/api/admin",headers=self.admin).json()["settings"]
            cfg["agent"]["tool_input_kib"]=8
            cfg["tools"]=["memory_search"]
            c.put("/api/admin/settings",headers=self.admin,json=cfg).raise_for_status()
            messages=[request('{"query":"bad"}',json.dumps({"query":"a"*10000})),
                      request('{"query":"right"}'),{"content":"done"}]
            with patch.object(provider,"mock",lambda *_:messages.pop(0)):
                result=c.post("/api/chat",headers=self.chat,json={"text":"做一次检查"}).json()
            self.assertEqual(result.get("reply"),"done")
            task=c.get("/api/tasks/"+result["task_id"]+"/progress",headers=self.chat).json()
            self.assertEqual(len(task["records"]),1)
            self.assertIn("right",task["records"][0]["arguments"])
            self.assertNotIn("bad",str(task))


class Continuation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,OPENFISH_MODE="companion"))
        self.root=store.initialize(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.registry={"qa":provider.Profile(**BASE)}
        self.sent=[]
        self.answers=[]
        with store.connect(self.root) as db:
            db.execute("UPDATE settings SET v=? WHERE k='routes'",(json.dumps({"chat":["qa"]}),))
        def fake(req):
            self.sent.append(json.loads(req.content))
            msg,reason=self.answers.pop(0)
            return httpx.Response(200,json={"choices":[{"message":msg,"finish_reason":reason}],
                                  "usage":{"prompt_tokens":50,"completion_tokens":10}})
        self.enterContext(patch.object(provider,"connection",lambda *_: httpx.AsyncClient(transport=httpx.MockTransport(fake))))

    async def run_model(self,**kwargs):
        return await provider.completion(self.root,self.registry,"chat",[{"role":"user","content":"继续写"}],
                                        tools.definitions(["memory_search"]),repair=True,**kwargs)

    async def test_continue_text_and_keep_budget(self):
        self.answers=[({"content":"前半段"+"长"*18000},"length"),({"content":"后半段","tool_calls":None},"stop")]
        result=await self.run_model()
        self.assertEqual(result["content"],"前半段"+"长"*18000+"后半段")
        self.assertEqual(len(self.sent),2)
        self.assertEqual(self.sent[-1]["max_tokens"],16384)

    async def test_never_join_incomplete_calls(self):
        self.answers=[(request('{"query":"not-executed"}'),"length"),(request('{"query":"actual"}'),"tool_calls")]
        result=await self.run_model()
        self.assertIn("actual",str(result))
        self.assertNotIn("not-executed",str(result))
        self.assertNotIn("not-executed",str(self.sent[1]))

    async def test_hard_stop_and_short_decision(self):
        self.answers=[(request('{"query":"x"}'),"length")]*3
        result=await self.run_model()
        self.assertTrue(result["truncated_tool"])
        self.assertNotIn("tool_calls",result)
        self.assertEqual(len(self.sent),3)
        self.answers=[({"content":'{"send":false}'},"length")]
        result=await self.run_model(continuation=2,output_cap=512)
        self.assertEqual(result["finish_reason"],"length")
        self.assertEqual(self.sent[-1]["max_tokens"],512)
