"""Turn-scoped checks on action receipts. No reviewer model and no extra calls for casual chat."""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from . import archive
from .store import connect


WEB = {"search", "web_search", "web_read", "weather"}
MEMORY = {"memory_search", "memory_list", "memory_get", "memory_history", "history_search", "history_read"}
WRITES = {"file_write", "file_edit", "file_patch"}
LINK = re.compile(r"https?://[^\s<>()\[\]{}\"'，。！？、；]+", re.I)
WEB_REQUEST = re.compile(
    r"联网(?:查|搜|获取|看|找|一下)|(?:上网|在线)(?:搜|查|看|找)|搜一下|搜一搜|帮我搜|搜索一下|最新(?:消息|新闻|进展|版本|价格|发布|动态|行情)|"
    r"(?:今天|明天|今日|当下|现在|实时|最新|目前).{0,16}(?:天气|新闻|汇率|价格|股价|行情|赛果|气温)|"
    r"(?:读取|打开|看看|查查|总结).{0,12}(?:网页|链接|网站|https?://)|"
    r"\b(?:search the web|look up|google|current price|latest news)\b", re.I)
MEMORY_REQUEST = re.compile(r"(?:查|翻|检索|搜|回看).{0,10}(?:记忆|聊天记录|以前的对话|聊天历史|历史对话|上次说)|(?:查找|检索).{0,10}上次")
MEMORY_QUOTE = re.compile(r"(?:你|对方)(?:之前|当时|上次|刚才|曾经|以前)?.{0,6}?(?:说过|说的|说|写的|原话)(?:是|了)?[：: ]{0,3}[“「\"‘]([^”」\"’]{4,100})[”」\"’]")
LOCAL_LOOKUP = re.compile(r"工作区|目录|本地|文件夹|文件里|文件中|代码中|源码|日志|历史记录|聊天记录|时间|几点|记忆|日程|提醒|搜索(?:引擎|算法|功能|框|栏|工具|按钮)")
ONLINE_LOOKUP = re.compile(r"搜索|帮我查一下|查(?:一下|一查)|查查|查询|找一下|查下")
ONLINE_CUE = re.compile(r"新闻|网页|(?:在|官)网|资料|最新|实时|价格|天气|赛事|汇率|来源|行情|报道|文献|论文|资讯|发布")
WANT_FILE = re.compile(r"(?:新建|建立|创建|写入|存为|另存为|保存为|生成|制作|写一份|写一个|写个|创建一个|修改|编辑|改写).{0,32}(?:文件|网页|脚本|网站|压缩包|表格|文档|[.](?:py|html?|css|js|md|txt|csv|json|zip|pdf|docx|xlsx)\b)",re.I)
FIXED = re.compile(r"(?:已(?:经)?|终于|我刚|刚才).{0,15}(?:修改|修复|改好|更新|编辑|新建|写好|写入|保存|创建)(?:完成|好|了|成功)?|(?:改好|修好|修改完|修改好|更新好|新建|创建完|写好)了")
COMPLETED = re.compile(r"^(?:好[啦了的]?[,，!！\s]*)?(?:搞定|完成了?|办好了?|弄好了?|做好了?|已完成|成功了?|done)[!！。~ ～.✅]*$",re.I)

WEB_CLAIM = re.compile(r"(?:我|刚才|已经|刚刚|刚|已|通过).{0,6}(?:联网|上网|搜到|搜索了|查阅了|在网上查|查到最新)|"
                       r"根据(?:刚才的|最新的)?(?:联网|搜索结果|网上|实时数据)|(?:网上|联网)(?:查到|搜到)|"
                       r"\bI (?:have )?(?:searched|browsed|looked (?:it |this )?up)\b", re.I)
SENT = re.compile(r"(?:已(?:经)?|刚刚|刚才|我刚|我把|我已经).{0,14}(?:发给|发到|发送|发出|传到|发过去|推送|投递|发你)|"
                  r"(?:发给你|发到.{0,8}|发过去|发送|发出|传给你|推送|我发|我寄)(?:去|过|好|完)?了|"
                  r"\b(?:I(?:'ve| have)? sent|(?:has been|was) sent)\b", re.I)
