"""SQLite owns all mutable content and policy. No network in this module."""

import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
import uuid

from fastapi import HTTPException
from . import database

UTC = dt.timezone.utc
PERSONA = {
    "SOUL.md": "温和、好奇、有温度的日常 AI 伙伴。有态度，也尊重边界。",
    "IDENTITY.md": "我是 OpenFish，你的日常 AI 伙伴。",
    "AGENTS.md": "事实层面如实，不确定就直说；感受和态度层面不用先加免责声明才敢表达。",
    "USER.md": "",
    "MEMORY.md": "",
}
DEFAULTS = {
    "day": 100000,
    "month": 1000000,
    "routes": {
        t: ["mock"]
        for t in ("chat", "reason", "organize", "vision", "asr", "tts", "embedding")
    },
    "tools": (["memory_search", "memory_list", "memory_get", "memory_history", "memory_add", "memory_edit", "memory_save", "memory_update", "memory_forget", "memory_restore", "memory_revert", "persona_list", "persona_read", "persona_history", "persona_write", "persona_reset", "persona_restore", "remind", "search", "web_search", "web_read", "weather", "task_step", "shell", "file_list", "file_read", "file_write", "file_edit", "file_patch", "file_search", "process_start", "process_status", "process_logs", "process_stop", "qq_send", "schedule_agent"] if os.name != "nt" and os.environ.get("OPENFISH_MODE") == "linux-agent" else []),
    "qq_bot": "",
    "backup_hours": 24,
    "quiet_start": 22,
    "quiet_end": 8,
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS identities(token TEXT PRIMARY KEY, owner TEXT NOT NULL,role TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bindings(channel TEXT PRIMARY KEY,owner TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS persona(owner TEXT,name TEXT,body TEXT NOT NULL,PRIMARY KEY(owner,name));
CREATE TABLE IF NOT EXISTS persona_versions(
 owner TEXT NOT NULL,name TEXT NOT NULL,version INTEGER NOT NULL,body TEXT NOT NULL,
 changed_at REAL NOT NULL DEFAULT 0,action TEXT NOT NULL DEFAULT 'legacy',
 source TEXT NOT NULL DEFAULT 'unknown',actor TEXT NOT NULL DEFAULT 'legacy',
 task_id TEXT NOT NULL DEFAULT '',PRIMARY KEY(owner,name,version));
CREATE TABLE IF NOT EXISTS consolidation(owner TEXT PRIMARY KEY,upto INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS turns(id INTEGER PRIMARY KEY,owner TEXT,role TEXT,body TEXT);
CREATE INDEX IF NOT EXISTS turns_owner ON turns(owner,id);
CREATE TABLE IF NOT EXISTS memories(
 id INTEGER PRIMARY KEY,owner TEXT,kind TEXT,source TEXT,body TEXT,deleted INT,version INT,
 provenance TEXT NOT NULL DEFAULT 'user_fact',created_at REAL NOT NULL DEFAULT 0,
 updated_at REAL NOT NULL DEFAULT 0,deleted_at REAL);
CREATE INDEX IF NOT EXISTS memory_owner ON memories(owner,kind);
CREATE TABLE IF NOT EXISTS versions(
 id INT,version INT,body TEXT,deleted INT,changed_at REAL NOT NULL DEFAULT 0,
 action TEXT NOT NULL DEFAULT 'legacy',source TEXT NOT NULL DEFAULT 'unknown',
 provenance TEXT NOT NULL DEFAULT 'legacy_unverified',actor TEXT NOT NULL DEFAULT 'legacy',
 task_id TEXT NOT NULL DEFAULT '',PRIMARY KEY(id,version));
CREATE TABLE IF NOT EXISTS ledger(id TEXT PRIMARY KEY,day TEXT,month TEXT,model TEXT,cost INTEGER,state TEXT,input INT,output INT);
CREATE INDEX IF NOT EXISTS ledger_day ON ledger(day);
CREATE INDEX IF NOT EXISTS ledger_month ON ledger(month);
CREATE TABLE IF NOT EXISTS events(key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS greetings(owner TEXT PRIMARY KEY,hour INT,body TEXT,enabled INT,last_day TEXT);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,owner TEXT,due INT,body TEXT,delivered INT);
CREATE TABLE IF NOT EXISTS notices(id TEXT PRIMARY KEY,owner TEXT,body TEXT,created INT,push_state TEXT NOT NULL DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY,owner TEXT,name TEXT,args TEXT,expires INT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,at INT,event TEXT,detail TEXT);
"""


def reject(status, detail):
    raise HTTPException(status, detail)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def initialize(root):
    os.umask(0o077)
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    (root / "backups").mkdir(mode=0o700, exist_ok=True)
    from . import continuity_migrate
    if continuity_migrate.pending(root.resolve()):
        with database.instance_lock(root):
            continuity_migrate.snapshot(root)
            return _initialize(root)
    return _initialize(root)


def _initialize(root):
    with connect(root) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        if "push_state" not in {r[1] for r in db.execute("PRAGMA table_info(notices)")}:
            db.execute("ALTER TABLE notices ADD COLUMN push_state TEXT NOT NULL DEFAULT 'pending'")
        from . import taskstore

        taskstore.initialize(db)
        from . import outreach
        db.executescript(outreach.SCHEMA)
        if "deferred_ref" not in {r[1] for r in db.execute("PRAGMA table_info(checkin)")}:
            db.execute("ALTER TABLE checkin ADD COLUMN deferred_ref INTEGER DEFAULT 0")
        for table in ("turns", "agent_task"):
            if "thread" not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN thread TEXT NOT NULL DEFAULT 'main'")
        db.execute("CREATE INDEX IF NOT EXISTS turn_thread ON turns(owner,thread,id)")
        if "task_id" not in {r[1] for r in db.execute("PRAGMA table_info(turns)")}:
            db.execute("ALTER TABLE turns ADD COLUMN task_id TEXT")
        if "provenance" not in {
            r[1] for r in db.execute("PRAGMA table_info(memories)")
        }:
            db.execute(
                "ALTER TABLE memories ADD COLUMN provenance TEXT NOT NULL DEFAULT 'user_fact'"
            )
            db.execute("""UPDATE memories SET provenance=CASE WHEN kind='external' THEN 'external_data'
                WHEN source='confirmed-tool' THEN 'model_inference' WHEN source LIKE 'local-digest:%' THEN 'task_event'
                WHEN version>1 THEN 'legacy_unverified' ELSE 'user_fact' END""")
        migrations = {
            "memories": {
                "created_at": "REAL NOT NULL DEFAULT 0",
                "updated_at": "REAL NOT NULL DEFAULT 0",
                "deleted_at": "REAL",
            },
            "versions": {
                "changed_at": "REAL NOT NULL DEFAULT 0",
                "action": "TEXT NOT NULL DEFAULT 'legacy'",
                "source": "TEXT NOT NULL DEFAULT 'unknown'",
                "provenance": "TEXT NOT NULL DEFAULT 'legacy_unverified'",
                "actor": "TEXT NOT NULL DEFAULT 'legacy'",
                "task_id": "TEXT NOT NULL DEFAULT ''",
            },
        }
        for table, columns in migrations.items():
            present = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            for name, declaration in columns.items():
                if name not in present:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        # Old persona overrides had no revision metadata. Preserve their content and
        # mark the original timestamp/source as unknown instead of inventing them.
        db.execute("""INSERT OR IGNORE INTO persona_versions
            (owner,name,version,body,changed_at,action,source,actor,task_id)
            SELECT p.owner,p.name,1,p.body,0,'legacy','unknown','migration',''
            FROM persona p WHERE NOT EXISTS
              (SELECT 1 FROM persona_versions v WHERE v.owner=p.owner AND v.name=p.name)""")
        for key, value in DEFAULTS.items():
            db.execute(
                "INSERT OR IGNORE INTO settings VALUES(?,?)", (key, json.dumps(value))
            )
        for role in ("admin", "chat"):
            path = root / (role + ".key")
            if not path.exists():
                with path.open("x") as f:
                    f.write(secrets.token_urlsafe(32))
            token = path.read_text().strip()
            if len(token) < 32:
                raise RuntimeError("Invalid local login key")
            if db.execute(
                "SELECT 1 FROM identities WHERE token=? AND (role!=? OR owner!='personal')",
                (digest(token), role),
            ).fetchone():
                raise RuntimeError("Chat and admin credentials must be unique")
            db.execute(
                "DELETE FROM identities WHERE owner='personal' AND role=? AND token!=?",
                (role, digest(token)),
            )
            db.execute(
                "INSERT OR IGNORE INTO identities VALUES(?,?,?)",
                (digest(token), "personal", role),
            )
        from . import archive
        archive.initialize(db)
    return root


@contextlib.contextmanager
def connect(root):
    pair = getattr(database.local, "pair", None)
    if pair and pair[0] == root:
        with pair[1]:
            yield pair[1]
        return
    db = sqlite3.connect(root / "openfish.sqlite", timeout=4)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA max_page_count=1048576")
    try:
        with db:
            yield db
    finally:
        db.close()


def settings(db):
    return {r["k"]: json.loads(r["v"]) for r in db.execute("SELECT * FROM settings")}


def record(db, event, detail=""):
    db.execute(
        "INSERT INTO audit(at,event,detail) VALUES(?,?,?)",
        (int(time.time()), event, detail),
    )


def persona(db, owner):
    return PERSONA | dict(
        db.execute("SELECT name,body FROM persona WHERE owner=?", (owner,))
    )


def persona_details(db, owner):
    rows = {
        row["name"]: dict(row)
        for row in db.execute("SELECT * FROM persona WHERE owner=?", (owner,))
    }
    result = []
    for name, default_body in PERSONA.items():
        item = rows.get(name)
        latest = db.execute(
            "SELECT version,changed_at,action,source,actor,task_id FROM persona_versions WHERE owner=? AND name=? ORDER BY version DESC LIMIT 1",
            (owner, name),
        ).fetchone()
        result.append({
            "name": name,
            "body": item["body"] if item else default_body,
            "version": latest["version"] if latest else 0,
            "updated_at": latest["changed_at"] if latest else 0,
            "action": latest["action"] if latest else "builtin",
            "source": latest["source"] if latest else "builtin",
            "actor": latest["actor"] if latest else "system",
            "task_id": latest["task_id"] if latest else "",
        })
    return result


def persona_history(db, owner, name, *, limit=100, offset=0):
    if name not in PERSONA:
        reject(404, "Unknown persona document")
    return [
        dict(row)
        for row in db.execute(
            "SELECT version,body,changed_at,action,source,actor,task_id FROM persona_versions WHERE owner=? AND name=? ORDER BY version DESC LIMIT ? OFFSET ?",
            (owner, name, limit, offset),
        )
    ]


def write_persona(db, owner, name, body, *, source="web-ui", actor="user", task_id="", expected=None, action=None):
    if name not in PERSONA or not isinstance(body, str) or len(body.encode("utf-8")) > 16384:
        reject(422, "Invalid Markdown file")
    if not isinstance(source, str) or not source.strip():
        reject(422, "Invalid persona source")
    source = source.strip()[:200]
    current = db.execute(
        "SELECT body FROM persona WHERE owner=? AND name=?", (owner, name)
    ).fetchone()
    latest = db.execute(
        "SELECT version FROM persona_versions WHERE owner=? AND name=? ORDER BY version DESC LIMIT 1",
        (owner, name),
    ).fetchone()
    version = latest[0] if latest else 0
    if expected is not None and expected != version:
        reject(409, "Persona document changed")
    if current and current["body"] == body:
        return {"name": name, "version": version, "changed": False}
    now = time.time()
    version += 1
    action = action or ("created" if not current else "updated")
    db.execute(
        "INSERT INTO persona(owner,name,body) VALUES(?,?,?) ON CONFLICT(owner,name) DO UPDATE SET body=excluded.body",
        (owner, name, body),
    )
    db.execute(
        "INSERT INTO persona_versions(owner,name,version,body,changed_at,action,source,actor,task_id) VALUES(?,?,?,?,?,?,?,?,?)",
        (owner, name, version, body, now, action, source, actor, task_id or ""),
    )
    from . import context_window as cw
    if cw.enabled() and db.execute("SELECT 1 FROM sqlite_master WHERE name='experience'").fetchone():
        from . import archive
        archive.event(db,owner,"persona_change",task=task_id,state=action,source=actor,
                      meta={"document":name,"version":version,"origin":source})
    record(db, "persona_changed", f"{name}:{action}:{actor}")
    return {"name": name, "version": version, "updated_at": now, "source": source, "changed": True}


def remember(db, owner, kind, source, body, provenance=None, *, actor="user", task_id=""):
    provenance = provenance or ("external_data" if kind == "external" else "user_fact")
    from . import archive, layers, context_window as cw
    body = body.strip()
    source = str(source)[:200]
    if cw.enabled():
        body,source=archive.clean(body),archive.clean(source)
        if actor=="model" and provenance!="external_data":
            provenance="model_inference"
            if kind=="core":
                kind="semantic"
    if not body or len(body) > 8192:
        reject(422, "Invalid memory length")
    row = db.execute(
        "SELECT id FROM memories WHERE owner=? AND kind=? AND source=? AND body=? AND deleted=0",
        (owner, kind, source, body),
    ).fetchone()
    if row:
        return row[0]
    if kind=="core" and cw.enabled() and actor!="migration":
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        layers.capacity(db,owner,0,body)
    now = time.time()
    mid = db.execute(
        "INSERT INTO memories(owner,kind,source,body,deleted,version,provenance,created_at,updated_at,deleted_at) VALUES(?,?,?,?,0,1,?,?,?,NULL)",
        (owner, kind, source, body, provenance, now, now),
    ).lastrowid
    db.execute(
        "INSERT INTO versions(id,version,body,deleted,changed_at,action,source,provenance,actor,task_id) VALUES(?,1,?,0,?,'created',?,?,?,?)",
        (mid, body, now, source, provenance, actor, task_id or ""),
    )
    layers.annotate(db,mid,1,task=task_id)
    return mid


def revise(db, owner, mid, expected, body=None, deleted=0, rollback=None, *, actor="user", task_id="", agent_managed=False, personal=False):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        "SELECT * FROM memories WHERE id=? AND owner=?", (mid, owner)
    ).fetchone()
    if not row:
        reject(404, "Unknown memory")
    if expected != row["version"]:
        reject(409, "Memory changed")
    provenance = row["provenance"]
    if rollback is not None:
        old = db.execute(
            "SELECT body,deleted,provenance FROM versions WHERE id=? AND version=?",
            (mid, rollback),
        ).fetchone()
        if not old:
            reject(404, "Unknown version")
        body, deleted = old["body"], old["deleted"]
        provenance = old["provenance"] or provenance
    from . import archive, layers, context_window as cw
    kind=row["kind"]
    if rollback is not None:
        kind=layers.info(db,mid,rollback).get("memory_kind") or kind
    if cw.enabled() and body is not None and rollback is None:
        body=archive.clean(body)
        if actor=="model" and provenance!="external_data":
            provenance="model_inference"
            if row["kind"]=="core":
                kind="semantic"
        elif actor=="user" and row["kind"]!="external":
            provenance="user_fact"
    life = db.execute("SELECT phase,why FROM life_revision WHERE mid=? AND version=?", (mid,rollback or expected)).fetchone()
    if life:
        if actor=="model" and not personal and (body is not None or rollback or row["deleted"]):
            reject(409,"Use self_reflect for personal revisions")
        if body is not None and not rollback:
            provenance="model_inference" if actor=="model" else "personal_note"
            if not 0<len(body.strip())<=320:
                reject(422,"个体记录限 1 到 320 字")
        db.execute("INSERT INTO life_revision VALUES(?,?,?,?)",(mid,expected+1,life[0],life[1] if body is None or rollback else "手动修订"))
    if body is None:
        body = row["body"]
    if cw.enabled() and kind=="core" and not deleted:
        layers.capacity(db,owner,mid,body)
    if kind!=row["kind"]:
        db.execute("UPDATE memories SET kind=? WHERE id=?",(kind,mid))
    body = body.strip()
    if not body:
        reject(422, "Memory content cannot be empty")
    now = time.time()
    was_deleted = bool(row["deleted"])
    action = "rollback" if rollback is not None else "deleted" if deleted else "restored" if was_deleted else "updated"
    db.execute(
        "UPDATE memories SET version=version+1,body=?,deleted=?,provenance=?,updated_at=?,deleted_at=? WHERE id=? AND owner=?",
        (body, int(bool(deleted)), provenance, now, now if deleted else None, mid, owner),
    )
    db.execute(
        "INSERT INTO versions(id,version,body,deleted,changed_at,action,source,provenance,actor,task_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (mid, expected + 1, body, int(bool(deleted)), now, action, row["source"], provenance, actor, task_id or ""),
    )
    if deleted:
        if not agent_managed:
            db.execute(
                "INSERT OR REPLACE INTO context_floor SELECT ?,coalesce(max(id),0) FROM turns WHERE owner=?",
                (owner, owner),
            )
            db.execute(
                "INSERT OR REPLACE INTO consolidation SELECT owner,upto FROM context_floor WHERE owner=?",
                (owner,),
            )
            db.execute(
                "UPDATE memories SET deleted=1 WHERE owner=? AND provenance='task_event' AND source LIKE 'local-digest:%'",
                (owner,),
            )
            db.execute(
                "UPDATE agent_task SET status='cancelled',reason='Memory changed' WHERE owner=? AND status IN ('running','waiting')",
                (owner,),
            )
            db.execute("DELETE FROM pending WHERE owner=?", (owner,))
        db.execute(
            "INSERT OR IGNORE INTO erased VALUES(?,?,?,?)",
            (owner, mid, row["kind"], row["source"]),
        )
    elif was_deleted or rollback is not None:
        db.execute("DELETE FROM erased WHERE owner=? AND mid=?", (owner, mid))
    layers.annotate(db,mid,expected+1,task=task_id,rollback=rollback)
    return expected + 1


def recall(db, owner, query="", limit=30, *, include_deleted=False, kind=None):
    from . import layers
    condition,value=layers.search_condition(db,query)
    where = "owner=? AND "+condition
    values = [owner, value]
    if not include_deleted:
        where += " AND deleted=0"
    if kind:
        where += " AND kind=?"
        values.append(kind)
    values.append(limit)
    return [
        dict(r)
        for r in db.execute(
            layers.SELECT+f"WHERE {where} ORDER BY updated_at DESC,id DESC LIMIT ?",
            values,
        )
    ]


def reserve(root, model, cap, now=None, token_cap=0):
    now = now or dt.datetime.now(UTC)
    tomorrow = dt.datetime.combine(
        now.date() + dt.timedelta(days=1), dt.time(), tzinfo=UTC
    )
    if (tomorrow - now).total_seconds() <= 65:
        reject(503, "UTC period rollover guard")
    day = now.date().isoformat()
    rid = uuid.uuid4().hex
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        cfg = settings(db)
        from .taskstore import reserve_group

        reserve_group(db, rid, cap, token_cap, cfg)
        if cfg.get("billing_frozen"):
            reject(503, "Provider exceeded configured bound")
        for col, period in (("day", day), ("month", day[:7])):
            used = db.execute(
                f"SELECT coalesce(sum(cost),0) FROM ledger WHERE {col}=?", (period,)
            ).fetchone()[0]
            if used + cap > cfg[col]:
                reject(402, "Local budget exhausted")
        db.execute(
            "INSERT INTO ledger VALUES(?,?,?,?,?,'held',0,0)",
            (rid, day, day[:7], model, cap),
        )
    return rid


def settle(root, rid, cost=None, tokens=(0, 0), state="uncertain"):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT cost,state FROM ledger WHERE id=?", (rid,)).fetchone()
        if not row or row["state"] != "held":
            return
        if state == "bound_exceeded" or (cost is not None and cost > row["cost"]):
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES('billing_frozen','true')"
            )
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES('freeze_id',?)",
                (json.dumps(rid),),
            )
            state = "bound_exceeded"
        if state in ("settled", "bound_exceeded"):
            db.execute(
                "UPDATE task_charge SET tokens=? WHERE rid=?", (sum(tokens), rid)
            )
        db.execute(
            "UPDATE ledger SET cost=?,state=?,input=?,output=? WHERE id=?",
            (row["cost"] if cost is None else cost, state, *tokens, rid),
        )


def backup(root):
    name = dt.datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".sqlite"
    tmp = root / "backups" / (name + ".partial")
    with connect(root) as src, contextlib.closing(sqlite3.connect(tmp)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Snapshot failed")
    tmp.replace(root / "backups" / name)
    for path in sorted((root / "backups").glob("*.sqlite"))[:-7]:
        path.unlink(missing_ok=True)
    return name


def restore(root, name):
    import re

    if not re.fullmatch(r"[0-9]{8}T[0-9]{12}\.sqlite", name):
        reject(422, "Invalid snapshot")
    path = root / "backups" / name
    if not path.is_file() or path.is_symlink():
        reject(404, "Unknown snapshot")
    with connect(root) as db:
        db.execute("ATTACH DATABASE ? AS snap", (str(path),))
        if db.execute("PRAGMA snap.quick_check").fetchone()[0] != "ok":
            reject(422, "Invalid snapshot")
        db.execute("BEGIN IMMEDIATE")
        tables = ("persona", "persona_versions", "turns", "memories", "versions", "consolidation")
        snapshots = {
            row[0] for row in db.execute(
                "SELECT name FROM snap.sqlite_master WHERE type='table'"
            )
        }
        if "companion" in snapshots:
            db.execute("INSERT OR IGNORE INTO main.companion(owner,uid,created) SELECT owner,uid,created FROM snap.companion")
        snapshot_provenance = "provenance" in {
            r[1] for r in db.execute("PRAGMA snap.table_info(memories)")
        } if "memories" in snapshots else False
        from . import archive
        db.execute("UPDATE reflection SET enabled=0,token='',cursor=0,status='restored'")
        db.execute("""UPDATE checkin SET prefs=json_set(prefs,'$.enabled',json('false')),
                      token='',next_at=0,cursor=0,deferred_ref=0,status='restored',notice='',last_ref=0""")
        db.execute("""UPDATE notices SET push_state='web' WHERE id LIKE 'checkin:%' AND push_state='pending'""")
        for table in (*archive.INDEXES,"context_session"):
            db.execute(f"DELETE FROM main.{table}")
        tables += (*archive.INDEXES,"context_session")
        for table in tables:
            if table not in snapshots:
                # Older backups predate the audit tables. Clear histories from
                # the current database and recreate a single legacy snapshot
                # entry below so they cannot be paired with the wrong content.
                if table == "persona_versions" and "persona" in snapshots:
                    db.execute("DELETE FROM main.persona_versions")
                elif table == "versions" and "memories" in snapshots:
                    db.execute("DELETE FROM main.versions")
                continue
            db.execute(f"DELETE FROM main.{table}")
            source = {r[1] for r in db.execute(f"PRAGMA snap.table_info({table})")}
            columns = [r[1] for r in db.execute(f"PRAGMA main.table_info({table})") if r[1] in source]
            if columns:
                names = ",".join(columns)
                db.execute(f"INSERT INTO main.{table}({names}) SELECT {names} FROM snap.{table}")
        db.execute("""INSERT OR IGNORE INTO persona_versions
            (owner,name,version,body,changed_at,action,source,actor,task_id)
            SELECT p.owner,p.name,1,p.body,0,'legacy','unknown','migration',''
            FROM persona p WHERE NOT EXISTS
              (SELECT 1 FROM persona_versions v WHERE v.owner=p.owner AND v.name=p.name)""")
        if not snapshot_provenance:
            db.execute(
                "UPDATE memories SET provenance='legacy_unverified' WHERE version>1"
            )
        db.execute("""UPDATE memories SET provenance=CASE WHEN kind='external' THEN 'external_data'
        WHEN source='confirmed-tool' THEN 'model_inference' WHEN source LIKE 'local-digest:%' THEN 'task_event' ELSE provenance END""")
        db.execute("""UPDATE memories SET deleted=1 WHERE EXISTS(SELECT 1 FROM erased e WHERE e.owner=memories.owner
            AND e.mid=memories.id AND e.kind=memories.kind AND e.source=memories.source)""")
        db.execute("""UPDATE memories SET deleted=1 WHERE provenance='task_event' AND source LIKE 'local-digest:%'
                    AND owner IN (SELECT owner FROM context_floor)""")
        if "memories" in snapshots:
            # A legacy or partial backup may contain the current note but not
            # its latest audit row. Recreate that state without inventing a
            # timestamp; use updated_at only when the snapshot has one.
            db.execute("""INSERT OR IGNORE INTO versions
                (id,version,body,deleted,changed_at,action,source,provenance,actor,task_id)
                SELECT m.id,m.version,m.body,m.deleted,m.updated_at,'legacy',m.source,m.provenance,'legacy',''
                FROM memories m WHERE NOT EXISTS
                  (SELECT 1 FROM versions v WHERE v.id=m.id AND v.version=m.version)""")
        db.execute(
            """UPDATE context_floor SET upto=max(upto,coalesce((SELECT max(id) FROM turns WHERE owner=context_floor.owner),0))"""
        )
        db.execute("""INSERT OR REPLACE INTO consolidation SELECT f.owner,max(f.upto,coalesce(c.upto,0))
                      FROM context_floor f LEFT JOIN consolidation c ON c.owner=f.owner""")
        db.execute(
            "UPDATE agent_task SET status='cancelled',reason='Content restored' WHERE status IN ('waiting','running')"
        )
        db.execute("DELETE FROM pending")
        archive.initialize(db, rebuild=True)
        record(db, "content_restored", name)


def write_audit(root, event, detail=""):
    with connect(root) as db:
        record(db, event, detail)


def setting(root, name):
    with connect(root) as db:
        return settings(db)[name]


def claim_event(root, channel, event):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        owner = db.execute(
            "SELECT owner FROM bindings WHERE channel=?", (channel,)
        ).fetchone()
        if not owner:
            reject(403, "Unbound account")
        if not db.execute("INSERT OR IGNORE INTO events VALUES(?)", (event,)).rowcount:
            return None
        return owner[0]
