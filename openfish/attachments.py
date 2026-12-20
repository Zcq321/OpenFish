"""Files the agent hands over to the user.

Two very different delivery paths meet here:

* QQ hands the bytes to the chat client, which shows a file card.
* The web UI has no such channel, so the file is parked in a private outbox
  and offered as an authenticated download link instead.

The allow-list is deliberately narrow. A model that can move files out of the
machine should not be able to move credentials or databases out of it, so only
ordinary document, archive and media formats are allowed and everything else
is refused by name.
"""
import contextvars
import hashlib
import os
import re
import secrets
import shutil
from pathlib import Path

# Formats the agent may hand over. Everything else is refused.
ALLOWED_SUFFIXES = {
    # archives
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz",
    # images
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg",
    # documents and text
    ".html", ".htm", ".txt", ".md", ".pdf", ".rtf",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".csv", ".json", ".xml", ".yml", ".yaml",
    # media
    ".mp3", ".wav", ".ogg", ".mp4", ".webm", ".mov",
}
# Formats that QQ shows inline instead of as a file card.
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
# QQ accepts up to 200 MB for a file; keep a little room for the framing.
MAX_BYTES = 200 * 1024 * 1024

_pending = contextvars.ContextVar("openfish_pending_attachments", default=None)
_inbound = contextvars.ContextVar("openfish_inbound_files", default=())


def begin():
    """Start collecting attachments for the current turn."""
    _pending.set([])
    return _pending


def note_inbound(name):
    """Record a file the user sent this turn; it really is on disk already."""
    if name:
        _inbound.set(_inbound.get() + (str(name),))


def inbound_names():
    """The files the user sent this turn."""
    return _inbound.get()


def add(item):
    """Record an attachment produced during the current turn."""
    box = _pending.get()
    if box is not None:
        box.append(item)


def take():
    """The attachments collected so far in this turn."""
    return list(_pending.get() or [])


def suffix_ok(name):
    """True when the file name carries an allowed extension."""
    return Path(name).suffix.lower() in ALLOWED_SUFFIXES


def describe(path, name=None):
    """A small, JSON-friendly description of a file."""
    path = Path(path)
    return {
        "name": name or path.name,
        "size": path.stat().st_size,
        "suffix": path.suffix.lower(),
    }


def outbox(root):
    """The private directory holding files offered to the web UI."""
    base = Path(root) / "outbox"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base


def safe_name(name):
    """A stored name that cannot escape the outbox and stays readable."""
    cleaned = re.sub(r"[^\w.\-一-鿿]+", "_", str(name)).strip("._") or "file"
    return cleaned[:120]


def park(root, owner, path, name=None):
    """Copy a file into the outbox and return its stored name.

    The stored name carries the owner and a random token so two files with the
    same name never collide and a link cannot be guessed. The original name
    follows a "~", which the sanitiser never produces, so it can be recovered
    exactly even when it contains underscores.
    """
    path = Path(path)
    original = safe_name(name or path.name)
    token = secrets.token_hex(8)
    stored = f"{safe_name(owner)}_{token}~{original}"
    target = outbox(root) / stored
    shutil.copyfile(path, target)
    os.chmod(target, 0o600)
    sweep(root)
    return stored


def original_name(stored):
    """The file name the user knows the file by."""
    return stored.split("~", 1)[-1] if "~" in stored else stored


def stored_path(root, name):
    """Resolve a stored outbox name to a path, or None when it is not ours."""
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    base = outbox(root).resolve()
    target = (base / name).resolve()
    if target.parent != base or not target.is_file():
        return None
    return target


def owner_of(name):
    """The owner prefix of a stored file name."""
    return name.split("_", 1)[0] if "_" in name else ""


def sweep(root, days=7):
    """Drop outbox files nobody will ask for any more."""
    import time

    cutoff = time.time() - days * 86400
    try:
        entries = list(outbox(root).iterdir())
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                entry.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def file_digests(path, limit=None):
    """MD5 and SHA1 of a file, optionally only of its first bytes."""
    md5 = hashlib.md5()
    sha1 = hashlib.sha1()
    total = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            md5.update(chunk)
            sha1.update(chunk)
            total += len(chunk)
            if limit is not None and total >= limit:
                break
    return md5.hexdigest(), sha1.hexdigest()
