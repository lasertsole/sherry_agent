# 计划：持久 Worker 队列、Dispatcher、心跳/崩溃回收与多 Board

> - 日期：2026-12-27（基线 HEAD `a7a4b15a`）
> - 状态：待评审 / 未实施（本文件仅出计划，不含代码改动）
> - 拆分来源：原《Sherry 多 Agent 看板与 Subagent 实时面板》计划已删除，其中「持久 worker 队列 / Dispatcher / 心跳 / 崩溃回收 / 多 board」独立成本计划；**跨卡主动拉取 / 评论交接 / swarm 黑板**见 `TODO/计划_跨卡信息共享与Swarm黑板_20261227.md`。
> - 对标对象：`/home/honor/Desktop/project/hermes-agent`（`hermes_cli/kanban_db.py`、`kanban_db_dispatch.py`、`kanban_db_boards.py`、`kanban_workflow.py`、`gateway/kanban_watchers_dispatcher.py`）。
> - 边界：本计划只负责**队列持久化、状态机、派发调度与 worker 生命周期可靠性**；不设计跨卡内容交换协议（由跨卡信息共享计划承担），但为后者提供 `kanban_tasks` / `kanban_events` / `task_attachments` 表与 `board_id` 作用域底座。

## 0. 结论先行与现状基线

Sherry 已有完整的**会话内**执行与编排底座，缺的是**跨会话、跨 board、可人工建单、带 worker 生命周期防护的持久队列**。不重造现有三表，只在其上叠加正交的队列层。

| 层 | 已有资产 | 精确位置 |
|---|---|---|
| 共享存储 | 单 SQLite `registry.db`（WAL + busy_timeout + `BaseSQLiteRepository` 一次性 DDL），`subagent_runs` / `task_flows` / `todos` 三表同库 | `config/path.py:508-516::resolve_registry_db_path`、`agent/tools/pub_base/sqlite_store.py` |
| 执行记录 | `SubagentRunRecord` 三套嵌套状态、`register_run` / `list_descendant_runs` / `finalize_pending_orphan` | `agent/tools/subagent/types/registry.py:113-272`、`registry/{state,memory,queries,lifecycle}.py` |
| 编排 / 并发 | `delegate_task`、`spawn_subagent_direct`、`LaneManager`（5 lane + `snapshot()`）、全局 `subagent_max_concurrent=8`、单父 `max_children_per_agent=5` | `agent/tools/subagent/delegate.py:342`、`spawn/core.py:1033,1075`、`config/features/infra_side/lane_system.py:43`、`runtime/lane/core.py:239` |
| 可靠性 | `sweeper`（死 TaskFlow 步、孤儿 run、delivery 补发、pressure prune、worktree 清理）、`orphan/recovery`（wedged/aborted/recoverable）、`PeriodicBackoff` | `agent/tools/subagent/registry/sweeper.py:166-291`、`orphan/recovery.py:36,131,172` |
| 权限 / 控制 | `can_control_run`、`ControlScope`、`sessions_steer` / `sessions_send` / `sessions_kill` | `agent/tools/subagent/control/{controller,steer,send,kill}.py` |
| 配置约定 | 一 TypedDict + 一单例，禁止裸 dict | `config/features/__init__.py`、`AGENTS/infra.md:984` |

**命名冲突约束**：`agent/middlewares/humanInTheLoop/gates.py:178::KanbanTriage` 是失败升级人工分诊中间件，与看板 UI 无关；新模块统一用 `board` / `kanban_board` 前缀，不得复用 `KanbanTriage`。

### 0.1 Hermes 精确差距矩阵

