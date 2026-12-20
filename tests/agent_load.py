"""Loopback native multi-call provider and sustained task benchmark (Linux)."""

import asyncio
import argparse
import collections
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import statistics
import tempfile
import threading
import time
import httpx


@contextmanager
def gateway():
    stats = collections.Counter()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            msgs = req["messages"]
            rounds = sum(1 for m in msgs if m.get("tool_calls"))
            for i, m in enumerate(msgs):
                if m.get("tool_calls"):
                    ids = [x["id"] for x in m["tool_calls"]]
                    got = [
                        x.get("tool_call_id") for x in msgs[i + 1 : i + 1 + len(ids)]
                    ]
                    if got != ids:
                        stats["bad_order"] += 1
                        self.send_error(400)
                        return
            if rounds < 6:
                calls = []
                for i in range(4):
                    cid = f"r{rounds}c{i}"
                    calls.append(
                        {
                            "type": "function",
                            "id": cid,
                            "function": {
                                "name": "memory_search",
                                "arguments": json.dumps({"query": cid}),
                            },
                        }
                    )
                msg = {"content": None, "tool_calls": calls}
                stats["tools"] += len(calls)
            else:
                msg = {"content": "Finished six research steps"}
            stats["rounds"] += 1
            raw = json.dumps(
                {
                    "choices": [{"message": msg}],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 50},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    service = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=service.serve_forever, daemon=True)
    worker.start()
    try:
        yield service.server_port, stats
    finally:
        service.shutdown()
        service.server_close()
        worker.join()


async def measure(seconds):
    from .live import server
    from .bench import sample

    with tempfile.TemporaryDirectory() as tmp, gateway() as (port, stats):
        profile = Path(tmp) / "fixture.json"
        profile.write_text(
            json.dumps(
                {
                    "fixture": {
                        "url": f"http://127.0.0.1:{port}/v1",
                        "model": "offline-fixture",
                        "tasks": ["chat"],
                        "input_limit": 64000,
                        "output_limit": 256,
                        "input_rate": 0,
                        "output_rate": 0,
                        "fixed_cap": 0,
                        "functions": True,
                    }
                }
            )
        )
        with server(8, True, profiles=profile) as (url, root, pid):
            a = {"Authorization": "Bearer " + (root / "admin.key").read_text()}
            h = {"Authorization": "Bearer " + (root / "chat.key").read_text()}
            async with httpx.AsyncClient(
                base_url=url, timeout=60, trust_env=False
            ) as c:
                cfg = (await c.get("/api/admin", headers=a)).json()["settings"]
                cfg["routes"]["chat"] = ["fixture"]
                cfg["tools"] = ["memory_search"]
                (
                    await c.put("/api/admin/settings", headers=a, json=cfg)
                ).raise_for_status()
                idle = sample(pid)
                peaks = idle.copy()

                async def observe():
                    while True:
                        for k, v in sample(pid).items():
                            peaks[k] = max(peaks[k], v)
                        await asyncio.sleep(0.025)

                watch = asyncio.create_task(observe())

                def ticks():
                    return sum(
                        map(int, Path(f"/proc/{pid}/stat").read_text().split()[13:15])
                    )

                cpu = ticks()
                start = time.perf_counter()
                codes = collections.Counter()
                times = []
                try:
                    while not times or time.perf_counter() - start < seconds:
                        t = time.perf_counter()
                        r = await c.post(
                            "/api/chat", headers=h, json={"text": "Collect my notes"}
                        )
                        codes[r.status_code] += 1
                        r.raise_for_status()
                        assert r.json()["reply"] == "Finished six research steps", (
                            r.text
                        )
                        times.append(1000 * (time.perf_counter() - t))
                finally:
                    watch.cancel()
                    await asyncio.gather(watch, return_exceptions=True)
                assert (
                    stats["rounds"] == len(times) * 7
                    and stats["tools"] == len(times) * 24
                    and not stats["bad_order"]
                )
                return {
                    "seconds": round(time.perf_counter() - start, 2),
                    "scope": "one user, one active complex task; 6 rounds x 4 literal read calls + final model response",
                    "requests": len(times),
                    "http": dict(codes),
                    "wire": dict(stats),
                    "cpu_seconds": (ticks() - cpu) / os.sysconf("SC_CLK_TCK"),
                    "p50_ms": round(statistics.median(times), 2),
                    "p95_ms": round(
                        sorted(times)[(len(times) * 95 + 99) // 100 - 1], 2
                    ),
                    "idle": idle,
                    "sampled_peak": peaks,
                    "rss_end_kib": sample(pid)["rss_kib"],
                    "affinity": len(os.sched_getaffinity(pid)),
                    "rlimit_as_bytes": 1024**3,
                    "sqlite_bytes": (root / "openfish.sqlite").stat().st_size,
                }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--seconds", type=int, default=120)
    print(json.dumps(asyncio.run(measure(p.parse_args().seconds)), indent=2))
