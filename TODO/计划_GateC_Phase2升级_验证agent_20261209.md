# 计划：Gate C Phase 2 轻 fork 验证——调用方副本用工具实际核对证据

- 建档日期：2026-12-09（2026-12-11 修订：改用统一 `fork_agent(mode="light")`）
- 状态：**待执行**（Plan 3 的 Gate C 两阶段门已落地，Phase 2 当前是 raw LLM 调用，本计划升级为轻 fork 副本验证）
- 前置：
  - `计划_证据门纠正_主动对账_20261207.md`（CompletionJudge Phase 1 + handoff 统一）✅
  - `计划_GateC改造_flow级CompletionJudge_20261207.md`（Gate C 两阶段门 + 吸收 Gate E）✅
  - `计划_fork基础设施统一_20261209.md`（统一 `fork_agent()` 单函数 + mode 参数）✅
- 目标：Gate C Phase 2 从"raw LLM 看预计算文本做判断"升级为"轻 fork 调用方副本，用工具实际核对"。fork 继承调用方 system prompt（前缀缓存命中）+ state_register 引擎状态 + 全部工具，独立预算 10 轮，返回文本解析 PASS/FAIL。

---

## 0. 升级前后

| 维度 | 升级前（Plan 3 已落地） | 升级后（本计划） |
|---|---|---|
| Phase 2 机制 | taskflow_llm 单次 LLM 调用 | `fork_agent(mode="light")` 轻 fork 副本 |
| 能验证什么 | "文件改了 ✅"（文本判断） | "文件改了，且测试通过，且代码逻辑正确"（实际执行） |
| 能抓什么 | 撒谎（Phase 1 抓） | 撒谎 + 做错（做了但测试不过 / 逻辑错） |
| 上下文 | 只有 goal + results 文本 | task 文本（goal + results + Phase 1 结果）+ 继承 system prompt（cache hit） |
| 工具 | 无 | 全部（terminal/read_file/code_intel/...） |
| 预算 | 1 次 LLM 调用 | 10 迭代（bounded） |
| 独立性 | taskflow_llm 独立 | fork 是独立副本，有 Phase 1 事实不护短 |
| checkpointer | 不涉及 | 无（轻 fork 不写 checkpoints.db） |
| 清理 | 不需要 | 不需要（轻 fork 跑完即丢） |

## 1. 设计

```
Gate C Phase 2 触发（flow finish，Phase 1 无 hard_failures）
  │
  ├── fork_agent(mode="light", ...):
  │     session_id = creator_session_key        # 继承 state_register 引擎状态
  │     system_prompt = 调用方的 system prompt   # 前缀缓存命中
  │     task = 验证任务（goal + step results + Phase 1 结果）
  │     model = taskflow_llm
  │     max_iterations = 10
  │     lane = "background_review"
  │     → 无 checkpointer，不写 checkpoints.db
  │
  ├── fork 用工具验证：
  │     ├── terminal(pytest) → 跑测试
  │     ├── read_file(changed_file) → 读改过的文件
  │     ├── callers(symbol) / callees(symbol) → 看影响面
  │     ├── ast_grep_search(pattern) → 结构性检查
  │     └── search_files(pattern) → 文本搜索
  │
  ├── fork 返回 result_text，解析 verdict：
  │     {"verdict": "PASS"|"FAIL", "reason": "...", "failed_steps": [...]}
  │
  ├── PASS → Gate C 通过 → flow finish
  └── FAIL → Gate C 拒绝 → feedback 给调用方 → replan
```

### 为什么轻 fork 比 raw LLM 和 spawn reviewer 都好

