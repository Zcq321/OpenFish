import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from openfish import qq_official
from openfish.store import initialize


class QQOfficialTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = initialize(Path(folder))
        qq_official.initialize(self.root)
        self.bot = qq_official.OfficialBot(self.root, {}, "100", "fixture")
        self.bot.send = AsyncMock()

    async def test_pairing_required_one_time_and_deduplicated(self):
        with patch("openfish.core.chat", new_callable=AsyncMock) as chat:
            chat.return_value = {"reply": "鱼鱼收到"}
            await self.bot.handle("unpaired", "1", "test", False)
            chat.assert_not_called()
            self.bot.send.assert_not_called()

            code = qq_official.issue_pairing(self.root, "100")["code"]
            await self.bot.handle("owner", "2", "/pair " + code, False)
            await self.bot.handle("other", "3", "/pair " + code, False)
            self.assertEqual(qq_official.recipient(self.root, "personal", "100"), "owner")
            self.assertEqual(self.bot.send.await_count, 1)
            await self.bot.handle("owner", "4", "test", False)
            await self.bot.handle("owner", "4", "test", False)
            chat.assert_awaited_once_with(self.root, {}, "personal", "test")
            self.bot.send.assert_awaited_with("owner", "鱼鱼收到", mid="4", seq=1)

    async def test_private_event_shape_and_path_safety(self):
        data = {"author": {"user_openid": "owner"}, "id": "msg", "content": " /status "}
        self.assertEqual(qq_official.chat_event({"t": "C2C_MESSAGE_CREATE", "d": data}),
                         ("owner", "msg", "/status", ()))
        self.assertIsNone(qq_official.chat_event({"t": "GROUP_AT_MESSAGE_CREATE", "d": data}))
        data["author"]["user_openid"] = "../group"
        self.assertIsNone(qq_official.chat_event({"t": "C2C_MESSAGE_CREATE", "d": data}))

    async def test_passive_message_api_payload(self):
        self.bot.api = AsyncMock(return_value={"id": "receipt"})
        result = await qq_official.OfficialBot.send(self.bot, "owner", "reply", mid="incoming", seq=2)
        self.bot.api.assert_awaited_once_with("POST", "/v2/users/owner/messages",
                                             {"content": "reply", "msg_type": 0, "msg_id": "incoming", "msg_seq": 2})
        self.assertEqual(result["message_id"], "receipt")



    async def test_voice_format_and_upload(self):
        self.bot.api = AsyncMock(side_effect=[{"file_info":"media"}, {"id":"accepted"}])
        with self.assertRaises(ValueError):
            await qq_official.OfficialBot.send(self.bot, "owner", mid="in", voice=b"ordinary audio file")
        await qq_official.OfficialBot.send(self.bot, "owner", mid="in", voice=b"\x02#!SILK_V3audio")
        upload, message = self.bot.api.await_args_list
        self.assertEqual(upload.args[2]["file_type"], 3)
        self.assertEqual(message.args[2], {"msg_type":7,"media":{"file_info":"media"},"msg_id":"in","msg_seq":1})

    async def test_paired_qq_can_receive_vision_and_silk(self):
        from openfish import qq_media
        code = qq_official.issue_pairing(self.root, "100")["code"]
        self.assertTrue(qq_official.redeem_pairing(self.root, "100", "owner", code))
        event = {"t":"C2C_MESSAGE_CREATE","d":{"author":{"user_openid":"owner"},"id":"pic","attachments":[{"content_type":"image/jpeg"}]}}
        with patch.object(qq_media,"image_input",new_callable=AsyncMock,return_value="data:image/jpeg;base64,eA=="), patch("openfish.core.chat",new_callable=AsyncMock,return_value={"reply":"看到了"} ) as chat:
            await self.bot.handle(*qq_official.chat_event(event))
            self.assertEqual(chat.await_args.kwargs["task"],"vision")
            self.assertIn("image/jpeg",chat.await_args.kwargs["image"])
        self.bot.send.assert_awaited_with("owner", "看到了", mid="pic", seq=1)
        with patch.object(qq_media,"speak",new_callable=AsyncMock,return_value=b"\x02#!SILK_V3audio"), patch("openfish.core.chat",new_callable=AsyncMock,return_value={"reply":"可以"} ) as chat:
            await self.bot.handle("owner","voice","",({"content_type":"voice","asr_refer_text":"/new"},))
            self.assertEqual(chat.await_args.args[3],"【QQ 语音转写】/new")
            self.bot.send.assert_awaited_with("owner",mid="voice",voice=b"\x02#!SILK_V3audio")

    def test_attachment_kinds(self):
        from openfish import qq_media
        self.assertEqual(qq_media.attachment_kind({"content_type": "application/octet-stream", "filename": "2048.html"}), "file")
        self.assertEqual(qq_media.attachment_kind({"content_type": "text/html", "filename": "2048.html"}), "file")
        self.assertEqual(qq_media.attachment_kind({"filename": "notes.md"}), "file")
        self.assertEqual(qq_media.attachment_kind({"filename": "tool.exe"}), "")
        self.assertEqual(qq_media.attachment_kind({"content_type": "image/png", "filename": "a.png"}), "image")
        self.assertEqual(qq_media.attachment_kind({"content_type": "voice", "filename": "a.silk"}), "voice")

    async def test_paired_qq_accepts_a_common_file(self):
        from openfish import qq_media
        code = qq_official.issue_pairing(self.root, "100")["code"]
        self.assertTrue(qq_official.redeem_pairing(self.root, "100", "owner", code))
        part = {"content_type": "application/octet-stream", "filename": "2048.html", "size": 16,
                "url": "https://multimedia.nt.qq.com.cn/download"}
        with patch.dict(os.environ, {"OPENFISH_WORKSPACE": str(self.root / "ws")}), \
                patch.object(qq_media, "download", new_callable=AsyncMock, return_value=b"<html>hi</html>"), \
                patch("openfish.core.chat", new_callable=AsyncMock, return_value={"reply": "收到"}) as chat:
            await self.bot.handle("owner", "file", "", (part,))
            prompt = chat.await_args.args[3]
            self.assertIn("inbox/2048.html", prompt)
            self.assertIn("15 字节", prompt)
            self.assertEqual((self.root / "ws" / "inbox" / "2048.html").read_bytes(), b"<html>hi</html>")
        self.bot.send.assert_awaited_with("owner", "收到", mid="file", seq=1)

    async def test_oversized_and_unknown_files_are_refused(self):
        from openfish import qq_media
        code = qq_official.issue_pairing(self.root, "100")["code"]
        self.assertTrue(qq_official.redeem_pairing(self.root, "100", "owner", code))
        big = {"filename": "backup.zip", "size": 30 * 1024 * 1024, "url": "https://multimedia.nt.qq.com.cn/big"}
        odd = {"filename": "tool.exe", "url": "https://multimedia.nt.qq.com.cn/odd"}
        with patch.dict(os.environ, {"OPENFISH_WORKSPACE": str(self.root / "ws")}), \
                patch.object(qq_media, "download", new_callable=AsyncMock) as download, \
                patch("openfish.core.chat", new_callable=AsyncMock) as chat:
            await self.bot.handle("owner", "big", "", (big,))
            await self.bot.handle("owner", "odd", "", (odd,))
            download.assert_not_awaited()
            chat.assert_not_awaited()
            self.assertFalse((self.root / "ws" / "inbox").exists())
        self.assertIn("20 MB", self.bot.send.await_args_list[0].args[1])
        self.assertIn("常见文件", self.bot.send.await_args_list[1].args[1])

    async def test_media_redirect_does_not_carry_qq_token(self):
        from openfish import qq_media

        class Response:
            content_length = 4

            def __init__(self, status, headers):
                self.status, self.headers = status, headers
                self.content = self

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            def raise_for_status(self):
                assert self.status == 200

            async def iter_chunked(self, _size):
                yield b"data"

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            def get(self, url, *, allow_redirects, headers):
                requests.append((url, dict(headers)))
                if len(requests) == 1:
                    return Response(302, {"Location": "https://example.qpic.cn/file"})
                return Response(200, {})

        requests = []
        token = AsyncMock(return_value="fixture-token")
        with patch.object(qq_media.aiohttp, "ClientSession", return_value=Session()):
            data = await qq_media.download("https://multimedia.nt.qq.com.cn/download",
                                           qq_media.QQ_CDN, 100, media_token=token)
        self.assertEqual(data, b"data")
        self.assertEqual(requests[0][1]["Authorization"], "QQBot fixture-token")
        self.assertNotIn("Authorization", requests[1][1])
        token.assert_awaited_once()
