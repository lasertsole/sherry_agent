# ADR-0017：桌面端采用 Tauri 2 + Nuxt 4 打包

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

需要一个跨平台桌面客户端，既复用 Web 前端能力，又能承载本地 Python 后端、访问本地文件系统与模型守护进程。Electron 体积大、内存占用高；纯 Web 又无法访问本地运行时。需要一种轻壳 + 本地后端的组合。

## 决策

前端用 Nuxt 4 构建 SPA，桌面壳用 Tauri 2（`client/src-tauri/`）打包 Python 后端（`sherry-backend`）。壳负责应用数据目录隔离、locale/onboarding 处理、新建会话、读取当前 session id、退出应用；桌面窗口用自绘 `TitleBar.vue` 与 `common/titlebar.ts` 处理无边框体验。版本通过 `package.json` 的 `@tauri-apps/cli`/`@tauri-apps/api` 固定（2.7.0），CI 有专门的 desktop-build 流程与打包后 WebDriver 测试。入口同时提供 Fleet 部署形态，Web/桌面共用同一前端产物。

## 后果

正面：包体与内存占用远低于 Electron，前端一套代码覆盖 Web/桌面，本地后端随应用分发。负面：Tauri CLI 版本需与 Rust 工具链、平台打包插件保持一致，升级易踩网络依赖坑；平台差异（窗口、权限、文件路径）需要单独适配；打包测试链路较长，需 CI 缓存才能保持反馈速度。
