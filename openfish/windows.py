"""Foreground Windows entry point for the self-contained distribution."""
import argparse
import asyncio
import os
from pathlib import Path
import socket
import stat
import sys
import threading
import webbrowser

ROOT = Path(__file__).resolve().parents[1]

def state_directory(root):
    data = root / "state"
    marker = data / ".openfish-windows"
    try:
        data.mkdir(mode=0o700)
    except FileExistsError:
        attrs = data.lstat()
        if stat.S_ISLNK(attrs.st_mode) or getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError("数据目录是重解析点，请将软件解压到独立的本地目录。")
        if not marker.is_file():
            raise OSError("state 目录已存在且不属于本版本。请解压到新的空目录。")
    else:
        marker.write_text("OpenFish Windows v1\n",encoding="ascii")
    return data

async def serve(args, sock, data):
    from .app import create_app
    import uvicorn
    if getattr(args, "desktop", False) and not (data / "openfish.sqlite").exists():
        from .local_agent import DEFAULT_TOOLS
        from .store import connect, initialize
        import json
        initialize(data)
        with connect(data) as db:
            db.execute("UPDATE settings SET v=? WHERE k='tools' AND v='[]'", (json.dumps(DEFAULT_TOOLS),))
    app = create_app(data, desktop_mode="windows" if getattr(args, "desktop", False) else "off")
    if getattr(args, "client", False):
        import re
        key = sys.stdin.buffer.readline(100).strip()
        if not re.fullmatch(rb"[a-f0-9]{64}", key):
            raise OSError("客户端连接无效")
        app.state.client_key = key
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, proxy_headers=False,
                                           workers=1, log_level="warning", use_colors=False))
    url = f"http://127.0.0.1:{args.port}"
    service = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if service.done():
                await service
                raise OSError("服务启动失败。")
            await asyncio.sleep(0.05)
        print(f"OpenFish 已启动  {url}\n数据目录  {data}", flush=True)
        print("无需账号或密码。用记事本打开 state\\chat.key 聊天，或 state\\admin.key 管理。")
        print("正常退出：回到本窗口按 Enter，或按 Ctrl+C。",flush=True)
        if not args.no_browser:
            try: webbrowser.open(url,new=2)
            except OSError: print("请在浏览器手动打开上面的网址。",flush=True)
        def stop_on_enter():
            try:
                if os.read(sys.stdin.fileno(), 1):
                    server.should_exit=True
            except (OSError,ValueError): pass
        threading.Thread(target=stop_on_enter,daemon=True).start()
        await service
    finally:
        server.should_exit=True
        if not service.done(): await service

def main():
    parser=argparse.ArgumentParser(description="OpenFish Windows portable")
    parser.add_argument("--port",type=int,default=8787)
    parser.add_argument("--no-browser",action="store_true")
    parser.add_argument("--desktop",action="store_true",help="enable local foreground desktop companion")
    parser.add_argument("--configured",action="store_true",help="explicitly use provider and channel environment variables")
    parser.add_argument("--client", action="store_true", help=argparse.SUPPRESS)
    args=parser.parse_args()
    if not 1<=args.port<=65535: parser.error("port must be 1–65535")
    if os.name!="nt": parser.error("Use the bundled Windows x64 runtime")
    if args.desktop:
        import ctypes
        if ctypes.windll.shell32.IsUserAnAdmin():
            print("提醒：OpenFish 正以管理员权限运行，桌面协作已开启。请核对目标窗口和草稿后再授权。", flush=True)
        if not ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            print("无法启用逐显示器 DPI 识别，桌面功能已关闭。",flush=True)
            args.desktop=False
    # The launcher owns host and state. Opt in to provider/channel environment separately.
    if not args.configured:
        for key in list(os.environ):
            if key.startswith("OPENFISH_"): del os.environ[key]
    try:
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            try: sock.bind(("127.0.0.1",args.port))
            except OSError:
                print(f"无法使用本地端口 {args.port}。请关闭已打开的 OpenFish，或运行 Start-OpenFish.cmd --port 8788。",file=sys.stderr)
                return 2
            sock.listen(32)
            sock.setblocking(False)
            data=state_directory(ROOT)
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(serve(args,sock,data))
    except KeyboardInterrupt: pass
    except (OSError,RuntimeError) as e:
        print(f"OpenFish 启动失败：{e}",file=sys.stderr)
        return 1
    print("OpenFish 已正常退出。",flush=True)
    return 0

if __name__=="__main__":
    raise SystemExit(main())

