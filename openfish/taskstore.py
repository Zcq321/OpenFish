"""Durable task records. Mutations use SQLite transactions; tools never get DB credentials from the model."""

from contextvars import ContextVar
import os
import json
import hashlib
import secrets
import time
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from . import context_window as cw
from .store import connect, record, reject, settings

scope = ContextVar("openfish_task", default=None)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    iterations: int = Field(default=50, ge=1, le=50)
    calls: int = Field(default=150, ge=1, le=150)
    parallel: int = Field(default=4, ge=1, le=8)
    seconds: int = Field(default=1800, ge=1, le=1800)
    tool_seconds: int = Field(default=120, ge=1, le=180)
    retries: int = Field(default=2, ge=0, le=2)
    tokens: int = Field(default=350000, ge=0, le=5000000)
    micro_usd: int = Field(default=100000, ge=0, le=1000000000)
    autonomous_daily_runs: int = Field(default=4, ge=0, le=50)
    tool_input_kib: int = Field(default=128, ge=8, le=256)
    tool_result_kib: int = Field(default=128, ge=8, le=256)


SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_task(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL,prompt TEXT NOT NULL,kind TEXT NOT NULL,
 status TEXT NOT NULL,created REAL NOT NULL,deadline REAL NOT NULL,policy TEXT NOT NULL,
 elapsed_seconds REAL NOT NULL DEFAULT 0,run_started REAL NOT NULL DEFAULT 0,
 rounds INTEGER DEFAULT 0,attempts INTEGER DEFAULT 0,trace TEXT DEFAULT '[]',
 batch TEXT DEFAULT '[]',cursor INTEGER DEFAULT 0,proposal TEXT UNIQUE,reason TEXT DEFAULT '',
 steps TEXT DEFAULT '{}',reply TEXT DEFAULT '',sources TEXT DEFAULT '[]');
