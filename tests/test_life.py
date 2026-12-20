import asyncio, json, os, time, unittest
from unittest.mock import patch, AsyncMock
from fastapi import HTTPException
from openfish import archive, core, life, store, linux_tools, tools
from tests.test_continuity import Fixture


class PersonalTests(Fixture, unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "Linux model tool loop")
    def test_self_tool_through_real_loop(self):
        os.environ["OPENFISH_MODE"] = "linux-agent"
        self.enterContext(patch.dict(tools.SPEC))
        linux_tools.register_all()
        linux_tools.initialize(self.root)
        args = dict(category="lesson", body="我想多听一会再提建议", why="聊起了倾听")
        text = "聊了这么多，你现在对倾听有什么心得？"

        def reply(messages, offered):
            if messages[-1]["role"] == "tool":
                return {"content": "想先听你说完。"}
            self.assertIn("self_reflect", [t["function"]["name"] for t in offered])
            return {
                "content": None,
                "tool_calls": [
                    {
                        "type": "function",
                        "id": "thought1",
                        "function": {
                            "name": "self_reflect",
                            "arguments": json.dumps(args, ensure_ascii=False),
                        },
                    }
                ],
            }

        self.enterContext(patch("openfish.provider.mock", side_effect=reply))
        first = tools.definitions(["self_reflect"])
        first[0]["function"]["parameters"]["properties"].clear()
        self.assertIn(
            "body", tools.definitions(["self_reflect"])[0]["function"]["parameters"]["properties"]
        )
        with self.client() as c:
            r = c.post("/api/chat", json={"text": text})
            self.assertEqual(r.status_code, 200, r.text)
            notes = self.data()["self_notes"]
            self.assertEqual(len(notes), 1, r.json().get("reply", ""))
            self.assertEqual(notes[0]["body"], args["body"])
            self.assertEqual(notes[0]["refs"][0], self.data()["continuity"]["previous_contact"]["id"])
            with store.connect(self.root) as db:
                self.assertEqual(archive.read(db, self.owner, notes[0]["refs"][0])["body"], text)
                self.assertEqual(
                    db.execute("SELECT count(*) FROM experience WHERE kind='tool_execute'").fetchone()[
                        0
                    ],
                    1,
                )
                self.assertEqual(
                    db.execute(
                        "SELECT provenance FROM memories WHERE id=?", (notes[0]["id"],)
                    ).fetchone()[0],
                    "model_inference",
                )

    def test_first_person_revisions_and_deletion(self):
        with store.connect(self.root) as db:
            first = archive.event(db, self.owner, "user", "想去山上看星星")
            other = archive.event(db, "other", "user", "隔离")
            second = archive.event(db, self.owner, "assistant", "月亮也很美")
            a = life.Reflection(body="我想看星空", category="interest", why="一起聊起天文", refs=[first])
            mid = life.save(db, self.owner, a)["memory_id"]
            self.assertTrue(life.save(db, self.owner, a)["unchanged"])
            for refs in ([other], [], [9999]):
                with self.assertRaises(HTTPException):
                    life.save(db, self.owner, a.model_copy(update={"refs": refs}))
            b = a.model_copy(
                update=dict(mid=mid, version=1, body="我对月相更好奇", why="关注了月亮", refs=[second])
            )
            life.save(db, self.owner, b)
            with self.assertRaises(HTTPException):
                life.save(db, self.owner, b)
            self.assertEqual(life.history(db, "other", mid), [])
            self.assertEqual(life.history(db, self.owner, mid)[1]["refs"], [first])
            self.assertFalse(db.execute("SELECT 1 FROM experience WHERE kind='artifact'").fetchone())
        with self.client() as c:
            self.assertEqual(c.get("/api/self").json()["entries"][0]["version"], 2)
            self.assertEqual(len(c.get("/api/self/" + str(mid)).json()), 2)
            self.assertIn("关注了月亮", c.get("/api/export/memories").text)
            self.assertEqual(
                c.post(
                    "/api/memory/" + str(mid) + "/manage", json={"action": "pin", "version": 2}
                ).status_code,
                409,
            )
        self.assertEqual(self.data()["self_notes"][0]["body"], b.body)
        self.assertEqual(self.data()["self_notes"][0]["superseded"]["body"], a.body)
        self.assertFalse(self.data()["core"])
        with store.connect(self.root) as db:
            archive.erase(db, self.owner, first)
        self.assertFalse(self.data()["self_notes"])
        with store.connect(self.root) as db:
            self.assertFalse(db.execute("SELECT 1 FROM life_revision").fetchone())

    def test_goal_refresh_pause_and_resume(self):
        with self.client() as c:

            def say(s):
                return c.post("/api/chat", json={"text": "/self " + s}).json()["reply"]

            self.assertIn("#1", say("goal 一起画月相"))
            uid = self.data()["agent_id"]
            c.post("/api/chat", json={"text": "/new"})
            self.assertIn("已暂停", say("pause 1"))
            self.assertFalse(self.data()["self_notes"])
            self.assertIn("进行中", say("resume 1"))
            self.assertIn("已暂停", say("history 1"))
        store.initialize(self.root)
        self.assertEqual(uid, self.data()["agent_id"])
        self.assertEqual(self.data()["self_notes"][0]["body"], "一起画月相")
        life.command(self.root, self.owner, "close 1")
        self.assertFalse(self.data()["self_notes"])

    @unittest.skipUnless(os.name == "posix", "Linux heartbeat")
    def test_quiet_budget_idle_and_readonly_reflection(self):
        os.environ["OPENFISH_MODE"] = "linux-agent"
        self.enterContext(patch.dict(tools.SPEC))
        linux_tools.register_all()
        linux_tools.initialize(self.root)
        self.assertIn("self_reflect", tools.SPEC)

        def setcfg(**options):
            with store.connect(self.root) as db:
                for k, v in options.items():
                    db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, json.dumps(v)))

        t = time.time() + 3700
        setcfg(quiet_start=0, quiet_end=0)
        self.assertIsNone(life.claim(self.root, t))
        self.assertIn("开启", life.command(self.root, self.owner, "auto on"))
        self.assertIsNone(life.claim(self.root, t))
        for i in range(6):
            core.save_turn(self.root, self.owner, "打算观星" + str(i), "带上望远镜")
        self.assertIsNone(life.claim(self.root, time.time()))
        setcfg(quiet_start=0, quiet_end=24)
        self.assertIsNone(life.claim(self.root, t))
        policy = store.setting(self.root, "agent")
        setcfg(quiet_end=0, agent=dict(policy, autonomous_daily_runs=0))
        self.assertIsNone(life.claim(self.root, t))
        setcfg(agent=policy)
        w = life.claim(self.root, t)
        self.assertIsNotNone(w)
        self.assertIsNone(life.claim(self.root, t))
        ref = w[2][0]["id"]
        raw = dict(category="opinion", body="我更喜欢月食", why="月相引起兴趣", refs=[ref])
        with patch(
            "openfish.provider.completion", new=AsyncMock(return_value=dict(content=json.dumps(raw)))
        ) as complete:
            asyncio.run(life.review(self.root, self.registry, w))
            complete.assert_awaited_once()
            self.assertEqual(len(complete.call_args.args), 4)
            self.assertNotIn("tools", complete.call_args.kwargs)
        self.assertEqual(self.data()["self_notes"][0]["refs"], [ref])
        self.assertIsNone(life.claim(self.root, t + 86400))
        for i in range(6):
            core.save_turn(self.root, self.owner, "夜游" + str(i), "好")
        w = life.claim(self.root, t + 86400)
        with self.assertRaises(HTTPException):
            life.finish(self.root, w, life.Reflection(**raw), "saved")
        life.command(self.root, self.owner, "auto off")
        life.finish(
            self.root, w, life.Reflection(**dict(raw, body="不应写入", refs=[w[2][0]["id"]])), "saved"
        )
        self.assertEqual(len(self.data()["self_notes"]), 1)
