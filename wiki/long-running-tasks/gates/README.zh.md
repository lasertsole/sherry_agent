# 🚦 判断门 — 谁决定一个步骤或一个流程算完成

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> [长任务](../README.zh.md)的一部分：从"结果回来了"到"这个步骤/流程算完成"之间的每一道门——调用方声明的结局、Tier 1 schema 门、失败分类器、CompletionJudge（取代已删除 step 判官的统一完成门），以及 `taskflow(action="finish")` 的 dag_completeness / unresolved_steps / evidence_reconciliation / evidence_reconciliation Phase 2——以及它们之间的优先级。

声明不等于事实。子代理说"做完了"，引擎必须判断这句话有没有含义。两个层级、每个边界一次判定：

| 层级 | 问题 | 门 |
| :--- | :--- | :--- |
| **步骤**（`taskflow(action="resume")`） | 这个结果满足调用方要求了吗？ | 声明的 `step_outcome` → Tier 1 schema → 失败分类器 → Tier 2 CompletionJudge |
| **流程**（`taskflow(action="finish")`） | 这个 DAG 真的完成了吗？ | A DAG 完整性 → B 未决步骤 → C 证据 → E 目标判别 |

**代码来源：** `agent/tools/taskflow/tools/taskflow_resume.py`、`agent/tools/taskflow/tools/taskflow_finish.py`、`agent/tools/taskflow/tools/_retry.py`、`agent/tools/subagent/spawn/completion_judge.py`、`agent/tools/taskflow/evidence_collector.py`、`config/features/agent_side/completion_judge.py`、`config/features/agent_side/evidence_reconciliation.py`。以下每个常量、判定与拒绝文本都逐条对照该代码核验过。

## 优先级（唯一需要记住的规则）

**调用方声明的结局压倒一切门；除此之外没有任何东西会短路别的门。** `step_outcome` 是调用方陈述本次运行如何结束的方式——`failure` 直接把步骤标成 `failed` 并完全跳过判别器，`skipped` 标成 `skipped`（其下游级联 `skipped`），`success` / `partial` 记在结果上而门照常运行。未知取值在任何状态变更之前就被拒绝。以下全部内容适用于调用方没有声明结局的情形。

## 步骤层（`taskflow(action="resume")`）

### 0. 失败检测——这到底算不算失败？

Tier 1 schema 校验**先跑**（见下文），产出 `schema_validated`。该结果是失败分类器消费的两个信号之一——另一个是结果文本：

- **结构。** `schema_validated=false`（Tier 1 的产出）是文本分类看不见的失败，并且在这里就重新派发——**在任何判别调用之前**，所以结构破损永远不会花掉判别器的 token。
- **结果文本。** `classify_failure`（`_retry.py`）是对模式表做小写子串扫描，并预先剔除被否定的措辞（`cannot connect` 不能被读成连接失败）。措辞落在模式表之外的失败不会被捕获——分类器是启发式，不是判决。

带 `retry_policy` 的步骤会把分类出的失败重新派发到一个替换子代理上，而不是就此结算，直到策略预算用尽。`taskflow(action="wait_all")` 无法分类一个没有返回文本的死掉子代理，所以只要预算还剩就一律消耗一份。没有配置策略 = 失败被记录、步骤就此结算（除非调用方另有所述，即 `failed`）。

### Tier 1 — 结构（免费）

当步骤声明了 `response_schema`，结果会被解析（调用方传了 `structured_result` 就用它，否则用结果文本）并按该 schema 校验（`validate_structured_output`）：

