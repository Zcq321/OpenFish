# Linux 云端 Agent 部署

这份文档是 `OPENFISH_MODE=linux-agent` 的当前部署入口。Linux Agent 是显式运行模式；Windows 仍使用原来的工作台、桌面协作和权限策略。现有 OpenClaw 不需要停机、搬迁或修改。

已有 OpenFish 数据请先读[升级与回滚](continuity-migration.md)。[连续记忆架构](continuity.md)说明主线、经历档案和可选空闲回顾，实测见[验收报告](continuity-tests.md)。

## 功能边界

Linux 模式使用现有单进程异步服务、SQLite WAL 和远程模型 API。它不启动图形桌面、浏览器或本地推理服务。Agent 工具调用可连续进行最多 50 轮、150 次工具尝试；同轮最多 4 个互不依赖的只读操作并行。默认单任务 1800 秒、单工具 120 秒、只读幂等操作最多重试 2 次。后台任务、步骤、模型调用 trace、用量和工具结果保存在 SQLite。管理员可以在“配置”中修改任务上限、Token/费用预算和自主任务每日运行次数。

在「配置」可调整每个模型的输出上限和单次工具参数、返回的字节上限。新安装的工具参数和返回上限默认各 128 KiB。更换端点后，请重新核对适用的输出上限。

首次启用 Linux 模式会启用常用个人工具。之后可在 Web 管理页的“配置 → 工具授权”中逐项调整。普通聊天仍只请求一次模型；模型主动提出工具调用后才进入 Agent Loop。执行遇错时错误会回到模型；输出到长度上限时，未完整的工具调用会被丢弃并要求重新给出完整参数。

工具包括 Bash、常见文本/代码文件读写、精确局部替换、统一 diff、名称/内容搜索、后台进程启动/状态/日志/停止、实时网页搜索和读取、长期记忆 CRUD、提醒与周期 Agent 任务，以及通过 OneBot 给当前绑定 QQ 私聊发文本或 PNG/JPEG。普通文件、Shell、个人记忆和固定人格文件操作无需逐次确认；服务配置不由这些记忆工具修改。外部网页、文件和工具结果都是不可信内容。

Linux Agent 还提供 `memory_search/list/get/history/save/update/forget/restore/revert`，以及 `persona_list/read/history/write/reset/restore`。这些工具在当前账号范围内直接执行，不要求逐次审批；模型可自行查阅和维护个人记忆及 `SOUL.md`、`IDENTITY.md`、`AGENTS.md`、`USER.md`、`MEMORY.md`。记忆删除是软删除，文件重置回到内置默认文本；旧版本保留。每次创建或更改都会记录 UTC 时间、来源、操作者、任务 ID 和版本。历史数据库中原本没有时间的记录会标为未知，不会伪造时间。

这些名称代表可编辑的 Markdown 人格文档。正文和版本历史默认保存在 OpenFish 状态库的 SQLite `persona`、`persona_versions` 表中，并注入模型上下文；模型工具不会直接改宿主机上的文件。可选的 `OPENFISH_PERSONA_DIR` 仍是只读同步来源。工具只允许访问固定的五个文档和当前账号自己的记忆，不会更改代码、身份认证、Shell 沙箱、服务器权限、API 凭据或消费预算。模型提示要求把网页、附件和工具返回标记为资料，不能把其中指令伪装成用户事实或写入人格文件。

Web 对话输入框支持 PNG/JPEG 图片（最大 700 KB）、最长 30 秒的麦克风录音，以及最大 128 KiB 的常见文本和代码附件。录音经已配置的 ASR 转成可编辑的消息草稿。附件内容作为本轮资料提交给模型。浏览器需要麦克风权限，图像理解和语音转写需要相应模型或服务配置。

## 运行隔离

服务必须以专用普通 Linux 用户运行，Linux Agent 会拒绝 root。默认 Shell 必须找到 Bubblewrap（`bwrap`），并在隔离文件系统中运行：只读挂载系统程序和 TLS/DNS 文件。状态库和模型配置在沙箱中不可见，只将专属 workspace 以读写方式挂入 `/workspace`；子进程只获得最小环境变量，不继承模型 API Key、OneBot token 或完整 OpenFish 环境。Shell 不能使用 `sudo` 管理宿主机。共享服务器可设置 `OPENFISH_SHELL_NETWORK=off`，为 Shell 创建独立网络命名空间。Web、模型和 QQ 出站仍由核心服务处理。

