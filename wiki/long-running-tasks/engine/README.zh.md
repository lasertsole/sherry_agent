# 🧩 TaskFlow 引擎 — DAG、重试、预算、截止时间与面板

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> [Long-Running Tasks](../README.zh.md) 的一部分：持久化 DAG 引擎、步骤重试策略、Token/成本预算、截止时间、结果校验、进度报告、空闲检测与会话面板。

---

## 🧩 TaskFlow DAG 引擎

### 状态枚举（`agent/tools/taskflow/config.py`）

```python
TABLE_NAME = "task_flows"          # config.py:5
INITIAL_REVISION = 1               # config.py:8

class TaskFlowStatus(StrEnum):     # config.py:11
    RUNNING = "running"
    WAITING = "waiting"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

class StepStatus(StrEnum):         # config.py:21
    BLOCKED = "blocked"
    READY = "ready"
    DISPATCHED = "dispatched"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"

TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled"})   # config.py:35
```

### 表结构（`agent/tools/taskflow/registry/store_sqlite.py`）

```sql
CREATE TABLE IF NOT EXISTS task_flows (
    flow_id TEXT PRIMARY KEY,
    state_json TEXT NOT NULL,
    wait_json TEXT,
    expected_revision INTEGER NOT NULL,
    status TEXT NOT NULL,
    child_session_key TEXT,
    total_tokens INTEGER DEFAULT 0,
    total_cost REAL DEFAULT 0.0,
    token_budget INTEGER DEFAULT 0,
    deadline_ts REAL,
    session_id TEXT NOT NULL DEFAULT '',
    resumed_from TEXT,
    superseded_by TEXT,
    terminal_reason TEXT,
    updated_at REAL
);
```

DAG 本身（`steps[]`、`results[]`、`depends_on`、`creator_session_key`）完全存放在 `state_json` 中——新增 DAG 字段无需迁移表结构。token/成本/截止时间列位于当前 `_CREATE_TABLE_SQL` schema。`session_id` 是隔离列（由 `idx_taskflow_session_status` 索引）：创建时写入，之后每次读取/变更都按它过滤（`WHERE flow_id = ? AND session_id = ?`、`WHERE session_id = ? AND status IN (…)`）。WAL 模式每个进程只切换一次，且每条语句之前都会执行 `PRAGMA busy_timeout = 5000`（`agent/tools/pub_base/sqlite_store.py:79-139`）。

### 步骤状态机

```
blocked ──(依赖满足)──▶ ready ──(派发)──▶ dispatched ──(恢复)──▶ done
```

| 状态 | 含义 | 由谁设置 |
| :--- | :--- | :--- |
| `blocked` | 子 Agent 无法推进：至少有一个 `depends_on` 尚未 `done`（不生成子 Agent），**或**该步骤的结果未被证明（`step_outcome="blocked"` / CompletionJudge 的 `failed` 判定）；下游保持 blocked | `taskflow(action="run_task")` / `taskflow(action="resume")` / `taskflow(action="update_steps")` |
| `ready` | 所有依赖已满足，等待派发 | 注册时，或恢复后的 `unlock_dependents` |
| `dispatched` | 已派发一个分离的子会话；记录 `child_session_key` 与 `dispatched_at` | `taskflow(action="run_task")` / `taskflow(action="dispatch")` |
| `done` | 已由 `taskflow(action="resume")` 注入结果 | `taskflow(action="resume")` |
| `failed` | 确定性失败（`step_outcome="failure"`，或 schema/判官重试预算耗尽）；其依赖者保持 `blocked` | `taskflow(action="resume")` |
| `skipped` | 声明跳过，或某个依赖被跳过/取消；向下游级联 | `taskflow(action="resume")` / `unlock_dependents` |
| `cancelled` | 流在该步骤完成前被取消 | `taskflow(action="cancel")` |

