import asyncio
import time
import os
from .store import connect, settings, backup, record


def tick(root, now=None):
    now = int(time.time()) if now is None else now
    source = os.environ.get("OPENFISH_PERSONA_DIR")
    if source:
        from .sync import sync

        try:
            sync(root, source)
        except (OSError, ValueError):
            with connect(root) as db:
                record(db, "markdown_reload_rejected")
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        cfg = settings(db)
        from .clockzone import zone
        import datetime as dt

        local = dt.datetime.fromtimestamp(now, zone(cfg["timezone"]))
        h = local.hour
        start, end = cfg["quiet_start"], cfg["quiet_end"]
        quiet = (start <= h < end) if start <= end else (h >= start or h < end)
        from .consolidate import consolidate

        consolidate(db)
        from .greetings import deliver

        deliver(db, now, quiet, local)
        if not quiet:
            for r in db.execute(
                "SELECT * FROM jobs WHERE due<=? AND delivered=0 ORDER BY due LIMIT 40",
                (now,),
            ).fetchall():
                db.execute(
                    "INSERT OR IGNORE INTO notices(id,owner,body,created) VALUES(?,?,?,?)",
                    (r["id"], r["owner"], r["body"], now),
                )
                from .archive import notice
                notice(db,r["owner"],r["id"],r["body"],now)
                db.execute("UPDATE jobs SET delivered=1 WHERE id=?", (r["id"],))
        db.execute("DELETE FROM pending WHERE expires<=?", (now,))
        db.execute(
            "UPDATE agent_task SET status='expired',reason='Approval expired' WHERE status='waiting' AND (deadline<=? OR proposal NOT IN (SELECT id FROM pending))",
            (now,),
        )
        db.execute("DELETE FROM audit WHERE id <= (SELECT max(id)-4000 FROM audit)")
        latest = (
            db.execute("SELECT max(at) FROM audit WHERE event='backup'").fetchone()[0]
            or 0
        )
    if cfg["backup_hours"] and now - latest >= cfg["backup_hours"] * 3600:
        name = backup(root)
        with connect(root) as db:
            record(db, "backup", name)


async def push_pending(root, now=None):
    from . import outreach
    from .qq import send_private, bound_user
    from .qq_official import CLIENTS, recipient
    now = int(time.time() if now is None else now)
    official = CLIENTS.get(root)
    use_onebot = bool(os.environ.get("OPENFISH_ONEBOT_API"))
    with connect(root) as db:
        db.execute("""UPDATE notices SET push_state='web' WHERE push_state='pending' AND id LIKE 'checkin:%'
                      AND created<?""", (now - outreach.STALE_SECONDS,))
        cfg = settings(db)
        current = outreach.local_time(cfg, now)
        if outreach.within(current.hour, cfg["quiet_start"], cfg["quiet_end"]):
            return
        if not use_onebot and not (official and official.ready):
            return
        # Avoid a backlog belonging to one unbound ID starving other owners.
        rows = [dict(r) for r in db.execute("""SELECT id,owner,body,created FROM (
            SELECT id,owner,body,created,row_number() OVER (PARTITION BY owner ORDER BY created) AS rn
            FROM notices WHERE push_state='pending') WHERE rn<=20 ORDER BY rn,created LIMIT 100""")]
    sent = 0
    for row in rows:
        if sent >= 20:
            break
        has_official = official and recipient(root, row["owner"], official.appid)
        if has_official and not official.ready:
            continue
        if not has_official:
            if not use_onebot:
                continue
            try:
                bound_user(root, row["owner"])
            except RuntimeError:
                continue
        with connect(root) as db:
            db.execute("BEGIN IMMEDIATE")
            if row["id"].startswith(outreach.PREFIX) and not outreach.delivery_allowed(root, db, row, now):
                db.execute("UPDATE notices SET push_state='web' WHERE id=? AND push_state='pending'", (row["id"],))
                continue
            claimed = db.execute("UPDATE notices SET push_state='sending' WHERE id=? AND push_state='pending'", (row["id"],)).rowcount
        if not claimed:
            continue
        sent += 1
        try:
            receipt = await send_private(root, row["owner"], row["body"])
            state = "sent" if isinstance(receipt, dict) and receipt.get("sent") else "uncertain"
        except (OSError, TimeoutError):
            state = "uncertain"
        except Exception:
            state = "failed"
        with connect(root) as db:
            db.execute("UPDATE notices SET push_state=? WHERE id=? AND push_state='sending'", (state, row["id"]))


