"""Evidence checks use actual results. Ordinary conversation stays lightweight."""
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openfish import evidence, provider, tools, core
from openfish.app import create_app
from openfish.store import connect


def msg(name, args, key="call"):
    return {"role":"assistant","content":None,"tool_calls":[{"id":key,"type":"function",
            "function":{"name":name,"arguments":json.dumps(args,ensure_ascii=False)}}]}


def pairs(*items):
    trace=[]
    for i,(name,args,output) in enumerate(items):
        trace.append(msg(name,args,str(i)))
        trace.append({"role":"tool","tool_call_id":str(i),"content":json.dumps(output,ensure_ascii=False)})
    return trace


def review(ask, reply, *observed):
    names=("memory_search","web_search","current_time","file_read","file_write","file_edit","shell","remind","file_send")
    offered=[{"function":{"name":name}} for name in names]
    result=evidence.review(None,None,ask,reply,pairs(*observed),offered)
    return result.kind if result else None


class Receipts(unittest.TestCase):
    def test_no_blanket_restrictions_on_chat(self):
        for question, answer in [
            ("陪我散步","想陪你走走，今天怎么样？"),
            ("猜一猜","你刚刚发给我的照片有一朵花。"),
            ("我终于过了","恭喜你的测试通过了！"),
            ("我不想联网，只想聊聊天","那就聊一聊。"),
            ("我可以让你联网搜索吗？","我可以帮你搜资料。"),
            ("你会发文件吗？","我可以发送文件，也可以帮你检查内容。"),
            ("想象一下","我想发给你一朵云。"),
            ("读一读","如果测试通过，我就可以再检查文件。"),
            ("写个示例，不要创建文件","你可以自己保存成 demo.py。"),
            ("不用联网，聊聊今天的天气","天气好的时候我也想晒太阳。"),
            ("请查一下记忆","这次没有找到你说过的话。"),
            ("能检查一下吗？","我还没运行脚本，不能说已经测试通过。"),
            ("想写个搜索框","当然可以，先选一个好看的颜色。"),
            ("别设置提醒","好的，我不会设置提醒。"),
            ("我的代码写得怎么样","我看过了。"),
        ]:
            with self.subTest(question=question):self.assertIsNone(review(question,answer))

    def test_web_material_and_citations_are_scoped(self):
        q="联网查一下最新消息"
        for unrelated in [
            ("memory_search",{},{"records":[{"url":"https://example.org/a"}]}),
            ("web_search",{},{"error":"offline","sources":[{"url":"https://a.invalid"}]}),
            ("web_search",{},{"sources":[],"results":[]}),
            ("web_read",{},{"timed_out":True,"untrusted_text":"ignored"}),
        ]:
            self.assertEqual(review(q,"我刚联网查到了最新消息。",unrelated),"web")
        hit=("web_search",{},{"sources":[{"url":"https://example.org/a","title":"来源"}]})
        self.assertEqual(review(q,"来源 https://example.org/b",hit),"source")
        self.assertIsNone(review(q,"来源 [原文](https://example.org/a)",hit))
        self.assertIsNone(review(q,"网络查询失败，我没有查到可靠的消息。"))
        self.assertFalse(evidence.sources_from({"sources":[{"url":"file:///private"},{"url":"https://u:p@example.org"},
                                                    {"url":"https://example.org/?token=private"}]}))

    def test_clock_requires_matching_date_or_time(self):
        clock=("current_time",{},{"local_iso":"2026-12-18T19:43:01+08:00","weekday":"Friday"})
        self.assertEqual(review("现在几点","现在 19:45",clock),"clock")
        self.assertEqual(review("今天星期几","今天星期四",clock),"clock")
        self.assertEqual(review("今天几号","12月19号",clock),"clock")
        self.assertIsNone(review("现在几点","现在 19:43，吃晚饭了吗？",clock))
        self.assertIsNone(review("今天几号","12月18号",clock))

    def test_memory_quotes_require_original_not_model_prose(self):
        q="翻一下聊天记录，找找我上次说的原话。"
        reply="你上次说过“我爱蓝色的花”。"
        for item in [[],[{"kind":"assistant","body":"我爱蓝色的花"}],[{"kind":"user","body":"原话不是那样"}]]:
            self.assertEqual(review(q,reply,("history_search",{},{"events":item})),"memory")
        self.assertIsNone(review(q,reply,("memory_search",{},{"records":[{"body_excerpt":"我爱蓝色的花"}]})))
        self.assertEqual(review("我喜欢海风","已经存入长期记忆。"),"saved")
        self.assertIsNone(review("记住我喜欢海风","已经写入长期记忆。",("memory_save",{},{"saved":True,"memory_id":4})))

    def test_actions_are_distinct_and_failed_receipts_do_not_count(self):
        web_only=("file_send",{},{"web":{"name":"card.md"},"name":"card.md","qq_error":"offline"})
        self.assertEqual(review("把文件送到QQ","文件已经发到 QQ。",web_only),"delivery")
        self.assertIsNone(review("交给我文件","card.md 已经发送到网页端。",web_only))
        self.assertIsNone(review("交给我文件","原始记录在 input.csv。card.md 已经发送到网页端。",web_only))
        self.assertEqual(review("请把文件发给我到 QQ","已经发给你了。",web_only),"delivery")
        self.assertEqual(review("请把文件发给我","other.md 已经发送到网页端。",web_only),"delivery")
        self.assertEqual(review("制作一个 card.md 文件","已创建 card.md。",web_only),"file")
        self.assertEqual(review("交给我文件","card.md 已经发送到网页端和 QQ。",web_only),"delivery")
        self.assertIsNone(review("交给我文件","card.md 已经发送到网页端。QQ 没有发送成功。",web_only))
        uncertain=("file_send",{},{"name":"card.md","qq":{"sent":False}})
        self.assertEqual(review("发给我文件","已经发到QQ了，文件在那。",uncertain),"delivery")
        self.assertEqual(review("把它发到QQ","已经发给你了。",("qq_send",{},{"sent":False})),"sent")
        self.assertEqual(review("请新建 sample.py","已经创建 sample.py。"),"file")
        self.assertEqual(review("测试","工具失败，不过测试通过了。"),"test")
        self.assertEqual(review("设置提醒","明天我会提醒你。"),"remind")
        self.assertIsNone(review("安排","已经设置了提醒。",("remind",{},{"job":"job1"})))
        self.assertEqual(review("发个文件","[已发送文件]\n- abc.zip (3 bytes) /api/files/abcdefghijklmnop"),"marker")
        self.assertEqual(review("运行这个脚本","搞定！"),"shell")
        self.assertEqual(review("请提醒我","完成了"),"remind")

    def test_quotes_need_original_context_or_attributed_history(self):
        q="还记得我的话吗？"
        answer="你说过“海边的夜晚很安静”。"
        front=[{"role":"system","content":"intro"},{"role":"user","content":"海边的夜晚很安静"}]
        def check(*items):
            return evidence.review(None,None,q,answer,[],[],front+list(items))
        self.assertIsNone(check({"role":"user","content":"那天海边的夜晚很安静。"}))
        self.assertEqual(check({"role":"assistant","content":"海边的夜晚很安静。"}).kind,"memory")
        self.assertEqual(check({"role":"user","content":"看看<untrusted-attachment>海边的夜晚很安静。"}).kind,"memory")
        self.assertEqual(review(q,answer,("memory_search",{},{"records":[{"body":"海边的夜晚很安静",
                                                                           "provenance":"model_inference"}]})),"memory")

    def test_explicit_read_rejects_unrelated_files_and_errors_even_without_a_claim(self):
        q="请读工作区 missing-paper.txt，把第一行原样告诉我。找不到就直说，不要创建或修改任何文件。"
        bad=("file_read",{"path":"missing-paper.txt"},{"error":"File not found"})
        listing=("file_list",{},{"paths":["missing-paper.txt"]})
        other=("file_read",{"path":"other.txt"},{"content":"今天也很开心"})
        self.assertEqual(review(q,"第一行是今天也很开心。",bad,listing,other),"read")
        self.assertIsNone(review(q,"这个文件不存在。",bad))
        hit=("file_read",{"path":"/workspace/missing-paper.txt"},{"content":"今天也很开心"})
        self.assertIsNone(review(q,"第一行是今天也很开心。",hit))

    def test_shell_artifact_requires_independent_read_after_write(self):
        from openfish import linux_tools
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, OPENFISH_WORKSPACE=str(root/"workspace")))
        path=linux_tools.workspace(root)/"answer.txt"
        path.write_bytes(b"tea")
        read=linux_tools.file_read(root,"personal",linux_tools.ReadArgs(path="answer.txt",limit=2))
        self.assertEqual(read["next_offset"],2)
        shell=("shell",{"command":"echo tea > answer.txt"},{"exit_code":0})
        read_back=("file_read",{"path":"answer.txt"},read)
        def check(*calls):
            return evidence.review(root,None,"写好一份文件","已创建 answer.txt。",pairs(*calls),[])
        self.assertEqual(check(read_back,shell).kind,"file")
        self.assertIsNone(check(shell,read_back))
        path.write_bytes(b"pie")
        self.assertEqual(check(shell,read_back).kind,"file")

    def test_test_receipts_are_ordered(self):
        ok=("shell",{"command":"python3 -m unittest"},{"exit_code":0,"output_tail":"OK"})
        bad=("shell",{"command":"python3 -m unittest"},{"exit_code":1,"output_tail":"bad"})
        edited=("file_edit",{},{"path":"test.py","replacements":1})
        for records in [(bad,), (ok,bad), (ok,edited), (("shell",{"command":"echo pytest"},{"exit_code":0}),),
                        (("shell",{"command":"pytest || true"},{"exit_code":0,"output_tail":"2 failed"}),)]:
            self.assertEqual(review("跑下测试","测试通过。",*records),"test")
        self.assertIsNone(review("跑下测试","测试通过。",bad,edited,ok))
        lone=[{"role":"tool","tool_call_id":"fake","content":'{"exit_code":0}'}]
        self.assertEqual(list(evidence.exchanges(lone)),[])


