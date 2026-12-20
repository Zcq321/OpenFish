"""Optional Edge/Chromium acceptance with synthetic users; no network models/IM.

Run from the source root with a Python that has Playwright and supply an
OpenFish interpreter via --server-python. A separate temporary database is used.
"""
import argparse
import asyncio
import dataclasses
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

SOURCE = Path(__file__).resolve().parents[1]


def serve(root, port):
    sys.path.insert(0, str(SOURCE))
    import uvicorn
    os.environ["OPENFISH_MODE"] = "companion"
    profile = root / "profiles.json"
    profile.write_text(json.dumps({"example": dict(
        url="https://example.invalid/v1", model="例子模型", tasks=["chat"], input_limit=100000,
        output_limit=16384, fixed_cap=0, input_rate=0, output_rate=0)}))
    os.environ["OPENFISH_PROFILES"] = str(profile)
    from openfish import provider, tools, outreach
    from openfish.store import connect
    from openfish.app import create_app
    app = create_app(root)
    # Expose the Linux-only check-in form on a Windows test host. No worker runs it.
    from types import SimpleNamespace
    outreach.os = SimpleNamespace(getenv=lambda key: "linux-agent" if key == "OPENFISH_MODE" else None)
    with connect(root) as db:
        db.execute("UPDATE settings SET v=? WHERE k='tools'", (json.dumps(["memory_search", "current_time"]),))
    old = tools.SPEC["memory_search"]

    async def search(*args):
        if "等待" in args[2].query:
            await asyncio.sleep(11)
        return await old.run(*args)
    tools.SPEC["memory_search"] = dataclasses.replace(old, run=search)

    def model(messages, offered):
        if messages[-1]["role"] == "tool":
            return {"content": "准备好啦。去河边散步的话，记得带上**水杯**，再挑一首喜欢的歌。\n\n慢慢走，明天回来跟我说说看到了什么吧。"}
        text = str(messages[-1]["content"])
        if "附件" in text:
            return {"content": "已收到这份资料。\n\n" + chr(96)*3 + "py\nprint('<b>ok</b>')\n" + chr(96)*3}
        arguments = {"query": "散步 · 等待" if "等待" in text else "散步"}
        calls = [("memory_search", arguments), ("current_time", {})]
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": "test"+str(i), "type": "function", "function": {"name": name, "arguments": json.dumps(a)}}
            for i, (name, a) in enumerate(calls)]}
    provider.mock = model
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="error", access_log=False)


