"""Optional Chromium smoke test at the public entry point."""

import os
import shutil
from playwright.sync_api import sync_playwright
from .live import server


def run():
    with server() as (url, root, _), sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ.get("OPENFISH_TEST_CHROMIUM")
            or shutil.which("chromium"),
            headless=True,
            args=["--disable-dev-shm-usage", "--disable-gpu"],
        )
        page = browser.new_page(viewport={"width": 1000, "height": 850})
        page.set_default_timeout(7500)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(url)

        def click(text):
            if text in ("模型","配置","退出","对话","记忆","人格","任务","渠道与备份","桌面","提醒"):
                page.locator("#work").wait_for()
                if page.locator("#menuOpen").is_visible():
                    page.locator("#menuOpen").click()
            page.get_by_role("button", name=text, exact=True).click()

        def login(role):
            page.get_by_label("访问密钥").fill((root / (role + ".key")).read_text())
            click("进入工作台")

        login("chat")
        page.locator("#message").fill("今天想去散步")
        page.locator("#sendButton").click()
        page.get_by_text("OpenFish · 今天想去散步", exact=True).wait_for()
        click("记忆")
        page.get_by_label("记忆内容").fill("周五去散步")
        click("保存记忆")
        page.get_by_text("周五去散步", exact=False).first.wait_for()
        click("人格")
        page.get_by_label("Markdown 内容").fill("说话温和")
        click("保存并生效")
        page.get_by_text("已保存", exact=True).wait_for()
        click("提醒")
        page.locator("#due").fill("2028-01-01T10:00")
        page.locator("#jobbody").fill("去图书馆")
        click("添加提醒")
        page.locator("#jobs").get_by_text("去图书馆", exact=False).wait_for()
        click("退出")
        login("admin")
        page.get_by_text("RSS MiB", exact=False).first.wait_for()
        click("配置")
        page.locator("#day").fill("0.004567")
        page.locator("#toolbox input[value=memory_add]").check()
        page.get_by_label("模型轮数", exact=True).fill("10")
        page.locator("#timezone").fill("UTC+08:00")
        click("保存配置")
        page.get_by_text("配置已保存", exact=True).wait_for()
        click("渠道与备份")
        click("立即备份")
        page.locator("#backups .row").first.wait_for()
        page.set_viewport_size({"width": 360, "height": 730})
        if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
            raise AssertionError("Mobile horizontal overflow")
        click("退出")
        login("chat")
        for note, choice in [("周末看画展", "确认执行"), ("下周看电影", "拒绝并停止任务")]:
            page.locator("#message").fill('/tool memory_add {"text":"' + note + '"}')
            page.locator("#sendButton").click()
            page.locator("#proposal").get_by_text(note, exact=False).wait_for()
            click(choice)
            page.locator("#proposal .row").first.wait_for(state="detached")
        click("任务")
        page.locator("#taskList .task-pill[data-state=completed]").first.wait_for()
        page.locator("#taskList .task-pill[data-state=cancelled]").first.wait_for()
        page.locator("#taskList .task-row").filter(has=page.locator("[data-state=completed]")).get_by_role("button", name="查看步骤").first.click()
        page.locator("#stepList [data-state=confirmed]").first.wait_for()
        click("记忆")
        page.locator("#records").get_by_text("周末看画展", exact=False).wait_for()
        assert "下周看电影" not in page.locator("#records").inner_text()
        assert not errors, errors
        print(
            "PASS Chromium",
            browser.version,
            "chat, memory, persona, reminders, role switch, budgets, backups, 360px viewport, exact proposal, decline, task details",
        )
        browser.close()


if __name__ == "__main__":
    run()
