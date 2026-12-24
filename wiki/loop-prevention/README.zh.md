# 🔁 失控循环防护：护栏、熔断器与崩溃门控

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> 一个常驻 Agent 如何阻止自己陷入死循环：针对模型调用与工具调用的每回合病理护栏，后台服务上的指数退避熔断器，子 Agent 之间可靠的完成通知投递，启动阶段的进程级崩溃门控，以及所有手段都失效之后的 REST / 手动逃生口。

失控循环（runaway loop）指任何系统自身无法跳出的循环：一次模型调用永远重复同一段文字、一次工具调用用同样失败的参数反复重试、心跳或 cron 任务朝着虚空空转、一次子 Agent 的完成通知永远到不了父 Agent（或者到达了两次）、又或者一个进程崩溃后被重启进同一次崩溃。这套 harness 无人值守地运行（cron 计划、心跳唤醒、子 Agent 清扫、漫长的对话回合），所以每一条循环都必须有一个由*系统本身*强制执行的边界，而不是一句"请你乖一点"的提示词。

以下每一条护栏都遵循两条设计规则：

1. **只降级，绝不崩溃。** 防护永远不会拖垮进程：后台服务*停止*，回合*优雅结束*，启动门控把进程*收缩*到纯 HTTP 模式。
2. **永远留一个逃生口。** 每个熔断器都有成文的手动重置方式（REST 端点、删除状态文件、或重启进程）。

**事实来源：** `agent/middlewares/tool_guardrails/core.py`、`agent/middlewares/iteration_budget/core.py`、`agent/middlewares/execution_advisor/core.py`、`agent/middlewares/max_tokens_boost/core.py`、`agent/middlewares/output_repetition_guard/core.py`、`agent/wrapper/repetition_guard.py`、`agent/middlewares/heartbeat_staleness/core.py`、`agent/middlewares/heartbeat_staleness/loop_watchdog.py`、`agent/middlewares/subagent_completion_drain/core.py`、`agent/tools/subagent/announce/delivery.py`、`agent/tools/subagent/announce/idempotency.py`、`models/LLMs/provider_repetition_penalty.py`、`config/models_settings.py`、`runtime/process/periodic_backoff.py`、`runtime/process/crash_loop_breaker.py`、`skills/builtin/core/cron/scripts/base.py`、`skills/builtin/core/heartbeat/scripts/base.py`、`agent/tools/subagent/registry/sweeper.py`、`server/__main__.py`、`server/trigger/http/cron.py`、`server/trigger/__init__.py`、`server/trigger/channels/core.py`、`pub/func/message/overflow_clip.py`。

## 🎯 总览与威胁模型

| 循环高度 | 表现形式 | 防御手段 |
|---|---|---|
| **文字死亡循环**（单次模型调用） | 同一句话 / 同一串字符被永远流式输出 | 按模型族的采样惩罚（`frequency_penalty` / `presence_penalty`）→ `OutputRepetitionGuard`（worker）+ `RepetitionGuardWrapper`（主 Agent 流式层） |
| **工具病理循环**（单回合） | 同一个失败的工具调用、乒乓配对、参数翻新 | `ToolGuardrails`：5 种病理 → WARN → BLOCK → HALT，带恢复模式 |
| **无界回合** | 模型调用永不停止 | `IterationBudget`（主 Agent 210 次 / 执行者 150 次 / 其他 worker 120 次；只计模型调用，工具结果免费） |
| **截断重试螺旋** | 被 `max_tokens` 截断的工具调用以垃圾参数执行 → 报错 → 模型重发，白白烧迭代 | `MaxTokensBoostMiddleware`：middleware 内有界重呼（3 次重试、提升封顶、预算 +0） |
| **溢出重试螺旋** | 超长上下文被拒绝 → 压缩触发 → 压缩后的上下文仍然溢出 → 提供商再次报错 | `Summarization`：先做不调 LLM 的溢出尾部裁剪，再走既有溢出路由，最后强制恢复 |
| **卡死回合** | 连续数分钟毫无进展（工具挂起、循环楔死） | `HeartbeatStaleness` 工具级硬超时 → 错误 ToolMessage + 心跳过期 kill → `HeartbeatTimeoutError`；loop-liveness watchdog → `os._exit(75)` |
| **后台服务循环** | 心跳 / 清扫器 / cron tick 永远失败 | `PeriodicBackoff`（耗尽 = 服务停止）/ cron 退化 → 自动停用 |
| **完成通知丢失或重复** | 子 Agent 已完成，但父 Agent 永远收不到通知，或者收到两次 | 完成通知 drain（只注入一次）+ announce 重试阶梯 + 幂等键 |
| **崩溃重启循环** | 进程启动即崩溃，守护进程重启后又崩进同一个坑 | `CrashLoopBreaker` → 纯 HTTP 模式 |
| **其余一切** | 某个熔断器停用了任务，或触发了启动门控 | Cron REST `failure-state` / `reset-failures`，状态文件重置 |

防御按高度分层，一层漏掉的失败会落进下一层：

1. **回合级**：每回合护栏约束单次对话回合（文字、工具、迭代次数、心跳时效）。
2. **恢复间歇**：一次 `ToolGuardrails` BLOCK 会先获得一个*受管重试窗口*，之后才升级为 HALT。
3. **后台级**：周期性服务按指数退避，连续失败 5 次后*停止*。
4. **进程级**：崩溃重启循环会触发启动熔断器，以最小化的纯 HTTP 模式启动。
5. **运维层**：REST 端点与成文的手动重置。

## ⚙️ 实现与架构

### 回合级：`ToolGuardrails`，工具调用病理检测

作用于主 Agent、worker Agent 和 后台评审子 Agent。每次工具调用的记录都会在评估*之前*追加进每回合状态（`state_register_mem` 中的 `tool_guardrail_state`），所以阈值是自包含的："第 2 次之后"意味着当前调用就是第 2 次，而第 5 次相同的无进展调用本身就达到 np=5 并被拦截。升级阶梯：ALLOW → WARN（向对话记录追加一条 nudge）→ BLOCK（拒绝该调用并附上说明消息）→ HALT（回合以一条终止消息优雅结束，与迭代预算同一模式）。

