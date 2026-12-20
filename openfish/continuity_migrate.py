"""Offline upgrade and full rollback. Requires exclusive ownership of the state directory."""

import argparse
import contextlib
import os
import sqlite3
import time
from pathlib import Path

from . import database


def snapshot(root, label="before"):
    directory = root / "continuity-snapshots"
    directory.mkdir(mode=0o700, exist_ok=True)
    name = f"{label}-{time.time_ns()}.sqlite"
    temp = directory / (name + ".partial")
    with (
        contextlib.closing(sqlite3.connect(root / "openfish.sqlite")) as src,
        contextlib.closing(sqlite3.connect(temp)) as dst,
    ):
        src.backup(dst)
        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("snapshot verification failed")
    temp.replace(directory / name)
    return name


def pending(root):
    path = root / "openfish.sqlite"
    if not path.is_file() or not path.stat().st_size:
        return False
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return not (
            db.execute("SELECT 1 FROM sqlite_master WHERE name='continuity_schema'").fetchone()
            and db.execute("SELECT 1 FROM continuity_schema WHERE version=1").fetchone()
        )


def rollback(root, name):
    directory = root / "continuity-snapshots"
    path = directory / name
    if path.name != name or path.suffix != ".sqlite" or path.is_symlink() or not path.is_file():
        raise ValueError("Use a snapshot filename from this instance")
    with (
        database.instance_lock(root),
        contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src,
    ):
        if (
            src.execute("PRAGMA quick_check").fetchone()[0] != "ok"
            or not src.execute("SELECT 1 FROM sqlite_master WHERE name='turns'").fetchone()
        ):
            raise ValueError("Invalid backup")
        safety = snapshot(root, "pre-rollback")
        with contextlib.closing(sqlite3.connect(root / "openfish.sqlite")) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("rollback verification failed")
        return safety


if __name__ == "__main__":
    from . import store

    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true")
    group.add_argument("--rollback", metavar="SNAPSHOT")
    opt = parser.parse_args()
    root = opt.directory.resolve()
    if not (root / "openfish.sqlite").is_file():
        parser.error("No openfish.sqlite in directory")
    if opt.rollback:
        print("Rollback done. Safety copy", rollback(root, opt.rollback))
    elif opt.apply:
        store.initialize(root)
        print("Verified database", root)
        print("Snapshots", sorted(p.name for p in (root / "continuity-snapshots").glob("*.sqlite")))
    else:
        print("Upgrade pending", pending(root))
        with contextlib.closing(
            sqlite3.connect((root / "openfish.sqlite").as_uri() + "?mode=ro", uri=True)
        ) as db:
            for table in ("turns", "memories", "persona", "agent_task", "experience"):
                if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                    print(table, db.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
