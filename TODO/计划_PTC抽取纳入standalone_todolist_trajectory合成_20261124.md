# 计划：PTC 抽取纳入 standalone todolist — 主 agent trajectory 按 todo 分段合成 success_steps

- 日期：2026-11-24
- 状态：**待评审**
- 来源：PTC 编译入口（`ptc_compile.py:178`）遍历 `aggregated_handoff.success_steps`——这来自子代理 handoff。standalone todolist 无子代理 → `success_steps` 为空 → 不编译 PTC 脚本。用户洞察：todolist 可视为线性 taskflow，应纳入 PTC 抽取。本计划从主 agent 自己的 trajectory（`trajectory_store`）按 todo 状态转换分段合成 `success_steps`
- 风险等级：**低-中** —— 新增一个合成模块 + `ptc_compile.py` 一处 fallback 接线；不改 `compile_step_script`、不改 PTC compiler、不改 todo store、不改 trajectory store、不改 skill review 路径
- 关系：补齐 [[计划_LDW抽取纳入standalone_todolist]] 的 PTC 侧；两者独立可分批落地

---

## 0. 问题与目标

### 0.1 现状（已逐行核实）

PTC 编译（`agent/middlewares/summarization/ptc_compile.py:178-184`）：

```python
aggregated = context.get("aggregated_handoff") or {}
groups: dict[str, list[dict[str, Any]]] = {}
for step in aggregated.get("success_steps") or []:
    step_id = str(step.get("step_id") or "").strip()
    if step_id and str(step.get("tool") or "").strip():
        groups.setdefault(step_id, []).append(step)
if not groups:
    logger.debug("PTC compile: no step-attributed success_steps, skipping")
    return
```

`success_steps` 来自 `aggregated_handoff`（skill review 从子代理 handoff 聚合）。standalone todolist 无子代理 → `aggregated_handoff` 为空 → `groups` 空 → **跳过 PTC 编译**。

### 0.2 目标

从主 agent 的 trajectory（`trajectory_events` 表）合成 `success_steps`：
1. 查 trajectory 找所有 `todowrite` 调用，解析 args 里的 todo 列表状态
2. Diff 连续状态找出每个 todo 的 `in_progress → done` 转换边界
3. 收集边界之间的非 todowrite 工具调用 → 每个 todo 的"成功步骤序列"
4. 映射成 `success_steps` 格式，喂给现有 `compile_step_script`

**不改 PTC compiler**——`compile_step_script` 只消费 `success_steps` 列表（每条 `{step_id, tool, step, flow_id}`），不关心来源是子代理 handoff 还是主 agent trajectory。

---

## 1. 现状锚点

### 1.1 PTC 编译路径

| 位置 | 现状 |
|---|---|
| `ptc_compile.py:133-170` | `_compile_ptc_scripts(context, before, after, review_text, *, session_id)` — 入口 |
| `ptc_compile.py:152-155` | `plan_key = context.get("plan_key")` — 无 plan_key 则跳过 |
| `ptc_compile.py:171-178` | 从 `aggregated_handoff.success_steps` 构建 `groups` dict，按 `step_id` 分组 |
| `ptc_compile.py:180-184` | `if not groups: return` — **空则跳过（本计划的接入点）** |
| `ptc_compile.py:186-230` | 遍历 `groups`，每 step_id 调 `compile_step_script(success_steps=steps, ...)` |
| `agent/tools/ptc/compiler.py:174-265` | `compile_step_script(...)` — 用 LLM 把 `success_steps` 编译成 Python replay 脚本 |

### 1.2 trajectory store（数据源）

| 位置 | 现状 |
|---|---|
| `server/service/trajectory_store.py:73-82` | 表 `trajectory_events(event_id, session_id, turn_id, seq, ts, kind, is_error, summary, payload_json)` |
| `trajectory_store.py:155-157` | `tool_start` 的 payload：`{"tool_name": "...", "args": {...}}` |
| `trajectory_store.py:162-168` | `tool_end` 的 payload：`{"result": "...", "duration_ms": ..., "error": ...}` |
| `trajectory_store.py:370-410` | `TrajectoryStore.read(session_id, *, turn_id=None, limit=50, offset=0)` — 按 `seq` 排序返回事件列表 |

### 1.3 todowrite 的 args 结构

