# Main Continuation 合并与重复验证消除计划

> **日期**: 2026-12-21
> **来源**: `计划_降低子代理冷启动与模型调用成本_20261220.md` P2
> **目标**: 同一波次的多个子 agent 完成时，合并为一次 main continuation(model call)
> **方案**: 计数器——completion 到达时检查同一 flow 里是否还有 DISPATCHED step，有则不触发(等)，无则触发(最后一个完成时 drain 取走全部)
> **参考**: ZCode `command-queue.ts:185-211`(结构性批 drain)；Codex `input_queue.rs:412-424`(turn 启动时全量 drain)

## 问题

TaskFlow 多个并行 step 同时完成时，**每个完成独立触发 auto-turn**。main agent 被唤醒 N 次，前 N-1 次的回复("A 完成了")是无意义中间回复。

anko-typed run3: 6 步 → 7 次 continuation，每次 ~20K input token。

## 计数器方案

**不用 sleep，不用 timer**。completion 到达时:
1. enqueue_steering(结果入队列)
2. 检查同一 flow 里是否还有 DISPATCHED step(其他 step 还在跑)
3. 有 → 不触发 auto-turn(等它们完成)
4. 没有 → 触发 auto-turn(最后一个完成的触发，drain 取走队列里的全部)

```
Step A 完成 → enqueue(A) → flow 里还有 B/C DISPATCHED → 不触发
Step B 完成 → enqueue(B) → flow 里还有 C DISPATCHED → 不触发
Step C 完成 → enqueue(C) → flow 里无 DISPATCHED → 触发 auto-turn
             → before_model: drain → 取出 A+B+C → 1 次 model call

总: 1 次 continuation(vs 当前 2-3 次)
```

### 为什么没有竞争

child 被 mark TERMINAL(`complete_subagent_run`)发生在 announce pipeline **之前**(`_start_announce_cleanup_flow` 在 `complete_subagent_run` 之后调)。所以 `_route_completion_injection` 检查 DISPATCHED step 时，当前 child 已经不在 DISPATCHED 列表里。

- A 完成(已 TERMINAL)→ 检查: B/C 仍 DISPATCHED → 不触发
- B 完成(已 TERMINAL)→ 检查: C 仍 DISPATCHED → 不触发
- C 完成(已 TERMINAL)→ 检查: 无 DISPATCHED → 触发 ✓

即使 A/B/C 同时完成，它们各自走 `complete_subagent_run`(同步锁内串行化)→ 各自走 announce → 各自检查。最后一个看到的 count=0 → 触发。

### 单 step / 无 flow 场景

- 单 step flow: step 完成后检查 → 无 DISPATCHED → 立即触发(当前行为不变)
- 无 flow(`sessions_spawn` 普通子 agent): `flow_id is None` → 跳过检查 → 立即触发(当前行为不变)

## 改动

### 1. DISPATCHED step 计数 — `agent/tools/taskflow/registry/store_sqlite.py`

```python
def count_dispatched_steps(flow_id: str) -> int:
    """Count steps with status DISPATCHED (child still running)."""
    flow = get_flow_sync(flow_id)
    if flow is None:
        return 0
    steps = (flow.get("state") or {}).get("steps") or []
    return sum(1 for s in steps if str(s.get("status") or "") == "dispatched")
```

### 2. auto-turn 触发条件 + EventBus 双通道跳过 — `agent/tools/subagent/announce/delivery.py`

announce pipeline 有三条通道(每个 completion 独立走):

| 通道 | 做什么 | P2 gate 时 |
|---|---|---|
| **通道 1**(internal injection) | EventBus `publish_internal`(sub→sub 短摘要) | **跳过**(避免与 steering queue drain 重复) |
| **通道 2**(completion message) | EventBus `publish_internal`(sub→user 格式化消息) | **跳过**(同上) |
| **通道 3**(steering queue / auto-turn) | `enqueue_steering` + `_trigger_auto_turn` | **gate**: count > 0 时只入队列不触发 |

**问题**: 通道 1/2 的 EventBus 消息会异步注入 main agent 的 LangGraph state。如果通道 3 的 steering queue drain 也注入相同 run 的结果 carrier，main agent 在一次 model call 里看到**两份相同信息**(EventBus 消息 + steering queue carrier)。

**改动**: P2 gate 时(`count > 0`)跳过通道 1/2，只走通道 3 的 `enqueue_steering`。最后一个完成时(`count == 0`)走全部三条通道(正常行为)。