| 病理 | 信号 | WARN 阈值 | BLOCK 阈值 | hard-stop 模式 |
|---|---|---|---|---|
| 完全相同的失败重复 | 同一工具 + 相同（哈希后的）参数持续失败 | 2 | 5 | 5 次时 HALT |
| 同工具失败风暴 | 同一工具持续失败，参数可以不同 | 3 | 8 | 8 次时 HALT |
| 幂等无进展 | 同一幂等工具（或分组工具的幂等 action）返回它在本回合中已产出过的结果哈希 | 2 | 5 | 5 次时 HALT |
| 乒乓 | 不间断的 A → B → A → B 往返，且相邻两次调用均无进展 | 4 | 6 | 6 次时 HALT |
| 参数翻新 | 同一幂等工具轮换参数变体但结果不变（无进展） | 3 种变体 | 5 种变体 | 5 种时 HALT |
| 签名连击（不看状态） | 同一工具 + 相同参数哈希连续重复，无论结果状态（terminal 用 5） | 3（terminal：5） | 警告预算用尽后，拦截该精确签名 | 每回合最多 WARN 3 次；随后该精确调用在本回合剩余时间内被拦截，签名变化会重置连击 |
| 结果重复（非幂等工具） | 同一工具在参数不断变化时连续返回逐字节相同的结果（`probe1.py`、`probe2.py`……） | 3 | 6 | 6 次时 HALT |

网络命令失败现在会桥接为工具错误：`curl`/`wget`/`git fetch`/`git clone` 等非零退出码会 raise `ToolException`，经 `handle_tool_error` 变成 `ToolMessage(status="error")`，让 exact-failure 计数生效。本地命令（pytest、编译器、脚本）的非零退出仍作为普通文本返回（`status="success"`），agent 可以读取失败并继续迭代。`web(fetch)` 的 HTTP 4xx/5xx 同样 raise。签名连击补上另一个盲区：参数完全相同、结果看似成功的重复。它最多警告 `streak_max_warnings_per_turn` 次；预算用尽后，该精确的工具 + 参数签名会在本回合剩余时间内被拦截，因此反复重跑同一条命令的退化循环无法耗尽整个迭代预算。拦截只作用于该签名——其他参数和工具仍然可用——且绕过恢复模式（重复拦截不应被当作一次性重试放行）。

有一个刻意豁免：`read_file` 读取测试文件（路径含 `tests/`、`test_*.py`、`*_test.py`）属于验收反馈，不是无效探查。它不推进签名连击，也不进入 no-progress / 配对路径，方便 agent 在断言失败后重新读取期望值。只有 `read_file` 享受豁免；terminal/search 和源码文件读取仍按正常规则计数。

**结果重复**补上签名检测仍看不到的循环：参数每次都在变，输出却逐字节相同。SWE 20261103_203547 的 Sympy 运行就是典型：agent 写了 `probe1.py` 到 `probe19.py`，每次打印同一个 `prettyForm`，耗尽 90 次调用却没碰库代码。检测器对非幂等工具维护“每工具连续相同结果”的计数（幂等工具已由 no-progress 链覆盖），达到 `result_repetition_warn_after` 时每工具警告一次，达到 `result_repetition_block_after` 时拦截整个工具；与签名拦截一样绕过恢复模式，拦截持续到本回合结束。其他工具（包括写工具）仍然可用，agent 仍能完成它一直绕圈的那次修改。

**成功的源码编辑会解除这些拦截**：`patch_file` 在自己的 metadata 中声明 `clears_guardrail_blocks`，ToolGuardrails 在该调用成功时清空所有已累计的拦截、签名、结果连击，以及失败/无进展计数与调用记录。触发护栏的探针是由编辑前的旧文件回答的，继续封锁验证工具只会让 agent 无法测试新候选；而新建 `probeN.py` 的 `write_file` 不携带该标记，因此无法重新打开它自己所在的循环。

值得注意的细节：

- **恢复模式**（`recovery_mode_enabled=True` 默认开启）：第一次 BLOCK 不会把回合打入死牢。回合进入恢复状态，*precheck* 路径会放行被拦的工具，让重试得到全新评估。此后每次 BLOCK 都会递增违规计数器；一旦计数超过 `recovery_max_violations`（默认 1），动作升级为 HALT。实际效果：一个受管的重试窗口，而不是一堵立即竖起的墙。想要严格的无恢复行为就设 `recovery_mode_enabled=False`，或者设 `hard_stop_enabled=True` 把每个 BLOCK 阈值都变成 HALT（见上表）。
- **无进展即停滞（stagnation，`is_stagnant`）**：一次成功的幂等调用只有在**同一工具**本回合中已产出过完全相同的 `result_hash` 时才算无进展；结果发生变化即为进展。分组工具可以不声明整体幂等，而声明 `idempotent_actions`：只有 `action` 参数落在白名单里的调用才会被哈希（TaskFlow 哈希 `create`/`plan`/`update_steps`/`resume`；`knowledge` 哈希 `read`/`list`）。白名单优先于整体标记，未列出或缺失的 action 一律不视为可重复调用。**乒乓配对**对相邻两次调用的工具名做哈希，且只在*连续两次*调用都无进展时才累加。任何错误、结果发生变化（非无进展），或任何一次成功的非幂等（有副作用）调用，都会把所有已累计的配对连击清零。幂等工具返回变化结果同样不再计入参数翻新；非幂等工具的成功则会完全清空参数翻新状态。
- 护栏状态严格**回合作用域**：`before_agent` 会重置它，新回合从干净状态开始。

### 回合级：`IterationBudget`

