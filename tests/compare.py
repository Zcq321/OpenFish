"""python -m tests.bench > docs/benchmark.json. Linux + procfs."""

import asyncio
from collections import Counter
import datetime
import json
import os
from pathlib import Path
import platform
import statistics
import time
import httpx
from .live import server


def sample(pid):
    result = {}
    for s in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        if s.startswith(("Pss:", "Rss:")):
            key, value, _ = s.split()
            result[key[:-1].lower() + "_kib"] = int(value)
    return result


async def run_scenario(name, clients, guard, limited, count):
    with server(guard, limited) as (url, root, pid):
        await asyncio.sleep(0.8)
        idle = sample(pid)
        readings = [idle]
        codes = Counter()
        latency = []
        success_latency = []
        queue = asyncio.Queue()
        for i in range(count):
            queue.put_nowait(i)
        headers = {"authorization": "Bearer " + (root / "chat.key").read_text()}
        async with httpx.AsyncClient(
            base_url=url, headers=headers, timeout=15, trust_env=False
        ) as client:

            async def worker():
                while not queue.empty():
                    i = queue.get_nowait()
                    start = time.perf_counter()
                    res = await client.post(
                        "/api/chat", json={"text": f"周末散步计划 {i}"}
                    )
                    elapsed = (time.perf_counter() - start) * 1000
                    latency.append(elapsed)
                    codes[res.status_code] += 1
                    if res.status_code == 200:
                        assert str(i) in res.json()["reply"]
                        success_latency.append(elapsed)
                    else:
                        assert res.status_code == 429

            async def measure():
                while True:
                    readings.append(sample(pid))
                    await asyncio.sleep(0.01)

            watch = asyncio.create_task(measure())
            ticks = lambda: sum(
                map(int, Path(f"/proc/{pid}/stat").read_text().split()[13:15])
            )
            initial_ticks = ticks()
            start = time.perf_counter()
            await asyncio.gather(*(worker() for _ in range(clients)))
            elapsed = time.perf_counter() - start
            watch.cancel()
            try:
                await watch
            except asyncio.CancelledError:
                pass
        readings.append(sample(pid))
        cg = {}
        for k in ("memory.current", "memory.max", "cpu.max"):
            p = Path("/sys/fs/cgroup") / k
            cg[k] = p.read_text().strip() if p.is_file() else None
        return {
            "name": name,
            "requests": count,
            "cpu_seconds": (ticks() - initial_ticks) / os.sysconf("SC_CLK_TCK"),
            "client_concurrency": clients,
            "admission_limit": guard,
            "cpu_affinity_count": len(os.sched_getaffinity(pid)),
            "rlimit_as_bytes": 1024**3 if limited else None,
            "idle": idle,
            "sampled_peak": {k: max(x[k] for x in readings) for k in idle},
            "samples": len(readings),
            "cgroup": cg,
            "codes": dict(codes),
            "seconds": round(elapsed, 3),
            "success_rps": round(codes[200] / elapsed, 2),
            "successful_p50_ms": round(statistics.median(success_latency), 2),
            "successful_p95_ms": round(
                sorted(success_latency)[
                    max(0, (len(success_latency) * 95 + 99) // 100 - 1)
                ],
                2,
            ),
        }


async def main():
    rows = []
    for args in [
        ("single", 1, 8, False, 240),
        ("normal", 4, 8, False, 600),
        ("limited", 4, 8, True, 600),
        ("sustained", 4, 8, True, 2400),
    ]:
        rows.append(await run_scenario(*args))
    print(
        json.dumps(
            {
                "measured_utc": datetime.datetime.now(
                    datetime.timezone.utc
                ).isoformat(),
                "platform": platform.platform(),
                "python": platform.python_version(),
                "provider": "local deterministic mock, 12 ms simulated latency",
                "measurement": "Separate client process, sample server smaps_rollup every ~10ms, 0.8 s idle after readiness. Each scenario starts with fresh state.",
                "cgroup_note": "null means counters unavailable. CPU affinity and virtual address limit constrain the server process only.",
                "scenarios": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