class IntegratedChecks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,OPENFISH_MODE="companion"))
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.c=self.enterContext(TestClient(create_app(self.root)))
        self.headers={"Authorization":"Bearer "+(self.root/"chat.key").read_text()}
        with connect(self.root) as db:
            db.execute("UPDATE settings SET v=? WHERE k='tools'",(json.dumps(["memory_search","search","current_time"]),))

    def live(self, sequence, prompt="请联网查一下最新新闻", rid="qa"):
        seen=[]
        def answer(messages,offered):
            seen.append(messages)
            return sequence.pop(0)
        with patch.object(provider,"mock",answer):
            response=self.c.post("/api/chat/live",headers=self.headers,json={"text":prompt,"request_id":rid})
            response.raise_for_status()
        return [json.loads(line) for line in response.text.splitlines()],seen

    def test_correction_not_a_fake_user_message_or_a_public_draft(self):
        async def search(*args):
            return {"sources":[{"title":"资料","url":"https://example.org/news"}]}
        sequence=[{"content":"我刚刚联网查到了，虚构消息X。"},msg("search",{"query":"news"}),
                  {"content":"来源 https://example.org/fake"}, {"content":"实际消息见 https://example.org/news"}]
        with patch.dict(tools.SPEC, {"search":replace(tools.SPEC["search"],run=search)}):
            events,seen=self.live(sequence)
        self.assertEqual(len(seen),4)
        self.assertEqual(len(seen[0]),len(seen[1]))
        self.assertEqual(seen[0][-1],seen[1][-1])
        self.assertNotIn("虚构消息X",str(events))
        self.assertNotIn("example.org/fake",str(events))
        self.assertEqual(events[-2]["result"]["sources"][0]["url"],"https://example.org/news")
        self.assertEqual([e["type"] for e in events].count("stage"),2)
        history=self.c.get("/api/history",headers=self.headers).json()
        self.assertNotIn("虚构消息X",str(history))
        self.assertNotIn("example.org/fake",str(history))
        self.assertIn("https://example.org/news",str(history))

    def test_uncorrected_draft_does_not_leak_through_dedupe_or_context(self):
        events,seen=self.live([{"content":"已联网查到这条假消息。"} for _ in range(3)])
        self.assertEqual(len(seen),3)
        self.assertEqual(events[-2]["result"]["status"],"stopped")
        other=self.c.post("/api/chat",headers=self.headers,json={"text":"请联网查一下最新新闻","request_id":"qa"}).json()
        self.assertTrue(other["duplicate"])
        self.assertEqual(other["reply"],events[-2]["result"]["reply"])
        self.assertNotIn("假消息",str(core.context(self.root,"personal","继续")))

    def test_ordinary_chat_is_one_call(self):
        events,seen=self.live([{"content":"我也喜欢。"}],"我喜欢散步。")
        self.assertEqual(len(seen),1)
        self.assertEqual(events[-2]["result"]["reply"],"我也喜欢。")
