import concurrent.futures
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import httpx


@unittest.skipUnless(os.name == "posix", "Linux launcher process recovery")
class RestartCase(unittest.TestCase):
    def test_commit_then_process_loss_no_replay(self):
        entered = threading.Event()
        release = threading.Event()
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["content-length"])))
                requests.append(data["messages"][-1]["role"])
                entered.set()
                release.wait(8)
                try:
                    self.send_error(503)
                except OSError:
                    pass

        wire = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(wire.server_close)
        self.addCleanup(wire.shutdown)
        self.addCleanup(release.set)
        threading.Thread(target=wire.serve_forever, daemon=True).start()
        with (
            tempfile.TemporaryDirectory() as tmp,
            httpx.Client(trust_env=False, timeout=8) as c,
        ):
            root = Path(tmp)
            profile = root / "fixture.json"
            profile.write_text(
                json.dumps(
                    {
                        "fixture": {
                            "url": f"http://127.0.0.1:{wire.server_port}/v1",
                            "model": "wait",
                            "tasks": ["chat"],
                            "input_limit": 16000,
                            "output_limit": 256,
                            "input_rate": 0,
                            "output_rate": 0,
                            "fixed_cap": 0,
                            "functions": True,
                        }
                    }
                )
            )
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            base = f"http://127.0.0.1:{port}/api/"
            env = {k: v for k, v in os.environ.items() if not k.startswith("OPENFISH_")}
            env.update(
                OPENFISH_STATE=str(root),
                OPENFISH_PROFILES=str(profile),
                OPENFISH_PORT=str(port),
            )

            @contextmanager
            def service():
                project = Path(__file__).resolve().parents[1]
                proc = subprocess.Popen(
                    [str(project / "run.sh")],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    for _ in range(100):
                        try:
                            if c.get(base + "../health").is_success:
                                break
                        except httpx.HTTPError:
                            pass
                        time.sleep(0.05)
                    else:
                        raise RuntimeError("Startup timeout")
                    yield proc
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait(8)

            with service() as child:
                h = {"Authorization": "Bearer " + (root / "chat.key").read_text()}
                a = {"Authorization": "Bearer " + (root / "admin.key").read_text()}
                cfg = c.get(base + "admin", headers=a).json()["settings"]
                cfg["tools"] = ["memory_add"]
                c.put(base + "admin/settings", headers=a, json=cfg).raise_for_status()
                result = c.post(
                    base + "chat",
                    headers=h,
                    json={"text": '/tool memory_add {"text":"unique note"}'},
                ).json()
                pid = result["proposal"]["confirmation"]
                cfg["routes"]["chat"] = ["fixture"]
                c.put(base + "admin/settings", headers=a, json=cfg).raise_for_status()
                with concurrent.futures.ThreadPoolExecutor(1) as ex:
                    req = ex.submit(c.post, base + "confirm/" + pid, headers=h)
                    self.assertTrue(entered.wait(6))
                    child.kill()
                    child.wait(5)
                    release.set()
                    try:
                        req.result()
                    except httpx.HTTPError:
                        pass
            with service():
                state = c.get(base + "tasks/" + result["task_id"], headers=h).json()
                self.assertEqual(state["status"], "interrupted")
                self.assertEqual(state["records"][0]["status"], "confirmed")
                self.assertEqual(
                    c.post(base + "confirm/" + pid, headers=h).status_code, 404
                )
                self.assertEqual(
                    [n["body"] for n in c.get(base + "memory", headers=h).json()],
                    ["unique note"],
                )
                self.assertEqual(requests, ["tool"])
