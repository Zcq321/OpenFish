"""Opt-in Win32 adapter. All window messages run on the owning GUI thread."""

import asyncio
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import os
from PIL import Image
from .desktop import Surface, picture

U = c.WinDLL("user32", use_last_error=True)
K = c.WinDLL("kernel32", use_last_error=True)
G = c.WinDLL("gdi32", use_last_error=True)
H = w.HANDLE
I = c.c_int
P = c.c_void_p
N = c.c_size_t
S = c.c_ssize_t
W = w.LPCWSTR


def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


create = bind(U, "CreateWindowExW", H, w.DWORD, W, W, w.DWORD, I, I, I, I, H, H, H, P)
destroy = bind(U, "DestroyWindow", I, H)
visible = bind(U, "IsWindowVisible", I, H)
enabled = bind(U, "IsWindowEnabled", I, H)
exists = bind(U, "IsWindow", I, H)
foreground = bind(U, "GetForegroundWindow", H)
ancestor = bind(U, "GetAncestor", H, H, I)
focus = bind(U, "SetFocus", H, H)
thread_id = bind(U, "GetWindowThreadProcessId", w.DWORD, H, P)
gui_info = bind(U, "GetGUIThreadInfo", I, w.DWORD, P)
class_name = bind(U, "GetClassNameW", I, H, P, I)
style = bind(U, "GetWindowLongW", w.LONG, H, I)
rect = bind(U, "GetClientRect", I, H, P)
origin = bind(U, "ClientToScreen", I, H, P)
at = bind(U, "WindowFromPoint", H, w.POINT)
dpi = bind(U, "GetDpiForWindow", w.UINT, H)
label = bind(U, "SetWindowTextW", I, H, W)
hotkey = bind(U, "RegisterHotKey", I, H, I, w.UINT, w.UINT)
release_key = bind(U, "UnregisterHotKey", I, H, I)
peek = bind(U, "PeekMessageW", I, P, H, w.UINT, w.UINT, w.UINT)
translate = bind(U, "TranslateMessage", I, P)
dispatch = bind(U, "DispatchMessageW", S, P)
send = bind(U, "SendMessageTimeoutW", S, H, w.UINT, N, S, w.UINT, w.UINT, P)
desktop = bind(U, "OpenInputDesktop", H, w.DWORD, I, w.DWORD)
desk_info = bind(U, "GetUserObjectInformationW", I, H, I, P, w.DWORD, P)
close_desk = bind(U, "CloseDesktop", I, H)
open_process = bind(K, "OpenProcess", H, w.DWORD, I, w.DWORD)
process_path = bind(K, "QueryFullProcessImageNameW", I, H, w.DWORD, P, P)
close = bind(K, "CloseHandle", I, H)
system_directory = bind(K, "GetSystemDirectoryW", w.UINT, P, w.UINT)
dc_create = bind(G, "CreateCompatibleDC", H, H)
dib = bind(G, "CreateDIBSection", H, H, P, w.UINT, P, H, w.DWORD)
select = bind(G, "SelectObject", H, H, H)
free_dc = bind(G, "DeleteDC", I, H)
free_object = bind(G, "DeleteObject", I, H)
flush = bind(G, "GdiFlush", I)
clock = bind(K, "GetTickCount", w.DWORD)
HOOK = c.WINFUNCTYPE(None, H, w.DWORD, H, w.LONG, w.LONG, w.DWORD, w.DWORD)
hook = bind(
    U, "SetWinEventHook", H, w.DWORD, w.DWORD, H, HOOK, w.DWORD, w.DWORD, w.DWORD
)
unhook = bind(U, "UnhookWinEvent", I, H)


class Gui(c.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("flags", w.DWORD),
        ("active", H),
        ("focus", H),
        ("capture", H),
        ("menu", H),
        ("move", H),
        ("caret", H),
        ("caret_rect", w.RECT),
    ]


def require(condition):
    if not condition:
        raise ValueError("Window no longer eligible")


