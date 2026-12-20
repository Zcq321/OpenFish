"""Desktop agent integration with a synthetic native device and deterministic model."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openfish import desktop, provider
from openfish.app import create_app
from openfish.store import connect
from .test_agent import batch, call


class LocalAgentTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        origin = "http://127.0.0.1:8758"
        app = create_app(self.root, desktop_mode="mock")
        self.bridge = app.state.local_agent
        self.c = self.enterContext(TestClient(app, base_url=origin, client=("127.0.0.1", 3422)))
        self.c.headers.update({"Authorization": "Bearer " + (self.root / "chat.key").read_text(),
                               "Origin": origin})
        with connect(self.root) as db:
            db.execute("UPDATE settings SET v=? WHERE k='tools'",
                       (json.dumps(["memory_add", "memory_search", "task_step"]),))
        self.thread = "b"*32
        self.choice = self.c.get("/api/agent/models").json()[0]

    def send(self):
        r = self.c.post("/api/agent", json=dict(text="请帮忙", thread=self.thread,
                        model=self.choice["name"], selection=self.choice["selection"]))
        r.raise_for_status()
        self.path = "/api/agent/" + r.json()["id"]

    def wait(self, state):
        for _ in range(150):
            row = self.c.get(self.path).json()
            if row.get("status") == state or state in row:
                return row
            time.sleep(.02)
        self.fail(row)

    def test_tool_feedback_approval_resume_and_history(self):
        turns = [
            batch(call("a", "memory_add", {"text":"松果"})),
            batch(call("b", "memory_search", {"query":"松果"})),
            {"content":"已查到记录"},
        ]
        def model(messages, tools):
            if len(turns)==1:
                self.assertEqual(messages[-1]["tool_call_id"], "b")
                self.assertIn("松果", messages[-1]["content"])
            return turns.pop(0)
        with patch.object(provider,"mock",model):
            self.send()
            p = self.wait("waiting")
            self.assertIn("松果",p["review"])
            self.assertEqual(self.c.get("/api/memory").json(),[])
            self.c.post("/api/confirm/"+p["proposal"]).raise_for_status()
            row = self.wait("completed")
            self.assertEqual(row["rounds"],3)
            self.assertEqual(row["tools"],["memory_add","memory_search"])
            self.assertEqual(self.c.get("/api/history").json(),[])
            self.assertEqual(self.c.get("/api/history?thread="+self.thread).json()[-1]["body"],"已查到记录")
            self.assertEqual(self.c.post("/api/confirm/"+p["proposal"]).status_code,404)

    def test_desktop_review_no_replay_and_result_returned(self):
        self.bridge.mode = "windows"
        starts = []
        modes = []
        async def begin(goal, owner, parent, *, client_mode):
            modes.append(client_mode)
            starts.append(goal)
            class Session:
                ended=False
                state="select"
                result=""
                done=0
                def stop(self):
                    self.ended=True
            s=Session()
            async def complete():
                s.ended=True
                s.state="completed"
                s.done=2
            return s,asyncio.create_task(complete())
        self.bridge.begin=begin
        def model(messages, offered):
            self.assertIn("desktop_action",[t["function"]["name"] for t in offered])
            if messages[-1]["role"]=="tool":
                self.assertEqual(json.loads(messages[-1]["content"])["steps"],2)
                return {"content":"写好了"}
            return batch(call("d","desktop_action",{"target":"pad","action":"fill","text":"蓝色"}))
        with patch.object(provider,"mock",model):
            self.send()
            plan=self.wait("desktop")["desktop"]
            self.assertEqual(starts,[])
            url=self.path+"/prepare/"+plan["nonce"]
            self.assertEqual(self.c.post(url+"x").status_code,409)
            self.c.post(url).raise_for_status()
            self.assertEqual(self.wait("completed")["reply"],"写好了")
            self.assertEqual(self.c.post(url).status_code,409)
            self.assertEqual([g.text for g in starts],["蓝色"])
            self.send()
            self.wait("desktop")
            self.c.post(self.path.replace("agent","tasks")+"/cancel").raise_for_status()
            self.wait("cancelled")
            self.assertEqual(len(starts),1)
            self.c.app.state.client_key=b"client-test"
            self.c.headers["X-OpenFish-Client"]="client-test"
            self.send()
            plan=self.wait("desktop")["desktop"]
            self.c.post(self.path+"/prepare/"+plan["nonce"]).raise_for_status()
            self.wait("completed")
            self.assertEqual(modes,[False,True])

    def test_client_routine_write_and_private_data(self):
        from openfish.local_agent import routine_write
        self.assertFalse(routine_write("请记住，密码是abc", "memory_add", {"text":"abc"}))
        self.assertFalse(routine_write("请记住，蓝色", "memory_edit", {"text":"蓝色"}))
        self.assertFalse(routine_write("请记住，蓝色", "memory_add", {"text":"其他"}))
        self.assertTrue(routine_write("请明天提醒我带水", "remind", {"text":"带水","due":int(time.time())+600}))
        self.c.app.state.client_key=b"client-test"
        self.c.headers["X-OpenFish-Client"]="client-test"
        def post(text):
            return self.c.post("/api/agent",json=dict(text=text,thread=self.thread,
                model=self.choice["name"],selection=self.choice["selection"]))
        self.assertEqual(post("记住"+(self.root/"chat.key").read_text().strip()).status_code,422)
        with patch.object(provider, "mock", side_effect=[
            batch(call("c","memory_add",{"text":"我喜欢蓝色"})), {"content":"记下了"}]):
            self.path="/api/agent/"+post("请记住，我喜欢蓝色").json()["id"]
            self.assertEqual(self.wait("completed")["rounds"],2)
            self.assertEqual(len(self.c.get("/api/memory").json()),1)

    def test_computer_consent_bound_to_native_client_and_nonce(self):
        from openfish import computer
        self.bridge.mode="windows"
        self.c.app.state.client_key=b"local"
        with patch.object(computer,"frame",return_value="fake-image"), patch.object(provider,"mock",side_effect=[
            batch(call("d","computer_screen",{"question":"观察"})), {"content":"观察结束"}]):
            self.c.headers["X-OpenFish-Client"]="local"
            result=self.c.post("/api/agent",json=dict(text="请看屏幕",thread=self.thread,
                               model=self.choice["name"],selection=self.choice["selection"]))
            self.path="/api/agent/"+result.json()["id"]
            plan=self.wait("desktop")["desktop"]
            self.assertTrue(plan["sensitive"])
            self.assertEqual(plan["preview"],"fake-image")
            url=self.path+"/approve/"+plan["nonce"]
            self.assertEqual(self.c.post(self.path+"/prepare/"+plan["nonce"]).status_code,403)
            del self.c.headers["X-OpenFish-Client"]
            self.assertNotIn("desktop",self.c.get(self.path).json())
            self.assertEqual(self.c.post(url).status_code,403)
            self.c.headers["X-OpenFish-Client"]="local"
            self.c.post(url).raise_for_status()
            self.assertEqual(self.wait("completed")["rounds"],2)
            self.assertEqual(self.c.post(url).status_code,409)

    def test_only_native_has_files_and_cancel_does_not_launch(self):
        from openfish import computer
        self.bridge.mode="windows"
        self.c.app.state.client_key=b"local"
        def plain(messages, offered):
            self.assertNotIn("computer_files",[tool["function"]["name"] for tool in offered])
            return {"content":"ok"}
        with patch.object(provider,"mock",plain):
            self.send()
            self.wait("completed")
        exe=self.root/"dummy.exe"
        exe.write_text("fixture")
        with patch.object(computer,"apps",return_value={"计算器":exe}), patch.object(computer,"launch") as launch, patch.object(provider,"mock",return_value=batch(call("e","computer_apps",{"action":"open","name":"计算器"}))):
            self.c.headers["X-OpenFish-Client"]="local"
            self.send()
            self.assertTrue(self.wait("desktop")["desktop"]["sensitive"])
            self.c.post(self.path.replace("agent","tasks")+"/cancel").raise_for_status()
            self.wait("cancelled")
            launch.assert_not_called()

    def test_selected_profile_and_invalid_ticket(self):
        alt = provider.profiles()["mock"].model_copy(update={"model":"other", "functions":False})
        self.bridge.registry["other"]=alt
        self.choice=next(x for x in self.c.get("/api/agent/models").json() if x["name"]=="other")
        self.assertFalse(self.choice["functions"])
        self.assertNotIn("key",self.choice)
        with patch.object(provider,"connection",side_effect=ValueError("unavailable")):
            self.send()
            self.assertEqual(self.wait("stopped")["reason"],"No provider completed the request")
        self.bridge.registry["other"]=alt.model_copy()
        r=self.c.post("/api/agent",json=dict(text="你好",thread="main",model="other",selection=self.choice["selection"]))
        self.assertEqual(r.status_code,409)

