# ADR-0001：用 DAG TaskFlow 而非线性步骤编排

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

早期任务编排用线性 todo 列表：步骤按顺序执行，无法表达依赖、并行或局部失败。真实任务里步骤之间有前置关系，某些步骤可并行，部分步骤失败后其余成果仍可复用。线性模型要么被迫串行（浪费延迟），要么在失败时全盘重来（浪费已完成的 LLM 调用与写操作）。

## 决策

采用 DAG 作为 TaskFlow 的核心结构：`depends_on` 定义边，`validate_steps_list` 在创建/更新时用深度优先检测环，拒绝 A→B→A 的计划。dispatch 按就绪步骤分批并行下发；`aggregate_deps` 对上游结果设置上限，避免上下文膨胀；每步带 `response_schema`/judge 条件与重试策略，完成走“期望→实际”闭环并由 evidence ledger 收集证据。`finish` 以 dag_completeness（DAG 完整）、unresolved_steps（无未决步骤）、evidence_reconciliation（证据可读且无 FAIL/[stale]/[broken]）、evidence_reconciliation Phase 2（目标判定）四道门统一收口；`expected_revision` 的 CAS 防止旧写入复活被取消的流程。

## 后果

正面：依赖可表达、可并行、可局部恢复，失败步骤不连累已完成节点，取消流程能精确回滚到 shadow 窗口。负面：状态机显著复杂（revision、状态迁移表、stale-WAITING、inactivity sweep），用户需要理解 DAG 概念；环检测与 CAS 是必须而非可选，否则流程会被永久卡住或错误复活。
