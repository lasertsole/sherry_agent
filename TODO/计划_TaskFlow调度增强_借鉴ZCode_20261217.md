# TaskFlow 长程任务调度增强计划 — 借鉴 ZCode DAG 调度器

> **日期**: 2026-12-17
> **来源**: ZCode `apps/zcode-cli/packages/core/src/workflow/scheduler.ts` + `scheduler/graph.ts` + `scheduler/node-runner.ts` + `scheduler/collection-planner.ts` + `expert/critic-loop.ts`
> **目标**: 补齐 Sherry TaskFlow 在死锁检测、连续错误熔断、定点 reopen、stall 可见性四个方面的缺口

## 验证结论

四项缺口全部经源码逐行确认**真实存在**:

| 缺口 | 验证结果 | 关键证据 |
|---|---|---|
| 1. 死锁即时检测 + auto-pause | **确认缺失** | `TaskFlowStatus`(`agent/tools/taskflow/config.py:11-18`)只有 5 个值无 paused;watchdog(`agent/tools/taskflow/watchdog.py:111-196`)4 个信号全是时间级/重试计数级,从不 mutate;盲区:所有 step blocked/failed 但 updated_at 新鲜的 flow 要等 12h 才被 sweeper fail |
| 2. 连续错误熔断 | **确认缺失** | `consecutive_failures` 在 `state_json` 里统计的是 finish gate 拒绝次数(`taskflow_finish.py:585-615` `_reject`),非 step 失败,且每次 resume 清零(`taskflow_resume.py:794,858`);`retry_count` 是 per-step 的(`_retry.py:94-107`);watchdog 的 TOOL_FAILURE_LOOP 是 per-step 的(`watchdog.py:187-195`) |
| 3. 定点 reopen | **确认缺失** | `DONE` 的 `_ALLOWED_TRANSITIONS` 是空 frozenset(`step_state.py:47`);无任何工具/函数能把 DONE 翻回;`taskflow_update_steps._merge_steps` 对 DONE 的 status/task/depends_on 三不可变(`taskflow_update_steps.py:125-135`);`taskflow_dispatch` 的 `dispatchable` 不含 DONE(`taskflow_dispatch.py:167-169`) |
| 4. watchdog→auto-replan | **确认缺失,实现路径修正** | **关键发现**:watchdog 的 `system.notice` 是 user-only(`runtime/session/system_notice.py` docstring: `seen by: user`),agent 看不到!`_taskflow_replan_async`(`taskflow_replan.py:194`)无任何 programmatic 调用方,只能 LLM 工具触发。真正要解决的是"让 agent 看到 stall",而非"从 sweeper 调 LLM" |

## 设计修正:Item 4 从"auto-replan"改为"paused-flow 可见性"

原方案是从 sweeper 程序化调 `_taskflow_replan_async`(会调 LLM 生成新步骤)。验证后发现这不兼容:
- sweeper 是后台 daemon(`sweeper.py:108` `_sweep_loop`),没有 agent session 上下文
- 从 sweeper 调 LLM 代价高、难控、可能循环

**修正方案**:在 `reminder_catalog` 加一个 `taskflow_stall` source,把 paused flow 注入 `<system-reminder>`(已确认 model 可见 — `pub/func/message/system_reminder.py:85-95` 注入到 HumanMessage.content,model 直接看到)。agent 在下一轮自然看到"flow X is paused (structural_deadlock), consider taskflow_replan or taskflow_cancel"。

这样:检测(Item 1+2 设 pause_reason)→ 暂停 → agent 可见(Item 4)→ agent 自行决策(replan/cancel/reopen)。比 auto-replan 简单 5 倍,且保留 agent 决策权(符合 Sherry 设计哲学)。

`reminder_catalog` 添加新 source **只需改 `sources.py` 一个文件**(`agent/middlewares/reminder_catalog/sources.py:324` `register_default_sources()` 内加一个 `register()` 调用),不需要动 `core.py`/`dynamic.py`/`__init__.py`(注册表自动生效,见 `core.py:127-136` `register()`)。