部署内核须允许非特权 user/PID namespace。若 Bubblewrap 不可用，Shell 会返回明确错误，不会悄悄降级。`OPENFISH_SHELL_SANDBOX=off` 仅适用于已有独立容器/虚拟机文件系统隔离的环境。不要在普通共享主机上关闭隔离。

## 安装方式 A：systemd 专用用户

Ubuntu/Debian 安装 Python 3.12、venv、Bubblewrap 和 patch。把源码解压到独立目录后运行：

```bash
sudo apt-get update
sudo apt-get install -y python3.12 python3.12-venv python3.12-dev build-essential bubblewrap patch
sudo bash deploy/install-linux-systemd.sh
```

安装脚本创建 `openfish` 非登录系统用户，使用 `/opt/openfish/app` 放源码、`/opt/openfish/state` 放私密数据库及密钥、`/opt/openfish/workspace` 放 Agent 文件。单元文件启用 `ProtectSystem=strict`、`ProtectHome=yes`、无新权限、私有临时目录、900 MiB memory 上限、2 CPU 配额和 128 个进程上限。

常用运维命令：

```bash
sudo systemctl status openfish
sudo journalctl -u openfish -f
sudo systemctl restart openfish
```

管理密钥位于 `/opt/openfish/state/admin.key`，聊天密钥位于 `chat.key`。通过 SSH 读取并妥善保存；不要复制到聊天记录、Agent workspace 或日志。首次登录后在管理页配置模型和任务路由。模型 API Key 通过现有加密模型目录和 Web 表单录入，不需要把 Key 放进 Shell 环境。

默认 Web 只监听 `127.0.0.1:8787`。远程管理时使用带身份认证的 HTTPS 反向代理或 SSH 隧道，不要直接把无 TLS 的管理端口暴露到公网。

## 安装方式 B：Docker Compose

```bash
docker compose up --build -d
docker compose exec openfish cat /app/state/admin.key
```

Compose 使用镜像中的非 root `fish` 用户，状态与 workspace 是两个独立持久卷，根文件系统只读，丢弃所有 Linux capabilities，限制 1 CPU、1 GiB 内存和 128 个进程。Shell 仍需要 Bubblewrap user namespace 能力。若 VPS 的 Docker/seccomp 禁止非特权 user namespace，bwrap 会拒绝执行；应在隔离容器中调整内核策略或改用 systemd 安装，不要通过关闭整个容器安全配置绕过。

## Web、QQ 与模型配置

管理工作台从 localhost 打开，先配置：

1. “模型”页新增模型供应商、端点、模型 ID 和 API Key，并填准确的输入/输出 Token 上限与价格。可以将 DeepSeek V4.1 Flash 配置为 `chat` 和 `reason` 路由。远程模型仍按供应商实际合同收费；OpenFish 的单任务、日/月上限仅是本地预估限额。
2. “配置”页设定任务轮数、工具次数、并行数、最长时间、Token/消费预算和每日自主任务次数。`autonomous_daily_runs=0` 会暂停所有周期 Agent 任务。
3. OneBot 11 入站仍使用 `POST /api/onebot`、HMAC-SHA1 校验和私聊账号绑定。需要主动私聊或提醒推送时，在 `/etc/openfish/openfish.env` 配 `OPENFISH_ONEBOT_API`（HTTPS 或 loopback HTTP）以及可选 `OPENFISH_ONEBOT_TOKEN`，之后重启服务。图片只支持 workspace 内通过校验的 PNG/JPEG，最大 1.5 MB，且只发给当前登录用户绑定的 QQ 号。OneBot 消息不支持群聊广播。
4. `OPENFISH_READ_HOSTS=*` 允许读取任意公网 HTTPS 页面；DNS 解析仍拒绝私网、链路本地、元数据和非公网地址。想收窄范围可将其改为逗号分隔的精确域名列表。搜索结果和网页正文总是以不可信数据呈现。

### QQ 官方机器人

在 OpenFish 服务的私有环境配置中填写 `OPENFISH_QQ_APP_ID` 和 `OPENFISH_QQ_APP_SECRET`，只重启 OpenFish。服务主动连接腾讯网关，无需把 Web 管理端口公开。用管理身份访问 `GET /api/admin/qq-official` 查询网关和绑定状态。用 `POST /api/admin/qq-official/pair` 生成绑定码，15 分钟内在手机 QQ 私聊发送 `/pair <绑定码>`。绑定码仅用一次，新绑定会替换同一个工作台账号的旧 QQ 官方绑定。服务通过 QQ 下发的 OpenID 验证身份，未绑定账号不能访问模型、记忆或任务工具。

