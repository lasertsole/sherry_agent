# 计划：Sherry 多 Agent 看板（Kanban）与 Subagent 实时面板（/agents）

- 日期：2026-12-26（基线 HEAD `019d1023`）
- 状态：待评审 / 未实施（本文件仅出计划，不含代码改动）
- 背景：对标 `hermes-agent` 的两套产品级能力——①持久化、跨 profile 协作的 **Kanban Multi-Agent Board**（`~/.hermes/kanban.db` + 8 列状态机 + Dispatcher + 命名 profile worker + 三端 UI）；②实时的 **`/agents` subagent 实时树**（父子树、时间线、steer/kill、transcript tail）。上一轮对比已确认：Sherry 的 subagent 编排深度不低于 Hermes，但「持久跨会话工作队列」与「独立的 /agents 可视化工作台」是真实缺口。
- 依赖：无阻塞依赖；与 `TODO/计划_设计模式审计_20261222.md` 的 D24（注册表碎片）、F12/F13/F14（事件分层与 frame adapter）、F5（bridge grab-bag）、D28（agent↔runtime 耦合）存在强约束关系，见 §6。
- 对标对象：`/home/honor/Desktop/project/hermes-agent`（`hermes_cli/kanban_workflow.py`、`hermes_cli/kanban_db_dispatch.py`、`plugins/kanban/dashboard/`、`apps/desktop/src/plugins/kanban/`、`ui-tui/src/components/agentsOverlay.tsx`）。

---

## 0. 现状与基线

### 0.1 Sherry 已经有的底座（不要重造）

Sherry 并非「没有看板底座」，而是「底座齐全、产品面与持久协作面缺口」：

| 层 | 已有资产 | 精确位置 |
|---|---|---|
| 共享存储 | 单一 SQLite `src/data/registry.db`（WAL + 5s busy_timeout + `BaseSQLiteRepository` 一次性 DDL），`subagent_runs` / `task_flows` / `todos` 三表同库 | `config/path.py:508-516::resolve_registry_db_path`、`agent/tools/pub_base/sqlite_store.py` |
| 执行记录 | `SubagentRunRecord`（ExecutionStatus / DeliveryStatus / RunOutcomeStatus 三套嵌套状态）、`register_run`、`list_descendant_runs`、`restore_runs_from_disk`、`rebase_clock`、`finalize_pending_orphan` | `agent/tools/subagent/types/registry.py:113-272`、`agent/tools/subagent/registry/{state,memory,queries,lifecycle}.py` |
| 编排 | `delegate_task`、`spawn_subagent_direct` / `_spawn_subagent`、`_SpawnState` → `_admit_spawn` → `_resolve_spawn_identity` → `_register_spawn_run` → `_launch_spawn_run`；父子靠 `requester_session_key` / `spawned_by`、`depth`、`flow_id` / `step_id`、`chain_id` | `agent/tools/subagent/delegate.py:342`、`spawn/core.py:528,1075`、`spawn/ownership.py` |
| 控制面 | `subagents_list`、`sessions_steer`、`sessions_send`、`sessions_kill`（含级联后代）、`sessions_spawn` / `sessions_yield` / `sessions_messages` / `agents_list` | `agent/tools/subagent/control/{list,steer,send,kill}.py`、`tools/runtime_tools.py:52-483` |
| 可靠性 | `sweeper`（死 TaskFlow 步、孤儿 run、delivery 补发、pressure prune、worktree 清理）、`orphan/recovery`（wedged/aborted/recoverable 门、自动 steer 恢复）、`reconciliation`、`LaneManager`（5 lane + `snapshot()`）、`SessionScope[T]` | `agent/tools/subagent/registry/sweeper.py:166-291`、`orphan/recovery.py:36,131,172`、`runtime/lane/core.py:239,293`、`runtime/session/scope.py:41` |
| HTTP | `GET/POST/DELETE /subagents/runs`、`POST /subagents/steer`、`GET /lane-status`、`GET /stats/tokens`、`GET /sessions/:id/trajectory`；序列化白名单 `SERVER_HTTP["subagent_public_fields"]`（16 字段） | `server/trigger/http/subagent.py:61,136,233,274`、`server/trigger/subagent_serialize.py`、`config/features/infra_side/server_http.py:80-97` |
| 实时推送 | 独立 `/subagents/ws` + `WSPushChannel`（每 socket 2000 帧有界 deque、token + ws-ticket 鉴权），事件 `ready` / `subagent_spawned` / `subagent_ended`；`/sessions/ws` 有 `todo_updated` / `taskflow_updated` / `notification` / `subagent_wait` 及 `todo_refresh` / `taskflow_refresh` 重连恢复 | `server/trigger/ws/subagent_ws.py:47-50,90`、`ws/push_channel.py:43`、`server/trigger/core.py:155-243` |
| 前端 | `useSubagentStore`、`subagent-sync.ts`（Dexie 离线缓存 + HTTP gap-fill）、`useSubagentWs`、`fetchSubagentRuns` / `fetchSubagentRunSubtree` / `deleteSubagentRunSubtree` / `steerSubagentRun`、`TasksButton.vue`、`SubagentActivityPanel.vue`（live/summary/steer 三 tab）、`TaskFlowBoardPanel.vue`、`RightSidebar.vue` 动态 tab | `client/app/stores/subagent.ts:18`、`composables/subagent-sync.ts:150`、`composables/bridge/session.ts:275-352`、`pages/home/components/{TasksButton,SubagentActivityPanel,TaskFlowBoardPanel,RightSidebar}.vue` |

