# 🧩 子代理设计：两轴角色、权限守卫与分层完成门禁

[**English**](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> 本文是[子代理系统 README](../../agent/tools/subagent/README.zh.md) 的设计层姊妹篇。后者是运行时与 API 参考——spawn 流水线各阶段、注册表状态机、announce 投递、工具 schema 与完整配置表。本页阐述角色模型、spawn 权限守卫与四层完成门禁背后的设计不变量，并逐层说明各自接受的失败模式。

事实来源：`agent/tools/subagent/**`（`types/`、`capabilities/`、`roles/`、`spawn/`）、`agent/tools/taskflow/evidence_collector.py`、`agent/tools/taskflow/self_eval.py` 与 `agent/tools/taskflow/tools/`、`agent/middlewares/subagent_completion_drain/`、`agent/middlewares/structured_output_inject/`、`config/features/agent_side/`。下文每一条陈述均已对照该源码核实。

## 目录

- [总览](#-总览)
- [两条角色轴](#-两条角色轴)
- [功能角色：定义、加载与作用](#-功能角色定义加载与作用)
  - [定义文件](#-定义文件)
  - [失败开放加载器](#-失败开放加载器)
  - [角色驱动什么](#-角色驱动什么)
- [spawn 权限守卫](#-spawn-权限守卫)
- [完成判别器与 goal loop](#-完成判别器与-goal-loop)
- [子代理交接](#-子代理交接phase-1)
- [分层完成门禁](#-分层完成门禁)
- [与其它子系统的关系](#-与其它子系统的关系)
  - [合成聚合](#-合成聚合)
- [配置](#-配置)
- [测试地图](#-测试地图)
- [局限](#-局限)

## 🎯 总览

一个被派发的 worker 由两个正交的答案描述，对应两个不同的问题：

1. **谁可以 spawn，能控制什么？**——**深度角色**（`SubagentSessionRole`），由嵌套深度推导。只有它决定 spawn 权限与控制范围。
2. **这是哪一类 worker？**——**功能模式**（`FunctionalRole`：`executor` / `explore`），两个值的运行时标签。两种模式共享同一系统提示词、完整工具面与模型族（`SUBAGENT_LLM_*`）；模式在运行时门控 executor 专属工具，并标注任务消息。

完成判定随后由四层恒开机制把关，从单个子运行向外一直排到父回合：子运行的完成判别器与 goal loop、TaskFlow 步骤判别器、`taskflow(action="finish")` 的流程门禁，以及父回合的完成 drain 程序化门禁。两条角色轴与门禁栈是本页的主题；API 明细见[模块 README](../../agent/tools/subagent/README.zh.md)。

### 🧱 不变量

完成门禁默认开启；`COMPLETION_JUDGE["enabled"]` 与 `EVIDENCE_RECONCILIATION["enabled"]` 是总开关。

1. **两条轴永不合并。** 功能角色不能授予 spawn 权限，深度角色也不能改变工具白名单或提示词。每次 spawn 都是两者的组合。
2. **`executor` 是默认模式。** 不传功能角色提示时，子代理解析为 `executor` 并加载共享双模式定义；旧名 `general` / `researcher` / `librarian` 分别归一化为 `executor` / `explore`。
3. **spawn 权限有两道深度门**——组装期（工具策略求交）与调用期（工具自身的权限检查）。
4. **角色派生按跳白名单化，绝不回溯链条。** 专用父代理可派生自己的角色，外加其 `SPAWN_ALLOWED_CHILD_ROLES` 条目列出的只读扩展；不变量是单跳的（允许的非父角色子项绝不能具备写能力），这正是多层安全无需祖先遍历的原因。
5. **完成门禁恒开。** 整条栈没有任何启用/停用开关；输入只有预算与判据。
6. **失败开放只针对模型错误、无法解析的输出或不可用的查询——绝不针对否定判定。** 解析出的 `RETRY`、`BLOCK` 或失败证据行仍然照常拦截。
7. **子上下文始终独立。** 子代理从自己的空消息列表开始，永不继承父会话记录，也不存在改变这一点的模式。
8. **完成载体是声明，不是已验证结果。** 父回合收到的是子代理的自述；当会话没有通过证据时，drain 门禁会追加一条强制验证消息。

## 🧭 两条角色轴

| 轴 | 解析来源 | 决定 |
|----|----------|------|
| **深度角色**（`SubagentSessionRole`） | 嵌套深度 | spawn 权限、控制范围 |
| **功能模式**（`FunctionalRole`） | 显式提示 → `agent_id` 匹配 → 配置默认值 | 角色切换消息、运行时工具门控；共享 LLM/工具面 |

**深度角色。** `resolve_subagent_capabilities(depth, max_depth)` 把深度 `0` 映射为 `MAIN` 与 `ControlScope.CHILDREN`，把 `depth >= max_depth` 映射为 `LEAF` 与 `ControlScope.NONE`，其余映射为 `ORCHESTRATOR` 与 `CHILDREN`。权限判定的唯一谓词是 `can_spawn_children(role)`——仅对 `MAIN` 与 `ORCHESTRATOR` 为真。深度本身先查运行记录，再回退到会话键中 `:subagent:` 的出现次数（`get_subagent_depth`）。`max_spawn_depth` 默认 `2`，硬上限为 `2`。

**功能模式。** `_resolve_functional_role(hint, agent_id)` 依次尝试显式提示（未知提示记一条警告后继续下落，旧名会迁移）、`agent_id` 名称、配置的 `default_functional_role`，最后落到 `EXECUTOR`。包内 `executor` 定义是共享的双模式提示词，`explore` 别名复用同一份定义。模式会写入子代理状态寄存器（`FUNCTIONAL_ROLE`）和一条独立的内部角色切换 HumanMessage（内容 `[Mode: EXECUTOR]` / `[Mode: EXPLORE]`，metadata 带 `provenance="role_switch"` 与 `run_mode`），压缩摘要时过滤该消息；任务 HumanMessage 保持纯任务内容（`origin="user"`、`subagent_task=true`）。

两条轴仍双向正交：深度 1 的 `explore` 仍是可 spawn 的 `ORCHESTRATOR`（受模式遏制约束）；到达深度上限的 `executor` 仍是不可 spawn 的 `LEAF`。

## 🧰 功能角色：定义、加载与作用

### 📄 定义文件

包内定义随包分发、纳入版本控制，位于 `agent/tools/subagent/roles/definitions/<name>/AGENTS.md`。可选的用户覆盖（不入库）可放在 `workspace/subagent_roles/<name>/AGENTS.md`；解析顺序为**覆盖 → 包内默认 → 无**，覆盖目录名可配置。每个文件携带 YAML frontmatter（`name`、`description`、`model_tier`、`tools`）以及追加到子提示词的 markdown 正文。`tools: inherit` 解析为“全部工具”；未知 `model_tier` 回退为 `inherit`。

| 模式 | 用途 | 生效 LLM 档位 | 共享工具面 / 强制方式 |
|------|------|----------------|------------------------|
| `executor` | 默认 worker；可写实现与命令执行；可额外派生只读 `explore` 子代理 | `auxiliary` | 完整子代理工具面：`read_file`、`write_file`、`patch_file`、`terminal`、`python_repl`、`execute_code`、`todo`、代码智能/LSP、ast-grep、spawn、协调 |
| `explore` | 只读的代码库与网络调研 | `auxiliary` | 同一注册工具面；`SubagentToolRoleGate` 拒绝 `write_file`、`patch_file`、`python_repl`、`execute_code` 以及会写入的 `lsp_rename(dry_run=False)` / `lsp_format(write=True)` |

旧名在输入边界归一化：`general` → `executor`，`researcher` / `librarian` → `explore`。包内只有一份共享双模式定义（`executor`，`explore` 复用）；仍可用 `workspace/subagent_roles/<mode>/AGENTS.md` 覆盖。

**共享工具面与运行时强制。** 任一模式的子代理都会获得 ast-grep 工具 `ast_grep_search` / `ast_grep_rewrite`、完整 tree-sitter 代码智能套件（`explore`、`callers`、`callees`、`impact`、`path`、`semantic_code_search`）、全部九个 LSP 工具（含 `lsp_hover`）、`execute_code`（PTC）、spawn 工具及可选的协调工具。工具 metadata 声明 `subagent_roles`（`["executor"]`、`["executor", "explore"]` 或缺省 = 两者都可用）。`SubagentToolRoleGate`（child binding 4，位于 ToolGuardrails 之前）从状态寄存器读取当前模式，拒绝时在错误中给出当前模式与适配角色；`lsp_rename` / `lsp_format` 按参数判断（`dry_run=False` / `write=True`），默认仍为预览。两种模式共享同一提示词与同一模型配置以保证前缀缓存一致；每次运行发出独立的角色切换 HumanMessage 承载 `[Mode: EXECUTOR]` / `[Mode: EXPLORE]`，而不是把标签写进任务消息。

**LLM 族。** `SUBAGENT_LLM_*` 是两种模式共用的唯一模型族；旧的按角色环境变量族（`EXECUTOR_LLM_*` / `RESEARCHER_LLM_*` / `LIBRARIAN_LLM_*` / `EXPLORE_LLM_*`）只作为迁移回退读取。
共享工具面包含全部九个 LSP 工具：`lsp_goto_definition`、`lsp_find_references`、`lsp_workspace_symbol`、`lsp_call_hierarchy`、`lsp_rename`、`lsp_diagnostics`、`lsp_format`、`lsp_status`、`lsp_hover`。

### 🛡️ 失败开放加载器

`load_role_definition(role)` 遍历候选路径，解析第一个存在的文件，并在任何失败下返回 `None`：文件不存在、frontmatter 缺失或未闭合、frontmatter 不是映射、`tools` 值非法、或文件不可读。每次解析失败都会记一条警告；调用方把 `None` 视为共享的 EXECUTOR 定义。加载器只在*模型、文件与解析*问题上失败开放——它永远不会把畸形的定义变成有特权的定义。`load_all_role_definitions()` 在进程内缓存结果；编辑工作区覆盖后调用 `invalidate_role_cache()`。

### ⚙️ 角色驱动什么

**LLM 选择。** 会话模型 profile（executor）优先，并携带子代理自己的 `max_output_tokens`（默认 8192）；否则显式 `model_override`；否则已配置的 `SUBAGENT_LLM_*` 族；否则角色 `model_tier`；最后由深度角色决定（ORCHESTRATOR → 主 LLM，LEAF → 辅助 LLM）。两种模式使用同一解析器与同一模型配置。

```text
会话模型 profile（executor，自带 max_output_tokens，默认 8192）
  └─► 显式 model_override
        └─► 已配置的 SUBAGENT_LLM_* 族
              └─► 功能角色 model_tier（"auxiliary"）
                    └─► 深度角色（ORCHESTRATOR → 主 LLM，LEAF → 辅助 LLM）
```

**系统提示词。** 两种模式加载同一份双模式 `executor` 定义：在 `## Your Role` 加入角色行，追加定义正文为 `## Role Instructions`，并在任务无关的静态段中包含 `## Task Tracking`（2 步以上必须用 `todo`，完成后标记 `done`，压缩后重读，EXPLORE 模式还用它追踪已检查/待检查的文件与符号）。系统提示词与模式无关且字节稳定；模式标签只放在独立的角色切换 HumanMessage 中，不放在系统提示词或任务消息里。`SubagentPromptContext(has_todo_tool=False)` 可为无 `todo` 工具的调用方关闭任务追踪段。系统提示词还在静态段包含 `## Notes (private model-only state)`，说明按会话隔离的 `notes` / `notes_inspect` 工具（虚拟路径、单文件 1 MB 上限、不得向用户披露）。

**工具策略。** 两种模式都获得完整的子代理注册工具面；每次 spawn 的 `extra_tools` 追加，仍受无条件 `main_only` 元数据门与 `SubagentToolRoleGate` 运行时判断约束。`todo` 标记 `scope=both`，两种模式均可用。两种模式还会收到私有的 `notes`（write/append）与 `notes_inspect`（read/search/list）工具；笔记持久化在 `APP_HOME/plan_notes/<session>/`，压缩后以 4 KB thread hint 重新注入。

**压缩。** 摘要中间件把角色切换消息从摘要中过滤掉（它们是内部控制信号），只用其 `run_mode` 元数据跟踪模式切换，完整摘要当前 run 的模式，并把跨模式 AIMessage 工具调用折叠为 `[MODE executed: names — details omitted]`、跳过跨模式 ToolMessage，避免共享会话的 EXPLORE 步骤重新注入写工具噪声。

**技能可见性。** 子代理工具会在 `caller_scope` 旁盖上 `metadata["caller_role"]`（`executor` / `explore`）。`skill_list` 与 `skill_view` 会隐藏 frontmatter `roles: [...]` 不含当前模式的技能；未标 `roles` 的技能对所有模式可见，主代理跳过该检查。`roles:` 中的旧名会归一化（`general` → `executor`，`researcher` / `librarian` → `explore`）。`skill_view` 直接读取目标 SKILL.md，所以同一 `roles` 门也应用在那里；delegate 的 `load_skills` 校验使用同一过滤器。内置标记：`multimodal_rag` / `llm_wiki` 对 executor 隐藏（`explore` 可见），`bugfix-contract` 仅 executor，多媒体链与 `code_wiki` 保持全可见。

## 🔒 spawn 权限守卫

基于深度的 spawn 权限在两个独立位置执行，因此任何单点泄漏都无法提权（功能角色遏制是第三道、正交的门——见下方说明）：

- **组装期（主门）。** 当最终白名单由角色白名单与 `extra_tools` 构建完成后，Phase 8.6 将其与 `can_spawn_children(role)` 求交：对任何无权 spawn 的角色，`sessions_spawn` 与 `sessions_yield` 都会从列表中剥离。继承模式下白名单为空、默认拒绝列表已拦截这两个工具，因此求交在那里是空操作。
- **调用期（纵深防御）。** `check_spawn_permission(session_id)` 先解析规范调用方会话键（子代理与 swarm 键原样使用；其它 id 补上 `agent:main:session:` 前缀），再解析深度（先查运行记录，后看会话键形状），然后解析深度角色并拒绝无权 spawn 的调用方。它返回 `(allowed, reason)` 元组、永不抛异常；工具通过既有的字符串契约渲染拒绝。

```text
组装期：最终白名单 ∩ can_spawn_children(role)   → 剥离 sessions_spawn / sessions_yield
调用期：check_spawn_permission(session_id)       → "status=forbidden"，永不抛异常
```

调用期守卫为 `sessions_spawn`（提权路径）兜底，工具与运行时 spawn 包装器都接入了它。`sessions_yield` 仅由组装期剥离保护。

**功能模式遏制（第三道、正交的门）。** 深度决定子代理*能否* spawn；遏制决定它*能 spawn 哪个模式*。`_check_role_containment`（`spawn/core.py`）只读调用方自己的运行记录——单跳，绝不回溯祖先链——再查 `SPAWN_ALLOWED_CHILD_ROLES`（`types/functional_role.py`）：`executor` 可派生 `executor` / `explore`；`explore` 只能派生 `explore`；缺席条目意为「只同模式」；`MAIN`（无运行记录）不受限。多层安全靠单跳不变量：允许的非父模式子项必须只读，因此写模式不能经由只读模式到达写模式。不被允许的模式会被拒绝（绝不静默改模式），错误文本同时列出允许集合与出路：`Pass functional_role="<one of the allowed modes>"; use a main agent to spawn a different mode.`
## 🧩 策略表与受守卫的状态转换

两个有状态决策已成为显式对象（2026-11-09 设计审计）：

- **结构化输出降级**是 `agent/tools/subagent/model_caps.py` 中的
  `StructuredOutputStrategy`（`level`、`label`、`sends_json_mode`、
  `thinking_off`、`local_validation_fatal`）。spawn 路径用 `strategy_for()`
  解析一次持久化整数，然后读标志位；整数仍是磁盘上的兼容格式，但调用点不再
  比较 `level >= 1/2`。持久化条目还带 `escalated_at` 与
  `reprobe_count`：`get_level` 在 24 小时 → 48 小时 → 7 天后回退一级，
  `confirm_level` 在 spawn 成功使用回退级别后固化它，瞬时 429 / 限流 / 超时 /
  连接错误不会触发降级。系统配置 → 模型配置 通过
  `GET|DELETE /sherry-config/model-caps` 查看和清除这些标签。
- **完成投递**走单一转换表
  （`registry/delivery_state.py::_ALLOWED_TRANSITIONS`）。所有
  `mark_delivery_*` 都经过 `transition_delivery()`，因此 `DELIVERED` 与
  `DISCARDED` 是终态，非法边抛 `InvalidDeliveryTransitionError`；同态转换保持
  幂等以支持崩溃恢复。

## 🧱 Spawn 请求、模块拆分与完成事件

2026-11-10 设计审计在不改变行为的前提下重构了 spawn：

- `spawn/request.py::SpawnRequest` 是编排层接收的不可变请求对象；
  `spawn_subagent_direct(request=None, **legacy)` 通过 `from_legacy` 保留旧的
  关键字调用形态。
- `spawn/core.py` 现在是 732 行 facade；各阶段位于 `handoff.py`、
  `validation.py`、`isolation.py`、`child_agent_factory.py`、`lifecycle.py`、
  `ptc_prefill.py`，facade re-export 了旧导入使用的全部符号。
- 子代理完成改为事件驱动：终态转换经 `registry/completion_events.py`
  （底层 `runtime/event_wait.py`）发布，`taskflow_wait_all` 被唤醒；原 poll
  间隔保留为漏通知兜底。

## 🧪 完成判别器与 goal loop

完成判别器（`spawn/completion_judge.py`）是子代理层门禁。温度为 `0` 的辅助 LLM 接收任务、子代理最新回复（截断至 `8000` 字符；这是未设置时的旧基线，会随 serving model 的输出预算缩放）、子会话的验证证据摘要以及任务的验收条款，返回 `DONE`、`CONTINUE` 或 `DRIFTED` 及一句话理由；`CONTINUE` 携带一段续轮提示，`DRIFTED` 携带 `drift_correction` 纠偏指令。解析逐级安全降级——先做 JSON 修复，再做正则扫描——任何模型错误或不可用输出都以显式失败开放理由按 `DONE` 终结。

**任务锚钉。** 子代理任务放在初始任务 `HumanMessage` 中（标记 `metadata.origin="user"` 与 `subagent_task=true`），不再放进 system prompt：system prompt 保持无任务、在复用子会话的多个 step 之间字节稳定。spawn 时，最终完整 `user_message` 还会双写到子代理 state register 的 `subagent_current_task` 键（含 `run_id` / `flow_id` / `step_id`；非 TaskFlow 子代理的 flow/step 字段为空），初始任务消息也带对应的 `task_run_id` / `task_flow_id` / `task_step_id` metadata。压缩后在 summary pair 之后重建当前 run 的快照（`task_snapshot=true`）；若当前原始 anchor 仍在 preserved tail 中则保留且不重复插入；旧 step 只作为历史，不会被重新补回。无 state 的老 session 回退到最后一个带 `subagent_task` 标记的消息。spawn 时，从任务提取的规范性条款双写到子代理 state register 的 `subagent_task_acceptance` 键下并展示给判官；子会话状态释放时删除该键。

只要某次 spawn 的预算大于一轮，goal loop 就会运行；预算取 `COMPLETION_JUDGE["goal_max_turns"]`（默认 `5`），且计入第一轮。每次 spawn 的 `goal_max_turns` 参数可覆盖它。收到 `CONTINUE` 时，判别器的提示会作为下一条 `HumanMessage` 注入**同一 checkpoint 线程**，因此续轮延续的是同一个子对话，而不是新开一个。

```text
第 1 轮 ─► 判官 DONE ─────────────────────────────────────► 终结
        ├─► 判官 CONTINUE（continuation_prompt）─► 第 2 轮 ─► 判官 …
        └─► 判官 DRIFTED ─► 注入 drift_correction（任务 + 验收）─► 第 2 轮 ─► 判官 …
               （重复直到 DONE、续轮提示为空，或 turns_used == goal_max_turns）
```

`DRIFTED` 表示近期工作不再服务原任务（读文件等前置工作仍算 `CONTINUE`/`DONE`）。漂移会注入一条纠偏 `HumanMessage`，标记 `metadata={"internal": true, "provenance": "drift_correction"}`，引用任务与验收条款（或使用判官自带的纠偏文本）；漂移计数在中间的 `CONTINUE` 之间累积不清零。累计三次漂移后运行以 `BUDGET_EXHAUSTED` 报告，并记录 `error="task_drift_3_times"`——该检查在轮次预算门禁之前，避免末轮漂移被误标为普通耗尽。`goal_max_turns` 用尽却没有 `DONE` 判定时，运行以 `BUDGET_EXHAUSTED` 终结并记录 `error="goal_loop_budget_exhausted"`——子代理做了工作但未证明完成。续轮提示为空同样结束循环。预算为 `1` 时子代理保持单轮：根本不会调用判官。原 run 级上限已移除；续跑回合（goal-loop `CONTINUE`/`DRIFTED` 与 steer）会设置 `CONTINUATION_TURN`，让 `before_agent` 保留 `iteration_budget_used` 与已加成的 `iteration_budget` 而不重置。续跑开始时若剩余预算 ≤ 原始上限的 50%，`try_continuation_boost` 按递减三轮加成（base、ceil(2/3 base)、ceil(1/3 base)，上限 1.5x：explore 120->180、executor 150->225）；连续两轮较长结果相似度 >80% 时拒绝加成。没有可用加成且 `used >= cap` 时，循环以 `BUDGET_EXHAUSTED` 和 `error="goal_loop_budget_exhausted_no_boost"` 终结。

## 🤝 子代理交接（Phase 1）

每个子代理返回**一个 JSON 对象**信封。
系统强制的信封包含 `status`、`summary`、`details`、`errors`、`next_steps`，以及
带**本层**五项经验字段的 `handoff` 子对象——`task_understanding`、
`discovered_hard_constraints`、`locked_decisions`（{decision, reason}）、
`failed_branches`（{branch, failure_reason}）与 `success_steps`
（{step, tool, params, outcome}）。`inject_handoff_and_result_into_schema` 把
step 的业务 `output_schema` 与该信封合并；`StructuredOutputInjectMiddleware`
在每次子模型调用前保持该信封。Level 0 在创建 agent 时声明合并 schema
（LangChain 1.3 的 ToolStrategy 必须预先声明结构化工具）并由 provider 强制，
因此 handoff 不会丢失；Level 1/2 保留 JSON mode + prompt 引导，并在运行后用
合并 schema 校验。带 schema 的步骤存入的 result 只保留原始业务字段（剥离信封
字段与 `handoff`），使 TaskFlow resume 能按原 schema 校验通过。

完成时 `_extract_handoff_json` 读取 JSON 的 `handoff` 子对象（并向后兼容旧的
最后一个 fenced ```json 块），把五个字段存进 `run.completion.handoff`；元数据
（`depth`/`agent_label`/`outcome`/`children`）绝不由模型提供——由代码注入。
运行记录同时携带 spawn 时的 TaskFlow 坐标（`step_id`/`flow_id`），父代理投递
回显改为渲染 JSON 的 `summary`/`status`/`details`，不再输出完整结果。

plan 抽取随后读取所有后代 run 的 handoff，按**当前** plan 快照过滤（cancelled
的 todo / superseded 的 flow 会丢弃其 run；`resolved_position` 把 `step_id`
重映射到 todo 的**当前**位置，绝不用 `step_id - 1`），装配成按层级的树
（父被过滤的孤儿提升为根），再深度优先扁平化为 `failed_branches` /
`success_steps` / `hard_constraints` / `locked_decisions`，每条带 `source` 标签
（`depth-1:label > depth-2:label`）。原始合并树在抽取 LLM 运行**之前**写入
`handoff-tree.json`（原子、幂等覆盖），所以中断的 LLM 综合不会丢数据；LLM 写的
`plan-summary.json` 是叠加其上的第二层（有损）。`knowledge(action="read",
layer="handoff")` 返回原始树；系统提示词里的知识块增加一行计数（失败分支 /
成功步骤 / 硬约束）。

子代理的压缩器负责把 handoff 带过压缩：`SummaryDoc` 新增 `failed_branches`
（受 `failed_branches_max_items` 限制）与 `success_steps`
（受 `success_steps_max_items` 限制；探索期的暂定条目在方案确定后替换为最终
curated 直达路径），其 `constraints` 规则要求优先写 HARD 约束，且每个子代理摘要使用**按深度递增**的预算——`summary_total_max_tokens_base`
（5000）加上比最深层每高一层 `summary_total_max_tokens_depth_step`（1000）——
主 agent 仍用扁平的 4000。

## 🚦 分层完成门禁

完成门禁默认开启；`COMPLETION_JUDGE["enabled"]` 与 `EVIDENCE_RECONCILIATION["enabled"]` 可分别关闭判官与目标门。

四道门从子运行向外层叠。四道全部恒开；输入只有预算与判据。

| # | 层 | 门禁 | 所需输入 | 失败开放行为 |
|---|----|------|----------|--------------|
| 1 | 子运行 | 完成判别器 + goal loop（`spawn/completion_judge.py`） | 任务、最新回复、证据摘要；预算 `goal_max_turns`（默认 `5`） | 模型错误 / 无法解析 → `done` |
| 2 | 步骤 | CompletionJudge 统一完成门（`spawn/completion_judge.py`）+ 确定性 handoff 事实核实（`evidence_collector.py::verify_step_evidence`） | 步骤的 `judge_criteria` / `validation_criteria`（带判据的步骤读取 `run.completion.judge_verdict` / `judge_feedback`） | 判定缺失 / `continue` / `drifted` → `COMPLETION_JUDGE["on_judge_error"]`（默认 `block`）；模型返回 `failed` → 防御性回退为 `done` |
| 3 | 流程 | `taskflow(action="finish")` 门禁 dag_completeness / unresolved_steps / evidence_reconciliation（`agent/tools/taskflow/tools/taskflow_finish.py`） | DAG 状态与 flow 证据 | 账本不可读 → 放行 |
| 4 | 父回合 | 完成 drain 程序化门禁（`agent/middlewares/subagent_completion_drain/`） | 会话的验证证据摘要 | 查询失败 → 跳过门禁 |

**第 2 层——CompletionJudge。** 不再有独立的步骤级 LLM 判官。CompletionJudge 是所有 subagent 的统一完成门：它先做确定性的 handoff 事实核实与四项检查（`evidence_collector.py::verify_step_evidence`：声明文件 vs shadow git dirty_paths、数据来源声明 vs trajectory 工具调用、`expected_evidence_chain` 覆盖、`allowed_paths` 修改边界与预期外影响），再给出可选的辅助 LLM 语义结果（`done` / `continue`；prompt 禁止 `failed`，模型若返回则防御性回退为 `done`）。硬事实矛盾直接返回 `FAILED` + 反馈，**不调用 LLM**。`taskflow(action="resume")` 注入子结果后，带判据的步骤读取 `run.completion.judge_verdict` / `judge_feedback`：`done` 通过；`failed` 带反馈重新派发，直到重试次数达到 `COMPLETION_JUDGE["max_retries"]`（默认 `2`）则阻塞该步骤；缺失 / `continue` / `drifted` 按 `COMPLETION_JUDGE["on_judge_error"]`（默认 `block`）处理。CompletionJudge **不**消费证据账本——对账属于 Gate C。

**第 3 层——流程门禁。** `taskflow(action="finish")` 在以下条件全部满足前拒绝转入 `DONE`：dag_completeness 看到每一步都是 `done` 或 `blocked`，unresolved_steps 看不到阻塞步骤，evidence_reconciliation 看不到 `FAIL` 或 `[stale]` 的 flow 证据（另有可选的只读轻 fork `evidence_reconciliation Phase 2` 核对，仅当带 `description` 的 flow 步骤数达到 `EVIDENCE_RECONCILIATION["min_steps"]` 时运行）。

**第 4 层——父回合门禁。** drain 注入排队的完成载体时，也会检查父会话的证据。载体原样注入；若会话没有通过证据，则在其后追加一条强制验证消息。该检查无条件执行——没有任何配置能关闭它——只有当证据查询本身不可用时才失败开放。它读的是与 flow 门相同的失效标记：`[stale]` 或 `[broken]` 的行不算通过，因此被后续写入作废的子代理不能当作已验证完成来 drain。

**完成合并与崩溃恢复。** 同一 TaskFlow 中仍有其他步骤处于 `DISPATCHED` 时，`delivery.py` 跳过 EventBus 双通道与 auto-turn，只把完成结果放进 steering 队列；最后一个完成时才唤醒主 Agent 一次，第 4 层 drain 会在一次模型调用中注入所有排队载体。清扫器会把子运行已 TERMINAL 且超过 `TASKFLOW_INFRA["dispatched_orphan_grace_s"]`（300 秒）的 `DISPATCHED` 步骤标记为失败（`child_dead_after_grace`），`pending_injections` 把已消费墓碑限制在 500 条以内，避免重复通知复活已 drain 的 run；记录携带 `flow_id`，计划/TaskFlow 删除或裁剪（以及会话清理）时会清除匹配行，包括墓碑。

**重启语义。** 没有任何任务能跨重启存活，所以从磁盘恢复的 RUNNING run 会以 TIMEOUT 终态化并带 `pause_reason=process_restart`（继续留着 RUNNING 会让每个活性读者以为子代理还活着），并且所有持久化单调时间戳都会重基准到恢复点——上个进程写的值可能读成数小时前或未来，从而静默关掉每个过期判定。它的交付保持 PENDING，由 sweeper 的未交付扫描补发公告，拥有该 step 的 flow 因此能得知结果而不是停在 DISPATCHED。kill 一个 INTERRUPTED 的 run 同样会在这里释放它的会话级守卫状态：已经没有活着的子代理让它的 `finally` 去做这件事。

解析出的否定判定始终拦截：失败开放覆盖模型错误、无法解析的输出与不可用的查询，绝不覆盖真正的 `failed` 判定或失败证据行。门禁内部细节（熔断阈值、announce 重试、证据账本）见[失控循环防护 README](../loop-prevention/README.zh.md) 与[长期任务 README](../long-running-tasks/README.zh.md)。

## 🔗 与其它子系统的关系

| 子系统 | 跨越该边界的内容 | 详情 |
|--------|------------------|------|
| TaskFlow 引擎 | 步骤派发、`judge_criteria`、`expected_evidence_chain`、`allowed_paths`、`aggregate_deps`、流程门禁 dag_completeness / unresolved_steps / evidence_reconciliation（+ 只读轻 fork evidence_reconciliation Phase 2） | [长期任务](../long-running-tasks/README.zh.md) |
| 失控循环防护 | 完成门禁、判官预算、drain 与 announce 重试行为 | [失控循环防护](../loop-prevention/README.zh.md) |
| 上下文引擎 | 子对话通过 `MessagePersistenceMiddleware` 持久化到 MesMemory（删除子会话时会移除其会话级行），完成载体同样写入 | [Context Engine README](../../context_engine/README.zh.md) |
| 运行时车道 | `SUBAGENT` 车道限制并发的子运行；超限 spawn 以 `PENDING` 排队 | [失控循环防护](../loop-prevention/README.zh.md) |
| 记忆存储 | 非空 drain 会重载共享 SQLite 记忆存储（`load_from_store()`，失败开放）；没有回写步骤 | [子代理系统 README](../../agent/tools/subagent/README.zh.md) |

### 🧵 合成聚合

`taskflow(action="run_task", aggregate_deps=True)` 标记一个合成步骤，使其派发任务文本携带依赖步骤已记录的结果。该标志存储在步骤上，`build_task_with_dep_results(step, steps, results)` 按 `depends_on` 顺序追加 `## Upstream Results` 区块，每个依赖一个 `### {step_id}` 小节，将依赖的 `child_session_key` 与 flow 的 `{child_session_key, result, result_hash}` 记录相匹配；没有记录结果的依赖写入 `no result recorded` 占位符。由于聚合在每次派发或重试时都从稳定记录重新推导，已存储的步骤任务永不被改写；没有该标志时任务文本保持不变。完整行为见[长期任务 README](../long-running-tasks/README.zh.md)。

## ⚙️ 配置

| 旋钮 | 位置 | 默认值 | 作用 |
|------|------|--------|------|
| `goal_max_turns` | `config/features/agent_side/completion_judge.py` | `5` | goal loop 轮次安全网，含第一轮（续跑加成为主要预算限制） |
| 每次 spawn 的 `goal_max_turns` | `sessions_spawn` 参数 | `None` → 配置值 | 覆盖单次 spawn 的预算 |
| 每次 spawn 的 `run_timeout_seconds` | `sessions_spawn` 参数 / `SubagentConfig.run_timeout_seconds` | `600` 秒 | 该 run **及其子树**的墙钟上限：冻结在 run 上，后代被父级剩余预算封顶（1 秒快速失败下限）；父 run 非 OK 结束时级联 kill 存活的子孙 |
| `max_retries` | `config/features/agent_side/completion_judge.py` | `2` | TaskFlow resume 在阻塞步骤前重试 `FAILED` 判定的次数 |
| `default_functional_role` | `SubagentConfig` | `"executor"` | 提示与 `agent_id` 匹配都失败时的回退模式 |
| `roles_override_dir_name` | `SubagentConfig` | `"subagent_roles"` | 存放可选角色覆盖的工作区目录 |
| `max_spawn_depth` | `SubagentConfig` | `2` | 角色翻转为 `LEAF` 的深度（硬上限 `2`） |
| `verify_commands` | `config/features/agent_side/evidence_ledger.py` | test / lint / build / typecheck / format 命令族 | 自动记入验证证据的命令 |
| `result_text_caps` | `agent/tools/subagent/output_caps.py` | 原值 | 已配置的 serving model 输出预算 `W` 会把存储/投递/摘要/判别器/回读上限按 `W/8000` 缩放；未设置保持原值 |
| `role_profile_max_output` | `AGENT_CONFIG.subagent_models[role].max_output_tokens` | `8192` | 角色模型 profile 自己的输出上限（十进制字符串，最低 8K）；同时驱动子代理请求和结果文本上限，与 MAIN 环境预算无关 |
| `executor_max_iterations` | `config/features/agent_side/iteration_budget.py` | `150` | 执行者子代理的每回合模型调用预算（工具结果免费）；其他子代理角色保持 `explore_max_iterations=120`；`iteration_budget_sub` 默认 150，并钳制最终上限 |

## 🗺️ 测试地图

| 领域 | 测试 |
|------|------|
| 角色枚举与加载器 | `tests/agent/tools/subagent/types/test_functional_role.py`、`tests/agent/tools/subagent/roles/test_loader.py` |
| 角色驱动的 spawn 行为 | `tests/agent/tools/subagent/spawn/test_functional_role_integration.py`、`tests/agent/tools/subagent/spawn/test_system_prompt_role.py` |
| spawn 权限守卫 | `tests/agent/tools/subagent/test_spawn_privilege_guard.py` |
| 功能角色遏制 | `tests/agent/tools/subagent/test_spawn_role_containment.py` |
| 完成判别器与 drain | `tests/agent/tools/subagent/test_completion_judge.py`、`tests/agent/tools/subagent/test_completion_drain.py` |
| 父回合门禁 | `tests/agent/middlewares/test_completion_drain_gate.py` |
| 完成判别器 / 步骤证据 | `tests/agent/tools/subagent/test_completion_judge.py`、`tests/agent/tools/taskflow/test_evidence_collector.py`、`tests/agent/tools/taskflow/test_resume_with_judge.py` |
| 流程门禁 | `tests/agent/tools/taskflow/test_finish_gate.py` |
| 合成聚合 | `tests/agent/tools/taskflow/test_synthesize.py`、`tests/agent/tools/taskflow/test_synthesize_e2e.py` |

## ⚠️ 局限

- CompletionJudge 在判别器内部按设计失败开放：不可达或无法解析的模型以 `done` 终结。在 TaskFlow 步骤门，缺失 / `continue` / `drifted` 判定按 `COMPLETION_JUDGE["on_judge_error"]`（默认 `block`）处理，只有确定性硬矛盾才产生 `failed`。模型调用的可用性优先于严格性——卡死的判官绝不能困住一次运行。
- `goal_max_turns` 为 `1` 时子代理单轮运行，该次 spawn 不调用完成判别器。
- 调用期权限守卫为 `sessions_spawn` 兜底；`sessions_yield` 仅靠组装期剥离。
- 父回合门禁依据文本证据摘要及其 `FAIL` / `[stale]` 标记推理，而非结构化账本。
- `aggregate_deps` 拼接原始依赖结果——不做摘要，因此超大结果会撑大派发任务文本。
- 子上下文独立是设计上的固定行为：不存在继承父会话记录的模式。
- 子代理运行结束后，其 checkpoint 只保留最新：child thread 只留最新顶层 checkpoint 及其 writes，`tools:*` / `model:*` 命名空间被裁剪。删除主 session 会级联删除所有后代 run；启动 sweep 会删除根 session 已不存在的孤儿子树。
