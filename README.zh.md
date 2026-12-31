# 🍊 EMA AI Agent - Sherry（橘雪莉）

[**官网**](https://lasertsole.github.io/sherry_agent/) · [**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md) · [**Wiki**](https://github.com/lasertsole/sherry_agent/wiki) · [**Releases**](https://github.com/lasertsole/sherry_agent/releases/latest)

> 一个拥有固定人设、长期记忆和桌面应用的 AI 角色扮演伙伴——能陪你聊天，也能在你的电脑上处理文件和任务。

## ✨ 认识 Sherry

Sherry 不是一个只会一问一答的聊天机器人。她会在对话中保持稳定的角色，记住对你重要的信息，并在任务需要时真正动手操作你的电脑。

默认角色 **Sherry（橘雪莉）** 外表开朗活泼，内里冷静敏锐。你可以保留她原本的性格，也可以在 **预设角色与扮演** 面板里改写人设，或创建属于你自己的角色。

应用运行在你的电脑上。对话、记忆和设置保存在本地应用数据目录；只有你配置的模型与网络服务会收到网络请求。

## 🚀 你可以用它做什么

- **沉浸式角色对话。** 语音、习惯、边界和背景故事都保持一致，适合长期、连续的剧情与陪伴。
- **被记住。** Sherry 会长期记住关于你和你项目的信息，在需要时回忆起来，并在重启、跨会话后继续保留。
- **拥有技能。** 内置技能覆盖编程、研究、文档、图片、音频、视频、定时任务等；她还能从完成的工作中学习可复用技能，或按你的要求创建新技能。
- **真正地分担工作。** 面对较大的任务，她会先制定任务清单、拆分步骤，并在合适的时候并行运行子代理。
- **操作桌面。** 在同一个窗口里读写项目文件、浏览网页、运行终端命令、查看 Git 历史，或在白板上画图。
- **看图、听声、说话。** 可以发送图片、音频、视频或文档；Sherry 能理解它们、转写语音，也能生成图片。
- **主动跟进。** 定时任务与心跳检查让她能在无人催促时跟进长期工作或日常安排。
- **在常用渠道使用。** 桌面应用是主要入口，同时提供 QQ 渠道适配。

## 🖥️ 安装

### 桌面应用（推荐）

从 [Releases](https://github.com/lasertsole/sherry_agent/releases/latest) 下载 Windows、macOS 或 Linux 的最新安装包，安装后启动 Sherry。

首次启动：

1. 选择一个预设角色（也可以直接使用默认的 Sherry）。
2. 打开 **设置 → 模型配置**，填写模型提供商、模型名称、API Key，以及至少 **200,000 tokens** 的上下文窗口，然后保存。
3. 开始聊天。

**模型配置** 面板还可以下载本地模型（嵌入、重排、视觉与辅助模型），并显示下载进度。联网搜索是可选项——需要时在 **设置 → 联网搜索** 中配置 Tavily 或 SearXNG。

### 从源码运行

开发或自定义构建需要 **Python 3.13+**、**[uv](https://docs.astral.sh/uv/)**；桌面客户端还需要 **Node.js 20+**、**pnpm** 和 **Rust**。

```bash
git clone https://github.com/lasertsole/sherry_agent.git
cd sherry_agent
uv sync
./start.sh          # 后端启动于 http://127.0.0.1:8080
```

开发桌面客户端：

```bash
cd client
pnpm install
pnpm tauri dev
```

构建与打包说明见 [开发者指南](AGENTS.md) 和 [Wiki](https://github.com/lasertsole/sherry_agent/wiki)。

## 🧭 快速上手

- **聊天**：主对话窗口。左侧栏可切换会话；每个会话可以使用自己的模型与思考等级。
- **记忆**：打开 **菜单 → 记忆**，浏览、搜索、编辑或归档 Sherry 记住的内容，并调整记忆上限与语义召回。
- **预设角色与扮演**：编辑角色的身份、性格、说话风格，以及你扮演的角色。
- **任务清单**：多步骤工作会显示可见的计划与进度，随时知道完成了什么、下一步是什么。
- **右侧栏**：文件、Shadow Git Graph（影子 Git 图）、浏览器、终端、白板、任务轨迹等工具会以标签页形式打开在聊天旁边。
- **侧边会话 / 分支**：在侧边会话里引用一条消息，或从某个早期回答分叉出新会话，探索另一条路线而不影响原对话。
- **定时任务**：创建一次性、间隔或 cron 任务，也可以让心跳检查按计划跟进待办。
- **设置**：模型与网络配置、快捷键、安全过滤、桌面行为、语言与外观。

## 🔐 你的数据

Sherry 在本地运行。会话、记忆、学习到的技能、日志和配置都保存在操作系统应用数据目录，而不是安装目录。API Key 只会发送给你配置的服务商。不需要注册 Sherry 账号，也不依赖任何云端服务。

## 📚 文档

本 README 面向使用者。[Wiki](https://github.com/lasertsole/sherry_agent/wiki) 存放技术文档——架构、记忆引擎、任务编排、沙箱、安全模型等。开发者与贡献者可以从 [AGENTS.md](AGENTS.md) 和 [客户端 README](client/README.md) 开始。

## 🤝 参与贡献

欢迎提交 Issue 和 Pull Request。想添加技能，可以在 `skills/builtin/`、`skills/auto/` 或 `skills/plugins/` 下创建带 `SKILL.md` 的文件夹；也可以让运行中的 Agent 用内置的 `skill_creator` 技能生成一个。第三方技能默认不启用，需要你明确开启。

贡献者：[胡宇泽](https://github.com/lasertsole/sherry_agent/commit/3f672ff8191264d95ea99ab4c40e66526686fec1) — 前端聊天消息气泡与工作台设计系统。

## 📄 许可证

MIT License。

---

联系方式：QQ 3132225629

> **💡 提示**：本项目源于对高级 AI Agent 与深度角色扮演的探索。
