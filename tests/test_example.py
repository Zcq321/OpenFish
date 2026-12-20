import tempfile
from pathlib import Path
import unittest
from fastapi.testclient import TestClient
from examples.reading_time import install
from openfish import tools
from openfish.app import create_app


class ExtensionCase(unittest.TestCase):
    def test_local_example_activation_and_validation(self):
        install()
        self.addCleanup(tools.SPEC.pop, "reading_time")
        with self.assertRaises(ValueError):
            install()
        with tempfile.TemporaryDirectory() as name, TestClient(create_app(name)) as c:
            root = Path(name)

            def auth(role):
                return {
                    "Authorization": "Bearer " + (root / (role + ".key")).read_text()
                }

            def ask(args):
                return c.post(
                    "/api/chat",
                    headers=auth("chat"),
                    json={"text": "/tool reading_time " + args},
                )

            dashboard = c.get("/api/admin", headers=auth("admin")).json()
            self.assertIn("reading_time", dashboard["allowed_tools"])
            cfg = dashboard["settings"]
            self.assertNotIn("reading_time", cfg["tools"])
            cfg["tools"] = ["reading_time"]
            c.put(
                "/api/admin/settings", headers=auth("admin"), json=cfg
            ).raise_for_status()
            self.assertIn(
                '"estimated_minutes":3', ask('{"characters":700}').json()["reply"]
            )
            self.assertIn("Invalid tool arguments", ask('{"characters":0}').json()["reply"])
            cfg["tools"] = ["memory_search"]
            c.put(
                "/api/admin/settings", headers=auth("admin"), json=cfg
            ).raise_for_status()
            denied = ask('{"characters":700}').json()
            self.assertIn("was not offered", denied["reply"])
            self.assertNotIn("estimated_minutes", denied["reply"])
