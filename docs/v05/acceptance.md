# v0.5 验收记录

本版基于 v0.4-agent，独立分支 desktop-v05。使用锁定依赖的 Linux x86_64 Python 3.12 环境，既有 41 项测试原样保留，另加 14 项，共 55 项全部通过。[测试输出](tests.txt)

- 有界模拟窗口验证了前台、窗口身份、坐标、尺寸、DPI、失焦、锁屏、像素变化、过期、中文及表情、非法字段、重复批准、暂停、拒绝、紧急中止、任务取消、轮数上限、共享预算和断线。
- HTTP 模拟传输层检查每次图片只交给指定模型，断线没有候补调用，未同意时没有发送请求，填写原文不会作为模型请求参数。检查 SQLite 转储中没有测试原文、截图或一次性密钥。测试用模拟的原生设备验证 Web 不能代替键盘批准。
- Chromium 158.0.8127.0 从 run.sh 启动的页面完成登录、暂停、点击、填写、拒绝、Esc 取消和任务查看。旧版 Web 全流程与 Windows 服务控制器的 Linux 宿主检查一起通过。[浏览器与宿主记录](browser.txt)
- 单逻辑 CPU 亲和性及 1 GiB 地址空间限制下，模拟 480×96 编辑区连续 120 项点击与填写任务，1080 个本地 HTTP 请求成功。服务初次 RSS 53.94 MiB，采样峰值 RSS 56.47 MiB、PSS 53.03 MiB。每 10 次响应采样一次，测量不包含浏览器、Windows GDI 或真实模型。该结果仅代表此短时模拟负载。[原始数据](desktop-load.json)

## 复验

在 Linux 源码目录，使用 requirements.lock 的环境执行以下命令。浏览器用例额外需要 Playwright 和 OPENFISH_TEST_CHROMIUM 指定的 Chromium 可执行文件。

```sh
python -m unittest discover -v
python -m tests.desktop_load
python -m tests.browser_desktop
python -m tests.browser
python windows/smoke.py --host-check --browser
```

## Windows 原生复验与限制

解压便携 ZIP 后双击 Verify-Desktop.cmd。该脚本在带中文和空格的临时目录复制运行时与源码，通过 Start-Desktop.cmd 和临时端口启动本机模拟服务。按窗口提示用 Ctrl+Alt 加 F8、F9、F8、F9 逐步确认，检查自带便签出现预定文字后再回到命令窗口输入 YES。过程中可以按 Ctrl+Alt+F11 退出。Verify-OpenFish.cmd 单独验证基础服务。

本次环境没有可用的 Windows 内核。原生 Win32 状态条、控件截图、热键、真实键鼠焦点切换、DPI、锁屏、经典记事本兼容性和 Windows 双击入口都待真机验证。未使用真实付费模型或生产渠道，未执行线上部署。Windows 构建沿用已锁定的 CPython 3.13.17 嵌入式归档和 26 个 wheel，逐项按 SHA-256 校验，无新增运行时依赖。实际视觉理解质量取决于接入模型。
