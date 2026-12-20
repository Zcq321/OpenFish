# Linux 云端版本交接说明

整理日期为 2026-12-17。本文记录从当前服务器源码同步回来的 OpenFish 0.8.0-dev 改动，供后续开发接手。本文不包含服务器地址、登录凭据、生产数据库或用户工作区内容。

## 本次同步范围

服务器源码相对本地基线有 9 个文件变化，已同步到本地项目并逐文件校验 SHA-256。同步前的基线可从项目父目录中的 OpenFish-0.8-continuity-source.zip 找回。

- openfish/active.py、openfish/archive.py：最多保留最近 8 张对话图片，并把图片随原始用户轮次放回后续上下文。归档删除时同步清除关联图片。
- openfish/linux_tools.py：支持按 1 起始的行号范围读取文本，加入抖音视频及公开评论读取工具，并改进 Shell、文件读取、编辑和搜索工具说明。抖音评论回复仍要求显式环境开关和登录 Cookie。
- openfish/core.py：识别用户消息里的抖音链接，在模型未调用读取工具时增加有限提示轮次。
- openfish/commands.py、openfish/qq_official.py：加入 /budget 命令，并针对预算耗尽返回更明确的提示。
- tests/test_context_window.py、tests/test_continuity.py、tests/test_linux_agent.py：增加预算命令、图片回看和按行读取的测试。

/budget 的金额单位是 micro-USD，1,000,000 代表 1 美元。/budget task 2500000 设置单任务额度，/budget day 20m 设置本地日额度，/budget month 100m 设置本地月额度。它们是 OpenFish 的本地拦截估值，不是服务商账单。日和月额度写在实例全局设置中，后续如增加多用户能力，应复核授权范围和配置隔离。

## 后续开发优先检查项

1. 验证旧数据库首次创建 turn_image 表、图片保留上限、归档删除以及连续多轮引用图片的行为。图片以 data URL 存入状态库，需关注数据库体积、备份体积和保留策略。
2. 验证 /budget 的数值边界、错误消息和调用者权限。特别确认普通用户不能更改不属于自己的实例级预算。
3. 验证抖音链接识别覆盖正常短链接和长链接，且普通文本不会误触发。检查下载、转写和图片说明的资源预算。任何评论回复功能都应继续保持显式启用。
4. 用目标部署的 Python、Bubblewrap 和依赖版本运行相应回归测试。本文只整理和同步源码，没有在本次交接中执行测试，也没有发起真实模型调用、QQ 消息或重启服务器。
5. 对照 docs/continuity.md、docs/continuity-migration.md、docs/linux-agent.md 和 README.md 更新行为文档。资源与验收数字以 docs/continuity-tests.md 的适用范围为准。

## 数据和部署边界

服务器的 SQLite 状态、会话、记忆、定时任务、日志、人格文档和工作区都属于运行数据。不要把它们复制进 GitHub 源码包，不要用本地源码包覆盖服务器状态，也不要重建或清空数据库来升级代码。工作区中可能有用户个人文件和媒体，同样不要发布。

服务器源码目录相对基线存在未提交改动。本次已将差异并入本地源码，没有创建 Git commit，也未重启或改动线上服务。快照反映服务器磁盘上的源码，不单独证明运行进程已加载其中每项变化。服务器连接方式、实际服务路径、备份路径及隔离其他项目的注意事项，保存在项目父目录中的私有文件 SERVER-HANDOFF.private.md，不要提交或转发该文件。


## 2026-12-19 工具核验与主动联系

- `progress.py` 和 `agent.js` 使用执行器事件提供逐行进度和近期任务回放。`POST /api/chat/live` 的最终文本从 `final.result.reply` 获取。客户端应处理 `stage`、`attempt`、`tool`、`verified`、`progress`、`ping`、`error` 和 `done`。不要依赖旧版草稿流。
- `evidence.py` 区分本轮工具回执、历史和模型说法。`engine.py` 按工具预算和上下文裁剪超长结果，保留结构与错误信息。`provider.py` 支持有上限的续写。未完成的调用不得执行。
- `outreach.py` 与 `jobs.py` 管理独立偏好、主动话题、收件箱、投递和重启处理。默认关闭。`life.used` 统一统计周期任务、回顾与主动判断。
- 详见[使用和配置](agent-companion.md)与[测试报告](agent-reliability-tests.md)。下方保留早期版本记录。

## 2026-12-17 本地开发记录

以下改动只存在于本地工作目录，服务器未做任何修改。

- 补齐服务器有而本地缺失的 `openfish/douyin.py`、`openfish/dysign.py`、`openfish/dyweb.py` 和 `tests/test_douyin.py`：逐文件核对 SHA-256 后按原始字节同步；其中 Linux 工具注册类测试在 Windows 按平台跳过。
- 当时新增了 `POST /api/chat/live` 和工具卡片。当前事件类型及呈现方式见上节。
- 当时加入了工具失败建议、有限重试、错误脱敏与调用 ID 处理。当前工具字节预算可在管理页面调整。
- 测试：新增 `tests/test_progress.py`（实时流、截断参数、连续失败停止、结果截断共 8 项）；`tests/test_example.py` 的断言从旧的笼统文案改为稳定前缀。全量 252 项通过、11 项平台跳过；另用无头 Edge 完成浏览器实测（登录、工具卡片、流式回复、历史渲染、390px 布局，脚本存于 `.build/`，属开发材料不发布）。