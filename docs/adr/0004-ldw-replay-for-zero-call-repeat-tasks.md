# ADR-0004：用 LDW Replay 实现重复任务的零调用

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

同一类计划被反复执行时，每次都重新跑完整 TaskFlow、重新调用每个叶节点 LLM，成本与延迟都被重复支付。而已验证过的计划 DAG、步骤契约和中间结果其实是可复用的资产。问题是复用必须安全：不能因为“看起来像同一个任务”就把上次结果直接返回给语义不同的请求。

## 决策

将 LDW 整体 vendor 到 `vendor/ldw/`，由 `agent/tools/ldw/` 的 shim 提供稳定导入缝。一个计划被 replay 达到阈值（`min_replays`）后，把它编译成 `skills/auto/<skill>/scripts/ldw__<plan_key>.py`；`plan_key` 是 goal-aware 的，混入流程描述，避免两个共享计划文件的任务互相污染。journal 按 variant、上游输出和 schema 分区，相同键的重复 replay 直接命中、零 LLM 调用。加载器只做 AST 解析，读取三个字面量模块常量（元数据以 Python 常量而非 JSON 文本存储，因为 `json.dumps` 会产生 `true/false/null` 破坏 schema），绝不 `exec_module` 技能文件。失败节点由 `taskflow_adapter` 作为 L2 降级：用同一个已验证 DAG 建新流程，已成功结果以合成 journal key 标记为 DONE，只重跑失败步骤，并把成功结果写回 journal。

## 后果

正面：热路径任务从多轮 LLM 调用降为本地重放，且失败自动降级而不丢已完成成果。负面：plan_key 与 journal 分区规则必须稳定，否则命中率坍塌或结果错配；AST-only 加载限制了脚本表达能力；需要保留 TaskFlow 回退路径与修复重编译机制来应对模型/提示词变化。
