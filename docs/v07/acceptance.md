# v0.7 验收与续跑

从 v0.6-desktop（5ec34e8）切出 collaboration-v07。模型后端 9c325e0，模型表单 ef98734，会话授权 c8add52，接管测试与 Windows 检查 7d4445a。发行标签 v0.7-session。源码中的 source.bundle 包含提交历史。

## Windows 文件、应用与屏幕工具（2026-12-13）

- Windows 完整回归 107 项，105 通过，另 2 项仅 Linux 跳过。覆盖跨目录路径、链接、拒绝覆盖、过期文件计划、回收与恢复、客户端专属权限、预览隔离、重复批准和取消。
- 在本机 OpenFish.exe 新对话发送「帮我打开计算器」。魔搭 DeepSeek V4.1 Flash 共两轮，computer_apps 记录成功，已看到 Windows 计算器窗口，无须额外确认。
- 隔离目录测试使用临时桌面和模拟的启动函数。五轮 DeepSeek 完成列目录、建文件夹、复制文本、请求启动应用并总结，核对了原文件和副本。一次早期测试在最后的模型回复时中断，现有客户端会显示已成功的文件及应用操作，避免重复执行。
- 屏幕分享使用合成的 900×500 双色测试图替代系统截图，核对预览、批准、视觉调用和聊天回答。模型回答左蓝右黄。未发送真实桌面。实际多显示器画面、用户添加的第三方应用、跨应用操作未完整实测。

## Windows Agent 客户端（2026-12-13）