每回合只计**模型调用**，每次 1 单位。一次工具调用对只算 1 单位：产生该调用 `AIMessage` 的那次模型调用；其 `ToolMessage` 结果免费。`HumanMessage` / `SystemMessage` / 注入的 system-reminder 本身不计次——只有随后的模型调用才计。主 Agent 210 次，执行者（executor）150 次，其他 worker Agent 120 次（基础默认 120；主/子上限不得低于各自的 210/150 默认值）。预算耗尽时，模型调用**不再调用模型**、直接返回终止 AIMessage；因此最后一条已请求工具的 AIMessage 仍会完整执行其工具调用并拿到 ToolMessage（成对不拆）。内部完成通知回合豁免（不消耗迭代次数）。计数器（`iteration_budget` / `iteration_budget_used`）在每个普通回合重置；续跑回合（goal-loop `CONTINUE`/`DRIFTED` 与 steer）设置 `CONTINUATION_TURN`，让 `before_agent` 保留累计计数与加成后的上限。续跑时剩余预算 ≤ 原始上限的 50% 会获得递减三轮加成（上限 1.5x：explore 120->180、executor 150->225），但连续较长结果相似度 >80% 时拒绝；没有可用加成且 `used >= cap` 时以 `BUDGET_EXHAUSTED` 和 `goal_loop_budget_exhausted_no_boost` 终结。旧 `run_iteration_cap` / `run_iteration_used` 键已删除。

### 回合级：`ExecutionAdvisorGate`（仅主 Agent）

安装在主 Agent 上，子代理永远不会安装（子代理 builder 不添加它，`_active` 也会拒绝 `:subagent:`/`:swarm:` 会话）。按单回合累计**读/探索类**工具调用，只建议、从不阻断（工具仅在 `metadata.delegation_pressure` 为 `"count"` 时计次，`"exclude"` 则不计）。第 **5** 次（`plan_nudge_after`）发一次 **PLANNING NUDGE**，只提真正注册了的规划工具——简单任务用 `todo`，多步任务用 `taskflow(action="plan")`；且仅在回合内既没调过 `todo` 也没建过 flow 时触发。若只有 `todo` 计划且条目数达到 **7**（`todo_count_escalate_after`），则在 `todo` 返回时立即注入一次升级为 TaskFlow 的提醒，不必再等读取次数。第 **7** 次读取通过自己的 mid-turn `abefore_model` 路径注入一条 `<system-reminder source="execution_advisor">` 警告；第 **12** 次注入语气更强的 escalated 系统提醒。7/12 消息分三种情况：已 dispatch 的 TaskFlow 提示“`wait_all` / `dispatch`，别再自己读”；只有 todo、没有 TaskFlow 时明确要求把 todo 转成子代理 DAG，不再把 agent 引回 `sessions_spawn`；完全没有计划时才建议 `sessions_spawn`。调用任意 TaskFlow 工具都会清除待触发的 todo 条目数提醒；成功的 TaskFlow dispatch（`taskflow(action="dispatch")` 或 plan 的 auto-dispatch）还会清零读取计数及 warn/escalate latch，让主 Agent 检查/验证后重新生效；失败的 spawn/dispatch 不清零。accepted/pending 的 `sessions_spawn` 会重置整份状态。写本身不清零读取计数，回合内每次图调用都累计，直到该次交接或 `after_agent`；`after_agent` 会清空一切——包括规划追踪和 todo 条目数标记——所以新回合会重新被催促规划。`SHERRY_EVAL_EXECUTION_ADVISOR=1` 仍是显式评测 arm 开关；产品主链始终包含该门。

### 回合级：`MaxTokensBoostMiddleware`，工具调用截断恢复

在主 Agent 与 worker Agent 上生效。当模型调用以截断结束（`finish_reason == "length"` /
`stop_reason == "max_tokens"`）**且携带工具调用**时，工具调用的 JSON 是垃圾：执行必然
失败、模型重发、每一轮都白白消耗 `IterationBudget` —— 这是一条回合护栏完全看不到的
无界重试螺旋。该中间件在 middleware 层内关掉这条螺旋：

- 第一次调用用原始 `max_tokens`；截断且带工具调用时，以
  `max_tokens = base × 2^attempt`（base 取 `MAIN_LLM_OUTPUT_MAX_TOKEN`，默认 8192；
  上限 32768；最多 3 次重试）在 `awrap_model_call` 内重呼 handler。
- **构造上即有界**：handler 总共最多 4 次调用，提升值封顶，且重呼发生在
  *middleware 内*，`IterationBudget` 计 **+0** —— 不会螺旋进预算。
- 被截断的中间结果被丢弃；agent 循环只看到最终（恢复后的）结果，截断内容不会
  写入 checkpointer，也不会被工具执行器拿到。
- **流式重呼剥离 callbacks**：第一次调用的截断 token 已经上线，因此每次重呼前
  移除 `request.config["callbacks"]` 避免重复输出，并在 `finally` 中恢复原始值
  （即使异常也恢复）。流式/非流式判定读取 `StreamTurn.run()` 按会话设置的
  `is_stream_turn` 标志——子代理（ainvoke）永远不带该标志，始终走非流式路径。
- 纯文本截断（无工具调用）不是这里处理的循环问题；服务层通过有界续写重流
  （最多 4 次）负责。

### 回合级：溢出恢复链，尾部裁剪 → 既有 route → 强制压缩

上下文溢出本身就是一种循环：提供商拒绝超长请求 → 压缩触发 → 压缩后的上下文仍然溢出 → 提供商再次报错。`Summarization` 用三段机制把它围住 —— 而第一段根本不调 LLM：

| 阶段 | 机制 | LLM 成本 | 何时运行 |
|---|---|---|---|
| **1. 溢出尾部裁剪（P1-2）** | `clip_overflow_tail`（`pub/func/message/overflow_clip.py`）把尾部连续的 `ToolMessage` 批次替换为 stub | 无 | 每个非 `fits` 路由（T1/T2/T3）之前，以及每个 T4/T5 恢复步骤之前 |
| **2. 既有路由** | `truncate_tool_results_only` / `compact_only` / `compact_then_truncate` | compact 类路由调一次辅助 LLM | 仅当裁剪单独无法把估算拉回线下时 |
| **3. 强制恢复（T4/T5）** | 先裁剪，再压缩 + 预算截断，最多重试 `MAX_OVERFLOW_RETRIES`（3）次 | 每个 compact 步骤 1 次调用 | 提供商抛出 payload-too-large / context-overflow 错误之后 |