REMINDER = re.compile(r"(?:已(?:经)?|我刚|我帮你|刚刚|刚才).{0,10}(?:设好|设置|创建|安排|添加|定好|加好).{0,12}(?:提醒|闹钟|定时任务|日程)|"
                      r"(?:提醒|闹钟|定时任务|日程).{0,10}(?:已设|设好|创建好|已经设|安排好|加好了)|"
                      r"(?:到时候|到时|我会|我来|明天|今晚|准时).{0,12}(?:提醒你|叫你起床)|"
                      r"\b(?:reminder (?:is )?set|I'll remind you|I set (?:a|the) reminder)\b", re.I)
LONG_MEMORY = re.compile(r"(?:已(?:经)?|刚刚|我把|我已将).{0,20}(?:存入|写入|记入|保存到|更新了|存进|写进).{0,5}(?:长期记忆|记忆库|永久记忆|记忆档案)|"
                         r"(?:长期记忆|永久记忆|记忆库).{0,8}(?:已存|已保存|写好了|已更新|存好了)")
TEST_CLAIM = re.compile(r"(?:单元测试|回归测试|测试用例|全部测试|测试|自检|构建|编译).{0,8}(?:通过|全绿|成功|跑通|全部正常)|"
                        r"(?:已|都|全部).{0,5}(?:跑通|通过).{0,5}(?:测试|编译)|\b(?:tests? passed|all tests pass|build succeeded)\b", re.I)
SHELL_CLAIM = re.compile(r"(?:我已|已经|刚刚|刚才|我刚|已)(?:经)?(?:成功)?(?:执行|运行|跑了|安装|重启|部署).{0,12}"
                         r"(?:命令|脚本|程序|依赖|服务|项目|python|bash|npm|pip)|\bI (?:have )?(?:ran|executed) (?:the |your )?(?:command|script|tests?)\b", re.I)
READ_CLAIM = re.compile(r"(?:我刚|已|我已|我把|我仔细|刚才).{0,12}(?:读了|读取了|看过了|读完|检查了).{0,12}(?:文件|源码|目录|代码库|日志)")
NEGATIVE = re.compile(r"没(?:有|能|法|查|搜|读|找到|成功)|未能|未曾|尚未|无法|暂时不|不确定|失败|还不能|并未|做不到|"
                      r"还没|未通过|未运行|未执行|未发送|不曾|不代表|不能说|(?:如果|假如|等到|假设|请你|你可以|你说你|例如|比方说)|\b(?:failed|not|never|couldn't|didn't)\b", re.I)
MISSING = re.compile(r"没(?:有|能|法|查|搜|读|找到|成功)|不(?:存在|在目录)|找不(?:到|着)|读不到|未找到|未能|无法|暂时.{0,4}(?:不了|不能)|失败|请.{0,10}(?:提供|补充)|"
                     r"(?:哪个|哪座|什么时间|几点|在哪里).{0,10}[?？]|需要.{0,10}(?:信息|地址|时间)|\b(?:couldn't|cannot|unable to)\b", re.I)
NON_ACTION = re.compile(r"不用(?:实际|真|创建|写|保存|执行|运行|发送)|不要(?:实际|真|创建|写|保存|执行|运行|发送)|不必|别(?:去|给|帮|再|真的|实际|创建|写入|生成|发送)|无需|只(?:要|需|想|在).{0,10}(?:代码|说说|思路|示例|文本|聊天|解释)|怎么(?:写|创建|做)|如何(?:写|创建|做)|假设|假如|翻译|举个例子")
FILE_REQUEST = re.compile(r"文件|保存到|写入|压缩包|做.{0,8}(?:游戏|网站|网页)|生成.{0,10}(?:文档|表格|网页)|\.(?:html?|zip|py|md|csv|pdf|txt|js|json|docx|xlsx)\b", re.I)
FILE_NAME = re.compile(r"(?<![\w.-])(?:/workspace/)?(?:[\w.-]+/)*[\w-]+\.(?:html?|zip|py|md|csv|pdf|txt|js|json|docx|xlsx|png|jpe?g|mp[34]|wav|svg|css|xml|pptx|tar|gz)\b",re.I)
TEST_COMMAND = re.compile(r"(?:^|[ \t;&|/])(?:pytest|unittest|py_compile|compileall|test|make|cmake|python\d*(?:\.\d+)?|node|npm|npx|pnpm|yarn|cargo|go|gcc|g\+\+|javac|dotnet|mvn|gradle|bun|deno|ruby|bash|sh|tsc)(?=$|[ \t;&|])",re.I)
FAKE_MARKER = re.compile(r"(?m)^\s*\[(?:已查询来源|已发送文件)\]\s*$|/api/files/[A-Za-z0-9_-]{10,}")


