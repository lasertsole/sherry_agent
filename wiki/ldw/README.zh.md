# 🔁 LDW 重放

[English](README.md) · **中文** · [日本語](README.ja.md) · [한국어](README.ko.md)

> 面向已验证 TaskFlow 计划的工作流级重放。步骤 DAG 会编译为结构化元数据，由 vendored 的 [langchain-dynamic-workflow](https://github.com/OWNER/langchain-dynamic-workflow) 核心以内容哈希 journal 执行。LDW 重放失败时会从同一份已验证 DAG 自动创建一个新的 TaskFlow flow，再把成功结果写回 journal。

事实来源：`vendor/ldw/**`、`agent/tools/ldw/**`、`agent/tools/subagent/ldw_shim.py`、`config/features/agent_side/ldw.py`、`tests/agent/tools/ldw/**`、`tests/full/test_ldw_real_plan_e2e.py` 和 `tests/agent/tools/subagent/test_ldw_shim.py`。

## 🎯 概览

LDW 重放是已经通过 TaskFlow 成功的计划的**第二条执行路径**：

| 路径 | 粒度 | 缓存 | 触发 |
|---|---|---|---|
| TaskFlow | step / subagent | evidence ledger + registry | 正常计划执行 |
| PTC 重放 | step 内的工具调用 | skill 脚本 | executor spawn 预填充 |
| LDW 重放 | step DAG | 按 prompt + agent_type + model + schema 键控的 journal | 达到重放阈值后的 `workflow_replay` 工具 |

LDW 核心整体 vendored 在 `vendor/ldw/`，导入时安装最小的 `deepagents` stub。Sherry 提供自己的 LangGraph leaf runnable，因此永远不会调用 LDW 的 sandbox/leaf 构造模块。

## 🧭 触发与工具

主 agent 有一个 main-only 的 `workflow_replay` 工具：

```json
{"action": "status", "variant_input": "", "flow_id": "", "plan_key": "", "force": false}
```

- `status` 返回重放次数、最小阈值、已编译脚本路径，以及当前 session 是否有可读取的 TaskFlow DAG。
- `compile` 从当前 TaskFlow flow DAG 生成 `ldw__<plan_key>.py`。
- `replay` 先增加重放计数，然后低于 `LDW["min_replays"]` 时继续走 TaskFlow，否则运行 LDW；LDW 部分失败会自动进入 TaskFlow 降级。
- 返回的 JSON 是结构化的：`status=ok|taskflow|degraded|partial|no_workflow|no_plan|disabled|error`，并带 `failed_steps`、`journal_hits`、`leaf_calls`、`degraded` 以及适用时的 repair 字段。`ok` 对 `ok`、`taskflow`、`degraded` 为真。当没有 todo 行携带 `flow_id` 时，计划解析会回退到会话最新非 superseded 的 TaskFlow，因此显式 `plan_key` 仍能解析。

重放阈值刻意保持惰性：低频计划永远不用承担 LDW 的装配成本。计划在达到阈值（默认 3）时才从当前 TaskFlow flow 编译，而不是由 skill review 提前编译。

`plan_key` 对 LDW 是**任务目标感知**的：重放/编译 key 会把 TaskFlow flow 的 `state.description` 混入计划 identity。两个任务共用一个 plan 文件时，各自拥有独立的重放计数、journal 和编译脚本；description 为空时保持原有的路径 key。知识存储（handoff tree、skill review）仍然只用路径 identity——目标隔离只作用于 LDW。旧的路径 key 脚本和计数会留在原处并被忽略，可以安全删除。

`variant_input` 是当前任务的具体输入。它会进入每个 step 的 prompt，因此也进入 journal key；同一计划换变体不会命中旧缓存。step 后缀也属于 `agent_type`，因为 PTC 脚本是按 step 隔离的。

### 积木模型：flow 与 standalone todolist

`resolve_plan_knowledge(session_id)` 返回 0～2 个**互相独立**的 item。TaskFlow DAG 与 standalone todolist 永不合并：各自拥有目标感知的 `plan_key`、LDW 脚本、journal 和重放计数。standalone todo 会变成一个 `executor` step（`step_id=todo-<todo_id>`、`depends_on=[]`），目标文本取前 3 条 todo 内容（最多 200 字符）。带 `flow_id` 的 todo 会被排除，因此已关联的步骤只由 flow 表示。

三个 `workflow_replay` action 都会遍历这些 item。返回的 JSON 保留首个 item 的原有顶层字段，并新增 `items: [{plan_key, source, ...}]`；`source` 为 `flow` 或 `todolist`。显式传入 `plan_key` 时只处理匹配的 item。若新任务同时匹配两块，它们各自独立重放，结果在重放时拼接——编译阶段永远不会把它们焊在一起。

## 🧱 编译与产物

`compile_plan_to_workflow(plan_knowledge)` 返回可 JSON 持久化的元数据：

```json
{"plan_key": "...", "flow_id": "...", "steps": [{"step_id": "step-1", "task_template": "...", "agent_type": "executor@step-1", "deps": [], "response_schema": null, "step_timeout_seconds": null, "retry_policy": null}]}
```

`build_orchestrate(meta, variant_input)` 构造 LDW 的 `orchestrate` 可调用对象。每个 `DagNode` 接收前驱结果，prompt 携带 `[Current task input]`、`[Hard constraints]` 以及 `[Previous step results]`；这保证内容哈希 journal 在变体和上游输出变化时仍然正确。带 schema 的 step 会调用 `ctx.agent(..., schema=...)`，因此 leaf 输出经过校验的结构化对象，而不是自由文本。

产物位于所属 skill 的顶层 `scripts/`：

```text
skills/auto/<owning-skill>/scripts/ldw__<plan_key>.py
skills/auto/<owning-skill>/scripts/ptc__<plan_key>__<step_id>.py
```

LDW 脚本把 `PLAN_KEY`、`REQUIRED_AGENT_TYPES` 和 `WORKFLOW_META` 存为 Python 模块常量。它不存闭包、源码字符串或 `workflow.json` 边车文件。写入器使用 Python 字面量而不是 JSON 文本，因为 `json.dumps` 会输出小写 `true` / `false` / `null`，包含 `additionalProperties: false` 的 schema 因此会让脚本无法加载。加载器从不 `exec_module` 该文件：它只对这三个字面量赋值做 AST 解析，遇到其他内容（导入、调用、额外名称）一律拒绝，因此被篡改的脚本不会以编排器权限执行。

## ⚙️ 运行时与 Journal

- `register_roster(meta, session_id)` 按**每个 step 一个 builder** 注册。builder 让 LDW 能请求绑定 schema 的 runnable；`agent_type` 里的 step 后缀让 journal 和 PTC 查找保持 step 级隔离。
- leaf 复用真实 child 契约：`_assemble_child_tools` 应用角色 allow-list，并加入仅 executor 的 PTC 与私有 notes（检索面是 `search_files`/rg）。其系统提示由共享子代理 builder 生成，只保留 leaf 安全段落（rules、notes、file editing），省略 announce 的 handoff JSON 契约；step 绑定的 `skills` 通过 `prepend_skills` 前置到任务 prompt。session id 通过 runnable config 传递，绝不烘进共享图。
- leaf 图**没有中间件链**，所以它的工具面由 `guarded_face.guarded_tool_face` 包装：每次调用在执行前都走与 `ToolGuardrails` 相同的高危判定表（操作账本、关键字注册表、已记录审批），成功的账本类调用会入账。包装器逐字保留每个工具的 `name` / `description` / `args_schema` / `metadata`，因此角色策略、结构化输出与 PTC 工具映射都不变；普通工具在元数据处短路。拒绝会作为工具结果文本返回，使该 step 失败，由既有 auto-degrade 交给 TaskFlow——在那里普通子代拥有完整审批流程。`HIGH_RISK_GUARD["replay_path_gate_enabled"]`（默认 true）可关闭包装。注意 PTC 预跑拿到的是**原始**工具列表：它内部调用改由 PTC RPC 分发加闸。
- leaf 的模型遵循角色 tier 和 `step_model` 覆盖。带 schema 的 leaf 强制关闭 thinking，与 child agent 结构化输出的最后一级一致。
- journal miss 时，executor leaf 可能先用 `run_ptc` 执行该 step 的 PTC 脚本。PTC 失败会追加 `[PTC Pre-run Progress]` 并继续 ReAct；PTC 的 schema miss 是失败，绝不当作成功。
- `SRC_DIR/data/workflow_runs.db` 上的 `SqliteWorkflowStore` 支持跨进程恢复。相同 prompt / agent_type / model / schema 的重复重放直接返回 journal 结果，leaf 调用为零。每次结果会报告 `journal_hits` 和 `leaf_calls`。
- 每个计划的锁串行化并发重放。`LDW["real_replay_timeout_s"]` 限制单次 LDW 运行；超时算失败并成为降级候选，而不是挂起。

## 🪜 自动 TaskFlow 降级

LDW 运行失败且 `LDW["auto_degrade_enabled"]` 打开时，适配器会从**同一份已验证 DAG** 重建执行。它从不 reset 或重跑旧 flow。

1. 创建一个新的 `ldw-<plan_key 前 8 位>-<8 位 uuid>` TaskFlow flow；原 flow 仍存在时带 `resumed_from=<origin>`。
2. 把每个非 None 的 LDW 结果预置为 DONE step，使用合成的 `ldw-journal:<flow>:<step>` child key 和结果记录；只有失败/未完成的 step 保持 ready/blocked。
3. 通过正常 TaskFlow 派发 ready step，因此 retry policy、schema gate、CompletionJudge 和 child 完成语义与正常执行完全一致。
4. 用 `taskflow_wait_all` 等待整条 flow 停止（auto-resume 会注入结果并推进下一波；仅当已落定 child 仍显示 `dispatched` 时才调用 `taskflow_resume`）。超时或被杀 child 声明为 failure。
5. 全部完成的 flow 正常 finish。finish 被拒或仍有未完成工作时，将 flow 终结（fail 或 cancel），不留下活跃孤儿 flow。
6. 用相同的 prompt/agent_type/model/schema key 把 TaskFlow 成功结果写回 LDW journal，因此该变体的下一次 LDW 重放是零调用。

有 step 失败时，`repair_extraction` 读取 replay flow 的 child handoff，把真实成功路径和失败分支合并进计划知识，持久化 `success-steps.json`，并重新编译 LDW 脚本。Repair 是 fail-open：持久化或重编译错误会出现在结果里，但绝不会让重放本身崩溃。PTC 脚本归 skill-review 编译器所有；LDW repair 只重编译自己的产物。

## 🔧 配置

| 键 | 默认值 | 作用 |
|---|---|---|
| `LDW["enabled"]` | `True` | 总开关；False 让所有重放继续走 TaskFlow |
| `LDW["min_replays"]` | `3` | 计划停止走 TaskFlow 并编译 LDW 脚本前的重放次数 |
| `extraction.flow_extraction_enabled`（预设角色 → 高级） | `True` | 面向用户的编译开关，全局只读：关闭时 `action=compile`、编译缺失脚本与修复重编译都被拒绝。已存在的脚本仍可重放 |
| `LDW["script_max_bytes"]` | `65536` | 单个 `ldw__<plan_key>.py` 的上限 |
| `LDW["journal_path"]` | `data/workflow_runs.db` | 跨进程 journal 位置 |
| `LDW["auto_degrade_enabled"]` | `True` | LDW 失败后创建并驱动 TaskFlow replay flow |
| `LDW["repair_enabled"]` | `True` | 降级失败后执行 repair 抽取 / 重编译 |
| `LDW["real_replay_timeout_s"]` | `900.0` | 单次 LDW 运行的墙钟上限 |
| `LDW["max_failed_steps"]` | `5` | 失败 step 超过该数时拒绝降级 |
| `PTC["ptc_prefill_enabled"]` | `False` | 启用 LDW leaf 消费的可选 PTC 脚本 |

## 🔒 限制

- 这是重放加速器，不是 sandbox，也不是重试引擎。
- LDW leaf 继承角色工具策略；LDW 的 sandbox/deepagents 路径刻意不用。
- journal 是**精确匹配**：对 `prompt` / `agent_type` / `model` / `schema` / `isolation` 做哈希，变体变化就重新执行。刻意不做 fuzzy 匹配，也不对 prompt 做空白/Unicode 归一化——step prompt 可能嵌入代码或结构化的上游结果，空白本身有语义，近似命中的缓存会把错误输出传给下游。miss 的代价是一次真实执行，成功后会回写。
- 计划或变体变化会生成不同的 journal key 并重新执行；旧脚本绝不会压过当前 prompt。
- 重新执行的失败 step 的副作用不会回滚；journal 只跳过之前成功过的 step。
- 降级时成功 step 绝不会再次 spawn。失败 step 走 TaskFlow 的 retry/judge 行为；LDW 没有独立的重试循环。

## 🗺️ 测试

| 区域 | 测试 |
|---|---|
| Vendored 核心导入 + DAG + journal + 失败传播 | `tests/agent/tools/subagent/test_ldw_shim.py` |
| 元数据 / 依赖 / 变体 / schema prompt | `tests/agent/tools/ldw/test_compiler.py` |
| 脚本字面量 / 往返 / 不安全 key | `tests/agent/tools/ldw/test_scripts.py` |
| 阈值 / SQLite journal / 自动降级 / standalone todo 积木 | `tests/agent/tools/ldw/test_replay.py` |
| Leaf 工具面 / schema / PTC 成功与回退 | `tests/agent/tools/ldw/test_leaf.py` |
| 降级预置 / resume / journal 写回 | `tests/agent/tools/ldw/test_taskflow_adapter.py` |
| Repair 合并 / 持久化 / 重编译 | `tests/agent/tools/ldw/test_repair.py` |
| Main-only 工具面、degraded 状态与 `items` 列表 | `tests/agent/tools/ldw/test_tool.py` |
| 真实 TaskFlow + 真实模型重放 / 二次运行 / 降级 / repair / 真实 agent | `tests/full/test_ldw_real_plan_e2e.py` |
