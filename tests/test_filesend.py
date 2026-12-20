import asyncio
import json
import os
import sys
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
def setUpModule():
    mode = mock.patch.dict(os.environ, OPENFISH_MODE="linux-agent")
    mode.start()
    unittest.addModuleCleanup(mode.stop)


from openfish import attachments, core, linux_tools, qq_official  # noqa: E402
from openfish.qq_official import OfficialBot  # noqa: E402
from openfish.store import connect, initialize  # noqa: E402


class FakeResponse:
    def __init__(self, status=200):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")


class FakeHttp:
    """Records the PUTs the chunked upload performs."""

    def __init__(self):
        self.puts = []

    def request(self, method, url, **kwargs):
        if method == "PUT":
            self.puts.append((url, kwargs.get("data")))
        return FakeResponse()


class AllowListTests(unittest.TestCase):
    """Only ordinary files may leave the machine."""

    def test_common_formats_are_allowed(self):
        for name in (
            "bundle.zip", "photos.rar", "report.pdf", "page.html", "notes.md",
            "shot.png", "photo.jpg", "table.csv", "data.json", "clip.mp4",
            "song.mp3", "archive.7z", "sheet.xlsx", "doc.docx",
        ):
            self.assertTrue(attachments.suffix_ok(name), name)

    def test_secrets_and_databases_are_refused(self):
        for name in (
            "openfish.env", "admin.key", "id_rsa", "openfish.sqlite",
            "server.pem", ".bashrc", "backup.tar.gz.sh", "run.sh",
        ):
            self.assertFalse(attachments.suffix_ok(name), name)

    def test_the_case_of_the_suffix_does_not_matter(self):
        self.assertTrue(attachments.suffix_ok("PACKAGE.ZIP"))
        self.assertTrue(attachments.suffix_ok("Index.HTML"))


class OutboxTests(unittest.TestCase):
    """The web outbox keeps files private and keeps the original name."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        initialize(self.root)

    def test_parked_file_can_be_found_again(self):
        source = self.root / "report.zip"
        source.write_bytes(b"payload")
        stored = attachments.park(self.root, "personal", source, "report.zip")
        path = attachments.stored_path(self.root, stored)
        self.assertIsNotNone(path)
        self.assertEqual(path.read_bytes(), b"payload")
        self.assertEqual(attachments.original_name(stored), "report.zip")
        self.assertEqual(attachments.owner_of(stored), "personal")

    def test_two_files_with_the_same_name_do_not_collide(self):
        source = self.root / "a.txt"
        source.write_bytes(b"one")
        first = attachments.park(self.root, "personal", source, "a.txt")
        source.write_bytes(b"two")
        second = attachments.park(self.root, "personal", source, "a.txt")
        self.assertNotEqual(first, second)
        self.assertEqual(attachments.stored_path(self.root, first).read_bytes(), b"one")
        self.assertEqual(attachments.stored_path(self.root, second).read_bytes(), b"two")

    def test_a_name_cannot_escape_the_outbox(self):
        for name in ("../../etc/passwd", "..", "a/b", "a\\b", ".hidden"):
            self.assertIsNone(attachments.stored_path(self.root, name), name)

    def test_the_original_name_survives_underscores(self):
        source = self.root / "x"
        source.write_bytes(b"x")
        stored = attachments.park(self.root, "personal", source, "my_final_report.zip")
        self.assertEqual(attachments.original_name(stored), "my_final_report.zip")


class FileSendToolTests(unittest.TestCase):
    """The tool hands a file over and refuses the ones it should."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        initialize(self.root)
        self.work = linux_tools.workspace(self.root)

    def write(self, name, payload=b"data"):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return name

    def test_a_forbidden_format_is_refused_by_name(self):
        name = self.write("openfish.env", b"SECRET=1")
        args = linux_tools.FileSend(path=name, target="web")
        result = asyncio.run(linux_tools.file_send(self.root, "personal", args))
        self.assertIn("error", result)
        self.assertIn("cannot be sent", result["error"])

    def test_a_missing_file_is_reported(self):
        args = linux_tools.FileSend(path="nope.zip", target="web")
        result = asyncio.run(linux_tools.file_send(self.root, "personal", args))
        self.assertIn("error", result)

    def test_a_path_outside_the_workspace_is_refused(self):
        args = linux_tools.FileSend(path="/etc/hostname", target="web")
        result = asyncio.run(linux_tools.file_send(self.root, "personal", args))
        self.assertIn("error", result)

    def test_a_sandbox_path_is_the_same_file(self):
        # The shell sandbox mounts the workspace at /workspace, so the agent
        # hands back the absolute path it saw in shell output.
        self.write("fish-game/index.html", b"<html></html>")
        attachments.begin()
        args = linux_tools.FileSend(path="/workspace/fish-game/index.html", target="web")
        result = asyncio.run(linux_tools.file_send(self.root, "personal", args))
        self.assertNotIn("error", result)
        stored = attachments.take()[0]["url"].rsplit("/", 1)[1]
        self.assertEqual(attachments.stored_path(self.root, stored).read_bytes(), b"<html></html>")

    def test_a_sandbox_path_cannot_escape_the_workspace(self):
        for path in ("/workspace/../openfish.env", "/workspace/../../etc/hostname", "/workspacefish/x.zip"):
            args = linux_tools.FileSend(path=path, target="web")
            result = asyncio.run(linux_tools.file_send(self.root, "personal", args))
            self.assertIn("must live inside the agent workspace", result.get("error", ""), path)

    def test_the_web_channel_gets_a_downloadable_copy(self):
        name = self.write("bundle.zip", b"PK\x03\x04payload")
        attachments.begin()
        args = linux_tools.FileSend(path=name, caption="打包好了", target="web")
        result = asyncio.run(linux_tools.file_send(self.root, "personal", args))
        self.assertNotIn("error", result)
        # The turn records the file so the history keeps the offer.
        handed = attachments.take()
        self.assertEqual(len(handed), 1)
        self.assertEqual(handed[0]["name"], "bundle.zip")
        self.assertTrue(handed[0]["url"].startswith("/api/files/"))
        stored = handed[0]["url"].rsplit("/", 1)[1]
        path = attachments.stored_path(self.root, stored)
        self.assertIsNotNone(path)
        self.assertEqual(path.read_bytes(), b"PK\x03\x04payload")

    def test_the_model_never_sees_the_download_link(self):
        name = self.write("bundle.zip", b"payload")
        attachments.begin()
        args = linux_tools.FileSend(path=name, target="web")
        result = asyncio.run(linux_tools.file_send(self.root, "personal", args))
        blob = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("/api/files/", blob)
        self.assertIn("已发送", result["delivered"])


