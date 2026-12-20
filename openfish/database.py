"""One shared SQLite execution lane for short async-path transactions; network work stays on asyncio."""

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading

local = threading.local()
lanes = {}


def open_lane(root):
    pool = ThreadPoolExecutor(1, thread_name_prefix="openfish-sqlite")

    def initialize():
        db = sqlite3.connect(root / "openfish.sqlite", timeout=4)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA max_page_count=1048576")
        local.pair = (root, db)

    pool.submit(initialize).result()
    lanes[root] = pool


async def close_lane(root):
    pool = lanes.pop(root)
    await asyncio.get_running_loop().run_in_executor(
        pool, lambda: local.pair[1].close()
    )
    pool.shutdown(wait=True)


async def call(fn, root, *args, **kwargs):
    pool = lanes.get(root)
    if pool is None:
        return await asyncio.to_thread(fn, root, *args, **kwargs)
    ctx = contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(
        pool, ctx.run, lambda: fn(root, *args, **kwargs)
    )


def instance_lock(root):
    f = (root / ".instance.lock").open("a+b")
    try:
        import os

        if os.name == "nt":
            import msvcrt

            if not f.tell():
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise RuntimeError(
            "Another OpenFish process owns this data directory"
        ) from None
    return f
