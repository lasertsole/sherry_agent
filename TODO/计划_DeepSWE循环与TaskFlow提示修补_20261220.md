# DeepSWE 循环与 TaskFlow 提示矛盾修补计划

日期：2026-12-20
分支：`dev`
范围：第 1 项 DeepSWE eval harness 的 continuation/flow 状态问题；第 2 项 TaskFlow 状态提示与 TaskIntentRouter 的矛盾。不包含已经落地的 `ToolGuardrails` ping-pong/衰减、embedding 降级、`sessions_kill` 参数兼容等修复。

## 1. 背景与证据

### 1.1 20261219_233446（actionlint，F2P 5/55）

- 模型只改了 `config.go` 和新增 `rule_action_pinning.go`，没有接入 `linter.go` 规则注册、`command.go` CLI flag、per-path 配置合并，因此大量隐藏测试看到 0 个 error。
- 主代理在 `638.2s / 3600s` 时被 `_MAX_PLAN_CONTINUATIONS = 3` 截断；`no_progress_stop=false`，patch 仍在变化，flow 仍 open。
- step-1 子代理因为 `message_search` 触发 `bge-m3` 下载、`huggingface.co` 网络不可达而崩溃（embedding 降级已单独修）。
- 主代理同时收到互相矛盾的指令：
  - `taskflow_status`：`[running] action-pinning ... 0/4 steps done | blocked: 3 | next: step-1 ... (failed)`；
  - `taskflow_stall`：`paused (structural_deadlock); no step can advance. Decide replan or cancel`；
  - harness continuation：`step children are still running` + `Call taskflow(action="wait_all") now`，但当时没有 running child；
  - 同一轮又注入 `[SYSTEM DIRECTIVE: PLAN CONTINUATION]` 和 `[SYSTEM DIRECTIVE: TASK INTERRUPTION DETECTED] The user is changing direction (soft preemption)`。

### 1.2 20261220_000117（循环运行，已手工停止）

- 主代理在 `sed -n 28,84p linter_test.go`、`sed -n 155,216p linter_test.go`、`rg -n "func TestLinterLintOK" -A 60 linter_test.go` 三条命令间循环，累计 450+ terminal 调用、955 条消息，单次输入平均 ~227k tokens、最高 ~410k，并两次触发 `IterationBudget exhausted`。
- 该循环暴露的是 ToolGuardrails 对非幂等工具交替循环、ping-pong 输出 stagnation 的覆盖不足（已用 `db3ec913` 补 ping-pong；本计划不重复）。
- 同时说明长上下文、重 TaskFlow/reminder 指令会放大模型的重复退化。

## 2. 修补项

### P0-1：把 eval continuation 从固定 3 次改为 deadline + progress 驱动

文件：`evals/deepswe/suite.py`、`evals/devbench/suite.py`

现状：

- `_MAX_PLAN_CONTINUATIONS = 3`，循环为 `for attempt in range(1 + _MAX_PLAN_CONTINUATIONS)`；
- 只要还有 open todo/flow，且 patch 在变，继续 3 次后仍直接 `break`，即使 `deadline` 剩余大量时间。

修改：

1. 保留 `no_progress_stop` 与 `deadline` 两个真实停止条件；
2. 去掉“固定 3 次即停”的行为，但**不删除安全上限**：
   - 把安全上限提高到配置化常量（例如默认 8，可由 eval report 记录），避免模型靠每轮微小改动把任务拖到 deadline；
   - 主循环以共享 `deadline`（`_drive_deadline(timeout)`，默认 3600s）为硬边界，`open_items` 清空、`timeout/error`、`deadline` 到达即退出；
   - `no_progress_stop` 扩展为“patch 未变化 且 plan 状态未变化 且无 in-flight child”：plan 状态用 open todo 集合 + 非终态 flow 的 revision/step 状态摘要判断，防止每轮只产生无意义小改动时一直续轮；
