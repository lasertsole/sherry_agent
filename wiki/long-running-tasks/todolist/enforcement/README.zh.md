# 🛡️ TodoList 强制执行层 — E1–E7 与编排纪律

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> [TodoList](../README.zh.md) 的一部分：让编排者持续规划、委派、验证与诚实的七层强制执行（E1–E7）。

---

## 强制执行层 E1–E7

### E1: 系统提示词强制 — orchestrator doctrine

添加到 `AGENTS.md`，零代码纯文本：

```markdown
## Task Management & Orchestration (CRITICAL)

### Orchestrator Doctrine (MANDATORY)

YOU ARE AN ORCHESTRATOR — NEVER THE IMPLEMENTER.

- You DO NOT write code. You DO NOT edit product files.
- EVERY unit of implementation MUST be delegated to a spawned subagent.

### When to Create Todos (MANDATORY)

- Multi-step task (2+ steps) → ALWAYS create todos first
- Uncertain scope → ALWAYS (todos clarify thinking)

### Workflow (NON-NEGOTIABLE)

1. IMMEDIATELY on receiving request: todo to plan atomic steps.
2. For each checkbox: decompose into atomic sub-tasks for ONE worker.
3. DELEGATE every sub-task via task tool — route by category.
4. Before starting each step: Mark in_progress (only ONE at a time)
5. After subagent returns: verify via acceptance criteria, then mark completed.

### Transition Barrier (CRITICAL)

- Do NOT mark a todo as completed while its subagent is still running
- Do NOT mark a TaskFlow-linked todo completed while its step is not `done`

### Completion Verification Contract

- DoneClaim → AdversarialVerify → FullyDone
- If verification fails, the task is NOT done — re-dispatch or fix.

**FAILURE TO FOLLOW ORCHESTRATOR DOCTRINE = INCOMPLETE WORK.**
```

### E2: 工具描述强制 — 格式 + 委派规则

在 `build_todolist_tools()` 中覆盖 todo 描述，注入 MANDATORY 格式规则：

- 标题编码 WHERE/WHY/HOW/RESULT
- 原子粒度（1-3 次工具调用）
- 同时只有一个 in_progress
- 不得在 subagent 返回前标记 completed（转换屏障）
- 不得在未验证前标记 completed（完成验证契约）
- 优先用 patch/add/remove 局部 action；replace 会重发所有 todo_id。

### E3: 续作强制器 — 事后闭环核心 ★★

turn 结束后如果有未完成 todo，系统自动注入续作消息把 LLM 拉回来。不依赖模型自觉。

**关键常量**：

- `_MAX_STAGNATION = 3`（连续 3 次无变化 → 停止）
- `_BASE_COOLDOWN_S = 2.0`（基础退避）
- `_MAX_COOLDOWN_S = 60.0`（最大退避）
- `_FAILURE_RESET_WINDOW_S = 300`（5 分钟无失败 → 重置）
- `_MAX_RECOVERY_ATTEMPTS = 2`（恢复模式上限）
- `_MAX_CONTINUATION_TURNS = TODOLIST_INFRA["max_continuation_turns"]`（15）——连续续作 turn 上限 → 注入最后一条停止指令后静默

**工作流程**：

```
turn ends (no tool_call, agent loop exits)
  → Summarization.aafter_agent (reset reminder hashes; live todo block rebuilt next turn)
  → TodoContinuationEnforcer.aafter_agent
      → is_abort_error? → skip
      → a turn the gate did not inject (user message / subagent completion)?
        → reset the continuation budget
      → incomplete plan? → no → reset() (+ the skill-review fork)
      → budget spent (latched)? → silent, wait for a user message
      → continuation turns >= 15? → STOP_PROMPT + latch → return
      → get_todos_sync(session_id) → filter incomplete
      → check_stagnation: snapshot compare, N consecutive no-change?
          → should_enter_recovery? → RECOVERY_PROMPT
          → else: stop continuation
      → is_in_cooldown? → skip
      → build continuation prompt (full todo status + flow/step)
      → maybe_trigger_auto_turn(session_key, prompt)
          → detect_state()
              → idle? → fire-and-forget
              → busy(ws_task/answering)? → the ENDING TURN's own stream is still
                draining (this hook runs inside it): wait up to
                TODOLIST_INFRA["continuation_self_idle_wait_s"] (30 s) for it to
                finish, then fire
              → busy(hitl_pending/auto_turn_inflight)? → refused, dropped
                (a continuation fired from inside an auto-turn instead chains
                 behind that in-flight task via _AUTO_TURN_CTX)
      → user message inside that wait → still busy at the cap → drop → reset()
```

