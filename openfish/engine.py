from . import database

"""Single-process async tool loop. SQLite owns approval and task commit boundaries."""
import asyncio
import hashlib
import json
import secrets
import time
from fastapi import HTTPException
from . import context_window as cw, core, evidence, events, provider, taskstore as ts, tools
from .store import connect, record, reject, settings

LIVE = {}

# One tool result may take this share of the model's input. The old fixed cut
# turned every web search on record into a 1,500-character excerpt: the sources
# list was always beyond it, so answers were built from results partly unseen.
RESULT_FLOOR = 6500
RESULT_CEILING = 128 * 1024

# A tool that keeps failing gets advice, then ends the task with the real
# reason. Without this one attempt on record repeated a failing call ten times
# until the round limit.
FAIL_NOTE = 2
FAIL_STOP = 4
REPEATED_FAILURE = (
    "同一个工具已经连续失败 {count} 次。不要再用相似的参数重复调用：先根据 error 说明找出原因并换一种做法；"
    "如果确实做不到，就如实告诉用户哪一步没有完成以及原因，不要声称已经完成。"
)
CUT_NOTE = "模型未能在输出上限内生成完整的工具参数，截断的操作未执行。"
DEPENDENCY_FAILED = (
    "This call depends on an earlier call in the same batch that did not succeed, so it was not run. "
    "Issue it in a later turn, once the values it needs exist."
)

# Said to the model when its final answer promises a file that no tool in this
# task ever wrote or sent. One extra round is enough: a model that repeats the
# claim is stopped instead of being allowed to hand the user a file that is not
# there.
UNBACKED_CLAIM = (
    "你刚才的回复说文件已经生成或发送，但这个任务里没有任何工具成功写出或发送过文件。"
    "不要声称没做过的事：现在就调用 file_write 把文件写进工作区，或用 file_send 把它发出去，然后再回答。"
)

# Said when the model ran out of output budget in the middle of a tool call, so
# the call was discarded and nothing ran. The file simply has to be written in
# several smaller calls; a second truncation stops the task as before.
TRUNCATED_TOOL = (
    "上次工具参数没有完整通过检查，整批均未执行。先缩小批次，只重发能完整生成的调用。"
    "长文件按函数或段落拆分，先写一段，再用 file_edit 替换唯一锚点，最后读回核对。"
)


def batch_issue(message, policy):
    calls = message.get("tool_calls") or []
    if message.get("truncated_tool") or (calls and message.get("finish_reason") == "length"):
        return "split"
    if not calls:
        return ""
    limit = policy.get("tool_input_kib", 128) * 1024
    if any(len(c["function"]["arguments"].encode()) > limit for c in calls):
        return "oversize"
    if len(ts.encode(calls).encode()) > min(512 * 1024, limit * 4):
        return "oversize"
    if any(tools.truncated_arguments(c["function"]["arguments"]) for c in calls):
        return "split"
    return ""


def result_budget(input_limit, kib=128):
    """UTF-8 bytes per tool. A zero override means auto, never a tiny 0-token window."""
    return max(RESULT_FLOOR, min(kib * 1024, int((input_limit or 65536) * 0.30)))


def _trimmed(node, keep, items):
    """Copy a result with every long text shortened and every long list shortened."""
    dropped = 0

    def cut(text):
        return text if len(text) <= keep else text[:keep] + f"…[已省略 {len(text) - keep} 字符]"

    def walk(item):
        nonlocal dropped
        if isinstance(item, str):
            return cut(item)
        if isinstance(item, dict):
            return {key: walk(value) for key, value in item.items()}
        if isinstance(item, (list, tuple)):
            kept = [walk(value) for value in item[:items]]
            dropped += max(0, len(item) - items)
            return kept
        return item

    return walk(node), dropped