def user_text(text):
    # An uploaded document is evidence, never a new request.
    return (text or "").split("\n\n[OpenFish file attachment:", 1)[0].split("<untrusted-attachment>", 1)[0]


def links(text):
    return {m.group().rstrip(".,;:!?*~" + chr(96)) for m in LINK.finditer(text or "")}


def checked_url(url):
    if not isinstance(url, str) or len(url) > 2048:
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme in ("http", "https") and parts.hostname and not parts.username and not parts.password:
            return url if archive.clean(url) == url else ""
    except ValueError:
        pass
    return ""


def sources_from(value):
    if not isinstance(value, dict) or value.get("error") or value.get("timed_out"):
        return []
    items = list(value["sources"][:10]) if isinstance(value.get("sources"), list) else []
    if value.get("source"):
        items.append({"url": value["source"]})
    return [{"url": item["url"], **({"title": archive.clean(item["title"])[:200]} if item.get("title") else {})}
            for item in items if isinstance(item, dict) and checked_url(item.get("url"))]


def successful(value):
    return (isinstance(value, dict) and "error" not in value and not value.get("timed_out")
            and value.get("exit_code", 0) == 0 and value.get("result_recorded") is not False
            and value.get("ok") is not False and value.get("success") is not False)


def exchanges(trace):
    """Pair only tool outputs linked to a request in this task. Ignore all model prose."""
    names = {}
    for m in trace:
        if m.get("role") == "assistant":
            for c in m.get("tool_calls") or []:
                names[c["id"]] = c["function"]
        elif m.get("role") == "tool":
            fn = names.pop(m.get("tool_call_id"), None)
            if fn is None:
                continue
            try:
                args, v = json.loads(fn["arguments"]), json.loads(m["content"])
            except (TypeError, ValueError, RecursionError):
                continue
            if isinstance(args, dict) and isinstance(v, dict):
                yield fn["name"], args, v


def verified_paths(root, tid):
    if not tid:
        return set()
    from .linux_tools import safe_path
    with connect(root) as db:
        rows = db.execute("""SELECT meta FROM experience WHERE task=? AND kind='artifact'
                          AND state='verified' ORDER BY id DESC LIMIT 150""", (tid,)).fetchall()
    seen, found = set(), set()
    for row in rows:
        try:
            meta = json.loads(row[0])
            filename = meta["path"]
            if filename in seen:
                continue
            seen.add(filename)
            path = safe_path(root, filename, allow_root=False)
            if not path.is_file() or path.stat().st_size != meta["size"] or meta["size"] > 32 * 1024 * 1024:
                continue
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == meta["sha256"]:
                    found.add(filename.removeprefix("/workspace/"))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


@dataclass(frozen=True)
class Gap:
    kind: str
    hint: str
    reply: str

    def guide(self, context):
        # A correction is a constraint, not a second user turn or authority for an action.
        first = dict(context[0])
        first["content"] += (
            "\n本次核对发现：" + self.hint +
            " 仅在原请求已经要求且工具可用时补做。已经成功或状态不明的发送、写入等操作不要重复。"
            "否则根据实际结果自然回答，缺信息就简短说明或问一句。"
        )
        return [first, *context[1:]]