裁剪绝不删除、重排或注入消息：它只经 `ToolMessage.model_copy` 替换内容，因此 `id` / `tool_call_id` / `name` / `additional_kwargs` 全部存活，工具配对与持久化水位保持不变。裁剪不够时整份结果被丢弃，既有路由在原始列表上照常运行。

▶️ 完整细节：[上下文治理](../context-governance/README.zh.md)

### 回合级：文字死亡循环，采样时预防 + `OutputRepetitionGuard`

**采样时预防**（`models/LLMs/provider_repetition_penalty.py`）：每个对话模型族向 OpenAI 兼容与 Google 提供商发送 `frequency_penalty` / `presence_penalty`（默认 0.3 / 0.2），Ollama 发送原生 `repeat_penalty`（1.1）；Anthropic、Bedrock、OpenAI 推理模型（o 系列 / gpt-5，其 API 拒绝该参数）与未知网关不发送任何字段。`.models` 的按族键（`MAIN_LLM_FREQUENCY_PENALTY` / `_PRESENCE_PENALTY`，辅助 / TaskFlow / 压缩 / 推理模型同理）逐个值覆盖全局 `REPETITION_PENALTY`：留空表示使用默认值，设值必须是 [-2, 2] 内的有限数字。模型配置面板把每一对渲染为数字输入框，非数字按键被拒绝，越界值在输入时即被夹回范围。它在 token 生成*之前*降低重复概率；下面的护栏仍在事后兜底，两层互补。

**跨调用检测**（`OutputRepetitionGuard`，worker 管线中的中间件）：

- 内容先归一化（NFKC → 去空白 → 去标点），再以首尾各 500 字符做双 `head|tail` MD5 哈希，能抓住长输出任意一端的重复。每个会话保留 30 个哈希的滚动历史。
- 连续 2 次相同输出时 WARN（追加一条 nudge）；3 次时 HALT（终止消息；halt 标志在本回合内粘滞）。跨调用匹配只需 1 个字符的内容，所以哪怕只是一个短句在连续调用间反复出现，也是有效的死亡循环信号。
- 单次输出内的**内部检测**：重复片段占比 > 0.6（按标点 / 换行切分，至少 6 个片段）、字符连跑 ≥ 8、短句（2-10 字符）连续重复 ≥ 5 次。少于 20 字符的内容直接跳过以避免误报。内部警告每个标签每会话最多触发一次。
- **推理内容独立追踪**：`reasoning_content` / `reasoning` / `reasoning_text` kwargs 以及内联的 `<think>` / `<thinking>` / `<reasoning>` 包裹各自维护独立的历史与 warned 标志。
- 该中间件恰好持有六个会话状态键（`SESSION_STATE_KEYS`），子 Agent 派生 Agent 被拆除时一并释放；中间件之间没有状态泄漏。

**流式层**（`RepetitionGuardWrapper`，包裹主 Agent）：

- 在*流中途*切除内部重复，赶在 chunk 到达客户端之前：先注入一条警告，然后压制该次调用剩余的流。
- HALT 短路：本回合一旦记录过 halt，后续模型调用直接返回 halt 消息。
- **幽灵流防护**（可选，生产环境已启用）：当一次新的 dict 输入调用取代一个仍在运行中的 run 时，丢弃旧的更新前模型文本。

### 回合级：`HeartbeatStaleness`，卡死回合看门狗

每回合注册一个 1 分钟定时器（`timer_call_register`），比较 `heartbeat_iter` / `heartbeat_tool` 计数器与上次观测值。任何进展都会重置陈旧计数；空闲 Agent 连续 **7** 个周期（约 7 分钟）无进展，或处于工具内部时连续 **20** 个周期（约 20 分钟）无进展，就设置 killed 标志，下一次进入 agent 循环时抛出 `HeartbeatTimeoutError`，让回合优雅结束。主 Agent 与 worker Agent 都有注册；每回合状态在 `before_agent` 重置，定时器在 `after_agent` 注销。

**工具级硬超时。** `awrap_tool_call` 对非 `skip_heartbeat` 工具施加 `stale_cycles_in_tool × heartbeat_interval_minutes` 超时；超时后记录日志、放弃（不取消）工具任务、清理 `heartbeat_tool` / `heartbeat_skip` / `heartbeat_killed` / `heartbeat_stale`，并返回错误 `ToolMessage` 让 Agent 换方法继续；`skip_heartbeat` 工具绕过该超时。外部取消（用户 stop、子代理超时/kill、进程关闭）仍会取消工具任务。

**进程级 loop-liveness watchdog。** `agent/middlewares/heartbeat_staleness/loop_watchdog.py` 由 Robyn startup handler（`server/__main__.py`）启动：守护线程每 30 秒通过 `call_soon_threadsafe` 探测主事件循环，连续 3 次未响应则以退出码 75 硬退出，让 fleet/桌面 supervisor 重启进程（独立 dev 进程则直接退出）。这覆盖了 async 工具超时与心跳定时器本身都无法运行的 loop 冻结场景。

### 回合级：用户中断、子代理传播与进程树

- `stop` 是**会话隔离**的：取消该会话的主 turn；仅在**用户 stop** 路径，通过现有 cascade kill 终止该会话的 killable 子代理（按 `run_id` 取消 task + 持久化 KILLED/reconciliation）。其他会话的主 Agent 与子代理不受影响；HITL resume / send-now 保持原有语义。
- 前台 `terminal`、`python_repl`、PTC 现在运行在独立进程组/会话中（POSIX `start_new_session`；Windows 新进程组）。取消/超时向**进程组**发 SIGTERM，有界等待后 SIGKILL（Windows `taskkill /T /F`）；`python_repl` 不再把线程里的子进程留在后台。
- 显式 `terminal(run_in_background=True)` 的任务在 stop 时保留；会话删除时按记录的 pgid 杀整个后台进程组。shell 内部 `&` / `nohup` 属于前台进程树，会随组一起被杀。bwrap/seatbelt 由进程组/后端命名空间覆盖；主动 `setsid` 逃逸是文档化的 P2 边界。
- 被用户 stop 杀掉的子代理回报 `[subagent:... interrupted]`（不是 failed），并进入 steering queue 等待下一轮，不自动开新 turn。主 turn 仍保留现有 `[interrupted]` marker。