CREATE INDEX IF NOT EXISTS task_owner ON agent_task(owner,created);
CREATE TABLE IF NOT EXISTS task_charge(rid TEXT PRIMARY KEY,task TEXT NOT NULL,tokens INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS charge_task ON task_charge(task);
CREATE TABLE IF NOT EXISTS task_attempt(task TEXT,seq INTEGER,name TEXT,signature TEXT,status TEXT,elapsed_ms INT DEFAULT 0,PRIMARY KEY(task,seq));
CREATE TABLE IF NOT EXISTS context_floor(owner TEXT PRIMARY KEY,upto INT);
CREATE TABLE IF NOT EXISTS context_budget(owner TEXT PRIMARY KEY,tokens INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS owner_preferences(owner TEXT PRIMARY KEY,selection TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS context_session(owner TEXT,thread TEXT,upto INTEGER NOT NULL,
 summary TEXT NOT NULL DEFAULT '', PRIMARY KEY(owner,thread));
CREATE TABLE IF NOT EXISTS erased(owner TEXT,mid INTEGER,kind TEXT,source TEXT,PRIMARY KEY(owner,mid,kind,source));
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def initialize(db):
    db.executescript(SCHEMA)
    columns = {r[1] for r in db.execute("PRAGMA table_info(agent_task)")}
    if "selection" not in columns:
        db.execute("ALTER TABLE agent_task ADD COLUMN selection TEXT NOT NULL DEFAULT ''")
    if "elapsed_seconds" not in columns:
        db.execute("ALTER TABLE agent_task ADD COLUMN elapsed_seconds REAL NOT NULL DEFAULT 0")
    if "run_started" not in columns:
        db.execute("ALTER TABLE agent_task ADD COLUMN run_started REAL NOT NULL DEFAULT 0")
    db.execute(
        "INSERT OR IGNORE INTO settings VALUES('agent',?)",
        (Policy().model_dump_json(),),
    )
    db.execute("INSERT OR IGNORE INTO settings VALUES('timezone','\"UTC\"')")
    cfg = settings(db)
    raw_agent = dict(cfg["agent"])
    defaults = Policy().model_dump()
    # One-time upgrade only. Saving e.g. a 300 s time limit must survive future starts.
    if "tool_input_kib" not in raw_agent:
        for key, old_value in {"iterations": 12, "calls": 30, "seconds": 300, "tool_seconds": 60}.items():
            if raw_agent.get(key) == old_value:
                raw_agent[key] = defaults[key]
    normalized = Policy.model_validate(raw_agent).model_dump()
    if normalized != cfg["agent"]:
        db.execute("UPDATE settings SET v=? WHERE k='agent'", (json.dumps(normalized),))
        cfg["agent"] = normalized
    if cfg.get("billing_frozen") and not cfg.get("freeze_id"):
        last = db.execute(
            "SELECT id FROM ledger WHERE state='bound_exceeded' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES('freeze_id',?)",
            (encode(last[0] if last else secrets.token_hex(16)),),
        )
    if "outcome" not in {r[1] for r in db.execute("PRAGMA table_info(task_attempt)")}:
        db.execute("ALTER TABLE task_attempt ADD COLUMN outcome TEXT DEFAULT ''")


def active(db, tid, status="running"):
    row = db.execute("SELECT * FROM agent_task WHERE id=?", (tid,)).fetchone()
    if not row or row["status"] != status:
        reject(409, "Task stopped")
    if time.time() >= row["deadline"]:
        reject(408, "Task deadline exceeded")
    return row


def create(root, owner, prompt, kind, tid=None, started=None, thread="main", selection=""):
    now = time.time() if started is None else started
    tid = tid or secrets.token_hex(12)
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        cfg = settings(db)
        db.execute(
            "UPDATE agent_task SET status='expired',reason='Approval expired' WHERE status='waiting' AND (deadline<=? OR proposal NOT IN (SELECT id FROM pending WHERE expires>?))",
            (now, now),
        )
        if (
            db.execute(
                "SELECT count(*) FROM agent_task WHERE status IN ('running','paused')"
            ).fetchone()[0]
            >= 8
        ):
            reject(429, "Task capacity reached")
        if (
            db.execute(
                "SELECT count(*) FROM agent_task WHERE owner=? AND status='waiting'",
                (owner,),
            ).fetchone()[0]
            >= 16
        ):
            reject(429, "Review pending approvals first")
        policy = Policy.model_validate(cfg["agent"])
        db.execute(
            "INSERT INTO agent_task(id,owner,prompt,kind,status,created,deadline,policy,thread,selection,run_started) VALUES(?,?,?,?,'running',?,?,?,?,?,?)",
            (
                tid,
                owner,
                prompt,
                kind,
                now,
                now + policy.seconds,
                policy.model_dump_json(),
                thread,
                selection,
                now,
            ),
        )
        if cw.enabled():
            from . import archive
            archive.event(db,owner,"task_start",prompt if thread!="main" else "",task=tid,thread=thread,
                          source="schedule" if thread.startswith("schedule_") else archive.channel.get(),
                          key="start:"+tid,meta={"kind":kind})
        record(db, "task_created", tid)
    return tid


def reserve_group(db, rid, cap, tokens, cfg):
    tid = scope.get()
    if not tid:
        return
    row = db.execute(
        "SELECT status,deadline,policy FROM agent_task WHERE id=?", (tid,)
    ).fetchone()
    limits = cfg["agent"]
    if row:
        if row["status"] != "running" or row["deadline"] <= time.time():
            reject(409, "Task stopped")
        limits = {k: min(v, limits[k]) for k, v in json.loads(row["policy"]).items()}
    spent, used = db.execute(
        "SELECT coalesce(sum(l.cost),0),coalesce(sum(c.tokens),0) FROM task_charge c JOIN ledger l ON l.id=c.rid WHERE c.task=?",
        (tid,),
    ).fetchone()
    if spent + cap > limits["micro_usd"] or used + tokens > limits["tokens"]:
        reject(402, "Task budget exhausted")
    db.execute("INSERT INTO task_charge VALUES(?,?,?)", (rid, tid, tokens))


def fetch(root, owner, tid):
    with connect(root) as db:
        row = db.execute(
            "SELECT * FROM agent_task WHERE owner=? AND id=?", (owner, tid)
        ).fetchone()
        if not row:
            reject(404, "Unknown task")
        obj = dict(row)
        for k in ("trace", "steps", "batch", "sources", "policy"):
            obj[k] = json.loads(obj[k])
        # Jobs paused on an older build may lack new fields.
        obj["policy"] = Policy.model_validate(obj["policy"]).model_dump()
        usage = db.execute(
            "SELECT coalesce(sum(l.cost),0) AS micro_usd, coalesce(sum(c.tokens),0) AS tokens FROM task_charge c JOIN ledger l ON l.id=c.rid WHERE c.task=?",
            (tid,),
        ).fetchone()
        obj["usage"] = dict(usage)
        obj["records"] = [
            dict(r)
            for r in db.execute(
                "SELECT seq,name,status,elapsed_ms,outcome FROM task_attempt WHERE task=? ORDER BY seq",
                (tid,),
            )
        ]
        return obj


def update(root, tid, **changes):
    if not changes.keys() <= set(
        "rounds trace batch cursor proposal status reason reply sources steps".split()
    ):
        raise ValueError("Invalid task update")
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        current = active(db, tid)
        if cw.enabled():
            from . import archive
            traces=changes.get("trace",[])
            if changes.get("batch") and traces and traces[-1].get("content"):
                archive.event(db,current["owner"],"model_text",traces[-1]["content"],task=tid,thread=current["thread"],
                              state="unverified",source="model")
            for call in changes.get("batch",[]):
                fn=call["function"]
                try:
                    args=json.loads(fn["arguments"])
                except (ValueError,TypeError):
                    args=fn["arguments"]
                archive.event(db,current["owner"],"tool_request",args,thread=current["thread"],task=tid,
                    source="model",state="proposed",meta={"call":call["id"],"name":fn["name"]})
            if "steps" in changes:
                archive.event(db,current["owner"],"plan",changes["steps"],thread=current["thread"],task=tid,source="model")
        db.execute(
            "UPDATE agent_task SET "
            + ",".join(k + "=?" for k in changes)
            + " WHERE id=?",
            (
                *[
                    encode(v) if isinstance(v, (dict, list)) else v
                    for v in changes.values()
                ],
                tid,
            ),
        )
        if "status" in changes:
            record(db, "task_" + changes["status"], tid)


def stop(root, owner, tid, status, reason):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT status,proposal FROM agent_task WHERE id=? AND owner=?",
            (tid, owner),
        ).fetchone()
        if not row:
            reject(404, "Unknown task")
        if row["status"] in ("running", "waiting") or (status=="cancelled" and row["status"] in ("paused","interrupted")):
            db.execute(
                "UPDATE agent_task SET status=?,reason=? WHERE id=?",
                (status, reason, tid),
            )
            db.execute("DELETE FROM pending WHERE id=?", (row["proposal"],))
            record(db, "task_" + status, tid)


def check_spend(db, tid, r):
    cfg = settings(db)
    p = json.loads(r["policy"])
    spent, used = db.execute(
        "SELECT coalesce(sum(l.cost),0),coalesce(sum(c.tokens),0) FROM task_charge c JOIN ledger l ON l.id=c.rid WHERE c.task=?",
        (tid,),
    ).fetchone()
    if (
        cfg.get("billing_frozen")
        or spent > min(cfg["agent"]["micro_usd"], p["micro_usd"])
        or used >= min(cfg["agent"]["tokens"], p["tokens"])
    ):
        reject(402, "Task budget unavailable")
    if spent and spent == min(cfg["agent"]["micro_usd"], p["micro_usd"]):
        reject(402, "Task budget exhausted")


# Read-only workspace tools. Repeating one of these is wasteful, not dangerous,
# so the task is told to move on instead of being stopped; a model that keeps
# looping is still stopped once REPEAT_LIMIT identical reads are on record.
READ_ONLY = {"file_read", "file_list", "file_search"}
REPEAT_LIMIT = 4
REPEAT_HINT = (
    "You already ran this exact read and nothing in the workspace has changed since. "
    "Do not repeat it: take the next step now, for example write the file with "
    "file_write, or answer the user with what you already have."
)


class RepeatedRead(HTTPException):
    """An identical read of an unchanged workspace; the task may still continue."""

    def __init__(self, detail=REPEAT_HINT):
        super().__init__(409, detail)


def start_attempt(root, tid, name, signature, retry):
    refused = None
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        r = active(db, tid)
        check_spend(db, tid, r)
        limits = json.loads(r["policy"])
        if r["attempts"] >= limits["calls"]:
            reject(409, "Tool call limit reached")
        prior = db.execute(
            "SELECT seq,status FROM task_attempt WHERE task=? AND signature=? ORDER BY seq DESC",
            (tid, signature),
        ).fetchall() if not retry else []
        if prior:
            # A verification rerun after a successful edit observes a different workspace.
            # Never allow this rule to replay an operation whose last outcome is unknown.
            wrote = db.execute(
                """SELECT 1 FROM task_attempt WHERE task=? AND seq>? AND status='ok'
                   AND name IN ('file_edit','file_write','file_patch','shell')""",
                (tid, prior[0]["seq"]),
            ).fetchone()
            # Looking at the workspace twice before writing anything is normal:
            # the agent lists the directory, then writes. That first repeat of
            # a plain read is harmless, so it is allowed once. Anything with a
            # side effect still needs a write to have happened first.
            can_verify = (
                os.environ.get("OPENFISH_MODE") == "linux-agent"
                and name in {"shell", *READ_ONLY}
                and len(prior) < 3
                and prior[0]["status"] in {"ok", "error"}
                and (wrote or (name in READ_ONLY and len(prior) < 2))
            )
            if not can_verify:
                if name in READ_ONLY and len(prior) < REPEAT_LIMIT and prior[0]["status"] in {"ok", "error"}:
                    # Refuse the call but keep the task alive: the model is told
                    # to take the next step instead of losing the whole run.
                    seq = r["attempts"] + 1
                    db.execute("UPDATE agent_task SET attempts=? WHERE id=?", (seq, tid))
                    db.execute(
                        "INSERT INTO task_attempt(task,seq,name,signature,status,elapsed_ms,outcome)"
                        " VALUES(?,?,?,?,'error',0,?)",
                        (tid, seq, name, signature, REPEAT_HINT[:1500]),
                    )
                    refused = seq
                else:
                    reject(409, "Repeated tool operation; cycle stopped")
        if refused is None:
            seq = r["attempts"] + 1
            db.execute("UPDATE agent_task SET attempts=? WHERE id=?", (seq, tid))
            db.execute(
                "INSERT INTO task_attempt(task,seq,name,signature,status) VALUES(?,?,?,?,'started')",
                (tid, seq, name, signature),
            )
            return seq
    raise RepeatedRead()


def wrote_file(root, tid):
    """True when this task really created, changed or delivered a file."""
    with connect(root) as db:
        if cw.enabled():
            return bool(db.execute("""SELECT 1 FROM experience WHERE task=? AND kind='artifact' AND state='verified'
                UNION ALL SELECT 1 FROM task_attempt WHERE task=? AND status='ok' AND name='file_send' LIMIT 1""",(tid,tid)).fetchone())
        return db.execute(
            """SELECT 1 FROM task_attempt WHERE task=? AND status='ok'
               AND name IN ('file_write','file_edit','file_patch','shell','file_send') LIMIT 1""",
            (tid,),
        ).fetchone() is not None


def end_attempt(root, tid, seq, status, msec, outcome=""):
    with connect(root) as db:
        db.execute(
            "UPDATE task_attempt SET status=?,elapsed_ms=?,outcome=? WHERE task=? AND seq=?",
            (status, int(msec), outcome[:1500], tid, seq),
        )


def plan(root, tid, args):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = active(db, tid)
        steps = json.loads(row["steps"])
        if args.key not in steps and len(steps) >= 20:
            reject(422, "Plan limit")
        steps[args.key] = {"text": args.text, "state": args.state}
        db.execute("UPDATE agent_task SET steps=? WHERE id=?", (encode(steps), tid))
        if cw.enabled():
            from . import archive
            task=db.execute("SELECT owner,thread FROM agent_task WHERE id=?",(tid,)).fetchone()
            archive.event(db,task["owner"],"plan",steps,thread=task["thread"],source="model",task=tid,state="reported")
    return {"steps": steps}


def recover(root):
    """Persist interruption and reconcile the uncommitted batch without replaying side effects."""
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        tasks = db.execute("SELECT id,trace,batch,cursor,run_started,elapsed_seconds FROM agent_task WHERE status='running'").fetchall()
        for row in tasks:
            trace = json.loads(row["trace"] or "[]")
            batch = json.loads(row["batch"] or "[]")
            cursor = int(row["cursor"] or 0)
            for call in batch[cursor:]:
                fn = call.get("function", {})
                raw = fn.get("arguments", "")
                try:
                    obj = json.loads(raw)
                    canonical = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                except Exception:
                    canonical = raw
                signature = hashlib.sha256((fn.get("name", "") + "\x00" + canonical).encode()).hexdigest()
                attempt = db.execute("SELECT status,outcome FROM task_attempt WHERE task=? AND signature=? ORDER BY seq DESC LIMIT 1", (row["id"], signature)).fetchone()
                if not attempt:
                    outcome = {"error": "Service restarted before this tool call began; inspect current files and process state before deciding whether to retry."}
                elif attempt["status"] == "ok":
                    try:
                        outcome = json.loads(attempt["outcome"])
                    except Exception:
                        outcome = {"result_excerpt": attempt["outcome"], "note": "Tool completed; verify the actual result."}
                else:
                    outcome = {"error": "Service restarted during this tool call. Its side-effect state is uncertain; inspect actual files/processes before retrying.", "previous_status": attempt["status"]}
                trace.append({"role": "tool", "tool_call_id": call.get("id", "recovery"), "content": json.dumps(outcome, ensure_ascii=False)})
            elapsed = float(row["elapsed_seconds"] or 0) + max(0, time.time() - float(row["run_started"] or time.time()))
            db.execute("UPDATE agent_task SET status='interrupted',reason='Service restarted; current calls reconciled without replay',trace=?,cursor=?,proposal=NULL,elapsed_seconds=?,run_started=0 WHERE id=?",
                       (json.dumps(trace, ensure_ascii=False, separators=(",", ":")), len(batch), elapsed, row["id"]))
            db.execute("UPDATE task_attempt SET status='unknown' WHERE task=? AND status='started'", (row["id"],))
        db.execute("DELETE FROM pending WHERE id IN (SELECT proposal FROM agent_task WHERE status='interrupted')")


def pause_task(root, owner, tid, reason="Paused by user"):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT status,proposal FROM agent_task WHERE id=? AND owner=?", (tid, owner)).fetchone()
        if not row: reject(404, "Unknown task")
        if row["status"] not in ("running", "waiting"):
            reject(409, "Task is not running")
        if row["proposal"]:
            db.execute("DELETE FROM pending WHERE id=? AND owner=?", (row["proposal"], owner))
        db.execute("UPDATE agent_task SET status='paused',reason=?,proposal=NULL,elapsed_seconds=elapsed_seconds+max(0,?-run_started),run_started=0 WHERE id=?", (reason,time.time(), tid))
        record(db, "task_paused", tid)


def resume_task(root, owner, tid):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT status,policy,elapsed_seconds FROM agent_task WHERE id=? AND owner=?", (tid, owner)).fetchone()
        if not row: reject(404, "Unknown task")
        if row["status"] not in ("paused", "interrupted"):
            reject(409, "Task is not paused or interrupted")
        now = time.time()
        remaining = json.loads(row["policy"])["seconds"] - float(row["elapsed_seconds"] or 0)
        if remaining <= 0: reject(408, "Task execution time limit reached")
        deadline = now + remaining
        db.execute("UPDATE agent_task SET status='running',deadline=?,run_started=?,reason='' WHERE id=?", (deadline, now, tid))
        record(db, "task_resumed", tid)



def expire_waiting(root, owner, tid, proposal, now=None):
    now = time.time() if now is None else now
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT status,deadline,proposal FROM agent_task WHERE id=? AND owner=?", (tid, owner)).fetchone()
        if not row or row["status"] != "waiting" or row["proposal"] != proposal:
            return False
        pending = db.execute("SELECT expires FROM pending WHERE id=? AND owner=?", (proposal, owner)).fetchone()
        if pending and min(row["deadline"], pending["expires"]) > now:
            return False
        db.execute("UPDATE agent_task SET status='expired',reason='Approval expired',proposal=NULL WHERE id=? AND owner=? AND status='waiting' AND proposal=?", (tid, owner, proposal))
        db.execute("DELETE FROM pending WHERE id=? AND owner=?", (proposal, owner))
        record(db, "task_expired", tid)
        return True

def owner_for_task(root, tid):
    with connect(root) as db:
        row = db.execute("SELECT owner FROM agent_task WHERE id=?", (tid,)).fetchone()
        return row[0] if row else None
