"""Manual Windows acceptance target. No saved drafts, outbound requests or simulated input."""

import ctypes as c
from pathlib import Path
import sys
import time
from .winpad import create, destroy, exists, focus, pump_messages, require


def run():
    watch = Path(sys.argv[sys.argv.index("--watch") + 1]) if "--watch" in sys.argv else None
    if c.windll.shell32.IsUserAnAdmin():
        if "--restricted-child" in sys.argv:
            raise RuntimeError("无法以普通权限运行测试草稿")
        from .winlaunch import restricted_run

        args = ["-I", "-B", "-X", "utf8", "-m", __spec__.name, "--restricted-child"]
        if watch:
            args.extend(["--watch", str(watch)])
        raise SystemExit(restricted_run(args))
    require(c.windll.user32.SetProcessDpiAwarenessContext(c.c_void_p(-4)))
    window = create(
        0,
        "STATIC",
        "OpenFish · 本地测试草稿",
        0x10CA0000,
        60,
        240,
        650,
        300,
        None,
        None,
        None,
        None,
    )
    require(window)
    edit = create(
        0x200, "EDIT", "", 0x50301044, 24, 48, 550, 120, window, None, None, None
    )
    require(edit)
    focus(edit)
    until = time.monotonic() + 240
    while exists(window) and time.monotonic() < until:
        list(pump_messages())
        if not exists(edit) or (watch and not watch.exists()):
            break
        time.sleep(0.03)
    if exists(window):
        destroy(window)


if __name__ == "__main__":
    run()
