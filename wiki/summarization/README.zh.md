# 🗜️ 上下文压缩：Summarization 中间件

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> Agent 如何让长对话保持在模型的上下文窗口之内：五个触发点覆盖整个生命周期（回合开始前、每次模型调用前、每次模型响应后、以及 provider 溢出报错时），一个纯函数式的四路路由选择最省钱的修复手段（先截断超大工具输出和超大的工具调用参数，实在不行才让 AI 压缩历史），防抖护栏保证压缩永远不会失控打转。

事实来源：`agent/middlewares/summarization/core.py`、`agent/middlewares/summarization/compression.py`、`agent/middlewares/summarization/overflow.py`、`agent/middlewares/summarization/summary_generation.py`、`agent/middlewares/summarization/thrash.py`、`agent/middlewares/summarization/state_aliases.py`、`agent/middlewares/summarization/plan_context.py`、`pub/func/message/overflow_router.py`、`pub/func/message/tool_result_ttl.py`、`pub/func/message/llm_error_classifier.py`、`pub/func/estimate_tokens.py`、`pub/func/message/tool_output_prune.py`、`pub/func/message/target_truncation.py`、`pub/func/message/tool_args_truncate.py`、`pub/func/message/turn_utils.py`、`config/features/agent_side/summarization.py`, `agent/middlewares/summarization/microcompact.py`, `agent/tools/compact_now.py`, `models/LLMs/provider_max_output.py`，外加两处注册点 `agent/core.py` 和 `agent/tools/subagent/spawn/core.py`。本文档中的每一处行号与常量都已对照这些代码逐一核实。

## 目录