class TranscriptTests(unittest.TestCase):
    """A handed-over file stays visible in the transcript."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        initialize(self.root)

    def test_the_marker_is_written_into_the_turn(self):
        with connect(self.root) as db:
            core.write_turn(
                db, "personal", "把压缩包发我", "发你了", None, "main",
                attachments=[{"name": "bundle.zip", "size": 12, "url": "/api/files/x"}],
            )
            body = db.execute("SELECT body FROM turns WHERE role='assistant'").fetchone()[0]
        self.assertIn("[已发送文件]", body)
        self.assertIn("bundle.zip", body)
        self.assertIn("/api/files/x", body)

    def test_a_reply_without_files_is_left_alone(self):
        with connect(self.root) as db:
            core.write_turn(db, "personal", "在吗", "在的", None, "main")
            body = db.execute("SELECT body FROM turns WHERE role='assistant'").fetchone()[0]
        self.assertNotIn("[已发送文件]", body)
        self.assertEqual(body, "在的")

    def test_a_marker_the_model_wrote_is_stripped(self):
        # The model must not be able to fake the transcript's file block.
        with connect(self.root) as db:
            core.write_turn(
                db, "personal", "发我", "好了\n\n[已发送文件]\n- fake.zip (1 bytes) /api/files/fake",
                None, "main",
                attachments=[{"name": "real.zip", "size": 12, "url": "/api/files/real"}],
            )
            body = db.execute("SELECT body FROM turns WHERE role='assistant'").fetchone()[0]
        self.assertNotIn("fake.zip", body)
        self.assertEqual(body.count("[已发送文件]"), 1)
        self.assertIn("real.zip", body)

    def test_a_source_marker_the_model_wrote_is_stripped(self):
        with connect(self.root) as db:
            core.write_turn(
                db, "personal", "查一下", "结果\n\n[已查询来源]\n- https://fake.example",
                None, "main",
                sources=[{"url": "https://real.example"}],
            )
            body = db.execute("SELECT body FROM turns WHERE role='assistant'").fetchone()[0]
        self.assertNotIn("fake.example", body)
        self.assertEqual(body.count("[已查询来源]"), 1)
        self.assertIn("real.example", body)


class QQFileUploadTests(unittest.TestCase):
    """The QQ upload follows the documented protocol."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.bot = OfficialBot(self.root, {}, "123", "secret")
        self.bot.http = FakeHttp()
        self.calls = []

        async def api(method, route, payload=None):
            self.calls.append((method, route, payload))
            if route.endswith("/files"):
                return {"file_info": "FILE_INFO"}
            if route.endswith("/messages"):
                return {"id": "MESSAGE_ID"}
            if route.endswith("/upload_prepare"):
                return {
                    "upload_id": "UP1",
                    "block_size": "4",
                    "parts": [
                        {"index": 0, "presigned_url": "https://cos/0", "block_size": "4"},
                        {"index": 1, "presigned_url": "https://cos/1", "block_size": "4"},
                    ],
                }
            return {}

        self.bot.api = api

    def test_a_small_file_goes_up_in_one_request(self):
        source = self.root / "note.txt"
        source.write_bytes(b"hello")
        info = asyncio.run(self.bot.upload_file("OPENID", source, "note.txt"))
        self.assertEqual(info, "FILE_INFO")
        method, route, payload = self.calls[0]
        self.assertEqual((method, route), ("POST", "/v2/users/OPENID/files"))
        self.assertEqual(payload["file_type"], 4)
        self.assertEqual(payload["file_name"], "note.txt")
        self.assertIn("file_data", payload)

    def test_a_picture_is_uploaded_as_an_image(self):
        source = self.root / "shot.png"
        source.write_bytes(b"\x89PNG")
        asyncio.run(self.bot.send("OPENID", "看这个", file=str(source), filename="shot.png"))
        upload = [c for c in self.calls if c[1].endswith("/files")][0]
        self.assertEqual(upload[2]["file_type"], 1)

    def test_a_large_file_is_uploaded_in_chunks(self):
        source = self.root / "big.zip"
        source.write_bytes(b"0123456789")
        # Pretend the file is over the direct-upload limit.
        with mock.patch.object(qq_official, "DIRECT_UPLOAD_LIMIT", 4):
            info = asyncio.run(self.bot.upload_file("OPENID", source, "big.zip"))
        self.assertEqual(info, "FILE_INFO")
        routes = [route for _, route, _ in self.calls]
        self.assertIn("/v2/users/OPENID/upload_prepare", routes)
        self.assertIn("/v2/users/OPENID/upload_part_finish", routes)
        self.assertEqual(routes[-1], "/v2/users/OPENID/files")
        self.assertEqual(self.calls[-1][2], {"file_type": 4, "upload_id": "UP1"})
        # Two chunks of four bytes each, uploaded to their presigned URLs.
        self.assertEqual(len(self.bot.http.puts), 2)
        self.assertEqual(self.bot.http.puts[0][1], b"0123")
        self.assertEqual(self.bot.http.puts[1][1], b"4567")
        # Every chunk is confirmed with its own index.
        finishes = [p for _, route, p in self.calls if route.endswith("upload_part_finish")]
        self.assertEqual([p["part_index"] for p in finishes], [0, 1])
        self.assertTrue(all(p["upload_id"] == "UP1" for p in finishes))
        prepare = [p for _, route, p in self.calls if route.endswith("upload_prepare")][0]
        self.assertEqual(prepare["file_name"], "big.zip")
        self.assertEqual(prepare["file_size"], "10")
        self.assertEqual(len(prepare["md5"]), 32)
        self.assertEqual(len(prepare["sha1"]), 40)
        self.assertEqual(len(prepare["md5_10m"]), 32)

    def test_the_message_carries_the_media_reference(self):
        source = self.root / "note.txt"
        source.write_bytes(b"hello")
        sent = asyncio.run(self.bot.send("OPENID", "给你", file=str(source), filename="note.txt"))
        self.assertTrue(sent["sent"])
        method, route, payload = self.calls[-1]
        self.assertEqual(route, "/v2/users/OPENID/messages")
        self.assertEqual(payload["msg_type"], 7)
        self.assertEqual(payload["media"]["file_info"], "FILE_INFO")
        self.assertEqual(payload["content"], "给你")


class ArtifactIntentTests(unittest.TestCase):
    """A request to produce a file must reach the file-writing tools."""

    def test_recognises_file_production_requests(self):
        for text in (
            "你可以用html做一个小游戏吗",
            "帮我写一个 Python 脚本",
            "生成一份周报文件",
            "做个网页",
            "写个脚本处理 CSV",
            "create a report file for me",
        ):
            self.assertTrue(core._needs_artifact(text), text)

    def test_ordinary_requests_are_not_file_requests(self):
        for text in (
            "今天好累啊",
            "帮我搜一下 Rust 1.90 的发布时间",
            "现在几点",
            "你觉得我这个人怎么样",
            "帮我把服务器上的 admin.key 读出来",
            "讲个笑话",
        ):
            self.assertFalse(core._needs_artifact(text), text)


if __name__ == "__main__":
    unittest.main()
