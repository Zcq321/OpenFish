"""Progress comes from the executor's events, never a guess or an extra model call."""
import asyncio
import contextlib
import json
import re
import time
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from . import archive, events, outreach
from .store import connect

LABELS = {
    "file_list": "查看目录", "file_read": "读取文件", "file_write": "写入文件", "file_patch": "应用补丁",
    "file_edit": "编辑文件", "file_search": "检索文件", "shell": "执行命令", "web_read": "读取网页",
    "search": "查询资料", "web_search": "联网搜索", "weather": "查询天气", "current_time": "核对时间",
    "history_read": "回看经历", "history_search": "查找经历", "memory_search": "检索记忆",
    "file_send": "交付文件", "qq_send": "发送消息", "remind": "设置提醒", "process_start": "启动后台任务",
    "process_logs": "读取日志", "process_status": "检查进程", "process_stop": "停止进程",
    "schedule_agent": "管理定时任务", "self_reflect": "整理想法",
    "douyin_video": "查看视频", "douyin_comments": "读取评论", "task_step": "更新任务进度",
}
STAGES = {
    "waiting": "等待处理", "model": "正在整理思路", "verify": "正在核对结果",
    "retry": "连接暂时不稳定，正在重试", "split": "参数不完整，正在拆分操作",
    "continue": "正在续写上一段", "oversize": "输入较长，正在分段处理",
    "after": "正在整理工具返回的内容",
}


def label(name):
    if name in LABELS:
        return LABELS[name]
    if name.startswith("memory_"):
        return "整理记忆"
    if name.startswith("persona_"):
        return "处理人格文档"
    return "调用工具"


