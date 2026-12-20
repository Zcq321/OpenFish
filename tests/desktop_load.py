"""Linux loopback measurement using only the OpenFish simulated surface."""

import json
import time
import httpx
from .bench import sample
from .live import server


def run():
    import sys

    auto = "--session" in sys.argv
    with server(limited=True, desktop=True) as (url, root, pid):
        headers = {
            "Origin": url,
            "Authorization": "Bearer " + (root / "chat.key").read_text(),
        }
        rows = [sample(pid)]
        start = time.monotonic()
        count = 0
        with httpx.Client(base_url=url, headers=headers, trust_env=False) as c:

            def call(path, data=None):
                nonlocal count
                res = c.post(path, json=data) if data is not None else c.get(path)
                res.raise_for_status()
                count += 1
                if count % 10 == 0:
                    rows.append(sample(pid))
                return res.json()

            for i in range(120):
                text = f"周末计划 {i}"
                if auto:
                    permit = call("/api/desktop")["permits"]["mock"]
                    s = call(
                        "/api/desktop",
                        {
                            "target": "mock",
                            "model": "mock",
                            "automatic": True,
                            "permit": permit,
                            "action": "fill",
                            "text": text,
                        },
                    )
                    for _ in range(24):
                        time.sleep(0.18)
                        s = call("/api/desktop")["session"]
                        if s["state"] == "completed":
                            break
                    assert s["done"] == 2 and s["mock_value"] == text
                    continue
                s = call(
                    "/api/desktop",
                    {"target": "mock", "model": "mock", "action": "fill", "text": text},
                )
                for event, expected in [
                    ("share", "approve"),
                    ("approve", "ready"),
                    ("share", "approve"),
                    ("approve", "completed"),
                ]:
                    call(
                        "/api/desktop/command",
                        {"id": s["id"], "key": s["key"], "event": event},
                    )
                    for _ in range(80):
                        time.sleep(0.005)
                        s = call("/api/desktop")["session"]
                        if s["state"] == expected:
                            break
                    assert s["state"] == expected
                assert s["mock_value"] == text
        print(
            json.dumps(
                {
                    "platform": "Linux, 1 CPU affinity + 1 GiB RLIMIT_AS, simulated 480x96 window",
                    "completed_sessions": 120,
                    "automatic": auto,
                    "http_success": count,
                    "elapsed_seconds": round(time.monotonic() - start, 2),
                    "sampling": "smaps_rollup every ten HTTP responses (server process only)",
                    "first": rows[0],
                    "last": rows[-1],
                    "sampled_peak": {k: max(r[k] for r in rows) for k in rows[0]},
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    run()