### 管线级：子 Agent 完成 drain + announce 重试

**注入 drain**（`agent/middlewares/subagent_completion_drain/core.py`）：一个 `before_model` 中间件，负责把会话的 `SteeringQueue` 重新水合并排空，在下一次模型调用之前注入排队的完成载体。SQLite 行在 drain 时标记为 `CONSUMED`，因此检查点回放（HITL 恢复）绝不可能再次注入同一条完成通知；已消费的墓碑行超过 500 条时会清理最旧的（`PENDING` 行永不动）。该中间件完全 fail-open：所有失败都记日志后吞掉，父回合在没有注入的情况下继续。它封死了"子 Agent 早已完成、父 Agent 却永远等待"这条循环。

**完成合并**（`SUBAGENT_INFRA["completion_coalesce_enabled"]`，默认开启）：当同一 TaskFlow 中仍有其他步骤处于 `DISPATCHED` 时，`delivery.py` 跳过 EventBus 双通道且不触发 auto-turn，只把完成结果放入 steering 队列；流程中最后一个完成时才走正常三通道并唤醒主 Agent 一次，其 `before_model` drain 会在一次模型调用中注入所有排队载体。清扫器会把子运行已 TERMINAL 且超过 `TASKFLOW_INFRA["dispatched_orphan_grace_s"]`（300 秒）的 `DISPATCHED` 步骤标记为失败（`child_dead_after_grace`），避免崩溃后合并长期卡住。

**投递重试 + 幂等**（`agent/tools/subagent/announce/delivery.py`、`idempotency.py`）：忙会话的完成通知按固定阶梯重试瞬态失败（5s / 10s / 20s，上限 `announce_retry_max=3`；压缩错误用 1s / 2s / 4s / 8s）。永久失败从不重试。每次投递都以 `subagent_announce:{run_id}:gen:{generation}` 为键存入有界的内存幂等集合，所以重试的 announce 无法二次注入。重试耗尽 → run 置为 FAILED；软重试上限 → SUSPENDED；命中 `max_announce_retry_count`（10）次重试或超过 24 小时时限的 run 会被丢弃。加上清扫器的孤儿恢复，子 Agent 生命周期的投递侧就此有了边界。

### 后台级：`PeriodicBackoff`，一个熔断器，三个服务

`runtime/process/periodic_backoff.py` 是一台纯状态机（无线程、无 I/O）：

- `record_failure()`：`consecutive_failures += 1`；`current_interval = min(base × factor^n, max_interval)`；`consecutive_failures >= max_consecutive_failures` 时耗尽。
- `record_success()`：完全重置。默认值：`factor=2.0`、`max_interval=7200s`、`max_consecutive_failures=5`。

| 服务 | 基础间隔 | 失败间隔 | 耗尽后 |
|---|---|---|---|
| 心跳（`skills/builtin/core/heartbeat/scripts/base.py`） | 1800s（与 `HeartbeatConfig.interval_s` 一致） | 3600s → 7200s → 7200s → 7200s | CRITICAL 日志（"paused ... manual recovery required"）；循环直接返回，服务停止而进程继续活着 |
| 子 Agent 清扫器（`agent/tools/subagent/registry/sweeper.py`） | 60s（`sweeper_interval_seconds`） | 120s → 240s → 480s → 960s | CRITICAL 日志；`_running=False` 结束清扫任务 |
| Cron 任务熔断器（见下） | 按任务，5s 基础 | 退化 → 停用 | 任务自动停用 |

值得了解的语义：

- 心跳在其 tick *内部*记录成功（tick 自己吞掉错误），所以只有真正的 tick 失败才计数。暂停之后 `trigger_now()` 依然有效：手动戳一下就能绕过休眠中的循环。
- `stop_sweeper()` 会丢弃退避对象（`_backoff=None`），所以手动重启的清扫从全新状态开始。退避对象是懒创建的（`_get_backoff`），从不在 import 时创建。
- 生产环境中清扫器由 `server/trigger/channels/core.py` 的 `_schedule_sweeper` 启动，它把协程跳转到主事件循环上（`run_coroutine_threadsafe`）；该接线由 `tests/agent/tools/subagent/registry/test_sweeper_wiring.py` 覆盖。
- 退避状态存放在 Python 对象里：重启进程会重置心跳与清扫器的熔断器。

### 后台级：cron 任务失败熔断器

`skills/builtin/core/cron/scripts/base.py` 中的按任务状态机（`CronJobFailureState`，仅存内存；除 `enabled` 标志外从不写入 `cron_jobs.json`）：

| 连续失败次数 | 效果 |
|---|---|
| 1-4 | 任务正常失败：状态标记为 error，WS 铃铛通知 |
| ≥ 5（退化） | 退避窗口内跳过触发：距上次失败 `min(5000ms × 2^(n-5), 300000ms)` |
| ≥ 10 | 持久化 `enabled=False`；尽力而为的通知发往任务的 payload 频道 |

- **先记录再抛出：** 失败先被记录，然后异常原样重新抛出，状态 / 错误报告因此完好无损。
- **一次性 `at` 任务豁免**（它们不可能触发两次，所以单次失败不成其为循环）。
- 成功会彻底重置状态。手动 `enable_job` 会清除它；REST `reset-failures` 端点只在*熔断器自己*执行了停用时才重新启用，运维人员的主动停用因此得以保留。

### 进程级：`CrashLoopBreaker` + 启动门控

`runtime/process/crash_loop_breaker.py` 把启动日志持久化到 `src/data/boot_lifecycle.json`（键：`boots`，含 `{ts, clean, reason}` 条目，reason 上限 200 字符；`last_exit_clean` 一次性标记）：

| 参数 | 值 | 含义 |
|---|---|---|
| `TRIP_THRESHOLD` | 3 | 触发所需的不洁启动次数 |
| `WINDOW_S` | 300 | 5 分钟窗口内 |
| `RETENTION_S` | 3600 | 启动记录 1 小时后清除 |

启动序列（`server/__main__.py`），按顺序：

