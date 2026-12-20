"""Preview, import, and rollback OpenClaw Markdown/memory/history without touching its source."""
from __future__ import annotations
import argparse
import datetime as dt
import json
import secrets
import sqlite3
from pathlib import Path
from urllib.parse import quote

PERSONA_NAMES = {name.upper(): name for name in ("SOUL.md", "IDENTITY.md", "AGENTS.md", "USER.md", "MEMORY.md")}
BODY_COLUMNS = ("body", "content", "text", "message", "prompt", "value")
ROLE_COLUMNS = ("role", "speaker", "author", "message_role")
TIME_COLUMNS = ("created_at", "timestamp", "created", "time", "date")
MEMORY_TABLES = {"memories", "memory", "long_term_memory", "longterm_memory", "notes"}


def _files(source: Path):
    import os
    excluded = {"node_modules", ".git", ".cache", ".venv", "venv", "__pycache__", "tmp"}
    persona_files, history_files, db_files = [], [], []
    visited = 0
    for current, dirs, names in os.walk(source, topdown=True, followlinks=False):
        here = Path(current)
        dirs[:] = sorted(d for d in dirs if d not in excluded and not (here / d).is_symlink())
        for name in names:
            visited += 1
            if visited > 50000:
                break
            path = here / name
            if path.is_symlink() or not path.is_file():
                continue
            lowered = name.lower()
            if name.upper() in PERSONA_NAMES:
                persona_files.append(path)
            if path.suffix.lower() == ".md" and name.upper() not in PERSONA_NAMES and path.stat().st_size <= 1_000_000:
                ancestry = {part.lower() for part in path.relative_to(source).parts[:-1]}
                if ancestry & {"memory", "memories", "history"}:
                    history_files.append(path)
            if not lowered.endswith(("-wal", "-shm")) and (
                path.suffix.lower() in (".sqlite", ".sqlite3", ".db")
                or lowered.startswith(("openclaw.sqlite.", "openclaw-agent.sqlite."))
            ):
                db_files.append(path)
        if visited > 50000:
            break
    return sorted(set(persona_files)), sorted(set(history_files))[:200], sorted(set(db_files))[:40]

def _read_db(path: Path):
    uri = "file:" + quote(path.resolve().as_posix(), safe="/:\\") + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        result = {"tables": [], "messages": [], "memories": []}
        for table in tables:
            if not table.replace("_", "").isalnum():
                continue
            columns = [r[1] for r in db.execute(f'PRAGMA table_info("{table}")')]
            result["tables"].append({"name": table, "columns": columns})
            lower = {name.lower(): name for name in columns}
            body = next((lower[n] for n in BODY_COLUMNS if n in lower), None)
            role = next((lower[n] for n in ROLE_COLUMNS if n in lower), None)
            stamp = next((lower[n] for n in TIME_COLUMNS if n in lower), None)
            if role and body:
                order = f' ORDER BY "{stamp}"' if stamp else ""
                query = f'SELECT "{role}" AS role,"{body}" AS body' + (f',"{stamp}" AS stamp' if stamp else "") + f' FROM "{table}"{order} LIMIT 10000'
                for row in db.execute(query):
                    who = str(row["role"] or "").lower()
                    if who in ("user", "assistant", "system", "human", "ai") and isinstance(row["body"], str) and row["body"].strip():
                        result["messages"].append({"role": {"human":"user", "ai":"assistant"}.get(who, who), "body": row["body"], "stamp": str(row["stamp"] or "") if stamp else "", "table": table})
            if table.lower() in MEMORY_TABLES and body:
                kind_col = next((lower[n] for n in ("kind", "type", "category") if n in lower), None)
                source_col = next((lower[n] for n in ("source", "key", "name") if n in lower), None)
                time_col = stamp
                select = f'SELECT "{body}" AS body' + (f',"{kind_col}" AS kind' if kind_col else "") + (f',"{source_col}" AS source' if source_col else "") + (f',"{time_col}" AS stamp' if time_col else "") + f' FROM "{table}" LIMIT 10000'
                for row in db.execute(select):
                    if isinstance(row["body"], str) and row["body"].strip():
                        result["memories"].append({"body": row["body"][:8192], "kind": str(row["kind"] or "semantic") if kind_col else "semantic", "source": str(row["source"] or table) if source_col else table, "stamp": str(row["stamp"] or "") if time_col else "", "table": table})
        return result
    finally:
        db.close()


def preview(source):
    source = Path(source).expanduser().resolve()
    if not source.is_dir():
        raise ValueError("Source must be an OpenClaw directory")
    persona_files, history_files, db_files = _files(source)
    report = {"source": str(source), "persona_files": [], "history_files": [], "databases": [], "total_messages": 0, "total_memories": 0, "warnings": []}
    for path in persona_files:
        report["persona_files"].append({"name": PERSONA_NAMES[path.name.upper()], "path": str(path.relative_to(source)), "bytes": path.stat().st_size})
    for path in history_files:
        report["history_files"].append({"path": str(path.relative_to(source)), "bytes": path.stat().st_size, "modified": dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat()})
    for path in db_files[:20]:
        try:
            data = _read_db(path)
            report["databases"].append({"path": str(path.relative_to(source)), "tables": data["tables"], "compatible_messages": len(data["messages"]), "compatible_memories": len(data["memories"])})
            report["total_messages"] += len(data["messages"])
            report["total_memories"] += len(data["memories"])
            if not data["messages"] and not data["memories"]:
                report["warnings"].append(f"{path.name}: schema is not recognized; it will be left untouched and skipped")
        except (OSError, sqlite3.Error) as exc:
            report["warnings"].append(f"{path.name}: read-only inspection failed: {type(exc).__name__}")
    if len(db_files) > 20:
        report["warnings"].append("Only the first 20 top-level database files are inspected")
    report["warnings"].append("Preview is read-only. OpenClaw source files and databases will never be changed or deleted.")
    return report


