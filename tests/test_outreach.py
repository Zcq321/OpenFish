"""Personal, optional check-ins. Uses no bot credentials, no live network."""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from openfish import archive, core, jobs, life, outreach, provider, qq, store
from openfish.app import create_app

USER="personal"


class Fixture:
    def setUp(self):
        self.enterContext(patch.dict(os.environ,OPENFISH_MODE="companion"))
        self.enterContext(patch.object(outreach,"os", SimpleNamespace(getenv=lambda name:"linux-agent" if name=="OPENFISH_MODE" else None)))
        self.root=store.initialize(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.now=int(time.time()) if isinstance(self,unittest.IsolatedAsyncioTestCase) else 1797595200
        self.pref=outreach.Preferences(enabled=True,interval_minutes=15,idle_minutes=15,
                                          cooldown_minutes=60,quiet_start=0,quiet_end=0)
        with store.connect(self.root) as db:
            db.execute("UPDATE settings SET v='0' WHERE k IN ('quiet_start','quiet_end')")
            db.execute("CREATE TABLE IF NOT EXISTS agent_schedule(owner TEXT, day TEXT, runs_today INT)")
            db.execute("INSERT OR REPLACE INTO settings VALUES('timezone','\"UTC\"')")
        self.save()

    def save(self,pref=None,owner=USER):
        outreach.save_preferences(self.root,owner,pref or self.pref,self.now-905)

    def say(self,txt="等下要去演讲，有点紧张。晚点可以来问问我。",age=1800,owner=USER):
        with store.connect(self.root) as db:
            core.write_turn(db,owner,txt,"慢慢来就好。")
            db.execute("UPDATE experience SET at=? WHERE id IN (SELECT id FROM experience WHERE owner=? ORDER BY id DESC LIMIT 2)",
                       (self.now-age,owner))
            return outreach.latest(db,owner)["id"]

    def take(self):
        return outreach.claim(self.root,self.now)

    def finish(self,work,**change):
        data={"send":True,"text":"演讲还顺利吗？","ref":work.topic}
        return outreach.finish(self.root,work,outreach.Decision(**(data|change)),now=self.now)

    def row(self):
        with store.connect(self.root) as db:
            return dict(db.execute("SELECT * FROM checkin WHERE owner=?",(USER,)).fetchone())

    def inbox(self):
        with store.connect(self.root) as db:
            return [dict(x) for x in db.execute("SELECT * FROM notices WHERE owner=?",(USER,))]


class Checkin(Fixture,unittest.TestCase):
    def test_offbydefault_no_topic_no_charge_and_skip_is_durable(self):
        self.assertFalse(outreach.preferences(self.root,"another").enabled)
        self.assertIsNone(self.take())
        self.assertEqual(self.row()["checks"],0)
        self.say()
        self.now+=901
        w=self.take()
        self.assertIsNotNone(w)
        self.assertIsNone(self.take())
        self.assertEqual(self.finish(w,send=False,text=""),"skipped")
        store.initialize(self.root)
        self.now+=901
        self.assertIsNone(self.take())
        self.assertEqual(self.row()["status"],"unchanged")
        self.assertEqual(self.row()["checks"],1)
        self.assertFalse(self.inbox())

    def test_one_deferred_revisit_never_spins(self):
        self.say()
        work=self.take()
        self.assertEqual(self.finish(work,send=False,text="",revisit_minutes=40),"deferred")
        self.now+=1600
        self.assertIsNone(self.take())
        self.now+=801
        later=self.take()
        self.assertEqual(later.topic,work.topic)
        self.assertEqual(self.finish(later,send=False,text="",revisit_minutes=30),"skipped")
        self.now+=3600
        self.assertIsNone(self.take())

    def test_skips_quiet_active_recent_private_and_explicit_dnd(self):
        self.assertTrue(outreach.within(23,22,8))
        self.assertTrue(outreach.within(7,22,8))
        self.assertFalse(outreach.within(8,22,8))
        self.assertFalse(outreach.within(9,9,9))
        for text,age,expected in [
            ("要去开会",100,"recent"), ("别打扰我",1800,"do_not_disturb"),
            ("我的密码是 example",1800,"no_topic"), ("昨天出发了",300000,"no_topic")]:
            self.say(text,age)
            self.assertIsNone(self.take())
            self.assertEqual(self.row()["status"],expected)
            self.now+=901
        self.say()
        hour=time.gmtime(self.now).tm_hour
        self.save(self.pref.model_copy(update={"quiet_start":hour,"quiet_end":(hour+1)%24}))
        self.assertIsNone(self.take())
        self.assertEqual(self.row()["status"],"quiet")
        self.assertEqual(self.row()["checks"],0)

    def test_revocation_new_chat_erasure_and_midnight_preempt_sending(self):
        self.say()
        work=self.take()
        self.save(self.pref.model_copy(update={"enabled":False}))
        self.assertEqual(self.finish(work),"cancelled")
        self.save()
        work=self.take()
        self.say("回来了。",age=0)
        self.assertEqual(self.finish(work),"recent")
        self.now+=1100
        work=self.take()
        with store.connect(self.root) as db:
            archive.erase(db,USER,work.topic)
        self.assertEqual(self.finish(work),"cancelled")
        self.assertFalse(self.inbox())

    def test_feedback_limits_and_already_sent_are_idempotent(self):
        self.say()
        work=self.take()
        self.assertEqual(self.finish(work),"created")
        self.assertEqual(self.finish(work),"cancelled")
        self.assertEqual(len(self.inbox()),1)
        self.assertEqual(self.inbox()[0]["push_state"],"web")
        self.say("新的演讲准备中")
        self.now+=1000
        self.assertIsNone(self.take())
        self.assertEqual(self.row()["status"],"cooldown")
        self.now+=2700
        self.assertEqual(self.finish(self.take()),"duplicate")
        self.assertEqual(len(self.inbox()),1)
        self.save(self.pref.model_copy(update={"daily_limit":1}))
        if self.row()["day"]==time.strftime("%Y-%m-%d",time.gmtime(self.now)):
            self.assertIsNone(self.take())
            self.assertEqual(self.row()["status"],"daily")
        with store.connect(self.root) as db:
            archive.erase(db,USER,work.topic)
        self.assertFalse(self.inbox())

    def test_policy_change_and_budget_shared_with_schedules(self):
        self.say()
        with store.connect(self.root) as db:
            day=outreach.local_time(store.settings(db),self.now).date().isoformat()
            db.execute("INSERT INTO agent_schedule(owner,day,runs_today) VALUES(?,?,4)",(USER,day))
            self.assertEqual(life.used(db,USER,day),4)
        self.assertIsNone(self.take())
        self.assertEqual(self.row()["status"],"budget")
        self.assertEqual(self.row()["checks"],0)

    def test_decision_must_be_grounded_and_not_sensitive(self):
        self.say()
        w=self.take()
        for text in ["密码在这里","https://example.com","已经设置提醒","测试通过了","/status","已发给你了",""]:
            self.assertFalse(outreach.safe_message(w,outreach.Decision(send=True,ref=w.topic,text=text)),text)
        self.assertEqual(self.finish(w,ref=w.topic+100),"invalid")
        self.assertFalse(self.inbox())

    def test_view_owner_bound_and_storage_after_restart(self):
        self.say("有个新想法。")
        self.say("另一个人的内容",owner="other")
        w=self.take()
        self.assertNotIn("另一个人的内容",str(outreach.prompt(self.root,w)))
        self.assertEqual(self.finish(w),"created")
        revised=self.pref.model_copy(update={"progress_seconds":90})
        self.save(revised)
        store.initialize(self.root)
        self.assertEqual(outreach.preferences(self.root,USER),revised)
        self.assertEqual(len(self.inbox()),1)
        self.assertEqual(self.row()["status"],"created")

    def test_user_forms_are_authenticated_and_validate_strictly(self):
        with TestClient(create_app(self.root)) as client:
            h={"Authorization":"Bearer "+(self.root/"chat.key").read_text()}
            a={"Authorization":"Bearer "+(self.root/"admin.key").read_text()}
            self.assertIn(client.get("/api/outreach").status_code,[401,403])
            self.assertIn(client.put("/api/outreach",headers=a,json={}).status_code,[401,403])
            current=client.get("/api/outreach",headers=h).json()
            self.assertEqual(current["settings"],self.pref.model_dump())
            for data in (dict(progress_seconds=1),dict(daily_limit=30),dict(enabled="yes"),
                         dict(preferences="password = secret"),dict(interval_minutes=2)):
                self.assertEqual(client.put("/api/outreach",headers=h,json=data).status_code,422)
            self.say()
            self.finish(self.take())
            self.assertTrue(client.get("/api/inbox/latest",headers=h).json()["unread"])
            self.assertFalse(client.post("/api/inbox/seen?notice=wrong",headers=h).json()["seen"])
            self.assertTrue(client.post("/api/inbox/seen",params={"notice":self.row()["notice"]},headers=h).json()["seen"])
            self.assertFalse(client.get("/api/inbox/latest",headers=h).json()["unread"])


class Decisions(Fixture,unittest.IsolatedAsyncioTestCase):
    async def test_judge_only_one_short_tool_free_call(self):
        self.say()
        work=self.take()
        result={"content":json.dumps({"send":True,"ref":work.topic,"text":"今天演讲顺利吗？"})}
        with patch.object(provider,"completion",AsyncMock(return_value=result)) as send:
            self.assertEqual(await outreach.judge(self.root,provider.profiles(),work),"created")
            send.assert_awaited_once()
            self.assertEqual(len(send.await_args.args),4)
            self.assertEqual(send.await_args.kwargs["output_cap"],512)
            self.assertEqual(send.await_args.kwargs["continuation"],2)
        self.assertEqual(self.inbox()[0]["push_state"],"web")

    async def test_truncated_or_malformed_or_tool_responses_do_nothing(self):
        self.say()
        registry=provider.profiles()
        for msg in ({"content":'{"send":true'},{"content":'{"send":false}',"finish_reason":"length"},
                    {"content":"yes","tool_calls":[{"name":"qq_send"}]}):
            with patch.object(provider,"completion",AsyncMock(return_value=msg)):
                self.assertEqual(await outreach.judge(self.root,registry,self.take()),"failed")
            self.now+=901
        self.assertFalse(self.inbox())

    async def test_scheduler_skips_empty_topic_and_survives_other_maintenance_errors(self):
        app=SimpleNamespace(state=SimpleNamespace(background=set()))
        with patch.dict(os.environ,OPENFISH_MODE="linux-agent"),patch.object(jobs,"tick",side_effect=OSError), \
             patch.object(jobs,"run_schedules",AsyncMock(side_effect=ValueError)), \
             patch.object(life,"heartbeat",AsyncMock(side_effect=ValueError)), \
             patch.object(provider,"completion",AsyncMock()) as model:
            await jobs.maintenance(self.root,{},app)
            self.assertEqual(self.row()["status"],"no_topic")
            model.assert_not_called()
            self.assertFalse(app.state.background)

    async def test_official_qq_and_web_share_one_notice_with_confirmation(self):
        from openfish import qq_official
        qq_official.initialize(self.root)
        code=qq_official.issue_pairing(self.root,"100")
        self.assertTrue(qq_official.redeem_pairing(self.root,"100","fixture",code["code"]))
        bot=SimpleNamespace(appid="100",ready=True,send=AsyncMock(return_value={"sent":True,"message_id":"receipt"}))
        self.save(self.pref.model_copy(update={"delivery":"qq"}))
        self.say()
        self.assertEqual(self.finish(self.take()),"created")
        with patch.dict(qq_official.CLIENTS,{self.root:bot}):
            self.assertTrue(outreach.view(self.root,USER)["state"]["qq_ready"])
            await asyncio.gather(jobs.push_pending(self.root,self.now),jobs.push_pending(self.root,self.now))
            await jobs.push_pending(self.root,self.now)
            bot.send.assert_awaited_once()
            self.assertEqual(bot.send.await_args.args,("fixture","演讲还顺利吗？"))
        self.assertEqual(len(self.inbox()),1)
        self.assertEqual(self.inbox()[0]["push_state"],"sent")

    async def test_qq_claim_recheck_at_most_once_even_on_ambiguous_network(self):
        self.save(self.pref.model_copy(update={"delivery":"qq"}))
        self.say()
        self.finish(self.take())
        self.assertEqual(self.inbox()[0]["push_state"],"pending")
        with patch.dict(os.environ,OPENFISH_ONEBOT_API="http://127.0.0.1:1"),patch.object(qq,"bound_user",return_value="fixture"),patch.object(qq,"send_private",AsyncMock(side_effect=TimeoutError)) as send:
            await asyncio.gather(jobs.push_pending(self.root,self.now),jobs.push_pending(self.root,self.now))
            await jobs.push_pending(self.root,self.now)
            send.assert_awaited_once()
        self.assertEqual(self.inbox()[0]["push_state"],"uncertain")

    async def test_conversation_before_push_downgrades_to_web(self):
        self.save(self.pref.model_copy(update={"delivery":"qq"}))
        self.say()
        self.finish(self.take())
        self.say("刚才说完了。",0)
        with patch.dict(os.environ,OPENFISH_ONEBOT_API="http://127.0.0.1:1"),patch.object(qq,"bound_user",return_value="fixture"),patch.object(qq,"send_private",AsyncMock()) as send:
            await jobs.push_pending(self.root,self.now)
            send.assert_not_called()
        self.assertEqual(self.inbox()[0]["push_state"],"web")