## 共享机制:`pause_reason` 字段

四项中三项(1/2/4)共享同一个机制:在 `state_json` 里加 `pause_reason` 字段。

- **设**:Item 1(结构性死锁)和 Item 2(连续错误)各自设不同的 reason
- **查**:`_auto_dispatch_ready` 跳过 paused flow;`taskflow_dispatch` 手动派发时 auto-clear
- **清**:任何 state-changing 工具(replan/update_steps/dispatch/reopen)清除 pause_reason
- **报**:Item 4 的 reminder_catalog source 读 pause_reason 生成 system-reminder

不需要新 status 枚举值(不碰 `TaskFlowStatus`)。pause_reason 是 `state_json` 里的可选字段,不设 = 正常运行。

---

## P0:Item 1 + Item 4(必须一起做)

检测 → 暂停 → 让 agent 看到,缺一不可。

### Item 1: 结构性死锁检测 + auto-pause

#### 1a. 新增检测函数 — `agent/tools/taskflow/tools/_shared.py`

在 `unlock_dependents`(`:541-579`)之后、`_dep_statuses`(`:582`)之前插入:

```python
#: Step statuses that end a step's life.  Mirrors ``_TERMINAL`` in
#: ``step_state.py`` but kept here to avoid a circular import.
_STEP_TERMINAL = frozenset(
    {
        StepStatus.DONE.value,
        StepStatus.FAILED.value,
        StepStatus.SKIPPED.value,
        StepStatus.CANCELLED.value,
    }
)


def is_structurally_deadlocked(steps: list[dict]) -> bool:
    """True when a flow has non-terminal steps but none can advance.

    A flow is structurally deadlocked when every non-terminal step is
    ``blocked`` or ``failed`` — there is no ``ready`` step to dispatch and
    no ``dispatched`` step in flight.  The watchdog's time-based signals
    take 30 minutes to fire and the liveness sweeper 12 hours; this check
    catches the blind spot instantly so the flow can be paused and the
    agent notified via the ``taskflow_stall`` reminder source.
    """
    non_terminal = [s for s in steps if step_status(s) not in _STEP_TERMINAL]
    if not non_terminal:
        return False
    has_ready = any(step_status(s) == StepStatus.READY for s in non_terminal)
    has_dispatched = any(step_status(s) == StepStatus.DISPATCHED for s in non_terminal)
    return not has_ready and not has_dispatched
```

#### 1b. Resume 路径集成 — `agent/tools/taskflow/tools/taskflow_resume.py`

**import** — 在 `from ._shared import (` 块(`:40-56`)中加 `is_structurally_deadlocked,`。

**build_state 回调** — 在正常路径的 `build_state`(`:839-861`)中,`unlock_dependents` 之后、`return fresh_state` 之前插入:

```python
            # Structural deadlock detection: if no step can advance after this
            # resume (no ready, no dispatched, yet non-terminal steps remain),
            # pause the flow so the agent is notified via the taskflow_stall
            # reminder instead of waiting 30 min for the watchdog's time signal.
            if is_structurally_deadlocked(fresh_steps):
                fresh_state["pause_reason"] = "structural_deadlock"
                fresh_state["paused_at"] = time.time()
```

> 注:`time` 已在 `taskflow_resume.py:14` 导入。redispatch 路径(`:776-795`)不需要加此检查 — `apply_redispatch` 把 step 设为 DISPATCHED,不会死锁。

#### 1c. Auto-dispatch 跳过 — `agent/tools/taskflow/tools/taskflow_resume.py`

在 `_auto_dispatch_ready_locked`(`:939`)中,读取 `state`(`:974`)之后、`by_id`(`:977`)之前插入:

```python
    # A paused flow (structural deadlock or consecutive-error threshold) must
    # not auto-dispatch: the agent was notified via the taskflow_stall reminder
    # and should decide whether to replan, reopen, or cancel.
    if state.get("pause_reason"):
        return dispatched, []
```