`agent/tools/todolist/tools/todowrite.py:69-88`：
- `action="replace"`：`args.todos` = 完整 todo 列表，每项含 `todo_id` / `content` / `status`
- `action="add"`：`args.content` / `args.todo_id` / `args.priority`
- 主 agent 改状态时用 `action="replace"` 传完整列表（含更新后的 status）

### 1.4 success_steps 的消费侧（不改）

`ptc_compile.py:183-186` 消费每条 step 的 `step_id` + `tool`；`ptc_compile.py:219` 消费 `step`（任务描述）；`compile_step_script` 把整组 steps 发给 LLM 编译成 replay 脚本。

---

## 2. 设计

### 2.1 新模块 `ptc_todo_synthesis.py`

`agent/middlewares/summarization/ptc_todo_synthesis.py`：

```python
"""Synthesize PTC success_steps from the main agent's trajectory for
standalone-todolist plans (no subagent handoffs).

The trajectory records every tool call with a timestamp. ``todowrite`` calls
carry the full todo list state in their args — diffing consecutive states
yields each todo's ``in_progress → done`` transition, and the tool calls
between those transitions are that todo's "success procedure".
"""

async def synthesize_todo_success_steps(
    session_id: str,
) -> list[dict[str, Any]]:
    """Build success_steps from the main agent trajectory, segmented by todo.

    Returns a flat list of ``{step_id, tool, step, flow_id, args}`` dicts, one
    per non-todowrite tool call between a todo's ``in_progress`` and ``done``.
    Empty list when no transitions found (fail-open: PTC compile skips).
    """
    from server.service.trajectory_store import get_trajectory_store

    store = get_trajectory_store()
    # limit=10000: trajectory has per-session prune, single session usually < 1000
    trajectory = await store.read(session_id, limit=10000)
    if not trajectory:
        return []
    ...
```

### 2.2 合成算法

```
1. trajectory = await store.read(session_id, limit=10000)   # 全量
2. tool_starts = [e for e in trajectory if e["kind"] == "tool_start"]
3. todo_writes = [e for e in tool_starts if e["payload"]["tool_name"] == "todowrite"]
4. # 解析每个 todowrite 的 args——只处理 action="replace"（只有 replace
   # 携带完整 todo 列表含 status；action="add" 不改现有 status）
   transitions = []   # [{todo_id, status, seq, ts, content}]
   prev_state = {}
   for tw in todo_writes:
       args = tw["payload"].get("args") or {}
       if str(args.get("action") or "") != "replace":
           continue                   # add/list 不改 status，跳过
       todos = args.get("todos") or []
       if not isinstance(todos, list):
           continue                   # 格式异常，跳过
       curr_state = {t["todo_id"]: t for t in todos
                     if isinstance(t, dict) and t.get("todo_id") is not None}
       for tid, todo in curr_state.items():
           prev = prev_state.get(tid, {})
           if prev.get("status") != todo.get("status"):
               transitions.append({
                   "todo_id": tid,
                   "status": todo.get("status"),
                   "seq": tw["seq"],
                   "ts": tw["ts"],
                   "content": todo.get("content", ""),
               })
       prev_state = curr_state
5. # 按 todo_id 配对 in_progress → done
   for each todo_id:
       in_prog = first transition with status="in_progress"
       done = first transition after in_prog with status="done"
       if no in_prog: skip (never started)
       if no done: done = last tool_start (window extends to end)
6. # 收集 [in_prog.seq, done.seq] 之间的非 todowrite tool_start
       work_tools = [e for e in tool_starts
                     if in_prog.seq < e["seq"] <= done.seq
                     and e["payload"]["tool_name"] != "todowrite"]
7. # 映射到 success_steps（带 args 供 compiler 参考）
       for e in work_tools:
           success_steps.append({
               "step_id": f"todo-{todo_id}",
               "tool": e["payload"]["tool_name"],
               "step": in_prog.content,      # todo 的 content 作为任务描述
               "flow_id": "",                # standalone，无 flow
               "args": e["payload"].get("args") or {},  # 工具参数（compiler 可参考）
           })
8. return success_steps
```

**多 todo 同时 in_progress**：工具调用归给 `seq` 最大的（最近开始的）todo。匹配 agent 典型行为（一次专注一个 todo）。

**无转换可解析**（agent 用非标准模式，如只 replace 不改 status）：返回空列表 → PTC 跳过（fail-open）。

### 2.3 接入 `ptc_compile.py`

`ptc_compile.py:180-184` 改为：