| 维度 | raw LLM（当前） | spawn reviewer（已否决） | **轻 fork 副本** |
|---|---|---|---|
| 有工具 | ❌ | ✅ 但需扩展工具集 | ✅ 全部工具（get_agent_tools） |
| 有上下文 | ❌ 只有 goal 文本 | ❌ 需要传全部上下文 | ✅ task 文本注入 goal + results + Phase 1 |
| 前缀缓存 | ❌ 全新 prompt | ❌ 全新 prompt | ✅ 继承 system prompt → cache hit → 便宜 |
| 预算隔离 | ✅ | ✅ | ✅ 独立 max_iterations=10 |
| 独立性 | ✅ taskflow_llm 独立 | ✅ 独立角色 | ✅ 独立副本 + Phase 1 事实 |
| checkpointer | 不涉及 | 有（spawn 有 checkpoint） | 无（轻 fork 不落盘） |
| 清理 | 不需要 | 需要（spawn checkpoint） | 不需要（跑完即丢） |
| 新增角色 | 不需要 | 需要改 reviewer 定义 | 不需要 |
| 新增工具 | 不需要 | 需要 subagent_evidence | 不需要 |
| 能跑测试 | ❌ | ✅ | ✅ |
| 能读文件 | ❌ | ✅ | ✅ |
| 能用 code_intel | ❌ | 需要加到 CODE_INTEL_ROLES | ✅ 全部工具可用 |

### 为什么是轻 fork 而不是重 fork

| 维度 | 轻 fork | 重 fork |
|---|---|---|
| 有父对话上下文 | ❌ 只有 task 文本 | ✅ 完整历史 |
| 能跑工具 | ✅ 全部工具 | ✅ 全部工具 |
| 成本 | 低（~5K task tokens + cache hit） | 高（200K+ 历史） |
| 上下文窗口 | 充足（有空间跑工具） | 可能满了（历史占满） |
| 适合验证 | ✅ 验证只需要 goal + results + 工具 | ❌ 不需要完整对话历史 |
| checkpointer | 无 | 有（要清理） |

**选轻 fork**——验证只需要 goal + step results + Phase 1 结果（注入 task 文本）+ 工具，不需要父 agent 的完整对话历史。轻 fork 成本低、不落盘、跑完即丢。

## 2. 改动

### 2.1 `taskflow_finish.py` — Phase 2 改为轻 fork 验证

**文件**：`agent/tools/taskflow/tools/taskflow_finish.py`

替换 `_evidence_reconciliation_gate` 的 Phase 2 部分：

before（当前，Plan 3 已落地）：
```python
# Phase 2: LLM goal judgment (absorbs goal_satisfaction)
if not GOAL_GATE["enabled"]:
    return _EvidenceReconciliationOutcome()

goal = str(state.get("description") or "").strip()
if not goal or len(steps) < int(GOAL_GATE["min_steps"]):
    return _EvidenceReconciliationOutcome()

# ... build prompt ...
# single LLM call to taskflow_llm
response = await llm.ainvoke([...])
# parse GOAL_MET / GOAL_NOT_MET
```

after：
```python
# Phase 2: light fork verification with tools
if not GOAL_GATE["enabled"]:
    return _EvidenceReconciliationOutcome()

goal = str(state.get("description") or "").strip()
if not goal or len(steps) < int(GOAL_GATE["min_steps"]):
    return _EvidenceReconciliationOutcome()

# Fork the calling agent (light mode) to verify with tools
verdict = await _fork_verification(
    flow=flow,
    steps=steps,
    phase1_results=phase1_results,
    creator_session_key=creator_key,
)

if verdict is not None and "FAIL" in verdict.upper():
    return _EvidenceReconciliationOutcome(
        error=f"Error: Cannot finish: verification failed ({verdict}). "
              "Re-plan with taskflow(action='replan')."
    )

return _EvidenceReconciliationOutcome()
```

### 2.2 新增 `_fork_verification` 函数

在 `taskflow_finish.py` 或 `evidence_collector.py` 里：

