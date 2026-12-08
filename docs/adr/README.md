# 架构决策记录（ADR）索引

本目录记录项目中已经做出的重大架构决策。每个 ADR 独立成文，按「背景 / 决策 / 后果」三节说明为什么这样设计、具体做了什么、以及带来的收益与代价。

除 ADR-0006 标注「已采纳（设计已定，待实现）」外，状态均为「已采纳」。决策日期为回填日期 2026-12-09（决策本身早于该日期）。

## 计划明确列出的 ADR

| 编号 | 标题 | 状态 | 日期 |
|---|---|---|---|
| [ADR-0001](0001-use-dag-taskflow-not-linear-steps.md) | 用 DAG TaskFlow 而非线性步骤编排 | 已采纳 | 2026-12-09 |
| [ADR-0002](0002-shadow-git-for-checkpoint-not-user-git.md) | 用影子 Git 做检查点，而非用户的 Git | 已采纳 | 2026-12-09 |
| [ADR-0003](0003-multi-level-subagent-with-subtree-budget.md) | 多层子 Agent 配合子树预算 | 已采纳 | 2026-12-09 |
| [ADR-0004](0004-ldw-replay-for-zero-call-repeat-tasks.md) | 用 LDW Replay 实现重复任务的零调用 | 已采纳 | 2026-12-09 |
| [ADR-0005](0005-context-eviction-with-head-tail-preview.md) | 上下文淘汰采用头尾保留预览 | 已采纳 | 2026-12-09 |
| [ADR-0006](0006-wasm-plugin-host-for-in-process-sandboxed-functions.md) | 用 WASM 插件宿主承载进程内沙箱函数 | 已采纳（待实现） | 2026-12-09 |

## 基于现有架构补充的 ADR

| 编号 | 标题 | 状态 | 日期 |
|---|---|---|---|
| [ADR-0007](0007-import-linter-enforced-layered-dependencies.md) | 用 import-linter 强制分层依赖方向 | 已采纳 | 2026-12-09 |
| [ADR-0008](0008-centralized-typed-dict-feature-config.md) | 集中式 TypedDict 特性配置 | 已采纳 | 2026-12-09 |
| [ADR-0009](0009-sqlite-wal-with-content-addressed-artifacts.md) | SQLite WAL 存储与内容寻址制品库 | 已采纳 | 2026-12-09 |
| [ADR-0010](0010-middleware-chain-from-single-spec-table.md) | 中间件链由单一规格表派生 | 已采纳 | 2026-12-09 |
| [ADR-0011](0011-pluggable-graph-wrappers-registry.md) | 图级包装器走可插拔注册表 | 已采纳 | 2026-12-09 |
| [ADR-0012](0012-concurrency-lanes-at-every-dispatch-point.md) | 所有派发点统一走并发 lane | 已采纳 | 2026-12-09 |
| [ADR-0013](0013-hitl-interrupt-via-state-port-not-checkpoint-api.md) | HITL 中断经 state_port 读取，不直连检查点 API | 已采纳 | 2026-12-09 |
| [ADR-0014](0014-per-turn-trajectory-ledger.md) | 按回合记录的轨迹账本 | 已采纳 | 2026-12-09 |
| [ADR-0015](0015-provider-prompt-caching-for-stable-prefix.md) | 对稳定前缀启用 provider prompt caching | 已采纳 | 2026-12-09 |
| [ADR-0016](0016-fleet-multi-tenant-ingress-with-cell-supervisor.md) | Fleet 多租户入口配合单元监督进程 | 已采纳 | 2026-12-09 |
| [ADR-0017](0017-tauri-nuxt-desktop-packaging.md) | 桌面端采用 Tauri 2 + Nuxt 4 打包 | 已采纳 | 2026-12-09 |
| [ADR-0018](0018-four-language-docs-parity-gates.md) | 四语言文档用自动门禁保证一致 | 已采纳 | 2026-12-09 |
| [ADR-0019](0019-memory-engine-with-curator.md) | 长期记忆用 MesMemory SQLite 加 curator | 已采纳 | 2026-12-09 |
| [ADR-0020](0020-skill-index-with-per-role-visibility.md) | 技能索引与按角色可见性 | 已采纳 | 2026-12-09 |

## 新增 ADR 约定

1. 文件名使用 `NNNN-kebab-case-title.md`，编号递增且唯一。
2. 正文包含日期、状态、决策者元信息，以及「背景 / 决策 / 后果」三节。
3. 一个 ADR 只记录一个决策；若决策后来被推翻，新增一个 ADR 并在旧 ADR 顶部标注被替代关系，不直接改写历史。
4. 新增后在本索引登记；文档门会校验链接与锚点是否有效。
