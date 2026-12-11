# 计划：Gate C Phase 2 升级——spawn 验证 agent 用工具实际核对证据

- 建档日期：2026-12-09
- 状态：**后续升级**（待 `计划_GateC改造_flow级CompletionJudge` 落地后再执行）
- 前置：
  - `计划_证据门纠正_主动对账_20261207.md`（CompletionJudge 第一级 + handoff 统一）
  - ~~`计划_GateC改造_flow级CompletionJudge_20261207.md`~~（已完成并删除：Gate C 两阶段门 + 吸收 Gate E 为 Phase 2，配置 `GOAL_GATE`→`EVIDENCE_RECONCILIATION`）
- 目标：Gate C Phase 2 从"LLM 看预计算结果做判断"升级为"spawn 验证 agent 用工具实际核对"。30 轮预算 + 耗尽后 1 轮强制收尾（拦截工具调用逼 agent 直接给结论）+ structured output 拿结构化报告
- 非目标：不改 CompletionJudge（spawn 级保持第一级预计算 + LLM，每 subagent spawn agent 成本 hold 不住）

---

## 0. 升级前后的 Gate C Phase 2

| 维度 | 升级前（Gate C 改造计划） | 升级后（本计划） |
|---|---|---|
| Phase 2 机制 | LLM 调用，看聚合结果 + Phase 1 ✅/❌ | spawn 验证 agent，有 read_file / web_fetch / terminal 工具 |
| 能验证什么 | "文件改了 ✅"（存在性） | "文件改了，且代码逻辑正确"（内容正确性） |
| 能抓什么 | 撒谎（声称做了但没做） | 撒谎 + 做错（做了但内容不对） |
| 成本 | 一次 LLM 调用 | 一次 agent spawn（有工具调用） |
| 频率 | 每个 flow finish 1 次 | 同——每个 flow finish 1 次 |

---

## 1. 升级理由

### 第一级（预计算四项检查）的局限

第一级只能做**存在性验证**：

| 声明 | 第一级检查 | 能抓？ |
|---|---|---|
| "modified parser.py to handle new format" | shadow git 确认 parser.py 在 dirty_paths ✅ | 撒谎（没改）❌ 能抓；改错了 ✅ 不能抓 |
| "fetched data from https://api.example.com" | trajectory 确认 web_fetch 调用存在 ✅ | 没调 ❌ 能抓；调了但理解错了 ✅ 不能抓 |
| "ran pytest, all pass" | evidence ledger / trajectory 确认 pytest 跑了 exit 0 ✅ | 没跑 ❌ 能抓；跑了但测试太浅 ✅ 不能抓 |

### 第二级（验证 agent）补的缺口

验证 agent 拿着 handoff 的 success_steps，**用工具实际核对内容**：

| 声明 | 验证 agent 做什么 | 能抓 |
|---|---|---|
| "modified parser.py to handle new format" | `read_file("parser.py")` 读代码，看是否真的 handle new format | 改错了 ✅ |
| "fetched data from https://api.example.com" | `web_fetch("https://api.example.com")` 取数据，看返回是否和描述一致 | 数据理解错了 ✅ |
| "ran pytest, all pass" | `terminal("pytest tests/test_parser.py -v")` 重跑，看输出 | 测试太浅 ✅ |

### 为什么只在 flow 级做

| 级别 | 每 flow agent spawn 数 | 成本 |
|---|---|---|
| Spawn 级（CompletionJudge） | 10 步 = 10 个验证 agent | ❌ 爆炸 |
| Flow 级（Gate C Phase 2） | 10 步 = **1 个**验证 agent | ✅ 可控 |

---

## 2. 实现

### 2.1 验证 agent 的 spawn

在 Gate C Phase 1（确定性四项检查 + 回归重放）通过后，spawn 验证 agent：

**Structured output schema**——用 `output_schema` 强制 agent 最终输出结构化 JSON：

