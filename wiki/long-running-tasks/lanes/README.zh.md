# 🚦 并发 Lane — MAIN · SUBAGENT · BACKGROUND_REVIEW · NESTED

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> [Long-Running Tasks](../README.zh.md) 的一部分：进程级并发 Lane（MAIN、SUBAGENT、BACKGROUND_REVIEW、NESTED），约束子 Agent、后台评审 与嵌套回复轮次。

---

## 🚦 并发 Lane

长时工作不会无界地扇出：每个分离出的子 Agent、每次后台评审、每个嵌套的 `sessions.send` 回复 turn，都必须先经过一个**进程级 lane**。lane 是 `asyncio.Semaphore` 加 `active`/`queued` 计数器（`runtime/lane/core.py`）；超限的工作**按 FIFO 排队**而不是被拒绝。

| Lane | 约束对象 | 默认并发 | 配置键 |
| :--- | :--- | :--- | :--- |
| `MAIN` | 主 Agent turn（`server/service/stream/input_queue.py::_run_executor`） | `min(16, max(8, CPU))`，向上钳制到不低于 `SUBAGENT + BACKGROUND_REVIEW` → 12–16 | `LANE_SYSTEM["main_max_concurrent"]` |
| `SUBAGENT` | 子 Agent 执行（`spawn/core.py`、`control/steer.py`） | `8` | `LANE_SYSTEM["subagent_max_concurrent"]` |
| `BACKGROUND_REVIEW` | 记忆评审 / 技能评审 / 压缩后 todo 更新（`agent/middlewares/summarization/{memory_review,skill_review_runner,compression_todo,ptc_compile}.py` 四处） | `4` | `LANE_SYSTEM["background_review_max_concurrent"]` |
| `NESTED` | `sessions_send` 回复 turn（串行） | `1` | `LANE_SYSTEM["nested_max_concurrent"]` |

### 配置与校验

Lane 上限位于 `config/features/infra_side/lane_system.py`：

```python
LANE_SYSTEM: LaneSystemConfig = {
    "main_max_concurrent": _resolve_main_concurrency(),   # 12–16
    "subagent_max_concurrent": 8,
    "background_review_max_concurrent": 4,
    "nested_max_concurrent": 1,
    "lane_wait_warn_ms": 5000,
    "lane_drain_timeout_seconds": 30.0,
}
```

`_resolve_main_concurrency()` 对标 OpenClaw 的 CPU 缩放——`min(16, max(8, CPU))`——再**向上**钳制到硬不变量 `SUBAGENT + BACKGROUND_REVIEW`（8 + 4 = 12），因此出厂默认值在任何 CPU 数量下都合法。`validate_lane_config()` 由 `install_lane_lifecycle()`（`server/service/lane_lifecycle.py`）在服务器启动时调用一次（绝不在 import 时）；当 `main_max_concurrent < subagent + background_review` 或任一 lane 上限 `< 1` 时抛错。`lane_wait_warn_ms` 控制"等待 slot 过久"的告警，`lane_drain_timeout_seconds` 是 `LaneManager.drain_all()` 的默认超时。`LaneManager.set_concurrency(lane, n)` 热更新上限——in-flight 的 slot 保留自己的 permit，只有新的 acquire 看到新上限。

### SUBAGENT lane 之前的负载闸

lane 是**计数型**背压——它回答"8 个槽位是否都占满了"，却回答不了"机器还扛得住再来一个吗"，所以 99% CPU 时派单照样进 lane，把一切拖慢。负载闸（`agent/tools/pub_base/load_gate.py`）补的就是这一半。两者正交且有先后：负载闸在 `lane_slot(SUBAGENT)` **之前**运行，被暂缓的派单在等待期间**不占**任何槽位。

| 主机负载 | 行为 |
| :--- | :--- |
| 都 < warn | 放行 |
| 任一 ≥ warn（90%）且 < stop | 放行——lane cap 已在这里限流，负载闸只记日志 |
| 任一 ≥ stop（95%） | **暂缓**：run 保持 PENDING、不占槽位、推一帧 `load_warning` 告知会话，`load_gate_retry_s` 后重检 |

```text
spawn ─► 负载闸（stop 期间暂缓）─► lane_slot(SUBAGENT) ─► PENDING→RUNNING ─► 执行
              │ stop 且预算耗尽
              └─► 终结（timeout / "load_timeout"）   ← 绝不只 return
```

**暂缓有上限，超限即终结。** 把一个被暂缓的 run 留在 PENDING 会制造 orphan——而 orphan recovery 会重新调度它，于是又暂缓：死循环。超过 `load_gate_max_defer_s`（600 秒）后，run 以 `TIMEOUT` 结论终结，错误文本里写明 `load_timeout`（`ended_reason` 仍是枚举里的 `timeout`；负载专属细节放在错误文本中）。等待期间被 kill 通过 `kill_reconciliation` 观察（被 kill 的 PENDING run **不会**被标 TERMINAL），并立即结束等待。