```python
async def _fork_verification(
    flow: dict,
    steps: list[dict],
    phase1_results: dict,
    creator_session_key: str,
) -> str | None:
    """Light-fork the calling agent to verify the flow's work with tools.

    Uses fork_agent(mode="light") — no checkpointer, inherits the calling
    agent's system prompt (cache hit) and state_register (engine state).
    The fork gets a bounded verification budget and uses all tools.

    Returns None on PASS, or an error string on FAIL.
    Fail-open: any fork failure returns None (doesn't block the flow).
    """
    from pub.fork import fork_agent
    from agent.tools.taskflow.evidence_collector import format_verification_for_prompt
    from runtime.data_provider import get_prompt_data

    state = dict(flow.get("state") or {})
    goal = str(state.get("description") or "").strip()

    results = [
        record for record in (state.get("results") or [])
        if isinstance(record, dict) and str(record.get("result") or "").strip()
    ]
    joined = "\n---\n".join(
        f"[{record.get('step_id') or 'step'}] "
        f"{str(record.get('result'))[: int(GOAL_GATE['max_result_chars'])]}"
        for record in results
    )

    task = f"""## Verification Task

You are a FORK of the agent that orchestrated this flow. Your job is to
verify whether the collected work satisfies the goal — using your tools,
not just reading text.

Goal:
{goal}

Step Results:
{joined}

Phase 1 Fact-Check Results (system-computed):
{format_verification_for_prompt(phase1_results)}

## Verification Steps
1. Run the project's tests: `terminal(commands="pytest -q")` or equivalent
2. Read the changed files: `read_file(path="...")` for each file in the Phase 1 dirty_paths
3. Check impact: `callers(symbol="...")` for key functions that were modified
4. Verify edge cases mentioned in the goal

## Output
Return a JSON object:
{{"verdict": "PASS" | "FAIL", "reason": "<one sentence>", "failed_steps": ["step-1", ...]}}
"""

    try:
        from models import build_taskflow_llm

        # Resolve the calling agent's system prompt (cache hit)
        system_prompt = await get_prompt_data(creator_session_key)

        result = await fork_agent(
            mode="light",
            session_id=creator_session_key,       # inherit state_register
            system_prompt=system_prompt,          # cache hit
            task=task,
            model=build_taskflow_llm(),
            # tools=None → get_agent_tools() (all tools)
            max_iterations=int(GOAL_GATE.get("fork_max_turns", 10)),
            lane="background_review",
        )

        result_text = result.result_text
        if not result_text.strip():
            logger.warning("Gate C Phase 2 fork: no result, failing open")
            return None  # fail-open

        import json
        try:
            verdict_data = json.loads(result_text)
        except (json.JSONDecodeError, ValueError):
            # Not JSON — parse from text
            if "PASS" in result_text.upper():
                return None  # pass
            if "FAIL" in result_text.upper():
                return f"verification failed: {result_text[:300]}"
            return None  # fail-open

        verdict = str(verdict_data.get("verdict", "")).upper()
        reason = str(verdict_data.get("reason", ""))
        failed = verdict_data.get("failed_steps", [])

        if verdict == "FAIL":
            logger.info("Gate C Phase 2 fork rejected: {}", reason[:200])
            return f"verification failed: {reason} (failed_steps: {failed})"
        return None  # PASS

    except Exception as exc:
        logger.warning("Gate C Phase 2 fork failed (fail-open): {}", exc)
        return None  # fail-open — a fork failure doesn't block the flow
```

### 2.3 system prompt 解析

轻 fork 需要调用方的 system prompt 来命中前缀缓存。通过 `runtime.data_provider.get_prompt_data(session_key)` 获取——这是 `workspace` / `context_engine` 向 `agent` 提供数据的依赖反转缝，不需要直接 import `workspace`。

如果 `get_prompt_data` 在 fork 调用上下文里不可用（例如非 server 环境），fallback 到 `workspace.prompt_builder.build_system_prompt()` 直接构建。

### 2.4 配置

**文件**：`config/features/agent_side/goal_gate.py`

新增 fork 相关配置：

```python
class GoalGateConfig(TypedDict):
    enabled: bool
    min_steps: int
    max_result_chars: int
    # Light fork verification (Phase 2 upgrade)
    fork_max_turns: int       # fork 的迭代预算，默认 10

GOAL_GATE: GoalGateConfig = {
    "enabled": True,
    "min_steps": 3,
    "max_result_chars": 4000,
    "fork_max_turns": 10,
}
```

注意：轻 fork 没有超时参数——`fork_agent(mode="light")` 的 `max_iterations` 是唯一预算约束。10 轮 × ~3s/轮 ≈ 30s，在 flow finish 的可接受延迟内。如果需要硬超时，可以在 `fork_agent` 里加 `timeout` 参数，但当前不需要。

### 2.5 fail-open 语义

| 场景 | 行为 |
|---|---|
| fork 成功返回 PASS | Gate C 通过 |
| fork 成功返回 FAIL | Gate C 拒绝 + feedback |
| fork 异常/crash | **fail-open**：Gate C 通过 |
| fork 预算耗尽（10 轮没给结论） | **fail-open**：Gate C 通过 + warning 日志 |