```python
if not groups:
    # No subagent handoffs — try synthesizing from the main agent's own
    # trajectory (standalone todolist, no TaskFlow dispatch).
    from .ptc_todo_synthesis import synthesize_todo_success_steps

    synthesized = await synthesize_todo_success_steps(session_id)
    if synthesized:
        for step in synthesized:
            step_id = str(step.get("step_id") or "").strip()
            if step_id and str(step.get("tool") or "").strip():
                groups.setdefault(step_id, []).append(step)
    if not groups:
        logger.debug("PTC compile: no success_steps (handoff or trajectory), skipping")
        return
```

**接入点在 `if not groups` 之后**——只有子代理 handoff 为空时才查 trajectory。有子代理 handoff 的 TaskFlow 计划不受影响。

### 2.4 plan_key 来源与 PTC/LDW 独立性

PTC 脚本文件名 = `script_filename(plan_key, step_id)`（`ptc/scripts.py`）。`plan_key` 来自 `context["plan_key"]`——由 `_build_plan_context`（`handoff_tree.py:582`）设为 `identity.key`（**path-based**，非 goal-aware）。合成的 `step_id = "todo-{todo_id}"`。

**PTC 和 LDW 是独立系统**：PTC 用 path-based `identity.key`，LDW 用 goal-aware `replay_plan_key(identity, session_id, goal_text)`。两者的脚本 lookup 路径不同（PTC 在 `spawn/ptc_prefill.py`，LDW 在 `replay.py`），不交叉引用。plan_key 不一致是**预期行为**，不影响正确性——PTC 脚本在 PTC 自己的命名空间内 compile/replay 一致即可。

### 2.5 PTC replay 侧（不改）

`agent/tools/ptc/replay_scripts.py` 的 `lookup_script(step_id)` 按 step_id 精确匹配文件名。合成的 `step_id = "todo-3"` 产生文件 `ptc__<plan_key>__todo-3.py`，replay 时用同一个 step_id 查找——不需要改 replay 侧。

但 **PTC replay 的触发条件**（`_execute_subagent_scoped` in `spawn/ptc_prefill.py`）是在 TaskFlow step spawn 子代理时查 PTC 脚本。standalone todolist 不 spawn 子代理 → PTC 脚本编译出来了但 **replay 不会自动触发**——除非 agent 后续把 todo 升级成 TaskFlow（此时 step_id 匹配、脚本命中）。

这意味着：**PTC for standalone todolist 的价值是"提前编译好脚本，等 agent 升级到 TaskFlow 时直接命中"**——而不是"立即 replay"。与 LDW 的"编译 DAG 结构，等 replay 时重用"同理。

### 2.6 边界情况

| 场景 | 行为 |
|---|---|
| 有子代理 handoff（TaskFlow 计划） | `groups` 非空 → 不查 trajectory → 现有行为 ✅ |
| standalone todolist，agent 标了 in_progress → done | 正常分段 ✅ |
| agent 只 replace 不改 status（创建即 done） | 无转换 → 空 → skip ✅ |
| agent 多次 toggle in_progress/pending | 取第一个 in_progress 和之后的第一个 done ✅ |
| 多个 todo 同时 in_progress | 工具调用归最近开始的 todo ✅ |
| trajectory 为空（新会话 / 被清理） | `read` 返回空 → 无转换 → skip ✅ |
| `read` limit=50 不够（长会话） | 传 `limit=10000`（trajectory 全量通常 < 1000 条） |
| todowrite args 解析失败（非标准格式） | `try/except` 跳过该条 → 退化到更少转换 → fail-open ✅ |
| `read` 抛异常 | `try/except` 返回空 → skip ✅ |

---

## 3. 实施步骤

| # | 内容 | 文件 | 改动量 |
|---|---|---|---|
| 1 | `synthesize_todo_success_steps(session_id)` 函数 | `agent/middlewares/summarization/ptc_todo_synthesis.py`（新建） | +90 行 |
| 2 | `ptc_compile.py` 的 `if not groups` 块加 fallback | `agent/middlewares/summarization/ptc_compile.py:180-184` | +10 行 |
| 3 | 测试 | `tests/agent/middlewares/test_ptc_todo_synthesis.py`（新建） | +100 行 |

**不改**：`compile_step_script`（compiler.py）、PTC replay（replay_scripts.py / ptc_prefill.py）、todo store、trajectory store、skill review runner、LDW 路径。

---

## 4. 验收

