import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from openfish import core, douyin, linux_tools


class FakeResponse:
    def __init__(self, text="", payload=None, content=b""):
        self.text = text
        self.payload = payload
        self.content = content

    def json(self):
        return self.payload

    def raise_for_status(self):
        return None


ITEM = {
    "desc": "音乐喷泉",
    "create_time": 1689032355,
    "author": {"nickname": "澳门Guo客", "short_id": "123", "uid": "456"},
    "statistics": {
        "digg_count": 8058,
        "comment_count": 648,
        "share_count": 4740,
        "collect_count": 3065,
    },
    "video": {
        "duration": 11123,
        "width": 720,
        "height": 1280,
        "play_addr": {
            "url_list": ["https://aweme.snssdk.com/aweme/v1/playwm/?video_id=v0200&ratio=720p"]
        },
        "cover": {"url_list": ["https://cover.example/x.webp"]},
    },
}


def share_html(item):
    data = {"loaderData": {"video_(id)/page": {"videoInfoRes": {"item_list": [item]}}}}
    return "<script>window._ROUTER_DATA = " + json.dumps(data) + "</script>"


class DouyinLinks(unittest.TestCase):
    def test_every_link_form_resolves_to_the_id(self):
        for value in (
            "7254338682704891151",
            "https://www.douyin.com/video/7254338682704891151",
            "https://www.douyin.com/note/7254338682704891151?previous_page=web_code_link",
            "https://www.douyin.com/?modal_id=7254338682704891151",
            "https://www.iesdouyin.com/share/video/7254338682704891151/?region=CN",
            "看看这个 https://www.douyin.com/video/7254338682704891151 好看",
        ):
            self.assertEqual(douyin.parse_id(value), "7254338682704891151")

    def test_a_link_without_an_id_is_refused(self):
        with self.assertRaises(ValueError):
            douyin.parse_id("https://www.douyin.com/user/MS4wLjABAAAA")


class DouyinReads(unittest.TestCase):
    def test_share_page_item_is_extracted(self):
        self.assertEqual(douyin.item_from_html(share_html(ITEM)), ITEM)

    def test_a_page_without_data_is_refused(self):
        for html in ("", "<html></html>", "<script>window._ROUTER_DATA = {}</script>"):
            with self.assertRaises(ValueError):
                douyin.item_from_html(html)

    def test_detail_drops_the_watermark_and_keeps_the_facts(self):
        with patch.object(douyin, "_public", return_value=FakeResponse(text=share_html(ITEM))):
            info = douyin.detail("https://www.douyin.com/video/7254338682704891151")
        self.assertEqual(info["aweme_id"], "7254338682704891151")
        self.assertEqual(info["author"], "澳门Guo客")
        self.assertEqual(info["duration_ms"], 11123)
        self.assertEqual(info["statistics"]["comment_count"], 648)
        self.assertIn("/aweme/v1/play/?", info["play_url"])
        self.assertNotIn("playwm", info["play_url"])

    def test_comments_are_asked_for_once_and_formatted(self):
        payload = {
            "comments": [
                {
                    "cid": "7254774828371280698",
                    "text": "好看",
                    "digg_count": 7,
                    "reply_comment_total": 22,
                    "ip_label": "广东",
                    "createTime": 1689032355000,
                    "user": {"nickname": "小明"},
                }
            ]
        }
        seen = {}

        def fake(url, params=None):
            seen["url"] = url
            seen["params"] = params
            return FakeResponse(payload=payload)

        with patch.object(douyin, "_public", fake):
            result = douyin.comments("7254338682704891151", 999)
        self.assertEqual(seen["url"], douyin.COMMENT_LIST)
        self.assertEqual(seen["params"]["aweme_id"], "7254338682704891151")
        self.assertEqual(seen["params"]["cursor"], 0)
        self.assertEqual(seen["params"]["count"], 50)
        row = result["comments"][0]
        self.assertEqual(row["comment_id"], "7254774828371280698")
        self.assertEqual(row["created_at"], 1689032355)
        self.assertEqual(row["user"], "小明")

    def test_transcript_is_skipped_without_a_local_whisper(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(douyin.transcribe(Path("."), "douyin/x.mp4")["text"], "")

    def test_transcript_gives_up_before_spending_a_second_on_whisper(self):
        with patch.dict(
            os.environ,
            {"OPENFISH_QQ_WHISPER_BIN": "/bin/false", "OPENFISH_QQ_WHISPER_MODEL": "model"},
            clear=True,
        ):
            result = douyin.transcribe(Path("."), "douyin/x.mp4", time.monotonic())
        self.assertEqual(result["text"], "")
        self.assertTrue(result["truncated"])


class DouyinReplyIsOptIn(unittest.TestCase):
    def test_reply_refuses_without_the_environment_switch(self):
        with patch.dict(os.environ, {"OPENFISH_DOUYIN_COOKIE": "sessionid=1"}, clear=True):
            with self.assertRaises(ValueError):
                douyin.reply(Path("."), "personal", "7254338682704891151", "1", "你好")


SCRIPT = """
import json, tempfile
from pathlib import Path
from openfish import linux_tools, tools
from openfish.store import connect, initialize, settings

linux_tools.register_all()
print("SPEC", sorted(name for name in tools.SPEC if name.startswith("douyin")))
root = Path(tempfile.mkdtemp()) / "state"
initialize(root)
linux_tools.initialize(root)
with connect(root) as db:
    print("TOOLS", [name for name in settings(db)["tools"] if name.startswith("douyin")])
"""


@unittest.skipUnless(os.name != "nt", "Linux tool registration")
class DouyinRegistration(unittest.TestCase):
    def run_script(self, **extra):
        env = dict(os.environ)
        env.pop("OPENFISH_DOUYIN_ALLOW_REPLY", None)
        env.pop("OPENFISH_DOUYIN_COOKIE", None)
        env.update(extra)
        done = subprocess.run(
            [sys.executable, "-c", SCRIPT],
            capture_output=True,
            text=True,
            cwd=str(Path(__file__).resolve().parents[1]),
            env=env,
            timeout=180,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_read_tools_are_registered_and_enabled(self):
        out = self.run_script()
        self.assertIn("SPEC ['douyin_comments', 'douyin_video']", out)
        self.assertIn("TOOLS ['douyin_comments', 'douyin_video']", out)

    def test_reply_stays_off_until_the_environment_allows_it(self):
        out = self.run_script(OPENFISH_DOUYIN_ALLOW_REPLY="1", OPENFISH_DOUYIN_COOKIE="sessionid=1")
        self.assertIn("douyin_reply", out.split("SPEC", 1)[1].split("TOOLS", 1)[0])
        self.assertNotIn("douyin_reply", out.split("TOOLS", 1)[1])


class DouyinIntent(unittest.TestCase):
    """A Douyin link has to reach the tool instead of being answered from memory."""

    def test_a_douyin_link_asks_for_the_video_tool(self):
        for text in (
            "你能看这个视频吗https://v.douyin.com/ZIANqR7qlis/ G@I.II 07/13 :3pm SYM:/",
            "https://www.douyin.com/video/7254338682704891151",
            "看看这个 https://www.iesdouyin.com/share/video/7254338682704891151/?region=CN",
            "https://www.douyin.com/?modal_id=7254338682704891151",
        ):
            self.assertTrue(core._needs_video(text), text)

    def test_ordinary_chat_is_not_a_video_request(self):
        for text in ("我今天加班到现在好累啊", "抖音上最近流行什么", "帮我读一下 admin.key", ""):
            self.assertFalse(core._needs_video(text), text)


TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class FakePictureClient:
    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url):
        return FakeResponse(content=TINY_PNG)


class DouyinPictures(unittest.TestCase):
    def test_the_pictures_of_an_image_post_are_saved_as_jpeg(self):
        with tempfile.TemporaryDirectory() as tmp:
            async def download(url, target, *args, **kwargs):
                Path(target).write_bytes(TINY_PNG)
                return len(TINY_PNG)
            with patch.dict(os.environ, {"OPENFISH_WORKSPACE": tmp}), patch.object(
                douyin, "_download_public", download
            ):
                saved = douyin.pictures(Path(tmp), {"aweme_id": "1", "images": ["https://x/1.webp"]})
            self.assertTrue((Path(tmp) / "douyin/1/image_01.jpg").is_file())
        self.assertEqual(saved, ["douyin/1/image_01.jpg"])

    def test_a_post_without_pictures_saves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"OPENFISH_WORKSPACE": tmp}):
                self.assertEqual(douyin.pictures(Path(tmp), {"aweme_id": "1", "images": []}), [])