- **未通过**记为 `schema_validated=false` 连同错误，并按失败处理、重试类型为 `schema_error`——它永远不花判别调用，且未被重试的未通过会把步骤标成 `failed`。
- **未通过会教会这次重试。** schema 失败在判别之前短路，所以 `judge_feedback` 为空；替换子代理的 task 因此带上校验器自己的消息（`Your previous output failed schema validation: <字段路径, expected/got>.`）作为 `## Previous Attempt Feedback`，同时子代理继承该步骤的整套 spawn 契约（`response_schema` → 它的结构化输出要求、功能角色、模型覆盖、运行超时）——看不到 schema 也看不到失败原因的重试只能靠猜。
- **形状在生成时就已经被约束。** 步骤声明 `response_schema` 时，子代理构建会传入**合并信封**（`inject_handoff_and_result_into_schema`：业务 schema 加上 `status`/`summary`/`details`/`errors`/`next_steps` 与 `handoff` 子对象）作为 LangChain 的 `response_format`（原始 schema 解析为 `AutoStrategy`：provider 支持时走原生结构化输出，否则走结构化输出 tool 调用）。没有业务 schema 的子代理也得到统一的 `MERGED_SCHEMA`（要求 `status`/`summary`/`handoff`）。`StructuredOutputInjectMiddleware` 在每次子模型调用前保持该合并信封并保留已声明的策略身份；schema 提示词随该步骤的 task HumanMessage 末尾发送（不放 system prompt），本 Tier 1 校验保留为第二道网——provider 的边角情况、或从不调用结构化输出 tool 的模型，仍会在这里被抓住。生命周期校验合并信封，剥离原业务 schema 未声明的 `handoff` 与包装字段（resume 只看到纯业务 JSON），把归一化后的 handoff 存入 `run.completion.handoff`，并向后兼容旧版仅业务 JSON。`sessions_spawn` 暴露同一个 `output_schema` 字段，工具驱动的子代理也能被同样约束。结构化输出被拒绝时会**逐级降级**而不是直接失败：级别 0（默认）把合并 schema 交给 LangChain；命名该策略的 400 会降到级别 1（子代理自己发 `response_format={"type":"json_object"}`，schema 留在任务消息里，结果本地校验）；再报错则降到级别 2（级别 1 + 关闭思考）。降级级别按 `(provider, model)` 持久化在 `src/data/subagent_model_caps.json`，并带重探时钟：24 小时 → 48 小时 → 7 天后回退一级，spawn 成功会固化回退后的级别，瞬时 429 / 限流 / 超时 / 连接错误不会触发降级。系统配置 → 模型配置 可查看和清除这些标签。
- **通过**则存入 `structured_result` + `schema_validated=true`，继续进入 Tier 2。结构本身从不证明内容正确——这正是第二层存在的理由。

### Tier 2 — CompletionJudge（统一完成门）

CompletionJudge 现在是所有 subagent 的统一完成门；旧的 `judge_step_result` / `step_judge.py` 步骤级 LLM 已删除。它先做确定性的 handoff 事实核实（`evidence_collector.py::verify_step_evidence`：声明文件 vs shadow git dirty_paths、数据来源声明 vs trajectory 工具调用、`failed_branches` vs trajectory 工具参数、`expected_evidence_chain` 覆盖、`allowed_paths` 修改边界与预期外影响，含 terminal 写入 `project_root` 外部路径）。只有显式矛盾才是硬失败；失败分支和预期外影响仅作判别参考。硬事实矛盾直接返回 `FAILED` + 反馈，**不调用 LLM**。否则由 temperature 0 的辅助 LLM 审阅结果——有已校验的 `structured_result` 就用它，否则用结果文本——返回语义结果（`done` / `continue`；prompt 禁止 `failed`，模型若返回则防御性回退为 `done`）。`CONTINUE` 规则还要求为明确的边界给出针对性证据——受限/部分启用配置、顺序或作用域结束交互、specific-vs-blanket 优先级或计数/状态分类、默认/空/回退输入；普通任务不会仅因缺少额外测试而被 continue。对带判据的步骤，`taskflow(action="resume")` 读取 `run.completion.judge_verdict` / `judge_feedback`：

| 判定 | 效果 |
| :--- | :--- |
| **`done`** | 步骤标为 `done`，下游解锁 |
| **`failed`** | 通过共享的 `_retry` 缝重新派发该步骤，把判别器的 `judge_feedback` 以 `## Previous Attempt Feedback` 追加到替换任务上（`with_judge_feedback`），直到 `retry_count` 达到 `COMPLETION_JUDGE["max_retries"]`（默认 2）；预算耗尽则把步骤标成 `blocked` |
| **`continue` / `drifted` / 缺失** | 按 `COMPLETION_JUDGE["on_judge_error"]` 处理（默认 `block`；`pass` 是旧版 fail-open）——被阻塞的步骤记录判别器理由，供调用方修复、取消该分支或重规划 |

