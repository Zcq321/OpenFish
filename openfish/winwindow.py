"""Visible, operator-selected ordinary windows. No global mouse or keyboard injection."""

import asyncio
import base64
import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .desktop import Frame, Surface
from .window_policy import Region, Selection
from .winpad import (
    Windows,
    U,
    K,
    H,
    I,
    P,
    Gui,
    bind,
    require,
    interactive,
    foreground,
    enabled,
    visible,
    thread_id,
    gui_info,
    origin,
    rect,
    at,
    ancestor,
    dpi,
    open_process,
    close,
    process_path,
    name,
    style,
    message,
    clock,
    pump_messages,
    label,
    peek,
)

A = c.WinDLL("advapi32", use_last_error=True)
get_cursor = bind(U, "GetCursorPos", I, P)
minimized = bind(U, "IsIconic", I, H)
get_window = bind(U, "GetWindow", H, H, w.UINT)
get_box = bind(U, "GetWindowRect", I, H, P)
open_token = bind(A, "OpenProcessToken", I, H, w.DWORD, P)
process_times = bind(K, "GetProcessTimes", I, H, P, P, P, P)
key_state = bind(U, "GetAsyncKeyState", c.c_short, I)
to_client = bind(U, "ScreenToClient", I, H, P)
is_unicode = bind(U, "IsWindowUnicode", I, H)
get_system = bind(K, "GetWindowsDirectoryW", w.UINT, P, w.UINT)
get_monitor = bind(U, "MonitorFromRect", H, P, w.DWORD)
monitor_info = bind(U, "GetMonitorInfoW", I, H, P)


class Monitor(c.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("bounds", w.RECT),
        ("work", w.RECT),
        ("flags", w.DWORD),
    ]


def process_info(pid, *, verified_classic=False):
    require(pid != os.getpid())
    handle = open_process(0x1000, False, pid)
    require(handle)
    token = H()
    try:
        require(open_token(handle, 8, c.byref(token)))
        from .winlaunch import ordinary_token
        if not ordinary_token(token):
            raise PermissionError("Ineligible target token")
        path = c.create_unicode_buffer(2048)
        size = w.DWORD(len(path))
        require(process_path(handle, 0, path, c.byref(size)))
        root = c.create_unicode_buffer(512)
        require(0 < get_system(root, len(root)) < len(root))
        program = Path(path.value)
        require(verified_classic or not program.is_relative_to(Path(root.value)))
        require(program.name.isprintable() and len(program.name) <= 52)
        times = [c.c_ulonglong() for _ in range(4)]
        require(process_times(handle, *(c.byref(value) for value in times)))
        return times[0].value, program.name
    finally:
        if token.value:
            close(token)
        close(handle)


def verify_uncovered(parent, area, panel):
    box = w.RECT(area.left, area.top, area.left + area.width, area.top + area.height)
    monitor = get_monitor(c.byref(box), 0)
    info = Monitor()
    info.size = c.sizeof(info)
    require(monitor and monitor_info(monitor, c.byref(info)))
    b = info.bounds
    require(
        b.left <= box.left
        and box.right <= b.right
        and b.top <= box.top
        and box.bottom <= b.bottom
    )
    # Any higher visible window, even a transparent overlay, forces a handoff.
    hwnd = parent
    for _ in range(256):
        hwnd = get_window(hwnd, 3)  # GW_HWNDPREV
        if not hwnd:
            break
        if not visible(hwnd) or minimized(hwnd):
            continue
        other = w.RECT()
        require(get_box(hwnd, c.byref(other)))
        require(
            not area.overlaps(
                Region(
                    other.left,
                    other.top,
                    other.right - other.left,
                    other.bottom - other.top,
                )
            )
        )
    else:
        raise ValueError("Ambiguous z order")
    if panel is None:
        return
    panel_box = w.RECT()
    require(get_box(panel, c.byref(panel_box)))
    require(
        not area.overlaps(
            Region(
                panel_box.left,
                panel_box.top,
                panel_box.right - panel_box.left,
                panel_box.bottom - panel_box.top,
            )
        )
    )


