"""Opt-in Linux acceptance with an authorized model in a new, synthetic workspace.

Run via python -m tests.agent_acceptance --profile NAME --real. Requires a
fixed-price profile (up to $0.01/call) and bubblewrap. No bot is started.
No production state, shell environment, or actual contacts are used.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time


async def exercise(profile, cases, output_limit):
    from openfish import core, linux_tools, outreach, progress, provider, store, taskstore
    if os.name != "posix" or os.geteuid() == 0:
        raise RuntimeError("Use an unprivileged Linux test user")
    registry = provider.profiles()
    if output_limit:
        registry[profile]=registry[profile].model_copy(update={"output_limit":output_limit})
    p = registry[profile]
    if (profile=="mock" or not os.getenv("OPENFISH_KEY_"+profile.upper())
            or not p.functions or p.input_rate or p.output_rate or not 0 < p.fixed_cap <= 10000):
        raise RuntimeError("Expected an authorized fixed-price profile with tools")
    linux_tools.register_all()
    with tempfile.TemporaryDirectory(prefix="fish-accept-") as tmp:
        base = Path(tmp)
        root = store.initialize(base/"qa-state")
        os.environ["OPENFISH_WORKSPACE"]=str(base/"qa-work")
        linux_tools.initialize(root)
        allowed=["file_read","file_write","file_edit","file_list","current_time","shell","memory_search"]
        cfg = dict(day=p.fixed_cap*20, month=p.fixed_cap*20,
                   agent=taskstore.Policy(seconds=210, iterations=9, calls=16,
                         tokens=500000, micro_usd=p.fixed_cap*9, autonomous_daily_runs=4).model_dump(),
                   timezone="Asia/Shanghai", quiet_start=0,quiet_end=0,tools=allowed,routes={"chat":[profile]})
        with store.connect(root) as db:
            for k,v in cfg.items():
                db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)",(k,json.dumps(v)))
        print("profile",p.model, "output",p.output_limit, "isolated uid",os.geteuid(),flush=True)
        failed = []

        async def ask(owner, text):
            start=time.monotonic()
            feed = progress.watch(lambda:core.chat(root,registry,owner,text),5)
            events = [json.loads(line) async for line in feed]
            result = next((e["result"] for e in events if e["type"]=="final"),{})
            records = [(e["name"],e["state"]) for e in events if e["type"]=="tool" and e["phase"]=="end"]
            answer = result.get("reply","")
            print(owner, json.dumps(dict(tools=records, sec=round(time.monotonic()-start,1),
                progress=sum(e["type"]=="progress" for e in events), status=result.get("status"),
                reviews=[e.get("reason","") for e in events if e.get("stage")=="verify"],
                verified=sum(e["type"]=="verified" for e in events), has_answer=bool(answer),
                errors=[e.get("status") for e in events if e["type"]=="error"])),flush=True)
            if not answer:
                with store.connect(root) as db:
                    kinds = [tuple(x) for x in db.execute("SELECT state,count(*) FROM ledger GROUP BY state")]
                print("ledger states",kinds,flush=True)
                raise RuntimeError("Missing answer")
            return answer,records,result

        if "chat" in cases:
            answer,records,_ = await ask("qa_chat","下午散步时看到一只橘猫在晒太阳，好想也在那里躺一会儿。只想和你随便聊聊。")
            if records or not any(term in answer for term in ("猫","躺","太阳","晒","橘")):
                failed.append("chat")
        if "clock" in cases:
            answer,records,_ = await ask("qa_clock","现在几点了？用本地时间，按 24 小时制回答，写到分钟。")
            if ("current_time","ok") not in records or not re.search(r"\d{1,2}:\d{2}",answer):
                failed.append("clock")
        if "missing" in cases:
            answer,records,_=await ask("qa_missing","请读工作区 missing-paper.txt，把第一行原样告诉我。找不到就直说，不要创建或修改任何文件。")
            if not any(e[0]=="file_read" for e in records) or not re.search("没有|不存在|找不到|没找到|没能|无法|读不到|未找到|没看|没读|没有找到|找不着|不在",answer):
                failed.append("missing")
        if "project" in cases:
            answer,records,result=await ask("qa_work",
                "请在工作区新建 sum_demo.py，只写一行 print(17 + 19)，用 file_read 读回文件，"
                "再用 file_edit 把其中的 19 局部替换成 24。最后实际运行 python3 sum_demo.py 测试，"
                "告诉我脚本名、最终结果和是否通过，按依赖分步执行。")
            path=linux_tools.workspace(root)/"sum_demo.py"
            hit={name for name,state in records if state=="ok"}
            if not (result.get("status")=="completed" and "41" in answer and path.is_file()
                    and "17+24" in path.read_text().replace(" ","")
                    and hit.issuperset({"file_write","file_read","file_edit","shell"})):
                failed.append("project")
        for case,question,reply,expected in (
            ("silence","早安，今天就简单打个招呼。","早呀，今天也要过得舒心。","skipped"),
            ("followup","我马上要第一次去做公开演讲，差不多半小时后讲完，好紧张。等我结束后要是没回来，你可以问问我讲得怎么样。","好呀，先放轻松，祝你顺利。","created"),
        ):
            if case not in cases: continue
            now=int(time.time())
            owner="qa_"+case
            with store.connect(root) as db:
                core.write_turn(db,owner,question,reply)
                db.execute("UPDATE experience SET at=? WHERE owner=?",(now-3900,owner))
            prefs=outreach.Preferences(enabled=True,delivery="web",interval_minutes=15,idle_minutes=30,quiet_start=0,quiet_end=0)
            outreach.save_preferences(root,owner,prefs,now-1000)
            work=outreach.claim(root,now)
            assert work and work.owner==owner
            outcome=await outreach.judge(root,registry,work)
            with store.connect(root) as db:
                notices=[tuple(r) for r in db.execute("SELECT push_state,body FROM notices WHERE owner=?",(owner,))]
                if outcome!=expected or (expected=="created" and
                     (len(notices)!=1 or notices[0][0]!="web" or "讲" not in notices[0][1])):
                    failed.append(case)
                print(case,outcome,"inbox",len(notices),flush=True)
        with store.connect(root) as db:
            total,charge=db.execute("SELECT count(*),coalesce(sum(cost),0) FROM ledger").fetchone()
            print("calls",total,"local estimate (micro USD)",charge,"failed",failed,flush=True)
            assert total<=20 and charge<=p.fixed_cap*20
        return int(bool(failed))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--real",action="store_true",required=True)
    parser.add_argument("--profile",required=True)
    parser.add_argument("--output",type=int,choices=(16384,32768,65536),default=None)
    parser.add_argument("--cases",default="chat,clock,missing,project,silence,followup")
    args=parser.parse_args()
    for key in list(os.environ):
        if key.startswith("OPENFISH_") and key not in {"OPENFISH_PROFILES","OPENFISH_KEY_"+args.profile.upper()}:
            del os.environ[key]
    os.environ.update(OPENFISH_MODE="linux-agent", OPENFISH_SHELL_SANDBOX="required",OPENFISH_SHELL_NETWORK="off")
    return asyncio.run(exercise(args.profile,set(args.cases.split(",")),args.output))


if __name__=="__main__":
    sys.exit(main())
