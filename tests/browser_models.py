"""Real local browser and service, disposable loopback catalog with no external egress."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from playwright.sync_api import sync_playwright
from .live import server


def run():
    seen = []

    class Local(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(200 if self.path == "/v1/models" else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"fixture-a"},{"id":"fixture-b"}]}')

        def do_POST(self):
            seen.append((self.path, self.headers.get("Authorization")))
            assert self.path == "/v1/chat/completions"
            model = json.loads(self.rfile.read(int(self.headers["Content-Length"])))[
                "model"
            ]
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "fixture " + model,
                                    "role": "assistant",
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 8, "completion_tokens": 3},
                    }
                ).encode()
            )

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Local) as fixture,
        server() as (url, root, pid),
        sync_playwright() as p,
    ):
        Thread(target=fixture.serve_forever, daemon=True).start()
        browser = p.chromium.launch(
            executable_path=os.environ["OPENFISH_TEST_CHROMIUM"],
            headless=True,
            args=["--disable-dev-shm-usage", "--disable-gpu"],
        )
        page = browser.new_page(viewport={"width": 390, "height": 830})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url)

        def click(title):
            if title in ("模型","配置","退出","对话","记忆","人格","任务","渠道与备份","桌面","提醒"):
                page.locator("#work").wait_for()
                if page.locator("#menuOpen").is_visible():
                    page.locator("#menuOpen").click()
            page.get_by_role("button", name=title, exact=True).click()

        def login(role):
            page.get_by_label("访问密钥").fill((root / (role + ".key")).read_text())
            click("进入工作台")

        def loc(key):
            return page.locator("#" + key)

        login("admin")
        click("模型")
        for i, name in enumerate(["alpha", "bravo"]):
            loc("vendor").select_option("custom")
            loc("pName").fill(name)
            loc("base").fill(
                "http://127.0.0.1:"
                + str(fixture.server_port)
                + ("/v1" if i == 0 else "/manual")
            )
            loc("loop").check()
            loc("pKey").fill("fake-client-secret")
            click("获取模型列表")
            if i == 0:
                loc("liveModels").select_option("fixture-a")
                assert loc("modelId").input_value() == "fixture-a"
            else:
                loc("modelNote").get_by_text("未获取可用目录", exact=False).wait_for()
                loc("modelId").fill("manual-id")
            loc("free").check()
            click("保存模型")
            loc("modelCards").get_by_text(name, exact=False).first.wait_for()
            assert (
                loc("pKey").input_value() == ""
                and "fake-client-secret" not in page.content()
            )
        loc("modelCards").locator(".row").first.get_by_text("编辑").click()
        assert loc("pKey").input_value() == "" and "已保存" in loc(
            "pKey"
        ).get_attribute("placeholder")
        click("获取模型列表")
        loc("liveModels").select_option("fixture-b")
        click("保存模型")
        loc("modelCards").get_by_text("fixture-b", exact=False).first.wait_for()
        assert all(x[0].endswith("/models") for x in seen)
        click("配置")
        route = loc("route-chat")
        route.locator("select").select_option("bravo")
        route.locator("select").select_option("alpha")
        for _ in range(2):
            route.locator(".routeLine").filter(has_text="alpha").get_by_text(
                "上移"
            ).click()
        route.locator(".routeLine").filter(has_text="本机模拟").get_by_text(
            "移除"
        ).click()
        click("保存配置")
        page.get_by_text("配置已保存", exact=True).wait_for()
        page.reload()
        login("admin")
        click("配置")
        route.get_by_text("主用　alpha", exact=False).wait_for()
        route.get_by_text("备用 1　bravo", exact=False).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        click("退出")
        login("chat")
        page.locator("#message").fill("本地测试")
        page.locator("#sendButton").click()
        page.get_by_text("fixture fixture-b", exact=True).wait_for()
        assert seen[-1][0] == "/v1/chat/completions" and all(
            x[1] == "Bearer fake-client-secret" for x in seen
        )
        assert not errors, errors
        print(
            "PASS Chromium",
            browser.version,
            "model directory, manual fallback, edit with retained masked key, order/remove/reload, real loopback chat, 390px",
        )
        fixture.shutdown()
        browser.close()


if __name__ == "__main__":
    run()