```python
VERIFICATION_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "verified": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Claims verified as correct, with what was checked"
        },
        "failed": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Claims verified as incorrect, with the specific issue found"
        },
        "unverified": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Claims that could not be verified (ran out of turns)"
        },
        "verdict": {
            "type": "string",
            "enum": ["PASS", "FAIL"],
            "description": "Overall verification verdict"
        },
        "reason": {
            "type": "string",
            "description": "One-line summary of the verdict"
        }
    },
    "required": ["verdict", "reason"]
}
```

**Spawn 调用**：

```python
async def _phase2_verification_agent(
    flow: dict,
    steps: list[dict],
    phase1_results: dict,
) -> str | None:
    """Phase 2: spawn 验证 agent 用工具实际核对全部 step 的 handoff。"""
    goal = str((flow.get("state") or {}).get("description") or "")
    if not goal:
        return None  # 无 goal，跳过 Phase 2

    # 聚合全部 step 的 handoff
    all_claims = []
    for step in steps:
        run = get_run_by_child_session_key(step.get("child_session_key", ""))
        if run and run.handoff:
            all_claims.extend(run.handoff.get("success_steps", []))

    claims_text = "\n".join(f"- {c}" for c in all_claims)
    phase1_text = format_phase1_results(phase1_results)

    verification_task = f"""You are a verification agent. Use tools to actually verify the following work claims — do not just read the descriptions. Call read_file to read code, web_fetch to fetch data, terminal to re-run verification commands.

## Goal
{goal}

## Work Claims (handoff success_steps)
{claims_text}

## Phase 1 Check Results (pre-computed by system)
{phase1_text}

## Verification Instructions
For each claim, use tools to verify the actual content:
1. Claim says file was modified → call read_file to read the file and check whether the code actually does what is claimed
2. Claim says data was fetched → call web_fetch to fetch the URL and check whether the returned data matches the description
3. Claim says verification was run → call terminal to re-run the command and check whether the output matches

Your final output must be structured JSON: verdict (PASS/FAIL), verified claims, failed claims, unverified claims, and reason.
"""

    from agent.tools.subagent import spawn_subagent_direct
    result = await spawn_subagent_direct(
        task=verification_task,
        functional_role_hint="reviewer",
        requester_session_key=creator_session_key,
        # goal_max_turns 和 iteration_budget 不单独设置——复用 reviewer 角色的默认值：
        #   goal_max_turns = COMPLETION_JUDGE["goal_max_turns"] = 5
        #   iteration_budget = ITERATION_BUDGET["worker_max_iterations"] = 60
        output_schema=VERIFICATION_OUTPUT_SCHEMA,  # structured output 强制 JSON
        sandbox_policy_override="required",         # 沙箱强制
    )

    # 解析结构化结果——output_schema 保证 agent 最终输出是 JSON
    structured = getattr(result, "structured_result", None)
    if structured:
        return _evaluate_verification(structured)

    # structured output 未生效（provider 降级）→ 尝试从 result_text 解析 JSON
    report = parse_verification_report(result.result_text)
    if report:
        return _evaluate_verification(report)

    # 完全无法解析 → fail-open
    logger.warning("Gate C Phase 2: verification result unparseable, fail-open")
    return None


def _evaluate_verification(report: dict) -> str | None:
    """根据验证 agent 的结构化报告决定 PASS/FAIL。"""
    verdict = str(report.get("verdict", "")).upper()
    if verdict == "FAIL":
        failed = report.get("failed", [])
        reason = report.get("reason", "")
        failed_text = "\n".join(f"  - {f}" for f in failed) if failed else ""
        return (
            f"Error: verification agent found issues:\n{failed_text}\n"
            f"Reason: {reason}"
        )
    return None  # PASS 或无 verdict → 放行
```

### 2.2 验证 agent 的工具权限与沙箱强制