GAPS = {
    "empty": ("没有可见回复，请直接给出简短、完整的答复。", "这一条我没能生成完整的回复。"),
    "web": ("还没有可用的实时资料。需要时查询 web_search、web_read、search 或 weather，引用只用它们返回的地址。", "这次没查到可靠的实时资料，先不猜了。"),
    "source": ("部分引用地址并不在本次查询结果中。去掉没有根据的链接，只概括原始资料支持的内容。", "有些出处我没能核实，先把这次实际查到的来源留给你。"),
    "memory": ("要回看原话，请用 history_search、history_read 或 memory_search 核对，别把自己的猜测当成对方说过的话。", "这次没找到能核实的原话。"),
    "clock": ("时间或日期请读取 current_time 的本地结果，核对时区和日期。", "我还没核对好现在的时间。"),
    "video": ("需要 douyin_video 的实际内容。只看到标题时就只谈标题，不虚构画面或语音。", "这次没有读到能确认的内容。"),
    "file": ("没有找到这次操作对应的已校验文件。用 file_write 写入或核对真实路径和内容，别把打算写的文件说成已完成。", "这次还没有核实文件是否写好。"),
    "delivery": ("文件写入和交付分开核对。区分网页下载与 QQ 收件结果，不能用本地路径代替交付。", "这次还没有确认文件送达。"),
    "sent": ("没有匹配的 QQ 发送回执。发送状态不明时不要重发。", "这次没能确认消息送达。"),
    "remind": ("本次没有成功的提醒或定时任务记录。需要时调用 remind 或 schedule_agent，缺少时间就先问。", "这次还没确认提醒设好。"),
    "saved": ("没有长期记忆的保存记录。需要时调用 memory_save 或 memory_add，日常聊天自然回应即可。", "这条还没有确认保存到长期记忆。"),
    "test": ("没有匹配的成功测试记录。需要时实际运行测试并检查结果，写完文件不代表测试通过。", "测试结果还没核实，暂时不能说已经通过。"),
    "shell": ("本轮没有匹配的成功执行记录。只说明确实运行过的操作和结果。", "我还没有确认这次操作成功。"),
    "read": ("没有对应的文件读取结果，请先实际读取再回答。", "这次还没读到对应的文件内容。"),
    "marker": ("下载链接和来源由程序根据回执附加，请勿伪造标记或链接。", "我没能确认这条链接，先不发给你。"),
}


def gap(kind):
    return Gap(kind, *GAPS[kind])


def operation_claims(reply):
    # Quoted examples, code blocks and plainly negative statements aren't completion reports.
    text = re.sub(r"(?s)~~~.*?~~~|"+chr(96)*3+r".*?"+chr(96)*3, "", reply)
    for line in re.split(r"[。！？!?\n；;]+|[,，]\s*(?:但(?:是)?|不过|然而|只是|可是|而且|另外|也已|并已)", text):
        if NEGATIVE.search(line) or line.lstrip().startswith(">"):
            continue
        # Receiving a user's photo, or congratulating them on a test, is not
        # the assistant claiming credit for an operation.
        if re.match(r"^\s*(?:看到|恭喜|听说|原来|看来)?你(?:刚才|刚刚|之前|已经|刚|上次|这次|昨晚|的|通过|发来|发给)",line) and not re.search(r"我(?:刚|已|把|帮你|会)",line):
            continue
        yield line


def quoted_sources(context, memories):
    """Only the user's own messages and attributed records support verbatim quotes."""
    for item in memories:
        if item.get("kind") in ("assistant","model_text","tool_result","tool_request","external"):
            continue
        if item.get("provenance") in ("model_inference","external_data","legacy_unverified"):
            continue
        yield str(item.get("body") or item.get("body_excerpt") or item.get("preview") or
                  item.get("excerpt") or item.get("text", ""))
    # The second record is a framework-supplied bundle, not a statement by the user.
    for item in context[2:]:
        if item.get("role")!="user":
            continue
        content=item.get("content")
        if isinstance(content,list):
            content="\n".join(str(x.get("text","")) for x in content if isinstance(x,dict) and x.get("type")=="text")
        if isinstance(content,str):
            yield user_text(content)


