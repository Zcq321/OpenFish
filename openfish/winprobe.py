"""One-shot read-only UIA probe. No command execution, input, persistence or network."""

import base64
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import sys
from uuid import UUID
from PIL import Image
from .window_policy import Region, classify, crop, allow_automatic
from .winpad import (
    U,
    I,
    H,
    P,
    bind,
    require,
    interactive,
    foreground,
    ancestor,
    at,
    rect,
    origin,
    thread_id,
    dpi,
    dc_create,
    select,
    dib,
    flush,
    free_dc,
    free_object,
    normalize_blank_caret,
    name,
)
from .desktop import Surface, picture

ole = c.OleDLL("ole32")
automation = c.WinDLL("oleaut32")
free_text = bind(automation, "SysFreeString", None, P)
text_len = bind(automation, "SysStringLen", w.UINT, P)
array_get = bind(automation, "SafeArrayGetElement", I, P, P, P)
array_low = bind(automation, "SafeArrayGetLBound", I, P, w.UINT, P)
array_high = bind(automation, "SafeArrayGetUBound", I, P, w.UINT, P)
array_free = bind(automation, "SafeArrayDestroy", I, P)
clear = bind(automation, "VariantClear", I, P)
print_window = bind(U, "PrintWindow", I, H, H, w.UINT)
aware = bind(U, "SetProcessDpiAwarenessContext", I, H)
get_title = bind(U, "GetWindowTextW", I, H, P, I)


def call(ptr, index, *args):
    # COM method indices count IUnknown's three entries. Windows SDK UIAutomationClient.h.
    require(ptr.value)
    table = c.cast(ptr, c.POINTER(c.POINTER(P))).contents
    func = c.WINFUNCTYPE(I, P, *(type(x) for x in args))(table[index])
    require(func(ptr, *args) >= 0)


def result(ptr, index, kind, *args):
    out = kind()
    call(ptr, index, *args, P(c.addressof(out)))
    return out


def number(ptr, index):
    return result(ptr, index, I).value


def string(ptr, index):
    value = result(ptr, index, P)
    try:
        require(text_len(value) <= 512)
        return c.wstring_at(value) if value.value else ""
    finally:
        free_text(value)


def runtime_id(element):
    array = result(element, 4, P)
    require(array.value)
    try:
        lo, hi = I(), I()
        require(
            array_low(array, 1, c.byref(lo)) == 0
            and array_high(array, 1, c.byref(hi)) == 0
        )
        require(0 <= hi.value - lo.value < 64)
        parts = []
        for index in range(lo.value, hi.value + 1):
            item = I()
            require(array_get(array, c.byref(I(index)), c.byref(item)) == 0)
            parts.append(item.value)
        return parts
    finally:
        array_free(array)


def not_password(element):
    # GetCurrentPropertyValueEx, ignoreDefaultValue TRUE. VT_UNKNOWN is a refusal.
    variant = (c.c_ulonglong * 3)()
    call(element, 11, I(30019), I(1), P(c.addressof(variant)))
    try:
        return (variant[0] & 65535) == 11 and (variant[1] & 65535) == 0
    finally:
        clear(c.byref(variant))


def empty_editor(element):
    # Request the actual ValuePattern interface, not an untyped IUnknown.
    iid = c.create_string_buffer(UUID("a94cd8b1-0844-4cd6-9d2d-640537ab39e9").bytes_le)
    pattern = result(element, 14, P, I(10002), P(c.addressof(iid)))
    try:
        require(number(pattern, 5) == 0)
        value = result(pattern, 4, P)
        try:
            return text_len(value) == 0
        finally:
            free_text(value)
    finally:
        if pattern.value:
            release(pattern)


def release(ptr):
    fn = c.cast(ptr, c.POINTER(c.POINTER(P))).contents[2]
    c.WINFUNCTYPE(w.ULONG, P)(fn)(ptr)


def verify_focus(ui, pid):
    focused = result(ui, 8, P)
    require(focused.value)
    try:
        require(number(focused, 20) == pid and number(focused, 35) == 0)
        if number(focused, 21) == 50004:
            require(not_password(focused))
    finally:
        release(focused)