在 `_deliver_subagent_announcement_impl`(`delivery.py:350-440`)里，通道 1/2 由 `run_announce_dispatch`(`delivery.py:411`)触发。P2 gate 时跳过:

```python
# delivery.py _deliver_subagent_announcement_impl(:350-440):

# 通道 3 的 gate 检查(在通道 1/2 之前)
should_coalesce = False
if run.flow_id and SUBAGENT_INFRA.get("completion_coalesce_enabled", True):
    remaining = count_dispatched_steps(run.flow_id)
    if remaining > 0:
        should_coalesce = True

if not should_coalesce:
    # 通道 1/2: EventBus 双通道(正常行为)
    dispatch_result = await run_announce_dispatch(run, ...)
else:
    # P2 coalesce: 跳过 EventBus 双通道，只入 steering queue
    dispatch_result = None

# 通道 3: steering queue / auto-turn(总是走)
await _maybe_route_third_path(run, dispatch_result, ...)
```

`_route_completion_injection`(`:253-319`)的 idle+WS 分支:

```python
if state.idle and websocket is not None:
    if SUBAGENT_INFRA.get("completion_coalesce_enabled", True) and run.flow_id:
        remaining = count_dispatched_steps(run.flow_id)
        if remaining > 0:
            # 其他 step 还在跑 — 结果已在 steering queue，跳过 EventBus + 不触发
            return "coalesced"
    # 无 flow / 无剩余 DISPATCHED → 触发(当前行为)
    outcome = _trigger_auto_turn(bare, injection)
    ...
```

**效果**:
- 中间完成(count > 0): 只入 steering queue，不走 EventBus，不触发 auto-turn
- 最后完成(count == 0): 走全部三条通道(EventBus + steering queue + auto-turn)，drain 取走全部积压
- main agent 在一次 model call 里只看到 steering queue drain 的结果，不看到 EventBus 重复消息

**改动量**: ~15 行(should_coalesce 检查 + 条件跳过 run_announce_dispatch + idle 分支 if 检查)。

### 3. 配置开关 — `config/features/agent_side/subagent_infra.py`

```python
"completion_coalesce_enabled": False,  # False = 当前行为(立即触发)；True = 计数器合并。默认关，与 chain_session_reuse_enabled 姿态一致，A/B 验证后开
```

```python
if SUBAGENT_INFRA.get("completion_coalesce_enabled", True) and run.flow_id:
    remaining = count_dispatched_steps(run.flow_id)
    if remaining > 0:
        return "coalesced"
```

### 4. 验证步骤不 spawn 子 agent — `agent/tools/taskflow/tools/taskflow_plan.py`

planner prompt 里加: "验证/测试步骤默认不单独建 step，并入相邻实现 step"。

TaskFlow 的 `taskflow_complete_step`(main agent 直接执行)用于简单验证(如跑测试)。只有需要独立角色/隔离的验证才 spawn 子 agent。

## 举例(改后)

3 个并行 step(A/B/C)几乎同时完成:

```
10:00:00  Step A 完成 → complete_subagent_run(A TERMINAL)
          → announce pipeline:
            → should_coalesce? count=2(B/C DISPATCHED) → yes
            → 跳过 EventBus 双通道(通道 1/2)
            → enqueue_steering(A 结果) → 通道 3
            → count > 0 → 不触发 auto-turn

10:00:01  Step B 完成 → complete_subagent_run(B TERMINAL)
          → should_coalesce? count=1(C DISPATCHED) → yes
          → 跳过 EventBus 双通道
          → enqueue_steering(B 结果) → 通道 3
          → count > 0 → 不触发

10:00:02  Step C 完成 → complete_subagent_run(C TERMINAL)
          → should_coalesce? count=0 → no
          → 走全部三条通道(EventBus + steering queue + auto-turn)
          → enqueue_steering(C 结果)
          → count == 0 → 触发 auto-turn
          → before_model: drain → 取出 A+B+C(三个都在队列，无 EventBus 重复)
          → model call(~20K token + 三个结果) → "A/B/C 都完成了，dispatch 下一波"

总: 1 次 main continuation × ~20K token = ~20K input token
(vs 当前 2-3 次 × ~20K = 40-60K，且有 EventBus 重复注入)
```

