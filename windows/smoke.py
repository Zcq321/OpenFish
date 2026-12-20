"""Exercise the shipped CMD on Windows, or the portable service controller on POSIX."""
import argparse
import asyncio
import contextlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(__file__).resolve().parents[1]
HTTP = build_opener(ProxyHandler({}))

def request(url, path, token=None, body=None):
    headers = {}
    if token: headers["Authorization"] = "Bearer " + token
    if body is not None: headers["Content-Type"] = "application/json"
    req = Request(url + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
    with HTTP.open(req, timeout=3) as r:
        raw = r.read()
        return json.loads(raw) if "json" in r.headers.get("Content-Type","") else raw.decode()

def host_service(port):
    sys.path.insert(0, str(ROOT))
    from openfish.windows import serve, state_directory
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        sock.bind(("127.0.0.1", port))
        sock.listen(32)
        sock.setblocking(False)
        asyncio.run(serve(SimpleNamespace(port=port, no_browser=True), sock, state_directory(ROOT)))

def command(port, host):
    if host:
        return [sys.executable, "-B", "windows/smoke.py", "--host-service", str(port)]
    return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", "Start-OpenFish.cmd", "--no-browser", "--port", str(port)]

@contextlib.contextmanager
def running(root, port, host):
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command(port,host), cwd=root, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        try:
            url = "http://127.0.0.1:" + str(port)
            for _ in range(300):
                if proc.poll() is not None: raise RuntimeError("Service failed to start")
                try:
                    if request(url, "/health")["ok"]: break
                except (URLError,OSError): pass
                time.sleep(.1)
            else: raise RuntimeError("Health timeout")
            yield url
            proc.communicate(input=b"\r\n", timeout=15)
            if proc.returncode: raise RuntimeError(f"Exit code {proc.returncode}")
            log.seek(0)
            output = log.read().decode("utf-8",errors="replace")
            for label in ("chat.key", "admin.key","Enter"):
                assert label in output, label
        except BaseException:
            if proc.poll() is None:
                try: proc.communicate(input=b"\r\n",timeout=8)
                except (OSError,subprocess.TimeoutExpired,ValueError):
                    proc.kill()
                    proc.wait(timeout=8)
            log.seek(0)
            print(log.read()[-2200:].decode("utf-8",errors="replace"))
            raise

def run(host,browser=False):
    if not host and os.name!="nt": raise SystemExit("Run Verify-OpenFish.cmd on Windows")
    with tempfile.TemporaryDirectory(prefix="openfish-verify-") as tmp:
        test=Path(tmp)/"中文 测试"/"OpenFish portable"
        test.mkdir(parents=True)
        for name in ["openfish","windows"]+([] if host else ["runtime"]):
            shutil.copytree(ROOT/name,test/name,ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(ROOT/"Start-OpenFish.cmd",test/"Start-OpenFish.cmd")
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1",0))
            port=reserve.getsockname()[1]
            if not host:
                reserve.listen()
                response=subprocess.run(command(port,False),cwd=test,input=b"\r\n",capture_output=True,timeout=15)
                assert response.returncode==2, response.returncode
                assert not (test/"state").exists()
        with running(test,port,host) as url:
            state=test/"state"
            chat=(state/"chat.key").read_text().strip()
            admin=(state/"admin.key").read_text().strip()
            assert chat!=admin and len(chat)>=32 and len(admin)>=32
            assert "chat.key" in request(url,"/") and "admin.key" in request(url,"/")
            try: request(url,"/api/admin",chat)
            except HTTPError as e: assert e.code==403
            else: raise AssertionError("chat role entered admin")
            assert "散步" in request(url,"/api/chat",chat,{"text":"散步"})["reply"]
            mid=request(url,"/api/memory",chat,{"kind":"core","body":"周五散步"})["id"]
            snap=request(url,"/api/admin/backup",admin,{})["snapshot"]
            assert (state/"backups"/snap).is_file()
            request(url,"/api/memory",chat,{"kind":"semantic","body":"临时条目"})
            request(url,"/api/admin/restore/"+snap,admin,{})
            assert [m["id"] for m in request(url,"/api/memory",chat)]==[mid]
            if browser:
                from playwright.sync_api import sync_playwright
                with sync_playwright() as pw:
                    b=pw.chromium.launch(executable_path=os.environ["OPENFISH_TEST_CHROMIUM"],headless=True,args=["--disable-gpu","--disable-dev-shm-usage"])
                    page=b.new_page()
                    page.goto(url)
                    page.get_by_label("访问密钥").fill(chat)
                    page.get_by_role("button",name="进入工作台").click()
                    page.get_by_label("消息",exact=True).fill("浏览器验证")
                    page.get_by_role("button",name="发送",exact=True).click()
                    page.get_by_text("OpenFish · 浏览器验证",exact=True).wait_for()
                    print("Browser PASS:",b.version)
                    b.close()
        with running(test,port,host) as url:
            assert (state/"admin.key").read_text().strip()==admin
            assert (state/"chat.key").read_text().strip()==chat
            assert request(url,"/api/memory",chat)[0]["body"]=="周五散步"
            assert snap in request(url,"/api/admin",admin)["backups"]
        label="POSIX service controller" if host else "Windows CMD + bundled runtime"
        print("PASS",label,"| Unicode path, first launch, login prompts, role boundary, mock chat, backup, restore, Enter shutdown, restart persistence")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--host-service",type=int)
    parser.add_argument("--host-check",action="store_true")
    parser.add_argument("--browser",action="store_true")
    a=parser.parse_args()
    if a.host_service: host_service(a.host_service)
    else: run(a.host_check,a.browser)