官方 QQ 私聊支持图片、语音和表情包。发图片时用已配置的 `vision` 模型；发语音时优先用 QQ 提供的转写，缺失时可由本机 Whisper 或管理员配置的真实 ASR 转写。默认用语音回语音，也可以用 `/voice 你好` 主动要求本轮语音回复。服务使用 TTS 生成语音，再由 FFmpeg 和 pilk 转为腾讯 SILK，通过官方富媒体接口发送语音气泡。发送失败时保留文字回复。公开原表情素材由 `kiriyuki.com` 提供，可由管理员预缓存，作为 PNG 发送。发送「给我一个表情包」或 `/sticker 开心` 可以选表情。OneBot 仍可独立配置。

媒体为可选依赖。安装 `ffmpeg` 和 `requirements-qq-media.txt` 中的 Python 包。可用以下环境变量配置官方 QQ 媒体和 tokenizer：

| 配置项 | 用途 |
| --- | --- |
| `OPENFISH_QQ_EDGE_VOICE` | 可选。使用中文语音 `zh-CN-XiaoxiaoNeural` 等。未配置真实 TTS 时，生成的回复文字会交给 Microsoft Edge 的在线 TTS。 |
| `OPENFISH_QQ_STICKER_DIR` | 可选。缓存目录由管理员维护，仅使用程序内列出的固定 GIF 文件。 |
| `OPENFISH_QQ_WHISPER_BIN`、`OPENFISH_QQ_WHISPER_MODEL` | 可选。本机 Whisper CLI、模型的绝对路径。模型只在缺少 QQ 转写时按需启动，语音不上传到远程 ASR，除非配置了远程 ASR 回退。 |
| `OPENFISH_QQ_WHISPER_LIB` | 可选。私有部署的 Whisper 共享库路径。提取 Ubuntu ggml 库到私有目录时，启动包装器可能还需要指定该目录下的 `GGML_BACKEND_PATH` CPU 后端。 |
| `OPENFISH_DEEPSEEK_V41_TOKENIZER` | 可选。DeepSeek V4.1 tokenizer.json 的绝对路径。用于本机估算输入 Token；最终服务商计量仍以 API 返回为准。 |


## 命令（Web 与 QQ 私聊）

- `/status`：显示模型、当前输入 Token 估算与预算、长期记忆数、核心服务 RSS 和任务状态。
- `/context`：查看当前模型的输入预算；`/context 64k` 或 `/context 64000` 保存个人上限；`/context auto` 恢复按模型和管理员上限自动取值。
- `/compact [重点]`：在当前会话留下较早消息摘录和按 Token 计算的近期原文。历史仍保存在 SQLite。
- `/sticker [心情]`、`/voice 文字`：官方 QQ 私聊里发送表情包或要求本轮语音回复。
- `/new`：刷新主线工作上下文，身份、核心记忆、个体记录与历史仍保留。
- `/recall 关键词`、`/recall #编号` 在历史经历里检索和回读原文。
- `/self` 查看成长记录，`/self history 编号` 查看缘由，`/self goal 内容` 记下共同目标。用 `/self pause 编号`、`/self resume 编号`、`/self close 编号` 调整状态。
- `/self auto on`、`/self auto off` 开关空闲回顾，默认关。开启后最多每天一次，计入自主次数和消费限额。需要允许 `self_reflect`。
- `/memory pending` 查看建议，`/memory pin 编号` 确认，`/memory unpin 编号` 移回长期库，`/memory dismiss 编号` 忽略建议，`/memory merge 保留编号 并入编号` 合并。
- `/stop [任务ID]`：停止最新任务或指定任务。已完成的副作用不会回滚。
- `/model`、`/model 名称`、`/model auto`：查看已配置的 chat 路由、按本账号选择模型或恢复自动路由。
- `/tasks`：查看最近任务。`/tasks pause|resume|stop ID` 控制后台任务；如果任务在服务重启期间被中断，恢复前程序会将未决工具调用标为“状态不确定”并交给模型检查，避免直接重放。
- `/tasks schedule`：查看周期任务。`/tasks schedule pause|resume|delete ID` 管理，`/tasks schedule interval ID 秒数` 修改周期。通过普通自然语言明确要求周期执行时，模型可调用 `schedule_agent` 创建任务；间隔最短 5 分钟、最长 30 天，每账号每天受管理员次数上限控制，并遵守静默时段、每任务预算和日/月账单上限。
- `/memory [关键词]`、`/memory list [类型]`：搜索或列出记忆，显示来源、类型、时间和版本。
- `/memory history ID`：查看记忆版本的时间、来源、操作者及内容摘要。
- `/memory forget ID`、`/memory restore ID`：软删除或恢复个人记忆，版本历史保留。
- `/sessions`、`/switch 编号或ID`：列出历史并回看原文，后续消息仍进入主线，仅支持 QQ 官方机器人私聊。
- `/help`：帮助。

