# ⏳ 长时任务：TaskFlow、预算、截止时间、记忆与连续性

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> **存储（2026-11-13）：** TaskFlow、todos、子代理注册表与证据账本现在共用 `src/data/registry.db`（`task_flows` / `todos` / `subagent_runs` / `evidence_events` 表）。启动时的一次性迁移会把旧的各存储 DB 复制进来，并改名为 `*.bak`。

> Agent 如何执行跨越多个回合的长期工作：一个持久化的 SQLite DAG 引擎（`taskflow` / `taskflow` / `taskflow_inspect`，3 个分组工具覆盖 19 个 action）跨对话回合跟踪有依赖关系的步骤，将每个步骤派发给一个分离的子 Agent 执行，按可选策略自动重试失败或死亡步骤，用 TaskFlow 决策模型（`TASKFLOW_LLM_*`，未配置时回退辅助 LLM）判别携带验收标准的步骤结果（`pass` / `retry` / `block`），按预算聚合 token/成本开销，由后台 sweeper 让超期或空闲的 flow 过期，提供按会话隔离的 flow 面板（所有读取都在 SQL 层按所属会话过滤；子 Agent 永远不会拿到 taskflow/todolist/knowledge 工具），并通过两层记忆系统、摘要与 TaskFlow 的桥接、工具输出单行摘要、跨会话连续性、子 Agent 完成时的记忆回流，以及把活动 flow 自动注入系统提示词，把上下文一路传递下去。

事实来源：`agent/tools/taskflow/**`、`agent/tools/memory.py`、`agent/middlewares/summarization/core.py`（TaskFlow 上下文区块）、`agent/middlewares/subagent_completion_drain/core.py`（记忆回流）、`agent/middlewares/task_intent/core.py`、`agent/middlewares/todo_continuation/core.py`、`context_engine/session_continuity.py`、`workspace/prompt_builder.py`、`pub/func/message/tool_output_prune.py`、`agent/tools/subagent/registry/sweeper.py`、`agent/wrapper/**`、`config/features/**`。下文中的每一处常量、签名与行号都已对照这些代码逐一核实。

## 目录

