# 连接与管理模型

通过本机 127.0.0.1 访问「模型」，使用管理密钥。每个配置绑定一个端点、一个模型 ID 和一组能力。系统自动生成英文配置名，可在首次保存前改成好记的别名。输入框隐藏密钥，编辑时留空保留原值。更换服务商、地区、业务空间或地址须新建配置并重新录入。删除时先在「配置」移除相应路由并保存。

## 获取模型列表

点击「获取模型列表」才会联网。实时目录只显示本次成功获取的 ID。模型名称不会自动触发能力或价格变更。目录返回成功不能证明某一模型支持特定调用。目录不可用、模型尚未列出或自定义服务未实现目录时，直接手填供应商提供的 ID。保存模型不会进行推理试用。

| 选择项与官方文档 | GET 目录 | 注意事项 |
| --- | --- | --- |
| 魔搭 ModelScope | `https://api-inference.modelscope.cn/v1/models` | Windows 联调使用 `deepseek-ai/DeepSeek-V4.1-Flash-1017`，开启聊天、视觉和工具调用。按次计费时按实际套餐配置单次上限。 |
| [OpenAI](https://developers.openai.com/api/reference/resources/models/methods/list) | `https://api.openai.com/v1/models` | 推理使用兼容 Chat Completions 等现有接口 |
| [OpenRouter](https://openrouter.ai/docs/api/api-reference/models/get-models) | `https://openrouter.ai/api/v1/models` | 模型 ID 可含供应商前缀 |
| [DeepSeek](https://api-docs.deepseek.com/api/list-models/) | `https://api.deepseek.com/models` | 对应根地址下的兼容调用 |
| [阿里云百炼目录](https://help.aliyun.com/zh/model-studio/list-models) 与 [兼容推理](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions/) | `https://业务空间ID.区域.maas.aliyuncs.com/api/v1/models` | 北京 cn-beijing、新加坡 ap-southeast-1。仅取默认第一页，推理基址为同域 /compatible-mode/v1 |
| 其他兼容服务 | 已填写基址后追加 /models | 只填可信的 API 基址，例如 https://example.com/v1，勿填写完整生成路径或附带密钥。未单列硅基流动预设 |

手动选择所需能力。对话、推理、整理和视觉需要支持现有聊天协议。桌面视觉还要勾选「工具调用」，并加入视觉路由。媒体与语义检索使用各自的兼容接口。每类路由最多三项，按顺序选取具备能力的模型。桌面图片始终锁定会话选择的单一接收方。建议保留 mock 在视觉路由内以使用离线自检。

## 限额

以每百万 Token 的美元价格填入输入和输出单价。后台折算为每千 Token 的微美元并向上取整计费。按次或媒体计价可填单次附加上限，该项计入本地费用。例：输入每百万 1 美元、输出 2 美元，输入输出上限分别 16000、1000，附加项为零时，单次预占 18000 微美元。输入上限还约束序列化请求字节数，含图请求可能需要更高上限。请核对单任务、日、月预算后按需调整。免费勾选表示你确认价格为零。供应商实账以其记录为准。

## 密钥和网络

- `state/providers.private` 独立于 SQLite 及普通数据库备份。Windows 使用当前用户的 [DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)，Linux 使用仅文件所有者可读写的 0600 明文文件。请保护整个 state 目录，不要分享。跨电脑或用户迁移建议在目标电脑重新录入。无法解密或旧配置名冲突时启动会拒绝加载，请在停止服务后将原私有配置移到受保护的备份位置再重建。
- 表单连接的公网地址限 HTTPS 默认端口。解析时检查所有返回地址，固定数字 IP 连接并保留原 Host 与 TLS 主机名校验。禁重定向、环境代理、查询参数和私网。显式选择本机才可使用 `http://127.0.0.1:端口/路径`，仅向自己控制的服务提供密钥。目录限制为每分钟 8 次、一次 1 个请求、8 秒和 4 MiB，最多检查 2048 行。不保存目录响应或把密钥返回给页面。
- 仍支持原 OPENFISH_PROFILES 和环境变量配置，详见 [旧版高级配置](../v04/agent.md)。Windows 启动器默认不读这些环境变量，必要时使用 --configured。文件管理的模型可在路由中选择，不由网页修改。表单配置保存后立即可用，重启继续加载。删除本机模型时只删除它自己的配置。