验证 agent 用 `functional_role="reviewer"` 角色，但需要扩展工具集——当前 reviewer 只有 `read_file` + `terminal`，验证 agent 还需要 `python_repl` + `web_fetch` + `web_search`。

**工具集扩展**：

| 工具 | reviewer 现有？ | 验证 agent 需要？ | 沙箱强制 |
|---|---|---|---|
| read_file | ✅ | ✅ | 只读，无需沙箱 |
| terminal | ✅ | ✅ | ✅ `SandboxGuardMixin` 强制 |
| python_repl | ❌ | ✅ 写测试脚本 + 跑验证 | ✅ 需要新增 + `SandboxGuardMixin` 强制 |
| web_fetch | ❌ | ✅ 验证数据来源 | 只读，无需沙箱 |
| web_search | ❌ | ✅ 搜索验证信息 | 只读，无需沙箱 |
| code_intel | ❌ | ✅ 快速定位代码（callers/callees/impact/path） | 只读，无需沙箱 |

**reviewer 角色 AGENTS.md 扩展**：

```yaml
# agent/tools/subagent/roles/definitions/reviewer/AGENTS.md
---
name: reviewer
description: "Read-only code reviewer and verification agent"
model_tier: auxiliary
tools:
  - read_file
  - terminal
  - python_repl       # 新增：写测试脚本 + 跑验证
  - web_fetch         # 新增：验证数据来源
  - web_search        # 新增：搜索验证信息
  - code_intel        # 新增：快速定位代码（callers/callees/impact/path/explore）
  - share_finding
  - peers_findings
---
```

**沙箱强制——已有机制，无需新增代码**：

`SandboxGuardMixin`（`agent/tools/pub_base/sandbox_guard.py`）已经强制：
```python
# SandboxGuardMixin._deny_sandbox_bypass
# caller_scope != "main"（子 agent）+ sandbox=False → 直接拒绝

# 验证 agent 是子 agent（caller_scope="subagent"）
# → 它无法绕过沙箱
# → terminal 和 python_repl 的所有调用都在沙箱内执行
```

验证 agent 尝试 `sandbox=False` 时被 `SandboxGuardMixin` 拦截：

```
agent: terminal("pytest tests/", sandbox=False)
  → SandboxGuardMixin: caller_scope="subagent" + sandbox=False → DENIED
  → ToolException: "sandbox bypass denied for subagent"
  → agent 被迫用 sandbox=True
```

**额外保障——spawn 时 stamp `SANDBOX_POLICY=required`**：

```python
# spawn 验证 agent 时，强制 sandbox policy = required
result = await spawn_subagent_direct(
    task=verification_task,
    functional_role_hint="reviewer",
    requester_session_key=creator_session_key,
    goal_max_turns=30,
    output_schema=VERIFICATION_OUTPUT_SCHEMA,
    # 额外保障：即使 SandboxGuardMixin 的 caller_scope 检查被绕过，
    # SANDBOX_POLICY=required 也会拒绝 sandbox=False
    sandbox_policy_override="required",
)
```

`SANDBOX_POLICY=required` 时，`SandboxGuardMixin._deny_sandbox_bypass` 检查：
```python
# policy == REQUIRED + sandbox=False → DENIED（不管 caller_scope 是什么）
if policy == SandboxPolicy.REQUIRED and not sandbox:
    raise ToolException("sandbox required by policy")
```

**沙箱内能做什么**：

| 操作 | 沙箱内允许？ | 验证 agent 用途 |
|---|---|---|
| 读文件（read_file） | ✅ | 读代码核对修改 |
| 跑 git diff / git log | ✅ | 看改了什么 |
| 跑 pytest / ruff / mypy | ✅ | 重跑验证命令 |
| 写临时测试脚本（python_repl） | ✅ 沙箱内写临时目录 | 写针对性测试 |
| 写项目文件（write_file） | ❌ 工具不在白名单 | 验证 agent 不应该改代码 |
| 编辑项目文件（edit_file） | ❌ 工具不在白名单 | 同上 |
| 删除文件 | ❌ 工具不在白名单 | 同上 |
| 网络请求（web_fetch） | ✅ | 验证数据来源 |
| 写文件到项目目录（terminal/python_repl） | ❌ 沙箱阻止 | 沙箱的写保护 |

