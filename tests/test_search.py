import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from openfish import linux_tools, tavily, tools
from openfish.linux_tools import WebSearch
from openfish.store import connect, initialize


PAYLOAD = {
    "query": "python asyncio",
    "answer": "A synthesized answer.",
    "results": [
        {"title": "Real", "url": "https://example.com/a", "content": "Body A", "score": 0.9},
        {"title": "Insecure", "url": "http://evil.example/b", "content": "Body B", "score": 0.5},
        {"title": "Second", "url": "https://example.org/c", "content": "Body C", "score": 0.4},
    ],
}


class SearchFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "state"
        initialize(self.root)
        self.seen = {}

    async def fake_post(self, url, hosts, payload, **kwargs):
        self.seen.update(
            {"url": url, "hosts": hosts, "payload": payload, "kwargs": kwargs}
        )
        return PAYLOAD

    def audit_events(self):
        with connect(self.root) as db:
            return [r[0] for r in db.execute("SELECT event FROM audit")]


class TavilyBackend(SearchFixture):
    async def test_search_normalizes_and_drops_non_https(self):
        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", self.fake_post):
                out = await tavily.search("python asyncio")
        self.assertEqual(out["provider"], "tavily")
        self.assertEqual(
            [r["url"] for r in out["results"]],
            ["https://example.com/a", "https://example.org/c"],
        )
        self.assertEqual(
            out["sources"][0], {"title": "Real", "url": "https://example.com/a"}
        )
        self.assertEqual(out["answer"], "A synthesized answer.")

    async def test_request_targets_the_fixed_endpoint_only(self):
        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", self.fake_post):
                await tavily.search("q")
        self.assertEqual(self.seen["url"], tavily.ENDPOINT)
        self.assertEqual(self.seen["hosts"], {tavily.HOST})
        self.assertEqual(
            self.seen["kwargs"]["headers"]["Authorization"], "Bearer tvly-test"
        )

    async def test_answer_and_raw_content_are_off_by_default(self):
        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", self.fake_post):
                await tavily.search("q")
        payload = self.seen["payload"]
        self.assertFalse(payload["include_answer"])
        self.assertFalse(payload["include_raw_content"])
        self.assertFalse(payload["include_images"])

    async def test_news_topic_carries_the_day_window(self):
        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", self.fake_post):
                await tavily.search("q", topic="news", days=3)
        self.assertEqual(self.seen["payload"]["topic"], "news")
        self.assertEqual(self.seen["payload"]["days"], 3)

    async def test_missing_key_is_reported_not_guessed(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPENFISH_TAVILY_KEY", None)
            self.assertFalse(tavily.configured())
            with self.assertRaises(LookupError):
                await tavily.search("q")


class WebSearchTool(SearchFixture):
    async def test_tool_prefers_the_configured_backend(self):
        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", self.fake_post):
                out = await linux_tools.web_search(
                    self.root, "personal", WebSearch(query="q")
                )
        self.assertEqual(out["provider"], "tavily")
        self.assertIn("web_search_tavily", self.audit_events())

    async def test_state_root_may_be_a_plain_string(self):
        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", self.fake_post):
                out = await linux_tools.web_search(
                    str(self.root), "personal", WebSearch(query="q")
                )
        self.assertEqual(out["provider"], "tavily")
        self.assertIn("web_search_tavily", self.audit_events())

    async def test_audit_failure_does_not_discard_the_result(self):
        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", self.fake_post), patch.object(
                linux_tools, "record", side_effect=OSError("read-only state")
            ):
                out = await linux_tools.web_search(
                    self.root, "personal", WebSearch(query="q")
                )
        self.assertEqual(out["provider"], "tavily")
        self.assertTrue(out["results"])

    async def test_audit_records_the_backend_but_not_the_query(self):
        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", self.fake_post):
                await linux_tools.web_search(
                    self.root, "personal", WebSearch(query="a-secret-phrase")
                )
        with connect(self.root) as db:
            detail = db.execute(
                "SELECT detail FROM audit WHERE event='web_search_tavily'"
            ).fetchone()
            everything = db.execute("SELECT event,detail FROM audit").fetchall()
        self.assertEqual(detail[0], "")
        self.assertNotIn("a-secret-phrase", str(everything))

    async def test_falls_back_when_the_backend_fails(self):
        async def boom(*args, **kwargs):
            raise OSError("backend down")

        async def fallback(query):
            return {"provider": "duckduckgo", "answer": "", "results": [], "sources": []}

        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", boom), patch.object(
                linux_tools, "_duckduckgo", fallback
            ):
                out = await linux_tools.web_search(
                    self.root, "personal", WebSearch(query="q")
                )
        self.assertEqual(out["provider"], "duckduckgo")
        self.assertIn("web_search_duckduckgo", self.audit_events())

    async def test_unreachable_backends_are_reported_explicitly(self):
        async def boom(*args, **kwargs):
            raise OSError("backend down")

        with patch.dict(os.environ, {"OPENFISH_TAVILY_KEY": "tvly-test"}):
            with patch.object(tavily, "post_json", boom), patch.object(
                linux_tools, "_duckduckgo", boom
            ):
                out = await linux_tools.web_search(
                    self.root, "personal", WebSearch(query="q")
                )
        self.assertIn("error", out)
        self.assertIn("No search backend is reachable", out["error"])
        self.assertEqual(out["results"], [])
        self.assertEqual(out["sources"], [])


class PostJsonGuard(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_unapproved_host(self):
        with self.assertRaises(ValueError):
            await tools.post_json("https://evil.example/search", {"api.tavily.com"}, {})

    async def test_rejects_plain_http(self):
        with self.assertRaises(ValueError):
            await tools.post_json("http://api.tavily.com/search", {"api.tavily.com"}, {})

    async def test_rejects_embedded_credentials(self):
        with self.assertRaises(ValueError):
            await tools.post_json(
                "https://user:pw@api.tavily.com/search", {"api.tavily.com"}, {}
            )


class WebSearchArguments(unittest.TestCase):
    def test_rejects_out_of_range_results(self):
        with self.assertRaises(ValidationError):
            WebSearch(query="q", max_results=99)

    def test_rejects_unknown_topic(self):
        with self.assertRaises(ValidationError):
            WebSearch(query="q", topic="sports")

    def test_defaults_match_the_tool_contract(self):
        args = WebSearch(query="q")
        self.assertEqual(args.max_results, 5)
        self.assertEqual(args.depth, "basic")
        self.assertEqual(args.topic, "general")
        self.assertFalse(args.include_answer)


if __name__ == "__main__":
    unittest.main()