def probe(url, root, args):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel or None, headless=True)
        page = browser.new_page(viewport={"width": 1360, "height": 880},locale="zh-CN")
        page.set_default_timeout(8500)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda message: errors.append(message.text[:150]) if message.type == "error" else None)
        page.on("response",lambda r:errors.append((r.status,r.url)) if r.status>=400 else None)
        page.goto(url)

        def login(role):
            page.locator("#key").fill((root / (role + ".key")).read_text())
            page.locator("#sign button").click()
            page.locator("#work").wait_for()
        def snap(name):
            page.evaluate("window.scrollTo(0,0)")
            page.wait_for_timeout(275)
            if args.shots:
                args.shots.mkdir(exist_ok=True, parents=True)
                page.screenshot(path=str(args.shots/(name+".png")))
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), name
        def tab(key):
            if page.locator("#menuOpen").is_visible():
                page.locator("#menuOpen").click()
            page.locator('#nav [data-target="'+key+'"]').click()
            page.locator("#"+key).wait_for()
        def logout():
            if page.locator("#menuOpen").is_visible():
                page.locator("#menuOpen").click()
            page.locator("#logout").click()
            page.locator("#key").wait_for()
        try:
            login("chat")
            page.locator("#chatModel").get_by_text("local-mock",exact=False).wait_for()
            snap("welcome")
            tab("reminders")
            page.locator("#contactEnabled").check()
            page.locator("#idle_minutes").fill("45")
            page.locator("#contactPreferences").fill("可以聊聊最近的骑行计划")
            page.locator("#progress_seconds").select_option("10")
            page.locator("#contactForm button").click()
            page.locator("#contactSaved").get_by_text("已保存",exact=False).wait_for()
            snap("contact")
            tab("conversation")
            page.locator("#message").fill("一起准备明天的散步吧。"+("" if args.fast else "等待"))
            page.locator("#sendButton").click()
            if not args.fast:
                page.locator(".action-step[data-state=started]").first.wait_for()
                page.locator(".report").wait_for(timeout=15000)
                snap("running")
            page.get_by_text("慢慢走，明天",exact=False).wait_for()
            assert page.locator(".action-step[data-state=ok]").count()==2
            snap("conversation")
            page.locator(".action-step summary").first.click()
            page.locator(".action-step[open] .step-more pre").first.wait_for()
            snap("expanded")
            if not args.fast:
                page.locator("#message").fill("等待一阵，我要试试停止按钮")
                page.locator("#sendButton").click()
                page.locator(".action-step[data-state=started]").first.wait_for()
                page.locator("#stopReply").click()
                page.locator("#sendButton").wait_for()
                page.get_by_text("已停止这项任务",exact=False).wait_for()
                assert not page.locator(".action-step[data-state=started]").count()
            tab("tasks")
            page.locator("#taskList .task-row button").first.click()
            page.locator("#stepList .action-step").first.wait_for()
            snap("tasks")
            tab("conversation")
            page.locator(".action-step[data-state=ok]").nth(1).wait_for()
            page.set_viewport_size({"width":375,"height":790})
            snap("mobile")
            page.locator("#fileInput").set_input_files({"name":"note.md","mimeType":"text/plain","buffer":b"hello "*4000})
            page.locator("#message").fill("看看附件")
            page.locator("#sendButton").click()
            page.locator(".code-box pre").wait_for()
            assert "<b>" in page.locator(".code-box pre").inner_text() and not page.locator(".code-box b").count()
            tab("reminders")
            page.locator("#contactEnabled").wait_for()
            assert page.locator("#contactEnabled").is_checked()
            assert page.locator("#idle_minutes").input_value()=="45"
            assert page.locator("#progress_seconds").input_value()=="10"
            snap("mobile-contact")
            logout()
            login("admin")
            tab("config")
            page.locator(".model-output input").fill("32768")
            page.locator(".model-output button").first.click()
            page.locator(".model-output output").get_by_text("32,768", exact=False).wait_for()
            snap("admin-mobile")
            page.set_viewport_size({"width":1360,"height":900})
            snap("admin")
            page.locator('#limits [data-key=tool_result_kib]').fill("96")
            page.locator("#settings > button").last.click()
            page.get_by_text("配置已保存", exact=True).wait_for()
            tab("system")
            tab("config")
            assert page.locator(".model-output input").input_value()=="32768"
            assert page.locator('#limits [data-key=tool_result_kib]').input_value()=="96"
            assert not errors, errors
            print("Browser PASS", browser.version,"desktop/mobile, settings, file, history, live, tasks, output limits")
        except Exception:
            print("Page errors:",errors,"Status:",page.locator("#status").inner_text(),
                  "View:",page.evaluate("document.body.dataset.view"))
            if args.shots:
                args.shots.mkdir(exist_ok=True,parents=True)
                page.screenshot(path=str(args.shots/"error.png"))
            raise
        finally:
            browser.close()


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--serve", nargs=2)
    cli.add_argument("--shots", type=Path)
    cli.add_argument("--channel", default="msedge" if os.name=="nt" else "")
    cli.add_argument("--server-python",default=sys.executable)
    cli.add_argument("--fast",action="store_true")
    args=cli.parse_args()
    if args.serve:
        serve(Path(args.serve[0]), int(args.serve[1]))
        return
    with tempfile.TemporaryDirectory(prefix="openfish-web-") as tmp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        url=f"http://127.0.0.1:{port}"
        env={k:v for k,v in os.environ.items() if not k.startswith("OPENFISH_")}
        proc=subprocess.Popen([args.server_python,"-X","utf8",__file__,"--serve",tmp,str(port)],env=env,cwd=SOURCE)
        try:
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError("Fixture exited early")
                try:
                    with urllib.request.urlopen(url+"/health",timeout=1) as res:
                        if res.status==200:break
                except OSError:time.sleep(.1)
            else:raise TimeoutError("Fixture did not start")
            probe(url,Path(tmp),args)
        finally:
            if proc.poll() is None:proc.terminate()
            proc.wait(10)


if __name__=="__main__":
    main()