### 0.2 与 Hermes 的精确差距矩阵

| 能力维度 | Hermes | Sherry 现状 | 缺口定性 |
|---|---|---|---|
| 持久工作队列 | `~/.hermes/kanban.db` 单一事实源；任务/评论/依赖/运行历史/worker 指纹全持久化；跨 profile、跨会话、可人工建单与派发 | 无独立持久队列；`todos` 单会话、`task_flows` 单会话 DAG、`subagent_runs` 记录执行但不可人工建单派发 | **真缺口（P0/P3）** |
| 状态机 | 8 列 `triage / todo / scheduled / ready / running / blocked / review / done` + `archived`，显式 `manual` 转移矩阵 + `drag_target=False` 锁列 | `todos` 4 态、`task_flows` 5 态、`ExecutionStatus` 4 态，三者独立、无统一看板列 | **真缺口（P0）** |
| 命名 profile worker | 带独立身份 + 长期记忆的命名 profile；Dispatcher 拉起独立 OS 进程 | 仅 `FunctionalRole(executor|explore)` + `SubagentSessionRole(MAIN|ORCHESTRATOR|LEAF)`；`roles/loader.py::RoleDefinition` 已有文件型角色解析，包内仅 `roles/definitions/executor/AGENTS.md` 一份；**无命名 profile 注册表** | **部分缺口（P2）**，可基于 `roles/loader.py` 扩展 |
| Dispatcher / claim lock / 心跳 / crash reclaim | `kanban_db_dispatch.py`（2897 行）：claim lock、TTL、心跳 `heartbeat_worker`、PID 进程指纹防误杀 `_pid_recycled`、crash sweep `_reclaim_dead_workers`、失败熔断 `check_respawn_guard`、最大并发按内存压力推导 | `sweeper` / `orphan/recovery` 覆盖 asyncio.Task 与会话孤儿恢复，但 **run 级主动 heartbeat / last_seen / claim lock / PID 指纹字段未见** | **部分缺口（P3）**，复用 sweeper 骨架补 Kanban 分支 |
| HITL / 依赖编排 / 完成契约 | 人工介入列、依赖 DAG、PR 完成契约 | HITL 中间件 + `verify_gate.py` + `taskflow` 依赖解锁 + CI 门禁；语义等价但不在看板模型内 | **桥接即可（P0/P3）** |
| `/agents` 实时树 | `agentsOverlay.tsx`（1084 行）：父子树、Gantt 时间线、成本/token/文件热度、steer/stop/replay、transcript tail | 有 `SubagentActivityPanel.vue`（单 run）与 `subagent-sync.ts`，但 **store 注释明确「task-DETAIL tab（tree + flow graph + run detail pane）已移除，仅保留列表」**（`stores/subagent.ts:13-15`）；无独立 `/agents` 页、无 Gantt、无 kill/steer 前端封装（仅 `steerSubagentRun`、`deleteSubagentRunSubtree`） | **真缺口（P1/P4）** |
| 事件粒度 | 任务状态/评论/依赖/运行/心跳全量事件 + REST/WebSocket（约 50 端点） | `/subagents/ws` 仅 `ready`/`subagent_spawned`/`subagent_ended` 三个粗粒度事件，无中间状态迁移、steer/kill 与控制下行帧 | **真缺口（P1）** |

### 0.3 命名冲突提示

`agent/middlewares/humanInTheLoop/gates.py:178::KanbanTriage` 是「失败次数升级到人工分诊」的中间件，**与看板 UI 无关**。新模块禁止复用 `KanbanTriage` 命名，统一使用 `board` / `kanban_board` 前缀避免混淆。

---

## 1. 设计原则与边界

### 1.1 四层职责矩阵（核心：不双写、不重造状态机）

| 层 | 存储主键 / 范围 | 职责 | 谁写 | 与上层关系 |
|---|---|---|---|---|
| `todos` | `(session_id, position)` / `todo_id` | 单会话展示清单 + verify 验收门禁 + TaskFlow GC 根 | 模型 / `TodoService` | 保持现状，**不承载跨会话队列** |
| `task_flows` | `flow_id` + `expected_revision` | 单会话内 DAG 调度、依赖解锁、预算/期限、step 质量门、链复用 | planner / `taskflow_*` 工具 | 保持现状；Kanban 任务可引用一个 `flow_id` |
| `subagent_runs` | `run_id` | 一次子代理执行的生命周期 / 结果 / 交付 / 并发资源 | spawn 引擎 / registry | 保持现状；Kanban 执行时挂接 `run_id` |
| **`kanban_tasks`（新增）** | `task_id`，跨会话、跨 profile | **持久化人工协作工作队列**：建单、分诊、派发、依赖、评论、运行历史、人工介入、完成契约 | 用户 / Dashboard / CLI / cron / Agent 工具 | **桥接不复制**：`kanban_tasks.run_id → subagent_runs.run_id`、`kanban_tasks.flow_id → task_flows.flow_id`；Kanban 只管「队列与协作状态」，执行态真相仍归 `subagent_runs` / `task_flows` |