async def run_schedules(root, registry, app):
    import datetime as dt
    from .clockzone import zone
    from .taskstore import Policy, create

    def load_due():
        with connect(root) as db:
            cfg = settings(db)
            rows = [dict(r) for r in db.execute(
                "SELECT * FROM agent_schedule WHERE enabled=1 AND next_due<=? ORDER BY next_due LIMIT 4",
                (int(time.time()),),
            )]
            return cfg, rows

    cfg, rows = await asyncio.to_thread(load_due)
    policy = Policy.model_validate(cfg["agent"])
    if policy.autonomous_daily_runs <= 0:
        return
    now = dt.datetime.now(zone(cfg.get("timezone", "UTC")))
    hour = now.hour
    start, end = cfg["quiet_start"], cfg["quiet_end"]
    quiet = (start <= hour < end) if start <= end else (hour >= start or hour < end)
    if quiet:
        return
    day = now.date().isoformat()
    for schedule in rows:
        with connect(root) as db:
            current = db.execute("SELECT * FROM agent_schedule WHERE id=? AND enabled=1", (schedule["id"],)).fetchone()
            if not current:
                continue
            runs = int(current["runs_today"]) if current["day"] == day else 0
            from .life import used
            if used(db,current["owner"],day) >= policy.autonomous_daily_runs:
                continue
            # Advance before launch: a restart will not immediately replay this schedule.
            due = int(time.time())
            next_due = due + int(current["interval_seconds"])
            db.execute("UPDATE agent_schedule SET next_due=?,day=?,runs_today=?,last_status='queued' WHERE id=?",
                       (next_due, day, runs + 1, current["id"]))
            pref = db.execute("SELECT selection FROM owner_preferences WHERE owner=?", (current["owner"],)).fetchone()
            selection = pref[0] if pref else ""
        try:
            tid = await asyncio.to_thread(create, root, current["owner"], current["prompt"], "chat", None, None, "schedule_" + current["id"], selection)
        except Exception:
            with connect(root) as db:
                db.execute("UPDATE agent_schedule SET last_status='budget_or_capacity' WHERE id=?", (current["id"],))
            continue
        with connect(root) as db:
            db.execute("UPDATE agent_schedule SET last_task=?,last_status='running' WHERE id=?", (tid, current["id"]))

        async def execute(schedule_id, owner, task_id):
            from . import engine
            try:
                result = await engine.drive(root, registry, owner, task_id)
                state = result.get("status", "completed")
            except Exception:
                state = "failed"
            with connect(root) as db:
                db.execute("UPDATE agent_schedule SET last_status=? WHERE id=?", (state, schedule_id))

        task = asyncio.create_task(execute(current["id"], current["owner"], tid))
        app.state.background.add(task)
        task.add_done_callback(app.state.background.discard)


async def maintenance(root, registry=None, app=None):
    """Keep independent heartbeats running even if e.g. an optional backup fails."""
    from .store import write_audit
    operations = [("tick", asyncio.to_thread, (tick, root))]
    if os.environ.get("OPENFISH_MODE") == "linux-agent":
        operations.append(("push", push_pending, (root,)))
        if registry is not None and app is not None:
            from . import life, outreach
            args = (root, registry, app)
            operations.extend((("schedules", run_schedules, args), ("life", life.heartbeat, args),
                               ("checkin", outreach.heartbeat, args)))
    for name, run, args in operations:
        try:
            await run(*args)
        except Exception:
            try:
                await asyncio.to_thread(write_audit, root, "maintenance_failed", name)
            except Exception:
                # A transient SQLite write error should not kill the scheduler either.
                pass


async def worker(root, registry=None, app=None):
    while True:
        await maintenance(root, registry, app)
        await asyncio.sleep(30)