def inspect(ui, request, point):
    element = result(ui, 7, P, w.POINT(*point))
    require(element.value)
    try:
        require(number(element, 20) == request["pid"])
        kind = number(element, 21)
        require(number(element, 35) == 0)
        if kind == 50004:
            require(not_password(element))
        title = c.create_unicode_buffer(512)
        length = get_title(request["parent"], title, len(title))
        require(0 < length < 511)
        labels = [
            title.value,
            string(element, 23),
            string(element, 29),
            string(element, 30),
        ]
        args = dict(
            password=False,
            enabled=bool(number(element, 28)),
            offscreen=bool(number(element, 38)),
            focus=bool(number(element, 26)),
            action=request["phase"],
            remote=request["remote"],
        )
        # Reject sensitive metadata before asking whether an editor is empty.
        role = classify(kind, labels, empty=True, **args)
        if request.get("automatic"):
            allow_automatic(role, request["phase"], args["focus"])
        if request["fill"]:
            require(role == "edit" and empty_editor(element))
        box = result(element, 43, w.RECT)
        control = Region(box.left, box.top, box.right - box.left, box.bottom - box.top)
        require(control.contains(point))
        identity = hashlib.sha256(
            json.dumps([runtime_id(element), kind, labels, vars(control)]).encode()
        ).hexdigest()
        return identity, role, control
    finally:
        release(element)


def render_client(parent, client, area):
    # Request only the selected window's client. Never read the desktop framebuffer.
    canvas = dc_create(None)
    require(canvas)
    bitmap = old = None
    try:
        width, height = client.width, client.height
        require(width > 0 and height > 0 and width * height <= 8_500_000)
        header = (w.LONG * 10)(40, width, -height, 0x200001)
        bits = P()
        bitmap = dib(canvas, header, 0, c.byref(bits), None, 0)
        require(bitmap and bits.value)
        old = select(canvas, bitmap)
        require(old and old != P(-1).value)
        require(print_window(parent, canvas, 3) and flush())
        start = bits.value + 4 * (
            (area.top - client.top) * width + area.left - client.left
        )
        data = b"".join(
            c.string_at(start + 4 * y * width, area.width * 4)
            for y in range(area.height)
        )
        image = Image.frombytes("RGB", (area.width, area.height), data, "raw", "BGRX")
        require(image.getbbox() is not None)
        return image
    finally:
        if old:
            select(canvas, old)
        if bitmap:
            free_object(bitmap)
        free_dc(canvas)


def verify_window(req):
    interactive()
    hwnd = req["parent"]
    pid = w.DWORD()
    require(
        foreground() == hwnd
        and thread_id(hwnd, c.byref(pid))
        and pid.value == req["pid"]
    )
    require(dpi(hwnd) == req["dpi"])
    bounds = w.RECT()
    pos = w.POINT()
    require(rect(hwnd, c.byref(bounds)) and origin(hwnd, c.byref(pos)))
    client = Region(pos.x, pos.y, bounds.right, bounds.bottom)
    require(vars(client) == req["client"])
    require(
        at(w.POINT(*req["anchor"])) == req["handle"]
        and ancestor(req["handle"], 2) == hwnd
    )
    return client


def probe(req):
    client = verify_window(req)
    clsid = UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le
    iid = UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le
    ui = P()
    ole.CoInitializeEx(None, 0)
    try:
        ole.CoCreateInstance(clsid, None, 1, iid, c.byref(ui))
        verify_focus(ui, req["pid"])
        identity, role, bounds = inspect(ui, req, req["anchor"])
        area = crop(client, bounds, req["anchor"])
        output = {"identity": identity, "role": role, "area": vars(area)}
        if req["capture"]:
            require(identity == req["identity"] and vars(area) == req["area"])
            image = render_client(req["parent"], client, area)
            if req["automatic"] and req["phase"] in ("click", "fill") and name(req["handle"]) == "edit":
                normalize_blank_caret(image, req["handle"], area.left, area.top)
            verify_window(req)
            verify_focus(ui, req["pid"])
            require(inspect(ui, req, req["anchor"])[0] == identity)
            if req["point"] is not None:
                point = [area.left + req["point"][0], area.top + req["point"][1]]
                require(area.contains(point) and at(w.POINT(*point)) == req["handle"])
                require(inspect(ui, req, point)[0] == identity)
            surface = Surface(
                req["handle"], req["pid"], req["parent"], **vars(area), dpi=req["dpi"]
            )
            frame, blob = picture(surface, image)
            output.update(
                png=base64.b64encode(blob).decode("ascii"),
                digest=frame.digest.hex(),
                width=frame.width,
                height=frame.height,
            )
        return output
    finally:
        if ui.value:
            release(ui)
        ole.CoUninitialize()


if __name__ == "__main__":
    try:
        require(aware(H(-4)))
        print(json.dumps(probe(json.loads(sys.stdin.buffer.read(4096)))))
    except Exception:
        raise SystemExit(2) from None
