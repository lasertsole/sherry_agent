# 前端工程与优化指南

本页是 EMA AI Agent 前端的工程入口，面向需要开发、调试和优化客户端的贡献者。前端代码位于 `client/`，当前产品是一个以 Nuxt 4 为壳、Vue 3 为视图层、同时支持浏览器和 Tauri 桌面端的流式 SPA。

## 技术栈与运行边界

| 层 | 当前实现 | 优化时关注 |
| :--- | :--- | :--- |
| 应用框架 | Nuxt 4，`ssr: false`，Vite，Vue 3，TypeScript | 路由生命周期、客户端 hydration 不适用、首屏 bundle |
| 状态管理 | Pinia 4 + `pinia-plugin-persistedstate` | store 的职责、持久化数据量、响应式依赖范围 |
| UI | PrimeVue 4 Aura 自定义 Noir preset、Tailwind CSS 4、SCSS mixin | 主题一致性、样式体积、弹层层级 |
| 网络 | `ofetch` HTTP、原生 WebSocket、Tauri `invoke`/Events | 断线重连、重复订阅、流式帧归约 |
| 本地数据 | Dexie 4 / IndexedDB | 缓存优先、分页、表结构迁移、批量写入 |
| 桌面壳 | Tauri 2 + Rust；Python 后端由桌面壳管理 | IPC 与 HTTP 边界、打包资源、进程生命周期 |
| 测试 | Vitest、Vue Test Utils、Playwright、`vue-tsc`、dpdm | 单元/集成/FSM/打包 E2E 与循环依赖 |

前端并不直接承载 agent 业务逻辑。Python `server/` 提供 REST 与 WebSocket；前端负责交互、流式状态归约、缓存、展示和桌面桥接。不要在组件里复制后端协议或直接修改缓存表，优先复用 `composables/`、`stores/` 和 `types/backend/`。

## 启动、调试与构建

### 浏览器开发模式

```powershell
cd client
pnpm install
pnpm dev
```

Nuxt 开发服务器固定在 `http://localhost:3000`。另开终端启动后端：

```powershell
uv run python -m server
```

默认后端是 `http://127.0.0.1:8080`。需要切换地址时，在 `client/.env` 设置 `VITE_API_BACK_URL`；它会被 `requestApi.ts` 和 WebSocket 连接层读取。Nuxt 配置要求端口固定、只绑定 localhost，因为 Tauri 开发模式也依赖这个地址。

### 常用命令

```powershell
pnpm typecheck
pnpm test:unit
pnpm test:integration
pnpm test:fsm
pnpm test:scenario
pnpm test:recovery
pnpm run dpdm
pnpm build
pnpm preview
```

`pnpm build` 生成 SPA 构建产物；桌面打包前使用 `pnpm build:desktop`/`pnpm generate` 生成 `frontendDist`。完整的打包测试还需要 Tauri、Rust 和已准备好的 Python 后端资源，见 `client/src-tauri/` 与 `AGENTS/fleet.md`。

### 调试顺序

1. 先确认后端健康和浏览器能访问 `http://localhost:8080`。
2. 在浏览器 Network 面板检查 REST 响应、WebSocket close code 和重连次数。
3. 在 Vue Devtools/控制台定位组件，再检查对应 Pinia store 或 composable 的状态源。
4. 对流式问题优先记录 `turn_id`、`session_id`、帧类型和客户端归约后的状态，不要只看最终文本。
5. 桌面问题先复现浏览器路径，再检查 `bridge.ts` 是否进入 Tauri 分支，最后检查 Rust IPC/进程日志。

## 目录与职责

```text
client/
├── app/
│   ├── pages/                 # 路由页面；home 是主工作台
│   ├── pages/home/components/ # 聊天、侧栏、工具面板和设置面板
│   ├── components/            # 跨页面组件，如 CommandPalette、TitleBar
│   ├── composables/           # HTTP/WS/bridge/缓存/流式逻辑
│   ├── stores/                # 跨组件、跨页面状态与持久化状态
│   ├── types/backend/         # 后端协议类型
│   ├── i18n/locales/          # zh/en/ja/ko 四份中心词典
│   ├── common/                # 布局计算、浮动窗口、共享工具
│   ├── assets/css/            # Tailwind 入口与全局 SCSS
│   └── plugins/               # 认证、快捷键、错误处理、日志
├── src-tauri/                 # Tauri 2 Rust 桌面壳
├── e2e/                       # 打包应用 E2E runner 与 mock
├── scripts/                   # i18n、Mermaid 等前端检查
├── nuxt.config.ts             # SPA、模块、主题、端口和 CSS 配置
└── package.json               # 开发、测试、构建脚本
```

页面组件应保持“编排 + 展示”职责；可复用的请求和状态归约放到 composable/store；纯计算放到 `common/` 或 `utils/`，这样可以在 happy-dom 中直接测试。