会改变行为的细节：

- **确定性检查先行。** `verify_step_evidence` 核对 handoff 声明文件与 shadow git dirty_paths、数据来源声明与 trajectory 工具调用、`failed_branches` 与 trajectory 工具参数、`expected_evidence_chain` 覆盖、`allowed_paths` 修改边界与预期外影响（含 terminal 写入 `project_root` 外部路径）；这些是事实，不是模型意见。`1b_failed_branches` / `external_write` 只作提示，不进入 `hard_failures`。CompletionJudge **不**消费证据账本——那份人类可读的轨迹专供 Gate C 对账使用（见[证据账本](../gates/evidence-ledger/README.zh.md)）。
- **仅模型出错才 fail-open。** 模型出错或响应无法解析时，在判别器内部降级为 `done`。在步骤门，缺失 / `continue` / `drifted` 判定按 `COMPLETION_JUDGE["on_judge_error"]`（默认 `block`）处理；只有确定性硬矛盾才产生 `failed`。
- **只判已结算的步骤。** 门判定在步骤确实结算时被消费（`redispatched_key is None`）；按重试策略重新派发过的步骤保留其标准存储，在最终那次 resume 时才被判定。
- **给 `taskflow(action="resume")` 传 `validation_criteria` 会覆盖**当次调用用的存储值——例如依据子代理实际做了什么来收紧或纠正它。
- **结果文本预算。** `COMPLETION_JUDGE["max_result_chars"]`（8000）限定判别提示词能看到多少。

### 然后是：`done` 意味着"配置的门都过了"

步骤的 `done` 本身从不意味着"活儿是对的"。在**没有**配置任何期望（`response_schema`、`judge_criteria` / `validation_criteria`、`retry_policy`）时，它退化为旧含义——"注入了一个结果"——所以报了错的子代理照样能落到 `done` 并解锁后继。声明一个期望（`response_schema` 免费校验，且在判别调用之前）或上报 `step_outcome="failure"`，闭环才会抓住它：`failed` / `skipped` / `cancelled` 现在是真实的步骤状态，失败永不解锁其下游，而 `taskflow(action="finish")` 拒绝在存在未决步骤时完成。goal loop 预算耗尽则上报 `step_outcome="blocked"`：步骤保留部分结果，依赖者保持阻塞，由 Agent 决定重试、重规划或取消。

## 流程层（`taskflow(action="finish")`）

`taskflow(action="finish")` 按顺序用四项检查把守 DONE 转换：

| 门 | 检查 | 拒绝理由 |
| :--- | :--- | :--- |
| **A — DAG 完整性** | 每个步骤都是 `done` 或 `blocked` | `step(s) not done/blocked` |
| **B — 无未决步骤** | 没有步骤是 `failed`、`skipped`、`cancelled` 或 `blocked` | 按 id 列出违规步骤，各自附上记录的理由 |
| **C — 证据** | 流程证据中没有 `FAIL`、没有 `[broken]`、也没有 `[stale]` 行（见[证据账本](../gates/evidence-ledger/README.zh.md)） | `failing verification evidence` / `confirmed regression` / `stale evidence` |
| **E — 目标判别** | 有界只读轻 fork 核对收集到的结果是否满足流程的 `description` | 拒绝文本会点名 `taskflow(action="replan")` |