def message(hwnd, code, a=0, b=0):
    out = N()
    require(send(hwnd, code, a, b, 0x23, 150, c.byref(out)))
    return out.value


def name(hwnd):
    text = c.create_unicode_buffer(128)
    require(class_name(hwnd, text, len(text)))
    return text.value.lower()


def interactive():
    desk = desktop(0, False, 1)
    require(desk)
    try:
        text = c.create_unicode_buffer(128)
        size = w.DWORD()
        require(
            desk_info(desk, 2, text, c.sizeof(text), c.byref(size))
            and text.value.lower() == "default"
        )
    finally:
        close_desk(desk)


def classic(pid, hwnd):
    require(name(hwnd) == "notepad")
    process = open_process(0x1000, False, pid)
    require(process)
    try:
        buf = c.create_unicode_buffer(1024)
        size = w.DWORD(len(buf))
        require(process_path(process, 0, buf, c.byref(size)))
        directory = c.create_unicode_buffer(512)
        require(0 < system_directory(directory, len(directory)) < len(directory))
        require(Path(buf.value) == Path(directory.value) / "notepad.exe")
    finally:
        close(process)


def normalize_blank_caret(image, hwnd, left, top):
    """Remove only the OS-reported blinking caret of a verified empty EDIT."""
    info = Gui()
    info.size = c.sizeof(info)
    tid = thread_id(hwnd, None)
    require(tid and gui_info(tid, c.byref(info)) and info.focus == hwnd)
    if info.caret != hwnd:
        return
    box = info.caret_rect
    if not (0 < box.right - box.left <= 8 and 0 < box.bottom - box.top <= 128):
        return
    pos = w.POINT()
    require(origin(hwnd, c.byref(pos)) and not message(hwnd, 14))
    x, y = pos.x - left, pos.y - top
    image.paste("white", (box.left+x, box.top+y, box.right+x, box.bottom+y))


def render(t):
    """Ask the exact EDIT to paint its client into a private top-down 32-bit bitmap."""
    dc = dc_create(None)
    require(dc)
    bitmap = old = None
    try:
        header = (w.LONG * 10)(40, t.width, -t.height, 0x200001)
        bits = P()
        bitmap = dib(dc, header, 0, c.byref(bits), None, 0)
        require(bitmap and bits.value)
        old = select(dc, bitmap)
        require(old and old != P(-1).value)
        message(t.handle, 0x317, dc, 12)  # WM_PRINT with PRF_CLIENT and PRF_ERASEBKGND
        require(flush())
        raw = c.string_at(bits, t.width * t.height * 4)
        require(any(raw[:4096]) or any(raw))
        return Image.frombytes("RGB", (t.width, t.height), raw, "raw", "BGRX")
    finally:
        if old:
            select(dc, old)
        if bitmap:
            free_object(bitmap)
        free_dc(dc)


def pump_messages(stop_button=None, grant_button=None):
    msg = w.MSG()
    for _ in range(80):
        if not peek(c.byref(msg), None, 0, 0, 1):
            break
        if stop_button and msg.hWnd == stop_button and msg.message == 0x201:
            yield 11, msg.time
        elif grant_button and msg.hWnd == grant_button and msg.message in (0x201, 0x202):
            # Consume both edges here: BUTTON's default procedure would steal focus.
            if at(msg.pt) == grant_button:
                yield ("down" if msg.message == 0x201 else "up"), msg.time
        elif msg.message == 0x312:
            yield msg.wParam, msg.time
        else:
            translate(c.byref(msg))
            dispatch(c.byref(msg))


# The draft remains a manually editable window after the session stops.
_pad = None
_edit = None
_idle = None
_drafts = set()


async def manual_pad():
    while _drafts:
        _drafts.difference_update([h for h in _drafts if not exists(h)])
        list(pump_messages())
        await asyncio.sleep(0.03)


