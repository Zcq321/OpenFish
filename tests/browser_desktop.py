"""Exercise the browser, the real launcher and the safe mock window only."""

import os
import time
from playwright.sync_api import sync_playwright
from .live import ROOT, server


def run():
    with server(desktop=True) as (url, root, pid), sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ["OPENFISH_TEST_CHROMIUM"],
            headless=True,
            args=["--disable-dev-shm-usage", "--disable-gpu"],
        )
        page = browser.new_page(viewport={"width": 400, "height": 850})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(url)

        def click(label):
            if label in ("模型","配置","退出","对话","记忆","人格","任务","渠道与备份","桌面","提醒"):
                page.locator("#work").wait_for()
                if page.locator("#menuOpen").is_visible():
                    page.locator("#menuOpen").click()
            if label == "授权并开始会话":
                # Wait for the new run. Adjacent scrolls have identical completion text.
                with page.expect_response(lambda r: r.request.method=="POST" and r.url==url+"/api/desktop") as submitted:
                    page.get_by_role("button", name=label, exact=True).click()
                assert submitted.value.ok, submitted.value.status
                page.locator("#stopDesktop").wait_for()
            else:
                page.get_by_role("button", name=label, exact=True).click()

        page.get_by_label("访问密钥").fill((root / "chat.key").read_text())
        click("进入工作台")
        click("桌面")
        page.get_by_text("尚未开始").wait_for()
        page.locator("#deskAction").select_option("fill")
        page.get_by_label("要填写的原文").fill("周六散步 🌸")
        click("授权并开始会话")
        page.get_by_role("button", name="停止", exact=True).wait_for()
        assert not page.get_by_text("批准这一步").count()
        page.get_by_text("任务完成", exact=True).wait_for()
        assert "周六散步 🌸" in page.locator("#deskPreview").inner_text()
        for direction in ("scroll_up", "scroll_down"):
            page.locator("#deskAction").select_option(direction)
            page.locator("#scrollCount").select_option("3")
            click("授权并开始会话")
            page.locator("#deskHint").get_by_text("已完成 3 / 3 步").wait_for()
            page.get_by_text("任务完成", exact=True).wait_for()
        page.locator("#deskAction").select_option("fill")
        page.get_by_label("要填写的原文").fill("不要填入")
        click("授权并开始会话")
        for _ in range(100):
            if "已完成 1 / 2 步" in page.locator("#deskHint").inner_text():
                break
            time.sleep(0.025)
        else:
            raise AssertionError(
                (
                    page.locator("#deskHint").inner_text(),
                    page.locator("#status").inner_text(),
                )
            )
        click("停止")
        page.get_by_text("已停止", exact=True).wait_for()
        assert "空白" in page.locator("#deskPreview").inner_text()
        click("任务")
        page.locator("#taskList").get_by_text("Desktop · fill").first.wait_for()
        assert not errors, errors
        print(
            "PASS Chromium",
            browser.version,
            "isolated launch · one grant · Unicode fill · 3-step scroll in both directions · stop mid-fill · task view",
        )
        # Present a synthetic Windows capability response to the real Web form.
        # No desktop session is created or authorized by this fixture.
        page.route(
            "**/api/desktop",
            lambda route: route.fulfill(
                json={
                    "mode": "windows",
                    "elevated": True,
                    "models": {"mock": "本机模拟", "vision": "测试视觉"},
                    "session": None,
                }
            ),
        )
        click("桌面")
        page.locator("#deskTarget").select_option("window")
        assert page.locator("#deskAdmin").is_visible()
        page.locator("#deskNotice").get_by_text(
            "指向无遮挡的前台控件", exact=False
        ).wait_for()
        page.locator("#deskAction").select_option("scroll_down")
        page.locator("#deskModel").select_option("vision")
        check = page.locator("#deskConsent")
        assert check.is_visible() and not check.is_checked()
        assert not page.locator("#deskStart").evaluate("el=>el.checkValidity()")
        check.check()
        assert page.locator("#deskStart").evaluate("el=>el.checkValidity()")
        page.locator("#deskModel").select_option("mock")
        assert not check.is_visible() and not check.is_checked()
        page.locator("#deskAction").select_option("fill")
        page.locator("#deskText").fill("周末散步 🌙")
        external = page.locator("#deskExternal")
        assert external.is_visible() and not external.is_checked()
        assert not page.locator("#deskStart").evaluate("el=>el.checkValidity()")
        external.check()
        assert page.locator("#deskStart").evaluate("el=>el.checkValidity()")
        page.locator("#deskText").fill("改过的草稿")
        assert not external.is_checked()
        page.locator("#deskTarget").select_option("pad")
        assert not external.is_visible() and not external.is_checked()
        fixture = browser.new_page()
        urls = []
        fixture.on("request", lambda req: urls.append(req.url))
        fixture.goto((ROOT / "windows" / "Local-Workspace.html").as_uri())
        field = fixture.get_by_label("活动名称")
        field.fill("周末散步 🌙")
        assert field.input_value() == "周末散步 🌙"
        fixture.locator("section").hover()
        fixture.mouse.wheel(0, 120)
        # The offline fixture forbids eval, including Playwright string predicates.
        until = time.monotonic() + 4
        while fixture.locator("section").evaluate("el => el.scrollTop") <= 0:
            assert time.monotonic() < until, "Local workspace did not scroll"
            fixture.wait_for_timeout(50)
        assert all(url.startswith("file:") for url in urls)
        assert not errors, errors
        print(
            "PASS Web form with simulated Windows capability · remote consent reset · local HTML fixture Unicode and scroll (Playwright only)"
        )
        browser.close()


if __name__ == "__main__":
    run()
