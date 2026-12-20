# 从 OpenFish 0.7 升级到 0.8

适用于已有 OpenFish SQLite 状态目录。OpenClaw 导入是另一条流程，见 [Linux 部署](linux-agent.md)。下列操作只在决定升级的实例执行。测试环境用虚构数据，不要让两份进程同时读取真实 QQ 或模型凭据。

## 先备份

1. 核实服务实际的 `OPENFISH_STATE`。目录中应有 `openfish.sqlite`。停止旧版及定时拉起程序，禁止并发写入。给旧程序和配置留一份可回退副本。
2. 以原服务账号、私有权限完整复制状态目录、模型配置、密钥、外部人格目录以及工作区。保留 WAL 和 SHM 文件。快照和导出文件都要按私人数据保护，不能放到 Agent 可读的工作区或公开仓库。
3. 为原库、SQLite 快照和全文索引预留磁盘。自动快照保存在状态目录下的 `continuity-snapshots`，独立于日常备份。请自行核对保留期和可用空间。
4. 解压新版源码，在独立目录准备好依赖，先用数据副本演练。下列命令从新版源码根目录执行，Python 为已配置项目依赖的虚拟环境解释器。将变量换成自己的状态目录。

```bash
export OPENFISH_MODE=linux-agent
STATE=/path/to/private/state
python -m openfish.continuity_migrate "$STATE"
```

不带参数只读预览，报告待升级状态及主要表行数。路径应指向状态目录，不能直接写数据库文件名。

## 执行和检查

```bash
python -m openfish.continuity_migrate "$STATE" --apply
python -m openfish.continuity_migrate "$STATE"
```

已有旧库首次初始化也会触发升级。先用 SQLite backup API 生成并校验 `before-*.sqlite`，再补表和索引。升级脚本会获取实例锁。若异常退出，保留最早的一份干净快照，在副本上排查后再继续。第二次正常运行不会再次导入同一批历史。

- 旧 `turns` 仍按原编号、角色和线程保存。新增 `experience` 行引用它们。能读取的旧时间和来源会保留，缺失的时间显示未知。不会拿导入时间冒充聊天时间。
- 主线沿用 `main`。旧聊天保留原 thread，可在历史经历按 thread 查阅。不会把多段旧聊天强拼成一条活跃上下文。曾经被旧版删除的数据无法重建。
- 旧任务、旧尝试、提醒和旧回复保留各自来源。旧执行轨迹不会自动升级为已核验产物。保留原始人格及版本、绑定和所有者隔离。
- 为默认账号建立长期身份编号。升级不会调用模型重写人格。外部只读同步源 `OPENFISH_PERSONA_DIR` 若已设置，仍应核对其内容，避免下次启动的同步覆盖库内维护的文档。
- 第一次 Linux 工具初始化按原记忆权限补充历史读取和个人回顾工具。检查管理台工具权限、模型额度及时区。空闲自主回顾需要另行选择开启。
- 用新程序启动后验证 `/status`、`/recall`、`/memory list` 与 `/self`。在相同账号上检查 QQ 与 Web 主线编号，切换模型后再读一次。生产环境请确认旧版已停止，避免重复接收消息。

## 整库回滚

停止新服务。先保存升级后的写入，再从本实例 `continuity-snapshots` 中选择最早的升级前文件名。参数不带路径。

```bash
python -m openfish.continuity_migrate "$STATE" --rollback before-实际数字.sqlite
```

工具先核验快照并创建 `pre-rollback-*.sqlite`，随后覆盖状态库并执行 quick_check。切回旧版程序和对应配置再启动。若启动新版，会再次触发升级。整库回退会撤销快照之后的数据库写入，不会回退已发出的消息、文件改动、工作区或第三方服务。Web 的内容恢复只适用于日常内容恢复，不能代替降级流程。内容恢复后空闲回顾关闭。

## 可重复演练

```bash
python tests/migration_probe.py --before /path/to/clean/openfish-v0.7
```

脚本只在临时目录建立虚构旧库，逐项比对原表、全文索引及回滚结果。不要传入线上状态目录。
