"""Opt-in local OpenClaw Markdown migration, no path or symlink traversal."""

import hashlib
import os
from pathlib import Path
import stat
from .store import connect, PERSONA, record, write_persona


def read_directory(path):
    if os.name == "nt":
        from .winfiles import read_markdown
        return read_markdown(path, PERSONA)
    p = Path(path)
    if ".." in p.parts:
        raise ValueError("Parent components not accepted")
    p = p.absolute()
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags)
    try:
        for part in p.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        files = {}
        for name in PERSONA:
            try:
                handle = os.open(
                    name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd
                )
            except FileNotFoundError:
                continue
            with os.fdopen(handle, "rb") as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_size > 16384:
                    raise ValueError("Invalid Markdown file")
                raw = f.read(16385)
                if len(raw) > 16384:
                    raise ValueError("Markdown file too large")
                files[name] = raw.decode("utf-8")
        return files
    finally:
        os.close(fd)


def sync(root, path, owner="personal"):
    files = read_directory(path)
    with connect(root) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS imported(owner TEXT,name TEXT,hash TEXT,PRIMARY KEY(owner,name))"
        )
        for name, body in files.items():
            sig = hashlib.sha256(body.encode()).hexdigest()
            old = db.execute(
                "SELECT hash FROM imported WHERE owner=? AND name=?", (owner, name)
            ).fetchone()
            if old and old[0] == sig:
                continue
            write_persona(
                db, owner, name, body, source=f"markdown-sync:{Path(path).absolute() / name}",
                actor="import", action="synced",
            )
            db.execute(
                "INSERT OR REPLACE INTO imported VALUES(?,?,?)", (owner, name, sig)
            )
            record(db, "markdown_reloaded", name)
    return list(files)


if __name__ == "__main__":
    import argparse
    from .store import initialize

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    options = parser.parse_args()
    print(
        ", ".join(
            sync(
                initialize(os.environ.get("OPENFISH_STATE", "state")), options.directory
            )
        )
    )
