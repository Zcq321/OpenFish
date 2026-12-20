"""Optional local end-to-end check. Requires Playwright Chromium and psutil in the driver."""

from pathlib import Path
import argparse
import tempfile
import sys
from playwright.sync_api import sync_playwright
from continuity_probe import service, ROOT


def main(python, output, channel):
    with (
        tempfile.TemporaryDirectory() as tmp,
        service(ROOT, Path(tmp), python, "companion") as (base, _),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(headless=True, channel=channel)
        page = browser.new_page(viewport={"width": 1260, "height": 900}, accept_downloads=True)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.set_default_timeout(6000)
        page.goto(base)
        page.locator("#key").fill((Path(tmp) / "chat.key").read_text())
        page.locator("#sign button").click()
        page.locator("#message").fill("请记住，我喜欢蓝色")
        page.locator("#message").press("Enter")
        page.locator("#sendButton").wait_for()
        page.locator(".from-assistant .message-bubble").first.wait_for()
        assert not page.locator("#newConversation").is_visible()
        page.get_by_role("button", name="记忆", exact=True).click()
        page.get_by_role("button", name="确认并设为核心").click()
        page.get_by_role("button", name="移回长期库").wait_for()
        page.locator("#records button").first.click()
        page.get_by_text("记忆来源", exact=False).wait_for()
        page.get_by_role("button", name="查看原文").click()
        page.locator("#pastRows pre").first.wait_for()
        page.locator("#pastQuery").fill("喜欢蓝色")
        page.locator("#pastFilter button").first.click()
        page.locator(".past-card").nth(1).wait_for()
        with page.expect_download() as download:
            page.locator("#exportTimeline").click()
        assert "喜欢蓝色" in download.value.path().read_text("utf-8")
        page.locator("nav [data-target=memory]").click()
        page.locator("#selfShelf summary").click()
        page.once("dialog", lambda dialog:dialog.accept("每月观察一次月相"))
        page.get_by_role("button", name="记录共同目标").click()
        page.locator("#selfNotes").get_by_role("button",name="暂停").click()
        page.locator("#selfNotes").get_by_role("button",name="恢复").click()
        page.locator("#selfNotes").get_by_role("button",name="暂停").wait_for()
        page.locator("#selfNotes").get_by_role("button",name="变化记录").click()
        page.locator("#selfNotes .row").nth(2).wait_for()
        page.locator("#selfNotes").get_by_role("button",name="返回").click()
        for width, height in [(1260, 900), (390, 844)]:
            page.set_viewport_size({"width": width, "height": height})
            for tab in ["timeline", "memory", "conversation"]:
                if page.locator("#menuOpen").is_visible():
                    page.locator("#menuOpen").click()
                page.locator(f"nav [data-target={tab}]").click()
                page.locator("#" + tab).wait_for()
                page.wait_for_load_state("networkidle")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (
                    width,
                    tab,
                )
                if output:
                    page.screenshot(path=str(output / f"{tab}-{width}.png"), full_page=True)
        assert not errors, errors
        print("login, chat, pin, original, search, download, layout at 1260 and 390 passed")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--channel")
    args = parser.parse_args()
    main(args.python, args.output, args.channel)