`evidence_reconciliation Phase 2` 与回归重放是 **fail-open**：fork/模型出错、判定无法解析或没有明确 verdict 都放行，而不是阻塞完成。Phase 2 继承调用方 system prompt 并追加固定验证要求（调用方 prompt 取不到时回退到专用提示词），接受 `{"verdict":"PASS"|"FAIL","reason":...,"failed_steps":[...]}` 或旧版 `GOAL_MET:` / `GOAL_NOT_MET:` 单行；`EVIDENCE_RECONCILIATION["fork_max_turns"]`（10）约束 fork 的迭代数。`evidence_reconciliation` 的证据**读取**不同：collector 不可读时会在流程 state 里记录 `evidence_unavailable` 并**拒绝**完成，无法验证的收口不会溜过去；真正**为空**的账本仍然放行。`evidence_reconciliation Phase 2` 只在流程有 `description` 且步骤数达到 `EVIDENCE_RECONCILIATION["min_steps"]`（3）时才运行——一两步的流程已由子级[完成判别器](../../subagent/README.zh.md)覆盖，再对同一份工作给出第二个判定正是那处重叠；`EVIDENCE_RECONCILIATION["enabled"]` 是它的总开关，`EVIDENCE_RECONCILIATION["max_result_chars"]`（4000）限定交给它的每个结果。

## 相邻的门（在别的页面，同一个思路）

本页拥有的是 TaskFlow 的门。"声明不等于事实"这条规则在别处同样反复出现，各自记录在它所在的地方：

- **[证据账本](../gates/evidence-ledger/README.zh.md)**——记录的验证轨迹；它的摘要是 `evidence_reconciliation` 的输入。CompletionJudge 不消费它——其确定性检查改由 `verify_step_evidence` 完成。
- **[子代理完成门](../../subagent/README.zh.md)**——子代理级的两层：CompletionJudge 目标循环（DONE / CONTINUE，由 `COMPLETION_JUDGE["goal_max_turns"]` 限界；当子代理的账本已显示一条通过且未陈旧的证据行时跳过首次调用），以及完成 drain 的程序化门（`SubagentCompletionDrainMiddleware`，父侧）。
- **[TodoList 强制层](../todolist/enforcement/README.zh.md)**——计划侧：E1–E7 强制层，含回合结束续跑门及其预算。
- **防循环**——[wiki/loop-prevention](../../loop-prevention/README.zh.md)汇总了各防护的高度矩阵（回合 / 步骤 / 子代理 / 管线）与每层的 fail-open 策略。

## 配置

| 旋钮 | 默认 | 作用 |
| :--- | :--- | :--- |
| `COMPLETION_JUDGE["max_retries"]` | 2 | TaskFlow resume 在阻塞步骤前重试 `failed` 判定的次数 |
| `COMPLETION_JUDGE["max_result_chars"]` | 8000 | 判别提示词中的结果文本窗口 |
| `COMPLETION_JUDGE["on_judge_error"]` | `block` | resume 如何处理缺失 / `continue` / `drifted` 判定（`pass` = 旧版 fail-open） |
| `EVIDENCE_RECONCILIATION["enabled"]` | True | evidence_reconciliation Phase 2 的总开关 |
| `EVIDENCE_RECONCILIATION["min_steps"]` | 3 | evidence_reconciliation Phase 2 生效的最小流程规模 |
| `EVIDENCE_RECONCILIATION["max_result_chars"]` | 4000 | 目标判别提示词中每个结果的窗口 |
| `EVIDENCE_RECONCILIATION["fork_max_turns"]` | 10 | 只读轻 fork 的迭代上限 |

## 测试

`tests/agent/tools/taskflow/` 钉住这一层：`test_validation.py`（标准存储、判定、覆盖、fail-open）、`test_evidence_collector.py`（确定性 handoff / 数据来源 / 覆盖 / 边界检查）、`test_completion_judge.py`（判定解析、硬矛盾 FAILED、提示词拼装）、`test_resume_with_judge.py`（resume + 判别：done / failed、重试反馈注入、预算耗尽）、`test_finish_gate.py`（门 dag_completeness / unresolved_steps / evidence_reconciliation）、`test_retry_policy.py`（分类 + 重新派发）、`test_expectation_closure.py`（期望→实际闭环规则）与 `test_chain_smoke.py`（判别 → 重试反馈 → 目标循环 → 完成门，对着 stub 辅助 LLM 的整链冒烟）。