### 4.1 测试用例

**`test_ptc_todo_synthesis.py`**（新建，mock `TrajectoryStore.read`）：

1. trajectory 有 3 条 todowrite（创建 3 todo → todo #2 in_progress → todo #2 done），中间夹 2 条 read_file + 1 条 write_file → 合成 `success_steps` = 3 条，全 `step_id="todo-2"`，tool 分别为 read_file/read_file/write_file
2. todo #1 in_progress 但未 done → 窗口延伸到 trajectory 末尾 → 包含末尾全部非 todowrite 工具
3. 无 in_progress 转换（agent 只 replace 创建 todo，不改 status）→ 空
4. 无 todowrite 调用 → 空
5. trajectory 为空 → 空
6. 多 todo 同时 in_progress（todo #1 → #2 in_progress → #2 done → #1 done）→ #2 的窗口归 #2；#1 的窗口从 #1 开始、跨 #2 的工具（归 #2，因为 #2 更近）→ #1 的工具只含 #2 done 之后的
7. todowrite args 格式异常（`args.todos` 不是 list）→ 跳过该条、不崩
8. `read` 抛异常 → 返回空

**`test_ptc_compile.py`**（追加 1 用例）：

9. `_compile_ptc_scripts`：`aggregated_handoff.success_steps` 为空 + trajectory 有 todo 转换 → fallback 到 synthesizer → 编译出 PTC 脚本（mock `compile_step_script` 返回 code）→ 写入 skill 目录

### 4.2 手测

- agent 用 todowrite 建 5 条 todo（无 taskflow）→ 逐条标 in_progress → 做 2-3 次工具调用 → 标 done → 全部完成 → skill review 触发 → PTC compile fallback 到 trajectory 合成 → 每个 todo 生成一个 PTC 脚本（`ptc__<plan_key>__todo-1.py` 等）
- 检查生成的脚本内容：包含合成的工具调用序列（read_file / write_file 等）
- 后续同类任务 agent 升级到 TaskFlow → step_id 匹配 `todo-1` → PTC pre-fill 命中 → 子代理跳过 LLM

---

## 5. 风险与缓解

| 风险 | 缓解 |
|---|---|
| trajectory 解析复杂、todowrite args 格式可能变 | 解析全部 `try/except` 包住；失败 → 空 → PTC skip（fail-open） |
| `read(limit=10000)` 在超长会话上不够 | trajectory 有 per-session prune（`_PRUNE_INTERVAL_S=60`），单会话通常 < 1000 条；不够时分页查询 |
| 合成的 success_steps 缺 args 详情（compiler 可能需要工具参数） | `tool_start` 的 payload 已含 `args` dict；合成时带上 `"args": e["payload"].get("args") or {}`（§2.2 步骤 7）→ compiler 可参考 ✅ |
| PTC 脚本编译出来但 replay 不触发（standalone todolist 不 spawn 子代理） | 这是预期行为：脚本"提前编译好，等 agent 升级到 TaskFlow 时命中"；与 LDW 的"编译 DAG 结构，等 replay 时重用"同理。若要立即生效，需 agent 升级到 TaskFlow——[[计划_DelegationPressureGate补todowrite升级路径]] 推动这一步 |
| 多 todo 同时 in_progress 的工具归属性不精确 | 归最近开始的 todo（LIFO）匹配典型行为；若实际偏差大，可改为"归所有 active todo"（一条工具出现在多个 step 的 success_steps 里）—— compiler 能处理 |
| trajectory 被清理后历史转换丢失 | trajectory prune 按 session 保留近期事件；旧会话的 PTC 脚本已写入 skill 目录（不随 trajectory 清理消失）→ 脚本在、转换源不在 → 不影响已有脚本的 replay |

### Kill criteria

- 若 trajectory 解析的 success_steps 质量太低（编译出的 PTC 脚本在实际 replay 中成功率 < 30%），降级方案：不在 PTC compile 时自动合成，改为在 `todowrite` 工具结果里追加 hint（"Tip: use `taskflow_flow(action='plan')` to enable automatic replay script compilation for these steps."）——推动 agent 升级到 TaskFlow，让现有 PTC 路径自然工作
- 若 todowrite args 格式不稳定导致解析经常失败，替代方案：在 todo store 加 `started_at` / `completed_at` 列（schema 改），`update_todos` 在 status 转换时 stamp → 用时间戳范围查 trajectory，不依赖 args 解析