**关键约束**：Kanban 的列状态与 `ExecutionStatus` / `TaskFlowStatus` 是**正交**的。`kanban_tasks.status` 由看板状态机独占；`execution` / `delivery` 等执行态通过引用读 `subagent_runs`，不落第二份。禁止在两侧同步同一状态字段。

### 1.2 与 Hermes 的取舍（明确不做的）

1. **不强制 PR 完成契约**：Hermes 的「PR 合并即 Done」依赖其 Git worker 流程；Sherry 的等价完成契约是 `verify_gate.py` + `check_verify_parity.py` + CI 必过门禁。Kanban 的 `review → done` 校验复用现有验证证据表与 `TodoService._assert_transition_allowed` 语义，不引入强制 GitHub PR。
2. **不新建独立 SQLite 文件**：沿用 `resolve_registry_db_path()` 单库三+一表，复用 `BaseSQLiteRepository`（WAL、busy_timeout、进程一次性 DDL），避免重蹈 D21（`code_intel` 绕过基类）覆辙。
3. **不照搬独立 OS 进程 worker**：Sherry 子代理已由 `LaneManager` + asyncio.Task 管理且支持 worktree 隔离；P3 的 Dispatcher 只做「Kanban 队列 → `delegate_task` / `spawn_subagent_direct` 的派发与 claim/心跳/回收」，进程级 worker 留作可选后端（P3.4 评估），不默认拉起。
4. **不扩大全局 mitt 无类型事件面**：遵循 `TODO/计划_设计模式审计_20261222.md` 的 F12/F13/F14，新增事件必须走类型化 adapter 与 session-scoped dispatcher，禁止再向进程全局 mitt 直接发后端原始 frame。

---

## 2. 目标与范围总览

**总目标**：在不改变现有 TaskFlow / Todolist / Subagent 执行语义、不降低任何覆盖率与门禁的前提下，交付
- 一套持久化、跨会话、可人工介入的多 Agent 看板（Kanban），
- 一个独立的 `/agents` 实时工作台（父子树 + 时间线 + 控制面 + 看板列），
- 事件粒度从 3 个扩展到完整生命周期，且具备重连恢复与单向 ratchet 门禁保护。

| 阶段 | 主题 | 交付物摘要 | 可独立验收 |
|---|---|---|---|
| **P0** | 数据模型与状态机 | `kanban_tasks` / `kanban_events` / `kanban_dependencies` 表 + `BoardWorkflow` 8 列与转移矩阵 + migration + 单测 | ✅ |
| **P1** | 实时事件与控制面 | `/subagents/ws` 升级为完整事件 + 下行控制帧 + cursor/replay 重连恢复 + `taskflow_updated`/`todo_updated` 结构化帧 | ✅ |
| **P2** | 命名 Profile 与 Worker 契约 | 基于 `roles/loader.py` 扩展 `BoardProfile` 注册表 + `assignee_profile` + 独立记忆目录 + 白名单 | ✅ |
| **P3** | Dispatcher 与可靠性 | claim lock / TTL / 心跳字段 / PID 指纹 / crash reclaim / 失败熔断 / 并发上限 + 接入 `sweeper` | ✅ |
| **P4** | 前端 `/agents` 与看板 UI | 独立 `/agents` 路由 + Subagent 实时树 + Gantt + Kanban 列/卡片 + steer/kill/subtree + 四语言 i18n | ✅ |
| **P5** | 工具面 / HTTP / 文档 / 门禁 | `board_*` 工具 + `/board/*` HTTP + CLI/REST 状态 + 四语言 wiki + parity 同步 | ✅ |

---

## 3. Hermes 能力 → Sherry 落地映射表

| Hermes 机制 | 文件参照 | Sherry 落地方案 | 复用 / 新增 |
|---|---|---|---|
| 8 列状态机 + `manual` 转移矩阵 + `drag_target=False` | `hermes_cli/kanban_workflow.py:114-138` | `agent/tools/board/workflow.py::BoardWorkflow` + `DEFAULT_COLUMNS` + `MANUAL_TRANSITIONS`；`review`/`running`/`scheduled` 锁列 | 新增，语义对齐 |
| `~/.hermes/kanban.db` 单一事实源 | `kanban_db_dispatch.py` | `registry.db` 新增 `kanban_tasks` / `kanban_events` / `kanban_dependencies`，`BaseSQLiteRepository` 子类 | 复用 `pub_base/sqlite_store.py` |
| `delegate_task` fork→join + durable queue | `website/docs/user-guide/features/kanban.md` | `board_dispatch` 调用既有 `delegate_task` / `spawn_subagent_direct`，把 `run_id` 写回任务行 | 复用 `delegate.py` / `spawn/core.py` |
| 命名 profile worker | `kanban_db_dispatch.py`（`_profile_exists_fn` / `_dispatch_profile_allowlist`） | `agent/tools/board/profiles.py` 基于 `RoleDefinition` 扩展 `BoardProfile`（name / model_tier / tools / memory_dir / AGENTS.md） | 复用 `subagent/roles/loader.py` + `config/features/` |
| claim lock / `heartbeat_worker` / `_pid_recycled` / `_reclaim_dead_workers` | `kanban_db_dispatch.py:607,380,1166` | `agent/tools/board/dispatcher.py` + `registry/store_sqlite.py` 增列 `claim_owner` / `claim_expires_at` / `heartbeat_at` / `worker_pid` / `worker_fingerprint` | 新增列 + 复用 `sweeper.py` / `PeriodicBackoff` |
| `check_respawn_guard` / `derive_default_max_in_progress` | `kanban_db_dispatch.py:1558,1863` | `BoardConfig` 内的 `max_in_progress` / `failure_circuit_threshold` / `max_respawn_attempts`，由 `LaneManager.snapshot()` 与 `context_usage_service` 推导并发 | 复用 `LaneManager` / `config/features/` |
| `/agents` 实时树 + Gantt + steer/stop + transcript tail | `ui-tui/src/components/agentsOverlay.tsx` | `client/app/pages/agents/index.vue` + `client/app/components/agents/*` + `client/app/composables/board-*.ts` | 复用 `useSubagentStore` / `subagent-sync.ts` / `SubagentTrajectory.vue` |
| REST/WebSocket 看板 API（约 50 端点） | `plugins/kanban/dashboard/plugin_api.py` | `server/trigger/http/board.py` + `server/trigger/ws/board_ws.py` + 复用 `/subagents/ws` | 新增 + 复用 `WSPushChannel` / `serialize_run` |