3. report 增加明确的停止原因（例如 `continuation_stop_reason`: `plan_complete | no_progress | continuation_cap | deadline | turn_error`），便于区分“模型自己结束”与“harness 强停”；
4. `evals/devbench/suite.py` 的同名常量与循环行为同步，保持 `tests/evals/test_shared_eval_controls.py` 的 parity 语义；
5. 更新测试：
   - `tests/evals/test_shared_eval_controls.py` 中断言 `== 3` 的 pin 改为新上限/语义断言；
   - `tests/evals/test_deepswe_plan_scope_regression.py` 的 continuation 次数断言同步；
   - 增加“open plan + patch 持续变化 + deadline 未到，续轮超过旧上限”和“deadline 到 / 无进度即停”的回归测试。

验收：

- actionlint 任务在仍有 deadline 且 patch 变化时不会被 3 次续轮人为腰斩；
- 无进度或超时仍会及时停止，不引入无限续轮；
- 相关 harness 测试通过。

### P0-2：修正 `_flow_in_flight` 与 `_WAIT_PROMPT` 的判定

文件：`evals/deepswe/suite.py`（`_flow_in_flight`、`_WAIT_PROMPT`、调用处）

现状：

- `_flow_in_flight` 把 `status in {"ready", "dispatched"}` 都当作 in-flight；
- `ready` 只是待 dispatch，不代表有子代理在运行；
- flow `pause_reason` 存在（structural deadlock）时仍可能被当成 in-flight，向模型发 `_WAIT_PROMPT` 要求 `wait_all`。

修改：

1. `_flow_in_flight` 只把真正 `dispatched` 且仍有 live child（或 registry 中仍在 PENDING/RUNNING/INTERRUPTED）的步骤算作 in-flight；至少必须从 `{"ready", "dispatched"}` 去掉 `ready`；
2. 检测 paused flow（`state.pause_reason` 非空）：
   - 不发送 `_WAIT_PROMPT`；
   - 发送专门的 continuation 提示，明确“flow 因 structural_deadlock 暂停，先决定 replan / cancel / 直接继续实现”，不要声称 children 还在运行；
3. 若 flow 只是 `ready` 且没有 live child，统一走普通 `_CONTINUATION_PROMPT`；
4. 更新注释与测试：
   - `ready`-only flow 不能产生“step children are still running / wait_all”；
   - `dispatched` + live child 才走 WAIT 路径；
   - paused flow 不产生 WAIT 路径；
   - 失败/已终止 child 不触达 in-flight。

验收：

- transcript 中不再出现“无 running child 却要求 wait_all”的指令；
- `taskflow_stall` 与 harness 提示口径一致。

### P0-3：TaskIntentRouter 忽略系统 continuation 指令

文件：`agent/middlewares/task_intent_router/core.py`、可能涉及 `agent/middlewares/task_intent_router/intent.py`

现状：

- harness 注入 `[SYSTEM DIRECTIVE: PLAN CONTINUATION]...` 作为普通文本；
- `_last_human_text` 只跳过 metadata 中 `internal`/`task_intent*` 的消息，不认识 `[SYSTEM DIRECTIVE: ...]`；
- `classify_turn_intent` 的 `_SOFT_PREEMPT_PHRASES` 可能从 continuation/checklist 文本中命中软抢占关键词，在活跃 flow 上注入 `TASK INTERRUPTION DETECTED`，与 PLAN CONTINUATION 矛盾。

修改：

1. `_last_human_text`（或 `_route` 入口）识别并跳过内部指令前缀：
   - `[SYSTEM DIRECTIVE: PLAN CONTINUATION]`；
   - `<system-reminder` 包裹的消息；
   - 以及明确标注的系统载体（metadata `internal` / `origin`）；
2. 可选加固：在 `intent.py` 的分类入口直接识别系统指令前缀并返回 `TurnIntent.CONTINUE`（no-op），防止其他调用方绕过 `_last_human_text`；
3. harness 侧若可给 continuation prompt 带 metadata 或 origin，优先标记；但产品侧仍要防御纯文本 `[SYSTEM DIRECTIVE:`；
4. 测试：
   - 活跃 flow 下收到 `[SYSTEM DIRECTIVE: PLAN CONTINUATION]` 不产生 `TASK INTERRUPTION DETECTED`、不取消/不软抢占；
   - 真实用户 “wait / actually / change of plan” 仍正常触发 soft preempt；
   - 含 `wait` 等词的 continuation/checklist 文本不误触发。