## 应用壳与三栏布局

入口链路是 `app.vue` → `layouts/default.vue` → `pages/home/index.vue` → `pages/home/index/[sid].vue`。`home/index.vue` 是工作台外壳，负责左侧导航、会话/对话中栏、右侧面板、工具栏、全局弹层和嵌套路由；单会话页负责一条会话的消息流和 HITL 交互。

```text
┌──────────────────┬──────────────────────────────┬──────────────────┐
│ 左栏             │ 中栏                         │ 右栏             │
│ SessionSidebar   │ NuxtPage / ChatBox           │ RightSidebar     │
│ nav registry     │ session/[sid]                │ panel tabs       │
│ 文件/Git/会话    │ 消息、输入框、HITL、进度      │ 工具、上下文、任务 │
└──────────────────┴──────────────────────────────┴──────────────────┘
```

布局不是 PrimeVue `Splitter`。`common/layout.ts` 和两个 sidebar store 共同计算边界：左栏最小约 280px、最大为视口约一半；中栏至少 `max(320px, 35% viewport)`；右栏最小约 280px、最大约为视口 65%，还要扣除左栏和中栏最小宽度。窄窗口会由 `use-auto-collapse.ts` 在约 480px/360px 阈值自动收起右栏/左栏。

优化布局时必须保留以下约束：

- collapsed 是状态，不是把宽度写成新的持久化值；恢复时应使用已保存宽度。
- 可写的 `collapsed` ref 要来自 `storeToRefs`，不要用只读 `computed` 代替。
- 右栏最大化是 `fixed inset-0` 模式，不能被普通的 `min-width`/`shrink` 样式破坏。
- 面板内部的滚动应只有一个 owner；flex 链上的容器要保留 `min-h-0`。
- 浮动聊天窗口不能被父级 `overflow-hidden` 裁切，工具栏向上弹层会被截断。
- 侧栏面板通过 nav registry 和 `RightSidebar` tab registry 扩展，避免在 shell 里增加第二套分发逻辑。

详细的布局约束与键盘快捷键约定见 `AGENTS/frontend.md`。

## 数据流与状态边界

### HTTP、WebSocket 与 Tauri bridge

`composables/requestApi.ts` 封装 HTTP 请求；`composables/ws.ts` 维护会话和子代理 socket；`composables/bridge.ts` 根据运行环境选择浏览器或 Tauri 路径。新增后端调用时先确认它属于哪条通道：

```text
组件事件
  → composable / store action
  → requestApi / ws / bridge
  → Python REST、WS 或 Rust IPC
  → store 归约
  → Vue 响应式视图
```

浏览器模式使用 HTTP + 原生 WebSocket；桌面模式中部分核心命令走 `invoke()` 和 Tauri Events，但心跳、定时任务、技能、通道、日志、环境配置等流程仍直接走 `fetchApi`。不要假设所有桌面功能都有对应 Rust command。

### 流式聊天

聊天 socket 的帧包括 `text`、`reasoning`、`tool_start`、`tool_end`、`tool_result`、`hitl_request`、`done`、`error` 和恢复相关帧。`use-chat-stream.ts`/`agent-socket-frames.ts` 负责把帧归约到当前会话；历史由 `messages.ts` 缓存优先地按 turn 分页拉取。

处理流式状态时要用 `turn_id`/`session_id` 做路由键，不能以“当前激活页面”代替事件归属。KeepAlive 的页面可能仍然挂载，过期页面不能消费新会话的帧。轨迹、TaskFlow、子代理和会议分别有自己的 socket/store 归约器，不能把它们混入聊天消息列表。

### Pinia 与 composables 的分工

- store：跨组件共享、需要持久化、需要由多个页面订阅的状态，例如会话连接、侧栏、右栏、任务、思考级别。
- composable：一次请求流程、socket 生命周期、浏览器 API 或局部可复用逻辑，例如 `use-chat-stream`、`use-trajectory-stream`、`use-image-preview`。
- 组件：输入输出、模板和局部展示状态；不要在模板中直接拼协议 payload。
- `mitt`：低耦合的一次性 UI 事件，不替代持久状态或流帧归约。

## 缓存、持久化与国际化

`composables/db.ts` 用 Dexie 管理 IndexedDB，缓存消息、角色档案、背景图、子代理运行记录、浏览历史和命令历史。历史读取采用缓存优先：先显示已有 turn，再请求缺失页。新增表或索引要考虑旧用户数据库，使用 Dexie 版本迁移，并为批量写入设置明确上限。

Pinia 持久化默认写入 localStorage。适合持久化的是用户偏好、面板宽度、活动 tab 等小状态；连接对象、巨大消息列表、临时流帧和可重建数据不应写入 localStorage。