## 文件改动总览(实现部分，崩溃修复见下文)

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/tools/taskflow/registry/store_sqlite.py` | +`count_dispatched_steps()` ~8行 | ~8行 |
| `agent/tools/subagent/announce/delivery.py` | +`count_dispatched_steps` 检查 + `should_coalesce` 跳过 EventBus | ~15行 |
| `config/features/agent_side/subagent_infra.py` | +`completion_coalesce_enabled` + `dispatched_orphan_grace_s` | ~2行 |
| `agent/tools/taskflow/tools/taskflow_plan.py` | planner prompt 加验证步骤合并指令 | ~3行 |
| 测试(实现部分) | 计数器合并 + 配置开关 | ~40行 |

> 崩溃恢复与数据膨胀修复的文件改动见下方"崩溃恢复与数据膨胀修复"节。

## 验证

```bash
uv run pytest tests/agent/tools/subagent/announce/ -q -k "coalesce"
uv run pytest tests/agent/tools/taskflow/ -q -k "dispatched"
uv run pytest tests/server/service/lifecycle/ -q -k "auto_turn"
uv run pytest tests/agent/tools/subagent tests/agent/tools/taskflow tests/server/service -q -k "not llm_e2e"
```

## 风险

- **count_dispatched_steps 竞争**: child 在 `complete_subagent_run`(同步锁内)被标 TERMINAL 后才走 announce。检查时当前 child 已不在 DISPATCHED 列表。即使 A/B/C 同时完成，各自串行走 `complete_subagent_run`，最后一个看到的 count=0。无竞争。
- **EventBus 跳过的副作用**: P2 coalesce 时跳过通道 1/2(EventBus 双通道)。通道 1(sub→sub 内部注入)用于父 agent 的 EventBus 消息流；通道 2(sub→user 格式化消息)用于 WS 前端显示。跳过后:
  - 前端不显示中间 step 的完成消息(直到最后一个 step 触发时才显示全部)。`progress_push` 的 WS frame 仍推送 step 状态(独立通道，不受影响)。
  - 如果有非 TaskFlow 的 EventBus 消费者依赖通道 1/2，可能受影响。需确认 EventBus 消费者(server stream consumer)是否只在 main turn 时处理消息(如果是，跳过不影响——消息在 drain 时通过通道 3 注入)。
- **TaskFlow auto-resume 不受影响**: `_try_auto_resume_taskflow`(`delivery.py:409`)在通道 1/2/3 之前独立调用。flow 的 auto-dispatch 不延迟、不跳过——只有 EventBus 消息和 auto-turn 触发被 gate。
- **eval 环境**: eval harness 不走 `_trigger_auto_turn`(返回 None)。计数器检查后仍走 trigger → trigger 返回 None → fallback enqueue_steering。eval harness 用自己的 `[PLAN CONTINUATION]` 驱动，不受影响。
- **用户消息优先**: 用户在合并等待期间发消息 → session busy → `_route_completion_injection` 走 busy 分支 → enqueue_steering → 用户 turn 的 before_model drain 取走全部。用户消息天然优先。
- **与 P1/P3 无冲突**: P1 限子 agent run 预算；P2 合并 main continuation；P3 去重输出。三者正交。
- **与链复用无冲突**: 链复用的 continuation run 是子 agent 侧；P2 合并的是 main agent 侧。不同层面。

## 崩溃恢复与数据膨胀修复

### 问题 1: 死 DISPATCHED step 导致卡死窗口

**场景**: agent 崩溃/OOM/断电后，Step A=DONE(结果在 steering queue PENDING)，Step B=DISPATCHED(子 agent 死了)。重启后 `count_dispatched_steps` 仍 > 0 → 不触发 auto-turn → A 的结果卡在 steering queue。sweeper 的 `_liveness_sweep` 要 12 小时才 fail Step B。

**修复**: 在 sweeper 里加 DISPATCHED-only 的短超时 fail。

**`agent/tools/subagent/registry/sweeper.py`** `_do_sweep` 里新增:

```python
_DISPATCHED_ORPHAN_GRACE_S = 300  # 子 agent 死后 5 分钟才 fail step