1. `was_last_exit_clean()` 在 `record_boot(clean=..., reason="startup")` 消费它**之前**读取一次性标记。
2. `atexit.register(mark_clean_exit)`：*优雅*关闭会把下一次启动标记为干净。这就是自愈机制；只要干净退出一次，旧的不洁记录就会淡出 5 分钟窗口。
3. 若已触发（5 分钟内 3 次以上不洁启动）：设置 `SHERRY_HTTP_ONLY=1`，记录 CRITICAL 日志，并以**纯 HTTP 模式**启动：
   - `init_agent_core()` 照常运行，聊天功能保持可用。
   - 跳过 curator 与 cron 后台初始化；`server/trigger/__init__` 跳过频道管理器与子 Agent 的 import，所以心跳服务和清扫器也永远不会启动。
   - HTTP/WS 路由与 cron REST API 保持在线。

手动重置：删除 `src/data/boot_lifecycle.json`，或者干脆干净退出一次，让窗口自然衰减。

### 分层矩阵：哪一层接住什么

| 层 | 机制 | 接住什么 |
|---|---|---|
| 中间件（图内，每回合） | `ToolGuardrails`、`IterationBudget`、`MaxTokensBoostMiddleware`、`OutputRepetitionGuard` / `RepetitionGuardWrapper`、`HeartbeatStaleness`、`SubagentCompletionDrain` | 工具病理、无界回合、截断的工具调用螺旋、文字死亡循环、卡死回合、丢失的完成注入 |
| 进程（后台服务） | `PeriodicBackoff`（心跳、清扫器）、cron 失败熔断器、announce 重试阶梯 + 幂等 | 服务重试风暴、失败的定时任务、重复的完成投递 |
| 启动（进程生命周期） | `CrashLoopBreaker`、`server/__main__` 门控、`trigger.__init__` 提前退出 | 崩溃重启循环 |
| 基础设施 / 运维 | cron REST 逃生口、HTTP-only 环境变量、状态文件删除 | 需要运维介入才能解开的熔断状态 |

## 🚦 完成门控：有界重试与已验证完成

循环也可能来自*过早完成*或*无界重试*。四道质量门控补上了这个缺口，挂在 TaskFlow 与子 Agent 生命周期上。判别器模型出错时在内部失败开放为 `done`，而 TaskFlow 步骤门上缺失 / `continue` / `drifted` 的判定按 `COMPLETION_JUDGE["on_judge_error"]`（默认 `block`）处理，因此真正的否定结果仍会阻塞进展。

### 步骤级：CompletionJudge + 有界重试

独立的步骤级 LLM 判官（`agent/tools/taskflow/step_judge.py`）已删除。CompletionJudge 现在是所有 subagent 的统一完成门：它先做确定性的 handoff 事实核实（`evidence_collector.py::verify_step_evidence`：声明文件 vs shadow git dirty_paths、数据来源声明 vs trajectory 工具调用、`failed_branches` vs trajectory 工具参数、`expected_evidence_chain` 覆盖、`allowed_paths` 边界，含 `project_root` 外部 terminal 写入的提示），再由温度 0 的辅助 LLM 返回语义结果（`done` / `continue`；prompt 禁止 `failed`，模型若返回则防御性回退为 `done`）。硬事实矛盾直接返回 `FAILED` + 反馈，**不调用 LLM**。它只对带判据的步骤启动（由 `taskflow(action="run_task")` 或 `taskflow(action="resume")` 设置），这些步骤读取 `run.completion.judge_verdict` / `judge_feedback`。

- `failed` 通过共享的 `_retry` 缝重新派发该步骤，并通过 `with_judge_feedback`（`## Previous Attempt Feedback`）注入判别器的反馈，直到步骤的 `retry_count` 达到 `COMPLETION_JUDGE["max_retries"]`（默认 2）；预算耗尽则把步骤标记为 `blocked`。
- 缺失 / `continue` / `drifted` 判定按 `COMPLETION_JUDGE["on_judge_error"]` 处理（默认 `block`；`pass` 是旧版 fail-open），以判别器的理由阻塞该步骤。
- 模型出错或响应无法解析时，在判别器内部失败开放为 `done`；CompletionJudge 不消费证据账本（由 Gate C 对账）。

`COMPLETION_JUDGE`：`enabled=True`、`goal_max_turns=5`、`fact_check=True`、`max_retries=2`、`max_result_chars=8000`、`on_judge_error="block"`。

### 子 Agent 级：完成判别器 + goal loop 预算

`agent/tools/subagent/spawn/completion_judge.py` 在 `complete_subagent_run` 最终定稿前审查子运行的最新回复，返回 `done` / `continue`。`continue` 判定把判别器的 `continuation_prompt` 作为子 Agent 的下一轮人类回合注入，运行在同一 checkpoint 线程上继续。

- `goal_max_turns`（含首轮）是安全网；续跑回合通过递减加成扩展 per-turn 预算，耗尽且没有 DONE 判定时以 `BUDGET_EXHAUSTED` 和 `error="goal_loop_budget_exhausted"`（或无加成可用时的 `goal_loop_budget_exhausted_no_boost`）终结。
- 它会在每次 spawn 时运行：完成判别器恒被调用，`sessions_spawn` 只暴露 `goal_max_turns`（默认 5）作为预算覆盖。单轮预算（`goal_max_turns=1`）时子 Agent 只运行一次。
- Fail-open：模型错误或响应无法解析时降级为 `done`，因此判别器绝不会把子 Agent 困在循环里。

### 管线级：证据账本与完成门

账本本身——共享的 SQLite 验证轨迹（`src/data/registry.db` (`evidence_events` table)，WAL；行不可变、惰性保留期清理），其陈旧性在读取时推导——已有独立页面：[证据账本](../long-running-tasks/gates/evidence-ledger/README.zh.md)。这里闭合循环的是读取它的那道门：

`taskflow_finish.py` 以三项检查、按顺序把守 DONE 转换：