- 在 Windows 上跑完 101 项，99 通过，2 项仅 Linux 跳过。包含模型锁定、普通写入与待核对变更、确认后续跑、重复请求、取消，以及客户端选窗后自动执行的状态机测试。
- 魔搭 DeepSeek-V4.1-Flash-1017 隔离实测完成三轮模型调用。搜索露营清单、更新计划、在真实 Win32 临时便签写入带有松果73和蓝色杯子的草稿、核对后生成回复。工具记录 memory_search、task_step、desktop_action、desktop_fill 都为 ok。内置便签直接写入没有调用截图工具。外部应用自动选区路径只做了模拟测试。
- 用户在 OpenFish.exe 直接发送写便签指令，确认无需点击、写入成功且收到回复。客户端记录 chat completed 共 2 轮，desktop completed 共 1 步，desktop_action 和 desktop_fill 都为 ok，两笔 ms_flash 请求已结算。
- 复验时在聊天中直接发「帮我把‘周末散步，带上蓝色水杯’写进临时便签」。无需额外操作，观察新便签和聊天回复。再发另一句，确认旧稿不被覆盖。切换模型验证功能标签和会话选择。外部应用用无隐私的空白框，按 Ctrl+Alt+F6 选定，检查不再需要二次确认。
- 原生客户端检查：DeepSeek、OpenRouter 和本机模拟均出现在模型下拉框，切换到未启用工具的配置时显示提示。参考 [Anthropic 的 computer-use 工具循环](https://github.com/anthropics/anthropic-quickstarts/blob/main/computer-use-demo/computer_use_demo/loop.py) 和 [OpenAI Agents SDK 运行说明](https://github.com/openai/openai-agents-python/blob/main/docs/running_agents.md) 的多轮及确认后续跑模式；继续使用内置任务执行器，没有新增运行时依赖。

## Windows 聊天客户端（2026-12-13）

- OpenFish.exe 启动本机服务，聊天、图片和桌面协作共用一个窗口。使用当前 Windows 用户加密保存的模型配置；便携包不含 state。
- 94 项测试：92 通过、2 项仅适用于 Linux 的测试跳过。包含文字与图片分会话存储、重开后历史及模型上下文隔离、鼠标选定与确认两次点击、一般键鼠操作不撤销授权、目标变化停止、非空框拒绝和手动停止。
- 真机联调通过：用户在聊天主窗口打开桌面工具、确认临时便签任务并核对写入。服务记录 completed，done=2，rounds=2，last=fill，两笔 ms_flash 调用 settled。复现并修复了空白便签截图缺少编辑框语义导致模型选择 stop 的问题；仍尊重模型主动停止。修订后桌面专题 24 项测试全部通过。第三方应用未完成同等实测。
- 旧版复验时点聊天框下的「桌面协作」，选临时便签后准备。聚焦空白编辑框，点击浮窗确认，允许移动指针。确认两步结果后手动清空草稿，下一次用停止按钮验证取消。

## 早期 Windows 修订版实测（2026-12-13）

- Windows 11 x64，便携 Python 3.13.17。92 项单元测试中 90 项通过、2 项 Linux 专用测试跳过。真实 CMD、中文路径、Chrome 工作台、备份恢复和重启持久化检查通过。三组浏览器用例用 Windows Python 入口启动，覆盖模拟协作、权限提醒、表单授权重置、模型管理和普通聊天。
- 管理员运行 Start-Desktop.cmd，控制台提示，桌面接口返回 windows 和 elevated=true，临时便签能等待授权，网页代为授权返回 403，停止与回车退出通过。
- 魔搭 `deepseek-ai/DeepSeek-V4.1-Flash-1017` 完成聊天、识图和两轮桌面工具调用。本次未带日期的 ID 返回 HTTP 400，服务提示没有可用提供方。临时测试密钥不随程序分发。
- 独立 Win32 测试草稿使用普通权限，原生适配器对选区截图，模型返回点击和填写坐标，实际写入并读回「周末散步 🌙」，拒绝重复写入非空框。测试程序固定了选点并设置输入基线，未代替用户执行完整的物理热键验收。第三方应用、双屏、缩放和锁屏需另验。
- 自检默认使用模拟模型。`Verify-Window.cmd --fill` 测试外部窗口填写：点入独立测试草稿空框，指针留在框内，依次按 Ctrl+Alt+F6、等浮窗核对完成、按 Ctrl+Alt+F8 后松开，核对文字后回控制台确认。Ctrl+Alt+F11 随时停止。直接双击仍执行观察测试。

## 原版已完成的本地验收

- Linux x86_64，Python 3.12，requirements.lock。保留原 72 项，新增 19 项，[91 项全部通过](tests.txt)。测试客户端存在依赖弃用提示。覆盖会话一次性授权、范围切换、人工输入、抢占停止、重绘时取消、迟到模型结果、单一目的地、共享预算、不重放、目录限流、地址固定、混合 DNS、重定向、密钥和路由约束。Win32 测试替换外部 DLL 与句柄。
- [Chromium 158.0.8127.0 和服务入口记录](browser.txt)。从 run.sh 启动，模拟窗口两步填写、上下三格滚动、点击后停止且文字未写入、任务查看、远程勾选重置。模型表单通过真正的本机 HTTP 测试服务，覆盖拉列表、失败手填、掩码保留、主备调整和移除、刷新、聊天发往指定模型以及 390px 页面。另跑原工作台和 Windows 服务控制器 POSIX 宿主检查，覆盖登录、角色、备份恢复和重启。没有调用生产或付费接口。
- [资源测量](load.json)。Linux 单逻辑 CPU 亲和性、1 GiB 地址空间限制、480×96 模拟窗口。120 次自动两步填写，960 次 HTTP 请求成功。含可停止间隔与轮询共 132.77 秒。每十次响应读取一次服务进程 smaps_rollup。初始 RSS 53.60 MiB，采样峰值 RSS 56.86 MiB、PSS 53.43 MiB。测量不含浏览器、GDI 和原生子进程，不能代表 Windows 或独立 1C1G 主机。

使用锁定依赖的 Python 环境。浏览器测试还需 Playwright 并将 OPENFISH_TEST_CHROMIUM 设为 Chromium 可执行文件的绝对路径。

```sh
python -m unittest discover -v
python -m tests.browser_desktop
python -m tests.browser_models
python -m tests.browser
python windows/smoke.py --host-check --browser
python -m tests.desktop_load --session
```

## Windows 10/11 x64 实机验证入口

1. 完整解压便携版，普通用户双击 Verify-OpenFish.cmd 检查基础服务。各自检使用隔离临时数据，不使用生产账号。
2. 双击 Verify-Desktop.cmd，按提示点击便签空框后按一次 Ctrl+Alt+F8，松开热键。确认自动点击并写入「周末散步 🌙」，在控制台输入 YES。
3. 双击 Verify-Window.cmd，选择脚本打开的独立本地草稿编辑框，按 Ctrl+Alt+F6 选定，等提示后 Ctrl+Alt+F8 授权一次模拟观察。确认空框没有被写入，回到控制台确认。
4. 用 Start-Desktop.cmd 另起本机模拟会话，在草稿填写时测试停止、手动移动、切换焦点、最小化和遮挡。重开会话前确认旧动作没有继续。测试不同 DPI 和负坐标副屏，跨屏区域应拒绝。只使用自有脱机测试窗口。另以临时模拟密钥保存模型并重启核对当前用户 DPAPI 的读取和掩码。

原版验收时无 Windows 交互式桌面。双击 CMD、真实窗口和热键、权限和锁屏、DPAPI、双屏及缩放、第三方应用实际行为均未实测。供应商目录按官方文档实现，未进行真实账号联调。未部署、未发布公开仓库。

