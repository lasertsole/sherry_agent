# ADR-0010：中间件链由单一规格表派生

- 日期：2026-12-09
- 状态：已采纳
- 决策者：项目维护者

## 背景

agent 图在 `before_agent → before_model → LLM → tools → after_model → after_agent` 各阶段挂了十余个中间件（摘要、护栏、HITL、意图、续答、消息持久化、执行顾问等）。主 agent 与子 agent 需要的中间件集合不同，早期在多处手工拼列表，常出现“主链有、子链漏”或顺序不一致，行为随调用路径漂移。

## 决策

以 `agent/middlewares/specs.py::MIDDLEWARE_SPECS` 作为唯一规格源：每个中间件声明其阶段钩子、必需集合与适用角色。主链和 `_build_child_middlewares` 都从该表派生，顺序稳定；新增中间件只需在规格表登记即可进入对应链。`ExecutionAdvisorGate` 等只适用于 MAIN 的中间件在构建时排除，并在运行时再次校验 session 标记（拒绝 `:subagent:`/`:swarm:`），形成双保险。

## 后果

正面：主/子链不再漂移，测试可用规格表枚举所有中间件并验证顺序与必需集合；新增中间件的接入成本降低。负面：规格表成为中心依赖，设计不当会变得臃肿；钩子阶段的选择需要谨慎（如 mid-turn 的 `abefore_model` 不能阻塞），否则破坏流式体验；遗留的直接构造路径需逐步收敛到规格表。