| 门 | 检查 | 拒绝理由 |
|---|---|---|
| **A — DAG 完整性** | 每个步骤都是 `done` 或 `blocked` | `step(s) not done/blocked` |
| **B — 无阻塞步骤** | 没有步骤是 `blocked` | `step(s) are blocked` |
| **C — 流程证据** | 流程证据中没有 `FAIL`、也没有 `[stale]` 行 | `failing verification evidence` / `stale evidence` |

fork、回归重放与目标判定都是 fail-open：fork/模型出错或没有明确 PASS/FAIL 的判定都会放行，而不是阻塞完成。Phase 1 的证据**读取**是例外：collector 不可读会记录为 `evidence_unavailable` 并拒绝完成。可选的第四道 **evidence_reconciliation Phase 2** 运行有界只读轻 fork（继承调用方 system prompt 并追加验证要求，`EVIDENCE_RECONCILIATION["fork_max_turns"]` = 10）核对收集到的结果是否满足 flow 的 `description`；它接受 `{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` 或旧版 `GOAL_MET:` / `GOAL_NOT_MET:` 单行，仅当 flow 的步骤数达到 `EVIDENCE_RECONCILIATION["min_steps"]`（3）时才运行，更小的 flow 由子级判定负责。

### 管线级：完成 drain 程序化门控

`SubagentCompletionDrainMiddleware` 会把每个被 drain 的完成批次对照会话的验证证据检查：载体原样注入，当会话没有通过证据时，在它们之后追加一条强制验证消息。该门是 fail-open：证据查询不可用永远不会阻塞该回合。注入的行带 `metadata.origin`（这里是 `quality_gate`，别处还有 `subagent_completion` / `task_intent` / `todo_continuation`），该来源会被持久化，聊天据此把它们渲染成中立卡片，而不是"用户说过的话"。

### 计划级：SYSTEM verify todo

任何非空计划的末尾都会有一个 SYSTEM `[VERIFY]` todo——没有最小工作项数量要求，
单步计划同样要验证（`metadata.kind="verify"`、始终最后、priority high）。todolist
service 在每次变更（`replace`/`add`/`patch`/`remove`）后维护它：保持末尾；只有计划里
一个 work todo 都不剩时才移除它；`:subagent:`/`:swarm:` 会话永不插入。模型无法伪造——
工具 schema 没有 `metadata` 字段，store 只通过系统专用参数写该列，`replace` 抄入的
模板行会被精确剥离。证据写在模型可写的 `notes` 字段。

verify todo 的验收由调用方**自行完成**——不再为它 spawn 或等待任何 reviewer 子代理。完成门槛要求所有 work todo 都已终态、Phase 1 事实核对已把执行者 handoff 与 evidence ledger 逐条对账（核实到的矛盾会阻断完成），且 Intent Anchor（目标 / 必须 / 禁止）未发生漂移；直接 cancel 仅在整计划被取消时才允许。在只有 verify 的回合，`PlanContinuationEnforcer` 注入自验证指令，要求调用方逐项跑验收检查、在报告中给出 `intent_match` + `intent_deviations`，并带证据回退重开失败或偏离的 todo——不再有重派预算，也没有「无 reviewer」逃生指令。仍在飞行的 TaskFlow 子步骤会通过 `TODOLIST_INFRA["verify_settle_wait_s"]` 等待落定（不会阻断完成；未落定时注入告警）。失败的验收由调用方回退重开对应 todo；通过的保持 completed。cancelled verify 仍会阻止 skill 抽取（`_detect_todo_all_complete`）。

若该门槛处 `dirty_paths(...)` 报告存在改动，`_assert_transition_allowed`
还会用 Gate C 的只读工具面运行一次有界的 `fork_agent(mode="light")`，预算为
`TODOLIST_INFRA["verify_fork_max_turns"] = 30` 轮。异常或结论不明确时 fail-open；
显式 `VERIFY_FAIL` 只重开 `failed_todos` 指定的 todo，verify 保持 pending。没有改动
的计划仍沿用调用方提示词级自检。

## 📊 优先级矩阵

| 护栏 | 高度 | 状态所在 | 重置时机 |
|---|---|---|---|
| `ToolGuardrails` | 回合（工具调用） | `state_register_mem`（`tool_guardrail_state`） | 每回合（`before_agent`） |
| `IterationBudget` | 回合（模型调用计数） | `state_register_mem` | 普通回合（续跑保留累计） |
| `MaxTokensBoostMiddleware` | 模型调用（截断） | `request.model_settings` + `is_stream_turn` 标志 | 每回合；标志在 `_cleanup` 清除 |
| `OutputRepetitionGuard` | 回合 + 会话（文本） | 6 个会话键 | halt 标志按回合；哈希历史按会话（子 Agent 拆除时释放） |
| `RepetitionGuardWrapper` | 流式调用（文本） | in-flight + halt 键 | 每次模型调用 |
| `HeartbeatStaleness` | 回合（墙上时钟） | `heartbeat_*` 键 + 1 分钟定时器 | 每回合 |
| `SubagentCompletionDrain` | 回合（注入） | SteeringQueue 行（SQLite） | drain 时行标记为 CONSUMED |
| Announce 重试 + 幂等 | Run（投递） | 内存幂等集合 + run 记录 | 成功 / 重试上限 / 24 小时过期 |
| `PeriodicBackoff`（心跳 / 清扫器） | 服务（tick） | Python 对象 | 成功 / 进程重启 / `stop_sweeper` |
| Cron 失败熔断器 | 任务（触发） | 内存中 `CronJobFailureState` | 成功 / `reset-failures` / 手动 `enable_job` |
| `CrashLoopBreaker` | 进程（启动） | `src/data/boot_lifecycle.json` | 干净退出衰减 / 文件删除 |

在一个回合之内，各护栏彼此正交、并行生效：`OutputRepetitionGuard` / `RepetitionGuardWrapper` 看守*文本*，`ToolGuardrails` 看守*工具调用*，`IterationBudget` 看守*次数*，`HeartbeatStaleness` 看守*墙上时钟*。谁先触发谁结束回合，互不阻塞。如果它们全部漏网，后台熔断器约束*下一次*触发，启动熔断器约束*下一个*进程。

## 🛠️ 配置与使用