- [概览](#-概览)
- [TaskFlow 引擎](engine/README.zh.md)
  - [TaskFlow DAG 引擎](engine/README.zh.md#-taskflow-dag-引擎)
  - [步骤重试策略](engine/README.zh.md#-步骤重试策略)
  - [Token / 成本预算](engine/README.zh.md#-token--成本预算)
  - [任务截止时间](engine/README.zh.md#-任务截止时间)
  - [结果校验](engine/README.zh.md#-结果校验)
  - [进度报告](engine/README.zh.md#-进度报告)
  - [空闲检测](engine/README.zh.md#-空闲检测)
  - [会话面板与隔离](engine/README.zh.md#-会话面板与隔离)
- [记忆与连续性](memory/README.zh.md)
  - [分层记忆](memory/README.zh.md#-分层记忆)
  - [摘要 ↔ TaskFlow 协调](memory/README.zh.md#-摘要--taskflow-协调)
  - [子 Agent 记忆回流](memory/README.zh.md#-子-agent-记忆回流)
  - [工具输出摘要](memory/README.zh.md#-工具输出摘要)
  - [会话连续性](memory/README.zh.md#-会话连续性)
  - [TaskFlow 自动恢复](memory/README.zh.md#-taskflow-自动恢复)
- [判断门](gates/README.zh.md)
- [证据账本](gates/evidence-ledger/README.zh.md)
- [并发 Lane](lanes/README.zh.md)
- [WorkMode 子机制](workmode/README.zh.md)
- [无引用孤儿回收](#-无引用孤儿回收)
- [派发串行化与幂等规划](#-dispatch-serialization--idempotent-planning)
- [配置注册表](#-配置注册表)
- [架构图](#-架构图)
- [API 参考](#-api-参考)
- [测试](#-测试)
- [已知局限](#-已知局限)

## 🎯 概览

长时任务栈让主 Agent 能把一个多回合的任务分解为一个**持久化 flow**，其步骤之间可以互相依赖，把每个就绪步骤派发给子 Agent 执行，并在进程重启后继续存在。共有六个子系统协作：

| # | 子系统 | 入口 | 持久化位置 |
| :- | :--- | :--- | :--- |
| 1 | **TaskFlow DAG 引擎** | `agent/tools/taskflow/` | `src/data/registry.db`（SQLite，WAL） |
| 2 | **Token / 成本预算** | `taskflow(action="budget")`、`taskflow(action="resume")` | `task_flows.total_tokens` / `total_cost` / `token_budget` |
| 3 | **截止时间** | `taskflow(action="create", deadline_hours=…)` + sweeper | `task_flows.deadline_ts` |
| 4 | **空闲检测** | sweeper `_scan_stale_waiting_taskflows` | `wait_json` 中的过期标记 |
| 5 | **连续性与自动恢复** | `context_engine/session_continuity.py`、`workspace/prompt_builder.py` | `src/data/session_continuity/*.json` + 提示词区块 |
| 6 | **无引用孤儿回收** | sweeper `_unreferenced_flow_sweep` / `_liveness_sweep` | `task_flows.updated_at` / 活跃 `todos` |

贯穿始终的设计契约是**错误即文本**：工具从不把业务错误抛给模型，而是返回以 `Error:` 开头的人类可读字符串。每个后台钩子都是**失败开放（fail-open）**的——注册表不可用或 sweeper 崩溃只会退化为“没有长时任务上下文”，绝不会破坏一个回合。

## ♻️ 无引用孤儿回收

TaskFlow 靠**活跃 todo 根**保活。`taskflow(action="create")` 与 `taskflow(action="plan")` 在创建时绑定一条流级 `pending` todo（一行，`step_id` 为空）；该 todo 只能在 flow 终态后才能完成，`todo` 必须把它带上。优先用 `patch`/`add`/`remove` 局部 action，它们会保留 `todo_id` 与 `flow_id`；全量 `replace` 会重发 id，可能让根 todo 变成孤儿。sweeper 在启动时和每个 tick 跑两个互补的扫描：

| 阶段 | 条件 | 动作 |
| :--- | :--- | :--- |
| 无引用标记 | todo 状态为 `pending`/`in_progress` 且带 `flow_id` | 该 flow 标记为可达 |
| 无引用清扫 | 非终态、未被 supersede、无活跃根，且 `updated_at` 早于 `unreferenced_flow_grace_seconds`（300 秒） | `failed` / `orphan_unreferenced` |
| 子会话 liveness | session key 为 `agent:*:subagent:*` 或 `agent:*:swarm:*`，没有活 run，且超过同一 grace | `failed` / `session_dead` |
| 流级 liveness | 主会话 `stale_action_hours`（12 小时）无活动，且无活子代理 | `failed` / `stale_swept` 或 `session_dead` |
| 僵尸 todo | 活跃 todo 引用已 failed/cancelled 的 flow | todo 标 `cancelled` |
| prune | 终态/superseded 行超过 `max_total_flows_per_session`（200） | 删除最旧的 |

活子代理会否决回收；grace 窗口覆盖 `todos` 与 `task_flows` 表之间“先建流、后绑 todo”的竞态；session 级 liveness 只处理已经过期的 flow，因此启动时没有 socket 也不会批量误杀近期工作。每次 mutation 都刷新 `updated_at`；终态写入 `terminal_reason`；被取代的前驱变为 `cancelled` / `superseded`。`taskflow(action="finish")` 有三套独立预算（nudge、连续失败、协议违规），超限自动失败、记录 detached 子代理，并在 `auto_kill_on_detach` 开启时**杀掉**它们——失败的 flow 永远收不到结果，留着只占 lane。`depends_on` 环在创建/更新时就被拒绝（深度优先，id 已先校验），而不是把 flow 钉到失活扫描为止；`supersede` 会递增 `expected_revision`，因此持旧 revision 的写者 CAS 失败，而不是把已取消的 flow 复活；陈旧 WAITING 标记写入载荷时**不碰 `updated_at`**——那一列正是扫描读取的失活时钟。`todo` 全量替换是一个事务，根查询看不到 DELETE 与 INSERT 之间的空窗。

全量替换丢掉根 todo 时不再等待宽限期：`update_todos` 立即补偿孤儿 flow（策略：`TODOLIST_INFRA["orphan_flow_on_drop"]`），随后立即跑一次会话级 sweep；flow 进入终态时会立刻通知其根 todo。创建目标与活跃 flow 相似的新 flow 时会给出警告，除非设置 `ack_dup`。

来源：`agent/tools/taskflow/registry/store_sqlite.py`、`agent/tools/subagent/registry/sweeper.py`、`agent/tools/todolist/service.py`、`agent/tools/taskflow/tools/taskflow_create.py`、`agent/tools/taskflow/tools/taskflow_finish.py`, `agent/tools/taskflow/tools/_shared.py`、`config/features/agent_side/taskflow_infra.py`；测试：`tests/agent/tools/taskflow/test_unreferenced_flow_gc.py`, `tests/agent/tools/taskflow/test_reference_integrity.py`。

## 🔒 Dispatch Serialization & Idempotent Planning

- `taskflow(action="plan")` 自动生成的 id 现在是**稳定**的：`plan-<sha256(session_id + goal)[:10]>`；同一 session 重复规划同一 goal 会返回已有的**非终态** flow，作为幂等成功，不再创建第二个。终态 flow 仍返回错误（换一个 id，或用后继 flow）。种子包含 session id，因为 `flow_id` 是全局主键而归属于 session。创建后它会**自动派发所有初始 ready step**（无依赖的兄弟分支）；单个 spawn 失败是 fail-open（该 step 留 `ready`）。打印的 plan 显示派发后的状态。`taskflow(action="replan")` 与 `taskflow(action="update_steps")` 也会以同样方式自动派发新的 ready step（`auto_dispatch=False` 则保留为 ready）。
- `taskflow(action="resume")` 的 auto-dispatch 会扫描**整个 flow**，不只本次解锁的下游：`newly_ready ∪ all_ready` 作为一个有界并发波次派发。这样一直 ready 但没被点名的兄弟分支也会启动；已派发 step 会被过滤并在 flow 锁内重新确认，因此扩大扫描不会重复 spawn。
- step 可用 `auto: false`（默认 `true`）退出自动派发：即使依赖已满足，plan/resume/replan/update_steps 也会跳过它，使其保持 `READY` 作为主代理审查检查点。`taskflow(action="wait_all")` 与完成 drain 提示会把这类 step 标为 `Manual dispatch checkpoint`；主代理审查前序结果（必要时用 `update_steps` 调整任务）后，显式调用 `taskflow(action="dispatch", step_ids=[...])` 放行。显式 dispatch 是启动 `auto: false` step 的唯一途径。
- `taskflow(action="complete_step")` 是**主代理执行路径**：主代理自己完成一个 READY 步骤时（例如本机所有子代理命令都被拒绝），用它记录结果并标记 `executor="main"`，先校验步骤的 `response_schema`，只有成功才解锁依赖。已派发的步骤会被拒绝（由 resume 负责），CompletionJudge 的判定不在这里消费——它的 `failed` 判定会重新派发给子代理。flow 级 finish 门禁照常生效。
- TaskFlow board reminder 只突出需要模型处理的工作：带持久化 `last_spawn_error` 的 ready step 显示为 `dispatch failed: s1(...) — retry via taskflow(action='dispatch', step_ids=['s1'])`；普通 ready 只显示中性状态计数 `ready: N`（不提示派发——自动派发会启动它，`auto: false` 检查点由 `wait_all` / 完成 drain 事件驱动通知）。blocked step 会计数并列出 `block_reason`（若因 DAG 依赖受阻则附加 `waiting on upstream: <dep>`），`next:` 提示也带状态。只有存在 spawn 失败或需要决策的 blocked step（有 `block_reason`；仅等待上游是运行中的正常状态）时，cooldown 才缩短到 `TASKFLOW_INFRA["taskflow_reminder_cooldown_when_ready"]`（1）；否则保持正常 5 轮，`only_if_changed` 仍会抑制逐字节相同的 board。
- **Planner 约束传播与护栏：** `taskflow_plan` / `taskflow_replan` 会把完整原始任务中的明确硬约束（包括 `---` harness wrapper 尾部；`read_current_user_task` 保留有界头+尾，使约束不被 16k 上限截掉）带入 planner/replan prompt，并注入每个子任务的 `## Hard constraints (authoritative)` 块。解析后两条路径都会调用 `reduce_transitive_deps()` 只移除冗余的传递 `depends_on`（保留真菱形），因此 `step-3 depends_on=[step-1, step-2]` 变为 `[step-2]` 并留在同一条链上；`validate_plan_against_constraints()` 拒绝硬约束禁止的 commit/写测试步骤、独立分支间重叠的 `allowed_paths` 以及单文件过度拆分，违规时纠偏重试一次，仍违规则不创建/不更新 flow 并返回错误。（`taskflow_plan` 默认 `max_steps=8` 与 prompt 规则保持不变。）
- `taskflow(action="create")` 对重复的**非终态** `flow_id` 返回幂等成功（revision + status）；终态 flow 或属于其他 session 的 id 仍返回错误。
- 手动 `taskflow(action="dispatch")` 以及 plan/resume/replan/update_steps 的 auto-dispatch 波次共用 `_dispatch.flow_dispatch_lock(flow_id)`：完整的 read → validate → spawn → persist 序列按 flow 串行化，wave 拿到锁后会重新确认每个 step 仍为 `ready`。锁是**进程内**的（单后端进程、TaskFlow 工具 main-only）；多进程部署需要 DB lease。
- **线性链会话复用**（始终开启；`chain_max_steps`=4、`chain_max_tokens`=5000000）：在 `taskflow(action="plan")` / `update_steps` / `replan` 时，串行 DAG 段（在入度 > 1、出度 > 1 或步数上限处断开）获得 `chain_id` / `chain_position`（`head` / `intermediate` / `tail`）。每条链一个子代理会话，记录在 `chain_session_keys`；后继 step 通过 `continue_subagent_session` 在同一会话上开启新 run（新 `run_id` / generation，同一 checkpoint）。分支子步骤通过 `skip_inherited_marks` + `fork_from_session_key` 分叉父 checkpoint（当继承消息达到 `min(int(window * 0.60), window - 2 * max_output)` token 阈值时，dispatch 会生成一份仅供 fork 使用的压缩快照，按前驱会话缓存在进程内有界 LRU 中；兄弟分支共享该快照，前驱 checkpoint/上下文保持不变，失败时回退原始 fork 消息）；汇合节点新 spawn；超过 `chain_max_tokens` 的 step 滚动到新会话（`chain_retired_session_keys`）。auto-resume 与结果幂等按 `(flow_id, step_id)` 路由，`find_runs_by_child_session_key` 返回按 generation 排序的历史；证据记录器写入 `step_id`，`verify_step_evidence` 通过 run-id turn 作用域隔离当前 run 的工具调用。清理在链终态（且分叉子步骤已派发）前保留链 checkpoint，之后用 `prune_session_checkpoints` 清理；judge/schema 重试继续同一会话，timeout/crash 替换则分配新会话。
- **Mutating 重复测量（2026-10-22）：** 225 个 checkpoint 线程、204 次工具调用——122 `ast_grep_search`、34 `terminal`、23 `execute_code`、10 `explore`、5 `ast_grep_rewrite`、5 `question`、3 `write_file`、1 `python_repl`、1 `sessions_spawn`——**没有出现**连续同工具 + 同参数且成功的 mutating 调用。因此没有新增 `ToolCallSignature` 中间件；`ToolGuardrails` 继续负责循环检测，只有遥测出现真实重复时才考虑增加 mutating 计数。

来源：`agent/tools/taskflow/tools/_dispatch.py`、`agent/tools/taskflow/tools/taskflow_plan.py`、`agent/tools/taskflow/tools/taskflow_create.py`、`agent/tools/taskflow/tools/taskflow_dispatch.py`、`agent/tools/taskflow/tools/taskflow_resume.py`、`workspace/prompt_builder.py`、`agent/middlewares/reminder_catalog/`；测试：`tests/agent/tools/taskflow/test_no_double_dispatch.py`、`tests/agent/tools/taskflow/test_plan_replan_loop.py`、`tests/agent/tools/taskflow/test_concurrent_dispatch.py`、`tests/agent/tools/taskflow/test_taskflow_plan_auto_dispatch.py`、`tests/agent/tools/taskflow/test_taskflow_resume_all_ready.py`、`tests/agent/middlewares/test_taskflow_reminder_ready.py`。

## 🧩 按角色的模型与异构 judge

- `SUBAGENT_LLM_*` 是两种功能模式（`executor` / `explore`）共享的唯一模型家族。配置了家族（provider 或 api_base，或 `MODEL_LOCAL=true`，复用主模型的本地 GGUF）时，所有子代理都用它；**留空**则沿用角色定义的层级（`model_tier: auxiliary`）。旧的按角色键（`EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*`）只作为迁移回退。
- 子代理选模型优先级：会话模型 profile → 具名 model override → **已配置**的 `SUBAGENT_LLM_*` 家族 → 角色模型层级 → 深度角色。输出上限解析与持久化的结构化输出降级键都镜像这一顺序；spawn 日志和一条 `subagent_model` trajectory 事件会记录实际模型与来源（`role_profile` / `model_override` / `role_family` / `tier_*` / `depth_*`）。
- `GET /sherry-config/model-roles` 返回每个 judge/角色的 `{family, configured, local, source, effective_provider, effective_model, max_output_tokens}`。模型配置面板把单一子代理模型家族渲染成普通的模型 profile 卡片（含连通性测试），并显示「沿用角色默认层级」徽章和生效模型行。
- 异构 judge：CompletionJudge 用 `AUXILIARY_LLM_*`（没有 CJ_LLM 家族），可选的自评用 `TASKFLOW_LLM_*`（未配置回退辅助模型），executor 用 `SUBAGENT_LLM_*` 家族或层级。让 judge 与 executor 使用不同家族可减少同源盲点（同一模型在同类输入上一起犯错）；不做强制，留空时继承关系与之前完全一致。

## ⚙️ 配置注册表

所有可调项都放在 `config/features/` 下，它是一个**按对象划分的 `TypedDict` 包**——而不是单个庞大的模块。它分为三部分：

| 部分 | 内容 |
| :--- | :--- |
| `config/features/agent_side/` | **62** 个 Agent 侧配置模块（中间件、工具、LLM 客户端、记忆、TaskFlow、工具并行安全） |
| `config/features/infra_side/` | **33** 个基础设施侧配置模块（服务端、登录、队列、技能、上下文引擎、运行时、联网搜索、模型定价、本地模型下载、本地模型 daemon、日志保留、WS 限流） |
| `config/features/_env.py` | 唯一的共享环境辅助函数 |

每个模块定义一个 `class XxxConfig(TypedDict)` 以及一个模块级常量 `XXX: XxxConfig = {…}`。感知环境的模块定义一个构建函数 `def _build_xxx(env: Mapping[str, str] | None = None) -> XxxConfig`，它读取 `env or os.environ`，并在导入时物化常量。环境辅助函数是 `_env_int(name, default, env)`（`config/features/_env.py:9`），它接受 `1/true/yes/on` 与 `0/false/no/off/""`，并且从不抛异常。

该注册表当前包含 **95 个 feature 对象——Agent 侧 62 + 基础设施侧 33——通过各包的 `__init__.py` 重新导出，并由 `config/features/__init__.py` 汇总，因此消费方可以从单一位置导入其中一半或整个注册表。消费方代码直接导入常量并索引它（例如 `ITERATION_BUDGET["default_max_iterations"]`）；不存在 `get_feature`/`load_feature` 访问器。`config/__init__.py:38-39` 从 `GATEWAY` 派生出 `API_HOST`/`API_PORT`。

与本文档最相关的常量：

| 配置对象 | 字段 | 值 |
| :--- | :--- | :--- |
| `TASKFLOW_INFRA`（`agent_side/taskflow_infra.py`） | `busy_timeout_ms` | 5000 |
| | `init_wait_timeout_s` | 10.0 |
| | `persist_max_attempts` | 3 |
| | `wait_all_min_poll_interval_seconds` | 0.05 |
| | `wait_all_default_timeout_seconds` | 300.0（弃用兜底值；wait_all 默认 0 = DAG 关键路径） |
| | `wait_all_default_poll_interval_seconds` | 0.5 |
| | `waiting_timeout_hours` | 24 |
| | `max_steps_per_flow` | 20 |
| | `max_flows_per_session` | 20 |
| `MODEL_PRICING`（`infra_side/model_pricing.py`） | `model_pricing_per_m_tokens` | `glm-5` / `deepseek-chat` / `kimi-latest` / `_default` |
| | `budget_warn_threshold` | 0.80 |
| `SUMMARIZATION`（`agent_side/summarization.py`） | `prune_protect_tokens` | 40000 |
| | `prune_min_reduction_tokens` | 5000 |
| | `protected_tools` | `{"memory", "skill_view", "skill_list"}` |
| `MES_MEMORY`（`infra_side/mes_memory.py`） | `busy_timeout_s` / `connect_attempts` | 10.0 / 5 |

## 🏗️ 架构图

```
                    ┌────────────────────────────────────────────────────────┐
                    │              agent/wrapper/ registry                   │
                    │  apply_graph_wrappers() → innermost-first chain:       │
                    │  RepetitionGuardWrapper → ContextLimitGuardWrapper     │
                    └───────────────────────────┬────────────────────────────┘
                                                │ wraps the compiled graph
                          ┌─────────────────────▼────────────────────────┐
                          │                MAIN AGENT                     │
                          │  create_agent + middleware chain             │
                          └───────────────┬──────────────────────────────┘
                                          │
        ┌─────────────────────────────────┼─────────────────────────────────────────┐
        ▼                                 ▼                                         ▼
┌───────────────────┐          ┌──────────────────────┐                 ┌────────────────────────┐
│ taskflow_* tools  │          │  memory tool         │                 │ prompt_builder         │
│ (14, main_only)   │          │  add/replace/remove  │                 │ build_system_prompt    │
└────────┬──────────┘          └──────────┬───────────┘                 └───────────┬────────────┘
         │                                │                                         │
         ▼                                ▼                                         ▼
┌───────────────────┐          ┌──────────────────────┐                 ┌────────────────────────┐
│ TaskFlow store    │          │ MemoryStore (L1)     │                 │ ─ MEMORY/USER snapshot │
│ task_flows (WAL)  │          │  agent/tools/        │                 │ ─ Pending TaskFlows    │
│ state_json DAG    │          │  memory.py           │                 │ ─ Last Session         │
│ + retry/validation│          │                      │                 │                        │
└────────┬──────────┘          └──────────────────────┘                 └────────────────────────┘
         │ dispatch_child()                                                       ▲
         ▼                                                                        │ continuity json
┌───────────────────┐     announce/settle     ┌────────────────────────┐           │
│ child subagent    │ ──────────────────────▶ │ taskflow(action="resume")        │           │
│ sessions          │                         │ (+ token_usage budget) │           │
└───────────────────┘                         └───────────┬────────────┘           │
         │                                                │                        │
         │ drain                                          │                        │
         ▼                                                │                        │
┌──────────────────────────────┐                          │                        │
│ SubagentCompletionDrain      │                          │                        │
│ _backflow_shared_memory      │                          │                        │
└──────────────────────────────┘                          │                        │
         ┌────────────────────────────────────────────────┘                        │
         ▼                                                                         │
┌──────────────────────────────┐    every sweep    ┌───────────────────────────┐   │
│ SUBAGENT SWEEPER             │◀─────────────────▶│ Summarization middleware  │   │
│ _expire_overdue_taskflows    │                   │ prune → summary           │   │
│ _scan_stale_waiting_taskflows│                   │ (+TaskFlow)               │   │
└──────────────────────────────┘                   │                           │   │
                                                   └───────────┬───────────────┘   │
                                                               │ clear_session      │
                                                               ▼                    │
                                                   ┌───────────────────────────┐    │
                                                   │ session_continuity JSON   │────┘
                                                   └───────────────────────────┘
```

编译后的图由 **`agent/wrapper/`** 包包装，该包拥有这些守卫。`agent.wrapper.registry` 暴露一条进程级、有序、可插拔的链（`register_graph_wrapper`、`unregister_graph_wrapper`、`apply_graph_wrappers`、`reset_graph_wrappers`），其 `GraphWrapperFactory` 条目按**最内层优先**应用；默认项先是 `RepetitionGuardWrapper(phantom_stream_guard=True)`，再是 `ContextLimitGuardWrapper(context_window=main_llm_max_tokens)`。流式重复守卫位于 `agent/wrapper/repetition_guard.py`，上下文窗口守卫位于 `agent/wrapper/context_limit.py`。**记忆回流**由 `agent/middlewares/subagent_completion_drain/core.py` 中的 `SubagentCompletionDrainMiddleware` 执行。

## 📚 API 参考

### TaskFlow 工具

| 工具 | 签名 | 返回 |
| :--- | :--- | :--- |
| `taskflow(action="create")` | `(flow_id, description="", initial_state=None, session_id, deadline_hours=None)` | 创建的 id/状态/版本（+ 截止时间） |
| `taskflow(action="run_task")` | `(flow_id, task, label=None, expected_revision=None, depends_on=None, validation_criteria=None, retry_policy=None, session_id)` | 已派发步骤，或带待满足依赖的 `blocked` |
| `taskflow(action="dispatch")` | `(flow_id, step_ids, expected_revision=None, session_id)` | 已派发的 step id + 版本 |
| `taskflow(action="wait_all")` | `(flow_id, poll_interval_seconds=0.5, session_id)` | 整条 flow 的等待报告（自动按关键路径计算超时；跟随自动派发波次与重试替换；完整、停止或超时部分报告）
| `taskflow(action="resume")` | `(flow_id, child_session_key="", result="", expected_revision=None, token_usage=None, validation_criteria=None, auto_dispatch=True, session_id)` | 恢复后的状态、解锁的 id、所有 ready step 自动派发（下游 + 兄弟）、步骤状态计数、标准回显、判别器判定、重试说明 |
| `taskflow(action="complete_step")` | `(flow_id, step_id, result, step_outcome="success", structured_result=None, expected_revision=None, session_id)` | 步骤新状态、解锁的 id、状态计数；先校验 `response_schema`；记录 `executor=main` |
| `taskflow(action="set_waiting")` | `(flow_id, wait_reason="", expected_revision=None, session_id)` | waiting 状态 + 版本 |
| `taskflow_inspect(action="summary")` | `(flow_id, session_id)` | 完整 flow 状态，含等待/截止状态 |
| `taskflow_inspect(action="progress")` | `(flow_id, session_id)` | 完成度 %、分解、进行中步骤、后续步骤、预计剩余 |
| `taskflow(action="budget")` | `(flow_id, action="query", token_budget=None, expected_revision=None, session_id)` | 预算报告，或设置确认 |
| `taskflow_inspect(action="list")` | `(status_filter="active", session_id)` | 本会话面板（`active` / `all` / 状态名） |
| `taskflow(action="finish")` | `(flow_id, summary="", expected_revision=None, session_id)` | 终态 `done`（四道门；evidence_reconciliation 的 Phase 1 账本读取不可读时硬拒绝 `evidence_unavailable`，重放与 Phase 2 fork 为 fail-open） |
| `taskflow(action="replan")` | `(flow_id, reason="", blocked_step_id=None, keep_done=True, auto_dispatch=True, session_id)` | 用目标 + 已完成结果 + 失败原因重新生成**未完成**步骤（已完成/在跑的保留，被改步骤的下游重新 blocked，新的 ready 步骤自动派发，除非 `auto_dispatch=false` 或 step `auto=false`，每流程 ≤ 3 次） |
| `taskflow(action="update_steps")` | `(flow_id, steps, expected_revision=None, auto_dispatch=True, session_id)` | 全量替换步骤列表；依赖已满足的 ready 步骤自动派发，除非 `auto_dispatch=false` 或 step `auto=false` |
| `taskflow(action="plan")` | `(goal, flow_id="", context=None, max_steps=8, session_id)` | 把一个目标分解成依赖有序的新流程；初始 ready 兄弟 step 会自动派发（`auto=false` step 除外） |
| `taskflow(action="fail")` | `(flow_id, reason="", expected_revision=None, session_id)` | 终态 `failed` |
| `taskflow(action="cancel")` | `(flow_id, reason="", expected_revision=None, session_id, rollback_files=True)` | 终态 `cancelled`；所有未完成 step 变 `cancelled`（done 保留）。默认把 flow 期间的文件改动回滚到起点快照（有 flow evidence 时精确回滚，否则整个 shadow 窗口）；`rollback_files=false` 保留文件。已派发的子代理不会被 kill，仍有子代理运行时建议传 `false`（或先 kill/等待） |

### memory 工具动作

| 动作 | 签名 | 返回 |
| :--- | :--- | :--- |
| `add` / `replace` / `remove` | `memory(action, target="memory"\|"user", content, old_text)` | JSON 成功/错误 |

### 关键函数与常量

| 符号 | 位置 | 作用 |
| :--- | :--- | :--- |
| `TaskFlowStatus` / `StepStatus` | `agent/tools/taskflow/config.py:11,21` | 生命周期 / DAG 枚举 |
| `update_flow` | `agent/tools/taskflow/registry/store_sqlite.py` | 乐观锁的会话作用域变更 |
| `get_active_flows_sync` | `agent/tools/taskflow/registry/store_sqlite.py` | 会话作用域活动 flow 读取（SQL `session_id` 过滤） |
| `get_overdue_flows` / `get_waiting_flows` | `store_sqlite.py` | sweeper 查询（刻意跨会话） |
| `deps_satisfied` / `unlock_dependents` | `agent/tools/taskflow/tools/_shared.py:115,153` | DAG 状态转换 |
| `update_flow_with_conflict_retry` | `_shared.py:191` | 绝不丢失已派子 Agent 的持久化 |
| `_expire_overdue_taskflows` | `agent/tools/subagent/registry/sweeper.py:123` | 截止时间执行 |
| `_scan_stale_waiting_taskflows` | `sweeper.py:154` | 空闲检测标记 |
| `_get_taskflow_context_sync` | `agent/middlewares/summarization/core.py:122` | 摘要协调 |
| `_build_taskflow_block` | `workspace/prompt_builder.py:145` | 自动恢复提示词区块 |
| `prune_tool_outputs` | `pub/func/message/tool_output_prune.py:104` | 工具输出单行摘要 |
| `auto_save_on_session_end` | `context_engine/session_continuity.py:117` | 连续性保存钩子 |
| `append_entries` | `agent/tools/memory.py` | 批量追加 `memory` / `user` target（facts 溢出时按使用率淘汰） |
| `get_all_flows_sync` | `agent/tools/taskflow/registry/store_sqlite.py` | 会话面板读取（SQL `session_id` 过滤） |
| `classify_failure` / `should_retry_failure` | `agent/tools/taskflow/tools/_retry.py:56,103` | 失败分类 |
| `plan_settled_retries` / `persist_retry_actions` | `agent/tools/taskflow/tools/_retry.py:218,273` | wait_all 重试规划/持久化 |
| `_backflow_shared_memory` | `agent/middlewares/subagent_completion_drain/core.py:93` | 记忆回流对账 |
| `judge_completion` | `agent/tools/subagent/spawn/completion_judge.py` | 统一 subagent 完成门（确定性事实核实 + 辅助 LLM `done` / `continue`） |
| `collect_evidence_summary` | `agent/tools/taskflow/evidence_collector.py:22` | 判别器提示词证据摘要 |
| `apply_graph_wrappers` | `agent/wrapper/registry.py:69` | 可插拔图包装链 |

### step 挂载 skill（`skills`）

step 可以声明 `skills: ["browser", "code-wiki"]`。dispatch 时系统会把每个具名技能的 SKILL.md —— 用与 cron 相同的 `[IMPORTANT: The user has invoked the "X" skill…]` 头部包起来 —— prepend 到该 step 的 task 文本之前，于是**子代理**直接拿到技能指令，主代理不必为了转述先在自身上下文里 `skill_view` 一遍（也不再经一轮 LLM 转述）。组装顺序为：技能 → step task → `## Upstream Results` → 输入参数 → judge 反馈。绑定已失效（技能被删或改名）时记日志并跳过：step 照常 dispatch（fail-open）。prepend 位于共享的 task 文本构造器内，因此所有 dispatch 路径（dispatch / run_task / resume / auto-dispatch / retry）都会带上它。`taskflow(action="plan")` 的规划器可以产出该字段，`taskflow(action="update_steps")` 可给已有 step 追加或修改。加载会为该技能的使用计数 +1（curator 可见其为活跃），拼装后的提示还会经过与 cron 相同的「仅告警」注入扫描。

### 合成聚合（`aggregate_deps`）

`taskflow(action="run_task", aggregate_deps=true)` 标记一个合成步骤，其依赖结果会以 `## Upstream Results` 区块追加到派发任务中。`build_task_with_dep_results(step, steps, results)` 按 `depends_on` 顺序，将每个依赖的 `child_session_key` 与 flow 的 `{child_session_key, result, result_hash}` 记录匹配；结果缺失时回退为 `no result recorded` 占位符。聚合会在每次重派时从稳定结果重新推导，因此已存储的步骤任务永不被改写；省略该标志则保持旧有派发文本不变。**join 步骤**（`depends_on` 长度 >= 2）在 `TASKFLOW_INFRA["join_handoff_enabled"]` 开启时（默认开启）自动追加该 handoff，除非显式设置 `"aggregate_deps": false`。注入区块是有上限的：每个依赖最多 `aggregate_result_per_dep_max_chars`（4000）字符、整块最多 `aggregate_result_total_max_chars`（16000）字符，按 `depends_on` 顺序做 water-filling 分配；超限文本做 head+tail 裁剪并带可见标记说明裁掉多少（接收方是子代理，自身读不到 flow 的 results），未超限的结果与旧文本逐字节相同。

## 🧪 测试

TaskFlow 测试位于 `tests/agent/tools/taskflow/`（四十八个 `unit` 测试文件加一个共享的 `conftest.py`）：

| 测试文件 | 覆盖内容 |
| :--- | :--- |
| `test_store_sqlite.py` | CRUD、版本自增、乐观并发冲突、WAL、同步访问器、active/waiting/terminal 过滤 |
| `test_step_graph.py` | `deps_satisfied`、`mark_step_done`、`unlock_dependents`、旧状态推导、自依赖保护 |
| `test_summary_dag.py` | `taskflow_inspect(action="summary")` 的 DAG 渲染 |
| `test_resume_dag.py` | 恢复标记 done、解锁后继、部分完成、幂等空操作 |
| `test_taskflow_resume_all_ready.py` | resume 扫描全 flow：解锁的下游 + 一直 ready 的兄弟、关闭开关、不重复 spawn、部分失败 |
| `test_taskflow_plan_auto_dispatch.py` | plan 自动派发初始 ready 集、依赖 step 保持 blocked、开关关闭、fail-open、finish dag_completeness 兜底 |
| `tests/agent/middlewares/test_taskflow_reminder_ready.py` | spawn 失败/blocked attention 与冷却、可调用冷却、就绪过滤 |
| `test_taskflow_tools.py` | 跨重启的完整 create→run→resume→finish、冲突、终态转换 |
| `test_taskflow_dispatch.py` | 批量派发、全有或全无校验、批次中途失败的持久化 |
| `test_dag_e2e.py` | 跨进程重启的完整并行 DAG flow |
| `test_conflict_persistence.py` | 冲突后已派子 Agent 的持久化、重试耗尽 |
| `test_taskflow_wait_all.py` | 跨自动派发波次的整条 flow 等待、超时部分报告、无关的存活子 Agent |
| `test_run_task_dag.py` | 阻塞注册、满足后派发、未知依赖错误 |
| `test_taskflow_progress.py` | 完成度/分解/后续步骤/预计剩余/waiting |
| `test_token_budget.py` | token 聚合、成本计算、预算查询/设置/警告/超限 |
| `test_deadline.py` | `deadline_hours`、摘要渲染、sweeper 过期 |
| `test_idle_detection.py` | active/stale 等待状态、sweeper 标记、存活子 Agent 跳过 |
| `test_retry_policy.py` | 策略校验、失败分类、重新派发、耗尽 |
| `test_validation.py` | 标准存储、判别器判定（`done`/`failed`）、覆盖、失败开放 |
| `test_completion_judge.py` | CompletionJudge 响应解析、硬矛盾 FAILED、失败开放降级为 `done`、提示词组装 |
| `test_resume_with_judge.py` | `taskflow(action="resume")` + 判别器：done/failed、重试反馈注入、预算耗尽、on_judge_error |
| `test_evidence_collector.py` | 面向判别器提示词渲染证据摘要；staleness 由更晚的 `stale` 行推导 |
| `test_finish_gate.py` | 完成门 dag_completeness / unresolved_steps / evidence_reconciliation：DAG 完整性、blocked 步骤、失败/stale 证据 |
| `test_chain_smoke.py` | 判别器 → 重试反馈 → goal loop → 完成门的集成冒烟（stub 辅助 LLM） |
| `test_taskflow_list.py` | 会话面板渲染、状态过滤、最后活动时间戳 |
| `test_index_audit.py` | SQLite 索引升级路径与查询计划审计 |
| `test_update_steps.py` | 步骤列表全量替换：增删/重写/重排与 dispatched/done 安全规则 |

跨领域测试套件：`tests/agent/middlewares/test_lt5_memory_backflow.py`（完成排空时的记忆对账）、`tests/agent/middlewares/test_subagent_completion_drain_reminder.py`（完成载体校验门控）、`tests/agent/middlewares/test_completion_drain_gate.py`（无条件的程序化门控）、`tests/agent/tools/subagent/test_completion_judge.py` + `test_goal_loop.py`（完成判别器与有界 goal loop）、`tests/agent/tools/test_evidence_auto_record.py` + `test_evidence_stale.py` + `tests/agent/tools/pub_base/test_evidence_ledger.py`（证据记录、stale 事件、账本视图）、`tests/context_engine/test_session_continuity.py`（连续性保存/提示词）、`tests/agent/middlewares/test_plan_continuation.py`（回合结束续跑）、`tests/pub/func/message/test_tool_output_prune.py`（单行摘要）、以及 `tests/workspace/test_prompt_builder_taskflow.py`（待处理流程的提示词注入）、`tests/server/test_session_project.py`（项目目录绑定：挂起/晋升、启动预热）以及 `tests/server/test_project_files.py` + `tests/agent/tools/test_session_project_root.py`（文件浏览器的 `resolve_within` 门禁在工具边界上重跑）。

用标准的 uv/pytest 工具只跑这一区块：

```bash
uv run pytest tests/agent/tools/taskflow -q
uv run pytest tests/context_engine/test_session_continuity.py -q
uv run pytest tests/pub/func/message/test_tool_output_prune.py -q
```

要跑完整的进程隔离套件，使用 `uv run python tests/run_tests_split.py`（Group A 跑 `unit` 文件，Group B 跑 `module`/`integration` 文件）。

## ⚠️ 已知局限

- **`done` 本身不等于成功。** 步骤的 `done` 表示「结果已注入，且该步骤配置的质量门全部通过」；未配置任何期望（`response_schema`、`judge_criteria`/`validation_criteria`、`retry_policy`）时退化为「已注入结果」，因此报告错误的子 Agent 仍可能落到 `done` 并解锁后继。声明期望——或声明 `step_outcome="failure"`——闭环就会接住它：`failed` / `skipped` / `cancelled` 已是真实的步骤状态，失败永不解锁依赖者，`taskflow(action="finish")` 也不会在有未解决步骤时完成流程。
- **`taskflow(action="wait_all")` 按设计等待整条 flow。** 它会等待给定 flow 没有已派发步骤剩余（跟随自动派发波次与重试替换）、进入终态或超时；仍然只轮询该 flow 的子会话，未知/已清理的 run 计入已落定。不存在“等待所有活动 flow”的全局原语。
- **空闲检测是提示性的。** sweeper 会把 `stale_detected_at` / `stale_child_session_key` 写入 `wait_json`，但从不自动把过期 `waiting` flow 置为失败；需要人或模型对该标记采取行动。
- **压缩前落盘处于潜伏状态。** `Summarization` 的生产实例（主 Agent 与子 Agent）未传入 `memory_store` / `llm_factory`，因此在某个调用点接线之前落盘不会运行；代码已实现并有测试，但目前不生效。
- **连续性依赖渠道。** `build_continuity_prompt` 同时需要 channel id 与 chat id，因此没有渠道绑定的会话拿不到连续性区块。存储是磁盘上按 key 划分的 JSON，而不是数据库。
- **三处重复的活动 flow 扫描。** `prompt_builder._build_taskflow_block`、`summarization._get_taskflow_context_sync` 与 `session_continuity._get_active_taskflow_ids_sync` 各自独立实现了同一查询；必须保持同步。
- **注册表规模是 95。** 配置注册表包含 95 个 feature 对象（Agent 侧 62 + 基础设施侧 33）；基础设施侧契约测试覆盖其中 21 个（GATEWAY 加 20 个数据驱动用例），遗漏了 `DESKTOP_AGENT`、`MODEL_PRICING`、`HTTP_CLIENT` 与 `FILE_BROWSER`、`TRAJECTORY`、`SESSION_DIRS`、`WEB_SEARCH_CONFIG`、`MODEL_DOWNLOADS`、`LOCAL_DAEMONS`、`LOGS`、`WS_RATE_LIMIT` 和 `WASM_PLUGINS`（其默认值由专门的测试或各 feature 自己的测试套件覆盖）。
- **包导出缺口。** `agent/tools/taskflow/__init__.py` 只重新导出十一个名字；`taskflow(action="dispatch")` 与 `taskflow(action="wait_all")` 可通过 `build_taskflow_tools()` 获取，但被包 `__all__` 遗漏。
- **TaskFlow 区块仅限 LLM 提示词。** LLM 失败时使用的确定性回退摘要不包含 `## Current TaskFlow State`。
- **Token 记账由调用方提供。** 只有当 `taskflow(action="resume")` 收到 `token_usage` 字典时才计算成本；未提供时注入的步骤贡献零 token 与零成本。
- **有标准时结果校验由判别器执行。** 携带标准的步骤在恢复时由 TaskFlow 决策模型的步骤判别器（`TASKFLOW_LLM_*`，未配置时回退辅助 LLM）审查：`retry` 会在步骤自身重试预算内重新派发；`block`（或预算耗尽）会把步骤标记为 `blocked`。判别器失败开放，因此模型报错或响应无法解析时降级为 `pass`——并不存在“结果一定满足标准”的硬保证，只有在步骤被接受前的一次尽力而为判定。
- **重试分类基于文本。** `classify_failure` 是对结果文本的子串启发式：措辞不在模式表内的失败（或被否定措辞掩盖的真实失败）不会触发重试，而空的 `retry_on` 会重试所有可分类失败。`taskflow(action="wait_all")` 无法对没有结果文本的死亡子 Agent 分类，因此只要预算尚存它就会消耗重试预算。
- **`taskflow_inspect(action="list")` 是会话作用域的。** 不存在全局跨会话面板：所有读取都在 SQL 层按所属 `session_id` 过滤，因此一个会话无法枚举另一个会话的 flow。隔离前写入的行（`session_id = ''`）对会话读取不可见，但 sweeper 的跨会话截止/空闲扫描仍能看到它们。
- **知识存储以计划身份为键，而非计划名。** 访问由归属校验把关（`ownership.is_plan_associated()`：本会话的 `plan_ref`、todo 的 `plan_ref`，或 `session_ids` 含本会话的 boulder work），存储目录由规范化计划路径派生——`workspace/knowledge/plans/<plan_key>/`，其中 `plan_key = sha1(相对仓库根的路径)[:12]`，目录内的 `meta.json` 记录可读的 `plan_name` / `plan_ref`。**计划文件不同**的同名计划在两个会话中**物理隔离**（各自写自己的 key 目录）；通过 boulder `session_ids` 协同**同一计划文件**的会话解析出同一路径，共享同一目录。计划文件无法解析的会话写入兜底身份 `session-<sha1(session_id)[:8]>`（全 id 哈希让前 8 字符相同的会话 id 不再相撞）。旧的名称为键目录保持可读；写入总是落在 key 目录；`clear_session` 删除本会话私有身份目录，保留与其他会话共享的计划。子 Agent 边界依旧绝对——`knowledge` 是 `main_only`。 子代理的 handoff 确定性地喂给这个存储：每个子 run 保存 5 字段 handoff（`run.completion.handoff`），plan 抽取按**当前** plan 快照过滤 run（cancelled/superseded 分支剔除、`resolved_position` 重映射），把逐层树深度优先扁平化，并在抽取 LLM **之前**写入 `handoff-tree.json`（LLM 综合中断也不丢原始数据）；task/plan 级知识新增 `hard_constraints` / `failed_branches_tree` / `success_steps`（plan 级 `aggregate_success_steps`），子代理的 `SummaryDoc` 以按深度递增的预算把 `failed_branches` / `success_steps` 带过压缩。