| 能力 | Hermes 实现 | Sherry 现状 | 缺口 |
|---|---|---|---|
| 持久队列真相源 | `~/.hermes/kanban.db`（6 表：`tasks` / `task_links` / `task_comments` / `task_events` / `task_runs` / `task_attachments`，`kanban_db.py:776-983`） | 无独立持久队列；`todos` / `task_flows` 均单会话 | 真缺口 |
| 8 列状态机 | `kanban_workflow.py:110-142`，`manual` 转移矩阵 + `drag_target=False` 锁列 | `todos` 4 态 / `task_flows` 5 态 / `ExecutionStatus` 4 态相互独立 | 真缺口 |
| Dispatcher + claim lock | `kanban_db_dispatch.py:1981,2206,2326`：`dispatch_once` / `_tick_spawn_budget` / `_dispatch_once_locked`，原子 claim | 无队列级 claim，靠 `LaneManager` 与 per-run `_terminal_locks` | 真缺口 |
| 心跳 / 崩溃回收 | `heartbeat_worker:607`、`_reclaim_dead_workers:1166`、`_pid_alive:310`、`_process_fingerprint:366`、`_pid_recycled:395`、`check_respawn_guard:1558` | sweeper/orphan 覆盖 asyncio.Task 与会话孤儿；**无 run 级 `heartbeat_at` / `claim_owner` / PID 指纹** | 真缺口 |
| 并发上限与内存闸门 | `derive_default_max_in_progress:1863`（`clamp(MemTotal/512MB, 2, 8)`）、`_memory_pressure_level:1962`、per-profile cap | `LaneManager` 提供 snapshot；无队列级派生与内存压力闸门 | 部分缺口 |
| 多 board 隔离 | `kanban_db.py:3-9`：default 在 `<root>/kanban.db`，其余在 `<root>/kanban/boards/<slug>/`；env pin 使「a worker on one board never sees other boards」；`kanban_db_boards.py:412,419,486` + `list_boards()` | 无 board 维度；`registry.db` 全局单命名空间 | 真缺口 |

## 1. 设计原则与边界

1. **不双写状态**：`kanban_tasks` 只存**列状态 + 引用 + claim/心跳元数据**，执行态真相仍归 `subagent_runs` / `task_flows`。`kanban_tasks.status`（看板列）与 `ExecutionStatus` / `TaskFlowStatus` 正交，禁止两侧同步同一字段。
2. **不新建独立 SQLite 文件**：沿用 `resolve_registry_db_path()` 单库多表，复用 `BaseSQLiteRepository`（WAL、busy_timeout、一次性 DDL），避免重蹈 D21（绕过基类）覆辙。多 board 用 `board_id` 列 + 强制作用域过滤实现，而非多文件。
3. **不照搬独立 OS 进程 worker**：Sherry 子代理由 `LaneManager` + asyncio.Task 管理且支持 worktree 隔离；Dispatcher 只做「队列 → `delegate_task` / `spawn_subagent_direct`」的派发与 claim/心跳/回收。进程级 worker 后端留作可选评估，不默认拉起。
4. **不新建第二条 sweeper 循环**：可靠性回收挂接现有 `sweeper.py::_do_sweep()`，共享 `PeriodicBackoff`。
5. **不扩大设计债**：遵循 `TODO/计划_设计模式审计_20261222.md` 的 D24（状态聚合，禁止散落模块级 dict）、D28（依赖注入，禁止函数内 `from runtime import state_register...`）、D21（复用 `BaseSQLiteRepository`）；新增函数 <120 行、状态走 `SessionScope` / SQLite，不新增模块级裸 `{session_id: state}` holder（结构债 ratchet 单向）。
6. **不强制 GitHub PR 完成契约**：等价完成契约复用 `todolist/verify_gate.py` + `taskflow/evidence_collector.py` + `check_verify_parity.py` + CI 必过门禁。

## 2. 阶段总览

| 阶段 | 主题 | 交付物 | 可独立验收 |
|---|---|---|---|
| **W0** | 数据模型、8 列状态机、多 board 与迁移 | `kanban_tasks` / `kanban_events` / `kanban_dependencies` 表 + `BoardWorkflow` + `BoardScope` + `BoardConfig` + 单测 | ✅ |
| **W1** | 命名 Profile 与 Worker 契约 | 基于 `roles/loader.py` 的 `BoardProfile` 注册表、白名单、与 spawn 身份对接 | ✅ |
| **W2** | Dispatcher 与并发/内存闸门 | `dispatch_once`、原子 claim、并发上限派生、内存压力闸门、接入 `delegate_task` | ✅ |
| **W3** | 心跳、PID 指纹、崩溃回收与熔断 | `heartbeat` / `reclaim_expired_claims` / `_pid_recycled` 等价实现、挂接 sweeper、失败熔断、完成契约 | ✅ |
| **W4** | 工具面 / HTTP / 文档 / 门禁同步 | `board_*` 工具、`/board/*` HTTP、四语言 wiki、verify/CI parity | ✅ |

## 3. 分阶段实施

### W0 — 数据模型、状态机、多 Board 与迁移