#### 1d. Sweeper 集成 — `agent/tools/subagent/registry/sweeper.py`

**新增函数** — 在 `_expire_overdue_taskflows`(`:283`)之前插入:

```python
async def _pause_deadlocked_taskflows() -> int:
    """Pause non-terminal flows that are structurally deadlocked.

    Catches flows where all non-terminal steps are ``blocked``/``failed`` with
    no ``ready`` or ``dispatched`` step — a blind spot for the watchdog
    (time-based, 30 min) and the liveness sweep (time-based, 12 h).  Runs
    *before* the liveness sweep so paused flows are not subsequently failed
    by the 12 h stale timer.
    """
    from agent.tools.taskflow.registry import store_sqlite as taskflow_store
    from agent.tools.taskflow.tools._shared import is_structurally_deadlocked

    try:
        flows = await taskflow_store.get_non_terminal_flows()
    except Exception:
        return 0

    paused = 0
    for flow in flows:
        state = dict(flow.get("state") or {})
        if state.get("pause_reason"):
            continue
        steps = state.get("steps") or []
        if not isinstance(steps, list):
            continue
        if not is_structurally_deadlocked([s for s in steps if isinstance(s, dict)]):
            continue
        state["pause_reason"] = "structural_deadlock"
        state["paused_at"] = time.time()
        try:
            await taskflow_store.update_flow(
                flow["flow_id"],
                flow["expected_revision"],
                session_id=flow["session_id"],
                state=state,
                wait=None,
                status=flow["status"],
            )
            paused += 1
        except Exception:  # noqa: BLE001 - conflict or vanished; next cycle retries
            pass
    return paused
```

**调用** — 在 `_do_sweep`(`:245`)中,`live = await _liveness_sweep()` 之前插入:

```python
    # Structural deadlock pause: runs *before* liveness so deadlocked flows are
    # paused (not failed) and the agent is notified via the taskflow_stall
    # reminder source.
    paused_flows = await _pause_deadlocked_taskflows()
    if paused_flows > 0:
        logger.warning("Sweeper: paused {} structurally deadlocked TaskFlow(s)", paused_flows)
```

#### 1e. Unpause — 清除 pause_reason

在以下三个工具的 `build_state` 回调或 persist 前,加 `state.pop("pause_reason", None); state.pop("paused_at", None)`:

| 文件 | 位置 | 插入点 |
|---|---|---|
| `agent/tools/taskflow/tools/taskflow_replan.py` | `build_state`(`:301-306`) | `fresh_state["replan_reason"] = reason or ""` 之后、`return fresh_state` 之前 |
| `agent/tools/taskflow/tools/taskflow_dispatch.py` | `build_state`(`:332-338`) | `fresh_state["steps"] = ...` 之后、`return fresh_state` 之前 |
| `agent/tools/taskflow/tools/taskflow_update_steps.py` | persist 前(`:264`) | `state["steps"] = merged` 之后、`try:` 之前 |

> 注:`taskflow_dispatch.py` 第二个 `build_state`(`:380-384`,spawn 失败记录)不需要加 — 它不是显式用户动作。

---

### Item 4: Paused-flow 可见性(reminder_catalog 新 source)

**文件**: `agent/middlewares/reminder_catalog/sources.py`

在 `register_default_sources()`(`:324`)内,仿照现有 `taskflow_status` source(`:350-365`),新增:

