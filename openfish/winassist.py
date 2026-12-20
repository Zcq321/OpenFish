"""Interactive grant and one local stop. No keyboard hooks or injected keys."""

import ctypes as c
from ctypes import wintypes as w
import time
from .winpad import (
    Windows,
    H, S, N,
    U,
    I,
    P,
    bind,
    require,
    clock,
    visible,
    foreground,
    exists,
    focus,
    pump_messages,
    label,
    create,
    name,
    style,
    message,
)
from .winwindow import (
    SelectedWindow,
    verify_uncovered,
    key_state,
    process_info,
)
from .window_policy import Region


title = bind(U, "GetWindowTextW", I, w.HWND, P, I)


# WS_EX_NOACTIVATE alone does not prevent a child BUTTON from activating
# its parent or taking keyboard focus via WM_MOUSEACTIVATE.
_controls = c.WinDLL("comctl32", use_last_error=True)
_SUBCLASS = c.WINFUNCTYPE(S, H, w.UINT, N, S, N, N)
_subclass = bind(_controls, "SetWindowSubclass", I, H, _SUBCLASS, N, N)
_forward = bind(_controls, "DefSubclassProc", S, H, w.UINT, N, S)


@_SUBCLASS
def _no_activate(hwnd, msg, wp, lp, ident, data):
    if msg == 0x21:  # WM_MOUSEACTIVATE
        return 3  # MA_NOACTIVATE: deliver click, keep the editor focused
    return _forward(hwnd, msg, wp, lp)


class Grant:
    pending = None
    stop_button = None
    grant_button = None
    press = None

    def __init__(self, goal, profile, *, client_mode=False):
        self.client_mode = client_mode
        self.direct_draft = client_mode and goal.target == "pad" and goal.action == "fill"
        if client_mode:
            self.shortcuts = (11,) if goal.target == "pad" else (6, 11)
        super().__init__(goal, profile)
        if client_mode:
            return
        try:
            self.stop_button = create(
                0,
                "BUTTON",
                "停止   Ctrl+Alt+F11",
                0x50000000,
                18,
                165,
                290,
                37,
                self.panel,
                None,
                None,
                None,
            )
            require(self.stop_button)
            self.grant_button = create(
                0, "BUTTON", "核对目标", 0x50000000,
                326, 165, 399, 37, self.panel, None, None, None,
            )
            require(self.grant_button)
            for control in (self.panel, self.grant_button, self.stop_button):
                require(_subclass(control, _no_activate, 1, 0))
        except Exception:
            self.close()
            raise

    def check_input(self):
        # Only the explicit emergency stop matters. Never infer a takeover
        # from unrelated typing or pointer movement.
        require(not key_state(0x7A) & 0x8000)

    def pump(self, session):
        # A draft may still be behind the client on the first click. Keep the
        # proposal open, discard this click and require a fresh confirmation.
        try:
            if self.client_mode:
                return self.client_pump(session)
            self._pump(session)
        except ValueError:
            if (self.goal.target != "pad" or session.allowed is not None
                    or session.ended or not exists(self.edit) or (not self.client_mode and not visible(self.panel))):
                raise
            self.pending = self.press = self.bound = None
            self.invalid = False
            self.armed = clock()
            if self.client_mode:
                session.handoff = "refocus"
                return
            if message(self.edit, 14) and self.goal.action != "observe":
                hint = "便签已有内容，请先清空，再点确认"
            else:
                hint = "请点入便签白框，移开遮挡后再次确认"
            require(label(self.grant_button, hint))
            session.handoff = "refocus"

    def client_pump(self, session):
        import asyncio

        keys = {k for k, _ in pump_messages()}
        if 11 in keys:
            session.stop()
            return
        if session.allowed is not None:
            self.current()
            return
        if self.goal.target == "pad":
            require(exists(self.edit) and foreground() == self.pad)
        elif session.state == "select":
            if 6 not in keys:
                return
            if self.goal.target == "window":
                session.change("selecting")
                self.inspecting = asyncio.create_task(self.choose(session))
                return
            self.current()
            session.change("ready")
        elif session.state != "ready":
            return
        if any(key_state(k) & 0x8000 for k in (1, 0x11, 0x12, 0x75)):
            return
        session.authorize()

    def _pump(self, session):
        require(visible(self.panel) and foreground() != self.panel)
        actions = list(pump_messages(self.stop_button, self.grant_button))
        if any(k == 11 for k, t in actions) or message(self.stop_button, 0xF2) & 4:
            session.stop()
            return
        if self.bound:
            self.current()
        if self.last != session.key:
            self.press = None
            self.last = session.key
            self.armed = clock()
            goal = self.goal
            task = {
                "observe": "观察",
                "click": "单击编辑区",
                "scroll_up": "上滚",
                "scroll_down": "下滚",
                "fill": "点击并填写外部空白框" if goal.external_fill else "点击并填写空白草稿",
            }[goal.action]
            desc = getattr(
                self,
                "description",
                "本机临时便签" if goal.target == "pad" else "经典记事本空白草稿",
            )
            lines = [
                f"OpenFish  {task} · {session.done}/{len(session.plan)} 步 · 最多 60 秒（含选窗）",
                desc,
                "图片 → " + self.destination,
            ]
            caption = "确认截图并开始本次任务  ·  Ctrl+Alt+F8"
            if session.allowed:
                caption = "协作中  ·  需要结束时点击停止"
                lines.append("正在执行，请保持目标在前台")
            elif goal.target == "window" and not self.bound:
                if session.state == "selecting":
                    caption = "正在核对目标…"
                else:
                    caption = "选中当前输入框"
                    lines[1] = "先点入目标编辑框，再点下方「选中当前输入框」。也可指向控件按 Ctrl+Alt+F6"
            else:
                lines.append("核对上方目标后，点击下方确认按钮，同意本次全部步骤和逐步截图")
            if self.grant_button:
                require(label(self.grant_button, caption))
            if goal.text:
                lines.append("草稿  " + goal.text)
            require(label(self.panel, "\r\n".join(lines)))
        if self.pending is not None:
            require(
                self.current() == self.pending
                and time.monotonic() < self.release_by
            )
            if any(key_state(k) & 0x8000 for k in (1, 0x11, 0x12, 0x77)):
                return
            self.pending = None
            session.handoff = ""
            session.authorize()
            return
        if session.allowed:
            return
        for key, when in actions:
            if not 300 < ((when - self.armed) & 0xFFFFFFFF) < 90000:
                continue
            if key == "down":
                self.press = (session.key, when)
                continue
            mouse = key == "up"
            if mouse:
                press, self.press = self.press, None
                if not press or press[0] != session.key or ((when - press[1]) & 0xFFFFFFFF) > 2000:
                    continue
                if session.state not in ("select", "ready"):
                    continue
                key = 6 if self.goal.target == "window" and not self.bound else 8
            if key == 6 and self.goal.target == "window" and session.state == "select":
                import asyncio

                session.change("selecting")
                self.description = "正在核对目标，请保持鼠标不动"
                self.inspecting = asyncio.create_task(self.choose(session, focused_edit=mouse))
                return
            if key == 8 and (
                (self.goal.target != "window" and session.state == "select")
                or (session.state == "ready" and self.bound)
            ):
                if self.goal.target == "pad" and foreground() != self.pad:
                    bind(U, "ShowWindow", I, H, I)(self.pad, 9)  # SW_RESTORE
                    bind(U, "SetForegroundWindow", I, H)(self.pad)
                    focus(self.edit)
                    raise ValueError("Confirm again on the visible editor")
                self.pending = self.current()
                self.release_by = time.monotonic() + 3
                return