1. `agent/tools/board/__init__.py`、`workflow.py`：
   - `BoardColumn` enum：`triage / todo / scheduled / ready / running / blocked / review / done / archived`。
   - `DEFAULT_WORKFLOW`：`columns`（8 可见列 + archived）、`drag_target=False` 锁 `scheduled` / `running` / `review`、`MANUAL_TRANSITIONS` 冻结映射（对齐 `kanban_workflow.py:114-138`）。
   - `validate_transition(current, target, *, actor, has_live_run, evidence_ok) -> None`，非法抛 `BoardTransitionError`；`running` 只允许内核改、`review` 需完成契约通过。
2. `agent/tools/board/store_sqlite.py`（继承 `BaseSQLiteRepository`，复用 `resolve_registry_db_path()`）：
   - `kanban_tasks(board_id TEXT NOT NULL DEFAULT 'default', task_id TEXT NOT NULL, column TEXT, title TEXT, body TEXT, assignee_profile TEXT, run_id TEXT, flow_id TEXT, session_id TEXT, priority INT, created_at REAL, updated_at REAL, claim_owner TEXT, claim_expires_at REAL, heartbeat_at REAL, worker_pid INT, worker_fingerprint TEXT, attempt INT, terminal_reason TEXT, metadata TEXT, PRIMARY KEY(board_id, task_id))`。
   - `kanban_events(event_id INTEGER PK AUTOINCREMENT, board_id TEXT, task_id TEXT, kind TEXT, actor TEXT, payload TEXT, created_at REAL)`（只增不改；本表同时是跨卡信息共享计划的事件底座）。
   - `kanban_dependencies(board_id TEXT, task_id TEXT, depends_on TEXT, PRIMARY KEY(board_id, task_id, depends_on))`。
   - 索引：`idx_board_column` / `idx_board_profile` / `idx_board_run` / `idx_board_claim`（均含 `board_id` 前导列）。
   - 乐观锁：`UPDATE ... WHERE board_id=? AND task_id=? AND updated_at=?`，冲突抛 `BoardConflictError`；加法迁移 `_ensure_columns_*` 对旧 `registry.db` 无破坏，先在旧库副本上测。
3. **多 board 作用域**（对齐 `kanban_db.py:3-9` 与 `kanban_db_boards.py` 的物理隔离语义）：
   - `agent/tools/board/scope.py`：`BoardScope` 基于 ContextVar 的 `board_id` 绑定（默认 `default`），所有 store 读写、Dispatcher、工具、HTTP 强制带 `board_id`，**不加 board_id 的查询一律拒绝**（防跨 board 串读）。
   - `board_id` 白名单：`board slug` 只允许 `[a-z0-9][a-z0-9_-]*`，`resolve_board_id(name)` 校验存在性；Dispatcher 与 worker 通过 env `SHERRY_BOARD_ID` pin 注入，worker 运行期不可改。
   - `list_boards()` / `create_board()` / `delete_board()`（删 board 前确认无 `running` 任务）；默认 board 不可删。
4. `agent/tools/board/types.py`：`BoardTask` / `BoardEvent` / `BoardTransition` Pydantic 模型 + 序列化白名单（禁止泄漏内部路径/策略向量，参照 `SERVER_HTTP["subagent_public_fields"]`）。
5. 配置：`config/features/agent_side/board.py`（`BoardConfig` TypedDict + 单例，经 `config/features/__init__.py` 导出）——含 `max_in_progress`、`claim_ttl_seconds`、`heartbeat_interval_seconds`、`failure_circuit_threshold`、`max_respawn_attempts`、`profile_allowlist`、`review_dispatch_enabled=False`。

**测试与验收**：`tests/agent/tools/board/test_workflow.py`（8 列逐格 + 锁列 + 循环依赖）、`test_store_sqlite.py`（`isolated_db` 夹具、CRUD/乐观锁/加法迁移）、`test_board_scope.py`（跨 board 串读必拒、slug 白名单、默认 board 不可删）；`ruff` + `basedpyright agent/ config/` 全过。

### W1 — 命名 Profile 与 Worker 契约