```python
def _taskflow_stall_active(session_id: str, _state: Mapping[str, Any]) -> bool:
    """True when any active flow has ``pause_reason`` set in its state."""
    try:
        from agent.tools.taskflow.registry.store_sqlite import get_active_flows_sync

        flows = get_active_flows_sync(session_id)
        return any(
            isinstance(f.get("state"), dict) and f["state"].get("pause_reason")
            for f in flows
        )
    except Exception:
        return False


def _build_taskflow_stall_block(session_id: str) -> str:
    """Render paused flows as a system-reminder for the model."""
    try:
        from agent.tools.taskflow.registry.store_sqlite import get_active_flows_sync

        flows = get_active_flows_sync(session_id)
    except Exception:
        return ""
    paused = [
        f for f in flows
        if isinstance(f.get("state"), dict) and f["state"].get("pause_reason")
    ]
    if not paused:
        return ""
    lines = ["## Paused TaskFlows"]
    for f in paused[:3]:
        state = f.get("state") or {}
        reason = state.get("pause_reason", "unknown")
        flow_id = f.get("flow_id", "?")
        lines.append(
            f"- {flow_id}: paused ({reason}). "
            "Use taskflow_replan, taskflow_reopen, or taskflow_cancel."
        )
    return "\n".join(lines)


# 在 register_default_sources() 内:
    register(
        ReminderSource(
            source_id="taskflow_stall",
            channel=ReminderChannel.CURRENT_TURN,
            builder=_as_builder(_build_taskflow_stall_block),
            is_active=_taskflow_stall_active,
            budget_chars=500,
            priority=90,  # stalled flows need immediate attention
            cooldown_turns=1,  # show every turn while stalled
            only_if_changed=True,
        )
    )
```

**builder 读 flow 数据**:直接 `from agent.tools.taskflow.registry.store_sqlite import get_active_flows_sync`(与 `todo_continuation/core.py:283-295` 同路径,不经过 provider,确保 pause_reason 可读)。

**产出**:agent 下一轮 model call 时看到 `<system-reminder source="taskflow_stall">## Paused TaskFlows\n- flow_id: paused (structural_deadlock)...</system-reminder>`。

---

## P1:Item 2(连续错误熔断)

### 2a. Counter — `state["consecutive_step_failures"]`

在 `state_json` 里加新字段,与现有 `consecutive_failures`(finish-gate 拒绝计数,**语义不同**)平行。

### 2b. Increment/Reset — `agent/tools/taskflow/tools/taskflow_resume.py`

在正常路径的 `build_state`(`:839-861`)中:

- **step 结果 DONE**(`:859` `decided_fields.get("status") == StepStatus.DONE.value`)→ `fresh_state["consecutive_step_failures"] = 0`
- **step 结果 FAILED**(`:557/563` set FAILED)→ `fresh_state["consecutive_step_failures"] = fresh_state.get("consecutive_step_failures", 0) + 1`
- **step 结果 BLOCKED from judge failure**(`:711` set BLOCKED)→ 同上 +1

> 关键:与现有 `consecutive_failures`(每次 resume 清零,`:794/858`)完全独立。新 counter 只在 step DONE 时清零,不受 resume 本身影响。
>
> 注意:BLOCKED from `unlock_dependents` 级联 SKIPPED **不计数** — 那不是 step 自身的失败。

**实现位置**:在 `build_state` 回调里,`decided_fields` 决定了 step 的最终状态。可以在 `if decided_fields.get("status") == StepStatus.DONE.value:` 分支里清零,在 else 分支里(当 status 是 FAILED 或 BLOCKED)递增。

### 2c. Threshold — `config/features/agent_side/taskflow_infra.py`

在配置块(`:91-143`)中加:

```python
"consecutive_error_threshold": 3,  # flow pauses after N consecutive step failures
```

### 2d. Pause — increment 后检查

在 `build_state` 中递增后:

```python
threshold = int(TASKFLOW_INFRA.get("consecutive_error_threshold", 3))
if fresh_state.get("consecutive_step_failures", 0) >= threshold:
    fresh_state["pause_reason"] = "consecutive_error_threshold"
    fresh_state["paused_at"] = time.time()
```

与 Item 1 共享同一套 unpause/visibility 机制。

---

## P2:Item 3(定点 reopen,最 invasive)

### 3a. 状态机变更 — `agent/tools/taskflow/step_state.py`

