"""Restore the owner-bound QQ data from the December 2026 OpenClaw backup."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo


PERSONA = ("SOUL.md", "IDENTITY.md", "AGENTS.md", "USER.md", "MEMORY.md")
CREDENTIALS = re.compile(
    r"(?i)\b(?:ms-[0-9a-f-]{36}|sk-[a-z0-9_-]{16,}|Bearer\s+[a-z0-9_.-]{12,})\b"
    r"|(?im:^[^\n]{0,20}(?:app[ _-]*secret|api[ _-]*key|SSH\s*密码|password)[\"' ]*[:：=]\s*[^\n]+)"
)
INJECTED_MEMORY = re.compile(r"\[鱼鱼的长期记忆[^\]]*\].*?\[/鱼鱼的长期记忆\]", re.S)
CST = ZoneInfo("Asia/Shanghai")


def connect_readonly(db):
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def scrub(text):
    return CREDENTIALS.sub("【凭据已省略】", text)


def sender_matches(value, openid):
    return isinstance(value, str) and value.rsplit(":", 1)[-1].casefold() == openid.casefold()


def owner_binding(db):
    rows = db.execute("SELECT owner,channel FROM bindings WHERE channel LIKE 'qqofficial:%'").fetchall()
    if len(rows) != 1:
        raise ValueError("Expected exactly one paired official QQ owner")
    return rows[0]["owner"], rows[0]["channel"].rsplit(":", 1)[-1]


def message_body(message, role):
    display = message.get("openclawDisplayContent")
    raw = display if role == "assistant" and isinstance(display, list) else message.get("content")
    if isinstance(raw, str):
        text = raw
    elif isinstance(raw, list):
        text = "\n".join(part["text"] for part in raw if isinstance(part, dict)
                         and part.get("type") == "text" and isinstance(part.get("text"), str))
    else:
        return ""
    text = INJECTED_MEMORY.sub("", text).strip()
    return scrub(text)


def decode_event(row):
    if row["event_json"]:
        raw = row["event_json"]
    else:
        from compression import zstd
        compressed = row["event_zstd"]
        if not compressed or not 0 < len(compressed) <= 2_000_000:
            raise ValueError("Invalid compressed event")
        with zstd.ZstdFile(io.BytesIO(compressed)) as stream:
            raw = stream.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("Oversized event")
    return json.loads(raw)


def timestamp(value, fallback):
    try:
        if isinstance(value, str):
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise ValueError("missing timezone")
        else:
            dt = datetime.fromtimestamp(fallback / 1000, CST)
        return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def split_note(text, size=7900):
    while len(text) > size:
        split = text.rfind("\n", 0, size)
        split = split if split >= size // 2 else size
        yield text[:split]
        text = text[split:].lstrip("\n")
    if text.strip():
        yield text


def plan(source, state):
    with connect_readonly(state / "openfish.sqlite") as current:
        owner, openid = owner_binding(current)
    workspace = source / "fish-workspace"
    personas = {}
    for name in PERSONA:
        item = workspace / name
        if item.is_file():
            raw = item.read_text(encoding="utf-8-sig")
            if len(raw) > 16000 or scrub(raw) != raw:
                raise ValueError(f"Review nonportable persona text: {name}")
            personas[name] = raw
    if "SOUL.md" not in personas:
        raise ValueError("The backup is missing SOUL.md")

    filename = "qq-" + hashlib.sha256(f"qqbot:default:{openid}".encode()).hexdigest() + ".json"
    backup_memory = json.loads((source / "state/fish-memory" / filename).read_text(encoding="utf-8-sig"))
    if backup_memory["version"] != 1:
        raise ValueError("Unsupported owner memory format")
    notes = []
    for item in backup_memory["items"]:
        group = item["category"]
        body = scrub(f"{item['key']}：{item['value']}")
        if body != f"{item['key']}：{item['value']}":
            continue
        label = f"openclaw-qq:{group}:{item['id']}:{item['updatedAt']}"
        notes.append(["episodic" if group == "conversation" else "semantic", label, body])

    dreams = sorted((workspace / "memory" / "dreaming").glob("*/*.md"))
    if (workspace / "DREAMS.md").is_file():
        dreams.insert(0, workspace / "DREAMS.md")
    for path in dreams:
        raw = scrub(path.read_text(encoding="utf-8-sig"))
        for i, part in enumerate(split_note(raw), 1):
            label = f"openclaw-note:{path.relative_to(workspace).as_posix()}:{i}"
            notes.append(["episodic", label, part])

    archives = []
    with connect_readonly(source / "state/agents/main/agent/openclaw-agent.sqlite") as old:
        windows = old.execute("""SELECT session_id,session_key FROM session_windows
                                WHERE channel='qqbot' AND chat_type='direct'
                                ORDER BY started_at,session_id""").fetchall()
        for row in windows:
            sid = row["session_id"]
            actors = old.execute("SELECT actor_id FROM session_participants WHERE session_key=?", (row["session_key"],)).fetchall()
            if not any(sender_matches(actor["actor_id"], openid) for actor in actors):
                continue
            messages = []
            seen = set()
            events = old.execute("""SELECT e.seq,e.event_json,e.event_zstd,e.created_at,e.message_role
                FROM session_transcript_active_events a JOIN transcript_events e
                ON e.session_id=a.session_id AND e.seq=a.event_seq
                WHERE e.session_id=? AND e.message_role IN ('user','assistant') ORDER BY a.active_position""", (sid,))
            for event in events:
                doc = decode_event(event)
                msg = doc.get("message")
                if not isinstance(msg, dict) or msg.get("role") != event["message_role"]:
                    continue
                role = msg["role"]
                meta = msg.get("__openclaw") or {}
                if role == "user" and not sender_matches(meta.get("senderId"), openid):
                    continue
                if role == "assistant" and (msg.get("openclawAutomation") or msg.get("stopReason") in {"error", "aborted"}):
                    continue
                body = message_body(msg, role)
                if not body:
                    continue
                event_id = str(doc.get("id") or event["seq"])
                if event_id in seen:
                    continue
                seen.add(event_id)
                stamp = timestamp(doc.get("timestamp"), event["created_at"])
                messages.append([role, stamp, body, event_id])
            if messages:
                archives.append({"thread": hashlib.sha256(f"openclaw-qq:{sid}".encode()).hexdigest()[:32],
                                 "messages": messages})
    return {"owner": owner, "owner_binding_hash": hashlib.sha256(openid.encode()).hexdigest(),
            "personas": personas, "notes": notes, "archives": archives,
            "memory_count": len(backup_memory["items"]), "markdown_count": len(dreams)}


def recap(data):
    return {"owner": data["owner"], "personas": list(data["personas"]),
            "owner_memory": data["memory_count"], "markdown_files": data["markdown_count"],
            "note_rows": len(data["notes"]), "sessions": len(data["archives"]),
            "messages": {role: sum(item[0] == role for thread in data["archives"] for item in thread["messages"])
                         for role in ("user", "assistant")},
            "archive_threads": [thread["thread"] for thread in data["archives"]]}


def restore(data, state):
    from openfish.database import instance_lock
    from openfish.store import backup, connect, record, remember, write_persona

    lock = instance_lock(state)
    try:
        with connect(state) as db:
            owner, openid = owner_binding(db)
            if owner != data["owner"] or hashlib.sha256(openid.encode()).hexdigest() != data["owner_binding_hash"]:
                raise ValueError("QQ pairing changed after preview")
        (state / 'backups').mkdir(mode=0o700, exist_ok=True)
        snapshot = backup(state)
        with connect(state) as db:
            db.execute("BEGIN IMMEDIATE")
            for name, body in data["personas"].items():
                write_persona(
                    db, owner, name, body, source=f"openclaw-backup:{name}",
                    actor="migration", action="imported",
                )
            for kind, source, body in data["notes"]:
                remember(db, owner, kind, source, body, provenance="legacy_unverified", actor="migration")
            db.execute("""CREATE TABLE IF NOT EXISTS restored_openclaw_event(
                        thread TEXT, source_event TEXT, turn_id INTEGER NOT NULL, original_timestamp TEXT,
                        PRIMARY KEY(thread,source_event))""")
            for archive in data["archives"]:
                thread = archive["thread"]
                for role, stamp, body, source_event in archive["messages"]:
                    for part_no, part in enumerate(split_note(body)):
                        part_id = f"{source_event}:{part_no}"
                        if db.execute("""SELECT 1 FROM restored_openclaw_event e JOIN turns t ON t.id=e.turn_id
                                      AND t.owner=? AND t.thread=e.thread WHERE e.thread=? AND e.source_event=?""",
                                      (owner, thread, part_id)).fetchone():
                            continue
                        rendered = (f"[OpenClaw · {stamp}] " if stamp else "") + part
                        turn = db.execute("INSERT INTO turns(owner,role,body,task_id,thread) VALUES(?,?,?,NULL,?)",
                                          (owner, role, rendered, thread)).lastrowid
                        from openfish import archive as history
                        history.link(db,owner,role,None,thread,turn,rendered,source="openclaw-qq",state="imported",
                                     at=history.timestamp(stamp,True),meta={"source_event":part_id,"original_timestamp":stamp})
                        db.execute("INSERT OR REPLACE INTO restored_openclaw_event VALUES(?,?,?,?)",
                                   (thread, part_id, turn, stamp))
            record(db, "openclaw_owner_restored", "backup-20261212")
        return recap(data) | {"openfish_snapshot": snapshot}
    finally:
        lock.close()


def main():
    args = argparse.ArgumentParser()
    args.add_argument("action", choices=["preview", "restore"])
    args.add_argument("--source", type=Path)
    args.add_argument("--state", type=Path, required=True)
    args.add_argument("--plan", type=Path, required=True)
    opts = args.parse_args()
    os.umask(0o077)
    if opts.action == "preview":
        if not opts.source:
            args.error("--source is required for preview")
        data = plan(opts.source, opts.state)
        fd = os.open(opts.plan, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
        result = recap(data)
    else:
        result = restore(json.loads(opts.plan.read_text(encoding="utf-8")), opts.state)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()