1. `agent/tools/subagent/roles/loader.py` 扩展（或 `agent/tools/board/profiles.py` 复用 `RoleDefinition`）：`BoardProfile`（`name` / `display_name` / `description` / `model_tier` / `tools_policy` / `memory_dir` / `default_board` / `max_concurrency`）；工作区 `subagent_roles/<name>/AGENTS.md` 覆盖包内 `roles/definitions/<name>/AGENTS.md`；`load_all_board_profiles()` + `invalidate_board_profile_cache()`（沿用 `invalidate_role_cache`）。
2. `resolve_assignee_profile(name, *, board_id)` 受 `BoardConfig["profile_allowlist"]` 约束，禁止任意 profile 名注入。
3. 与 spawn 对接：`spawn/core.py::_resolve_spawn_identity` 支持透传 `board_profile` 与 `board_id`，`SubagentRunRecord` 增可选字段 `board_profile` / `board_id`（加法兼容旧记录）。
4. 记忆目录落在 `SessionScope` 管理路径或 `kanban_events` 的 profile 维度，**禁止新增裸模块级全局**。

**测试与验收**：`tests/agent/tools/board/test_profiles.py`（覆盖优先、缓存失效、白名单拒绝、旧记录反序列化）；`check_structure_debt.py` 通过。

### W2 — Dispatcher 与并发/内存闸门

1. `agent/tools/board/dispatcher.py`：
   - `dispatch_once(conn, *, spawn_fn, profile_resolver, board_id) -> list[DispatchResult]`（依赖注入，守 D28）：按优先级选依赖已 `done`、无活 `run_id`、profile 在白名单内的 `ready` 任务；原子 claim `UPDATE ... SET claim_owner=?, claim_expires_at=?, attempt=attempt+1 WHERE board_id=? AND task_id=? AND claim_owner IS NULL ...`；调 `delegate_task` / `spawn_subagent_direct`，回写 `run_id` 并推进 `running`。
   - `resolve_max_in_progress()`：由 `LaneManager.snapshot()` + `derive_memory_cap()`（对齐 `derive_default_max_in_progress:1863`，`clamp(MemTotal/512MB, 2, 8)`）保守派生，不硬编码；`_memory_pressure_level` 等价实现（critical 不派发、elevated 最多 1）。
   - 依赖解锁：`kanban_dependencies` 全父 `done` 才提升 `ready`（对齐 `recompute_ready:2036` + Kahn 环检测 `kanban_db_graph.py:54-87`）。
2. 不新建派发定时器：Dispatcher 由现有 sweeper 周期与队列事件驱动；`flow_dispatch_lock` 等价串行化临界区。

**测试与验收**：`tests/agent/tools/board/test_dispatcher.py`（并发两 dispatcher claim 互斥 100%、依赖未满足不派发、并发上限/内存闸门、环检测）；不引入 `asyncio.create_task` 泄漏。

### W3 — 心跳、PID 指纹、崩溃回收与完成契约

1. `agent/tools/board/dispatcher.py` 补可靠性：
   - `heartbeat(task_id, pid, fingerprint, board_id)` 更新 `heartbeat_at`；worker 侧周期上报（复用 `PeriodicBackoff`）。
   - `reclaim_expired_claims(conn, board_id)`：仅当 `claim_expires_at` 到期 **且** `_pid_alive` / `worker_fingerprint` 不匹配才回收（对齐 `_pid_recycled:395`，防 PID 复用误杀活 worker）；回收后写 `kanban_events` 并重置 `claim_owner`。
   - `circuit_break(conn, task_id)`：连续失败达 `failure_circuit_threshold` 移入 `blocked` 并写事件，防 respawn 风暴（对齐 `check_respawn_guard:1558`）。
2. 挂接 `agent/tools/subagent/registry/sweeper.py::_do_sweep()`：既有步骤之后追加 `board` 分支（`reclaim_expired_claims` / `detect_stale_running` / `reconcile_orphaned_running` / 未交付补发），共享 `PeriodicBackoff`，**不新增第二条 sweeper 循环**。
3. `agent/tools/board/completion.py::evaluate_done_contract(task)`：检查关联 `run_id` 终态 `ok`、关联 `flow_id`（若有）终态、验证证据（`evidence_collector.py` / `verify_gate.py` 语义）；通过才允许 `review → done`，否则留 `review` 并附原因事件。
4. `blocked` / `review` 的人工决策接 `KanbanTriage` 的**输出侧**（不复用类名），通过 `/board/*` 或 `board_*` 改列触发 `board_task_updated` 事件。