**不在 `_ALLOWED_TRANSITIONS`(`:37-51`)表里加** — 保持通用路径(`set_step_status`)封死 DONE。而是加两个专用函数,直接设 `step["status"]` + 校验前提,绕过 `set_step_status` 的迁移检查。这样 `taskflow_update_steps._merge_steps` 规则 3(DONE 不可变,`:125-135`)不受影响。

在 `set_step_status`(`:54-68`)之后新增:

```python
def reopen_done_step(step: dict[str, Any]) -> None:
    """Guarded DONE→READY for the reopen tool only. Clears result/child.

    Bypasses ``_ALLOWED_TRANSITIONS`` deliberately: the table keeps DONE
    sealed for every generic path (``set_step_status`` / ``update_steps``),
    and only this function — called by ``taskflow_reopen`` — may flip a
    DONE step back to READY so it can be re-dispatched.
    """
    current = str(step.get("status") or "")
    if current != StepStatus.DONE.value:
        raise InvalidStepTransitionError(
            f"step {step.get('step_id')!r}: reopen requires status=done, got {current!r}"
        )
    step["status"] = StepStatus.READY.value
    step["child_session_key"] = None
    step.pop("result", None)
    step["reopen_count"] = step.get("reopen_count", 0) + 1


def block_done_step(step: dict[str, Any], reason: str) -> None:
    """Guarded DONE→BLOCKED for cascade on upstream reopen.

    Only affects steps currently DONE; non-DONE steps are left untouched.
    Clears the old result/child so the step is a clean slate for re-dispatch
    once its upstream dependency completes again.
    """
    if str(step.get("status") or "") != StepStatus.DONE.value:
        return
    step["status"] = StepStatus.BLOCKED.value
    step["block_reason"] = reason
    step["child_session_key"] = None
    step.pop("result", None)
```

更新 `__all__`(`:14`):加 `"reopen_done_step", "block_done_step"`。

### 3b. 新增工具 — `agent/tools/taskflow/tools/taskflow_reopen.py`(新文件)

```
taskflow_reopen(flow_id, step_id)
```

逻辑:
1. 读 flow,校验非终态(`is_terminal`)
2. 找到 step,校验 `step_status(step) == DONE`
3. `reopen_done_step(target_step)`
4. `_transitive_dependents(steps, {step_id})` 找全部下游(复用 `taskflow_replan.py:77-98` 已有函数)
5. 遍历下游:
   - DONE → `block_done_step(step, "upstream reopened")`
   - DISPATCHED → `set_step_status(step, CANCELLED)` + kill child(`_dispatch.kill_child` 或 `detached_child_keys` 记录)
   - READY/BLOCKED → 不动(等上游完成后自然推进)
6. 清 `pause_reason` + `consecutive_step_failures`
7. `update_flow_with_conflict_retry` 持久化

### 3c. 注册

- `agent/tools/taskflow/tools/taskflow_merged.py` — 加 `action="reopen"` 入口(与其他 action 一致)
- `agent/tools/__init__.py::build_main_tools()` — 注册新工具

### 3d. FSM 测试影响

- `tests/agent/tools/` 的 FSM 矩阵测试需加 DONE→READY 和 DONE→BLOCKED 转移
- `scripts/checks/check_fsm_coverage.py --update` re-baseline(AGENTS.md 明确允许:`--update re-baselines deliberately`)

---

## 测试清单

### Item 1 测试 — `tests/agent/tools/taskflow/test_structural_deadlock.py`(新)
- `test_all_blocked_no_ready_detected` — 全 BLOCKED → deadlock
- `test_has_ready_not_deadlocked` — 有 READY → not deadlock
- `test_has_dispatched_not_deadlocked` — 有 DISPATCHED → not deadlock
- `test_all_terminal_not_deadlocked` — 全 DONE → not deadlock(该 finish)
- `test_resume_sets_pause_reason` — resume 后无可推进 step → pause_reason 设
- `test_paused_flow_skips_auto_dispatch` — pause_reason 存在 → auto-dispatch 返回空
- `test_replan_clears_pause_reason` — replan 后 pause_reason 清除
- `test_dispatch_clears_pause_reason` — manual dispatch 后 pause_reason 清除