### 2.3 预算 + 续跑强制收尾轮

**不单独设置预算**——复用 reviewer 角色的默认值，和普通 reviewer subagent 一致：

| 预算 | 值 | 来源 |
|---|---|---|
| goal_max_turns | 5 | `COMPLETION_JUDGE["goal_max_turns"]` 默认值 |
| iteration_budget | 60 | `ITERATION_BUDGET["worker_max_iterations"]`（reviewer 角色自动获得） |

每轮可调多个工具，5 轮 × 每轮 3-5 次工具调用 ≈ 15-25 次工具调用。对验证场景（read 3-4 文件 + fetch 1-2 URL + terminal 1-2 次 + python_repl 1-2 次）足够。

**goal_max_turns 耗尽后的续跑强制收尾轮**——和 todolist 的 PlanContinuationEnforcer 同一个原理：goal loop 退出后（BUDGET_EXHAUSTED），续跑机制注入一条 directive 开启新 turn。

```
goal loop 30 轮耗尽 → BUDGET_EXHAUSTED → goal loop 退出
  ↓
续跑机制（after_agent 中间件）检测到 BUDGET_EXHAUSTED
  ↓
注入 HumanMessage: "Tools are unavailable. Give your final verdict now."
+ 设置 StateKey.FORCED_CONCLUSION = True（中间件据此拦截工具）
  ↓
新 turn 开始（不在 goal_max_turns 内）
  ↓
agent 尝试调工具 → 中间件拦截 → "Tools are unavailable"
  → agent 放弃调工具 → 输出 structured JSON
  ↓
after_agent 中间件检测到 agent 输出了纯文本（无 tool_calls）→ DONE
清除 StateKey.FORCED_CONCLUSION
```

**和 PlanContinuationEnforcer 的对应**：

| 维度 | PlanContinuationEnforcer | 强制收尾续跑 |
|---|---|---|
| 触发 | after_agent：agent 回合结束、有未完成 todo | after_agent：goal loop BUDGET_EXHAUSTED 退出 |
| 注入 | HumanMessage "继续未完成的工作" | HumanMessage "Tools unavailable, give final verdict" |
| 新 turn | 是（续跑 turn） | 是（强制收尾 turn） |
| 有界 | max_continuation_turns=15 上限 | 只有 1 次（不循环） |
| 中间件拦截 | 无 | 工具调用拦截（FORCED_CONCLUSION state） |

**实现**：

```python
# agent/tools/subagent/spawn/lifecycle.py

# goal loop 退出时返回 BUDGET_EXHAUSTED（不改 goal loop 内部逻辑）
if turns_used >= goal_max_turns:
    return result_text, RunOutcome(
        status=RunOutcomeStatus.BUDGET_EXHAUSTED,
        error="goal_loop_budget_exhausted",
    )

# 续跑强制收尾——在 goal loop 退出后、run finalization 前
# 检测 BUDGET_EXHAUSTED + 是验证 agent → 注入强制收尾 turn
async def _forced_conclusion_turn(
    run: SubagentRunRecord,
    result_text: str,
    invoke: Callable,
) -> str:
    """One forced-conclusion turn after budget exhaustion. Tools blocked by middleware."""
    from runtime import StateKey, state_register_mem
    from langchain_core.messages import HumanMessage

    # 标记强制收尾——中间件据此拦截工具调用
    state_register_mem.set_state(run.child_session_key, StateKey.FORCED_CONCLUSION, True)

    forced_directive = HumanMessage(
        content=(
            "Tools are no longer available. "
            "Do not attempt to call any tools. "
            "Give your final verdict now based on what you have verified so far. "
            "Output the structured JSON report: verdict (PASS/FAIL), "
            "verified claims, failed claims, unverified claims, and reason."
        ),
        metadata={"internal": True, "provenance": "forced_conclusion"},
    )

    agent_result = await invoke([forced_directive])
    result_text = _extract_result_text(agent_result)

    # 清除标记
    state_register_mem.delete_state(run.child_session_key, StateKey.FORCED_CONCLUSION)

    return result_text
```