**共享快照，采样永不阻塞事件循环。** 一次采样要 3 个 CPU 间隔（默认 1.5s 时约 4.5s），所以在 `asyncio.to_thread` 里跑，且全进程每 `load_gate_snapshot_ttl_s`（5 秒）最多一次：并发等待者读同一结论，锁 + double-check 让 N 个调用者恰好只触发一次采样。

**fail-open 只针对监控本身。** psutil 故障（缺库、没有 `/proc` 的后端）返回 ok 结论，派单永不停摆；而正常工作采出的 `stop` 一定被执行。

**默认关闭。** `load_gate_enabled` 默认 `False`，首个版本行为与之前完全一致。确认 psutil 进了冻结后端后再开启——桌面工作流的「Verify psutil made it into the frozen tree」步骤就是为此，因为该 import 是惰性的，冻结算不到（`packaging/build_backend.py` 的 `HIDDEN_IMPORTS`）。

### 排队语义：`PENDING`

全局并发不是拒绝计数器。`spawn_subagent_direct` 仍执行 per-parent 准入（`validate_spawn_depth`、`validate_concurrent_children`），但超过全局上限的 spawn 会被**接受**并注册为 `ExecutionStatus.PENDING`：`started_at` 保持 `None`，该 run 不持有 lane slot。SUBAGENT lane 包装器（`_execute_subagent_with_lane`，`agent/tools/subagent/spawn/core.py`）等待 slot，然后经 `mark_run_running()` 把 `PENDING → RUNNING`，此时才写入 `started_at`——排队等待永远不计入运行时长。`validate_global_concurrent()` 与 `SubagentConfig.max_concurrent` 仅为向后兼容保留，spawn 流水线不调用。

由于排队中的 child 仍占用一个准入 slot，registry 计数函数把 `RUNNING + PENDING` 都计为活跃（`count_active_runs_for_session`、`count_active_descendant_runs`、`count_all_active_runs`），且 `is_live_unended_run()` 包含 `PENDING`。

### PENDING 生命周期

| 路径 | 行为 |
| :--- | :--- |
| **Kill** | PENDING run 可列出、可 kill（`list_killable_children`）；`cancel_task()` 取消 lane 等待者，`CancelledError` 从 `Lane.acquire()` 传出，既不消耗也不泄漏 permit |
| **Steer** | 拒绝——`steer_subagent_run()` 只接受 RUNNING/INTERRUPTED；被 steer 重启的 run 以 PENDING 重新进入 lane，并在自己的 slot 内被提升 |
| **Sweeper / 孤儿恢复** | `is_live_unended_run()` 包含 PENDING，因此 task 已消失的 PENDING run 是孤儿；`evaluate_recovery_gate()` 将其判为 `"wedged"`，`_recovery_loop()` 直接把它终结为 `TERMINAL`，`ended_reason="pending_orphaned"`（outcome `TIMEOUT`、error `"pending orphaned"`），并运行 announce 流程 |
| **重启 / 恢复** | `restore_runs_from_disk()`（`registry/state.py`）在启动时即把从 SQLite 恢复的全部 PENDING run 终结为 `TERMINAL` / `pending_orphaned` —— 静默执行，不运行 announce 流程（父会话属于上一个进程生命周期）；只有当前进程内丢失的 task 才会进入 sweeper 的孤儿恢复 |
| **Yield** | `sessions_yield` 把 PENDING child 计为活跃，`wake_yield_if_all_children_settled` 只有在全部结束才唤醒父级；yield 超时涵盖 lane 等待，到期后正常返回 |
| **计数 / 列表** | `control/list.py` 与 `runtime_tools.py` 把 PENDING child 与 RUNNING/INTERRUPTED 一起呈现 |

只要 PENDING run 的 lane task 仍存在，sweeper 扫描就会跳过它（进程只是在排队）；只有 task 丢失才会使其成为孤儿 —— 而上一个进程遗留的 PENDING 在启动恢复时即被终结，不会到达 sweeper。

### Drain 模式与关闭

`Lane.acquire()` 在等待前先查询 drain 检查回调：当 subagent gateway 报告正在 draining 时，获取者被以 `RuntimeError` 拒绝，且**不消耗 permit**。回调在启动时通过 `set_drain_check(is_gateway_draining)`（`install_lane_lifecycle`）注入，使 `runtime/lane` 无需向上层 import。