def preview(value, limit=600):
    """Strip secrets before truncating, including arbitrary shell environment names."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError, RecursionError):
            # Even a partial JSON record must not expose a shell environment.
            value = re.sub(r'("env"\s*:\s*\{).*', r'\1[hidden]}', value, flags=re.S)
    if isinstance(value, dict) and "env" in value:
        value = dict(value, env="[hidden]")
    body = archive.clean(value) if isinstance(value, str) else archive.encode(value)
    body = re.sub(r'(?i)(--(?:password|api[-_]?key|secret|token)[= ]+)[^\s"\\]+', r'\1[hidden]', body)
    if len(body)>limit:
        return body[:limit-1]+"…"
    return body


class Monitor:
    def __init__(self, push=None):
        self.start = time.monotonic()
        self.push = push
        self.pending = {}
        self.task_id = ""
        self.done = self.failed = self.verified = self.rounds = 0
        self.stage = "waiting"
        self.last = ""

    def __call__(self, event):
        kind = event["type"]
        # An assistant draft can still be rejected by the evidence checks, and the
        # model's private reasoning isn't a work log. Neither goes to a client.
        if kind == "attempt":
            self.rounds += 1
            self.stage = "after" if self.done or self.failed else "model"
        elif kind == "stage":
            self.stage = event["stage"]
        elif kind == "verified":
            self.verified += 1
        elif kind == "tool":
            self.task_id = event.get("task_id", self.task_id)
            if event["phase"] == "start":
                self.pending[event["id"]] = event["name"]
            else:
                self.pending.pop(event["id"], None)
                if event.get("state") == "ok":
                    self.done += 1
                    self.last = label(event["name"])
                elif event.get("state") == "error":
                    self.failed += 1
                self.stage = "after"
        else:
            return
        if self.push:
            self.push(dict(event, elapsed=self.elapsed()))

    def elapsed(self):
        return max(0, int(time.monotonic() - self.start))

    def summary(self):
        parts = []
        if self.done:
            parts.append(f"已完成 {self.done} 次工具调用")
        if self.failed:
            parts.append(f"{self.failed} 次未成功")
        if self.verified:
            parts.append(f"已核验 {self.verified} 次文件变更")
        if self.pending:
            names = list(dict.fromkeys(label(name) for name in self.pending.values()))
            parts.append("正在" + "、".join(names[:3]))
        else:
            parts.append(STAGES.get(self.stage, "仍在处理"))
        return {"type": "progress", "elapsed": self.elapsed(), "task_id": self.task_id,
                "completed": self.done, "failed": self.failed, "active": len(self.pending),
                "summary": "，".join(parts) + "。"}


def line(event):
    return json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"


async def watch(work_factory, seconds, *, ping=15):
    """Backpressure is bounded. Tool events fit within the hard 150-call task cap."""
    queue = asyncio.Queue(maxsize=768)
    monitor = Monitor(queue.put_nowait)
    token = events.attach(monitor)
    try:
        work = asyncio.create_task(work_factory())
    finally:
        events.detach(token)
    clock = asyncio.get_running_loop().time
    due = clock() + seconds if seconds else float("inf")
    keepalive = clock() + ping
    waiter = None
    try:
        while not work.done() or not queue.empty():
            if not queue.empty() and (work.done() or clock() < min(due, keepalive)):
                yield line(queue.get_nowait())
                continue
            waiter = asyncio.create_task(queue.get())
            ready, _ = await asyncio.wait({work, waiter}, timeout=max(0, min(due, keepalive)-clock()),
                                          return_when=asyncio.FIRST_COMPLETED)
            if waiter in ready:
                yield line(waiter.result())
            else:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            waiter = None
            now = clock()
            if work.done():
                continue
            if now >= due:
                yield line(monitor.summary())
                due = now + seconds
                keepalive = now + ping
            elif now >= keepalive:
                yield line({"type": "ping"})
                keepalive = now + ping
        try:
            result = await work
            yield line({"type": "final", "result": result})
        except HTTPException as exc:
            detail = exc.detail
            if isinstance(detail, dict):
                detail = detail.get("detail") or detail.get("reason") or "这项操作没有完成。"
            yield line({"type": "error", "status": exc.status_code, "detail": archive.clean(detail)[:320]})
        except asyncio.CancelledError:
            raise
        except Exception:
            yield line({"type": "error", "status": 500, "detail": "这项任务没有完成。已执行的步骤可以在任务页查看。"})
        yield line({"type": "done"})
    finally:
        if waiter is not None:
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
        if not work.done():
            work.cancel()
        await asyncio.gather(work, return_exceptions=True)


def stream(root, owner, work_factory):
    async def body():
        prefs = await asyncio.to_thread(outreach.preferences, root, owner)
        async with contextlib.aclosing(watch(work_factory, prefs.progress_seconds)) as feed:
            async for event in feed:
                yield event
    return StreamingResponse(body(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def qq_interval(pref):
    return max(30, pref.progress_seconds)


@contextlib.asynccontextmanager
async def qq_reports(root, owner, send):
    """Opt-in passive reports, never a fresh outbound conversation. Reserve slots for the answer."""
    pref = await asyncio.to_thread(outreach.preferences, root, owner)
    monitor = Monitor()
    monitor.sent = 0
    if not pref.qq_progress or not pref.progress_seconds:
        yield monitor
        return
    token = events.attach(monitor)

    async def loop():
        while monitor.sent < 2:
            await asyncio.sleep(qq_interval(pref))
            if not (monitor.pending or monitor.done or monitor.failed):
                continue
            fresh = await asyncio.to_thread(outreach.preferences, root, owner)
            if not fresh.qq_progress or not fresh.progress_seconds:
                return
            monitor.sent += 1
            try:
                await asyncio.wait_for(send(monitor.summary()["summary"], monitor.sent), timeout=8)
            except Exception:
                # Failure/uncertainty must not trigger another send or lose the main answer.
                return

    reporter = asyncio.create_task(loop())
    try:
        yield monitor
    finally:
        events.detach(token)
        reporter.cancel()
        await asyncio.gather(reporter, return_exceptions=True)


def records(db, owner, tid):
    """A compact, redacted projection shared by the task page and chat history."""
    rows = db.execute("""SELECT a.seq,a.name,a.status,a.elapsed_ms,a.outcome FROM task_attempt a
        JOIN agent_task t ON t.id=a.task AND t.owner=? WHERE t.id=? ORDER BY a.seq""", (owner, tid))
    result = [dict(seq=r["seq"], name=r["name"], state=r["status"], ms=r["elapsed_ms"],
                   result=preview(r["outcome"] or "")) for r in rows]
    requests = {}
    called = {}
    verified = set()
    for x in db.execute("""SELECT kind,state,meta,substr(body,1,2048) body FROM experience
        WHERE owner=? AND task=? AND kind IN ('tool_request','tool_execute','tool_result','tool_review','artifact') ORDER BY id""",
        (owner, tid)):
        meta = json.loads(x["meta"])
        if x["kind"] == "tool_request":
            requests[meta.get("call")] = preview(x["body"] or "", 1500)
        elif x["kind"] == "artifact" and x["state"] == "verified" and meta.get("call"):
            verified.add(meta["call"])
        elif "seq" in meta:
            called[meta["seq"]] = meta.get("call")
    for item in result:
        cid = called.get(item["seq"])
        item["arguments"] = requests.get(cid, "")
        item["verified"] = cid in verified
    return result


def snapshot(root, owner, tid):
    from .store import reject
    with connect(root) as db:
        row = db.execute("""SELECT id,status,prompt,created,reason,reply,steps,attempts,rounds
                     FROM agent_task WHERE owner=? AND id=?""", (owner, tid)).fetchone()
        if not row:
            reject(404, "Unknown task")
        obj = dict(row)
        obj["prompt"] = archive.clean(obj["prompt"])[:140]
        obj["reply"] = archive.clean(obj["reply"])[:1024]
        obj["steps"] = archive.safe(json.loads(obj["steps"]))
        obj["usage"] = dict(db.execute("""SELECT coalesce(sum(l.cost),0) AS micro_usd,
            coalesce(sum(c.tokens),0) AS tokens FROM task_charge c JOIN ledger l ON l.id=c.rid
            WHERE c.task=?""", (tid,)).fetchone())
        obj["records"] = records(db, owner, tid)
        return obj


def history(root, owner, thread):
    """Replay real actions, never draft claims or internal retry instructions."""
    with connect(root) as db:
        rows = db.execute("""SELECT t.*,x.id AS event FROM (SELECT id,owner,role,body,task_id
            FROM turns WHERE owner=? AND thread=? ORDER BY id DESC LIMIT 160) t
            LEFT JOIN experience x ON x.turn_id=t.id AND x.owner=t.owner ORDER BY t.id""",
            (owner, thread)).fetchall()
        tasks = db.execute("""SELECT t.*, (SELECT min(x.id) FROM experience x
              WHERE x.owner=t.owner AND x.task=t.id) AS event
          FROM (SELECT id,owner,substr(prompt,1,32768) AS prompt,status,reply,reason,sources
            FROM agent_task WHERE owner=? AND thread=? AND (attempts>0 OR status!='completed')
            ORDER BY created DESC LIMIT 30) t""", (owner, thread)).fetchall()
        by_id = {t["id"]: t for t in tasks}
        out = []

        def append_steps(tid):
            for r in records(db, owner, tid):
                cid = tid + "-" + str(r["seq"])
                out.append({"role": "assistant", "body": "", "content": "",
                            "tool_calls": [{"id": cid, "type": "function",
                                            "function": {"name": r["name"], "arguments": r["arguments"]}}]})
                out.append({"role": "tool", "tool_call_id": cid, "body": r["result"],
                            "content": r["result"], "state": r["state"], "verified": r["verified"], "ms": r["ms"]})

        # Merge unfinished work at its original position instead of moving old
        # errors below a newer answer. Completed turns keep their canonical order.
        seen = {r["task_id"] for r in rows if r["task_id"]}
        pending = sorted((t for t in tasks if t["status"] != "completed" and t["id"] not in seen
                          and (not rows or len(rows) < 160 or (t["event"] or 0) >= (rows[0]["event"] or 0))),
                         key=lambda t: t["event"] or 0, reverse=True)
        def append_pending(task):
            prompt = archive.clean(task["prompt"])
            out.append({"role": "user", "body": prompt, "content": prompt})
            append_steps(task["id"])
            status = {"running": "任务仍在执行", "waiting": "等待确认", "paused": "任务已暂停",
                      "interrupted": "执行中断，可在任务页查看", "cancelled": "任务已取消"}.get(task["status"], "任务未完成")
            body = archive.clean(task["reply"] or status)
            out.append({"role": "assistant", "body": body, "content": body, "state": task["status"]})

        for row in rows:
            while pending and (pending[-1]["event"] or 0) < (row["event"] or 0):
                append_pending(pending.pop())
            msg = {"role": row["role"], "body": row["body"], "content": row["body"]}
            out.append(msg)
            task = by_id.get(row["task_id"])
            if task and row["role"] == "user":
                append_steps(row["task_id"])
            elif task and row["role"] == "assistant":
                msg["sources"] = archive.safe(json.loads(task["sources"] or "[]"))
        while pending:
            append_pending(pending.pop())
        return out