**调用点**——在 lifecycle.py 的 run 生命周期中，goal loop 退出后：

```python
# lifecycle.py run lifecycle
result_text, outcome = await run_goal_loop(...)

# goal loop 耗尽 → 续跑强制收尾（仅一次）
if outcome and outcome.status == RunOutcomeStatus.BUDGET_EXHAUSTED:
    result_text = await _forced_conclusion_turn(run, result_text, invoke)
    # 强制收尾后的 result_text 包含 structured JSON 报告
```

**为什么不在 goal loop 内部做**：续跑 turn 和 goal loop 的 30 轮是**不同性质**的 turn——goal loop 的 30 轮是"验证工作轮"（agent 调工具做核对），续跑 turn 是"强制收尾轮"（工具被拦截，agent 只输出结论）。把它放在 goal loop 外面，goal loop 逻辑不变，续跑是一个独立的 post-goal-loop 步骤。

### 2.4 强制收尾轮的工具拦截实现

**关键设计：不摘工具绑定，用中间件拦截——保持前缀缓存。**

| 方式 | 做法 | 前缀缓存 | 选择 |
|---|---|---|---|
| ❌ 摘工具 | `disable_tools=True` / 移除 tool bindings | **破坏**——系统提示词变了（工具定义消失），provider 缓存的前缀哈希失效 | 不用 |
| ✅ 中间件拦截 | 工具绑定不变，中间件拦截工具调用请求返回错误消息 | **保持**——系统提示词 + 工具定义不变，前缀哈希不变 | **采用** |

**为什么摘工具破坏前缀缓存**：provider 缓存的是 `[system_prompt + tool_definitions + message_history]` 的前缀哈希。如果强制收尾轮移除工具绑定，`tool_definitions` 变了 → 前缀哈希变 → 缓存 miss → 这次 LLM 调用全量重算（贵）。中间件拦截不改变 tool_definitions → 前缀哈希不变 → 缓存命中（便宜）。

**中间件拦截实现**：

在 `safe_tool_node.py` 或 `tool_guardrails` 中间件中，检测当前是否处于强制收尾轮（通过 state register 标记），如果是，所有工具调用请求返回拦截消息：

```python
# state register 标记强制收尾轮
state_register_mem.set_state(child_session_key, StateKey.FORCED_CONCLUSION, True)

# safe_tool_node.py 或 tool_guardrails 中间件
_FORCED_CONCLUSION_TOOL_BLOCK = (
    "Tools are unavailable in the forced-conclusion turn. "
    "Give your final structured verdict now."
)

def _is_forced_conclusion_turn(state) -> bool:
    """Check if the current turn is the forced-conclusion turn."""
    session_id = state.get("session_id", "") if isinstance(state, dict) else ""
    if not session_id:
        return False
    return bool(state_register_mem.get_state(session_id, StateKey.FORCED_CONCLUSION, False))

# 工具调用拦截——在工具执行前检查
if _is_forced_conclusion_turn(state):
    # 不执行工具，直接返回拦截消息
    return ToolMessage(
        content=_FORCED_CONCLUSION_TOOL_BLOCK,
        name=tool_name,
        tool_call_id=call_id,
        status="error",
    )
```

**agent 在强制收尾轮的行为**：

```
agent 收到 "Tools are unavailable. Give your final verdict now."
  → agent 可能尝试调 read_file（习惯性）
  → 中间件拦截 → 返回 "Tools are unavailable in the forced-conclusion turn."
  → agent 尝试调 terminal
  → 中间件拦截 → 返回同样的消息
  → agent 放弃调工具 → 输出 structured JSON 报告
```

