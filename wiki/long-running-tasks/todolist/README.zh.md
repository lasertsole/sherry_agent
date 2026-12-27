# 规划与纪律层 — 建立在 TaskFlow 之上

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> 会话级、轻量的规划与纪律层，建立在既有 TaskFlow 系统之上。它**不是任务引擎**，**不是 DAG**，**不实现调度器**。会话级计划由 `todo` / `todo` 管理（通过系统提示词注入，天然免疫压缩）。跨会话、可持久、会派发子代理的执行由 **TaskFlow** 承担（`depends_on`、`blocked/ready/dispatched/done`、`taskflow(action="dispatch")`、`taskflow(action="wait_all")`）。两层用 `flow_id` / `step_id` 关联；同一份状态只有一个权威源，不跨层复制。

---

## 目录

- [定位：与 TaskFlow 的关系](#定位与-taskflow-的关系)
- [设计哲学与核心原则](#设计哲学与核心原则)
- [架构总览](#架构总览)
- [数据层](data/README.zh.md)
  - [计划文件 (workspace/sessions/<session_id>/plans/*.md)](data/README.zh.md#计划文件-workspacesessionssession_idplansmd)
  - [Boulder 状态 (src/data/boulder.json)](data/README.zh.md#boulder-状态-srcdataboulderjson)
  - [证据账本](../gates/evidence-ledger/README.zh.md)
  - [registry.db — 会话级 TODO 存储](data/README.zh.md#registrydb--会话级-todo-存储)
- [服务层](#服务层)
- [工具层](#工具层)
- [编排执行层](#编排执行层)
- [压缩保护层](#压缩保护层)
- [强制执行层 E1–E7](enforcement/README.zh.md)
  - [E1: 系统提示词强制 — orchestrator doctrine](enforcement/README.zh.md#e1-系统提示词强制--orchestrator-doctrine)
  - [E2: 工具描述强制 — 格式 + 委派规则](enforcement/README.zh.md#e2-工具描述强制--格式--委派规则)
  - [E3: 续作强制器 — 事后闭环核心 ★★](enforcement/README.zh.md#e3-续作强制器--事后闭环核心-)
  - [E4: 转换屏障 — 双保险](enforcement/README.zh.md#e4-转换屏障--双保险)
  - [E5: 完成验证契约（仅提示词；运行时门是 completion drain） ★★](enforcement/README.zh.md#e5-完成验证契约-)
  - [E6: 委派路由 ★](enforcement/README.zh.md#e6-委派路由-)
  - [E7: 意图识别与引导 — 事前触发器 ★★](enforcement/README.zh.md#e7-意图识别与引导--事前触发器-)
- [前端](#前端)

---

## 定位：与 TaskFlow 的关系

### 两层分工

| 维度     | 会话计划/清单                                       | 执行流（DAG）                                                                             |
| -------- | --------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| 归属     | 规划与纪律层（本文）                                | TaskFlow（既有系统）                                                                      |
| 作用范围 | 单个 session，轻量                                  | 跨 session，durable                                                                       |
| 状态内容 | todo 的 content/status/priority/category/delegation | step 的 depends_on/status/child_session_key/results                                       |
| 持久化   | `registry.db`（`todos` 表）                                | `registry.db`（`task_flows` 表）+ flow `state_json`                                                |
| 注入方式 | 每轮由 live state 生成 `todo_block` system-reminder（压缩时快照 + 重置） | 工具返回文本（`taskflow_inspect(action="summary")` 回读）                                                   |
| 主要职责 | 计划、可见性、纪律强制（E1–E7）                     | 依赖满足、阻塞/解锁、并行派发、有界等待、结果注入                                         |
| 是否调度 | 否                                                  | 是（`taskflow(action="run_task")` / `taskflow(action="dispatch")` / `taskflow(action="wait_all")` / `taskflow(action="resume")`） |

一句话：**规划与纪律层负责"想清楚、盯住、逼完成"，TaskFlow 负责"真的跑、跨会话、管依赖"。**

### 边界：什么住在哪

| 关注点                       | 权威源                | 说明                                                   |
| ---------------------------- | --------------------- | ------------------------------------------------------ |
| todo 是否完成                | `registry.db`            | 只有 `todo` 能改 todo 状态                        |
| step 是否完成 / 依赖是否满足 | TaskFlow `state_json` | 只有 `taskflow(action="resume")` 能把 step 标 `done` 并解锁后继  |
| 子会话是否还在跑             | subagent registry     | `get_run_by_child_session_key` + `is_live_unended_run` |
| 计划文件进度（checkbox）     | `workspace/sessions/<session_id>/plans/*.md`     | orchestrator 编辑 `- [ ]` → `- [x]`                    |
| 执行证据                     | `src/data/registry.db` (`evidence_events` table)   | SQLite `EvidenceLedger`（共享，WAL，保留期/清理）       |
| 活跃工作状态                 | `src/data/boulder.json`   | 计划激活/恢复                                          |

### 关联方式（唯一事实来源）

todo 可携带两个可选字段指向 TaskFlow：

- `flow_id`：关联的 TaskFlow flow id。
- `step_id`：关联的 TaskFlow step id（形如 `step-2`），用于回读该 step 的 DAG 状态。

**不镜像**原则：todo 层不复制 `depends_on`、不保存波次、不缓存 step 状态。需要 DAG 状态时调用只读的 `taskflow_inspect(action="summary", flow_id)`，把 `blocked/ready/dispatched/done` 映射回 UI/提示即可。

---

## 设计哲学与核心原则

全面采用 HTN（分层任务网络）体系：计划文件 → checkbox → 原子 sub-task → 委派 subagent workers → 对抗性验证。

```
Plan (workspace/sessions/<session_id>/plans/*.md)
  └─ Wave 0: [Checkbox A] [Checkbox B]          ← 并行，无依赖
  └─ Wave 1: [Checkbox C] (depends on A, B)      ← 等 Wave 0 完成
  └─ Wave 2: [Final Verification Wave]            ← 全局收尾

每个 Checkbox → 分解为 atomic sub-tasks → 委派给 subagent workers
  └─ Worker 返回 DoneClaim
       └─ AdversarialVerify (独立验证)
            └─ FullyDone → 标记 checkbox 完成
```

"Wave"是**计划文件里的叙述单位**，不是 todolist 的调度数据结构。真正"什么时候能派发下一个"由 TaskFlow 的 `depends_on` + `blocked/ready` 决定。

**历史准则**（`ulw-execute` 技能，2026-12-02 与 `todolist` / `taskflow` 技能一同退役）：YOU ARE AN ORCHESTRATOR — NEVER THE IMPLEMENTER. 你不写代码，不编辑产品文件，每个实现单元必须委派给派生的子代理。当前引导**并不**强制此准则：小范围、界定清晰的改动主代理可直接实现，仅在更快或更安全时委派（`agent/middlewares/task_intent/core.py`）；操作约定由工具 schema 与 `todo` 的 fan-out 提醒承载。

不依赖模型自觉，通过 7 层强制形成闭环：

```
Before (message arrives)    During                     After
┌──────────┐  ┌────────────────────┐  ┌──────────────────────┐
│ E7 Intent │  │ E6 Delegation ★    │  │ E3 Continuation ★★  │
│ Recognizer│  │ #a fan-out         │  │ idle + incomplete    │
│ ★★       │  │ #b category route  │  │ todo + backoff +     │
│ before_   │  │ #c delegation cmd  │  │ stagnation + abort   │
│ model     │  │ #d barrier         │  │ + recovery mode      │
│ inject    │  └────────────────────┘  └──────────────────────┘
└──────────┘  ┌────────────────────┐  ┌──────────────────────┐
┌──────────┐  │ E1 System prompt   │  │ E5 completion verify │
│ E2 Tool  │  │ orchestrator       │  │ DoneClaim →          │
│ desc      │  │ doctrine           │  │ AdversarialVerify →  │
│ MANDATORY │  │ + hook notice      │  │ FullyDone             │
│ format    │  └────────────────────┘  └──────────────────────┘
└──────────┘                            ┌──────────────────────┐
                                          │ E4 Transition barrier│
                                          │ TaskFlow step status+│
                                          │ subagent alive → block│
                                          └──────────────────────┘
```

一句话逻辑：模型不自觉做计划 → E7 注入引导；模型偷懒停下来 → E3 拉回；模型虚假完成 → E5 阻断；模型自己写代码 → E1 doctrine 威慑；模型提前标完成 → E4 硬阻断。

---

## 架构总览

```
Layer 9  │ UI 组件层         │ ProgressFloat.vue (PrimeVue)，按 TaskFlow flow 分组
Layer 8  │ 前端状态层         │ useTodoList.ts (模块级单例) + 按 flow 分组
Layer 7  │ 实时通信层         │ WS: todo_updated 推送 + todo_refresh 重连重发
Layer 6  │ 压缩保护层 ★      │ DynamicReminderMiddleware 每轮以 system-reminder 注入当前 todos + boulder
Layer 5  │ DAG 执行层 ★      │ 由 TaskFlow 提供: depends_on + blocked/ready/dispatched/done（本层不实现）
Layer 4  │ 编排执行层 ★      │ plan → todos → taskflow 派发 / sessions_spawn → verify      
Layer 3  │ 工具层            │ todo + todo（DAG 由 taskflow_* 工具家族执行）
Layer 2  │ 服务层            │ TodoService（EvidenceLedger 已移到 `pub_base/` 并共享；DAG 状态查询委派 TaskFlow）
Layer 1  │ 数据存储层         │ registry.db (WAL, todos + evidence tables) + boulder.json + plans/*.md
─────────│──────────────────│
E1       │ 系统提示词强制     │ AGENTS.md: MANDATORY orchestrator doctrine
E2       │ 工具描述强制       │ todo docstring 格式规则
E3       │ 续作强制器 ★★     │ after_agent 中间件: idle+未完成→自动续作（含退避/停滞/abort/恢复）
E4       │ 转换屏障 ★        │ TaskFlow step 未 done / subagent 运行中禁止标 completed
E5       │ Completion Verify│ 仅为教条：DoneClaim → AdversarialVerify → FullyDone（运行时门 = 证据 drain）
E6       │ 委派路由 ★        │ #a fan-out + #b category 路由 + #c 委派指令 + #d 转换屏障
E7       │ 意图识别器 ★★     │ before_model: arming(无计划+任务意图→注入引导) + plan-active(有计划→追加 reminder)
```

**Layer 5 的 DAG 能力不是本层实现的**，它由 TaskFlow（`agent/tools/taskflow/tools/*`）提供。本层只调用、不重建。

---

## 服务层

### TodoService

```python
class TodoService:
    @staticmethod
    async def update_todos(session_id: str, todos: list[dict]) -> list[dict]:
        validated = _validate_todos(todos)
        # E4：转换屏障 —— TaskFlow step 未 done / subagent 运行中时阻断 completed
        for todo in validated:
            if todo["status"] == "completed":
                _assert_transition_allowed(todo)
        await store.replace_all(session_id, validated)
        latest = await store.get_todos(session_id)
        await _push_todo_update(session_id, latest)
        return latest

    @staticmethod
    async def get_flow_progress(session_id: str, flow_id: str) -> dict:
        """把 TaskFlow 的 DAG 状态映射回 todo 视图（不重算 frontier）。
        DAG 调度住在 TaskFlow；本方法只调用只读的 taskflow_summary。"""
        from agent.tools.taskflow.tools.taskflow_summary import taskflow_summary
        linked = await store.get_todos_by_flow(session_id, flow_id)
        summary_text = await taskflow_summary.ainvoke({"flow_id": flow_id, "session_id": session_id})
        return {"todos": linked, "summary": summary_text}
```

### EvidenceLedger

`agent/tools/pub_base/evidence_ledger.py` 是验证审计轨迹背后的 SQLite 存储（`src/data/registry.db` (`evidence_events` table)，WAL）：`append` + `read_all` 就是全部存储契约，调用方看到的行为仍是只追加；保留期会删除旧行。会话级视图读取同一份共享数据库。它已从 `todolist/` 迁到 `pub_base/`，由 todolist、TaskFlow、terminal 和文件工具共享，不再是 todolist 私有层。类 API、写入方、行 schema、陈旧性推导规则与消费该摘要的门控，统一记录在[证据账本](../gates/evidence-ledger/README.zh.md)。

### WS 推送

```python
async def _push_todo_update(session_id: str, todos: list[dict]) -> None:
    _sync_intent_anchor(session_id, todos)   # plan ended -> clear the anchor
    try:
        await broadcast_to_session(session_id, {
            "event": "todo_updated", "session_id": session_id,
            "content": {"todos": todos}
        }, ensure_ascii=False)
    except Exception as e:
        logger.warning("Failed to push todo_updated for session {}: {}", session_id, e)
```

`_push_todo_update` 是**每一次** todo 写入（update/add/patch/remove/complete/cancel/reattach）的唯一收口，现在还负责**锚点生命周期**：当列表为空或所有 todo 进入终态（`completed`/`cancelled`）时，`_sync_intent_anchor` 清除 `StateKey.PLAN_INTENT_ANCHOR`，避免已完成计划的意图泄漏到下一个任务。只要还有任意 todo（含 verify todo）处于活动态，锚点就保留；verify 漂移门禁 `plan_drifted`（见 [E4](enforcement/README.md#e4-transition-barrier--dual-insurance)）在此写入**之前**运行，因此清理永远不会解除该门禁。

---

## 工具层

### todo — 全量替换或局部修改

每条 todo 都有稳定的 `todo_id`，在 system reminder 和读回 JSON 中显示为 `#N`。`position` 只决定显示顺序；局部 action 用 `todo_id` 定位，插入不会让 id 漂移。

- `replace`（默认）：传完整 `todos` 列表；每一行都会获得新的 `todo_id`。
- `patch`：`todo_id` + 任意 `content` / `status` / `priority` / `category`；`flow_id` / `step_id` / `plan_ref` 保持不变。
- `add`：`content`；省略 `after_todo_id` 追加到队尾，传 `#N` 则插到该 todo 后面。
- `remove`：`todo_id`。
- `reattach`：`todo_id` + `flow_id`；把已有 todo 重绑为孤儿 flow 的 GC root。
- `list_orphans`：列出没有活跃 todo root 的活跃 flow。

工具仍以 JSON 返回更新后的单行/列表并推送 `todo_updated`；todo_id 不存在时返回当前合法列表（带 `#N`），让模型直接重试。

### todo — 显式读取

```python
@tool("todo")
async def todo(session_id: Annotated[str, InjectedState("session_id")] = "") -> str:
    """Read the current todo list from database. Use when unsure of current state."""
    todos = await service.get_todos(session_id)
    return json.dumps(todos, ensure_ascii=False, indent=2) if todos else "No todos found."
```

### 工具注册（E2 注入点）

```python
def build_todolist_tools() -> list[BaseTool]:
    for t in _TODOLIST_TOOLS:
        t.handle_tool_error = True
        t.metadata = {"scope": "both"}
        if t.name == "todo":
            # add/remove are not repeat-safe; the other actions are.
            t.metadata["idempotent_actions"] = (
                "replace", "patch", "reattach", "list_orphans", "read",
            )
    todo.description += _TODOWRITE_FORMAT_RULES  # E2 格式规则
    return list(_TODOLIST_TOOLS)
```

在 `build_todolist_tools()` 中覆盖 todo 描述，注入 MANDATORY 格式规则 + 委派规则：

- 每个 todo 标题必须编码 WHERE、WHY、HOW、EXPECTED RESULT。
- 原子粒度：1-3 次工具调用可完成。
- 同时只有一个 in_progress。
- delegation="subagent" 时，subagent 返回前不得标记 completed。
- 优先用 patch/add/remove 局部 action；replace 会重发所有 todo_id。

### SKILL.md

定义何时使用 todolist（3+ 步复杂工作）、可用工具、状态/优先级/委派字段、DAG 字段（委派给 TaskFlow）以及规则（优先局部 action；只有整体重写才用 replace；同时只有一个 in_progress；subagent 返回前不得标记 completed）。

### knowledge — 已退役（遗留计划身份存储）

`knowledge` 工具（`agent/tools/todolist/knowledge/`）以**计划身份**为键，而非计划名。归属来自三个来源（`ownership.association_plan_refs()`）：本会话的 `plan_ref` 状态键、本会话某条 todo 的 `plan_ref`（SQL 按 `session_id` 过滤）、`src/data/boulder.json` 中 `plan_name` 匹配且 `session_ids` 含本会话的 work。`identity.resolve_plan_identity()` 把该名称映射到规范化计划路径并派生存储目录 `workspace/knowledge/plans/<plan_key>/`，其中 `plan_key = sha1(相对仓库根的计划路径)[:12]`；每个目录内的 `meta.json` 记录可读的 `plan_name` / `plan_ref`。由此：

- 计划文件不同的同名计划**物理隔离**——各自写自己的 key 目录，互不覆盖；
- 通过 boulder `session_ids` 共享**同一计划文件**的所有会话解析同一路径，因此**多会话协同不受影响**（共享同一目录）；
- 计划文件无法解析的会话写入兜底身份 `session-<sha1(session_id)[:8]>`——全 id 哈希让前 8 字符相同的会话 id 彼此隔离；
- 名称命中多个路径时优先本会话 `plan_ref`；仍然歧义（且不是本会话自己的兜底名）时给出可诊断错误并拒绝，绝不静默写到别处。

`list` 只返回本会话关联的计划（可读名 + key）；`read` / `write` 访问他会话或歧义计划会被拒绝（绝不静默返回空）。旧的名称为键目录 `workspace/knowledge/plans/<plan-name>/` 在 key 目录出现前保持可读；写入总是落在 key 目录。`clear_session` 删除本会话私有身份目录，保留通过 boulder `session_ids` 与其他会话共享的计划；旧目录永不删除。boulder 文件缺失/损坏、`session_id` 为空或计划未知时一律安全拒绝——不抛异常，也不发生跨会话读取。

历史实现使用 `KnowledgeStore` 与 `plan_key = sha1(repo-relative plan path)[:12]`。

---

## 编排执行层

### 5 Phase 流程

```
Phase 1: Select the plan → 读 src/data/boulder.json，列 workspace/sessions/<session_id>/plans/*.md，匹配或恢复
Phase 2: Create or update Boulder state → 写 boulder.json，注册所有 Phase 和 Task 为 todos
Phase 3: Execute next checkbox（调度全部交给 TaskFlow）
  → 读计划，找到第一个未勾选的 checkbox
  → 分解为 atomic sub-tasks
  → taskflow(action="run_task", flow_id, task, depends_on=[...]) 登记
  → blocked 不派发；ready 步骤 taskflow(action="dispatch") 批量派发
  → taskflow(action="wait_all") 等待整条 flow 完成或停止（自动 resume 注入结果并解锁后继）
  → DELEGATE EVERYTHING via delegation router (E6)
Phase 4: Verify and record evidence → 5 gates → `src/data/registry.db` (`evidence_events` table)
Phase 5: Mark progress → 编辑 checkbox - [ ] → - [x]，不询问是否继续
```

### 计划 → TaskFlow 的落地方式

1. `taskflow(action="create", flow_id, description, initial_state)` — 建流。
2. `taskflow(action="run_task", flow_id, task, depends_on=[...])` — 登记：无依赖 → `dispatched`；依赖未满足 → `blocked` 不派发；未知依赖 → 报错不改状态。
3. `taskflow(action="resume", flow_id, child_session_key, result)` — 注入结果：step 变 `done`，blocked 依赖解锁为 `ready`。`auto_dispatch=True`（默认）会立即派发整个 ready 集合；传 `auto_dispatch=False` 才只解锁。
4. `taskflow(action="dispatch", flow_id, step_ids)` — ready 步骤的显式重试派发（正常 ready 会自动派发）。
5. `taskflow(action="wait_all", flow_id, timeout, poll_interval)` — 等待整条 flow 完成或停止（会跟随自动派发波次）。
6. `taskflow(action="finish", flow_id, summary)` — 收尾；`taskflow_inspect(action="summary")` 随时回读。

### step 状态机（TaskFlow 权威定义）

```
blocked (依赖未全部 done；run_task 只登记、不派发)
  → ready (依赖已满足，等待派发；由 taskflow(action="resume") 解锁)
  → dispatched (已派发 detached 子会话，child_session_key 落库)
  → done (已通过 taskflow(action="resume") 把子会话结果注入流状态)
```

### 计划层概念 → TaskFlow 能力映射

| 计划层概念（HTN）    | TaskFlow 提供的对应能力                                           |
| -------------------- | ----------------------------------------------------------------- |
| Checkbox 之间的依赖  | step 的 `depends_on`（step-id 列表）                              |
| Wave / 波次          | 不显式建 wave；`ready` 状态等价于"当前波次"                       |
| 节点状态             | `status ∈ {blocked, ready, dispatched, done}` 在 `state_json`     |
| Frontier             | `ready` 状态；plan/resume/replan/update_steps 后自动派发，手动 dispatch 会校验 `deps_satisfied` |
| 依赖未满足时阻塞     | `taskflow(action="run_task", ..., depends_on=[...])` 记 `blocked`，不 spawn |
| 完成一个节点解锁后继 | `taskflow(action="resume")` 标 `done` + `unlock_dependents`                 |
| 并行派发             | plan/resume/replan/update_steps 自动派发 ready 波次（`taskflow(action="dispatch")` 仅作重试/显式关闭自动派发） |
| 等待并行子会话       | `taskflow(action="wait_all", ...)` 整条 flow 有界等待                       |
| 回读 DAG 状态        | `taskflow_inspect(action="summary", flow_id)` 渲染每步 status/depends_on + 计数     |

### 并行投递通道决策

| 拓扑                    | 条件                  | 策略                                        |
| ----------------------- | --------------------- | ------------------------------------------- |
| 独立通道 → 并行 workers | 分离文件，无共享契约  | 一次并行 spawn burst（自动派发的 ready 波次） |
| 有序依赖通道 → 波次串行 | C 需要 A 和 B 先完成  | 等前置 step `done` 后执行（`depends_on` + `resume` 解锁） |
| 重叠通道 → team         | 同模块/契约，并发更快 | 串行化或手动协调                            |

---

## 压缩保护层

当前 todos + boulder 状态由 `DynamicReminderMiddleware` 每轮以 `todo_block` / `boulder` system-reminder 注入，并未写进带前缀缓存的 system prompt。压缩时会记录 live 快照并重置 reminder catalog 的哈希状态，下一轮从 SQLite 重新锚定，而不是回放过期块。

### 注入内容

| Block                      | 数据源            | 上下文开销 | 说明                                             |
| -------------------------- | ----------------- | ---------- | ------------------------------------------------ |
| `_build_todo_block()`      | registry.db + `StateKey.PLAN_INTENT_ANCHOR` | ~10 行 | 意图锚点（若已批准）+ 当前 todo 列表 + 状态 + TaskFlow flow/step 关联 |
| `_build_boulder_block()`   | src/data/boulder.json | ~5 行      | 活跃工作状态                                     |
| `_build_knowledge_block()` (retired) | workspace/knowledge/plans/&lt;plan_key&gt;/ | — | Model-facing knowledge block is no longer injected |

### 实现

```python
def _build_todo_block(session_id: str) -> str:
    todos = _read_todos_sync(session_id)
    if not todos:
        return ""
    # The approved plan's INTENT rides with the working plan; guarded so a
    # broken anchor can never drop the todo list itself.
    anchor_text = ""
    try:
        anchor = read_intent_anchor(session_id)   # workspace.intent_anchor_view
        if anchor:
            anchor_text = format_intent_anchor(anchor)
    except Exception as error:
        logger.debug("prompt builder: intent anchor read failed ({})", error)
    lines = ["## Current Todo List"]
    if anchor_text:
        lines.append(anchor_text)                  # Goal / Must-have / Must-NOT-have / Accept
        lines.append("")
    for todo in todos:
        icon = _TODO_ICONS.get(todo.get("status", ""), "○")
        tag_parts = [todo.get("category") or "quick"]
        delegation = todo.get("delegation")
        if delegation and delegation != "self":
            tag_parts.append(delegation)
        if todo.get("flow_id"):
            tag_parts.append(f"flow:{todo['flow_id']}")
        if todo.get("step_id"):
            tag_parts.append(todo["step_id"])
        tag = f"({', '.join(tag_parts)})"
        todo_id = todo.get("todo_id")
        id_prefix = f"#{todo_id} " if todo_id else ""
        lines.append(f"- [{icon}] {id_prefix}{tag} {todo['content']} ({todo.get('priority') or 'medium'})")
        notes = str(todo.get("notes") or "").strip()
        if notes:
            lines.append(f"  notes: {notes[:300]}")
    lines.append(
        "Your todo list is tracked by the continuation system. "
        "Incomplete todos will trigger automatic continuation."
    )
    lines.append(
        "Completion is verified by the completion verification contract — unverified claims will be rejected."
    )
    return "\n".join(lines)
```

意图锚点作为**一个块**渲染（整块哈希去重，不逐条 todo），不在系统提示词中（前缀缓存安全），压缩后会重新注入——因为 reminder catalog 的哈希状态被重置。检查它的 verify 门禁见 [E4](enforcement/README.md#e4-transition-barrier--dual-insurance)，计划模式侧见 [计划模式 §意图锚点](../../plan-mode/README.zh.md#意图锚点被批准计划的意图而不只是它的文件)。

### 为什么比 omo 的 5 层防御更轻量

| omo 的 5 层             | 本方案                                           |
| ----------------------- | ------------------------------------------------ |
| Prune 保护列表          | 不需要（todos 在每轮 reminder 块中）              |
| 压缩前快照 + 压缩后恢复 | 由 reminder catalog 实现（`build_reminder_snapshot` + `reset_session`），不在 system prompt 中 |
| 8 段式压缩上下文注入    | 不需要（todos 不在对话历史中）                   |
| 60s 压缩保护窗口        | 不需要（无续作注入器需要保护）                   |
| 续作强制器              | 需要，简化为 after_agent 中间件（E3）            |
| 知识摘要注入            | 新增 `_build_knowledge_block()`（约 25 行）      |
| **总计 ~600+ 行代码**   | **~65 行（prompt 注入）+ ~130 行（续作中间件）** |

---

## 前端

### 前端状态层 (useTodoList.ts)

模块级单例，WebSocket 驱动，按 TaskFlow flow 分组：

```typescript
interface Todo {
  content: string;
  status: "pending" | "in_progress" | "completed" | "cancelled";
  priority: "high" | "medium" | "low";
  category?: "quick" | "deep" | "ultrabrain" | "visual" | "git" | "writing";
  delegation?: "self" | "subagent";
  flow_id?: string | null;
  step_id?: string | null;
  taskflow_status?: "blocked" | "ready" | "dispatched" | "done" | null;
}
```

WS 事件：`todo_updated`（变更推送）+ `todo_refresh`（重连重发）。

### UI 组件（ProgressFloat.vue）

- **ProgressFloat.vue**：对话里的计划悬浮框——按 `flow_id` 分组的待办 + TaskFlow 扁平步骤列表，默认收成一个小胶囊；展开后的标题可打开**任务看板**（`TaskFlowBoardPanel.vue`，会话级右栏标签页），每个活跃 flow 的步骤按状态分入泳道。这是界面里唯一的第二处计划展示（输入框上方那块 dock 已按设计移除）。

### WS 消息格式

```json
{
  "event": "todo_updated",
  "session_id": "xxx",
  "content": {
    "todos": [
      {
        "content": "Implement login",
        "status": "completed",
        "priority": "high",
        "flow_id": "login-flow",
        "step_id": "step-1",
        "taskflow_status": "done"
      }
    ]
  }
}
```

`taskflow_status` 是 `taskflow_inspect(action="summary", flow_id)` 回读的 step 状态；前端不重算波次/依赖。