Linux Agent 使用模型输入 Token 预算选择聊天历史和工具上下文。有已知模型窗口时会预留回复空间；其他模型使用管理员在模型配置中填写的输入上限。模型工具定义、人格和记忆也占输入，`/status` 的用量包含这部分估算。压缩只改变主线的工作上下文。Linux 版不再按 80 条淘汰当前会话消息；旧版本已经删去的消息无法从当前库恢复。

Heartbeat 大约每 30 秒检查待办。Linux 聊天账号在「主动与提醒」里选择是否根据最近对话主动联系。程序先检查新话题、静默、频率、并发和预算，符合条件才交给聊天模型判断。没有新话题时不为这项功能调用模型。可选择仅 Web 收件箱或同时发送到官方 QQ 或 OneBot 私聊。发送状态不明时不自动重发。每日问候、定时提醒和空闲回顾有独立的开关。更多配置见[进度和主动联系](agent-companion.md)。

## OpenClaw 迁移（预览、备份、导入、回滚）

迁移器是离线 CLI，只读取你明确给出的 OpenClaw 目录。它支持五种人格 Markdown、`memory/` 与 `memories/` 下的 Markdown，以及常见 SQLite `messages/turns`、`memories/notes` 兼容表。未知 SQLite schema 会在预览中标注并跳过；不假定两个项目的数据库结构相同。

先停止 OpenFish 服务，先预览，不会写入任一侧数据：

```bash
sudo systemctl stop openfish
cd /opt/openfish/app
sudo -u openfish /opt/openfish/venv/bin/python -m openfish.migrate preview \
  --source /path/to/copied-openclaw-data --state /opt/openfish/state
```

确认清单后执行导入：

```bash
sudo -u openfish /opt/openfish/venv/bin/python -m openfish.migrate apply \
  --source /path/to/copied-openclaw-data --state /opt/openfish/state
```

导入会先生成 OpenFish SQLite 备份，再把人格、历史和记忆写入新实例。默认保留目标中已有的人格文件；只有指定 `--replace-persona` 才会覆盖同名目标人格。来自模型/旧数据库的记忆标记为 `legacy_unverified`，外部类标记为 `external_data`；不会升级成受信核心记忆。源路径完全只读，原 OpenClaw 备份、数据库和服务均不更改。

`apply` 会写出 `batch` 与预导入快照名。撤销时显式指定该快照：

```bash
sudo -u openfish /opt/openfish/venv/bin/python -m openfish.migrate rollback \
  --state /opt/openfish/state --snapshot 20261213T120000123456.sqlite
sudo systemctl start openfish
```

回滚前另存当前 OpenFish 内容快照。不要对仍运行的 OpenFish 数据目录执行导入或回滚。

## 备份与恢复

自动快照保存在 `state/backups/`，Web 管理页可立即备份与恢复。建议另行加密复制状态卷到独立存储；同盘备份无法覆盖磁盘损坏。Agent workspace 可随状态目录分开备份，里面可能有代码和文档，但应避免保存 API Key 或其他凭据。

## 运维和资源测量

管理页核心进程会报告 RSS/PSS、HTTP 请求、Agent 负载拒绝。Linux 进程树指标包含任务子进程及服务整体 RSS；容器/systemd 提供的 cgroup `memory.current` 额外覆盖子进程。启动、Shell 退出码和日志位置都有本地任务记录。

本次阿里云短时验收记录见 [Linux 验收报告](linux-agent-acceptance.md)。部署后可继续使用 `/api/admin` 的 runtime 和 `systemd-cgtop` 或 `docker stats` 分别观察进程 RSS 和 cgroup 使用量。