**续作预算**：`mark_injected`——每条指令在 trigger 接受后必经的唯一节点——同时给该 turn 计数，因此这个计数器就是真正投递成功的连续续作 turn 数（被 trigger 拒绝的指令不计入，下一轮 turn 结束时重试；恢复指令同样计入）。到 15 时，强制器发出最后一条 `[SYSTEM DIRECTIVE: CONTINUATION BUDGET EXHAUSTED]` 指令、给会话上锁，并保持静默，直到出现一个不是本强制器注入的 turn——真实用户消息，或子代理完成通知（那是新事件，不是续作）——才重置计数器与锁。这条上限覆盖停滞检测看不见的形态：模型每轮都微改计划（改一个状态、加一个 step）让快照一直在动，streak 永远不触发。在运行中的 auto-turn 内触发的续作会通过 `_AUTO_TURN_CTX` 排在该在途任务之后串联执行，而不是返回 `already_pending`，因此收尾指令不会丢失。

**最终校验提醒**：计划完成时（没有未完成 todo、也没有活跃 flow），门在把计划当作完成之前，花一个自动 turn 注入自查提示：重读 diff、真正跑测试/类型检查/lint、启动用户可见的改动。它是**提示而不是门**——不查证据、不阻塞。节流以已完成计划的指纹为键，agent 扩展计划后会得到新的提醒；投递被拒会重试。走 TaskFlow 的会话跳过它（由 flow 的 finish 门负责校验）。自动 turn 通道**不存在**（headless 运行、eval 框架）不算拒绝：那里提醒永远无法投递，因此门直接进入经验抽取分支，而不是把已完成的计划搁置在一条送不到的提示之后。

**文件**：`stagnation_tracker.py`（~190 行）+ `todo_continuation/core.py`（~545 行）+ `agent/core.py`（~2 行注册）。

### E4: 转换屏障 — 双保险

**Prompt 级**（E1 AGENTS.md）：subagent 运行中 / TaskFlow step 未 done 时不得标 completed。

**代码级硬阻断**（`service.py`），两个来源都不在 todolist 内建调度器：

1. **TaskFlow step 状态**：todo 关联 `flow_id`/`step_id` → 只有 `done` 允许标 `completed`，`blocked`/`ready`/`dispatched` 都阻断。
2. **subagent registry 存活检测**：todo 关联 `subagent_id` → `get_run_by_child_session_key` + `is_live_unended_run` 判断子会话是否仍在运行。

```python
for todo in validated:
    if todo["status"] != "completed":
        continue
    # 来源 1：TaskFlow step 状态
    flow_id, step_id = todo.get("flow_id"), todo.get("step_id")
    if flow_id and step_id:
        step_status = _read_taskflow_status(flow_id, step_id)
        if step_status is not None and step_status != "done":
            raise TodoStoreError(
                f"Cannot mark todo completed: TaskFlow step {step_id} is '{step_status}'. "
                "Call taskflow(action='wait_all') to wait for the whole flow to finish/stop first."
            )
    # 来源 2：subagent 存活检测
    if todo.get("subagent_id") and _is_subagent_running(todo["subagent_id"]):
        raise TodoStoreError(
            f"Cannot mark todo completed: subagent {todo['subagent_id']} is still running."
        )
```

**Verify todo 契约 + 意图漂移门禁**（系统自有的 `[VERIFY]` todo，仅 MAIN agent）。每个非空计划恰好获得一个置于末尾的 verify todo；其完成要求所有 work todo 终态、Phase 1 系统事实核对（执行者 handoff 对账证据账本）通过且计划未漂移。由调用方自行验收（不派发 reviewer 子代理），在验收报告中给出 `intent_match` / `intent_deviations`，并带着证据与修复建议回退偏离的 todo。未以 OK 结论结束的运行（`budget_exhausted` / `timeout` / `killed` / `error`）被标记为 **failed** 而不是 finished：它的报告是局部的，续作提示会明说，且在这种运行上完成 verify 不会解锁经验抽取（缺 outcome 或查不到 run 时保持 fail-open）。

若该门槛处 `dirty_paths(...)` 报告存在改动，`_assert_transition_allowed`
还会用 Gate C 的只读工具面运行一次有界的 `fork_agent(mode="light")`，预算为
`TODOLIST_INFRA["verify_fork_max_turns"] = 30` 轮。fork 异常或结论不明确一律
fail-open；显式 `VERIFY_FAIL` 只重开 `failed_todos` 指定的 todo，verify 保持
pending。无改动时，调用方提示词级自检不变。

