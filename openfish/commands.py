"""OpenClaw-compatible, program-handled Linux Agent commands."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import time
from pathlib import Path

from . import context_window as cw
from .store import connect, recall, revise, settings

HELP = """OpenFish Linux Agent 命令：
/status 查看模型、上下文、资源与任务
/context [auto|64k|数字] 查看或调整上下文 Token 预算
/budget [task|day|month 数值] 查看或调整调用额度上限
/compact [重点] 压缩当前会话上下文
/new 刷新活跃上下文，保留身份、记忆与档案
/self 查看个体目标、兴趣、看法和心得，管理空闲回顾
/recall 关键词 或 #档案ID [偏移]，支持 task:编号 kind:类型 from:日期 to:日期
/stop [任务ID] 停止任务
/model [名称|auto] 查看或切换已配置模型
/tasks [pause|resume|stop|任务ID] 查看或管理后台任务
/memory [关键词|list|history ID|forget ID|restore ID] 查看及管理记忆
/memory pending 或 pin|unpin|dismiss ID 或 merge ID 另一ID
QQ 私聊 /sessions 浏览历史，/switch 编号或ID 回看原文
/help 查看帮助"""


def enabled():
    return cw.enabled()


def get_selection(root: Path, owner: str) -> str:
    with connect(root) as db:
        row = db.execute("SELECT selection FROM owner_preferences WHERE owner=?", (owner,)).fetchone()
        return row[0] if row else ""


def _models(root, registry):
    with connect(root) as db:
        names = settings(db)["routes"].get("chat", [])
    return [(name, registry[name]) for name in names if name in registry and "chat" in registry[name].tasks]


def _context_status(root, owner, registry, thread):
    from . import core, tools

    selected = get_selection(root, owner)
    profile = core.selected_profile(root, registry, "chat", selected)
    if not profile:
        return "上下文：尚未配置聊天模型。"
    requested = cw.override(root, owner)
    limit = cw.prompt_limit(profile, requested)
    messages = core.context(root, owner, "", thread, profile, limit)
    with connect(root) as db:
        cfg = settings(db)
        offered = tools.definitions(cfg["tools"]) if profile.functions else []
    from .active import bounded_tools
    offered = bounded_tools(offered,limit,"",cw.tokenizer_for(profile))
    _, used = cw.fit(messages, offered, limit, cw.tokenizer_for(profile))
    window = cw.known_window(profile)
    mode = f"手动 {requested:,}" if requested else "自动"
    detected = f"，模型窗口 {window:,}" if window else ""
    detected += f"，预留输出 {profile.output_limit:,}"
    policy = cfg["agent"]
    return (f"上下文：当前约 {used:,} / {limit:,} 输入 Token（{mode}{detected}）。\n"
            f"单工具上限：输入 {policy.get('tool_input_kib',128)} KiB，返回 {policy.get('tool_result_kib',128)} KiB。")


def _budget(root, registry, arg=""):
    usage = "用法：/budget 查看；/budget task|day|month 数值（micro-USD，正整数，可带 k 或 m）。"
    with connect(root) as db:
        cfg = settings(db)
        if arg:
            key, _, raw = arg.partition(" ")
            key, m = key.lower(), re.fullmatch(r"([0-9]{1,12})([kKmM]?)", raw.strip())
            if key not in ("task", "day", "month") or not m:
                return usage
            value = int(m.group(1)) * {"": 1, "k": 1000, "m": 1000000}[m.group(2).lower()]
            if value <= 0 or value > 10**12:
                return "额度需为正整数，且不能超过系统允许的上限。"
            if key == "task":
                from .taskstore import Policy

                agent = {**cfg["agent"], "micro_usd": value}
                try:
                    Policy.model_validate(agent)
                except Exception:
                    return "额度需为正整数，且不能超过系统允许的上限。"
                db.execute("INSERT OR REPLACE INTO settings VALUES('agent',?)", (json.dumps(agent),))
            else:
                db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value)))
            cfg = settings(db)
        today = dt.datetime.now(dt.timezone.utc).date().isoformat()
        used_day = db.execute("SELECT coalesce(sum(cost),0) FROM ledger WHERE day=?", (today,)).fetchone()[0]
        used_month = db.execute("SELECT coalesce(sum(cost),0) FROM ledger WHERE month=?", (today[:7],)).fetchone()[0]
        holds = ", ".join(
            f"{name} {registry[name].fixed_cap:,}"
            for name in cfg["routes"].get("chat", [])
            if name in registry
        )
    lines = [
        "调用额度（micro-USD，1,000,000 = 1 美元）",
        f"单任务上限：{cfg['agent']['micro_usd']:,} · {cfg['agent']['tokens']:,} Token",
        f"今日：{used_day:,} / {cfg['day']:,}",
        f"本月：{used_month:,} / {cfg['month']:,}",
    ]
    if holds:
        lines.append("每次调用固定预留：" + holds)
    lines.append("设置：/budget task|day|month 数值（可带 k 或 m）")
    return ("已更新。\n" if arg else "") + "\n".join(lines)


def _memory_time(value):
    if not value:
        return "时间未知（旧记录）"
    return dt.datetime.fromtimestamp(float(value), dt.timezone.utc).isoformat(timespec="seconds")


def _status(root, owner, registry, thread):
    with connect(root) as db:
        from . import archive
        uid = archive.identity(db,owner)
        from .active import name
        from .store import persona
        display=name(persona(db,owner)["IDENTITY.md"])
        from . import life
        personal=life.view(db,owner)
        total = db.execute("SELECT count(*) FROM experience WHERE owner=?",(owner,)).fetchone()[0]
        rows = db.execute("SELECT status,count(*) n FROM agent_task WHERE owner=? GROUP BY status", (owner,)).fetchall()
        memory = db.execute("SELECT count(*) FROM memories WHERE owner=? AND deleted=0", (owner,)).fetchone()[0]
        active = db.execute("SELECT id,prompt,status,rounds,attempts FROM agent_task WHERE owner=? AND status IN ('running','waiting','paused') ORDER BY created DESC LIMIT 4", (owner,)).fetchall()
    from .core import selected_profile
    profile = selected_profile(root, registry, "chat", get_selection(root, owner))
    model = profile.model if profile else "未配置"
    rss = None
    try:
        for line in Path("/proc/self/smaps_rollup").read_text().splitlines():
            if line.startswith("Rss:"):
                rss = int(line.split()[1]) // 1024
                break
    except OSError:
        pass
    lines = [f"{display} · 主线 {uid}", f"经历档案 {total} 条", f"模型：{model}", _context_status(root, owner, registry, thread), f"长期记忆：{memory} 条", f"核心服务 RSS：{rss} MiB" if rss is not None else "核心服务 RSS：不可用", "任务：" + (", ".join(f"{r['status']} {r['n']}" for r in rows) or "无")]
    if personal["entries"] or personal["auto"]["enabled"]:
        lines.append("成长记录 /self · 空闲回顾" + ("开启" if personal["auto"]["enabled"] else "关闭"))
    if active:
        lines.append("活动任务：" + "；".join(f"{r['id']} {r['status']} {r['rounds']}轮/{r['attempts']}工具" for r in active))
    return "\n".join(lines)


def _compact(root, owner, registry, thread, focus=""):
    from .core import selected_profile

    profile = selected_profile(root, registry, "chat", get_selection(root, owner))
    budget = cw.prompt_limit(profile, cw.override(root, owner)) if profile else 16384
    tokenizer = cw.tokenizer_for(profile)
    with connect(root) as db:
        from .active import compact
        if compact(db,owner,thread,budget,tokenizer,focus,manual=True):
            return "已压缩较早上下文，原始对话保留在经历档案。"
        return "当前上下文较短，暂不需要压缩。"


def _new(root, owner, thread):
    with connect(root) as db:
        last = db.execute("SELECT coalesce(max(id),0) FROM turns WHERE owner=? AND thread=?", (owner, thread)).fetchone()[0]
        db.execute("INSERT OR REPLACE INTO context_session VALUES(?,?,?,'')", (owner, thread, last))
        from . import archive
        archive.event(db,owner,"refresh",thread=thread,meta={"through_turn":last})
    return "已刷新活跃上下文。身份、聊天历史和长期记忆均已保留。"


async def dispatch(root, registry, owner, text, *, thread="main"):
    if not enabled() or not text.startswith("/"):
        return None
    parts = text.strip().split(maxsplit=1)
    cmd = parts[0].lower().split("@", 1)[0]
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd in ("/help", "/start"):
        return {"reply": HELP, "sources": [], "command": True}
    if cmd == "/status":
        return {"reply": await asyncio.to_thread(_status, root, owner, registry, thread), "sources": [], "command": True}
    if cmd == "/context":
        if arg:
            try:
                tokens = cw.parse_override(arg)
            except ValueError:
                return {"reply": "用法：/context、/context auto，或 /context 64k；范围 4096–1048576 Token。", "command": True}
            await asyncio.to_thread(cw.set_override, root, owner, tokens)
        report = await asyncio.to_thread(_context_status, root, owner, registry, thread)
        return {"reply": report + "\n用 /context 64k 设置，/context auto 恢复自动。设置不会删除聊天历史。", "command": True}
    if cmd == "/budget":
        return {"reply": await asyncio.to_thread(_budget, root, registry, arg), "sources": [], "command": True}
    if cmd == "/compact":
        return {"reply": await asyncio.to_thread(_compact, root, owner, registry, thread, arg), "sources": [], "command": True}
    if cmd == "/new":
        return {"reply": await asyncio.to_thread(_new, root, owner, thread), "sources": [], "command": True}
    if cmd == "/model":
        models = _models(root, registry)
        if not arg:
            current = get_selection(root, owner)
            active = json.loads(current)[0] if current else "auto"
            textout = [f"当前模型：{active}", "可用模型：" + (", ".join(f"{name} ({p.model})" for name, p in models) or "尚未配置 chat 路由"), "用 /model 名称 切换，/model auto 恢复自动路由。"]
            return {"reply": "\n".join(textout), "sources": [], "command": True}
        if arg.lower() in ("auto", "default", "自动"):
            with connect(root) as db:
                db.execute("INSERT INTO owner_preferences(owner,selection) VALUES(?, '') ON CONFLICT(owner) DO UPDATE SET selection=''", (owner,))
            return {"reply": "已切回管理端配置的自动模型路由。", "sources": [], "command": True}
        pair = next(((n, p) for n, p in models if n == arg or p.model == arg), None)
        if not pair:
            return {"reply": "找不到这个已配置的 chat 模型。发送 /model 查看可用名称。", "sources": [], "command": True}
        name, p = pair
        selection = json.dumps([name, p.url, p.model], ensure_ascii=False, separators=(",", ":"))
        with connect(root) as db:
            db.execute("INSERT INTO owner_preferences(owner,selection) VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET selection=excluded.selection", (owner, selection))
        return {"reply": f"本账号后续对话已切换到 {name}（{p.model}）。", "sources": [], "command": True}
    if cmd == "/self":
        from . import life
        return {"reply":await asyncio.to_thread(life.command,root,owner,arg),"command":True,"sources":[]}
    if cmd == "/recall":
        from . import archive
        with connect(root) as db:
            reply = archive.recall_command(db,owner,arg)
        return {"reply":reply,"command":True,"sources":[]}
    if cmd == "/memory":
        from . import layers
        op,*ids = arg.split() or [""]
        if op in ("pin","unpin","merge","dismiss"):
            if len(ids)!=(2 if op=="merge" else 1) or not all(re.fullmatch("[0-9]{1,16}",k) for k in ids):
                reply="用法 /memory pin|unpin|dismiss ID 或 /memory merge 保留ID 并入ID"
            else:
                from fastapi import HTTPException
                try:
                    with connect(root) as db:
                        r=db.execute("SELECT version FROM memories WHERE owner=? AND id=?",(owner,int(ids[0]))).fetchone()
                        if r:
                            v=layers.manage(db,owner,int(ids[0]),r[0],op,int(ids[1]) if op=="merge" else None)
                            reply=f"已更新记忆 #{ids[0]}，当前版本 v{v}。"
                        else:
                            reply="没有这条记忆。"
                except HTTPException as exc:
                    reply=exc.detail
            return {"reply":reply,"command":True,"sources":[]}
        if op=="pending":
            with connect(root) as db:
                pending = db.execute(layers.SELECT+"WHERE m.owner=? AND m.deleted=0 AND i.proposal='pending' ORDER BY m.updated_at DESC LIMIT 15",(owner,))
                reply="\n".join(f"#{r['id']} {r['body'][:100]}" for r in pending) or "暂无核心记忆建议。"
            return {"reply":reply,"command":True,"sources":[]}
        if arg.lower().startswith("forget "):
            try:
                mid = int(arg.split(maxsplit=1)[1])
            except (ValueError, IndexError):
                return {"reply": "用法：/memory forget 记忆ID", "sources": [], "command": True}
            with connect(root) as db:
                row = db.execute("SELECT version FROM memories WHERE id=? AND owner=? AND deleted=0", (mid, owner)).fetchone()
                if not row:
                    reply = "找不到可删除的个人记忆。"
                else:
                    revise(db, owner, mid, row["version"], None, 1, actor="user", agent_managed=True)
                    reply = f"已软删除记忆 {mid}，时间和版本历史仍保留。"
            return {"reply": reply, "sources": [], "command": True}
        if arg.lower().startswith("restore "):
            try:
                mid = int(arg.split(maxsplit=1)[1])
            except (ValueError, IndexError):
                return {"reply": "用法：/memory restore 记忆ID", "sources": [], "command": True}
            with connect(root) as db:
                row = db.execute("SELECT version,deleted FROM memories WHERE id=? AND owner=?", (mid, owner)).fetchone()
                if not row or not row["deleted"]:
                    reply = "找不到已删除的个人记忆。"
                else:
                    revise(db, owner, mid, row["version"], None, 0, actor="user", agent_managed=True)
                    reply = f"已恢复记忆 {mid}。"
            return {"reply": reply, "sources": [], "command": True}
        if arg.lower().startswith("history "):
            try:
                mid = int(arg.split(maxsplit=1)[1])
            except (ValueError, IndexError):
                return {"reply": "用法：/memory history 记忆ID", "sources": [], "command": True}
            with connect(root) as db:
                exists = db.execute("SELECT 1 FROM memories WHERE id=? AND owner=?", (mid, owner)).fetchone()
                rows = db.execute("SELECT v.*,i.refs FROM versions v LEFT JOIN memory_info i ON v.id=i.mid AND v.version=i.version WHERE v.id=? ORDER BY v.version DESC LIMIT 20", (mid,)).fetchall() if exists else []
            reply = "\n\n".join(
                f"v{r['version']} · {r['action']} · {_memory_time(r['changed_at'])}\n来源：{r['source']} · {r['provenance']} · 操作者：{r['actor']} · 任务：{r['task_id'] or '—'} · 档案 {r['refs'] or '[]'}\n状态：{'已删除' if r['deleted'] else '有效'}\n{r['body'][:400]}"
                for r in rows
            ) or "找不到此账号的记忆记录。"
            return {"reply": reply, "sources": [], "command": True}
        if arg.lower() == "list" or arg.lower().startswith("list "):
            parts = arg.split(maxsplit=1)
            kind = parts[1].strip() if len(parts) > 1 else None
            if kind not in (None, "episodic", "semantic", "core", "external"):
                return {"reply": "用法：/memory list [episodic|semantic|core|external]", "sources": [], "command": True}
            with connect(root) as db:
                records = recall(db, owner, "", 30, kind=kind)
            textout = "\n\n".join(
                f"#{r['id']} [{r['kind']}/{r['provenance']}] v{r['version']} · {r['source']} · 档案 {r['refs'] or '[]'}\n创建：{_memory_time(r['created_at'])} · 修改：{_memory_time(r['updated_at'])}\n{r['body'][:500]}"
                for r in records
            ) or "没有找到记忆。"
            return {"reply": textout, "sources": [], "command": True}
        with connect(root) as db:
            records = recall(db, owner, arg[:256], 12)
        textout = "\n\n".join(
            f"#{r['id']} [{r['kind']}/{r['provenance']}] v{r['version']} · {r['source']} · 档案 {r['refs'] or '[]'}\n创建：{_memory_time(r['created_at'])} · 修改：{_memory_time(r['updated_at'])}\n{r['body'][:500]}"
            for r in records
        ) or "没有找到相关记忆。"
        return {"reply": textout + "\n用 /memory list core 查看核心，/memory pending 查看建议，/memory 关键词 搜索，/memory list 列表，/memory history ID 查看来源与版本，/memory forget ID 软删除，/memory restore ID 恢复。", "sources": [], "command": True}
    if cmd == "/tasks":
        if arg.startswith("schedule"):
            with connect(root) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_schedule'").fetchone():
                    return {"reply":"当前未启用 Linux 定时任务。","command":True,"sources":[]}
            parts = arg.split()
            if len(parts) >= 3 and parts[1] in {"pause", "resume", "delete", "interval"}:
                op, sid = parts[1], parts[2]
                with connect(root) as db:
                    row = db.execute("SELECT interval_seconds FROM agent_schedule WHERE id=? AND owner=?", (sid, owner)).fetchone()
                    if not row:
                        reply = "找不到此账号的定时任务。"
                    elif op == "delete":
                        db.execute("DELETE FROM agent_schedule WHERE id=? AND owner=?", (sid, owner)); reply = "定时任务已删除。"
                    elif op in ("pause", "resume"):
                        db.execute("UPDATE agent_schedule SET enabled=? WHERE id=? AND owner=?", (int(op == "resume"), sid, owner)); reply = "定时任务已" + ("恢复。" if op == "resume" else "暂停。")
                    else:
                        try: seconds = int(parts[3])
                        except (ValueError, IndexError): seconds = 0
                        if not 300 <= seconds <= 2592000: reply = "周期范围为 300 到 2592000 秒。"
                        else:
                            db.execute("UPDATE agent_schedule SET interval_seconds=?,next_due=? WHERE id=? AND owner=?", (seconds, int(time.time())+seconds, sid, owner)); reply = f"周期已调整为 {seconds} 秒。"
                return {"reply": reply, "sources": [], "command": True}
            with connect(root) as db:
                schedules = db.execute("SELECT id,prompt,next_due,interval_seconds,enabled,last_status FROM agent_schedule WHERE owner=? ORDER BY created DESC LIMIT 20", (owner,)).fetchall()
            textout = "\n".join(f"{r['id']} · {'运行中' if r['enabled'] else '已暂停'} · 下次 {r['next_due']} · 每 {r['interval_seconds']} 秒 · {r['prompt'][:70]}" for r in schedules) or "没有周期任务。"
            return {"reply": textout + "\n用 /tasks schedule pause|resume|delete ID 管理。直接向鱼鱼提出重复执行的任务即可创建。", "sources": [], "command": True}
        if arg:
            action = arg.split(maxsplit=1)
            if len(action) == 2 and action[0] in {"pause", "resume", "stop"}:
                from . import engine
                tid = action[1]
                try:
                    if action[0] == "pause": result = await engine.pause(root, owner, tid)
                    elif action[0] == "resume": result = await engine.resume(root, registry, owner, tid)
                    else: result = await engine.cancel(root, owner, tid)
                    return {"reply": f"任务 {tid}：{result.get('status', '已处理')}。", "sources": [], "command": True}
                except Exception as exc:
                    return {"reply": f"任务操作失败：{str(getattr(exc, 'detail', exc))[:180]}", "sources": [], "command": True}
        with connect(root) as db:
            rows = db.execute("SELECT id,prompt,status,rounds,attempts,reason FROM agent_task WHERE owner=? ORDER BY created DESC LIMIT 12", (owner,)).fetchall()
        rendered = "\n".join(f"{r['id']} · {r['status']} · {r['rounds']}轮/{r['attempts']}工具 · {r['prompt'][:80]}" for r in rows) or "没有任务记录。"
        return {"reply": rendered + "\n用 /tasks pause|resume|stop 任务ID 管理后台任务，/tasks schedule 查看周期任务。", "sources": [], "command": True}
    if cmd == "/stop":
        from . import engine
        if arg:
            tid = arg
        else:
            with connect(root) as db:
                row = db.execute("SELECT id FROM agent_task WHERE owner=? AND status IN ('running','waiting','paused') ORDER BY created DESC LIMIT 1", (owner,)).fetchone()
            tid = row[0] if row else ""
        if not tid:
            reply = "没有正在运行的任务。"
        else:
            try:
                result = await engine.cancel(root, owner, tid)
                reply = f"任务 {tid} 已{ '停止' if result['status']=='cancelled' else '结束' }。已完成的文件和其他操作会保留。"
            except Exception as exc:
                reply = f"停止失败：{str(getattr(exc, 'detail', exc))[:180]}"
        return {"reply": reply, "sources": [], "command": True}
    if cmd.startswith("/"):
        return {"reply": "未知命令。发送 /help 查看可用命令。", "sources": [], "command": True}
    return None