- [概览](#-概览)
- [触发：生命周期与溢出路由](triggers/README.zh.md)
  - [🧭 生命周期：五个触发点（T1–T5）](triggers/README.zh.md#-生命周期五个触发点t1t5)
  - [🚦 四路溢出路由决策](triggers/README.zh.md#-四路溢出路由决策)
- [Token 估算（无分词器）](#-token-估算无分词器)
- [输出上限、Microcompact 与用户主动压缩](#-输出上限microcompact-与用户主动压缩)
- [压缩内部机制](internals/README.zh.md)
  - [✂️ 截断轨道：预算截断与 TTL 模块](internals/README.zh.md#-截断轨道预算截断与-ttl-模块)
  - [🔁 压缩轨道：`_apply_compression` 内部](internals/README.zh.md#-压缩轨道_apply_compression-内部)
  - [🖼️ 压缩期媒体卸载（内联媒体 → 引用）](internals/README.zh.md#-压缩期媒体卸载内联媒体--引用)
  - [📝 LLM 摘要：提示词、链式与回退](internals/README.zh.md#-llm-摘要提示词链式与回退)
  - [🧱 静态回退（无 LLM 摘要）](internals/README.zh.md#-静态回退无-llm-摘要)
  - [📦 输出：摘要消息对](internals/README.zh.md#-输出摘要消息对)
  - [🛡️ 防抖护栏矩阵与退化恢复](internals/README.zh.md#-防抖护栏矩阵与退化恢复)
  - [🔄 系统提示词刷新](internals/README.zh.md#-系统提示词刷新)
  - [📌 注册点](internals/README.zh.md#-注册点)
- [配置参考](#-配置参考)
- [测试](#-测试)
- [⚠️ 诚实与局限](#%EF%B8%8F-诚实与局限)

## 🎯 概览

触发阈值由 `resolve_compression_threshold` 计算：设置了 `MAIN_LLM_MAX_OUTPUT_TOKEN` 时使用 `window - max_output_tokens`，否则回退到 `COMPRESSION_TRIGGER_RATIO=0.80`。

`Summarization`（`agent/middlewares/summarization/core.py`，类定义在 `core.py:234`）是一个**从零实现**的 `AgentMiddleware` —— 它**并不**继承 LangChain 内置的 `SummarizationMiddleware`。它只挂载 agent 生命周期的两个位置：

- `before_agent` / `abefore_agent`（`core.py:399` / `core.py:403`）—— **T1 预检**
- `wrap_model_call` / `awrap_model_call`（`core.py:413` / `core.py:495`）—— **T2 派发、T3 响应后复检、T4/T5 错误恢复环**

在中间件链中它紧挨 `LLMRetryMiddleware` 内侧；只有 `InvalidToolCallRepairMiddleware` 在它内侧——后者最贴近 LLM。压缩发生后，历史始终呈现如下形态：

```
HumanMessage("What did we do so far?")
AIMessage(<summary>, lc_source="summarization")
<recent turns preserved verbatim>
```

因为替换物是一个 Human/AI 消息对，模型永远不会看到两条连续的同角色消息，也就不需要配对修复。

共有两处注册：

| 注册点 | 触发条件 | LLM | `need_update_system_prompt` |
| :--- | :------ | :-- | :-------------------------- |
| 主 agent（`agent/core.py`） | `("tokens", resolve_compression_threshold(window, max_output, fallback_ratio=COMPRESSION_TRIGGER_RATIO)[0])` | `compression_llm`（`COMPRESSION_LLM_*`，未配置时回退辅助模型） | `True` |
| Worker/子 agent（`agent/tools/subagent/spawn/core.py`） | `("messages", 40)` **或** `("tokens", resolve_compression_threshold(window, max_output, fallback_ratio=COMPRESSION_TRIGGER_RATIO)[0])` | `auxiliary_llm` | `False`（默认） |

两者都传入 `main_llm_context_window=main_llm_max_tokens`（来自 `MAIN_LLM_MAX_TOKEN`）。

### 摘要输入过滤

摘要器不会看到 reminder 层的过期快照。`_filter_summary_messages` 会丢弃
(a) 上一份摘要对（`lc_source="summarization"`），以及 (b) source 声明了
`compress_exclude` 的目录 reminder（默认：plan mode、todo、TaskFlow、boulder、
project instructions、目录通知）。这些内容只是注入当轮的
快照，下一轮会从 live state 重新派生，留在摘要里纯属噪音；`continuity_context`
声明 `compress_exclude=False` 并保留。标签出现之前注入的旧 reminder 没有该键，
继续走旧行为。

序列化器只有在 `pub.func.message.classify.is_user_message` 为真时才把
HumanMessage 标为 `[User]`——这是对 `metadata.origin == "user"` 的正向、
fail-closed 检查。保留下来的 `compress_exclude=False` reminder 标为
`[Continuity]`；其他所有注入 HumanMessage（workspace notice、continuation
指令、子代理完成通知、task-intent steering、cron 结果）标为 `[System notice]`。
静态 fallback 和 `_latest_human_eviction_ref` 使用同一个检查，所以注入载体
永远不会成为摘要的 Goal 或最新用户请求。

工具结果按上限保留摘录：主 agent 会话最多保留 2000 字符（1800 字符 + 截断标记）；`:subagent:` / `:swarm:` 会话只保留单行 80 字符摘要，因为步骤进度已镜像在其独立 todo 列表中。`_create_summary()` 与 `_acreate_summary()` 会把 `session_id` 传入 `_serialize_for_summary`；handoff 字段以及 `SummaryDoc.success_steps` / `failed_branches` 不变，因为 todo 列表不覆盖这些信息。

## 🪙 Token 估算（无分词器）

`pub/func/estimate_tokens.py`（230 行）刻意不依赖分词器、完全确定，并提供三层降级：

- **T1——API 上报用量：** 当最后一条 `AIMessage` 带 `usage_metadata`（或调用方显式传入 `reported_tokens`）时，`estimate_messages_tokens` 原样返回该值——provider 的真实计数会短路全部本地估算；
- **T2——CJK 感知启发式：** `estimate_text_tokens` 把文本拆成 CJK 字符（`// CHARS_PER_TOKEN_CJK = 2`）与其余字符（`// CHARS_PER_TOKEN = 4`），复用 `pub.func.cjk.count_cjk` 做检测；
- **T3——遗留 `len // 4`：** 不是独立代码路径——当 `count_cjk(text) == 0` 时它就是 T2 的退化情形，因此纯 ASCII 估算与旧数字完全一致。

```python
tokens = (cjk chars // CHARS_PER_TOKEN_CJK)   # CHARS_PER_TOKEN_CJK = 2
       + (other chars // CHARS_PER_TOKEN)     # CHARS_PER_TOKEN = 4
# 消息级：str content → 文本估算
#        + Σ tool_call name/args 字符 + tool_call_id 字符
# 列表 content → 逐块：文本块按文本，媒体块按固定分型成本，
#   未知块按保守的未知成本
```

content 为**列表**时逐块计数，绝不再 JSON 序列化整份列表：文本块按文本估算，媒体块（`image_url` / `audio_url` / `video_url` / `audio_bytes` / `video_bytes`，或任何携带 `data:` 载荷的块）取 `TOKEN_ESTIMATION` 的固定成本 —— `tokens_per_image_block = 85`、`tokens_per_audio_block = 256`、`tokens_per_video_block = 1024` —— 未知块取 `tokens_per_unknown_block = 85`。被移除的 JSON 路径会把 5 MB base64 算成约 125 万 token，单张图片就会触发压缩；这些固定值是在没有模型时无法推导真实 token 数的媒体的保守替代。`str` content 与 `None` 不变，纯文本列表估算等同于拼接后的文本。

`pub/func/message/estimate_msg_tokens.py` 现为同一组 helper 的向后兼容 re-export。它快、跨运行稳定（相同输入 → 相同数字 → 测试可复现），并且有意做成保守近似。触发/预算路径上的任何环节都不依赖模型分词器。

## 🧢 输出上限、Microcompact 与用户主动压缩

### 每 provider 输出上限
`MAIN_LLM_MAX_OUTPUT_TOKEN` / `AUXILIARY_LLM_MAX_OUTPUT_TOKEN`（`.models`）把单次请求的输出上限与上下文窗口分开。留空 = 不传字段（provider 默认值）；配置值必须 >= 8192（8K），并在 boot、`built_agent()`、子代理 spawn、模型构建与 `PUT /models-config` 保存时校验。`models/LLMs/provider_max_output.py` 把 provider 映射到 `init_chat_model` 接受的字段：OpenAI 兼容 / Azure / Anthropic 用 `max_tokens`；OpenAI o 系/gpt-5 用 `max_completion_tokens`；Google/Vertex 与 Responses 家族用 `max_output_tokens`。未知 gateway 不传字段。thinking 预算基数在配置后使用该上限。

### 有效上下文窗口
`_effective_context_window()` = `ctx - min(max_output, ctx)`。保留预算（`_calculate_preserve_budget`）与 overflow 预算（`_usable_budget`）都使用它，因此显式 output 上限不会被过度占用。未配置时 reserve 为 `0`，旧公式逐字节不变。

### Microcompact
`microcompact.py` 在 `_run_non_llm_strategies` 末尾运行。两个互斥触发（对齐 ZCode）：**time_based** —— 会话距上次 assistant 完成已空闲超过 `MICROCOMPACT_IDLE_THRESHOLD_MINUTES (60)`，该时间戳按 session 存在 `state_register`（`SUMMARIZATION_LAST_ASSISTANT_COMPLETED_AT`，每次模型调用成功后写入；设为 `0` 关闭此分支）；或 **token_pressure** —— token >= `min(auto_threshold * 0.9, auto_threshold - 2000)`。两者同时满足时时间触发优先。两者共用同一清除函数：把 metadata 声明 `compactable` 的旧工具结果替换为 `[Old tool result content cleared]`，保留最近 5 条消息，跳过媒体/已清理结果，节省不足 256 token 则放弃本次。无 LLM 调用，并保留 `ToolMessage` 配对字段。

T2 中新增了第二个独立入口。此前 `microcompact.py` 的 `time_based` 清理只能在完整的 token 压力压缩管道内运行，因此在会话已空闲、token 却未超阈值时，它实际上是死代码。新的 `_idle_microcompact` / `_aidle_microcompact` 挂在两条 T2 路径上：`_before_call_dispatch` / `_abefore_call_dispatch` 的末尾（在 token 压力 4-route 判断与 legacy trigger 判断都返回之后，因此超阈值回合走完整压缩、不会叠加 idle 清理），以及 `_CALL_GATED` 分支（anti-thrash 冷却或每回合上限抑制主动压缩时）。由于 idle 清理是纯本地操作、不调 LLM、也不做 anti-thrash 记账，gated 路径仍会执行；`_CALL_SKIP` 路径不执行，因为那是用户主动跳过压缩。

该 helper 通过 `resolve_time_based_trigger(last_assistant_completed_at=<per-session stamp>)` 判定 idle，并以 `tools_by_name=self._tools_by_name(request)`、`auto_compact_threshold=self._calculate_preserve_budget(session_id) * 2` 与 `last_assistant_completed_at=<per-session stamp>` 调用 `maybe_local_microcompact`。它只把旧的可压缩工具结果替换为 marker —— 不调 LLM、不加摘要边界 —— 并在 `saved <= 0` 时返回原 request。必须传 `tools_by_name`：否则 `_is_compactable` 会跳过所有结果、`saved` 恒为 0（no-op）；成功时返回 `request.override(messages=updated)`。system prompt 与最近 5 条消息保持逐字节不变，因此前缀缓存除那部分变成 marker 的旧结果外依然有效。`MICROCOMPACT_IDLE_THRESHOLD_MINUTES` 仍为 `60`（设为 `0` 可禁用此分支），`_LAST_ASSISTANT_COMPLETED_KEY` 由 `overflow.py` 在每次模型调用成功后用 `time.time()` 写入。

### 用户主动压缩
主代理工具 `compact_now` 写入 `SUMMARIZATION_COMPACT_REQUESTED`；下一次模型调用的 T2 分发以 trigger `USER` 执行一次压缩，绕过 anti-thrash，并记录 `{trigger: user_requested, phase: standalone_turn}`。它是工具（用户要求时由模型调用），不是客户端 `/compact` 命令。

### ModelDownshift
session 模型 profile 可以声明 `context_window`（客户端 descriptor 中的十进制字符串，由后端 sanitizer 校验）。`_session_context_window(session_id)` 把该窗口用于保留预算与 overflow 预算，因此切到更小模型后会在下一次 pre-request 检查时压缩；compact 事件标记 `reason=model_downshift`。未声明时保持 env 窗口。

### Phase 与 reason 可观测性
每条 compact 路径都会发出一条 trajectory `compact` 事件，携带 `phase`（`standalone_turn` / `pre_request` / `post_response` / `reactive` / `mid_turn`）、`reason`（`context_limit` / `provider_overflow` / `user_requested` / `model_downshift`）与保持不变的 `trigger`（`T1`–`T5` / `USER`），外加 `messages_before`、`messages_after` 与 `route`。T1/T2/T3/用户主动压缩共用 `_finish_compact`；T4/T5 forced-recovery 由 `_finish_forced_recovery` 记录，标签从真实 trigger 推导，不会漂移。

## ⚙️ 配置参考

所有阈值集中在 `config/features/agent_side/summarization.py`（SUMMARIZATION TypedDict）。标 ◆ 的常量被存活代码路径消费；标 ○ 的常量虽有定义或导入、但**没有**被任何存活路径消费（见"诚实与局限"）。

| 常量 | 值 | 消费位置 |
| :------- | :---- | :------------- |
| `COMPRESSION_TRIGGER_RATIO` ◆ | `0.80` | `decide_route` 的硬溢出档；T3 压力闸门；构造两处触发子句 |
| `PREEMPTIVE_TRUNCATE_RATIO` ◆ | `0.70` | `decide_route` 的软溢出档 |
| `COMPRESSION_RESERVE_TOKENS` ◆ | `16_000` | `_usable_budget`（overflow.py:168）：窗口 − 保留量 |
| `TRUNCATE_BUDGET_RATIO` ◆ | `0.60` | 截断轨道预算 = usable × 0.60（overflow.py:219） |
| `MIN_TOOL_RESULT_TOKENS_TO_TRUNCATE` ◆ | `200` | `find_truncatable_tool_results` 的候选门槛 |
| `TRUNCATABLE_RECENT_SKIP` ◆ | `6` | 最新若干条永不可截断（配对安全边距） |
| `MAX_OVERFLOW_RETRIES` ◆ | `3` | T4/T5 强制恢复上限（单一共用计数器） |
| `OVERFLOW_CLIP_ENABLED` ◆ | `True` | P1-2 无 LLM 尾部裁剪总开关 |
| `OVERFLOW_CLIP_MAX_REMOVE` ◆ | `10` | 单次裁剪最多 stub 的尾部消息数 |
| `OVERFLOW_CLIP_MIN_KEEP` ◆ | `5` | 转录下限：≤ 该条数 → 不裁剪 |
| `MAX_COMPRESS_ATTEMPTS_PER_TURN` ◆ | `3` | 每回合主动压缩上限 |
| `COMPACTION_COOLDOWN_ROUNDS` ◆ | `3` | 每次实际 compact 后武装的冷却期 |
| `MIN_PRESERVE_TOKENS` ◆ | `2_000` | 保留预算下限；无窗口时的预算 |
| `MAX_PRESERVE_TOKENS` ◆ | `15_000` | 保留预算上限 |
| `PRESERVE_RATIO` ◆ | `0.25` | 保留预算 = 窗口的 25% |
| `PRUNE_PROTECT_TOKENS` ◆ | `40_000` | 修剪：保留最新工具输出 token 数 |
| `PRUNE_MIN_REDUCTION_TOKENS` ◆ | `5_000` | 修剪：应用的最小收益 |
| `TARGET_TRUNCATE_RATIO` ◆ | `0.5` | 定向截断：向当前 token 的 50% 收缩 |
| `MIN_OUTPUT_CHARS_TO_TRUNCATE` ◆ | `500` | 定向截断：资格线 |
| `MAX_TOOL_OUTPUT_TOKENS` ◆ | `500` | 定向截断：单输出上限 |
| `MIN_ARGS_CHARS_TO_TRUNCATE` ◆ | `500` | 工具参数截断：资格线（JSON 序列化后的参数长度） |
| `MAX_TOOL_ARGS_CHARS` ◆ | `2_000` | 工具参数截断：单参数上限 |
| `AGGRESSIVE_TRUNCATE_TOKENS` ◆ | `250` | 激进兜底切割长度（工具输出与工具调用参数） |
| `SUMMARY_TOTAL_MAX_TOKENS` ◆ | `4_000` | 摘要消息字符上限 |
| `CONTENT_HEAD_RATIO` / `CONTENT_TAIL_RATIO` ◆ | `0.3` / `0.3` | 所有头/尾保留（摘要与 TTL 截断） |
| `DEGRADATION_NO_TEXT_THRESHOLD` ◆ | `3` | 触发强制恢复前的空回复数 |
| `MAX_RECOVERY_ATTEMPTS` ◆ | `2` | 退化恢复预算 |
| `MAX_TOTAL_COMPRESSION_ATTEMPTS` ◆ | `5` | 控制器：会话尝试上限 |
| `INEFFECTIVE_THRESHOLD` ◆ | `2` | 控制器：连续无效 → 跳过 LLM |
| `MIN_EFFECTIVENESS_PCT` ◆ | `0.05` | 控制器：token 缩减有效性 |
| `PROTECTED_TOOLS` ◆ | `{"memory", "skill_view", "skill_list"}` | 豁免于一切收缩策略 |
| `MICROCOMPACT_ENABLED` ◆ | `True` | microcompact 总开关 |
| `MICROCOMPACT_KEEP_RECENT_TOOL_RESULTS` ◆ | `5` | 最近 N 条消息永不压缩 |
| `MICROCOMPACT_IDLE_THRESHOLD_MINUTES` ◆ | `60` | 空闲触发阈值 |
| `MICROCOMPACT_MIN_TOKEN_SAVINGS` ◆ | `256` | 低于此节省量则放弃本次 |
| `MICROCOMPACT_THRESHOLD_RATIO` ◆ | `0.9` | 相对 auto threshold 的 token 压力带 |
| `MICROCOMPACT_BUFFER_TOKENS` ◆ | `2_000` | 压力带预留的余量 |
| `MICROCOMPACT_COMPACTABLE_TOOLS` ◆ | 9 个工具名 | 只有这些结果会被压缩 |
| `LAST_TURN_RATIO_THRESHOLD` ◆ | `0.5` | 最后一回合压缩闸门 |
| `COMPLETED_MAX_ITEMS` / `KEY_DECISIONS_MAX_ITEMS` / `CRITICAL_CONTEXT_MAX_ITEMS` ◆ | `5` / `5` / `3` | FIFO 段落上限 |
| `ACTIVE_PLAN_NOTES_MAX_ITEMS` / `EVICTED_REFS_MAX_ITEMS` ◆ | `20` / `20` | 文档数组上限（计划注意事项 / 驱逐指针） |
| `FILE_OPS_LIST_MAX_CHARS` ◆ | `900` | 文件操作棘轮列表上限 |
| `CHARS_PER_TOKEN` / `CHARS_PER_TOKEN_CJK`（估算器） | `4` / `2` | 确定性 token 估算除数（非 CJK / CJK）；定义于 `config/features/agent_side/token_estimation.py` |
| `TOKENS_PER_IMAGE_BLOCK` / `TOKENS_PER_AUDIO_BLOCK` / `TOKENS_PER_VIDEO_BLOCK` / `TOKENS_PER_UNKNOWN_BLOCK`（估算器） | `85` / `256` / `1024` / `85` | 多模态 content 列表的逐块固定成本 —— base64 绝不计入文本；定义于 `config/features/agent_side/token_estimation.py` |
| `PRUNE_TTL_SECONDS` | `300` | TTL 过期地平线 —— 仅 TTL 三件套消费（如今仅测试） |
| `TTL_REGISTRY_MAX_ENTRIES` | `512` | TTL 首见注册表上限（如今仅测试） |
| `SUMMARY_TRIM_TOKENS` ○ | `12_000` | 在配置中定义、从未读取 |
| `AUTO_CONTINUE_PROMPT` ○ | — | 在配置中定义、从未读取 |
| `DEGRADATION_MONITOR_COUNT` ○ | `5` | 有定义、未被导入 |
| `FILE_OPS_SECTION_MAX_CHARS` ○ | `2_000` | 有定义、未被导入（实际使用的是 900 字符的列表上限） |

## 🧪 测试

| 套件 | 用例 | 覆盖 |
| :---- | :---- | :----- |
| `tests/pub/func/message/test_overflow_router.py` | 29 | `compute_pressure` / `find_truncatable_tool_results` / `decide_route` 各档位、候选规则、稳定路由字符串 |
| `tests/pub/func/message/test_tool_result_ttl.py` | 28 | 原地截断、配对不变量、非空占位符、注册表上限、预算截断 |
| `tests/pub/func/message/test_llm_error_classifier.py` | 75 | 413 状态码、文本提示、7 个 substring + 25 个 provider 溢出模式、NON_OVERFLOW 排除、Cerebras 无 body、cause 链深度、只读保证 |
| `tests/models/test_provider_max_output.py` | 15 | provider 字段映射、Responses 下限、8K 业务下限、未知 gateway 跳过 |
| `tests/agent/middlewares/test_preserve_budget_with_output_reserve.py` | 5 | 有效窗口、保留/可用预算、压力带、reserve 截断 |
| `tests/agent/middlewares/test_microcompact.py` | 7 | token/空闲触发、保留最近、媒体/已清理跳过、最小节省、总开关 |
| `tests/agent/middlewares/test_microcompact_time_trigger.py` | 12 | 空闲触发优先级、可注入时钟、幂等共用清除、按 session 时间戳、无模块状态 |
| `tests/agent/middlewares/test_idle_microcompact_entry.py` | 12 | T2 空闲入口、gated 路径、无 LLM、前缀缓存、防叠加 |
| `tests/agent/tools/test_compact_now.py` | 4 | 排队标志、无会话拒绝、T2 USER 分发 |
| `tests/agent/middlewares/test_phase.py` | 9 | T1-T5/USER 推导正确的 phase+reason；未知 trigger 回落 |
| `tests/agent/middlewares/test_trajectory_phase.py` | 6 | `_finish_compact`（T1/T2/T3/USER）与 `_finish_forced_recovery`（T4/T5）事件保留旧字段并追加 phase/reason |
| `tests/agent/middlewares/test_model_downshift.py` | 4 | session `context_window` 驱动预算；compact 事件 reason=model_downshift；无 override 保持 context_limit |
| `tests/pub/func/message/test_pub_func_message_tools.py` | 26 | 修剪 / 定向截断 / 回合工具，外加工具参数截断：头+尾格式、小参数跳过、释放量钳制、受保护工具、跳过最近消息、配对与无变异 |
| `tests/pub/func/message/test_read_file_slice.py` | 12 | read_file 可找回切片：原路径 + 1-based 续读 offset 通知、不跳行、页码绝对定位、通用标记逐字节一致、受保护 / 未超预算 / 回退路径 |
| `tests/config/test_num_contract.py` | 46 | 常量契约（看门狗 `CONTRACT_NAMES` 覆盖全部文档化旋钮） |
| `tests/pub/func/message/test_overflow_clip.py` | 21 | P1-2 纯裁剪：尾部批次检测、max_remove/min_keep/enabled 闸门、token 目标、标记保留（P0-2 指针、P2-4 通知）、no-op 幂等、配对不变量 |
| `tests/agent/middlewares/test_summarization_overflow_clip.py` | 9 | P1-2 中间件集成：T1/T2 不调 LLM 裁剪、裁剪不足降级、总开关、T4/T5 先裁后重试与裁→压缩降级、同步/异步奇偶、sanitizer 不移位 |
| `tests/agent/middlewares/test_compression_comprehensive.py` | 54 | 12 个类：T2 软溢出、T2 冷却期、T2 负面/无操作、同步/异步奇偶、T1 预检、路由决策、T3 触发/三形态/负面双跑、T4/T5 恢复、完整防抖矩阵、全分支奇偶、链式摘要过滤 |
| `tests/agent/middlewares/test_compression_media_offload.py` | 12 | 压缩期内联媒体卸载：写盘 + 指针、内容 hash 去重、解码/写盘失败占位、保留窗口媒体不动、同步/异步两路径、`evicted_refs` 收集 |
| `tests/agent/middlewares/test_license_invalidation.py` | 11 | 读许可证失效：被摘要丢掉的 `read_file` 失去许可证（之后的 `write_file` 被拒）、保留尾部的读取保住许可证、最近一次读取规则、部分重叠、`patch_file` / append 不受影响、重读重新发证、同步/异步两路径、fail-open |
| `tests/pub/func/test_estimate_tokens_media.py` | 22 | 逐块多模态估算：固定分型成本、5 MB base64 回归、未知块藏媒体、`str` / `None` / 空列表 / 纯文本边界 |
| `tests/agent/middlewares/test_summary_message_filtering.py` | 6 | 链式摘要过滤：旧消息对从序列化对话中移除、普通/空/多对输入、无标记的旧会话 human 保留、async `_acreate_summary` 镜像 |
| `tests/agent/middlewares/test_summary_doc.py` + `test_summary_doc_middleware.py` | 50 | 结构化摘要：schema 兼容/强制转换、渲染往返 + 字节稳定 + 节顺序、代码层 cap + 注记、latest request 逐字、json_mode/json_repair/free-form 三档、prior-doc JSON 链式、旧 MD 过渡、驱逐指针收集与延续 |
| `tests/agent/middlewares/test_summary_active_plan.py` | 20 | Part 1：计划活跃判定（state/todo 来源、全完成门、fail-open）、首摘/更新两条提示词路径注入、跨链式压缩的注意事项继承/追加/cap/清空、latest request 逐字 + 驱逐指针、多消息连发 |
| `tests/agent/middlewares/test_compression_e2e_static.py` | 18 | 6 个端到端场景 + 3 个溢出计数器回归测试 × 2 种注册顺序、静态回退压缩、零网络 |
| `tests/agent/middlewares/test_summarization_trigger.py` | 3 | 注册契约（测试固定窗口）：`MAIN_LLM_MAX_TOKEN = 65 536` → 触发阈值 `52 428`；低 token 直通 |
| `tests/agent/middlewares/test_summary_prefix_semantics.py` | 15 | 防幽灵不变量：reference-only 前缀、最新用户消息优先、话题重叠、反向信号、非指令性标题、静态回退、turns-as-DATA、时间锚定、逐字用户消息锚点 + 跨压缩延续 |
| `tests/agent/middlewares/test_summarization_comprehensive.py` | 143 | 遗留深度套件：切点/预算、FIFO 上限、回退、修剪/定向截断、退化 |
| `tests/agent/middlewares/test_e2e_summarization.py` | 7 | 全图封闭式 e2e：真实 `create_agent` 链（主模型为捕获桩、辅助模型为失败桩）驱动静态回退摘要路径；零网络，窗口 32 000（按比例缩小），缺少 MAIN_LLM 配置时跳过 |
| `tests/agent/middlewares/message_persistence/` | 31 | 边界 + 工具返回增量落库：每条消息恰好一次、跨边界不重复、重启重放靠持久水位不增行、同步 + 异步钩子、缺 session_id 跳过、HITL 拒绝配对重挂、过滤语义；另有 T1/T2/T3 压缩路径零写库证明，以及摘要对（两条）零写库证明 |
| `tests/agent/middlewares/test_compression_background_reviews.py` | 2 | 压缩时后台评审派发：memory review + skill review 从 compact 路径触发；无切点压缩不派发 |
| `tests/context_engine/store/test_persisted_message_ids.py` | 3 | 持久水位存储：幂等标记、会话隔离、会话删除时清理、空输入无操作 |
| `tests/context_engine/store/test_interrupt_marker_approach.py` | 11 | 标记语义：摘要消息对在后续压缩中存活；FACT C 固定装置（窗口 26 000 → usable 10 000，截断线 7 000） |

全量进程隔离套件（`uv run python tests/run_tests_split.py`）在 CI 中通过；各分组的具体总数由 runner 输出。

## ⚠️ 诚实与局限

- **ModelDownshift 在下一次 pre-request 检查时执行，而不是切换时的 hook。** 模型 override（含其 context window）在 turn 边界生效；随后的 T1/T2 看到更小窗口并在需要时压缩。
- **Microcompact 可能抢先于 LLM 摘要。** 当仅清理旧工具结果就把历史降到保留预算以下时，compact 路径会被跳过；此时不会触发 memory-review 评审（没有消息被丢弃）。
- **`compact_now` 是工具，不是客户端命令。** 用户要求时由模型调用；输入框没有 `/compact` 命令。
- **尾部保留由预算决定，不是消息条数。** 保留预算为 `PRESERVE_RATIO` × 窗口、夹在 [2 000, 15 000]，再加上路由的 `TRUNCATABLE_RECENT_SKIP` 边距；构造函数不接受 `keep` 参数。
- **惰性配置键。** `SUMMARY_TRIM_TOKENS`、`AUTO_CONTINUE_PROMPT`、`DEGRADATION_MONITOR_COUNT` 与 `FILE_OPS_SECTION_MAX_CHARS` 在 `SUMMARIZATION` TypedDict 中定义但无人消费，也没有被 `summarization/core.py` 导入。真正生效的截断键是 token 计的 `MAX_TOOL_OUTPUT_TOKENS`、`AGGRESSIVE_TRUNCATE_TOKENS`、`SUMMARY_TOTAL_MAX_TOKENS`；字符计的旧键只用于兼容/测试。
- **TTL 注册表没有接入生产。** `record_first_seen` / `select_expired` / `truncate_expired`（以及 `PRUNE_TTL_SECONDS`、`TTL_REGISTRY_MAX_ENTRIES`）只有测试在用；中间件只使用 `truncate_to_budget`。对 `agent/` 的 grep 找不到 TTL 三件套的任何生产调用点。注册表同样是易失的（内存态、以 `tool_call_id` 为键、重启即失）。
- **保留但失效的代码。** `_preemptive_check`（overflow.py:148）与 `_preemptive_truncate`（compression.py:420）仅供参照：没有任何生产调用点会走到它们实现的二档抢先机制。
- **估算器是三层、不依赖分词器的启发式，而不是分词器。** 有 API 上报用量时 T1 直接返回；T2 是 CJK 感知启发式（CJK 字符按 `CHARS_PER_TOKEN_CJK = 2`、其余按 `CHARS_PER_TOKEN = 4`）；T3 是遗留的 `len // 4`，即 T2 的纯 ASCII 退化情形。它刻意保持确定性（测试可复现、预算稳定）；`CHARS_PER_TOKEN_CJK = 2` 对应中文平均更接近 1–2 字符/token 而非 4 的事实。
- **上报值何时胜出。** T3 是唯一由上报用量驱动的触发点（`compute_pressure` 取 max）。T1/T2 的路由决策由估算驱动（仅估算 + 系统提示词开销）；遗留的 `_check_trigger` 子句兜底使用 `max(本地估算, 上报值)`。
- **T3 绝不改写返回的响应。** T3 派发的持久效果是工具输出的原地截断（消息对象与图状态共享）和防抖记账；T3 的 compact 路由 `request.override` 只在本地生效，原始响应始终返回。整个 T3 函数体 fail-open。
- **T4/T5 设计上绕过防抖矩阵** —— 这正是"强制"的意义所在。超过 `MAX_OVERFLOW_RETRIES (3)`（T4/T5 共用的单一计数器，每回合重置）、或强制压缩步骤自身失败时，原始 provider 异常向上传播（绝不吞掉、绝不被压缩错误顶替）。
- **压缩是 fail-open 的。** `_apply_compression` 内的任何异常都会记日志并吞掉；回合带着未压缩的历史继续。
- **静态回退是启发式的。** 基于关键词的决策/完成分类与从原始工具参数提取路径都是尽力而为；段落骨架有保证，内容质量没有。
- **结构化档使用 `json_mode` 是因为当前端点要求如此。** `glm-5.3-flash`（openai 兼容）不会为 `with_structured_output` 发出函数调用，默认 function-calling 档会抛 Pydantic 解析错误；`_structured_runnable` 对不接受 `method` 参数的 provider 退回无参调用，其余由 `json_repair` 与 free-form 两档兜底。代码层 cap 与渲染器仍保证输出形态。
- **`_SUMMARY_PREFIX`/`_SUMMARY_SUFFIX`/`<summary>` 标签/`lc_source="summarization"` 是承重的精确字符串。** 后续回合的链式（`_extract_previous_summary`）、修剪停止条件与全部测试套件都按字面匹配它们 —— 不要随手改写。
