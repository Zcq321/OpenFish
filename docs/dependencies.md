# 来源与依赖

OpenFish 应用、界面、fixture 与测试均在本项目独立编写。OpenClaw 兼容仅涉及五个 Markdown 文件名和文本读入。源码包中没有复制 OpenClaw 源码、前端资源、字体、模型权重、第三方轮子或浏览器二进制。

以下是 Linux / CPython 3.12 实测环境的运行依赖，许可标识取自对应分发包元数据。pip 安装时可在各自 dist-info 目录查看完整许可和署名。

| Python 包 | 版本 | 许可元数据 |
|---|---|---|
| aiohappyeyeballs | 2.7.1 | PSF-2.0 |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT |
| aiosignal | 1.4.0 | Apache 2.0 |
| annotated-doc | 0.0.5 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.14.2 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.10.19 | MPL-2.0 |
| click | 8.4.2 | BSD-3-Clause |
| fastapi | 0.141.1 | MIT |
| frozenlist | 1.8.0 | Apache-2.0 |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.28.1 | BSD-3-Clause |
| idna | 3.18 | BSD-3-Clause |
| multidict | 7.2.1 | Apache-2.0 |
| pillow | 13.0.0 | MIT-CMU |
| propcache | 0.5.4 | Apache-2.0 |
| pydantic | 2.13.4 | MIT |
| pydantic-core | 2.46.4 | MIT |
| starlette | 1.6.0 | BSD-3-Clause |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.3 | MIT |
| uvicorn | 0.52.1 | BSD-3-Clause |
| yarl | 1.25.1 | Apache-2.0 |

Python 标准库提供 asyncio、SQLite 接口、哈希、WAV 与工具测试。测试使用 Python unittest 和 HTTPServer。附加 UI 验收使用 Playwright 1.62.0（Apache-2.0），本次使用 @sparticuz/chromium 158.0.1 提供的 Chromium 158.0.8127.0 无头测试二进制。它们不属于运行依赖。Ruff 和 Prettier 仅用于开发期排版。