class DouyinMediaBoundary(unittest.TestCase):
    def test_a_redirect_to_a_private_address_is_rejected(self):
        class Redirect:
            status = 302
            headers = {"Location": "https://127.0.0.1/private"}
            url = "https://media.example/video"
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False

        class Session:
            calls = 0
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def get(self, *args, **kwargs):
                self.calls += 1
                return Redirect()

        client = Session()
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            douyin.aiohttp, "ClientSession", return_value=client
        ), patch.object(douyin.aiohttp, "TCPConnector"):
            target = Path(tmp) / "media"
            with self.assertRaises(ValueError):
                asyncio.run(douyin._download_public("https://media.example/video", target, 100))
            self.assertFalse(target.exists())
            self.assertEqual(client.calls, 1)

    @unittest.skipIf(os.name == "nt", "Symlink creation requires Windows privileges")
    def test_media_cannot_escape_the_workspace_through_a_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            work, outside = base / "work", base / "outside"
            work.mkdir(); outside.mkdir()
            (work / "douyin").symlink_to(outside, target_is_directory=True)
            with patch.dict(os.environ, {"OPENFISH_WORKSPACE": str(work)}):
                with self.assertRaises(ValueError):
                    douyin._item_path(base, "123")


class DouyinImagePost(unittest.TestCase):
    def test_an_image_post_is_described_without_the_video_pipeline(self):
        info = {
            "aweme_id": "1",
            "images": ["https://x/1.webp"],
            "duration_ms": 0,
            "play_url": "https://x/v.mp4",
        }

        async def run():
            with patch.object(douyin, "detail", return_value=info), patch.object(
                douyin, "pictures", return_value=["douyin/1/image_01.jpg"]
            ), patch.object(
                douyin, "describe", new=AsyncMock(return_value={"douyin/1/image_01.jpg": "一张图"})
            ), patch.object(douyin, "download") as download:
                out = await linux_tools.douyin_video(
                    Path("."), "personal", linux_tools.DouyinWatch(url="https://v.douyin.com/x/")
                )
            return out, download

        out, download = asyncio.run(run())
        self.assertEqual(out["frames"], ["douyin/1/image_01.jpg"])
        self.assertEqual(out["captions"], {"douyin/1/image_01.jpg": "一张图"})
        self.assertEqual(out["transcript"]["text"], "")
        self.assertNotIn("file", out)
        download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