class AssistedWindow(Grant, SelectedWindow):
    shortcuts = (6, 8, 11)

    def current(self):
        t = super().current()
        if self.goal.action in ("click", "fill"):
            require(
                name(t.handle) == "edit"
                and self.selection.focused == t.handle
                and not style(t.handle, -16) & 0x820
                and not message(t.handle, 0xD2)
                and not message(t.handle, 14)
            )
        return t

    def apply(self, target, point, text):
        require(self.goal.action == "click" or self.goal.external_fill)
        if text:
            require(self.goal.external_fill and self.clicked and text == self.goal.text)
        else:
            require(not self.clicked)
        self.check_input()
        super().apply(target, point, text)

    def scroll(self, target, point, direction):
        require(self.goal.action == ("scroll_up" if direction == 1 else "scroll_down"))
        self.check_input()
        super().scroll(target, point, direction)


class AssistedDraft(Grant, Windows):
    def write_draft(self):
        import os
        from .winpad import ancestor, interactive, thread_id

        interactive()
        pid = w.DWORD()
        require(self.direct_draft and self.goal.target == "pad" and self.goal.action == "fill")
        require(thread_id(self.edit, c.byref(pid)) and pid.value == os.getpid()
                and ancestor(self.edit, 2) == self.pad and name(self.edit) == "edit"
                and not message(self.edit, 14))
        text = self.goal.text
        require(label(self.edit, text))
        units = len(text.encode("utf-16-le")) // 2
        buf = c.create_unicode_buffer(units + 1)
        require(message(self.edit, 14) == units)
        message(self.edit, 13, units + 1, c.addressof(buf))
        require(buf.value == text)

    shortcuts = (8, 11)

    def current(self):
        t = super().current()
        verify_uncovered(t.parent, Region(t.left, t.top, t.width, t.height), self.panel)
        if self.goal.target == "notepad":
            process_info(t.process, verified_classic=True)
            caption = c.create_unicode_buffer(200)
            require(
                title(t.parent, caption, len(caption))
                and caption.value in ("Untitled - Notepad", "无标题 - 记事本")
            )
        return t

    def apply(self, target, point, text):
        self.check_input()
        require(not text or self.goal.action == "fill" and self.goal.text == text)
        super().apply(target, point, text)