每次工具调用尝试都被拦截，agent 2-3 次后放弃，直接输出 JSON。工具绑定全程不变——provider 看到的 system_prompt + tool_definitions 和前 30 轮完全一致，前缀缓存命中。

### 2.4 structured output 如何工作

`output_schema` 通过 `child_agent_factory` 的结构化输出降级梯队实现：

| 级别 | 机制 | 约束力 |
|---|---|---|
| Level 0 | provider 原生 structured output（`response_format`） | 最强——provider 保证 JSON 格式 |
| Level 1 | `json_object` 模式 + prompt 中保留 schema + 本地校验 | 中——model 输出 JSON 但可能不符合 schema |
| Level 2 | Level 1 + thinking off | 弱——进一步降级 |

验证 agent 最终输出时（正常结束或强制收尾轮），structured output 约束触发——model 输出匹配 `VERIFICATION_OUTPUT_SCHEMA` 的 JSON。Gate C 拿到 `structured_result`（已验证的 dict）直接用，不需要从文本解析 JSON。

### 2.5 fail-open 与异常处理

| 场景 | 处理 |
|---|---|
| 验证 agent 正常完成 → structured_result 有 verdict | PASS/FAIL 按 verdict |
| 16 轮耗尽 → 强制收尾轮 → structured_result 有 verdict | 用强制收尾的 verdict（可能含 unverified） |
| 强制收尾轮输出无 verdict | fail-open，记录 `verification_incomplete` |
| structured output 降级 → 从 result_text 解析 JSON | 能解析则用，不能则 fail-open |
| spawn 失败 / 超时 / agent 崩溃 | fail-open |
| Phase 1 硬性失败 | 不 spawn agent，直接拒绝 |

### 2.6 Phase 1 硬性失败时不 spawn

```
Gate C
  ├── Phase 1（确定性）
  │     硬性失败 → 拒绝（不 spawn agent）
  │     全通过 → 继续
  │
  └── Phase 2（验证 agent）
        有 goal + steps >= min_steps → spawn 验证 agent（16 轮 + 强制收尾）
        agent 用工具核对 → structured output JSON 报告
        verdict=FAIL → 拒绝
        verdict=PASS → 通过
        无 verdict / spawn 失败 → fail-open 通过
```

---

## 3. 成本控制

| 维度 | 值 |
|---|---|
| 每 flow spawn 数 | 1（验证 agent） |
| agent goal_max_turns | 复用 `COMPLETION_JUDGE["goal_max_turns"]` 默认值（5），不单独设置——和普通 reviewer subagent 一致 |
| agent iteration_budget | 复用 `ITERATION_BUDGET["worker_max_iterations"]`（60）——reviewer 角色自动获得，不单独设置 |
| 工具调用 | read_file / code_intel / web_fetch / web_search / terminal / python_repl（只读 + 沙箱强制） |
| 工具调用 | read_file / web_fetch / terminal（只读，不写） |
| structured output | `output_schema` 强制 JSON 报告（provider 原生或降级） |
| 触发条件 | flow 有 goal + steps >= min_steps + Phase 1 全通过 |
| 不触发 | 无 goal / 小 flow / Phase 1 硬性失败 |

典型成本：验证 agent 复用 reviewer 默认预算（goal_max_turns=5 + iteration_budget=60），和普通 reviewer subagent 成本一致。5 轮足够调 15-25 次工具。强制收尾轮不调工具只输出，成本 = 一次 LLM 调用。

---

## 4. 文件改动