---

## 4. 分阶段实施

### P0 — 数据模型、状态机与迁移

**目标**：建立跨会话持久看板的真相源，不与现有三表冲突。

**改动清单**
1. `agent/tools/board/__init__.py`、`workflow.py`：
   - `BoardColumn` enum：`triage / todo / scheduled / ready / running / blocked / review / done / archived`。
   - `DEFAULT_WORKFLOW`：`columns`（8 可见列 + archived）、`drag_target=False` 锁 `scheduled` / `running` / `review`、`MANUAL_TRANSITIONS` 冻结映射（对齐 Hermes `DEFAULT_WORKFLOW`，并补 `review → todo` 落 `ready` 的显式行为而不沿用其 quirk）。
   - `validate_transition(current, target, *, actor, has_live_run, evidence_ok) -> None`，非法转移抛 `BoardTransitionError`；`running` 只允许内核改、`review` 需 reviewer、`done` 需完成契约通过。
2. `agent/tools/board/store_sqlite.py`（继承 `BaseSQLiteRepository`，复用 `resolve_registry_db_path()`）：
   - `kanban_tasks(task_id TEXT PK, column TEXT, title TEXT, body TEXT, assignee_profile TEXT, run_id TEXT, flow_id TEXT, session_id TEXT, dependencies_json TEXT, priority INT, created_at REAL, updated_at REAL, claim_owner TEXT, claim_expires_at REAL, heartbeat_at REAL, worker_pid INT, worker_fingerprint TEXT, attempt INT, terminal_reason TEXT, metadata TEXT)`。
   - `kanban_events(event_id INTEGER PK AUTOINCREMENT, task_id TEXT, kind TEXT, actor TEXT, payload TEXT, created_at REAL)`（评论 / 状态迁移 / 分诊 / 恢复 / 完成事件统一追加，只增不改）。
   - `kanban_dependencies(task_id TEXT, depends_on TEXT, PRIMARY KEY(task_id, depends_on))`（依赖 DAG，独立表便于索引与循环检测）。
   - 索引：`idx_board_column`、`idx_board_profile`、`idx_board_run`、`idx_board_claim`。
   - 乐观锁：`UPDATE kanban_tasks SET ... WHERE task_id=? AND updated_at=?`；冲突抛 `BoardConflictError`。
   - 加法迁移 `_ensure_columns_*`：对已存在 `registry.db` 无破坏性重建，沿用 `todolist/store_sqlite.py:250,269` 的模式。
3. `agent/tools/board/types.py`：`BoardTask`、`BoardEvent`、`BoardTransition` Pydantic 模型 + 序列化白名单（参照 `SERVER_HTTP["subagent_public_fields"]`，禁止泄漏内部路径/策略向量）。
4. 配置：`config/features/agent_side/board.py`（`BoardConfig` TypedDict + 单例实例，经 `config/features/__init__.py` 导出，遵守 `AGENTS/infra.md:984`「一 TypedDict + 一实例，禁止裸 dict」）。

**测试与验收**
- `tests/agent/tools/board/test_workflow.py`：8 列矩阵逐格对照 `MANUAL_TRANSITIONS`；锁列不可拖拽；循环依赖检测。
- `tests/agent/tools/board/test_store_sqlite.py`：`isolated_db` 夹具，建单/改列/追加事件/依赖/乐观锁冲突/加法迁移（在旧 `registry.db` 副本上）。
- `uv run --no-sync pytest -q tests/agent/tools/board` 全绿；`ruff check/format`、`basedpyright agent/ config/` 通过。

---

### P1 — 实时事件粒度与下行控制面

**目标**：把 `/subagents/ws` 从 3 事件升级为完整生命周期，并让前端可实时 steer / kill / killSubtree。

