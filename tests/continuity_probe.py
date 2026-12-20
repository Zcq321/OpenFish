"""Real Uvicorn, new temporary state, local mock for timing. psutil belongs to the driver only."""

import argparse
import contextlib
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request

import psutil

ROOT = Path(__file__).resolve().parents[1]


def send(base, root, path, text=None):
    data = json.dumps({"text": text}).encode() if text is not None else None
    headers = {"Content-Type": "application/json"}
    if path != "health":
        headers["Authorization"] = "Bearer " + (root / "chat.key").read_text().strip()
    req = urllib.request.Request(base + "/" + path, data=data, headers=headers)
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=15) as r:
        return json.load(r)


@contextlib.contextmanager
def service(code, root, python, mode):
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENFISH_")}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env.update(
        OPENFISH_HOST="127.0.0.1",
        OPENFISH_PORT=str(port),
        OPENFISH_STATE=str(root),
        OPENFISH_MODE=mode,
        OPENFISH_WORKSPACE=str(root / "work"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    base = f"http://127.0.0.1:{port}"
    startup = "import os,sys,runpy;sys.path.insert(0,os.getcwd());runpy.run_module('openfish',run_name='__main__')"
    p = subprocess.Popen(
        [str(python), "-c", startup],
        cwd=code,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        for _ in range(250):
            if p.poll() is not None:
                raise RuntimeError("server exited before health check")
            try:
                if send(base, root, "health")["ok"]:
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise TimeoutError("health")
        yield base, psutil.Process(p.pid)
    finally:
        if p.poll() is None:
            p.terminate()
        p.wait(15)


def sample(proc):
    rss = proc.memory_info().rss
    children = sum(p.memory_info().rss for p in proc.children(recursive=True) if p.is_running())
    return [round(n / (1024**2), 2) for n in (rss, children, rss + children)]


def benchmark(code, python, mode, n):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with service(code, root, python, mode) as (base, proc):
            time.sleep(0.4)
            idle = sample(proc)
            meta = send(base, root, "api/threads")
            for i in range(4):
                send(base, root, "api/chat", f"热身 {i}")
            times, samples = [], []
            for i in range(n):
                start = time.perf_counter()
                result = send(base, root, "api/chat", f"今天散步看见蓝色风筝，记录第 {i} 次见面。")
                times.append(1000 * (time.perf_counter() - start))
                assert result.get("reply")
                samples.append(sample(proc))
            report = {
                "requests": n,
                "idle_mib": idle,
                "last_mib": samples[-1],
                "peak_sample_mib": list(map(max, zip(*samples))),
                "p50_ms": round(statistics.median(times), 2),
                "p95_ms": round(sorted(times)[int(0.95 * n) - 1], 2),
            }
            if meta.get("agent_id"):
                send(base, root, "api/chat", "/self goal 每月观察一次月相")
                send(base, root, "api/chat", "请记住，我喜欢橙色")
                send(base, root, "api/chat", "/memory pin 2")
                send(base, root, "api/chat", "/new")
        if meta.get("agent_id"):
            with service(code, root, python, mode) as (base, proc):
                assert send(base, root, "api/threads")["agent_id"] == meta["agent_id"]
                assert "橙色" in send(base, root, "api/chat", "/memory list core")["reply"]
                assert send(base, root, "api/archive?kind=user")[0]["body"] == "请记住，我喜欢橙色"
                assert send(base,root,"api/self")["entries"][0]["body"]=="每月观察一次月相"
                report["independent_goal_recall"] = True
                report["new_process_recall"] = True
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--mode", default="companion", choices=["companion", "linux-agent"])
    parser.add_argument("--requests", type=int, default=40)
    parser.add_argument("--repeat", type=int, default=1)
    opt = parser.parse_args()
    for index in range(opt.repeat):
        versions = [("before", opt.before), ("after", ROOT)]
        for label, path in versions[::-1] if index % 2 else versions:
            if path:
                print(label, json.dumps(benchmark(path, opt.python, opt.mode, opt.requests)), flush=True)
