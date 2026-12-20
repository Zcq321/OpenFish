# OpenFish 文档索引

## 当前使用文档

- [看进度、核对结果和设置主动联系](agent-companion.md)
- [工具、主动联系和浏览器验收](agent-reliability-tests.md)

- [Linux 云端源码交接与后续检查项](agent-handoff.md)：最近服务器源码差异、同步范围和下一阶段审阅重点。

- [v0.8 持续个体、记忆与经历](continuity.md)
- [v0.8 数据库升级与回滚](continuity-migration.md)
- [v0.8 验收、实测与已知问题](continuity-tests.md)

- [Linux 云端 Agent 部署](linux-agent.md)：运行模式、隔离、systemd/Docker 部署、模型与 QQ 配置、命令、迁移和备份。
- [历史 Linux Agent 验收报告](linux-agent-acceptance.md)：功能验收、实测资源、QQ/模型联调范围和未覆盖事项。
- [v0.7 模型配置](v07/models.md)：提供商、模型能力、API 凭据和消费估算。
- [v0.7 Windows 桌面协作](v07/session.md)：本机客户端协作流程、授权边界与限制。
- [依赖与来源](dependencies.md)：Python 运行依赖及第三方组件许可元数据。
- [配置样例](profile.example.json)：旧版高级配置示例。常规部署请优先通过管理工作台配置模型和权限。

## 历史开发记录

`v04`、`v05`、`v06` 目录和 `v0.3-local.md`、`v0.3-windows.md` 等文件记录了早期实现、旧版测试和迁移过程。它们保留作开发历史，可能包含已经变化的命令、配置、限制或验收结果；当前行为以本索引上方的文档和源码为准。

`benchmark.json`、`test-results.txt`、版本目录中的测试输出、浏览器记录和性能 JSON 是开发/验收材料，不是用户配置文件或稳定 API 契约。发布前应核对其内容是否符合你希望公开的测试披露范围。