退出时，同一 seam 先切换 drain 模式（`set_draining(True)`），再经 `atexit` 执行**有界** drain——`asyncio.run(drain_all_lanes(timeout=0))` 报告最终的各 lane 计数，绝不拖慢进程退出。仓库没有异步关闭路径（Robyn 的 `shutdown_handler` 在 SIGINT/SIGTERM 时从未被调用），因此 in-flight turn 被交给操作系统回收，而不是被等待。

### 可观测性

`GET /lane-status`（`server/trigger/http/lane.py`）返回全部五个 lane 的实时快照：

```json
{"main": {"name": "main", "max_concurrent": 12, "active": 1, "queued": 0},
 "subagent": {"name": "subagent", "max_concurrent": 8, "active": 3, "queued": 2},
 "background_review": {"name": "background_review", "max_concurrent": 4, "active": 0, "queued": 0},
 "nested": {"name": "nested", "max_concurrent": 1, "active": 0, "queued": 0},
 "meeting": {"name": "meeting", "max_concurrent": 2, "active": 0, "queued": 0}}
```

### 死锁防护

| 场景 | 机制 |
| :--- | :--- |
| 主 turn 持有 MAIN slot 等待 child 结果 | child 只需要 SUBAGENT slot——各 lane 是相互独立的信号量，不存在跨 lane 等待环（`test_filling_main_does_not_block_subagent`；spawn 路径：`test_subagent_runs_while_main_lane_slot_is_held`）；可选的 `run_timeout_seconds > 0` 额外为卡住的 child 兜底 |
| 后台评审等待 SUBAGENT slot | 后台评审不 spawn subagent（工具集受限），且 BACKGROUND_REVIEW lane 本身就独立 |
| in-flight 期间的 lane 热更新 | `set_concurrency` 只影响新的 acquire |
| `sessions_yield` 等待 PENDING child | yield 超时包含 lane 等待时间，到期后正常返回 |
| Drain 模式 + lane 等待者 | `acquire()` 经 drain 检查拒绝，不消耗 permit |
| Kill PENDING run | `CancelledError` 退出 `Lane.acquire()`，不释放 permit |
| Steer PENDING run | 被状态检查拒绝；只有 RUNNING/INTERRUPTED 可 steer |

### Lane 文件地图

| 文件 | 职责 |
| :--- | :--- |
| `config/features/infra_side/lane_system.py` | `LaneSystemConfig` / `LANE_SYSTEM` + `validate_lane_config()` |
| `runtime/lane/core.py` | `LaneType`、`Lane`、`LaneManager`、`get_lane_manager()`、`lane_slot()`、`set_drain_check()` |
| `server/service/lane_lifecycle.py` | 启动校验、drain 门注册、有界退出 drain |
| `server/trigger/http/lane.py` | `GET /lane-status` |
| `agent/tools/subagent/spawn/core.py` · `control/steer.py` | SUBAGENT lane 包装器 + PENDING → RUNNING 提升 |
| `agent/middlewares/summarization/{memory_review,skill_review_runner,compression_todo,ptc_compile}.py` | 4 处 BACKGROUND_REVIEW lane 调用点 |
| `agent/tools/subagent/tools/sessions_send.py` | 回复 turn 外层的 NESTED lane |
| `server/service/stream/input_queue.py` | `_run_executor` 外层的 MAIN lane |
| `agent/tools/subagent/orphan/recovery.py` | PENDING 孤儿的 `pending_orphaned` 终结 |
| `agent/tools/subagent/registry/state.py` | 重启遗留 PENDING 的恢复时 `pending_orphaned` 终结 |
| `tests/runtime/lane/` · `tests/server/service/test_main_lane.py` · `tests/agent/tools/subagent/test_{spawn_lane_integration,kill_pending,steer_lane,sweeper_pending,sessions_yield_pending,registry_restore}.py` · `tests/server/trigger/http/test_lane_api.py` | Lane 测试套件 |

### 实现取舍

实现时记录的三处有意取舍：

- **MAIN 向上钳制到不变量。** 仅靠 CPU 缩放（`min(16, max(8, CPU))`）在 CPU ≤ 8 的机器上会得到 8，从而在启动时触发 `validate_lane_config()` 报错；因此默认值向上钳制到 `SUBAGENT + BACKGROUND_REVIEW`（12），在 4/8/12/16/64 核机器上均合法。
- **`GET /lane-status` 不带 `/api` 前缀。** 初始设计中的 `/api/lane-status` 路由被放弃，改用仓库既有路由惯例：处理器位于 `server/trigger/http/lane.py`，与 `/channels`、`/cron` 等并列。
- **退出 drain 走 `atexit`。** 仓库没有异步关闭 seam（Robyn 的 `shutdown_handler` 在 SIGINT/SIGTERM 时不会被调用），因此有界的 `drain_all(timeout=0)` 只报告最终的各 lane 计数、绝不拖慢退出；in-flight turn 交给操作系统回收。