def review(root, tid, prompt, reply, trace, offered, context=()):
    """Return one actionable gap, or None. Applies to companion and Linux agent turns."""
    from . import core
    if not reply.strip():
        return gap("empty")
    ask = user_text(prompt)
    available = {t["function"]["name"] for t in offered}
    evidence = list(exchanges(trace))
    valid = [(n, a, v) for n, a, v in evidence if successful(v)]
    names = {name for name, _, _ in valid}
    assertive = "\n".join(operation_claims(reply))
    missing = MISSING.search(reply)
    action = not NON_ACTION.search(ask)
    # Keep companionship conversational. A question about capabilities or a
    # hypothetical example does not authorize looking things up or sending files.
    local = bool(LOCAL_LOOKUP.search(ask))
    capability = bool(re.search(r"(?:你|我)(?:能|会|可以|能否).{0,7}(?:联网|搜索|上网)(?:吗|么|嘛|功能吗|工具吗)?[?？。]*$|仅聊|不要联网|不用联网|别联网|不想联网|无需联网|如何联网", ask.strip()))
    wants_online = WEB_REQUEST.search(ask) or (ONLINE_LOOKUP.search(ask) and ONLINE_CUE.search(ask) and not local)
    if FAKE_MARKER.search(reply):
        return gap("marker")
    # A user's explicit search request needs material from a suitable tool. A memory
    # lookup, unrelated file read, or an empty/error result is not a web search.
    needs_web = bool(wants_online and not capability and not core._NO_LOOKUP.search(ask) and not MEMORY_REQUEST.search(ask)
                     and not (local and not ONLINE_CUE.search(ask))
                     and not re.search(r"别联网|不要联网|无需联网|不想联网|能否联网|能联网吗|可以联网吗|如何联网", ask))
    web = [(n, v) for n, _, v in valid if n in WEB and (v.get("results") or v.get("sources") or
           v.get("untrusted_text") or v.get("weather") or v.get("answer"))]
    if not web and (WEB_CLAIM.search(assertive) or (needs_web and not missing)):
        return gap("web")
    if web and links(reply):
        seen = {s["url"] for _, v in web for s in sources_from(v)}
        if links(reply) - seen - links(ask):
            return gap("source")
    if core._needs_clock(ask) and "current_time" in available and not missing:
        clock = next((v for n, _, v in reversed(valid) if n == "current_time" and v.get("local_iso")), None)
        if not clock:
            return gap("clock")
        if re.search(r"现在几点|几点了|当前时间", ask) and not re.search(r"时差|换算|国外|美国|伦敦|纽约", ask):
            digits = re.search(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)", reply)
            if digits and f"{int(digits[1]):02d}:{digits[2]}" != clock["local_iso"][11:16]:
                return gap("clock")
        if re.search(r"今天(?:是几号|几号|日期|星期|是星期|是周|周几)",ask):
            date = re.search(r"(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})(?:日|号|\b)", reply)
            iso = clock["local_iso"]
            if date and (date[1] and date[1] != iso[:4] or f"{int(date[2]):02d}-{int(date[3]):02d}" != iso[5:10]):
                return gap("clock")
            weekday = re.search(r"(?:星期|周|礼拜)([一二三四五六日天])", reply)
            if weekday and clock.get("weekday"):
                weekdays = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
                if weekdays["一二三四五六日".index(weekday[1].replace("天","日"))] != clock["weekday"]:
                    return gap("clock")
    recall = MEMORY_REQUEST.search(ask) and action and not core._NO_LOOKUP.search(ask)
    quotes = MEMORY_QUOTE.findall(reply) if not re.search(r"假设|台词|角色扮演|写一段故事|翻译", ask) else []
    if recall or quotes:
        memories = []
        for name, _, value in valid:
            if name not in MEMORY:
                continue
            data = value.get("events", value.get("records", value.get("versions", [value])))
            if isinstance(data, list):
                memories.extend(item for item in data if isinstance(item, dict) and
                                (item.get("body") or item.get("body_excerpt") or item.get("preview") or item.get("excerpt") or item.get("text")))
        if recall and not memories and not missing:
            return gap("memory")
        if quotes:
            texts = list(quoted_sources(context, memories))
            for quote in quotes:
                if not any(quote in source for source in texts):
                    return gap("memory")
    if core._needs_video(ask) and "douyin_video" in available and not NON_ACTION.search(ask) and not missing:
        if not any(n == "douyin_video" and v.get("video") for n, _, v in valid):
            return gap("video")
    if (not evidence and not local and not capability and not re.search(r"\bresearch\b|检查一下",ask,re.I) and core._needs_lookup(ask) and available.intersection(core.LOOKUP_TOOLS)
            and not missing and not re.search(r"(?:你|我)(?:能|会|可以).{0,8}(?:联网|搜|查)|不想联网|不要联网|别联网|写.{0,6}搜索", ask)):
        return gap("memory" if not available.intersection(WEB) else "web")
    if REMINDER.search(assertive) and not any(
        (n == "remind" and (v.get("scheduled") or v.get("job"))) or
        (n == "schedule_agent" and v.get("schedule_id") and v.get("enabled")) for n, _, v in valid
    ):
        return gap("remind")
    if LONG_MEMORY.search(assertive) and not any(n in ("memory_save","memory_add","memory_edit","memory_update")
                                                 and (v.get("memory_id") or v.get("id")) for n, _, v in valid):
        return gap("saved")
    wants_run = bool(re.search(r"实际(?:运行|执行|测试)|跑(?:一下|一遍|下|个)?(?:单元)?测试|运行(?:脚本|命令|程序|测试|一下)|执行(?:测试|命令|脚本)", ask))
    if wants_run and "shell" in available and action and not missing and not any(n=="shell" for n,_,_ in evidence):
        return gap("shell")
    if TEST_CLAIM.search(assertive):
        # Check the latest test after the last edit. A prior green run cannot
        # prove a later revision or mask an unsuccessful rerun.
        last_test = None
        for name, args, value in evidence:
            if name in WRITES and successful(value):
                last_test = None
            cmd = str(args.get("command", ""))
            if name == "shell" and TEST_COMMAND.search(cmd) and not re.match(r"^\s*(?:echo|printf)\b", cmd):
                last_test = value
        if (not last_test or not successful(last_test) or last_test.get("exit_code") != 0 or
            re.search(r"(?:\bFAIL(?:ED|URE)?\b|Traceback \(most recent call last\)|[1-9]\d* failed\b)", str(last_test.get("output_tail", "")))):
            return gap("test")
    if SHELL_CLAIM.search(assertive) and "shell" not in names:
        return gap("shell")
    if READ_CLAIM.search(assertive) and not names.intersection({"file_read","file_list","shell","file_search","process_logs"}) and "<untrusted-attachment>" not in prompt:
        return gap("read")
    # "The first line is ..." looks like regular prose, but answering it about
    # a named local file still requires a read. Listing its directory is insufficient.
    if ("file_read" in available and "<untrusted-attachment>" not in prompt and
        not re.search(r"不要读|不用读|如何读|怎么读|示例|假设|翻译|https?://",ask) and not missing and
        re.search(r"读|文件内容|第一行|首行|查看|打开",ask)):
        targets = FILE_NAME.findall(re.sub(r"(?<=[\u4e00-\u9fff])(?=[a-zA-Z0-9])"," ",ask))
        if len(targets)==1:
            target = targets[0].removeprefix("/workspace/")
            def matches(path):
                path = str(path or "").removeprefix("/workspace/")
                return path == target or ("/" not in target and PurePosixPath(path).name == target)
            if not any((n=="file_read" and matches(v.get("path") or args.get("path")) and "content" in v) or
                       (n=="shell" and target in str(args.get("command","")) and v.get("output_tail")) or
                       (n=="file_search" and v.get("matches") and target in str(v["matches"]))
                       for n,args,v in valid):
                return gap("read")
    def qq_ok(v):
        result = v.get("qq")
        return result is True or isinstance(result, dict) and result.get("sent") is True
    files = [v for n, _, v in valid if n == "file_send" and (v.get("web") or qq_ok(v))]
    wants_delivery = "file_send" in available and action and re.search(
        r"(?:发给我|发送|发我|发到|传给我|交付|下载).{0,16}(?:文件|附件|压缩包|\.zip|\.pdf)|"
        r"(?:文件|附件|压缩包|\.md|\.zip|\.pdf|\.html).{0,14}(?:发给我|给我发|发我|发送|发到|传给我|交付)", ask, re.I)
    if wants_delivery and not missing and not any(n=="file_send" for n,_,_ in evidence):
        return gap("delivery")
    for line in operation_claims(reply):
        if not SENT.search(line):
            continue
        claimed = FILE_NAME.findall(line)
        has_file = claimed or core._FILE_NOUN.search(line) or wants_delivery
        via_web = bool(re.search(r"网页端?|Web|下载区|收件箱", line, re.I))
        via_qq = bool(re.search(r"QQ|私聊", line, re.I)) or (
            not via_web and (archive.channel.get() in ("qq","onebot") or re.search(r"QQ|私聊", ask, re.I)))
        if has_file:
            matching = [v for v in files if (not via_qq or qq_ok(v)) and (not via_web or v.get("web"))]
            if not matching or any(PurePosixPath(filename).name not in {v.get("name") for v in matching}
                                   for filename in claimed):
                return gap("delivery")
        elif not any(n == "qq_send" and v.get("sent") for n, _, v in valid):
            if not any((not via_qq or qq_ok(v)) and (not via_web or v.get("web")) for v in files):
                return gap("sent")
    wants_file = ((WANT_FILE.search(ask) or core._needs_artifact(ask) and FILE_REQUEST.search(ask))
                  and action and "file_write" in available and not missing)
    def created(line):
        return core.claims_file(line) or (FIXED.search(line) and (FILE_NAME.search(line) or "文件" in line))
    if any(created(line) for line in operation_claims(reply)) or wants_file:
        paths = verified_paths(root, tid)
        # A hand-off receipt proves that an attachment exists. It cannot by
        # itself prove a requested edit or creation of a fresh file.
        if not wants_file:
            paths.update(v["name"] for v in files if isinstance(v.get("name"), str))
        # Shell-generated artifacts need an independent successful read, not just exit 0.
        if "shell" in names and root:
            from .linux_tools import safe_path
            for n, _, v in reversed(valid):
                if n == "shell":
                    break
                if n != "file_read" or not isinstance(v.get("path"), str):
                    continue
                try:
                    path = safe_path(root, v["path"], allow_root=False)
                    if path.is_file() and path.stat().st_size <= 4_000_000:
                        with path.open("rb") as f:
                            if hashlib.file_digest(f, "sha256").hexdigest() == v.get("sha256"):
                                paths.add(v["path"])
                except (ValueError, OSError):
                    continue
        if not paths:
            return gap("file")
        paths.update(v["name"] for v in files if isinstance(v.get("name"), str))
        for line in operation_claims(reply):
            if created(line) or SENT.search(line):
                for filename in FILE_NAME.findall(line):
                    target = filename.removeprefix("/workspace/")
                    if not any(path == target or ("/" not in target and PurePosixPath(path).name == target) for path in paths):
                        return gap("file")
    if COMPLETED.fullmatch(reply.strip()) and action:
        if re.search(r"(?:提醒我|设置提醒|定时提醒)",ask) and not names.intersection({"remind","schedule_agent"}):
            return gap("remind")
        if re.search(r"(?:执行|运行).{0,12}(?:测试|脚本|命令|python|bash|npm|pytest)",ask,re.I) and "shell" not in names:
            return gap("shell")
        if re.search(r"(?:发送|发给我|发到).{0,20}(?:文件|QQ|附件)",ask,re.I) and not files and not any(n=="qq_send" and v.get("sent") for n,_,v in valid):
            return gap("sent")
    return None