### Item 2 测试 — `tests/agent/tools/taskflow/test_consecutive_error_breaker.py`(新)
- `test_three_consecutive_failures_pauses` — 3 次 FAILED → pause
- `test_two_failures_not_paused` — 2 次 → 不 pause
- `test_done_resets_counter` — FAIL, FAIL, DONE → counter=0
- `test_blocked_from_judge_increments` — judge FAILED → BLOCKED → counter+1
- `test_cascade_skipped_does_not_increment` — `unlock_dependents` 级联 SKIPPED 不计数

### Item 3 测试 — `tests/agent/tools/taskflow/test_reopen.py`(新)
- `test_reopen_done_to_ready` — DONE → READY
- `test_reopen_cascades_downstream_done` — 下游 DONE → BLOCKED
- `test_reopen_cancels_downstream_dispatched` — 下游 DISPATCHED → CANCELLED
- `test_reopen_preserves_upstream_done` — 上游 DONE 不受影响
- `test_reopen_clears_pause_reason`
- `test_reopen_non_done_rejected` — 对非 DONE step 调 reopen → error
- FSM 矩阵更新:加 DONE→READY, DONE→BLOCKED

### Item 4 测试 — `tests/agent/middlewares/reminder_catalog/test_taskflow_stall_source.py`(新)
- `test_stall_inactive_when_no_paused_flows`
- `test_stall_active_when_flow_paused`
- `test_stall_content_includes_flow_id_and_reason`
- `test_stall_injects_system_reminder_model_visible`

---

## 文件改动总览

| 文件 | 改动 | Item |
|---|---|---|
| `agent/tools/taskflow/tools/_shared.py` | +`is_structurally_deadlocked()` + `_STEP_TERMINAL` ~30行 | 1 |
| `agent/tools/taskflow/tools/taskflow_resume.py` | +import ~1行; +deadlock check in build_state ~6行; +skip if pause_reason ~3行; +consecutive_step_failures increment/reset ~15行; +pause threshold check ~4行 | 1,2 |
| `agent/tools/taskflow/watchdog.py` | (不变 — 保持纯检测,不 mutate) | — |
| `agent/tools/subagent/registry/sweeper.py` | +`_pause_deadlocked_taskflows()` ~35行; +call in `_do_sweep` ~4行 | 1 |
| `agent/tools/taskflow/tools/taskflow_replan.py` | +clear pause_reason ~2行 | 1 |
| `agent/tools/taskflow/tools/taskflow_dispatch.py` | +clear pause_reason ~2行 | 1 |
| `agent/tools/taskflow/tools/taskflow_update_steps.py` | +clear pause_reason ~2行 | 1 |
| `config/features/agent_side/taskflow_infra.py` | +`consecutive_error_threshold: 3` ~1行 | 2 |
| `agent/middlewares/reminder_catalog/sources.py` | +`taskflow_stall` source + builder + is_active ~45行 | 4 |
| `agent/tools/taskflow/step_state.py` | +`reopen_done_step()` + `block_done_step()` ~25行; +`__all__` 更新 | 3 |
| `agent/tools/taskflow/tools/taskflow_reopen.py` | 新文件 ~80行 | 3 |
| `agent/tools/taskflow/tools/taskflow_merged.py` | +action="reopen" ~5行 | 3 |
| `agent/tools/__init__.py` | +register taskflow_reopen ~2行 | 3 |
| **4 个新测试文件** | ~300行 | 1-4 |
| **FSM 矩阵 + re-baseline** | ~50行 | 3 |

**总计**:实现 ~260行(P0: ~110行, P1: ~25行, P2: ~115行) + 测试 ~350行 ≈ 610行