**改动清单**
1. `agent/tools/subagent/hooks/progress.py`：现有 `register_progress_hook` 已存在但未见生产订阅者；在 `spawn/lifecycle.py`、`control/steer.py`、`control/kill.py`、`registry/lifecycle.py` 的关键迁移点补 `fire_progress_hook` / 新增 `fire_status_hook`（`pending → running → interrupted → terminal` 与 `generation` 变化）。**不得**把 hook 放进高频 token chunk 路径。
2. `server/trigger/ws/subagent_ws.py`：
   - 事件扩展：`ready`、`subagent_spawned`、`subagent_status_changed`、`subagent_progress`、`subagent_steered`、`subagent_ended`、`subagent_killed`、`board_task_updated`（若 board 事件合并进同 channel，或独立 `/board/ws`）。
   - 帧体继续复用 `server.trigger.subagent_serialize.serialize_run` 白名单 + 增量 `{"event", "data", "seq", "ts"}`；`seq` 单调递增支撑重连 gap-fill。
   - 下行控制帧：`{"op": "steer"|"kill"|"kill_subtree", "run_id", "payload"}`，经 `can_control_run` + `ControlScope` 鉴权后调 `steer_subagent_run` / `kill_subagent_run_with_cascade`，结果以 `control_ack` 回帧；**禁止**绕过 `main_only` scope。
   - 重连恢复：客户端发 `{"op": "resume", "since_seq": N}` 或沿用 `GET /subagents/runs` gap-fill；服务端保留有界环形缓冲（`WSPushChannel` 已有 2000 帧 deque），超窗回 `resume_snapshot`。
3. `server/trigger/core.py`：在 `/sessions/ws` 补齐 `todo_updated` / `taskflow_updated` 的结构化增量，并明确与 `/subagents/ws` 的分工（会话级清单 vs 跨会话 run 生命周期）。
4. 控制面补前端所需字段到 `SERVER_HTTP["subagent_public_fields"]`（仅增 `run_id` 相关必要项与 `parent_run_id`（如新增）/`heartbeat_at`，白名单变更需同步 `test_subagent_serialize` 契约）。

**测试与验收**
- `tests/server/trigger/ws/test_subagent_ws_events.py`：模拟 hook 触发，断言每类事件帧体符合白名单、无内部字段泄漏、`seq` 单调、seq 超窗回 snapshot。
- `tests/server/trigger/ws/test_subagent_ws_control.py`：`steer`/`kill`/`kill_subtree` 鉴权矩阵（含 `main_only` 拒绝路径）与 `control_ack` 回帧。
- 与既有 `test_subagent_serialize` / `test_subagent_ws` 回归全过；`/subagents/ws` 断线重连不丢 run 状态。

---

### P2 — 命名 Profile 与 Worker 契约

**目标**：让 Kanban 任务可指派给「带独立身份与长期记忆的命名 profile」，而非只有 `executor`/`explore` 两个运行时模式。

**改动清单**
1. `agent/tools/subagent/roles/loader.py` 扩展（或 `agent/tools/board/profiles.py` 复用 `RoleDefinition`）：
   - `BoardProfile`：`name`（稳定标识，允许工作区 `subagent_roles/<name>/AGENTS.md` 覆盖包内 `roles/definitions/<name>/AGENTS.md`）、`display_name`、`description`、`model_tier`、`tools_policy`、`memory_dir`、`default_board`、`max_concurrency`。
   - `load_all_board_profiles()` + 缓存失效 `invalidate_board_profile_cache()`（沿用 `invalidate_role_cache` 模式）。
   - 内置 1–2 个示例 profile（如 `executor` 复用现有定义）；**不预设无依据的自定义角色**。
2. `agent/tools/board/profiles.py`：`resolve_assignee_profile(name)` → `BoardProfile | None`；受 `BoardConfig["profile_allowlist"]` 约束，禁止任意 profile 名注入。
3. 与 spawn 对接：`spawn/core.py::_resolve_spawn_identity` 支持透传 `board_profile`，把 profile 身份注入子 agent 的 `AGENTS.md`/角色提示与记忆目录选择；`SubagentRunRecord` 增可选字段 `board_profile`（加法兼容旧记录）。
4. 记忆目录隔离：profile 的长期记忆落在 `SessionScope` 管理的路径下或 SQLite `kanban_events` 的 profile 维度，**禁止新增裸 `{session_id: state}` 模块级全局**（会触发 `check_structure_debt.py` 的 `bare_session_holders` ratchet）。

**测试与验收**
- `tests/agent/tools/board/test_profiles.py`：工作区覆盖优先、缓存失效、白名单拒绝、旧 `SubagentRunRecord` 反序列化兼容。
- `uv run --no-sync python scripts/checks/check_structure_debt.py` 通过（无新增裸 session holder、无新增 ≥120 行巨型函数；若某函数超阈值必须在同提交内拆分并重刷基线）。

---

### P3 — Dispatcher 与可靠性加固

**目标**：把 Kanban 队列真正「跑起来」，并具备 claim、心跳、崩溃回收与失败熔断。