`_assert_transition_allowed` 中的机器门禁在 verify todo 完成**之前**运行 `plan_drifted()`：计划文件必须仍哈希到锚点写入时的修订号，否则拒绝完成并要求 replan。锚点本身随每轮 todo reminder 注入（不在系统提示词中），并在 todo 列表消失时由 `_push_todo_update` 清除，因此旧意图不会泄漏到下一个任务。见 [计划模式 §意图锚点](../../../plan-mode/README.zh.md#意图锚点被批准计划的意图而不只是它的文件)。

### E5: 完成验证契约 ★★

三阶段完成验证，对"虚假完成"的最终防线：

```
Worker 返回 → DoneClaim → AdversarialVerify（5 gates）→ FullyDone / NOT done
  Gate 1: Plan reread（重读计划，确认验收标准）
  Gate 2: Automated verification（运行验证命令）
  Gate 3: Manual QA（人工或 agent 检查）
  Gate 4: Adversarial QA（对抗性检查：stale state / dirty worktree / leftover resources）
  Gate 5: Cleanup（清理临时资源）
```

这是提示词中的 orchestrator 教条，不是运行时验证器：不存在 `verifier.py`。运行时门是证据驱动的 `SubagentCompletionDrainMiddleware`，在子代理完成后注入 `[GATE] Completion blocked: verification evidence missing or failing`；flow 级由 TaskFlow finish 的 dag_completeness / unresolved_steps / evidence_reconciliation / evidence_reconciliation Phase 2 四道门覆盖。

### E6: 委派路由 ★

**生命周期**：

```
LLM creates todo (with category + delegation fields)
  → #a fan-out reminder (first time per session)
  → #b category tells LLM which subagent type to spawn
  → #c AGENTS.md guides how to delegate
  → Dependent steps: taskflow(action="run_task", depends_on=[...]) → blocked or dispatched
  → Ready steps: taskflow(action="dispatch", flow_id, step_ids) → get child_session_key
  → LLM updates todo's subagent_id + flow_id/step_id
  → #d-prompt: "Do NOT mark done before step done / subagent returned"
  → #d-code: update_todos() checks step status + is_live_unended_run() → hard block
  → taskflow(action="wait_all") waits for the whole flow to stop → auto-resume injects results → E5 completion verification → LLM marks completed
```

**Category 路由表**（原由已退役的 `ulw-execute` 技能教授；同一路由现由 `todo` 的 `_FANOUT_REMINDER` 与 `delegation` 字段描述承载）：

| Category     | 路由到                           | 说明               |
| ------------ | -------------------------------- | ------------------ |
| `quick`      | subagent spawn (default model)   | 机械、单文件、样板 |
| `deep`       | subagent spawn (reasoning model) | 复杂调试、跨模块   |
| `ultrabrain` | subagent spawn (最强 model)      | 困难逻辑问题       |
| `visual`     | subagent spawn                   | 前端、UI/UX        |
| `git`        | subagent spawn                   | git 操作           |
| `writing`    | subagent spawn                   | 文档               |

### E7: 意图识别与引导 — 事前触发器 ★★

双模式设计，解决"模型不自觉调用计划工具"：

| 场景                    | 模式           | 行为                      |
| ----------------------- | -------------- | ------------------------- |
| 首次任务请求，无计划    | E7a            | 注入完整引导 prompt       |
| 已 armed + 新任务       | E7a 轻量       | 注入短提醒                |
| 有活跃计划 + 用户发消息 | E7b            | 追加 plan-active reminder |
| 有活跃计划 + turn 结束  | (E3)           | E7 不干预                 |
| 非任务（问答/闲聊）     | 跳过           | 不注入                    |
| 压缩后 + 新任务         | E7a 重新 armed | 重新注入完整引导          |

**意图检测**：轻量级启发式，不调用 LLM（零延迟、零成本）——问答模式 → 非任务；闲聊模式 → 非任务；任务关键词 → 任务；长消息非问答 → 可能是任务。

**防循环设计**：E7b 优先于 E7a；E7a 每会话一次（`_armed_sessions` Set；已 armed 则只发短提醒）；E7b 只在 `before_model` 运行（E3 的 `after_agent` 续作不会触发 E7b）；`_is_system_directive()` 过滤系统注入消息（E7 注入带 `metadata={"origin":"task_intent","internal":true}`，存储层与过滤器可正向识别为内部消息，绝不当作真实用户请求，也不会进入会话标题或用户请求提取）；E3 有退避冷却；压缩后 re-arm。

**文件**：`agent/middlewares/task_intent/core.py`（~160 行）+ `agent/core.py`（~2 行注册）。