def draft(*, fresh=False):
    global _pad, _edit
    if fresh or not _pad or not exists(_pad):
        _pad = create(
            0,
            "STATIC",
            "OpenFish · 本机临时便签（关闭即丢弃）",
            0x10CA0000,
            80,
            240,
            630,
            300,
            None,
            None,
            None,
            None,
        )
        require(_pad)
        _drafts.add(_pad)
        _edit = create(
            0x200, "EDIT", "", 0x50301044, 12, 34, 580, 188, _pad, None, None, None
        )
        require(_edit)
    bind(U, "ShowWindow", I, H, I)(_pad, 9)
    bind(U, "SetForegroundWindow", I, H)(_pad)
    focus(_edit)
    return _pad, _edit


class Windows:
    native = True
    client_mode = False
    direct_draft = False
    shortcuts = (7, 8, 9, 10, 11)

    def __init__(self, goal, profile):
        global _idle
        interactive()
        if _idle:
            _idle.cancel()
        self.keys = []
        self.hooks = []
        self.panel = None
        self.goal = goal
        self.last = None
        self.bound = None
        self.invalid = False
        self.armed = 0
        self.callback = HOOK(self.on_event)
        self.destination = (
            "本机模拟，不外发"
            if goal.model == "mock"
            else f"{profile.model} @ {profile.url}"
        )
        try:
            if goal.model != "mock":
                require(len(self.destination) <= 96 and self.destination.isascii())
            require(self.destination.isprintable())
            if goal.target == "pad":
                self.pad, self.edit = draft(fresh=self.direct_draft)
            if self.direct_draft:
                return
            if not self.client_mode:
                self.panel = create(
                    0x08000008,
                    "STATIC",
                    "OpenFish",
                    0x82800080,  # WS_CLIPCHILDREN: keep the stop button visible
                    16,
                    12,
                    760,
                    219,
                    None,
                    None,
                    None,
                    None,
                )
                require(self.panel)
                bind(U, "ShowWindow", I, H, I)(self.panel, 4)  # SW_SHOWNOACTIVATE
            for number in self.shortcuts:
                # F12 is reserved by Windows, so use Ctrl+Alt+F7 for refusal.
                require(hotkey(None, number, 0x4003, 0x6F + number))
                self.keys.append(number)
            for event in (3, 0x8005, 0x800B, 0x8001):
                h = hook(event, event, None, self.callback, 0, 0, 0)
                require(h)
                self.hooks.append(h)
        except Exception:
            self.close()
            raise

    def on_event(self, h, event, hwnd, obj, child, thread, stamp):
        if not self.bound:
            return
        if event == 3 and hwnd != self.bound.parent:
            self.invalid = True
        if event == 0x8005 and hwnd != self.bound.handle:
            self.invalid = True
        if (
            event in (0x800B, 0x8001)
            and hwnd in (self.bound.handle, self.bound.parent)
            and obj == 0
        ):
            self.invalid = True

    def release_selection(self):
        if self.bound:
            self.previous = (self.bound.parent, self.bound.process, self.bound.handle)
        self.bound = None
        self.invalid = False

    def current(self):
        interactive()
        require(not self.invalid and (self.client_mode or visible(self.panel)))
        parent = foreground()
        require(parent and visible(parent) and enabled(parent))
        pid = w.DWORD()
        thread = thread_id(parent, c.byref(pid))
        info = Gui()
        info.size = c.sizeof(info)
        require(thread and gui_info(thread, c.byref(info)))
        child = info.focus
        require(
            child
            and not (info.flags & ~1)
            and not info.capture
            and not info.menu
            and not info.move
        )
        require(
            ancestor(child, 2) == parent
            and thread_id(child, None) == thread
            and visible(child)
            and enabled(child)
        )
        require(name(child) == "edit" and not style(child, -16) & 0x820)
        if self.goal.target == "pad":
            require((parent, child, pid.value) == (self.pad, self.edit, os.getpid()))
        else:
            classic(pid.value, parent)
        require(not message(child, 0xD2))  # EM_GETPASSWORDCHAR
        if self.goal.target != "pad" or self.goal.action != "observe":
            require(message(child, 14) == 0)
        bounds = w.RECT()
        pos = w.POINT()
        require(rect(child, c.byref(bounds)) and origin(child, c.byref(pos)))
        t = Surface(
            child,
            pid.value,
            parent,
            pos.x,
            pos.y,
            bounds.right,
            bounds.bottom,
            dpi(child),
        )
        t.check()
        # Confirm the foreground hit-test before taking any pixels.
        for x, y in (
            (2, 2),
            (t.width - 3, 2),
            (2, t.height - 3),
            (t.width - 3, t.height - 3),
            (t.width // 2, t.height // 2),
        ):
            require(at(w.POINT(t.left + x, t.top + y)) == child)
        if hasattr(self, "previous"):
            require((parent, pid.value, child) == self.previous)
        if not self.bound:
            self.bound = t
        require(t == self.bound)
        return t

    def capture(self):
        surface = self.current()
        image = render(surface)
        if self.goal.action in ("click", "fill"):
            normalize_blank_caret(image, surface.handle, surface.left, surface.top)
        require(self.current() == surface)
        return picture(surface, image)

    def apply(self, target, point, text):
        x, y = point
        require(
            self.current() == target
            and 0 <= x < target.width
            and 0 <= y < target.height
        )
        require(at(w.POINT(target.left + x, target.top + y)) == target.handle)
        if text:
            buf = c.create_unicode_buffer(text)
            require(message(target.handle, 14) == 0)
            if self.goal.automatic:
                self.check_input()
            message(target.handle, 0xC2, 1, c.addressof(buf))  # EM_REPLACESEL, no Enter
            units = len(text.encode("utf-16-le")) // 2
            require(message(target.handle, 14) == units)
            if self.goal.target == "pad":
                check = c.create_unicode_buffer(units + 1)
                message(target.handle, 13, units + 1, c.addressof(check))
                require(check.value == text)
        else:
            pos = x | (y << 16)
            if self.goal.automatic:
                self.check_input()
            message(target.handle, 0x201, 1, pos)
            message(target.handle, 0x202, 0, pos)

    def pump(self, session):
        require(visible(self.panel))
        if self.goal.target == "pad":
            require(visible(self.pad))
        if session.key != self.last:
            self.last = session.key
            self.armed = clock()
            title = (
                "OpenFish 便签"
                if self.goal.target == "pad"
                else "系统经典记事本（空白）"
            )
            lines = [
                f"OpenFish  ·  {title}  ·  {session.state}  ·  {session.phase}",
                "Ctrl+Alt+F10 暂停    Ctrl+Alt+F11 紧急停止    Ctrl+Alt+F7 拒绝",
                "截图仅含当前编辑区，目标模型  " + self.destination,
            ]
            if session.state in ("select", "ready", "paused"):
                lines.append(
                    "聚焦指定编辑区，按 Ctrl+Alt+F8 选择并同意将本次截图交给上述模型。"
                )
            if session.state == "approve":
                lines.append(
                    f"Ctrl+Alt+F9 仅批准本次 {session.phase}，编辑区坐标 {session.point}"
                )
                if session.phase == "fill":
                    lines.append("仅填写  " + session.goal.text)
            require(label(self.panel, "\r\n".join(lines)))

        require(foreground() != self.panel)
        for key, stamp in pump_messages():
            if key in (7, 10, 11):
                session.event({7: "decline", 10: "pause", 11: "stop"}[key], session.key)
                return
            if (
                self.last != session.key
                or not 300 < ((stamp - self.armed) & 0xFFFFFFFF) < 1800000
            ):
                continue
            if key == 8 and session.state in ("select", "ready", "paused"):
                self.current()
                session.event("share", session.key)
            if key == 9 and session.state == "approve":
                session.event("approve", session.key)

    def close(self):
        global _idle
        for key in self.keys:
            release_key(None, key)
        for h in self.hooks:
            unhook(h)
        if self.panel:
            destroy(self.panel)
        if _drafts:
            _idle = asyncio.create_task(manual_pad())
