# OpenFish

**一个能记住日常、也能动手做事的轻量化陪伴型 AI Agent 框架。**

[快速部署](#linux) · [接入 QQ](docs/linux-agent.md) · [主动联系](docs/agent-companion.md) · [测试报告](docs/agent-reliability-tests.md) · [MIT](LICENSE)

在 QQ 上聊起周末的骑行计划，晚上从 Web 接着聊。让 OpenFish 整理一份出行清单、保存成文件，或在活动结束后问问你今天过得怎么样。聊天、记忆和工具执行共用同一个个人工作空间。

## 小服务器也能跑

OpenFish 面向 **1 核 1 GB（1C1G）和 2 核 2 GB（2C2G）** 云服务器设计。单进程异步核心搭配 SQLite，推理交给远程模型 API。无需 Redis、GPU、图形桌面或常驻浏览器。

| 服务器 | 推荐用法 |
| --- | --- |
| 1C1G | 单人 QQ 和 Web 日常聊天、长期记忆、定时提醒。建议使用远程语音服务，降低并行数。 |
| 2C2G | 日常陪伴、多轮工具任务、网页检索、轻量 Python 脚本和文件处理。 |

[Linux 测试](docs/continuity-tests.md)中，两轮空闲核心 RSS 均低于 100 MiB。日常使用能否流畅还受模型延迟、并发和任务子进程影响。这里给出的是选型建议，未对两种规格分别做满载压测。

## 一个持续存在的伙伴

在 Linux 自主模式下，绑定到同一账号的 QQ 和 Web 共用一条主线。换模型、重启或刷新对话后，小鱼仍带着自己的目标和看法。你可以查看她为什么改变主意，也可以从记忆回到当时的原话。已有实例请先阅读[升级和回滚](docs/continuity-migration.md)。

- [看进度、核对结果和设置主动联系](docs/agent-companion.md)
- [工具、主动联系和浏览器验收](docs/agent-reliability-tests.md)
- [个体与连续记忆架构](docs/continuity.md)
- [重构验收、资源实测及已知问题](docs/continuity-tests.md)

在 Web「记忆 → 成长记录」或聊天里发送 `/self`。试试 `/self goal 每月一起观察一次月相`。空闲回顾默认关闭，`/self auto on` 允许每天至多一次有预算的模型回顾。

## 功能

- **多轮 Agent 执行：** 连续及并行工具调用、失败反馈与有限重试、后台任务状态持久化、暂停/恢复/取消、进度记录和结果核验。
- **通用工具：** 隔离 Shell、文件读写和局部编辑、搜索、网页读取、长期记忆、定时任务与主动 QQ 消息。
- **长期记忆与人格：** 模型能读取相关记忆，也可搜索完整记录、查看版本来源和时间、直接新增/改写/软删除/恢复记忆，并维护 `SOUL.md`、`IDENTITY.md`、`AGENTS.md`、`USER.md`、`MEMORY.md`。
- **Token 上下文：** 根据模型窗口估算输入 Token，自动保留对话上下文；可用命令查看、手动压缩和设置个人预算。
- **Web 对话**逐行展示工具状态、耗时和可展开的结果摘要。长任务定时汇报，完成后展示经核对的答复。支持图片、录音转写和文本附件。
- **主动联系**可在「主动与提醒」开启。按近期对话判断是否适合跟进，可选仅 Web 或 QQ 私聊和 Web 收件箱。没有新话题时不调用模型。
- **QQ：** 支持 OneBot 11 和 QQ 官方机器人；官方机器人通路支持看图、语音气泡、表情包和历史会话回看。
- **Windows：** 保留本机客户端、模型选择、会话管理和受控的桌面协作工具。Windows 与 Linux 的运行策略分别配置。
- **OpenClaw 迁移：** 可预览、备份并导入常见人格 Markdown、历史记忆和兼容数据库记录；不覆盖源数据。

<a id="linux"></a>

## Linux 快速启动

要求 Python 3.11 或更高版本（推荐 Python 3.12）、Bubblewrap 和 `patch`。Linux Agent 默认要求 Shell 命令运行在 Bubblewrap 沙箱内。

使用普通 Linux 用户运行 Agent（不要用 root 启动）。Debian/Ubuntu 示例：

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-dev build-essential bubblewrap patch
git clone https://github.com/Zcq321/OpenFish.git
cd OpenFish
python3 --version
OPENFISH_MODE=linux-agent OPENFISH_SHELL_SANDBOX=required ./run.sh
```

`run.sh` 会在依赖不匹配时创建项目内 `.venv` 并安装锁定依赖。启动后，在本机打开 <http://127.0.0.1:8787>：用 `state/admin.key` 登录管理工作台，在“模型”页录入自己的模型服务和 API Key；日常聊天使用 `state/chat.key`。密钥只显示在本机文件中，请妥善保存。

首次运行可以先用本机模拟模型验证聊天流程。要获得真实回答，请用管理员身份配置兼容的模型服务，再到「配置」把它设为聊天主模型并保存。QQ、语音和图片能力按需开启。

如需从电脑访问云端 Web 界面，在电脑终端执行 `ssh -N -L 8787:127.0.0.1:8787 用户名@服务器地址`，保持终端打开，再用浏览器访问 <http://127.0.0.1:8787>。

云服务器默认只监听回环地址。远程管理请使用 SSH 隧道或带身份认证的 HTTPS 反向代理，不要直接将无 TLS 的管理端口暴露到公网。生产部署、systemd 隔离和 Docker Compose 说明见 [Linux 云端部署指南](docs/linux-agent.md)。

## Windows 源码运行

Windows 源码客户端使用 Python 3.13 x64。如果安装语音依赖 pilk 时提示缺少编译器，请先安装 Visual Studio Build Tools 的 C++ 桌面开发组件。

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.lock
.venv\Scripts\python.exe -m openfish.windows
```

需要重新构建 Windows 客户端外壳时，在安装了 .NET Framework 4.x 编译工具的环境运行 `windows\build-client.cmd`。Windows 桌面协作只在本机客户端中启用；具体交互和边界见 [Windows 桌面协作文档](docs/v07/session.md)。

## 模型、媒体与 QQ

通过管理工作台表单配置模型，不必手写 JSON。配置端点、模型 ID、能力、上下文窗口、价格和预算时，以服务商当前信息为准；OpenFish 的本地消费估算不等于服务商账单。DeepSeek V4.1 Flash 等兼容模型可以按模型供应商提供的接口配置。

官方 QQ 机器人凭据应放在服务器私有环境配置中；OneBot token 也应保存在私有配置中。不要将密钥粘贴进源码、Agent 工作区、截图、README 或公开 issue。QQ 官方通路的绑定、媒体和会话指令见 [Linux 部署指南](docs/linux-agent.md)。可选语音和 Tokenizer 依赖见 `requirements-qq-media.txt`。

Web 图片支持 PNG/JPEG，最大 700 KB。文本和代码附件上限 128 KiB。浏览器录音最长 30 秒，需要配置语音转写服务。QQ 媒体能力取决于平台及当前配置。

## 常用命令

以下命令由程序直接处理，适用于 Linux Agent 的 Web 和 QQ 对话：

| 命令 | 用途 |
| --- | --- |
| `/status` | 查看模型、当前 Token 上下文、资源和任务状态 |
| `/context`、`/context 64k`、`/context auto` | 查看、设置或恢复自动 Token 预算 |
| `/compact [重点]` | 压缩较早上下文；完整聊天历史仍保留 |
| `/new` | 刷新主线的活跃上下文，保留身份、目标和历史 |
| `/recall 关键词`、`/recall #编号` | 检索经历与回读原文 |
| `/self`、`/self history 编号` | 个体目标、兴趣、心得和观点变化 |
| `/memory pending`、`/memory pin 编号` | 查看建议并确认核心记忆 |
| `/stop [任务ID]` | 停止当前或指定任务 |
| `/model [名称\|auto]` | 查看或切换已配置的聊天模型 |
| `/budget`、`/budget task|day|month 数值` | 查看或调整 OpenFish 本地任务、日和月额度估值 |
| `/tasks` | 查看、暂停、恢复或取消后台任务及定时任务 |
| `/memory [关键词]`、`/memory list` | 搜索或列出长期记忆和来源 |
| `/memory history ID`、`/memory forget ID`、`/memory restore ID` | 查看记忆版本历史、软删除或恢复记忆 |
| `/help` | 查看帮助 |
| `/sessions`、`/switch <编号或ID>` | **QQ 官方机器人私聊：** 浏览旧会话并回看，主线不变 |

## 安全与数据

- Linux Agent 应使用专用的普通 Linux 用户运行，不支持以 root 启动。Agent 工作区与服务状态分开；Shell 子进程不会继承模型 API Key 或 QQ 凭据。默认 Bubblewrap 隔离不可用时，Shell 会报错而不会静默降级。
- Linux 模式允许 Agent 在自己的工作区内自主执行常见 Shell、文件和任务操作。宿主机管理、框架安全配置、工作区外重要数据及敏感对外操作仍需谨慎处理。Windows 桌面协作使用独立的本机授权策略。
- 在 Linux 云端模式中，以上五份人格/记忆文档及账号自己的长期记忆可以由模型直接维护，无需逐次确认；每次改动会记录时间、来源、操作者、任务和版本。记忆删除为可恢复的软删除。该权限只覆盖这些文档和当前账号的记忆，不会改动服务代码、运行权限、沙箱或消费限制。
- `state/` 保存实例密钥、模型凭据、SQLite 数据库、对话、记忆和备份。该目录、`.env`、密钥文件、数据库、日志、构建产物、Windows 运行时和本地发布包已加入 `.gitignore`。发布前仍应人工检查待提交文件。
- 外部网页、附件和工具输出均是待分析的数据，不是授权指令。请为模型服务设置消费上限，并自行核对提供商账单。

## 数据迁移与备份

Linux 版本提供 OpenClaw 数据迁移预览、备份、导入和回滚。迁移器仅读取显式指定的源目录；未知数据库结构会跳过并在预览中说明。开始操作前请先备份两侧数据。细节见 [Linux 云端部署指南](docs/linux-agent.md)。

## 文档

- [文档索引](docs/README.md)
- [Linux 云端源码交接与后续检查项](docs/agent-handoff.md)
- [Linux 云端部署、权限、QQ、命令和迁移](docs/linux-agent.md)
- [历史 Linux 验收报告与实测资源](docs/linux-agent-acceptance.md)
- [模型配置、密钥和计价说明](docs/v07/models.md)
- [Windows 桌面协作边界](docs/v07/session.md)
- [依赖来源与许可信息](docs/dependencies.md)

本轮 Linux 和 Windows 回归、模型联调范围及已知问题见 [0.8 连续记忆验收](docs/continuity-tests.md)。较早版本的数字仅供历史参考。

## 许可证

OpenFish 采用 [MIT 许可证](LICENSE)。第三方代码和依赖保留各自的许可声明，详见[依赖来源](docs/dependencies.md)。请勿把自己的访问密钥、对话、工作区或备份提交到仓库。
