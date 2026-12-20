# v0.6 复验记录

基线 v0.5-desktop（acd5be1）。本机分支 desktop-v06。选窗实现 99d0b2c，交接回归和独立自检 4c9f26d，敏感焦点与浏览器验收 e7fd56a。依赖锁未改动。

## 已运行

- Linux x86_64、Python 3.12，锁定依赖。原 55 项和新增 17 项共 72 项通过。[完整输出](tests.txt) 包含测试客户端依赖弃用警告。覆盖旧图、过期、焦点、遮挡、负坐标、DPI、密码、跨进程、暂停竞争、迟到模型回复、取消、防重放、预算、断线和持久化边界。Windows 适配器用合成句柄和替代 DLL 验证，未调用真实 Windows API。
- [Chromium 158.0.8127.0 和宿主记录](browser.txt)。从 run.sh 登录、模拟桌面会话、暂停、点击、Unicode 填入、上下滚动、拒绝、Esc、任务查看及原 Web 回归通过。仅针对表单的附加用例模拟 Windows 能力回复，验证远程勾选和切换模型后的撤销。离线 HTML 页由 Playwright 验证填写和滚动。Windows 服务启动逻辑通过 POSIX 宿主检查，包括中文路径、首次提示、备份恢复、退出、重启。该检查不执行 CMD 或 Windows 二进制。
- [短时压力记录](desktop-load.json)。Linux 单逻辑 CPU 亲和性、1 GiB 地址空间限制，480×96 模拟窗口连续执行 120 项任务，1080 个 HTTP 请求成功，4.33 秒。每 10 次响应读取服务进程 smaps_rollup。初次 RSS 53.09 MiB，采样峰值 RSS 56.28 MiB、PSS 52.85 MiB。不含浏览器、原生子进程、GDI 或真实模型，不代表 Windows 或独立 1C1G 主机结果。

在 Linux 以 requirements.lock 的环境运行。浏览器测试还需安装 Playwright，并将 OPENFISH_TEST_CHROMIUM 设为 Chromium 可执行文件的绝对路径。

```sh
python -m unittest discover -v
python -m tests.desktop_load
python -m tests.browser_desktop
python -m tests.browser
python windows/smoke.py --host-check --browser
```

## Windows 10/11 x64 待实机复验

1. 全部解压到本地可写的空目录，以普通用户双击 **Verify-Window.cmd**。它在临时目录复制源码及运行时，启动专用入口、随机回环端口和另一个进程内的可见 Win32 草稿框。只使用本机模型。点击空框使其获焦，将指针留在框内。每次都按住 Ctrl+Alt，依次 F6、F8、F9，然后再 F6、F8、F9。逐次等待提示。看到“周末散步 🌙”后等一秒，按控制台提示手动关闭测试窗，脚本检查实际文本。脚本未显示 PASS 就不能计为通过。
2. 双击 **Verify-Desktop.cmd** 验证旧便签，**Verify-OpenFish.cmd** 验证基础服务。另开 **Start-Desktop.cmd** 按 [操作指南](desktop.md) 试验本地草稿。浏览器只打开 windows/Local-Workspace.html，无脚本、无表单提交。Electron 仅用自行控制的离线样例，Office 仅用未登录、关闭自动保存的本地空白草稿。分别记录识别到的控件、拒绝原因、实际变化。缺少合适控件时记为不支持。
3. 在待批准时按 Ctrl+Alt+F10，手改草稿，确认旧 F9 无效。回到原窗口重新选取、截图、授权。换到另一窗口、移动鼠标、遮挡、调整大小、最小化或锁屏时应暂停或终止。测试 F7 和 F11 后原动作不得重放。使用 100%、150%、200% 缩放及副屏在左的布局重复。跨屏控件应交还。不要在真实账号、敏感页面或具有不可逆效果的界面做检查。

本轮环境无 Windows 桌面。双击启动、热键冲突、原生 UIA 兼容性、窗口图像内容、锁屏、双屏和 DPI 转换、真实 Windows 应用效果、远程模型视觉质量均未实测。未联系生产服务或使用付费模型。