def inspect_target(previous, panel, expected_anchor=None, *, focused_edit=False):
    interactive()
    hwnd = foreground()
    require(
        hwnd
        and hwnd != panel
        and not minimized(hwnd)
        and visible(hwnd)
        and enabled(hwnd)
    )
    require(
        not get_window(hwnd, 4)
        and name(hwnd)
        not in ("#32770", "consolewindowclass", "progman", "workerw", "shell_traywnd")
    )
    require(not style(hwnd, -20) & 0x80)
    pid = w.DWORD()
    tid = thread_id(hwnd, c.byref(pid))
    info = Gui()
    info.size = c.sizeof(info)
    require(tid and gui_info(tid, c.byref(info)) and info.active == hwnd)
    require(
        not (info.flags & ~1) and not info.capture and not info.menu and not info.move
    )
    require(info.focus and ancestor(info.focus, 2) == hwnd)
    birth, program = process_info(pid.value)
    cursor = w.POINT()
    if expected_anchor is None and not focused_edit:
        require(get_cursor(c.byref(cursor)))
    point = (cursor.x, cursor.y)
    if focused_edit:
        # The local button is outside the target. Pin the focused Edit's centre.
        box = w.RECT()
        require(name(info.focus) == "edit" and get_box(info.focus, c.byref(box)))
        point = ((box.left + box.right) // 2, (box.top + box.bottom) // 2)
    elif expected_anchor is not None:
        point = expected_anchor
    child = at(w.POINT(*point))
    if focused_edit:
        require(child == info.focus)
    child_pid = w.DWORD()
    require(
        child
        and ancestor(child, 2) == hwnd
        and thread_id(child, c.byref(child_pid))
        and child_pid.value == pid.value
    )
    require(visible(child) and enabled(child) and is_unicode(child))
    pos = w.POINT()
    bounds = w.RECT()
    require(origin(hwnd, c.byref(pos)) and rect(hwnd, c.byref(bounds)))
    client = Region(pos.x, pos.y, bounds.right, bounds.bottom)
    selection = Selection(
        hwnd, pid.value, birth, child, info.focus, client, dpi(hwnd), point
    )
    selection.validate(
        previous,
        foreground=foreground() == hwnd,
        visible=visible(hwnd),
        ordinary=True,
        unlocked=True,
        covered=False,
    )
    return selection, program


async def probe(selection, phase, goal, area=None, identity=None, point=None):
    request = dict(
        parent=selection.parent,
        pid=selection.process,
        handle=selection.handle,
        dpi=selection.dpi,
        anchor=selection.anchor,
        client=vars(selection.client),
        remote=goal.model != "mock",
        phase=phase,
        automatic=goal.automatic,
        fill=goal.action == "fill",
        capture=area is not None,
        area=vars(area) if area else None,
        identity=identity,
        point=point,
    )
    # Windows' selector loop has no async subprocess transport. Keep a hung UIA
    # provider out of the hotkey pump, with a bounded lifetime and no shell.
    args = [sys.executable, "-B", "-E", "-s", "-m", "openfish.winprobe"]
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "LOCALAPPDATA",
            "USERPROFILE",
            "PROGRAMDATA",
        }
    }
    process = subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        cwd=Path(__file__).resolve().parents[1],
        env=env,
    )
    try:
        data, _ = await asyncio.to_thread(
            process.communicate, json.dumps(request).encode(), 5
        )
        require(process.returncode == 0 and 0 < len(data) < 280000)
        return json.loads(data)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Control inspection unavailable") from exc
    finally:
        if process.poll() is None:
            process.kill()
            await asyncio.to_thread(process.wait, 2)