中心词典是 `app/i18n/locales/{zh,en,ja,ko}.json`，四份文件必须保持 key、插值占位符和根命名空间一致。组件级 `<i18n lang="json">` 也必须四语齐全。运行 `pnpm check:i18n` 检查静态 key 和语言一致性。不要把用户可见文本硬编码在 Vue 模板或 store 中。

## 测试与质量门禁

| 目标 | 命令 | 适合验证 |
| :--- | :--- | :--- |
| 类型 | `pnpm typecheck` | Vue props、emit、composable 返回值和协议类型 |
| 单元 | `pnpm test:unit` | utils、store、composable、纯状态归约 |
| 集成 | `pnpm test:integration` | 真实 SFC、页面编排、mock 后端 |
| FSM | `pnpm test:fsm` | 状态转换、生命周期、连接恢复 |
| 场景 | `pnpm test:scenario` | 多步骤用户流和跨模块交互 |
| 恢复 | `pnpm test:recovery` | 断线、刷新、重连和持久化恢复 |
| 依赖 | `pnpm run dpdm` | `app` 内循环依赖 |
| 打包 | `pnpm test:e2e:packaged -- --app <path>` | Tauri/打包 WebDriver 流程 |

改动流式逻辑时至少补一个 reducer 或集成测试；改动布局时补尺寸、收起/展开和 KeepAlive 测试；改动 i18n 时运行 `check:i18n`。后端联调问题优先用 mock 固定客户端行为，避免单元测试依赖真实模型。

## 前端优化工作流

1. 先确定瓶颈属于渲染、响应式更新、网络、缓存、构建体积还是桌面 IPC。
2. 用浏览器 Performance/Network、Vue Devtools 和客户端日志记录基线；保留会话与 turn 标识。
3. 找到状态源：组件 local state、Pinia、Dexie 还是 WebSocket reducer。不要用 memo 或节流掩盖错误的状态归属。
4. 对消息列表、工具卡和右栏面板优先检查重复渲染、过宽的响应式依赖、缺少虚拟化和多余的深层对象复制。
5. 对流式路径检查帧是否重复归约、重连是否产生重复监听、页面切换后旧 socket 是否释放。
6. 对构建问题检查动态 import、第三方库入口、`nuxt.config.ts` 的 ignore 范围和 Tauri 产物，而不是直接修改 bundler 输出。
7. 运行最小相关测试，再运行 `typecheck`、`dpdm` 和对应的恢复/FSM 场景；最后检查四语 i18n 与文档门禁。

推荐的变更边界是：协议类型 → composable/store → 页面组件 → 集成测试。若同时修改 Python API，补充对应的后端 HTTP/WS 测试并记录兼容性。

## 关键文件索引

| 关注点 | 文件 |
| :--- | :--- |
| Nuxt 与主题 | `client/nuxt.config.ts` |
| 应用入口 | `client/app/app.vue`、`client/app/layouts/default.vue` |
| 工作台壳 | `client/app/pages/home/index.vue` |
| 单会话页 | `client/app/pages/home/index/[sid].vue` |
| 请求与桥接 | `client/app/composables/requestApi.ts`、`client/app/composables/bridge.ts`、`client/app/composables/ws.ts` |
| 本地缓存 | `client/app/composables/db.ts`、`client/app/composables/messages.ts` |
| 三栏布局 | `client/app/common/layout.ts`、`client/app/common/floating-window.ts`、`client/app/stores/sidebar-width.ts`、`client/app/stores/right-sidebar.ts` |
| 中央状态 | `client/app/stores/` |
| 协议类型 | `client/app/types/backend/` |
| 前端测试 | `client/app/**/__tests__/`、`client/app/pages/**/__tests__/` |
| 详细约定 | `AGENTS/frontend.md`、`client/README.zh.md` |

## 工作台导航与加载

进入 `/home` 可以从预设开始，或搜索操作、最近会话和技能。打开会话后，命令面板还可定位会话工具。菜单提供浅色、深色和跟随系统。窄窗口通过编辑区返回箭头回到对话。窗口宽度不足 760 像素时，导航独占可视区。面板最大化仍复用浮动聊天实例。

共享颜色定义在 `client/app/assets/css/workbench.css`，PrimeVue 使用 `WorkbenchPreset`。在 `/icons` 查看 SVG 图标。专家、团队和会议的演示标识随实际数据源切换。任务看板读取当前会话。

本机安装 Chrome 和 Node 24 后，在 `client` 下先执行 `pnpm build`，再执行 `node scripts/workbench-probe.mjs sample 3`。测试使用默认本地 API 地址、两组模拟历史和模拟 WebSocket 事件。截图和测量结果位于仓库根目录的 `temp/redesign/sample`。请勿在自定义 API 地址下执行此脚本。

