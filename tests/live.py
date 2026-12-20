"""Fresh loopback instance via run.sh on Linux or the equivalent Python entry on Windows."""

import contextlib
import os
from pathlib import Path
import sys
if os.name != "nt":
    import resource
import socket
import subprocess
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


@contextlib.contextmanager
def server(concurrency=8, limited=False, profiles=None, desktop=False):
    if os.name == "nt" and limited:
        raise ValueError("Resource-constrained probes require Linux")

    def constrain():
        if limited:
            os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
            hard = resource.getrlimit(resource.RLIMIT_AS)[1]
            limit = min(hard, 1024**3) if hard != resource.RLIM_INFINITY else 1024**3
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

    with tempfile.TemporaryDirectory(prefix="openfish-local-") as tmp:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if not k.startswith("OPENFISH_")}
        env.update(
            OPENFISH_STATE=tmp,
            OPENFISH_HOST="127.0.0.1",
            OPENFISH_PORT=str(port),
            OPENFISH_CONCURRENCY=str(concurrency),
        )
        if desktop: env["OPENFISH_DESKTOP"]="mock"
        if profiles is not None:env["OPENFISH_PROFILES"]=str(profiles)
        url = f"http://127.0.0.1:{port}"
        with tempfile.TemporaryFile() as log:
            project=Path(os.environ.get("OPENFISH_BENCH_ROOT",ROOT)).resolve()
            proc = subprocess.Popen(
                ([os.getenv("OPENFISH_TEST_PYTHON", sys.executable), "-c",
                  "import os,sys,runpy;sys.path.insert(0,os.getcwd());runpy.run_module('openfish',run_name='__main__')"]
                 if os.name == "nt" else [str(project / "run.sh")]),
                cwd=project,
                env=env,
                preexec_fn=constrain if os.name != "nt" else None,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                stdout=log,
                stderr=log,
            )
            try:
                for _ in range(160):
                    if proc.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(log.read().decode(errors="replace"))
                    try:
                        with urllib.request.urlopen(url + "/health", timeout=0.4) as r:
                            if r.status == 200:
                                break
                    except OSError:
                        time.sleep(0.05)
                else:
                    raise RuntimeError("Local startup timed out")
                yield url, Path(tmp), proc.pid
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