async def _fail_dead_dispatched_steps():
    """Fail DISPATCHED steps whose child agent is dead (not live).

    Faster than the 12h liveness sweep — catches crash-restart scenarios
    where count_dispatched_steps is stuck > 0 because a dead child's
    step is still DISPATCHED.
    """
    from agent.tools.taskflow.registry.store_sqlite import get_non_terminal_flows_sync
    from agent.tools.subagent.registry.queries import get_run_by_child_session_key
    from agent.tools.subagent.registry.helpers import is_live_unended_run

    flows = get_non_terminal_flows_sync()
    for flow in flows:
        steps = (flow.get("state") or {}).get("steps") or []
        for step in steps:
            if str(step.get("status") or "") != "dispatched":
                continue
            child_key = step.get("child_session_key")
            if not child_key:
                continue
            child_run = get_run_by_child_session_key(child_key)
            if child_run is None:
                # run record 不在内存(重启后) — 查 SQLite
                continue
            if is_live_unended_run(child_run):
                continue  # 子 agent 还活着，等
            # 子 agent 已死(TERMINAL) — 检查 grace
            ended_at = child_run.execution.ended_at
            if ended_at is None:
                continue
            age = time.monotonic() - ended_at
            if age < _DISPATCHED_ORPHAN_GRACE_S:
                continue  # grace 期内，等
            # 超过 grace → fail 这个 step
            logger.warning(
                "Failing dead DISPATCHED step {} in flow {} (child {} dead {}s ago)",
                step.get("step_id"), flow["flow_id"], child_key, int(age),
            )
            await _fail_step_in_flow(flow["flow_id"], step.get("step_id"), "child_dead_after_grace")
```

`_fail_step_in_flow`: 读 flow state → 把目标 step 标 FAILED → `update_flow_with_conflict_retry` 持久化。fail 后 `count_dispatched_steps` 降低 → 如果降到 0 → 下一个 completion(或用户消息)触发 auto-turn → drain 取走 steering queue 积压。

**调用点**: `_do_sweep`(`sweeper.py:166`)里，在 orphan/liveness sweep 之前(先快速 fail 死 DISPATCHED，再做慢速 liveness):

```python
# _do_sweep 开头(boot GC 之后):
await _fail_dead_dispatched_steps()
```

**配置**: `config/features/agent_side/taskflow_infra.py`:
```python
"dispatched_orphan_grace_s": 300,  # 子 agent 死后 5 分钟 fail DISPATCHED step
```

### 问题 2: pending_injections 表 CONSUMED 行永不清理

**场景**: 每个子 agent 完成 → enqueue 一行 PENDING → drain 后 mark_consumed → CONSUMED 行永久留在表里。无 DELETE、无 TTL、无行数上限。长期运行单调增长。

**修复**: drain 消费后直接删除，不留 CONSUMED 残留。

**`agent/tools/subagent/registry/pending_injections.py`** 新增:

```python
async def delete_consumed(self, run_id: str) -> None:
    """Delete a consumed row immediately after drain."""
    async with self._connect() as db:
        await db.execute(
            "DELETE FROM pending_injections WHERE run_id=? AND status='consumed'",
            (run_id,),
        )
        await db.commit()
```

**`agent/tools/subagent/announce/steering_queue.py`** `drain`(`:204-236`)里，`mark_consumed` 之后立即删除:

```python
# steering_queue.py drain():
for item in items:
    item.consumed = await self._store.mark_consumed(item.run_id)
    if item.consumed:
        await self._store.delete_consumed(item.run_id)  # 消费后直接删
```

**效果**: drain 取走 → mark_consumed 确认 → 立即 DELETE → 表里只留 PENDING 行(等 drain 的)。CONSUMED 行不再积累。不需要 TTL、不需要 sweeper 定期清理、不需要 `consumed_at` 时间戳。

> 之前计划里的 `consumed_at` 字段和 sweeper 定期清理方案删除——drain 时直接删更简单、无延迟、无积累。

### 文件改动总览(更新)

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/tools/taskflow/registry/store_sqlite.py` | +`count_dispatched_steps()` ~8行 | ~8行 |
| `agent/tools/subagent/announce/delivery.py` | +`count_dispatched_steps` 检查 ~5行; +`should_coalesce` 跳过 EventBus 双通道 ~10行 | ~15行 |
| `config/features/agent_side/subagent_infra.py` | +`completion_coalesce_enabled` + `dispatched_orphan_grace_s` ~2行 | ~2行 |
| `agent/tools/taskflow/tools/taskflow_plan.py` | planner prompt 加验证步骤合并指令 ~3行 | ~3行 |
| `agent/tools/subagent/registry/sweeper.py` | +`_fail_dead_dispatched_steps()` ~30行; +调用点 ~2行 | ~32行 |
| `agent/tools/subagent/registry/pending_injections.py` | +`delete_consumed()` ~5行 | ~5行 |
| `agent/tools/subagent/announce/steering_queue.py` | drain 里 mark_consumed 后立即 delete_consumed ~2行 | ~2行 |
| 测试 | 计数器合并 + 崩溃恢复 + 死 DISPATCHED fail + CONSUMED 清理 + 配置开关 | ~70行 |

**总计**: ~68行实现 + ~70行测试 ≈ 138行