class SelectedWindow(Windows):
    shortcuts = (6, 7, 8, 9, 10, 11)

    def __init__(self, goal, profile):
        self.identity = None
        self.clicked = False
        self.selection = None
        self.control = None
        self.inspecting = None
        self.description = "将鼠标停在目标控件，按 Ctrl+Alt+F6 选窗"
        super().__init__(goal, profile)

    def release_selection(self):
        if (
            self.inspecting
            and not self.inspecting.done()
            and self.inspecting is not asyncio.current_task()
        ):
            self.inspecting.cancel()
        self.selection = None
        self.bound = None
        self.control = None
        self.invalid = False
        self.description = "请指向原窗口控件，按 Ctrl+Alt+F6 重新选择并交还"

    def on_event(self, h, event, hwnd, obj, child, thread, stamp):
        if self.selection:
            if event == 3 and hwnd != self.selection.parent:
                self.invalid = True
            if event == 0x8005 and hwnd != self.selection.focused:
                self.invalid = True
            if (
                event in (0x800B, 0x8001)
                and hwnd in (self.selection.handle, self.selection.parent)
                and obj == 0
            ):
                self.invalid = True

    def current(self):
        require(self.selection and not self.invalid and (self.client_mode or visible(self.panel)))
        # Hit-test the stored anchor, not the position of the user’s mouse.
        live, _ = inspect_target(self.identity, self.panel, self.selection.anchor)
        require(live == self.selection and self.bound)
        verify_uncovered(live.parent, self.area, self.panel)
        return self.bound

    async def choose(self, session, *, focused_edit=False):
        try:
            reason = "window"
            live, program = inspect_target(self.identity, self.panel, focused_edit=focused_edit)
            reason = "control"
            self.selection = live
            info = await probe(live, session.phase, self.goal)
            require(not session.ended and self.selection == live)
            self.area = Region(**info["area"])
            self.bound = Surface(
                live.handle, live.process, live.parent, **vars(self.area), dpi=live.dpi
            )
            self.bound.check()
            reason = "window"
            self.current()
            self.control = info["identity"]
            self.identity = live.identity
            self.description = f"{program}  PID {live.process}  {info['role']}  ({self.area.left},{self.area.top})  {self.area.width}×{self.area.height}"
            session.change("ready")
            session.handoff = ""
        except PermissionError:
            session.take_over("permissions")
        except Exception:
            session.take_over(reason)

    async def snapshot(self, point):
        target = self.current()
        # Automatic grants stay pinned to the same already-focused editor.
        phase = (
            "click"
            if self.goal.action == "fill" and not self.clicked
            else self.goal.action
        )
        info = await probe(
            self.selection, phase, self.goal, self.area, self.control, point
        )
        require(self.current() == target and info["identity"] == self.control)
        blob = base64.b64decode(info["png"], validate=True)
        return Frame(
            target,
            bytes.fromhex(info["digest"]),
            info["width"],
            info["height"],
            time.monotonic() + 30,
        ), blob

    def checked_point(self, target, point):
        require(self.current() == target)
        absolute = w.POINT(target.left + point[0], target.top + point[1])
        require(
            self.area.contains((absolute.x, absolute.y))
            and at(absolute) == target.handle
        )
        require(foreground() == target.parent and not self.invalid)
        return absolute

    def apply(self, target, point, text):
        pos = self.checked_point(target, point)
        if text:
            require(self.clicked and self.selection.focused == target.handle)
            if name(target.handle) == "edit":
                require(
                    not style(target.handle, -16) & 0x820
                    and not message(target.handle, 0xD2)
                    and not message(target.handle, 14)
                )
                buf = c.create_unicode_buffer(text)
                if self.goal.automatic:
                    self.check_input()
                message(target.handle, 0xC2, 1, c.addressof(buf))
                units = len(text.encode("utf-16-le")) // 2
                require(message(target.handle, 14) == units)
                actual = c.create_unicode_buffer(units + 1)
                message(target.handle, 13, units + 1, c.addressof(actual))
                require(actual.value == text)
            else:
                require(not self.goal.automatic)
                # Only an empty, focused UIA Edit. No shortcuts, clipboard or Enter.
                units = text.encode("utf-16-le")
                until = time.monotonic() + 1.0
                for i in range(0, len(units), 2):
                    require(time.monotonic() < until)
                    require(
                        not any(key_state(key) & 0x8000 for key in (0x76, 0x79, 0x7A))
                    )
                    require(not peek(c.byref(w.MSG()), None, 0x312, 0x312, 0))
                    require(self.current() == target)
                    message(
                        target.handle,
                        0x102,
                        int.from_bytes(units[i : i + 2], "little"),
                        1,
                    )
        else:
            require(
                to_client(target.handle, c.byref(pos))
                and 0 <= pos.x <= 32767
                and 0 <= pos.y <= 32767
            )
            packed = pos.x | (pos.y << 16)
            if self.goal.automatic:
                self.check_input()
            message(target.handle, 0x201, 1, packed)
            message(target.handle, 0x202, 0, packed)
            self.clicked = True
            if self.goal.action == "fill" and not self.goal.automatic:
                self.release_selection()

    def scroll(self, target, point, direction):
        pos = self.checked_point(target, point)
        require(
            -32768 <= pos.x < 32768 and -32768 <= pos.y < 32768 and direction in (-1, 1)
        )
        if self.goal.automatic:
            self.check_input()
        message(
            target.handle,
            0x20A,
            (direction * 120 & 65535) << 16,
            (pos.x & 65535) | ((pos.y & 65535) << 16),
        )

    def pump(self, session):
        require(visible(self.panel) and foreground() != self.panel)
        if self.bound:
            try:
                self.current()
            except ValueError:
                session.take_over("window")
        if session.key != self.last:
            self.last = session.key
            self.armed = clock()
            lines = [
                f"OpenFish · {session.state} · {session.phase}   Ctrl+Alt+F10 接管   F11 急停   F7 拒绝",
                self.description,
                "模型  " + self.destination,
            ]
            if session.state == "paused" and session.handoff == "window":
                lines.append(
                    "已暂停。请检查普通权限、控件类型、前台焦点、鼠标位置和遮挡"
                )
            if session.last == "click" and not self.bound:
                lines.append("已执行点击，下一步为填写。请重新选择已聚焦的空白编辑框")
            if session.state == "ready" and self.bound:
                lines.append("保持鼠标不动。Ctrl+Alt+F8 同意将本次控件截图交给所选模型")
            if session.state == "approve":
                screen = (
                    self.area.left + session.point[0],
                    self.area.top + session.point[1],
                )
                action = {
                    "click": "单击",
                    "fill": "填写",
                    "scroll_up": "上滚一格",
                    "scroll_down": "下滚一格",
                }[session.phase]
                lines.append(f"Ctrl+Alt+F9 仅批准{action} · 屏幕坐标 {screen}")
                if session.phase == "fill":
                    lines.append("仅填写  " + self.goal.text)
            require(label(self.panel, "\r\n".join(lines)))
        for key, stamp in pump_messages():
            if key in (7, 10, 11):
                session.event({7: "decline", 10: "pause", 11: "stop"}[key], session.key)
                return
            if (
                self.last != session.key
                or not 300 < ((stamp - self.armed) & 0xFFFFFFFF) < 1800000
            ):
                continue
            if (
                key == 6
                and not self.bound
                and session.state in ("select", "ready", "paused")
            ):
                session.change("selecting")
                self.description = "正在核验窗口和控件…"
                self.inspecting = asyncio.create_task(self.choose(session))
            elif key == 8 and self.bound and session.state == "ready":
                session.event("share", session.key)
            elif key == 9 and session.state == "approve":
                session.event("approve", session.key)

    def close(self):
        self.release_selection()
        super().close()