**测试与验收**：`tests/agent/tools/board/test_dispatcher.py` 补 TTL 回收、PID 指纹不匹配回收、活 worker 不误杀、熔断、完成契约正负例；`test_sweeper_integration.py` 确认挂接既有 sweeper 无新定时器；`check_shutdown_wiring.py`、`check_repo_boundaries.py` 全过。

### W4 — 工具面、HTTP、文档与门禁同步

1. 工具注册（遵守 `AGENTS/infra.md:986`）：`agent/tools/board/tools/` 下 `board_create` / `board_list` / `board_move` / `board_dispatch` / `board_boards`；每个 `@tool` 声明 `metadata["scope"]` 与 `concurrent_safe`，经 `build_board_tools()` 注册进 `_MAIN_TOOLS_BUILDERS`。评论与跨卡读取工具归跨卡信息共享计划。
2. HTTP `server/trigger/http/board.py`（在 `server/trigger/http/__init__.py` 副作用 import）：
   - `GET/POST /board/tasks`、`PATCH /board/tasks/:id`、`POST /board/tasks/:id/dispatch`、`GET /board/boards`、`POST /board/boards`、`GET /board/workflow`、`GET /board/profiles`。
   - 所有路由经 `BoardScope` 校验 `board_id`，鉴权与 `serialize_run` 同源，禁止泄漏白名单外 run 字段。
3. 文档四语言：新增 `wiki/multi-agent-board/README.md` + `README.{zh.md,ja.md,ko.md}`（英文禁止 CJK，ja/ko 禁止简体专属字）；同步 `AGENTS.md` / `AGENTS/infra.md`；不破坏根目录 README 四语言 parity。
4. 门禁同步：`scripts/verify_steps.json` 增 board 测试命令并跑 `check_verify_parity.py`；结构债基线若下降用 `--update` 重刷（**只允许下降**）；`pre-push-static.sh` 沿用既有 7 项。

## 4. 测试矩阵与量化验收

| 类别 | 命令 |
|---|---|
| 后端单测 | `uv run --no-sync pytest -q tests/agent/tools/board tests/agent/tools/subagent tests/server/trigger` |
| 后端静态 | `ruff check/format`、`basedpyright agent/ server/ runtime/ config/ pub/`、`lint-imports` |
| 结构债 ratchet | `uv run --no-sync python scripts/checks/check_structure_debt.py`（只降不升） |
| 边界 / 关停接线 | `check_repo_boundaries.py`、`check_shutdown_wiring.py`、`check_no_chinese_comments.py --all` |
| verify/CI parity + 文档三门禁 | `check_verify_parity.py`、`check_docs_parity.py`、`check_doc_links.py`、`check_doc_language.py` |
| 覆盖率棘轮 | `coverage-ratchets.yml` 8 job + `diff-cover ≥60%` |

**量化指标**：并发 claim 互斥率 100%；过期/崩溃 claim 100% 可回收且活 worker 0 误杀；跨 board 串读 0 次；无新增 ≥120 行巨型函数或模块级裸 session holder；既有 TaskFlow / Todolist / Subagent 回归零失败。

## 5. 风险、回滚与执行顺序

```
W0 (模型/状态机/多 board) ──> W1 (Profile) ──> W2 (Dispatcher) ──> W3 (心跳/回收/契约) ──> W4 (工具/HTTP/文档)
```

- **风险与缓解**：双写状态 → §1 正交原则；多 board 串读 → ContextVar 强制 `board_id` + 无参查询拒绝；`registry.db` 加法迁移影响既有三表 → 只 `CREATE TABLE IF NOT EXISTS` + 加法 `ALTER TABLE`、旧库副本先测；Dispatcher 抢跑耗 token → 默认 `review_dispatch_enabled=False` + 保守并发派生 + 熔断；结构债回退 → 每阶段单独跑门禁，超阈值同提交拆分而非放宽。
- **回滚粒度**：W0–W4 每阶段独立提交（Angular conventional + pathspec-only），任一阶段门禁失败即 `git revert` 该阶段提交。

## 6. 完成与删除标准

1. W0–W4 全部落地且每阶段可独立验收；
2. §4 测试矩阵与量化指标全过，CI 两条工作流（`CI` + `Coverage ratchets`）全绿；
3. 端到端闭环：建单 → 分诊 → 派发 → 心跳 → 崩溃回收 → 完成契约 → `done`，且多 board 互不串扰；
4. 四语言 wiki / i18n 齐备，文档三门禁 + parity + 结构债 ratchet 全过，既有执行语义零回归。