**fail-open 理由**：fork 是 Phase 2 的升级，不是安全门。Phase 1 的确定性检查（hard_failures）才是安全门——它不 fail-open。fork 坏了不能比升级前更严格（升级前 raw LLM 也是 fail-open）。

### 2.6 Phase 1 结果传递给 fork

Phase 1 的 `phase1_results` dict 已经在 `_evidence_reconciliation_gate` 里构建好。fork 的 task 文本里通过 `format_verification_for_prompt(phase1_results)` 注入——fork 能看到四项检查的 ✅/❌/⚠️ 结果，不用自己重跑 Phase 1。

## 3. 不改的

| 项 | 理由 |
|---|---|
| Phase 1 确定性检查 | 已落地，不改——hard_failures 在 fork 之前拒绝 |
| CompletionJudge（spawn 级） | 不改——每 spawn 一次 fork 成本 hold 不住 |
| reviewer 角色 | 不改——不用于验证 |
| `subagent_evidence` 工具 | 不建——fork 继承全部工具，有 sessions_messages + read_file |
| VERIFY todo | 不改——VERIFY todo 是 todolist 级，和 Gate C（flow 级）不同层 |

## 4. 删掉的（从之前的方案）

| 项 | 理由 |
|---|---|
| spawn reviewer 子 agent | 轻 fork 副本更好（继承 system prompt + 全部工具 + cache hit + 不落盘） |
| `spawn_subagent_direct` 调用 | 改用统一 `fork_agent(mode="light")` |
| `output_schema` 参数 | `fork_agent` 不支持 structured output schema——从 result_text 解析 JSON |
| `functional_role_hint` | 轻 fork 用调用方 system prompt，不需要角色提示 |
| `run_timeout_seconds` | 轻 fork 只用 `max_iterations` 预算约束 |
| `subagent_evidence` 工具 | fork 有全部工具 |
| reviewer 角色工具集扩展 | 不需要 |
| 30 轮验证预算 | fork 只需 10 轮（有 cache hit + Phase 1 结果） |
| structured output 复杂 schema | 简化为从文本解析 {verdict, reason, failed_steps} |

## 5. 改动文件

| 文件 | 动作 |
|---|---|
| `agent/tools/taskflow/tools/taskflow_finish.py` | Phase 2 从 raw LLM 改为 `_fork_verification` → `fork_agent(mode="light")` |
| `config/features/agent_side/goal_gate.py` | 新增 `fork_max_turns` 配置（删掉旧 `fork_timeout_seconds`） |
| `pub/fork.py` | 前置依赖（`计划_fork基础设施统一` 已建） |

## 6. 验证

```bash
# Phase 1 仍然在（hard_failures 短路）
grep -n "hard_failures\|Phase 1" agent/tools/taskflow/tools/taskflow_finish.py

# Phase 2 改为轻 fork
grep -n "_fork_verification\|fork_agent" agent/tools/taskflow/tools/taskflow_finish.py

# 配置
python -c "
from config.features import GOAL_GATE
print('fork_max_turns:', GOAL_GATE.get('fork_max_turns'))
"

# fail-open 验证
grep -n "fail.open\|fail_open" agent/tools/taskflow/tools/taskflow_finish.py

# fork_agent 可 import
python -c "from pub.fork import fork_agent; print('fork_agent importable')"
```

## 7. 风险

| 风险 | 缓解 |
|---|---|
| fork 成本（10 轮 LLM） | 前缀缓存命中（继承调用方 system prompt）→ 比全新 spawn 便宜；Phase 1 hard_failures 短路避免不必要的 fork |
| fork 判断不准 | Phase 1 确定性检查是安全网；fork 是升级层，坏了不比升级前差（fail-open） |
| fork 和调用方护短 | fork 有 Phase 1 事实（✅/❌）注入 task 文本，不是盲信调用方 |
| flow finish 延迟增加 | fork 10 轮 × ~3s/轮 = ~30s，可接受（用户已经在等 flow finish） |
| system prompt 解析失败 | fallback 到 `workspace.prompt_builder.build_system_prompt()` 直接构建 |
| JSON 解析失败 | 文本回退解析（含 PASS → 通过，含 FAIL → 拒绝，否则 fail-open） |