| 文件 | 改动 |
|---|---|
| `agent/tools/taskflow/tools/taskflow_finish.py` | Gate C Phase 2 从 LLM 调用改为 `_phase2_verification_agent()`（spawn 验证 agent + structured output） |
| `agent/tools/taskflow/evidence_collector.py` | 新增 `format_phase1_results()` + `_evaluate_verification()` + `VERIFICATION_OUTPUT_SCHEMA` 常量 |
| `agent/tools/subagent/spawn/lifecycle.py` | 新增 `_forced_conclusion_turn()`：goal loop 退出后检测 BUDGET_EXHAUSTED → 注入续跑 turn（directive + FORCED_CONCLUSION state）；goal loop 内部逻辑不改 |
| `agent/safe_tool_node.py` | 工具拦截：检测 `StateKey.FORCED_CONCLUSION` → 工具调用返回 "Tools are unavailable. Give your final verdict now."（不摘工具绑定，保持前缀缓存） |
| `runtime/session/state_keys.py` | 新增 `StateKey.FORCED_CONCLUSION` |
| `agent/tools/subagent/roles/definitions/reviewer/AGENTS.md` | 工具白名单新增 `python_repl` + `web_fetch` + `web_search` |

### 不改

| 文件 | 理由 |
|---|---|
| CompletionJudge（`spawn/completion_judge.py`） | spawn 级保持第一级预计算 + LLM，不 spawn agent |
| `verify_step_evidence()` 等四项检查函数 | Phase 1 逻辑不变 |
| `spawn_subagent_direct` | 复用现有 spawn + `output_schema` 机制 |
| `child_agent_factory.py` | 复用现有 structured output 降级梯队 |

---

## 5. 验证

```bash
# 1. 单元测试
uv run --no-sync pytest tests/agent/tools/taskflow/test_taskflow_finish.py -q -k "phase2 or verification_agent"
uv run --no-sync pytest tests/agent/tools/subagent/test_lifecycle.py -q -k "forced_conclusion or budget_exhausted"

# 2. 手动验证
# a. 10-step flow completes → Phase 1 passes → spawn verification agent (30-turn budget)
# b. verification agent finishes in 8 turns → structured output JSON → verdict=PASS → flow passes
# c. verification agent exhausts 30 turns → forced conclusion turn (tools blocked) → structured output JSON (with unverified) → judge by verdict
# d. verification agent finds issues → verdict=FAIL + failed list → flow rejected
# e. agent tries to call tools in forced conclusion turn → middleware blocks → "Tools are unavailable" → agent gives JSON
# f. Phase 1 hard failure → no agent spawn, direct reject
# g. spawn failure → fail-open pass
# h. structured output degradation → parse JSON from result_text → use if parseable
# i. forced conclusion output has unverified field → recorded but judged by verdict
```

---

## 6. 风险

| 风险 | 缓解 |
|---|---|
| 30 轮 + 强制收尾成本高 | 每 flow 只 spawn 1 次；reviewer 角色限制为只读工具；强制收尾轮工具拦截不调工具只输出 |
| 验证 agent 30 轮还在调工具不想停 | 强制收尾轮注入"Tools are unavailable" + 中间件拦截每次工具调用 → agent 放弃调工具 → 输出 JSON |
| agent 在强制收尾轮反复尝试调工具 | 中间件每次返回拦截消息；agent 尝试 2-3 次后放弃；强制收尾只有一次机会不循环 |
| structured output 降级导致无 JSON | 从 result_text 解析 JSON；解析失败 → fail-open |
| 强制收尾轮也输出不了结构化结果 | fail-open，记录 `verification_incomplete` |
| 验证 agent 自己也需要验证 | 验证 agent 过 CompletionJudge（spawn 级第一级）；其 handoff 记录在 run registry |
| 强制收尾轮是通用改进——影响所有 subagent | 注入的指令是通用的"给最终结论"；对非验证 agent 也是合理的——预算耗尽时应该总结而非被截断 |
| `unverified` 列表很长（16 轮没验证完） | `unverified` 记录在 flow state 中供审计；verdict 仍由 agent 的最佳判断决定（PASS/FAIL） |

