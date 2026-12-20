"""Only synthetic keys, mock transports and explicit local test endpoints."""

import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
from openfish import catalog as m
from openfish.app import create_app

SPEC = dict(
    vendor="deepseek",
    name="weekend",
    model="test/local",
    tasks=["chat"],
    key="fake-key-only",
    streaming=False,
    functions=False,
    input_limit=8192,
    output_limit=32,
    input_rate=1,
    output_rate=2,
    fixed_cap=0,
)


class Catalog(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.url = "http://127.0.0.1:8746"
        self.path = "/api/admin/providers"
        self.client = self.start()
        self.h = {
            "Authorization": "Bearer " + (self.root / "admin.key").read_text(),
            "Origin": self.url,
        }

    def start(self):
        return self.enterContext(
            TestClient(
                create_app(self.root), base_url=self.url, client=("127.0.0.1", 1001)
            )
        )

    def save(self, **kw):
        return self.client.put(self.path, json=SPEC | kw, headers=self.h)

    def listing(self, **kw):
        return self.client.post(
            self.path + "/list", json={"vendor": "deepseek"} | kw, headers=self.h
        )

    def test_redaction_retention_and_restart(self):
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(
            self.save(retain="weekend", model="manual", key="").status_code, 200
        )
        self.assertEqual(
            self.save(retain="weekend", vendor="router", key="").status_code, 409
        )
        self.assertEqual(
            self.listing(vendor="router", retain="weekend").status_code, 409
        )
        for path in (self.path, "/api/admin"):
            self.assertNotIn(SPEC["key"], self.client.get(path, headers=self.h).text)
        self.assertNotIn(
            SPEC["key"].encode(), (self.root / "openfish.sqlite").read_bytes()
        )
        if os.name != "nt":
            self.assertEqual(
                (self.root / "providers.private").stat().st_mode & 0o777, 0o600
            )
        # Reopen without another lifespan, using the same vault parser.
        items = {}
        m.read_vault(self.root, items)
        p = items["weekend"]
        self.assertEqual(p.model, "manual")
        self.assertEqual(p._auth.get_secret_value(), SPEC["key"])
        self.assertNotIn(SPEC["key"], repr(p))

    def test_only_local_admin_and_fixed_destination(self):
        for h in (
            {"Origin": "http://localhost:8746"},
            {"Authorization": "Bearer " + (self.root / "chat.key").read_text()},
        ):
            self.assertEqual(
                self.client.put(self.path, json=SPEC, headers=self.h | h).status_code,
                403,
            )
        for address in (
            "https://127.0.0.1",
            "https://example.com/v1?model=x",
            "https://example.com/v1#fragment",
            "http://127.0.0.1:8000/v1",
            "https://example.com/../v1",
            "https://localhost/v1",
        ):
            self.assertEqual(self.save(vendor="custom", base=address).status_code, 422)
        self.assertEqual(
            self.listing(key=(self.root / "chat.key").read_text()).status_code, 422
        )
        self.assertEqual(self.save(input_rate=0, output_rate=0).status_code, 422)

    def test_live_directory_and_error_sanitization(self):
        calls = []

        async def reply(req):
            calls.append(req)
            if len(calls) == 1:
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"id": v}
                            for v in ("A", "B", "A", SPEC["key"], "bad control")
                        ]
                    },
                )
            if len(calls) == 2:
                return httpx.Response(
                    200, json={"output": {"models": [{"model": "fixture"}]}}
                )
            if len(calls) == 3:
                return httpx.Response(
                    302, headers={"Location": "https://other.example/"}
                )
            if len(calls) == 4:
                return httpx.Response(200, json={"data": ["x" * 4194304]})
            return httpx.Response(401, text=SPEC["key"])

        async def send(transport, req):
            return await reply(req)

        with patch.object(m.Pinned, "handle_async_request", send):
            self.assertEqual(self.save().status_code, 200)
            self.assertEqual(self.listing(retain="weekend").json()["ids"], ["A", "B"])
            self.assertEqual(calls[0].headers["Authorization"], "Bearer " + SPEC["key"])
            self.assertEqual(str(calls[0].url), "https://api.deepseek.com/models")
            self.assertEqual(
                self.listing(vendor="beijing", space="ws-abc").json()["ids"],
                ["fixture"],
            )
            self.assertEqual(
                str(calls[1].url),
                "https://ws-abc.cn-beijing.maas.aliyuncs.com/api/v1/models",
            )
            for _ in range(6):
                r = self.listing()
                self.assertEqual(r.status_code, 502)
                self.assertNotIn(SPEC["key"], r.text)
            self.assertEqual(self.listing().status_code, 429)
            self.assertEqual(len(calls), 8)
            self.assertTrue(
                all(req.method == "GET" and not req.url.query for req in calls)
            )

    def test_route_guard(self):
        self.assertTrue(self.save().is_success)
        settings = self.client.get("/api/admin", headers=self.h).json()["settings"]
        settings["routes"]["chat"] = ["weekend", "mock"]
        self.assertTrue(
            self.client.put(
                "/api/admin/settings", headers=self.h, json=settings
            ).is_success
        )
        self.assertEqual(
            self.client.delete(self.path + "/weekend", headers=self.h).status_code, 409
        )
        self.assertEqual(self.save(retain="weekend", tasks=["vision"]).status_code, 409)
        settings["routes"]["chat"] = ["mock"]
        self.assertTrue(
            self.client.put(
                "/api/admin/settings", headers=self.h, json=settings
            ).is_success
        )
        self.assertTrue(
            self.client.delete(self.path + "/weekend", headers=self.h).is_success
        )


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_pinned_host_sni_and_mixed_dns(self):
        sent = []

        async def capture(transport, request):
            sent.append(
                (
                    request.url.host,
                    request.headers["host"],
                    request.extensions["sni_hostname"],
                )
            )
            return httpx.Response(200, json={"data": []})

        answers = [(0, 0, 0, "", ("1.1.1.1", 443))]
        async with m.client("https://fixture.example/v1", m.SecretStr("")) as client:
            with (
                patch.object(
                    asyncio.get_running_loop(), "getaddrinfo", return_value=answers
                ),
                patch.object(httpx.AsyncHTTPTransport, "handle_async_request", capture),
            ):
                await client.get("https://fixture.example/v1/models")
                answers.append((0, 0, 0, "", ("127.0.0.1", 443)))
                for url in (
                    "https://fixture.example/v1/models",
                    "https://other.example/v1/models",
                ):
                    with self.assertRaises(ValueError):
                        await client.get(url)
        self.assertEqual(sent, [("1.1.1.1", "fixture.example", "fixture.example")])