- **所有阈值都是代码默认值**（dataclass / 构造函数参数）；有意不为它们提供环境变量。值得注意的是，`config/schema.py` 的 `max_tool_iterations = 40` *并未*被中间件消费（预算是显式传入的：main 210 / executor 150 / 其他 worker 120），`HeartbeatConfig.interval_s = 1800` 与心跳服务默认值一致但服务是以默认参数构造的。
- `TOOL_CALL_TIMEOUT_MINUTES`（`sherry.jsonc` 中默认 5）目前**只存在于文档里**：没有任何代码消费它。实际生效的每工具边界是常量（web search 15s；terminal 与 python REPL 共用同一个 120s 默认值）。不要把它当作循环边界。
- Worker 以中间件形式获得 `OutputRepetitionGuard`；主 Agent 由 `RepetitionGuardWrapper` 包裹（中间件钩子看不到原始流式 chunk）。
- `MaxTokensBoostMiddleware` 是唯一带环境变量旋钮的护栏：`MAIN_LLM_OUTPUT_MAX_TOKEN`（默认 8192）在导入时读取作为提升基数；上限（32768）与重试次数（3）为代码常量。
- `ToolGuardrails` 旋钮：`warnings_enabled`（默认 True）、`hard_stop_enabled`（默认 False，BLOCK 仍是拦截）、`recovery_mode_enabled`（默认 True）、`recovery_max_violations`（默认 1）、`streak_warn_after`（3）、`streak_max_warnings_per_turn`（3）、`result_repetition_warn_after`（3）、`result_repetition_block_after`（6）；工具可用自己的 metadata 覆盖签名阈值（terminal 声明 5）。警告预算用尽后，该精确的重复工具 + 参数签名在本回合剩余时间内被 BLOCK；不同参数变体仍然允许。
- Announce 投递旋钮（子 Agent announce 配置）：`announce_retry_max=3` 配 5s / 10s / 20s 瞬态延迟，另有 `max_announce_retry_count=10` 和 24 小时 run 过期。

手动恢复速查表：

| 情形 | 动作 |
|---|---|
| Cron 任务被熔断器自动停用 | `POST /cron/reset-failures {"id": ...}`（只重新启用被熔断器停用的任务） |
| 查看某个 cron 任务的熔断状态 | `POST /cron/failure-state {"id": ...}`（未知任务 → 404，从未失败的任务 → 全零状态） |
| 心跳已暂停（5 次 tick 失败） | 重启进程；`trigger_now` 仍能触发一次性 tick |
| 清扫器已停止（退避耗尽） | 重启进程；新的清扫从全新退避开始 |
| 启动门控已触发（HTTP-only） | 干净退出一次，或删除 `src/data/boot_lifecycle.json` |

## 🧪 测试

| 测试套件 | 覆盖内容 |
|---|---|
| `tests/agent/middlewares/test_tool_guardrails.py` | 病理检测、升级阶梯、恢复模式 |
| `tests/runtime/test_periodic_backoff.py` | 间隔数学、耗尽、成功重置 |
| `tests/runtime/test_crash_loop_breaker.py` | 触发窗口 / 保留期、干净标记、损坏状态 |
| `tests/skills/builtin/core/cron/test_cron_failure_breaker.py` | 退化 → 停用、重置语义 |
| `tests/skills/builtin/core/heartbeat/test_heartbeat_backoff.py` | 服务退避接线、耗尽暂停 |
| `tests/agent/tools/subagent/test_sweeper_backoff.py` | 清扫器退避接线、循环停止 |
| `tests/agent/tools/subagent/registry/test_sweeper_wiring.py` | 清扫器启动接线 |
| `tests/server/test_crash_gating.py` | 启动门控、HTTP-only 模式 |
| `tests/server/test_cron_api.py` | Cron REST，含 failure-state / reset-failures |
| `tests/agent/middlewares/test_token_limit_continuation.py` | 截断检测、文本续写循环、boost 重呼（含 callbacks 剥离） |
| `tests/agent/tools/subagent/test_max_tokens_boost_wiring.py` | 子代理 middleware 接线、非流式默认 |

## ⚠️ 诚实与局限

- **回合护栏按设计就是回合作用域**：新回合从全新的护栏状态开始。跨回合重复检测是 `OutputRepetitionGuard` 的领域（会话作用域历史），不是工具护栏的。
- **内存中的熔断状态活不过重启**：护栏 / 重复 / 迭代状态本来就是回合或会话作用域；cron 失败计数器在进程重启时丢失（但持久化的 `enabled` 标志不会）；心跳 / 清扫器退避存在于 Python 对象中。因此重启永远是一次重置，有时是一次过于慷慨的重置。
- **耗尽后服务停止，直到重启**：暂停的心跳或停止的清扫器没有运行时重新武装的 API（"manual recovery required" 是字面意思）。进程本身继续提供服务。
- **崩溃门控基于窗口**：间隔超过 5 分钟的崩溃循环永远不会触发它，任何删掉状态文件的守护进程都会把它重置。该文件既是熔断器的记忆，也是手动逃生口。
- **`hard_stop_enabled` 默认为 False**：严格模式下，只有同工具失败和被转换成 hard-stop 的 BLOCK 能到达 HALT；其他病理停在 BLOCK（受恢复模式约束）。
- **内容归一化是双刃剑**：去空白 / 去标点让哈希对格式噪声免疫，但每次*换一种说法*重复循环的模型能躲开基于哈希的检测。内部片段 / 连跑检测器部分覆盖了这一点；完全改写的循环不在范围内。
- **恢复模式给了模型失败的空间**：顽固的病理在 HALT 之前要付出一次受管重试的代价。想要立即竖墙的运维应设 `recovery_mode_enabled=False`。
- **`TOOL_CALL_TIMEOUT_MINUTES` 有声明但无人读取**：它存在于 `sherry.jsonc`（根 README 也有描述），但今天没有任何代码消费它；上文列出的每工具常量才是真正的边界。
- **HTTP-only 模式是收缩后的足迹，不是封锁**：聊天、HTTP/WS 路由和 cron REST 按设计保持在线；目标是打断*崩溃循环*，不是把进程与世隔绝。