`done` 的含义是**“已注入结果”**，而不是“子 Agent 成功”（参见[已知局限](../README.zh.md#-已知局限)）。没有 `status` 字段的旧步骤会被推导：带 `child_session_key` 的步骤视为 `dispatched`，否则视为 `ready`（`_shared.py:85`，`step_status`）。

### `depends_on` 语义

`deps_satisfied(step, steps)`（`_shared.py:99`）为真，当且仅当每个 `depends_on` id 都存在于当前步骤列表中**且**为 `done`。缺失/为空的 `depends_on` 视为自然满足。未知的依赖 id 永远不满足，而**自依赖永远不满足**——因此自引用步骤会安全地保持阻塞，而不会陷入解锁死循环。`unlock_dependents(steps)`（`_shared.py:137`）对列表只做**单遍扫描**，从结构上杜绝了依赖环导致死循环。`taskflow(action="run_task")` 会在任何派发或状态变更**之前**拒绝未知的依赖 id。

### 工具族（3 个分组工具）

模型面是三个分组分发器（`taskflow`、`taskflow`、`taskflow_inspect`），底下是 16 个 `async` 模块函数。模块函数仍以 `@tool("taskflow_…")` 装饰，并由 `build_taskflow_tools()` 统一打上 `metadata={"scope": "main_only"}` 和 `handle_tool_error=True`；只有主 Agent 可以管理共享 flow 状态，子 Agent 工具策略会无条件丢弃整个工具族。

| 工具 | 用途 |
| :--- | :--- |
| `taskflow(action="create")` | 在版本 1 创建 flow；可选设置 `deadline_hours` |
| `taskflow(action="run_task")` | 注册一个步骤（可选 `validation_criteria` / `retry_policy`）并派发（或记录为 `blocked`） |
| `taskflow(action="dispatch")` | 全有或全无地批量派发多个就绪步骤 |
| `taskflow(action="update_steps")` | 全量替换 steps 列表（增/删/重排/改 task 或 depends_on；dispatched/done 安全规则；孤儿 child 警告；ready 步骤自动派发，除非 `auto_dispatch=False`） |
| `taskflow(action="wait_all")` | 整条 flow 有界等待，直到没有已派发步骤剩余（跟随自动派发波次并自动重试策略步骤） |
| `taskflow(action="resume")` | 幂等地注入子结果、解锁后继步骤、聚合 token（感知失败重试 + CompletionJudge 判定） |
| `taskflow(action="set_waiting")` | 带上原因把 flow 置为 `waiting` |
| `taskflow_inspect(action="summary")` | 只读回读（也是冲突后的重读手段） |
| `taskflow_inspect(action="progress")` | 人类可读的进度/完成度报告 |
| `taskflow(action="budget")` | 查询或设置 token/成本预算 |
| `taskflow_inspect(action="list")` | 本会话面板（`active` / `all` / 状态名） |
| `taskflow(action="finish")` / `taskflow(action="fail")` / `taskflow(action="cancel")` | 终态转换 |

```python
# agent/tools/taskflow/tools/taskflow_run_task.py:40
async def taskflow_run_task(
    flow_id: str,
    task: str,
    label: str | None = None,
    expected_revision: int | None = None,
    depends_on: list[str] | None = None,
    validation_criteria: str | None = None,
    retry_policy: dict | None = None,
    session_id: SessionId = "",
) -> str
```

### 派发——`taskflow(action="dispatch")` 批量语义

`taskflow(action="dispatch", flow_id, step_ids, expected_revision=None, session_id="")`（`taskflow_dispatch.py:36`）在生成任何子 Agent **之前**校验**每一个** id。当步骤状态为 `ready`，或 `blocked` 但依赖已满足时，它就是可派发的。未知 id、重复 id，或已经 `dispatched`/`done` 的步骤，都会整体拒绝该次调用且不产生任何派发。成功后，步骤通过共享的 `_dispatch.dispatch_child` 接缝（`_dispatch.py:10`）**并发**派发（上限 `TASKFLOW_INFRA["max_parallel_dispatch"]`），并在**一次** `update_flow` 调用中持久化。单个 spawn 失败不再中止兄弟步骤：成功的子 Agent 会被持久化，错误信息同时列出失败与已派发的 step id。flow 级别的 `child_session_key` 刻意不被改动——每个步骤自己的 child key 才是权威。`taskflow_plan` 的初始 ready 集走同一路径，resume 的全 ready 波次共用同一 flow 锁与校验。

`taskflow_plan` 的规划器提示词默认把验证/测试类工作并入相邻的实现步骤，只有需要独立角色或隔离环境时才单列验证步骤；简单检查留在实现步骤或由主 Agent 自行验证。

### 合成——`aggregate_deps`

步骤可在 `taskflow(action="run_task")` 上设置 `aggregate_deps=true`（存为步骤的 `aggregate_deps` 字段）以启用依赖结果聚合。派发时 `_shared.build_task_with_dep_results(step, steps, results)` 会在任务文本后追加一个 `## Upstream Results` 区块：按 `depends_on` 顺序，为每个依赖生成一个 `### <dep_id>` 段落，并用依赖的 `child_session_key` 在 flow 的 `{child_session_key, result, result_hash}` 记录中查找其结果。没有记录结果的依赖会写入 `no result recorded` 占位符，而不是抛错。

该标志为**可选加入（opt-in）**：不设置时，派发的任务与旧有纯文本逐字节一致，且已存储的 `step["task"]` 永不被改写。每条重派路径都会从稳定的依赖结果重新推导聚合，因此批量派发、CompletionJudge 的 `failed` 重试以及重试策略路径（`taskflow(action="resume")` + `taskflow(action="wait_all")`）都会复现相同的聚合文本。

### 更新——`taskflow(action="update_steps")` 全量替换

`taskflow(action="update_steps", flow_id, steps, expected_revision=None, auto_dispatch=True, session_id="")`（`taskflow_update_steps.py:191`）全量替换 flow 的 steps 列表（对 TaskFlow 而言类似 `todo`）：存储的 DAG 就是你传入的列表，因此可以增、删、重排步骤，或重写其 `task`/`depends_on`。安全规则：`step_id` 必须唯一；每个 `depends_on` 必须引用新列表内存在的 id（禁止自依赖）；`dispatched` 步骤保留其 `child_session_key`，不可降级为 `ready`/`blocked`；`done` 步骤不可修改 task/depends_on/status；新增步骤必须为 `ready`/`blocked`，依赖已满足的 ready 步骤会在更新后自动派发，除非 `auto_dispatch=False` 或 step `auto=false`（用 `taskflow(action="dispatch")` 重试失败 spawn 或派发被保留/检查点的步骤）；终态 flow 拒绝该调用。删除仍在运行的 `dispatched` 步骤会成功，但返回非阻塞的 `Warning:`（含 child key）——请先 kill 该 child，或用 `taskflow(action="wait_all")`/`taskflow(action="resume")` 让它落定。并发沿用同一乐观锁：`expected_revision` 不匹配时返回最新 revision，供重读后重试。

### 等待——`taskflow(action="wait_all")` 的整个 flow

`taskflow(action="wait_all", flow_id, poll_interval_seconds=0.5, session_id="")` 等待**整条 flow** 停下来（默认按配置的最大 spawn 深度计算 DAG 关键路径：每步 `step_timeout_seconds` 或最大深度子树预算加 30 秒开销，串行累加、并行取最大；显式 timeout 被钳制在仅深度 1 关键路径下限与默认最大深度上限之间；模型面 schema 隐藏并丢弃 `timeout_seconds`，主 Agent 无法缩短）：跟随每个自动派发的下游波次与重试替换，直到没有已派发步骤剩余、flow 进入终态或到达超时。它**只**轮询记录在*当前* flow 的 `dispatched` 步骤上的子会话，因此无关的后台子 Agent 永远不会阻塞返回。未知或已被清理的 run 会被视为已落定（永不挂起）。轮询间隔被夹紧到 `TASKFLOW_INFRA["wait_all_min_poll_interval_seconds"]`（0.05 秒）。超时后返回部分报告并要求再次调用 `wait_all`；若已落定的子 Agent 仍显示 `dispatched`，调用方可对它调用 `taskflow(action="resume")`。`auto: false` 的 READY 步骤是手动审查检查点：自动派发不会启动它，报告会把它标为 `Manual dispatch checkpoint` 供显式派发。它刻意**不**复用 `sessions_yield`，后者只在请求方会话的全部子 Agent 落定时才触发。

### 乐观锁

每一次变更都走 `UPDATE … WHERE flow_id = ? AND expected_revision = ?`，并把版本号恰好加 1（`store_sqlite.py:393-406`）。匹配到零行即表示冲突：

```python
# FlowConflictError 消息（store_sqlite.py:177）
"TaskFlow '<id>' revision conflict: expected_revision=2 but latest revision=3;
 re-read with taskflow_inspect(action="summary") and retry with expected_revision=3"
```

当子 Agent **已经派发**但写入竞争失败时，`update_flow_with_conflict_retry()`（`_shared.py:191`）会重新读取最新的 flow，通过 `build_state` 回调重建状态，并最多重试 `PERSIST_MAX_ATTEMPTS = 3` 次。若 flow 已消失或变为终态，或重试耗尽，它会返回一个列出所有已派发 `child_session_key` 的错误，并指示调用方**按 key 回收，绝不重新派发**。

## 🔁 步骤重试策略

步骤可以携带一个声明式的 `retry_policy`，让失败的子 Agent 被自动重新派发，而不是被直接当成本步骤的最终结果。策略、计数器与替换子会话 key 全部存放在 `state_json` 中（无需迁移表结构），重试辅助函数位于 `agent/tools/taskflow/tools/_retry.py`。

```python
# retry_policy on a step (stored by taskflow(action="run_task"))
{"max_retries": 2, "retry_delay_seconds": 30.0, "retry_on": ["timeout", "rate_limit"]}
```

| 字段 | 类型 | 默认值 | 含义 |
| :--- | :--- | :--- | :--- |
| `max_retries` | 非负整数 | `0` | 最大**重新**派发次数 |
| `retry_delay_seconds` | 非负数值 | `60.0`（`DEFAULT_RETRY_DELAY_SECONDS`） | 每次重新派发前休眠的退避时长 |
| `retry_on` | `list[str]` | `[]` | 触发重试的失败类型；为空表示所有可分类失败 |

`validate_policy()`（`_retry.py:120`）会在 `taskflow(action="run_task")` 阶段拒绝格式非法的策略——非 dict 策略、负数/非整数 `max_retries`、负数/非数值 `retry_delay_seconds`，或不是字符串列表的 `retry_on`——在任何派发或写入之前返回 `Error:` 字符串。在恢复时，缺失/非法的已存策略会退化为 `None`（`normalize_policy`），从而回退为无重试行为，而不是让该次调用失败。

`retry_count`（存放在步骤上，默认 `0`）统计的是**重新派发**次数，从不统计最初那次派发：第一个子 Agent 运行时为 `0`，生成第一个替换子 Agent 后为 `1`。只要 `retry_count < max_retries` 就允许重试（`retries_remaining`，`_retry.py:95`）。`apply_redispatch()`（`_retry.py:170`）就地改动步骤——写入新的 `child_session_key`、`dispatched_at`、`status = dispatched`，并递增 `retry_count`。

### 失败分类

`classify_failure(result)`（`_retry.py:56`）是一个基于**结果文本的启发式**分类器。它先把文本转为小写，剥离字面上包含失败词但实际表示成功的措辞（`_NEGATED_FAILURE_PHRASES`，例如 `"no error"`、`"error-free"`），然后返回第一个匹配的有序桶：

| 分类类型 | 触发子串 |
| :--- | :--- |
| `timeout` | `timeout`、`timed out`、`time limit` |
| `rate_limit` | `rate limit`、`rate_limit`、`429`、`too many requests` |
| `error` | `error`、`failed`、`failure`、`exception`、`traceback`、`aborted`、`crashed` |

干净的结果永不重试。当 `retry_on` 非空时，只有匹配的分类类型才重试；当它为空时，任何可分类失败都会重试（`should_retry_failure`，`_retry.py:103`）。

### 两条自动重新派发路径

| 入口 | 触发条件 | 行为 |
| :--- | :--- | :--- |
| `taskflow(action="wait_all")` | 被轮询的子 Agent **死亡**落定且无结果 | `plan_settled_retries()` 在预算尚存时对每个落定步骤重新派发一次，否则以失败说明结果把它标记为 `done` |
| `taskflow(action="resume")` | 注入的结果文本**可分类为失败**且被 `retry_on` 允许 | 生成替换子 Agent、记录该失败结果，并让步骤在新子 Agent 上保持 `dispatched` |

- **`taskflow(action="wait_all")`** 在每一波落定后调用 `_retry_settled_steps()`（`taskflow_wait_all.py:117`）。没有策略的步骤不产生任何动作（旧 flow 保持逐字节一致的输出）；结果已被注入的子 Agent 会被跳过。每个落定步骤在每波执行一次重试决策——生成并记录替换子 Agent，同一个整条 flow 等待循环会在同一 deadline 内继续轮询它，直到预算耗尽。工具内部不存在后台重试循环。替换子 Agent 通过 `persist_retry_actions()`（`_retry.py:254`）持久化，它借助 `update_flow_with_conflict_retry()` 把计划重新应用到刚读取的步骤列表上，因此并发写入者无法丢弃已生成的替换子 Agent。
- **`taskflow(action="resume")`** 在把步骤标记为 done 之前检查其策略（`taskflow_resume.py:122-144`）。遇到可重试失败时，它先休眠 `retry_delay_seconds`，再生成替换子 Agent；步骤在新子 Agent 上保持 `dispatched`。若替换子 Agent 的生成本身抛异常，步骤会带着失败结果保持 `done`，响应中携带一条列明该异常的 `retry:` 说明。

### 耗尽与失败说明

当 `retry_count` 达到 `max_retries` 时，`plan_settled_retries()` 会发出 `exhausted` 动作而非重新派发。步骤被标记为 `done`，并追加一条携带 `retry_exhausted: True` 的失败说明结果，由 `exhausted_note()` + `failure_result_record()` 生成（`_retry.py:178-196`）：

```
retry budget exhausted: step step-4 child agent:main:session:... settled without a
result after 2 retry/retries (max_retries=2); marked done by taskflow(action="wait_all")
```

耗尽的步骤需要显式决策——恢复该失败说明，或让 flow 失败。`wait_all` 与 `resume` 两条路径都遵守 resume 的幂等契约：失败说明携带 `result_hash`，因此重复投递的落定结果绝不会被记录两次。

## 🪙 Token / 成本预算

`taskflow(action="budget")`（`taskflow_budget.py:10`）同时是查询器与设置器：

```python
@tool("taskflow_budget")
async def taskflow_budget(
    flow_id: str,
    action: str = "query",           # "query" | "set"
    token_budget: int | None = None,
    expected_revision: int | None = None,
) -> str
```

- **`query`** 报告 `total_tokens`、`total_cost`、预算、剩余 token，以及状态：当 `total_tokens >= budget` 时为 `EXCEEDED`；当用量 ≥ `MODEL_PRICING["budget_warn_threshold"]`（0.80）时为 `WARNING`；否则为 `ok`。未设置预算时，百分比会报告为未设置。
- **`set`** 要求 `token_budget` 为正整数，拒绝终态 flow，并通过乐观锁写入（传入 `expected_revision` 可快速失败）。

当调用方传入 `token_usage` 时，开销在 `taskflow(action="resume")` 中聚合（`taskflow_resume.py:108-122`）：

```python
token_usage={"input_tokens": 1200, "output_tokens": 800, "model_name": "deepseek-chat"}
```

该工具惰性导入 `from config.features import MODEL_PRICING`，在 `MODEL_PRICING["model_pricing_per_m_tokens"]` 中查找模型（回退到 `_default`），并计算：

```
total_tokens = existing_total_tokens + input_tokens + output_tokens
cost_delta   = input_tokens  * pricing["input"]  / 1_000_000
             + output_tokens * pricing["output"] / 1_000_000
total_cost   = round(existing_total_cost + cost_delta, 6)
```

`MODEL_PRICING` 位于 `config/features/infra_side/model_pricing.py`：

| 模型 | 输入（美元 / 100 万 token） | 输出（美元 / 100 万 token） |
| :--- | :--- | :--- |
| `glm-5` | 0.5 | 1.5 |
| `deepseek-chat` | 0.14 | 0.28 |
| `kimi-latest` | 0.55 | 2.19 |
| `_default` | 0.5 | 1.5 |

`budget_warn_threshold` = `0.80`。

## ⏰ 任务截止时间

`taskflow(action="create")` 接受可选的 `deadline_hours`（`taskflow_create.py:17`）：

```python
@tool("taskflow_create")
async def taskflow_create(
    flow_id: str,
    description: str = "",
    initial_state: dict | None = None,
    session_id: Annotated[str, InjectedState("session_id")] = "",
    deadline_hours: float | None = None,
) -> str
```

当 `deadline_hours` 为正时，工具会把 `deadline_ts = time.time() + deadline_hours * 3600` 存入 `deadline_ts` 列。`taskflow_inspect(action="summary")` 会渲染截止时间，并在过期后标记为 `EXCEEDED`。真正的执行者是后台 **sweeper**（`agent/tools/subagent/registry/sweeper.py`），它在每个扫描周期运行 `_expire_overdue_taskflows()`（`sweeper.py:123`）：

```python
overdue = await taskflow_store.get_overdue_flows(time.time())
for flow in overdue:
    state["failure_reason"] = "Deadline exceeded: " + time.strftime("%Y-%m-%d %H:%M", ...)
    update_flow(flow_id, flow["expected_revision"], state=state, status=TaskFlowStatus.FAILED.value)
```

超期的 flow 会被标记为 `failed`；查询会自动排除已经是终态的 flow，而每个 flow 的异常都会被记录并吞掉，因此单条坏数据不会中断整个扫描。

## ✅ 结果校验

步骤可以携带自然语言的**验收标准**，两个工具都接受 `validation_criteria`：

```python
# agent/tools/taskflow/tools/taskflow_run_task.py:40
async def taskflow_run_task(
    flow_id: str,
    task: str,
    label: str | None = None,
    expected_revision: int | None = None,
    depends_on: list[str] | None = None,
    validation_criteria: str | None = None,     # stored on the step
    retry_policy: dict | None = None,           # (see above)
    session_id: SessionId = "",
) -> str
```

`taskflow(action="run_task")` 会把去空白后非空的 `validation_criteria` 存到步骤上（`blocked` 与 `dispatched` 两条写入路径都如此）；恢复时，携带标准的步骤消费 CompletionJudge 判定（`run.completion.judge_verdict` / `judge_feedback`）：`done` 通过，`failed` 按 `COMPLETION_JUDGE["max_retries"]` 重试，缺失 / `continue` / `drifted` 按 `COMPLETION_JUDGE["on_judge_error"]` 处理。不再有独立的步骤级 LLM 判官。整条门的栈——失败分类器、Tier 1 schema 门、确定性 `verify_step_evidence` 检查、`step_outcome` 优先级，以及 `done` 到底是什么含义——统一记录在[判断门](../gates/README.zh.md)。


## 📊 进度报告

`taskflow_inspect(action="progress")`（`taskflow_progress.py:22`）是一个只读报告，包含完成度百分比、状态分解、后续步骤和预计剩余时间：

```python
@tool("taskflow_progress")
async def taskflow_progress(flow_id: str) -> str
```

输出形态：

```
Progress Report: <flow_id>
  Status: running
  Description: <前 80 个字符>
  Completion: 3/5 steps (60%)
  Breakdown: done=3 · dispatched=1 · ready=0 · blocked=1
  Next steps:
    → [step-4] <任务，前 60 个字符>
    ⊘ [step-5] <任务，前 60 个字符>
  Est. remaining: ~12.5 minutes (based on 3 completed steps)
  Waiting on: <等待原因>              # 仅在 flow 处于 waiting 时出现
  Results injected: 3                  # 仅在存在结果时出现
```

状态图标为 `done=✓`、`dispatched=→`、`ready=○`、`blocked=⊘`（`taskflow_progress.py:14`）。仅当至少有**两个** `done` 步骤带有 `dispatched_at` 时间戳时才会给出估算；它取各次派发时间戳之间的平均间隔，再乘以剩余步骤数。没有任何步骤的 flow 会返回 `Progress: flow_id=…, status=…` 以及 `No steps registered yet.`

## 💤 空闲检测

用 `taskflow(action="set_waiting")` 停靠的 flow，其子 Agent 可能崩溃却永远不会恢复。sweeper 通过 `_scan_stale_waiting_taskflows()` 检测这种情况（`sweeper.py:154`）：

1. 读取所有 `waiting` flow。
2. `timeout_secs = TASKFLOW_INFRA["waiting_timeout_hours"] * 3600`（默认 24 小时）。
3. 对于带 `set_at` 的等待负载，当 `now - set_at <= timeout_secs` 时跳过。
4. 通过 `get_run_by_child_session_key(flow["child_session_key"])` + `is_live_unended_run(run)` 检查子 Agent 存活。若子 Agent 仍存活则跳过；若存活检测的导入本身失败，则把子 Agent 当作已死亡。
5. 否则在 `wait_json` 中打上一个**非破坏性标记**：`stale_detected_at` 与 `stale_child_session_key`。

空闲检测**从不自动把 flow 置为失败**——该标记只是提示性的，并且每个周期都会刷新。与此同时，`taskflow_inspect(action="summary")` 会渲染等待状态，当等待超过 `TASKFLOW_INFRA["waiting_timeout_hours"]`（24 小时）时打印 `wait_status: STALE (waiting X.Xh, timeout=24h) — child session may have crashed; consider taskflow(action="resume") with a failure result or re-dispatch`（`taskflow_summary.py:67-90`）。

## 📋 会话面板与隔离

每个会话只能看到自己的数据。`taskflow_inspect(action="summary")`、自动恢复的读取者**以及** `taskflow_inspect(action="list")` 全部按 `session_id` 隔离，由存储在 SQL 层过滤——属于其他会话的 flow 与不存在的 flow 无法区分（变更时 `FlowNotFoundError`，读取时为 `None`）：

```python
# agent/tools/taskflow/tools/taskflow_list.py:85
@tool("taskflow_list")
async def taskflow_list(status_filter: str = "active", session_id: SessionId = "") -> str
```

| `status_filter` | 行 |
| :--- | :--- |
| `"active"`（默认） | 本会话的 `running` + `waiting` |
| `"all"` | 本会话的 flow，包含终态 |
| 其他任意值 | 精确匹配状态（`running`、`waiting`、`done`、`failed`、`cancelled`） |

它是只读的（无需 `expected_revision`），由 `store_sqlite.get_all_flows_sync(session_id, status_filter)` 支撑。同步读取器使用无需事件循环的 stdlib `sqlite3` 路径，按 `expected_revision DESC` 排序（最近活跃的在前），并且失败开放——初始化/读取失败返回 `[]`。`"active"` 委托给 `get_active_flows_sync(session_id)`。

渲染出的面板是一张带固定列的补白文本表，描述裁剪到 40 字符，creator key 裁剪到 16 字符：

```
TaskFlow board (active): 2 flow(s)
flow_id | status  | description                              | steps | creator          | updated_at
--------+-..----+-..----------------------------------------+-..---+----------------+-..----------
flow-1  | running | Build the parser                         | 2/5   | agent:main:sess  | 2026-09-12 14:03:21
flow-2  | waiting | Wait for the upstream review              | 1/3   | agent:main:sess  | 2026-09-12 13:58:07
```

表结构有 `updated_at` REAL 列（每次 `update_flow` 与 `create_flow` 都会写入）。`_last_activity_ts()` 先读该时钟，缺失时回退到旧活动时间戳的最大值——`wait.set_at`、每个 `step.dispatched_at`、每个 `result.injected_at`——并渲染为 UTC 时间戳（两者都没有时为 `-`）。空注册表返回 `No task flows found`。

### 三个会话所有的规划工具族

| 工具族 | 会话关联 | 存储 |
| :--- | :--- | :--- |
| **TaskFlow** | `task_flows.session_id` 列（本次变更） | `agent/tools/taskflow/registry/store_sqlite.py` |
| **TodoList** | `session_id` 本身就是表的主键前缀——该工具族从一开始就是会话作用域 | `agent/tools/todolist/registry/store_sqlite.py` |
| **Knowledge (retired)** | The model-facing `knowledge` tool and `build_knowledge_tools` are no longer registered; only internal `KnowledgeStore` audit/repair reads and writes remain. | `agent/tools/todolist/knowledge/identity.py` |

**子 Agent 边界。** TaskFlow 仍由 `build_taskflow_tools` 打上 `metadata["scope"] = "main_only"` 标签。`apply_tool_policy`（`agent/tools/subagent/spawn/inherited_tool_policy.py`）会**最先且无条件**丢弃 `main_only` 工具——先于任何 allow/deny 列表，且 ORCHESTRATOR 解禁也无法覆盖——因此派生出的子 Agent 永远不会拿到 `taskflow_*` 工具。`todo` 现在由 `build_todolist_tools` 标记为 `scope=both`，因此能通过这道门；角色 allow-list 列有它的子 Agent（或通过继承获得它的 `general`）可以使用由自己会话支撑的 todo 列表。`memory`、`skill_manage`、`sessions_kill`、`sessions_steer` 仍是 `main_only`。`tests/agent/tools/taskflow/test_taskflow_tools.py` 锁定 TaskFlow 断言，`tests/agent/tools/subagent/test_inherited_tool_policy.py` 锁定 `todo` 通过策略。

**跨会话拒绝。** `taskflow(action="create")` 遇到其他会话已占用的 `flow_id` 时只报告已存在、不泄露 revision；对其他会话的 flow 发起变更会得到与未知 id 相同的 "not found" 文本。`tests/agent/tools/taskflow/test_store_sqlite.py`、`test_taskflow_tools.py`、`test_dag_e2e.py` 与 `tests/server/service/test_session_cleanup_service.py` 覆盖读取/列表/更新/清除路径。