**改动清单**
1. `agent/tools/board/dispatcher.py`：
   - `dispatch_once(conn, *, spawn_fn, profile_resolver) -> list[DispatchResult]`：
     - 按列优先级选 `ready` / `review` 中依赖已 `done`、无活 `run_id`、profile 在白名单内的任务；
     - 原子 claim：`UPDATE ... SET claim_owner=?, claim_expires_at=?, attempt=attempt+1 WHERE task_id=? AND claim_owner IS NULL ...`，保证单任务单派发；
     - 调 `delegate_task` / `spawn_subagent_direct`，回写 `run_id` 并把列推进 `running`；`review` 列按 `BoardConfig["review_dispatch_enabled"]` 单独控制。
   - `heartbeat_task(task_id, pid, fingerprint)` + `reclaim_expired_claims(conn)`（TTL 到期且 `_pid_alive` / `worker_fingerprint` 不匹配才回收，防 PID 复用误杀）。
   - `circuit_break(conn, task_id)`：连续失败达 `BoardConfig["failure_circuit_threshold"]` 移入 `blocked` 并写 `kanban_events`，防 respawn 风暴（对齐 `_DeadWorker` / `check_respawn_guard` 语义）。
   - 并发上限 `resolve_max_in_progress()`：由 `LaneManager.snapshot()` + `context_usage_service` 派生，不硬编码。
2. 接入现有 `agent/tools/subagent/registry/sweeper.py::_do_sweep()`：在既有 12 步之后追加 `board` 分支（`reclaim_expired_claims` / `detect_stale_running` / `reconcile_orphaned_running` / 未交付补发）；共享 `PeriodicBackoff`，**不新建第二条 sweeper 循环**。
3. 完成契约：`agent/tools/board/completion.py::evaluate_done_contract(task)`——检查关联 `run_id` 终态为 `ok`、关联 `flow_id`（若有）终态、验证证据（`agent/tools/taskflow/evidence_collector.py` / `todolist/verify_gate.py` 语义）；通过才允许 `review → done`，否则留 `review` 并附原因事件。
4. 与 HITL：`blocked` / `review` 的人工决策路径接 `KanbanTriage` 的**输出侧**而非class名复用；人工通过 `/board/*` 或 `board_*` 工具改列，触发 `board_task_updated` 事件。

**测试与验收**
- `tests/agent/tools/board/test_dispatcher.py`：claim 互斥（并发两 dispatcher 只一个拿到）、TTL 回收、PID 指纹不匹配回收、依赖未满足不派发、熔断、完成契约正/负例。
- `tests/agent/tools/board/test_sweeper_integration.py`：board 回收挂接在既有 sweeper，不新增定时器。
- 不引入 `asyncio.create_task` 泄漏；`check_shutdown_wiring.py` 与 `check_repo_boundaries.py` 通过。

---

### P4 — 前端 `/agents` 实时工作台与 Kanban 看板

**目标**：交付独立路由页 + 树/时间线/看板三视图，复用现有 store 与 Dexie 缓存。

**改动清单**
1. 新页面 `client/app/pages/agents/index.vue`（Nuxt 文件路由，与 `pages/home/index.vue` 平级）：
   - 顶栏：视图切换（实时树 / 时间线 / 看板）、profile 筛选、状态筛选、会话范围（当前 / 全部）。
   - 数据入口：`useBoardStore`（新增）+ `useSubagentStore` / `subagent-sync.ts`，首次 `fetchBoardTasks` + Dexie 缓存，WS 增量经类型化 adapter 落 store（**不直发全局 mitt 原始 frame**，遵循 F12/F13/F14）。
2. `client/app/components/agents/`：
   - `AgentTree.vue`：父子层级（由 `requester_session_key` / `spawned_by` / `depth` 构建，**前端不重算 DAG**，与 `stores/taskflow.ts:18-19`、`stores/todo.ts:38-40` 一致）、generation、状态徽标、耗时、token/成本（来自 `/stats/tokens` 或 run 指标）。
   - `AgentTimeline.vue`：Gantt 时间线（`started_at` / `ended_at`），hover 显示任务与结果摘要。
   - `AgentDetailPane.vue`：复用 `SubagentActivityPanel.vue` 的 live/summary/steer 与 `SubagentTrajectory.vue`（transcript tail）；新增 `kill` / `killSubtree` 按钮（走 P1 下行控制帧或 `POST /subagents/steer` + 新增 `POST /subagents/kill`）。
   - `KanbanBoard.vue`：8 列（+ archived 筛选）、卡片显示 title / profile / run 状态 / 依赖 / 尝试次数、锁列禁拖、拖拽调 `PATCH /board/tasks/:id` 并展示转移错误、点击卡片打开 `AgentDetailPane` + `kanban_events` 评论时间线。
3. 新 store / composable：
   - `client/app/stores/board.ts`（Pinia，tasks / events / dependencies / cursor / loading）。
   - `client/app/composables/board-sync.ts`（订阅类型化 `/subagents/ws` + `/board/ws` 或统一 channel，重连 `resume` + gap-fill）。
   - `client/app/composables/bridge/board.ts`（独立 typed-HTTP 模块；**不往 `bridge/session.ts` 1186 行 grab-bag 继续堆**，遵循 F5）。
   - Dexie 表扩展：`client/app/composables/db.ts` 增 `boardTasks` / `boardEvents`（沿用 `toCached*` / `readCached*` 范式）。