验收：

- 同一轮不再同时出现 PLAN CONTINUATION 与 TASK INTERRUPTION DETECTED；
- 既有 TaskIntentRouter 单元/矩阵测试通过。

### P1-1：统一 `taskflow_status` 与 `taskflow_stall` 状态口径

文件：`workspace/prompt_builder.py`（`_build_taskflow_block`）、`agent/middlewares/reminder_catalog/sources.py`、`agent/tools/taskflow/registry/store_sqlite.py`（读取侧如需）

现状：

- `get_active_flows_sync` 只按 DB `status in (running, waiting)` 返回，paused flow 的 `state.pause_reason` 仍在；`_build_taskflow_block` 直接显示 `[running]`；
- 同轮 `taskflow_stall` 又显示 `paused (structural_deadlock); no step can advance`；
- blocked/failed step 的展示用 `next: step-1 ... (failed)`，容易被读成“下一步要做”而不是“需要决策”。

修改：

1. `_build_taskflow_block` 检测 `state.pause_reason`：
   - 优先显示为 `[paused]`（或 `[paused: structural_deadlock]`），不要显示 `[running]`；
   - paused flow 的提示改为指向 `taskflow(action='replan')` / `taskflow(action='cancel')`，或直接让 `taskflow_stall` 独占暂停决策，避免重复冲突；
2. 对 step `failed` 状态：
   - 不要放进模糊的 `next:`，改成 `failed: step-id (...)` + 可执行动作（resume with corrected result / replan / cancel）；
   - 保持 blocked 与 ready 的既有信息不丢失；
3. 明确 `taskflow_status` 与 `taskflow_stall` 的边界：
   - 若 `_taskflow_active` 包含 paused flow，则 board 不称 running；或者 `_taskflow_active` 排除 paused flow，由 `taskflow_stall` 单独负责；
   - 两处测试需固定最终选择；
4. 测试：
   - `tests/workspace/test_prompt_builder_taskflow.py` 增加 paused flow 显示断言（无 `[running]`、含 paused/replan/cancel）；
   - `tests/agent/middlewares/test_taskflow_stall_reminder.py` 保持 stall 只要求决策不重复 blocked 明细；
   - 增加 failed step 的展示/动作断言。

验收：

- 同一轮 reminder 不再同时把同一 flow 说成 running 和 paused；
- paused flow 的下一步动作唯一清晰（replan/cancel/或走 stall 提示）。

## 3. 验证顺序

1. 单元测试：
   - `pytest tests/evals/test_deepswe_plan_scope_regression.py tests/evals/test_deepswe_deadline.py tests/evals/test_deepswe_deadline_regression.py tests/evals/test_shared_eval_controls.py`
   - `pytest tests/agent/middlewares/test_taskflow_stall_reminder.py tests/workspace/test_prompt_builder_taskflow.py`
   - `pytest tests/agent/middlewares/test_task_intent_router.py`（新增 continuation 指令用例）
2. 静态门禁：`ruff check && ruff format --check`、`basedpyright`、`lint-imports`、`scripts/checks/check_assertion_coverage.py`（如有删改测试同步更新 baseline）。
3. DeepSWE 重跑第三题 `actionlint-action-pinning-lint`（WSL 主机，最新 dev）：
   - transcript 检查：无 `TASK INTERRUPTION DETECTED` 与 `PLAN CONTINUATION` 同轮冲突；无“无 child 却要求 wait_all”；无 paused flow 同时 `[running]`；
   - 检查 `continuation_stop_reason` 与 `continuations`，确认不是被 3 次上限截断；
   - 对比 F2P/P2P/patch/token/时长，并确认无工具循环。

## 4. 风险与回滚

- 提高/取消固定 continuation 次数会增加单个任务时长，必须保留 deadline 与 `no_progress_stop` 双保险；
- paused flow 从 `taskflow_status` 移除/降级显示要确保 `taskflow_stall` 始终能出现（其 `only_if_changed=False`、`cooldown_turns=1` 已保证每轮可见）；
- TaskIntentRouter 忽略系统指令只限明确前缀/metadata，不能放宽真实用户消息的取消/软抢占判定。
