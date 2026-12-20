"""Interactive, isolated check through Start-Desktop.cmd on Windows x64."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import sys
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[1]


def verify(generic=False, fill=False):
    observe = generic and not fill
    if os.name != "nt":
        raise SystemExit("需要 Windows 10/11 x64 交互式桌面。")
    print("请关闭其他 OpenFish 桌面会话，预留本机热键。")
    print(
        "点击独立测试草稿的空白框。指针留在框内，Ctrl+Alt+F6 选窗，等待浮窗更新，Ctrl+Alt+F8 "
        + ("同意一次观察。" if observe else "同意点击并填写「周末散步 🌙」。")
        if generic
        else "点击临时便签空白框使其获得焦点。Ctrl+Alt+F8 一次授权点击和填写。"
    )
    print("松开热键，保持目标在前台。Ctrl+Alt+F11 可随时停止。")
    input("按 Enter 打开自检窗口。")
    with tempfile.TemporaryDirectory(prefix="OpenFish-") as tmp:
        test = Path(tmp) / "桌面 自检"
        test.mkdir()
        for name in ("openfish", "runtime"):
            shutil.copytree(ROOT / name, test / name)
        for name in ("Start-OpenFish.cmd", "Start-Desktop.cmd"):
            shutil.copyfile(ROOT / name, test / name)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        env = {k: v for k, v in os.environ.items() if not k.startswith("OPENFISH_")}
        proc = subprocess.Popen(
            [
                os.environ["COMSPEC"],
                "/d",
                "/c",
                "Start-Desktop.cmd",
                "--no-browser",
                "--port",
                str(port),
            ],
            cwd=test,
            env=env,
            stdin=subprocess.PIPE,
        )
        fixture = marker = None
        local = build_opener(ProxyHandler({}))
        try:
            key = test / "state/chat.key"
            for _ in range(150):
                if proc.poll() is not None:
                    raise RuntimeError("启动失败")
                if key.exists():
                    try:
                        with local.open(url + "/health", timeout=0.5) as res:
                            if json.load(res)["ok"]:
                                break
                    except URLError:
                        pass
                time.sleep(0.1)
            else:
                raise RuntimeError("本地服务启动超时")
            headers = {
                "Origin": url,
                "Authorization": "Bearer " + key.read_text().strip(),
                "Content-Type": "application/json",
            }

            def api(body=None):
                req = Request(
                    url + "/api/desktop",
                    None if body is None else json.dumps(body).encode(),
                    headers,
                )
                with local.open(req, timeout=4) as response:
                    return json.load(response)

            if api()["mode"] != "windows":
                raise RuntimeError("未启用原生适配器")
            if generic:
                # A restricted child cannot traverse an administrator's private temp tree.
                # Use the installed runtime and a short-lived, empty file next to it.
                marker = tempfile.NamedTemporaryFile(dir=ROOT, prefix=".fixture-", delete=False)
                marker.close()
                fixture = subprocess.Popen(
                    [
                        str(ROOT / "runtime/python.exe"),
                        "-I",
                        "-B",
                        "-X",
                        "utf8",
                        "-m",
                        "openfish.window_fixture",
                        "--watch", marker.name,
                    ],
                    cwd=ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                )
            tid = api(
                {
                    "action": "observe" if observe else "fill",
                    "external_fill": generic and fill,
                    "automatic": True,
                    "permit": api()["permits"]["mock"],
                    "target": "window" if generic else "pad",
                    "model": "mock",
                    "text": "" if observe else "周末散步 🌙",
                }
            )["id"]
            for _ in range(600):
                s = api()["session"]
                if (
                    not s
                    or s["id"] != tid
                    or s["state"] in ("declined", "cancelled", "stopped", "budget")
                ):
                    raise RuntimeError(
                        "自检未完成。请检查焦点、热键、分辨率和会话时限。"
                    )
                if s["state"] == "completed":
                    if observe:
                        if (
                            fixture.poll() is not None
                            or s["done"] != 1
                            or s["rounds"] != 1
                            or not s["result"]
                        ):
                            raise RuntimeError("独立测试窗口未完成观察")
                        if (
                            input(
                                "确认选中的是本地测试草稿，编辑框仍为空。输入 YES 并回车："
                            ).strip()
                            != "YES"
                        ):
                            raise RuntimeError("未验证目标")
                        print("PASS · 独立前台窗口 · 本地选控件、授权和一次模拟观察。")
                        return
                    assert s["last"] == "fill" and s["done"] == s["rounds"] == 2
                    print("已执行两次获准操作。请核对草稿显示 周末散步 🌙。")
                    if input("核对正确后输入 YES 并回车：").strip() != "YES":
                        raise RuntimeError("未验证可见结果")
                    print(
                        "PASS · Windows 本地模拟模型、原生草稿、两次截图、点击与 Unicode 填写。"
                    )
                    return
                time.sleep(0.3)
            raise RuntimeError("自检超时")
        finally:
            try:
                if marker:
                    Path(marker.name).unlink(missing_ok=True)
                if fixture:
                    try:
                        fixture.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        fixture.kill()
                        fixture.wait(timeout=5)
            finally:
                proc.communicate(b"\r\n", timeout=15)


if __name__ == "__main__":
    verify("--window" in sys.argv, "--fill" in sys.argv)