4. i18n：新增 `client/app/i18n/locales/components/{AgentTree,AgentTimeline,KanbanBoard,AgentDetailPane}.json` 四语言齐备；中央 locale `zh/en/ja/ko.json` 如需新增 key 必须四文件同步（门禁 `pnpm run check:i18n`）。

**测试与验收**
- `client/app/components/__tests__/`、`client/app/stores/__tests__/`、`client/app/composables/__tests__/` 增：树构建、时间线排序、列转移禁用、WS 增量合并与重连恢复、kill/steer 调用封装。
- `pnpm run typecheck`、`pnpm test:unit`、`pnpm test:integration`、`pnpm run dpdm`、`pnpm run check:i18n`、`knip --no-progress`、`eslint "app/composables/use*.ts" --quiet` 全过。
- Playwright e2e（按需）：打开 `/agents` → 看到子代理树 → steer 一条 → 看到状态迁移 → kill 一棵子树 → 卡片/树同步更新。

---

### P5 — 工具面、HTTP、文档与门禁同步

**目标**：让 Agent、CLI、Dashboard 三入口共用同一看板，且文档/门禁零漂移。

**改动清单**
1. 工具注册（遵守 `AGENTS/infra.md:986` / `CONTRIBUTING.md:51-55`）：
   - `agent/tools/board/tools/`：`board_create` / `board_list` / `board_move` / `board_comment` / `board_dispatch` / `board_dependencies`。
   - 每个 `@tool("...")` 声明 `metadata["scope"]` 与 `concurrent_safe`；经 `build_board_tools()` 注册进 `agent/tools/__init__.py::_MAIN_TOOLS_BUILDERS`。
2. HTTP 路由 `server/trigger/http/board.py`（在 `server/trigger/http/__init__.py` 副作用 import）：
   - `GET /board/tasks`、`POST /board/tasks`、`PATCH /board/tasks/:id`、`POST /board/tasks/:id/comments`、`POST /board/tasks/:id/dispatch`、`GET /board/tasks/:id/events`、`GET /board/profiles`、`GET /board/workflow`。
   - `POST /subagents/kill`（补 P4 前端 kill 调用；复用 `control/kill.py` + `can_control_run`）。
   - 鉴权与 `serialize_run` 同源策略，禁止泄漏 `PUBLIC_FIELDS` 外的 run 内部字段。
3. 文档与四语言：
   - 新增 `wiki/multi-agent-board/README.md` + `README.{zh.md,ja.md,ko.md}`（四语言齐备，满足 `check_docs_parity.py` 自动发现与组对校验；英文正文禁止 CJK，ja/ko 禁止 `scripts/data/simplified_chinese_only.txt` 中的简体专属字）。
   - 同步 `AGENTS.md`、`AGENTS/infra.md`（新增子系统入口与约定）、`client/docs/` 与 `client/docs/zh/`（若涉及前端事件协议）。
   - **不改动** README 根目录四语言 parity 结构，除非新增入口链接；若改则四语言同改。
4. 门禁同步（本轮刚完成合并的体系，务必保持一致）：
   - `scripts/verify_steps.json`：新增 board 测试与检查命令；运行 `uv run --no-sync python scripts/check_verify_parity.py` 确保与 `.github/workflows/ci.yml` parity。
   - `scripts/checks/structure_debt_baseline.json`：若 P0–P3 减少了巨型函数/裸 holder，可用 `--update` 重刷基线（**只允许下降**）；禁止为通过门禁而放宽阈值。
   - `scripts/hooks/pre-push-static.sh`：无需新增独立检查项（沿用已合并的 7 项），除非引入新的静态约束。
   - `client/scripts/i18n-align-core.mjs` / `pnpm run check:i18n`：四语言 key 一致。

---

## 5. 测试矩阵与验收门禁（全量）

按 `scripts/verify_steps.json` 的 `fast` / `full` 口径，本计划全阶段完成后须一次全过：

| 类别 | 命令 | 归属 |
|---|---|---|
| 后端单测 | `uv run --no-sync pytest -q tests/agent/tools/board tests/agent/tools/subagent tests/server/trigger/ws` | P0–P3 |
| 后端静态 | `uv run --with ruff ruff check . && uv run --with ruff ruff format --check .`、`uv run --no-sync basedpyright agent/ server/ runtime/ config/ pub/`、`lint-imports` | 全阶段 |
| 结构债 ratchet | `uv run --no-sync python scripts/checks/check_structure_debt.py` | P0–P3（不新增巨型函数/裸 session holder） |
| 仓库边界 / 关闭接线 | `check_repo_boundaries.py`、`check_shutdown_wiring.py`、`check_no_chinese_comments.py --all` | P1/P3 |
| verify/CI parity | `uv run --no-sync python scripts/check_verify_parity.py` | P5 |
| 文档三门禁 | `check_docs_parity.py`、`check_doc_links.py`、`check_doc_language.py` | P5 |
| 前端 | `pnpm run typecheck`、`pnpm test:unit`、`pnpm test:integration`、`pnpm run dpdm`、`pnpm run check:i18n`、`knip --no-progress`、`eslint "app/composables/use*.ts" --quiet` | P4 |
| 覆盖率棘轮 | 既有 `coverage-ratchets.yml` 8 job + `diff-cover ≥60%` | 全阶段 |