## 实施顺序

1. **P0**:Item 1 + Item 4 一起做(检测+暂停+可见性,缺一不可) → 跑 taskflow 单元测试 + reminder_catalog 测试
2. **P1**:Item 2(独立,加一个 pause 触发源) → 跑测试
3. **P2**:Item 3(状态机变更 + FSM re-baseline) → 跑 FSM 矩阵 + `check_fsm_coverage.py --update` + basedpyright + ruff

## 验证命令

```bash
# P0 完成后
uv run pytest tests/agent/tools/taskflow/test_structural_deadlock.py -q
uv run pytest tests/agent/middlewares/reminder_catalog/test_taskflow_stall_source.py -q

# P1 完成后
uv run pytest tests/agent/tools/taskflow/test_consecutive_error_breaker.py -q

# P2 完成后
uv run pytest -q -m fsm tests/agent/tools tests/checks/test_check_fsm_coverage.py
uv run --no-sync python scripts/checks/check_fsm_coverage.py --update

# 最终检查
uv run --with ruff ruff check . && uv run --with ruff ruff format --check .
uv run --no-sync basedpyright agent/
```

## 风险与注意事项

- **Item 3 是唯一动状态机不变量的改动**。`DONE` 当前设计为永久终态(有 evidence 验证背书)。`reopen_done_step()` 绕过 `_ALLOWED_TRANSITIONS` 而非修改它,保证通用路径(`set_step_status`/`update_steps`)仍封死 DONE。FSM 矩阵和 coverage gate 需 re-baseline。
- **Item 1 的 sweeper 集成**需要注意:当前 sweeper 的 `_liveness_sweep`(`sweeper.py:465-556`)对 stall flow 是直接 fail(`fail_stale_flow`)。新的 structural deadlock check 应在 liveness 之前跑(先 pause 再考虑 fail),且只对"无 pause_reason"的 flow 设 pause_reason(已有的不重复设)。
- **`is_structurally_deadlocked` 不把 BLOCKED 算作"可推进"**。这意味着一个全 BLOCKED 的 flow 会被立即 pause。这是正确的——BLOCKED 意味着需要决策,agent 应该看到并处理,而不是让 flow 挂着等 12h。
- **watchdog 保持纯检测不变**。watchdog 的 `scan_tasks` 契约是"NEVER mutates"(`watchdog.py:19-25` docstring)。Item 1 的 pause 动作放在 resume 路径和 sweeper 里,不放在 watchdog 里。watchdog 可以后续加一个 `PAUSED_FLOW` 报告信号(纯读 pause_reason),但不在本次计划内。
- **Item 2 的 counter 与现有 `consecutive_failures` 完全独立**。现有 `consecutive_failures` 统计 finish-gate 拒绝次数(`taskflow_finish.py:585-615`),每次 resume 清零。新 `consecutive_step_failures` 统计 step 失败次数,只在 step DONE 时清零。两者不能混淆。

## ZCode 对应实现参考

| Sherry 缺口 | ZCode 对应实现 | 文件路径 |
|---|---|---|
| 死锁即时检测 | `scheduler.ts:157-165` 无 ready + 无 active → `return {reason:"deadlock", status:"paused"}` | `ZCode/apps/zcode-cli/packages/core/src/workflow/scheduler.ts` |
| 连续错误熔断 | `scheduler.ts:110-122` `consecutiveErrors >= maxConsecutiveErrors` → pause + `Promise.all` 等在途结算 | 同上 |
| 定点 reopen | `critic-loop.ts:135-169` `tryReopenCriticNode` → `reopenWorkflowGraphNode(maxReopens: 2)` + `resetPhaseForRetry` | `ZCode/apps/zcode-cli/packages/core/src/workflow/expert/critic-loop.ts` |
| stall 可见性 | (ZCode 是常驻循环,天然可见;Sherry 是 event-driven,需要 reminder_catalog 注入) | — |
