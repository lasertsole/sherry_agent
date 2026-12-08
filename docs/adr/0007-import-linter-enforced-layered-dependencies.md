# ADR-0007：用 import-linter 强制分层依赖方向

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

项目包含 `agent`、`server`、`config`、`context_engine`、`workspace`、`skills`、`pub`、`runtime` 等十余个顶层包。随着代码增长，底层工具包被上层业务包反向 import、server 逻辑渗进 agent 等情况会悄悄出现，形成环依赖，使单测无法隔离、重构牵一发动全身。代码评审很难稳定拦截这类结构性问题。

## 决策

在 `pyproject.toml` 的 `[tool.importlinter]` 中声明 15 条契约：用 `layers` 约束 server 的 `trigger → service → queue/DAO → utils` 与 superagent 的层级；用 `forbidden` 明确禁止 `agent → server`、`agent → superagent`、`config → {models, agent, server}`、`pub/runtime/logs → 项目内部包`、`context_engine → agent`、`workspace → {agent, context_engine}`、`skills → server` 等方向。`docs/architecture/module-map.md` 记录这些契约与依赖图，并约定契约变更必须同改动文档。CI 运行 `lint-imports` 作为结构门禁。

## 后果

正面：依赖方向从“约定”变成“可执行检查”，环依赖在提交前被拦截，底层包保持可独立测试。负面：新增跨层调用时必须先评审契约是否需要调整；契约数量多，文档与配置需同步维护，否则 `module-map.md` 会漂移；对动态 import 的覆盖有限，需配合测试。