**量化验收指标**
- 无新增 ≥120 行巨型函数、无新增模块级裸 `{session_id: state}` holder（结构债 ratchet 单向）。
- `/subagents/ws` 事件种类 ≥7（含控制回帧），重连后 active run 状态与服务端一致、无丢帧。
- `dispatch_once` 并发 claim 互斥率 100%；崩溃/过期 claim 100% 可回收且不误杀活 worker。
- `/agents` 页面在 4 语言下 i18n key 零缺失；前端 `typecheck` 与单测全过。
- 文档三门禁 + parity 全过；既有 TaskFlow/Todolist/Subagent 回归零失败。

---

## 6. 与现有设计债 / 门禁体系的关系（约束与机会）

| 现有债 / 门禁 | 本计划的约束 | 顺带收益 |
|---|---|---|
| D24（subagent 注册表状态碎片 22 模块） | `board` 状态必须聚合进 `BoardTask` + 单一 `store_sqlite.py`，**不得**新增散落的模块级 dict | 为后续 D24 收敛提供聚合样板 |
| D28（agent↔runtime 紧耦合，71 文件 import runtime 状态） | 新代码用依赖注入（Dispatcher 接收 `spawn_fn` / `profile_resolver`），禁止新增函数内 `from runtime import state_register...` | 不扩大耦合面 |
| F12/F13/F14（两条并行事件路径、全局 mitt、直消费后端 frame） | 新事件走类型化 adapter + session-scoped dispatcher；前端 `board-sync.ts` 统一入口 | 不加重可维护性三角债 |
| F5（`bridge/session.ts` 1186 行 grab-bag） | 新增 `composables/bridge/board.ts` 独立模块 | 避免继续膨胀 F5 |
| D21（`code_intel` 绕过 `BaseSQLiteRepository`） | `board/store_sqlite.py` 必须继承 `BaseSQLiteRepository` | 复用而非再绕 |
| 结构债 ratchet（`check_structure_debt.py`） | 新增函数 <120 行、状态走 `SessionScope` / SQLite，不新增裸 holder | 基线只降不升 |
| verify/CI parity + 合并后门禁体系 | 新命令同步 `verify_steps.json`，不新增重复 workflow | 保持 2 条实际运行工作流收敛 |

---

## 7. 风险、回滚与不降级原则

| 风险 | 缓解 |
|---|---|
| 双写状态导致真相分裂 | §1.1 正交原则：Kanban 只存列状态与引用，执行态只读 `subagent_runs` / `task_flows` |
| `registry.db` 加法迁移影响既有三表 | 只 `CREATE TABLE IF NOT EXISTS` + 加法 `ALTER TABLE`，先在旧库副本上测（`test_store_sqlite.py`），不动既有行 |
| 新增 ws 事件冲击现有前端 | 事件名前缀隔离，旧 `ready`/`subagent_spawned`/`subagent_ended` 语义与 `PUBLIC_FIELDS` 保持不变；新前端按 `seq` 增量消费 |
| Dispatcher 抢跑消耗 token | 默认 `review_dispatch_enabled=False`、`max_in_progress` 保守派生、失败熔断；遵循 `计划_降低子代理冷启动与模型调用成本_20261220.md` 的降本约束 |
| 结构债 / 覆盖率门禁回退 | 每阶段单独跑门禁；超阈值在同提交内拆分函数并重刷基线，绝不放宽阈值或加 allowlist |
| 四语言 parity 破坏 | 新增 wiki/README 一次写齐四语言；变更中央 locale 四文件同改并跑 `check_docs_parity.py` + `check:i18n` |

**回滚粒度**：P0–P5 每阶段独立提交（Angular conventional + pathspec-only），任一阶段门禁失败即 `git revert` 该阶段提交，不影响前序阶段。

---

## 8. 执行顺序与依赖图

```
P0 (数据模型/状态机)
 ├── P1 (实时事件与控制面) ──┐
 └── P2 (命名 Profile)      ├──> P3 (Dispatcher/可靠性)
                            │         │
                            └─────────┴──> P4 (前端 /agents + 看板)
                                              │
                                              └──> P5 (工具/HTTP/文档/门禁同步)
```

- P0 是所有阶段前提。
- P1 与 P2 可并行（P2 的 `board_profile` 字段依赖 P0 表结构，但不依赖 P1 事件）。
- P3 依赖 P0 + P2（Dispatcher 需 profile 解析）。
- P4 依赖 P1（控制下行帧）+ P3（任务可被派发与回收）+ P0（协议）。
- P5 收尾，统一同步工具、HTTP、文档与门禁基线。

---

## 9. 完成与删除标准

与 `TODO/` 既有计划一致，全部满足后本计划从 `TODO/` 删除（或移入归档）：

1. P0–P5 全部落地且每阶段可独立验收；
2. §5 测试矩阵与量化验收指标全部达成；
3. `/agents` 页面可完成「查看子代理树 → 查看时间线 → steer / kill 子树 → 看板拖拽改列 → 派发与人工接管」端到端闭环；
4. 四语言 wiki 与 i18n 齐备，文档三门禁、parity、结构债 ratchet 全过，CI 两条工作流（`CI` + `Coverage ratchets`）全绿；
5. 现有 TaskFlow / Todolist / Subagent 回归零失败，且未新增巨型函数或裸 session holder。