def apply(source, state, replace_persona=False):
    from .store import initialize, connect, backup, remember, write_persona
    from .database import instance_lock
    source = Path(source).expanduser().resolve()
    state = Path(state).expanduser().resolve()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = instance_lock(state)
    try:
        state = initialize(state)
        report = preview(source)
        snapshot = backup(state)
        persona_files, history_files, db_files = _files(source)
        batch = secrets.token_hex(12)
        imported = {"snapshot": snapshot, "persona": [], "history_files": 0, "messages": 0, "memories": 0, "source": str(source)}
        with connect(state) as dst:
            for path in persona_files:
                name = PERSONA_NAMES[path.name.upper()]
                if path.stat().st_size > 16384:
                    report["warnings"].append(f"{path.name}: larger than 16 KiB, skipped")
                    continue
                body = path.read_text(encoding="utf-8-sig")
                existing = dst.execute("SELECT 1 FROM persona WHERE owner='personal' AND name=?", (name,)).fetchone()
                if not existing or replace_persona:
                    stamp = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat()
                    write_persona(
                        dst, "personal", name, body,
                        source=f"openfish-file:{path.relative_to(source)};modified={stamp}",
                        actor="migration", action="imported",
                    )
                    imported["persona"].append(name)
            for path in history_files:
                stamp = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat()
                body = path.read_text(encoding="utf-8-sig")
                source_label = f"openfish-file:{path.relative_to(source)};modified={stamp}"
                remember(dst, "personal", "episodic", source_label, body[:8192], provenance="legacy_unverified", actor="migration")
                imported["history_files"] += 1
            thread = ""  # Filled after generated below; imported turns remain separate from current chats.
            for path in db_files[:20]:
                try:
                    data = _read_db(path)
                except (OSError, sqlite3.Error):
                    continue
                for item in data["memories"]:
                    original = item["kind"].lower()
                    kind = original if original in ("episodic", "semantic", "external") else "semantic"
                    timestamp = f";timestamp={item['stamp']}" if item["stamp"] else ""
                    source_label = f"openfish-db:{path.name}:{item['table']}:{item['source'][:70]}{timestamp}"
                    remember(dst, "personal", kind, source_label, item["body"], provenance="legacy_unverified" if kind != "external" else "external_data", actor="migration")
                    imported["memories"] += 1
                if data["messages"]:
                    thread = "openfish_" + secrets.token_hex(12)
                    for item in data["messages"]:
                        if item["role"] == "system":
                            label = f"openfish-system:{path.name}:{item['table']}:{item['stamp']}"
                            remember(dst, "personal", "external", label, item["body"], provenance="external_data", actor="migration")
                            continue
                        stamp = f"[OpenFish {item['stamp']}]\n" if item["stamp"] else ""
                        body = stamp + item["body"]
                        from . import archive
                        turn=dst.execute("INSERT INTO turns(owner,role,body,task_id,thread) VALUES('personal',?,?,NULL,?)", (item["role"], body, thread)).lastrowid
                        archive.link(dst,"personal",item["role"],None,thread,turn,body,source="openfish-import",
                                     at=archive.timestamp(item["stamp"]),state="imported",
                                     meta={"file":path.name,"table":item["table"],"original_timestamp":item["stamp"]})
                        imported["messages"] += 1
            outdir = state / "openfish-migrations" / batch
            outdir.mkdir(mode=0o700, parents=True, exist_ok=False)
            imported["batch"] = batch
            imported["thread"] = thread or None
            imported["preview"] = report
            (outdir / "report.json").write_text(json.dumps(imported, ensure_ascii=False, indent=2), encoding="utf-8")
        return imported
    finally:
        lock.close()


def rollback(state, snapshot):
    from .store import initialize, backup, restore
    from .database import instance_lock
    state = Path(state).expanduser().resolve()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = instance_lock(state)
    try:
        state = initialize(state)
        safety = backup(state)
        restore(state, snapshot)
        return {"restored": snapshot, "pre_rollback_snapshot": safety}
    finally:
        lock.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "apply", "rollback"))
    parser.add_argument("--source")
    parser.add_argument("--state", required=True)
    parser.add_argument("--snapshot")
    parser.add_argument("--replace-persona", action="store_true")
    args = parser.parse_args()
    if args.action in ("preview", "apply") and not args.source:
        parser.error("--source is required")
    if args.action == "rollback" and not args.snapshot:
        parser.error("--snapshot is required")
    result = preview(args.source) if args.action == "preview" else apply(args.source, args.state, args.replace_persona) if args.action == "apply" else rollback(args.state, args.snapshot)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