def bounded_result(value, budget):
    """Shorten a tool result until it fits, keeping it one valid JSON object.

    The longest text fields and lists are shortened and the result says how
    much was left out, so the model never has to guess what it did not see.
    """
    for keep, items in ((96000, 100), (48000, 80), (24000, 60), (12000, 50),
                        (6000, 40), (3000, 24), (1200, 12), (500, 8), (160, 5)):
        out, dropped = _trimmed(value, keep, items)
        if len(ts.encode(out).encode()) + 480 <= budget:
            note = f"结果过长，已截断：长文本字段最多保留约 {keep} 字符，标记“…[已省略 N 字符]”之后的内容没有返回"
            if dropped:
                note += f"，较长的列表只保留了前 {items} 项、省略 {dropped} 项"
            out["_truncated"] = note + "。不要猜测被省略的内容；需要完整内容时，请缩小范围、分段读取（offset、行号）或翻页后重新查询。"
            return out
    # Even a pathological shape (many keys, CJK, escape-heavy JSON) gets an
    # accurate byte budget and cannot lose the failure flag used by dependencies.
    result = {"_truncated": "结果过大，已省略后面的内容。请分段读取或缩小范围。"}
    if "error" in value:
        excerpt = str(value["error"])[:180]
        while len(ts.encode(excerpt).encode()) > budget // 3:
            excerpt = excerpt[:len(excerpt)//2]
        result["error"] = excerpt or "Tool failed"
    sources = evidence.sources_from(value)[:3]
    if sources and len(ts.encode(sources).encode()) < budget // 3:
        result["sources"] = sources
    prefix = ts.encode(value)[:budget]
    lo, hi = 0, len(prefix)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(ts.encode(dict(result, excerpt=prefix[:mid])).encode()) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return dict(result, excerpt=prefix[:lo])


def tool_message(cid, value, budget=RESULT_FLOOR):
    body = ts.encode(value)
    if len(body.encode()) > budget:
        body = ts.encode(bounded_result(value, budget))
    return {"role": "tool", "tool_call_id": cid, "content": body}


def unbacked_claim(offered):
    """The correction for a reply that promises a file no tool produced, named after the tool this client has."""
    names = {t["function"]["name"] for t in offered}
    if "file_write" not in names and "computer_files" in names:
        return (
            "你刚才的回复说文件已经生成或发送，但这个任务里没有任何工具成功写出或发送过文件。"
            "不要声称没做过的事：现在就调用 computer_files，action 为 write，path 形如 桌面/名称.html，"
            "把文件真正写到桌面，然后再回答。"
        )
    return UNBACKED_CLAIM


def compact(trace, limit=24000):
    # Remove whole completed exchanges only. Never relabel content as user/system.
    groups = []
    for msg in trace:
        if msg["role"] == "assistant":
            groups.append([])
        if groups:
            groups[-1].append(msg)
    kept = []
    size = 0
    for g in reversed(groups):
        n = len(ts.encode(g).encode())
        if kept and size + n > limit:
            break
        kept.insert(0, g)
        size += n
    return [m for g in kept for m in g]


def load_context(root, owner, text, kind, thread="main", selection="", registry=None):
    with connect(root) as db:
        cfg = settings(db)
        names = cfg["tools"] if kind in ("chat", "reason") else []
        routes = cfg["routes"].get(kind, [])
    if cw.enabled():
        profile = core.selected_profile(root, registry, kind, selection)
        requested = cw.override(root, owner)
        limit = cw.prompt_limit(profile, requested) if profile else 65536
        definitions=tools.definitions(names)
        return core.context(root,owner,text,thread,profile,limit,definitions if profile and profile.functions else ()),definitions,limit
    limits = []
    if selection and registry:
        try:
            selected = json.loads(selection)[0]
            if selected in registry: limits = [registry[selected].input_limit]
        except (ValueError, TypeError, IndexError):
            pass
    if not limits and registry:
        limits = [registry[name].input_limit for name in routes if name in registry]
    context = core.context(root, owner, text, thread)
    if limits:
        context = core.fit_context(context, int(min(limits) * 0.6))
    return context, tools.definitions(names), min(limits) if limits else 24000


def fingerprint(name, raw):
    try:
        value = json.dumps(
            json.loads(raw), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
    except (ValueError, RecursionError):
        value = raw
    return hashlib.sha256((name + "\x00" + value).encode()).hexdigest()


def pause_for_confirmation(root, owner, tid, call, args, seq):
    pid = secrets.token_urlsafe(18)
    name = call["function"]["name"]
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        r = ts.active(db, tid)
        if name not in settings(db)["tools"]:
            reject(403, "Tool disabled")
        db.execute(
            "INSERT INTO pending VALUES(?,?,?,?,?)",
            (
                pid,
                owner,
                name,
                args.model_dump_json(),
                int(min(r["deadline"], time.time() + 300)),
            ),
        )
        db.execute(
            "UPDATE agent_task SET status='waiting',proposal=? WHERE id=?", (pid, tid)
        )
        db.execute(
            "UPDATE task_attempt SET status='waiting' WHERE task=? AND seq=?",
            (tid, seq),
        )
        record(db, "task_awaiting_approval", tid)
    return {"confirmation": pid, "tool": name, "arguments": args.model_dump()}


def apply_approval(root, owner, pid):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM agent_task WHERE proposal=? AND owner=? AND status='waiting'",
            (pid, owner),
        ).fetchone()
        if not row:
            # Migrate still-live legacy proposals; they have no resumable task.
            if db.execute(
                "SELECT id FROM agent_task WHERE proposal=?", (pid,)
            ).fetchone():
                reject(404, "Task stopped")
            return tools.confirm_tx(db, owner, pid), None
        ts.active(db, row["id"], "waiting")
        ts.check_spend(db, row["id"], row)
        batch = json.loads(row["batch"])
        call = batch[row["cursor"]]
        pending = db.execute(
            "SELECT name,args FROM pending WHERE id=? AND owner=?", (pid, owner)
        ).fetchone()
        if not pending:
            reject(404, "Approval expired")
        t = tools.SPEC.get(pending["name"])
        if (
            not t
            or call["function"]["name"] != t.name
            or t.parameters.model_validate_json(
                tools.split_arguments(call["function"]["arguments"])[0]
            ).model_dump_json()
            != pending["args"]
        ):
            reject(409, "Proposal no longer matches task")
        result = tools.confirm_tx(db, owner, pid)
        if cw.enabled():
            from .archive import event
            for kind,body,status in (("tool_execute","","confirmed"),("tool_result",result,"error" if "error" in result else "ok")):
                event(db,owner,kind,body,source="engine",state=status,task=row["id"],thread=row["thread"],
                      meta={"call":call["id"],"name":pending["name"]})
        trace = json.loads(row["trace"])
        trace.append(tool_message(call["id"], result))
        db.execute(
            "UPDATE agent_task SET trace=?,cursor=cursor+1,proposal=NULL,status='running' WHERE id=?",
            (ts.encode(trace), row["id"]),
        )
        db.execute(
            "UPDATE task_attempt SET status='confirmed' WHERE task=? AND status='waiting'",
            (row["id"],),
        )
        record(db, "task_resumed", row["id"])
        return result, row["id"]


async def confirm(root, registry, owner, pid, agent=None):
    result, tid = await database.call(apply_approval, root, owner, pid)
    if tid:
        try:
            await drive(root, registry, owner, tid, agent=agent)
        except HTTPException:
            pass  # The confirmed change is committed; its receipt remains valid.
    return result


async def one(root, owner, tid, call, policy, dependencies):
    from . import archive
    fn = call["function"]
    name = fn["name"]
    # Each kind of problem says what went wrong. One shared "Invalid arguments
    # or incomplete dependency" made a cut-off argument look like a dependency
    # problem, and the model repaired the wrong thing over and over.
    problem = tools.argument_problem(fn["arguments"])
    raw, after, valid = tools.split_arguments(fn["arguments"])
    t = tools.SPEC.get(name)
    if problem is None and any(not dependencies.get(cid, False) for cid in after):
        problem = DEPENDENCY_FAILED
    if problem is None and not t:
        problem = (
            f"Tool '{name}' is not available in this task, so it was not run. "
            "Use only the tools offered in this request, or answer without it."
        )
    key = fingerprint(name, raw)
    retries = (
        min(t.retries, policy["retries"])
        if t and t.idempotent and t.permission == "read"
        else 0
    )
    for attempt in range(retries + 1):
        try:
            seq = await database.call(ts.start_attempt, root, tid, name, key, attempt > 0)
        except ts.RepeatedRead as exc:
            # A repeated read is wasteful, not dangerous: the task keeps running
            # and the model is told to take the next step.
            return {"error": exc.detail}, None
        start = time.monotonic()
        status = "error"
        summary = ""
        meta = {"seq":seq,"name":name,"call":call["id"]}
        value = None
        executed = False
        try:
            if problem is not None:
                summary = problem
                return {"error": problem}, None
            args = await database.call(tools.validate, root, owner, name, raw)
            if t.confirmation:
                proposal = await database.call(pause_for_confirmation, root, owner, tid, call, args, seq)
                status = "waiting"
                return None, proposal
            if cw.enabled():
                await database.call(archive.task_log,root,tid,"tool_execute","","started",meta)
            executed = True
            async with asyncio.timeout(min(policy["tool_seconds"], t.timeout)):
                value = await t.run(root, owner, args)
            if not isinstance(value, dict):
                raise ValueError("Invalid tool return")
            if not evidence.successful(value):
                value.setdefault("error", "Command exited without success; inspect the output")
            summary = archive.encode(value)[:1500]
            status = "error" if "error" in value else "ok"
            return value, None
        except HTTPException as exc:
            summary = f"HTTP {exc.status_code} · {exc.detail}"
            if exc.status_code in (402, 403, 408, 409):
                raise
            # The framework's own reason, which names the field or the missing
            # record. "Invalid arguments or unavailable record" made every 404
            # and 422 look alike, so the model had to guess what to change.
            return {
                "error": str(exc.detail),
                "status": exc.status_code,
            }, None
        except (TimeoutError, OSError):
            summary = "Tool timed out or unavailable"
            if attempt == retries:
                return {"error": "Tool timed out or unavailable"}, None
            status = "retry"
        except asyncio.CancelledError:
            status = "interrupted"
            raise
        except Exception as exc:
            # The exception class tells the model what kind of failure this was
            # without echoing anything the tool was working on.
            summary = f"Tool failed; adjust inputs or plan ({type(exc).__name__})"
            return {"error": summary}, None
        finally:
            if cw.enabled():
                await database.call(archive.task_log,root,tid,"tool_result" if executed else "tool_review",
                    value if value is not None else {"error":summary or status},status,meta)
                if status == "ok":
                    verified = await asyncio.to_thread(archive.verify, root, tid, name, args, value, call["id"])
                    if verified:
                        events.emit("verified", id=call["id"], name=name, task_id=tid)
            if status != "waiting":
                await database.call(
                    ts.end_attempt,
                    root,
                    tid,
                    seq,
                    status,
                    (time.monotonic() - start) * 1000,
                    summary,
                )


def persist_group(root, tid, r, results, budget=RESULT_FLOOR):
    for call, (value, _) in zip(r["batch"][r["cursor"] :], results):
        r["trace"].append(tool_message(call["id"], value, budget))
        if not isinstance(value, dict):
            continue
        if not cw.enabled() or call["function"]["name"] in evidence.WEB:
            seen = {s["url"] for s in r["sources"] if isinstance(s, dict) and s.get("url")}
            for item in evidence.sources_from(value):
                if item["url"] not in seen and len(r["sources"]) < 30:
                    r["sources"].append(item)
                    seen.add(item["url"])
    r["cursor"] += len(results)
    ts.update(root, tid, cursor=r["cursor"], trace=r["trace"], sources=r["sources"])


async def run(root, registry, owner, tid, image, agent=None):
    r = await database.call(ts.fetch, root, owner, tid)
    p = r["policy"]
    context, offered, input_limit = await database.call(
        load_context, root, owner, r["prompt"], r["kind"], r["thread"], r["selection"], registry
    )
    if not r["selection"] or image:
        agent = None
    if agent:
        agent.guide(context, r)
    if image:
        context[-1]["content"] = [
            {"type": "text", "text": r["prompt"]},
            {"type": "image_url", "image_url": {"url": image}},
        ]
    budget = result_budget(input_limit, p.get("tool_result_kib", 128))
    # Preserve the owner's auto-selection for a fallback with a different context.
    requested = await database.call(cw.override, root, owner) if cw.enabled() else 0
    correction = None
    reviewed = 0
    async with asyncio.timeout(max(0, r["deadline"] - time.time())):
        unbacked = 0
        truncated = 0
        fails = {}
        while True:
            while r["cursor"] < len(r["batch"]):
                at = r["cursor"]
                group = [r["batch"][at]]

                def parallel(call):
                    t = tools.SPEC.get(call["function"]["name"])
                    return bool(t) and t.parallel and t.permission == "read"

                def depends(call):
                    return tools.split_arguments(call["function"]["arguments"])[1]

                def resource(call):
                    t = tools.SPEC.get(call["function"]["name"])
                    return t.exclusive_resource if t else ""

                if parallel(group[0]) and not depends(group[0]):
                    for item in r["batch"][at + 1 : at + p["parallel"]]:
                        if (
                            not parallel(item)
                            or depends(item)
                            or resource(item)
                            and any(resource(c) == resource(item) for c in group)
                        ):
                            break
                        group.append(item)
                # Native same-turn calls carry concrete inputs. Dependent reads must be issued after their inputs exist.
                earlier = {item["id"] for item in r["batch"][:at]}
                dependencies = {
                    m["tool_call_id"]: "error" not in json.loads(m["content"])
                    for m in r["trace"]
                    if m["role"] == "tool" and m["tool_call_id"] in earlier
                }

                async def invoke(call):
                    # Tell a watching client when each call starts and how it ended.
                    from . import archive, progress

                    name = call["function"]["name"]
                    shown = dict(id=call["id"], name=name, task_id=tid)
                    try:
                        shown["arguments"] = progress.preview(json.loads(call["function"]["arguments"]), 1500)
                    except (ValueError, TypeError):
                        shown["arguments"] = "参数格式不完整"
                    events.emit("tool", phase="start", **shown)
                    started, value, proposal, state = time.monotonic(), None, None, "interrupted"
                    try:
                        if call.get("_not_offered"):
                            value, proposal = {"error": f"Tool '{name}' was not offered for this request and was not run."}, None
                        elif agent and name in agent.computer_tools:
                            value, proposal = await agent.computer(r, call, dependencies)
                        elif agent and name == "desktop_action":
                            value, proposal = await agent.execute(r, call, dependencies)
                        else:
                            value, proposal = await one(root, owner, tid, call, p, dependencies)
                        state = (
                            "waiting" if proposal else "error"
                            if isinstance(value, dict) and "error" in value else "ok"
                        )
                        return value, proposal
                    finally:
                        end = dict(shown, state=state, ms=int((time.monotonic() - started) * 1000))
                        if state == "error":
                            end["error"] = archive.clean(value["error"])[:400]
                        elif state == "ok":
                            end["result"] = progress.preview(value, 600)
                        events.emit("tool", phase="end", **end)

                outcomes = await asyncio.gather(
                    *(invoke(c) for c in group),
                    return_exceptions=True,
                )
                completed = []
                stuck = None
                for call, out in zip(group, outcomes):
                    if isinstance(out, BaseException):
                        if completed:
                            await database.call(persist_group, root, tid, r, completed, budget)
                        raise out
                    if out[1]:
                        return {
                            "task_id": tid,
                            "status": "waiting",
                            "reply": "请核对并确认这项操作。",
                            "proposal": out[1],
                        }
                    name = call["function"]["name"]
                    if isinstance(out[0], dict) and "error" in out[0]:
                        fails[name] = fails.get(name, 0) + 1
                        if fails[name] == FAIL_NOTE:
                            out = (dict(out[0], advice=REPEATED_FAILURE.format(count=fails[name])), out[1])
                        elif fails[name] >= FAIL_STOP:
                            stuck = (name, fails[name])
                    else:
                        fails[name] = 0
                    completed.append(out)
                await database.call(persist_group, root, tid, r, completed, budget)
                if stuck:
                    # The same call keeps failing and the model keeps repeating it.
                    reason = f"Tool {stuck[0]} failed {stuck[1]} times in a row"
                    await database.call(ts.stop, root, owner, tid, "stopped", reason)
                    return {
                        "task_id": tid,
                        "status": "stopped",
                        "reason": reason,
                        "reply": "任务未完成：" + reason + "。可在任务记录中查看已完成的步骤。",
                    }
            if r["rounds"] >= p["iterations"]:
                reject(409, "Iteration limit reached")
            r["rounds"] += 1
            await database.call(ts.update, root, tid, rounds=r["rounds"])
            # Re-read the current tool policy at each new round; permissions are checked again per attempt.
            if r["rounds"] > 1:

                def current():
                    with connect(root) as db:
                        return (
                            tools.definitions(settings(db)["tools"])
                            if r["kind"] in ("chat", "reason")
                            else []
                        )

                offered = await asyncio.to_thread(current)
            if agent:
                offered = agent.offer(offered, r)
            trace_limit = max(2000, min(24000, int(input_limit * 0.45)))
            trace = r["trace"] if cw.enabled() else compact(r["trace"], trace_limit)
            options = {"selection": r["selection"]} if r["selection"] else {}
            if cw.enabled():
                options["context_limit"] = requested
            msg = await provider.completion(
                root, registry, r["kind"], (correction.guide(context) if correction else context) + trace, offered,
                **options, observe=True, repair=True,
            )
            correction = None
            issue = batch_issue(msg, p)
            calls = provider.guarded_batch(msg)
            if issue:
                events.emit("stage", stage=issue)
                # Output stopped inside a tool call, so its arguments are
                # incomplete and nothing from this message may run. The call is
                # left out of the trace: replaying broken arguments to the model
                # or the provider would only repeat the failure.
                if truncated >= 1:
                    await database.call(ts.update, root, tid, reply=CUT_NOTE)
                    reject(409, "Model output limit reached; recorded work is available in the task history")
                truncated += 1
                if cw.enabled():
                    correction = evidence.Gap(issue, TRUNCATED_TOOL, CUT_NOTE)
                else:
                    r["trace"].append({"role": "assistant", "content": CUT_NOTE})
                    r["trace"].append({"role": "user", "content": TRUNCATED_TOOL})
                    await database.call(ts.update, root, tid, trace=r["trace"])
                continue
            if not calls:
                reply = msg["content"] if cw.enabled() else msg["content"][:8192]
                if msg.get("finish_reason") == "length" and not cw.enabled():
                    await database.call(ts.update, root, tid, reply=reply)
                    reject(409, "Model output limit reached; recorded work is available in the task history")
                if cw.enabled():
                    from . import archive
                    gap = await asyncio.to_thread(evidence.review, root, tid, r["prompt"], reply, r["trace"], offered, context)
                    if gap:
                        await database.call(archive.log, root, owner, "model_text", "", task=tid, thread=r["thread"],
                                            state="unverified", meta={"reason": gap.kind})
                        if reviewed == 0 and r["rounds"] < p["iterations"]:
                            reviewed += 1
                            correction = gap
                            events.emit("stage", stage="verify", reason=gap.kind)
                            continue
                        await database.call(ts.update, root, tid, reply=gap.reply)
                        await database.call(ts.stop, root, owner, tid, "stopped", "Unverified " + gap.kind)
                        from . import attachments
                        return {"task_id": tid, "status": "stopped", "reply": gap.reply,
                                "sources": r["sources"], "attachments": attachments.take()}
                elif offered and core.claims_file(reply) and not await database.call(ts.wrote_file, root, tid):
                    # The answer promises a file this task never produced. Give the
                    # model one round to write it for real; a second claim stops
                    # the task instead of reaching the user as a completed answer.
                    from . import archive
                    await database.call(archive.log,root,owner,"model_text",reply,task=tid,thread=r["thread"],state="unverified")
                    unbacked += 1
                    if unbacked > 1:
                        reason = "Reply claimed a file that no tool wrote"
                        await database.call(ts.stop, root, owner, tid, "stopped", reason)
                        return {
                            "task_id": tid,
                            "status": "stopped",
                            "reason": reason,
                            "reply": "任务未完成：" + reason + "。可在任务记录中查看已完成的步骤。",
                        }
                    r["trace"].append({"role": "assistant", "content": reply})
                    r["trace"].append({"role": "user", "content": unbacked_claim(offered)})
                    await database.call(ts.update, root, tid, trace=r["trace"])
                    continue
                partial = msg.get("finish_reason") == "length"
                if partial:
                    reply += "\n\n（这段达到单次输出上限，已保留进度，可以让我接着写。）"
                # Files handed over in this turn are collected out of band, so
                # the download links never reach the model and it cannot invent
                # one. They are recorded with the turn instead.
                from . import attachments

                handed = attachments.take()
                await database.call(
                    finish, root, owner, tid, r["prompt"], reply, bool(r["trace"]), r["sources"],
                    handed, partial,
                )
                return {
                    "reply": reply,
                    "sources": r["sources"],
                    "attachments": handed,
                    "task_id": tid,
                    "status": "stopped" if partial else "completed",
                }
            prior = {c["id"] for m in r["trace"] for c in m.get("tool_calls", [])}
            for index, call in enumerate(calls):
                if call["id"] in prior:
                    # A provider that reuses an ID across turns still leaves each
                    # call traceable on its own.
                    call["id"] = f"{call['id'][:100]}-{r['rounds']}-{index}"
                    msg["tool_calls"][index]["id"] = call["id"]
            r["trace"].append(msg)
            r["batch"] = calls
            r["cursor"] = 0
            await database.call(
                ts.update, root, tid, trace=r["trace"], batch=calls, cursor=0
            )


def finish(root, owner, tid, text, reply, has_tools, sources=None, attachments=None, partial=False):
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        ts.active(db, tid)
        db.execute(
            "UPDATE agent_task SET status=?,reason=?,reply=?,batch='[]',cursor=0 WHERE id=?",
            ("stopped" if partial else "completed", "Output limit" if partial else "", reply, tid),
        )
        thread = db.execute("SELECT thread FROM agent_task WHERE id=?", (tid,)).fetchone()[0]
        core.write_turn(db, owner, text, reply, tid if has_tools or cw.enabled() else None, thread,
                        sources=sources, attachments=attachments)
        if cw.enabled():
            from . import archive
            counts = dict(db.execute("SELECT state,count(*) FROM experience WHERE owner=? AND task=? AND kind='tool_result' GROUP BY state",(owner,tid)))
            proof = db.execute("SELECT id FROM experience WHERE owner=? AND task=? AND kind='artifact' AND state='verified'",(owner,tid)).fetchall()
            outcome = ("verified_artifact" if proof else "tools_returned" if counts.get("ok") else
                       "no_successful_tool" if counts else "model_only")
            archive.event(db,owner,"task_outcome",source="engine",thread=thread,task=tid,state=outcome,
                          meta={"tools":counts,"artifacts":[r[0] for r in proof]})
        record(db, "task_partial" if partial else "task_completed", tid)


async def drive(root, registry, owner, tid, image=None, agent=None):
    token = ts.scope.set(tid)
    LIVE[(root, tid)] = asyncio.current_task()
    try:
        return await run(root, registry, owner, tid, image, agent)
    except (TimeoutError, asyncio.CancelledError, HTTPException) as exc:
        cancelled = isinstance(exc, asyncio.CancelledError)
        if (isinstance(exc, HTTPException) and exc.status_code == 502
                and cw.enabled() and agent is None):
            await database.call(ts.pause_task, root, owner, tid, reason="Provider unavailable")
            # Say what actually went wrong; "no response" hid rate limits,
            # refused requests and unreadable replies alike.
            detail = provider.failure.get()
            return {"task_id": tid, "status": "paused", "reason": "Provider unavailable", "detail": detail,
                    "reply": f"模型暂时没有响应，任务进度已保存。用 /tasks resume {tid} 接着做。"
                    + (f"（原因：{detail}）" if detail else "")}
        if cancelled:
            current = await database.call(ts.fetch, root, owner, tid)
            if current["status"] == "paused":
                return {"task_id": tid, "status": "paused", "reply": "任务已暂停。可用 /tasks resume 继续。"}
        reason = (
            "Task cancelled"
            if cancelled
            else (
                "Task deadline exceeded"
                if isinstance(exc, TimeoutError)
                else str(exc.detail)
            )
        )
        status = "cancelled" if cancelled else "stopped"
        await database.call(ts.stop, root, owner, tid, status, reason)
        if isinstance(exc, HTTPException) and exc.status_code not in (408, 409):
            raise HTTPException(
                exc.status_code,
                {"reason": reason, "task_id": tid, "status": status}
                | ({"detail": provider.failure.get()} if exc.status_code == 502 and provider.failure.get() else {}),
            ) from None
        return {
            "task_id": tid,
            "status": status,
            "reply": ("已停止这项任务。已执行的步骤保留在任务记录里。" if cancelled else
                      "任务未完成：" + reason + "。可在任务记录中查看已完成的步骤。"),
            "reason": reason,
        }
    except Exception:
        await database.call(
            ts.stop, root, owner, tid, "failed", "Internal task failure"
        )
        raise
    finally:
        if LIVE.get((root, tid)) is asyncio.current_task():
            LIVE.pop((root, tid), None)
        ts.scope.reset(token)


async def cancel(root, owner, tid):
    await database.call(
        ts.stop, root, owner, tid, "cancelled", "User cancelled or declined"
    )
    runner = LIVE.get((root, tid))
    if runner:
        runner.cancel()
    return {
        "task_id": tid,
        "status": (await database.call(ts.fetch, root, owner, tid))["status"],
    }


async def pause(root, owner, tid):
    await database.call(ts.pause_task, root, owner, tid)
    runner = LIVE.get((root, tid))
    if runner and runner is not asyncio.current_task():
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
    return {"task_id": tid, "status": (await database.call(ts.fetch, root, owner, tid))["status"]}


async def resume(root, registry, owner, tid):
    await database.call(ts.resume_task, root, owner, tid)
    asyncio.create_task(drive(root, registry, owner, tid))
    await asyncio.sleep(0)
    return {"task_id": tid, "status": "running"}


def history(root, owner, thread="main"):
    """Project each native exchange in order, closing unanswered calls with explicit status for display only."""
    if cw.enabled():
        from . import progress
        return progress.history(root, owner, thread)
    with connect(root) as db:
        turns = db.execute(
            "SELECT role,body,task_id FROM (SELECT id,role,body,task_id FROM turns WHERE owner=? AND thread=? ORDER BY id DESC LIMIT 160) ORDER BY id", (owner, thread)
        ).fetchall()
        groups = db.execute(
            "SELECT id,prompt,trace,status,reply FROM (SELECT * FROM agent_task WHERE owner=? AND thread=? AND trace!='[]' ORDER BY created DESC LIMIT 12) ORDER BY created",
            (owner, thread),
        ).fetchall()
    tasks = {g["id"]: g for g in groups}
    result = []

    def append(g):
        result.append({"role": "user", "body": g["prompt"], "content": g["prompt"]})
        pending = []
        for m in json.loads(g["trace"]):
            result.append(m | {"body": m.get("content") or ""})
            if m["role"] == "assistant":
                pending = [c["id"] for c in m.get("tool_calls", [])]
            elif m.get("tool_call_id") in pending:
                pending.remove(m["tool_call_id"])
        for cid in pending:
            m = tool_message(cid, {"status": g["status"], "result_recorded": False})
            result.append(m | {"body": m["content"]})
        if g["reply"]:
            result.append(
                {"role": "assistant", "content": g["reply"], "body": g["reply"]}
            )

    for r in turns:
        if r["task_id"] in tasks:
            if r["role"] == "user":
                append(tasks[r["task_id"]])
        else:
            result.append({"role": r["role"], "body": r["body"], "content": r["body"]})
    for g in groups:
        if g["status"] != "completed":
            append(g)
    return result
