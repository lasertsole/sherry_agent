# 计划：subagent 上下文窗口 200K 下限 + main agent 窗口不得小于 subagent

- 建档日期：2026-12-09
- 状态：**待执行**
- 目标 1：200K 上下文窗口下限对所有角色 subagent 生效
- 目标 2：main agent 的上下文窗口 ≥ 任何 subagent 的上下文窗口；main agent 的输出窗口 ≥ 任何 subagent 的输出窗口
- 非目标：不改各角色的 max_output_tokens 默认值（8K 业务下限已有）

---

## 0. 现状

### 200K 上下文窗口下限

| 配置 | 值 | 谁检查 | subagent 生效？ |
|---|---|---|---|
| `MIN_REQUIRED_MAX_TOKEN = 200_000` | `config/features/agent_side/token_guard.py` | `assert_max_token_valid()` | ⚠️ 只检查 4 个 key |
| `_CONTEXT_WINDOW_KEYS` | `MAIN_LLM`, `AUXILIARY_LLM`, `TASKFLOW_LLM`, `COMPRESSION_LLM` | `_ensure_context_window_floor()` | ❌ **不含 executor/researcher/reviewer/librarian** |

**缺口**：`_CONTEXT_WINDOW_KEYS` 只有 4 个 key——不含 `EXECUTOR_LLM_MAX_TOKEN`、`RESEARCHER_LLM_MAX_TOKEN`、`REVIEWER_LLM_MAX_TOKEN`、`LIBRARIAN_LLM_MAX_TOKEN`。这些角色的 context window 没有被 200K 下限检查。

### main agent vs subagent 窗口大小

| 维度 | 当前检查 | 缺口 |
|---|---|---|
| main context_window ≥ subagent context_window | ❌ 无检查 | subagent 可能配比 main 更大的 context window |
| main max_output ≥ subagent max_output | ❌ 无检查 | subagent 可能配比 main 更大的 output window |

### 各角色的 context_window / max_output

| 角色 | MAX_TOKEN 配置 key | 默认值 | 200K 下限检查？ |
|---|---|---|---|
| main | MAIN_LLM_MAX_TOKEN | 200000 | ✅ |
| auxiliary | AUXILIARY_LLM_MAX_TOKEN | 200000 | ✅ |
| taskflow | TASKFLOW_LLM_MAX_TOKEN | 200000 | ✅ |
| compression | COMPRESSION_LLM_MAX_TOKEN | 200000 | ✅ |
| executor | EXECUTOR_LLM_MAX_TOKEN | 200000 | ❌ |
| researcher | RESEARCHER_LLM_MAX_TOKEN | 200000 | ❌ |
| reviewer | REVIEWER_LLM_MAX_TOKEN | 200000 | ❌ |
| librarian | LIBRARIAN_LLM_MAX_TOKEN | 200000 | ❌ |

所有默认值都是 200000，但如果用户改了 `.models` 配置文件把某个角色调低（如 100000），当前不会被拦截。

---

## 1. 200K 下限扩展到全部角色

### 1.1 扩展 _CONTEXT_WINDOW_KEYS

```python
# config/models_settings.py

_CONTEXT_WINDOW_KEYS: tuple[str, ...] = (
    "MAIN_LLM_MAX_TOKEN",
    "AUXILIARY_LLM_MAX_TOKEN",
    "TASKFLOW_LLM_MAX_TOKEN",
    "COMPRESSION_LLM_MAX_TOKEN",
    # 新增：全部角色 subagent 的 context window 也要 200K 下限
    "EXECUTOR_LLM_MAX_TOKEN",
    "RESEARCHER_LLM_MAX_TOKEN",
    "REVIEWER_LLM_MAX_TOKEN",
    "LIBRARIAN_LLM_MAX_TOKEN",
)
```

`_ensure_context_window_floor()` 会自动对新增的 4 个 key 执行 128K→200K 迁移。

### 1.2 扩展 assert_max_token_valid 检查

在 boot gate（启动时校验）中，对所有角色的 MAX_TOKEN 执行 `assert_max_token_valid`：

```python
# config/models_settings.py 或启动路径

_ALL_MAX_TOKEN_KEYS = (
    "MAIN_LLM_MAX_TOKEN",
    "AUXILIARY_LLM_MAX_TOKEN",
    "TASKFLOW_LLM_MAX_TOKEN",
    "COMPRESSION_LLM_MAX_TOKEN",
    "EXECUTOR_LLM_MAX_TOKEN",
    "RESEARCHER_LLM_MAX_TOKEN",
    "REVIEWER_LLM_MAX_TOKEN",
    "LIBRARIAN_LLM_MAX_TOKEN",
)

def assert_all_context_windows_valid(config: dict) -> None:
    """Boot gate: every role's context window >= 200K."""
    from config.features.agent_side.token_guard import assert_max_token_valid
    for key in _ALL_MAX_TOKEN_KEYS:
        value = config.get(key)
        if isinstance(value, (int, str)):
            try:
                assert_max_token_valid(key, int(value))
            except (TypeError, ValueError):
                pass  # 非数字值由其他校验处理
```

---

## 2. main agent 窗口不得小于 subagent

### 2.1 检查规则

| 规则 | 检查时机 | 失败行为 |
|---|---|---|
| main context_window ≥ 任何 subagent context_window | 启动时 + spawn 时 | 启动时：TokenGuardError 阻止启动；spawn 时：拒绝 spawn + 错误消息 |
| main max_output ≥ 任何 subagent max_output | 启动时 + spawn 时 | 同上 |

### 2.2 启动时检查

```python
# config/models_settings.py 启动路径

def assert_main_dominates_subagents(config: dict) -> None:
    """Boot gate: main agent's windows must be >= every subagent role's windows."""
    from config.features.agent_side.token_guard import TokenGuardError

    main_ctx = int(config.get("MAIN_LLM_MAX_TOKEN", 200000))
    main_output = _resolve_main_max_output(config)

    subagent_keys = (
        ("EXECUTOR_LLM_MAX_TOKEN", "executor"),
        ("RESEARCHER_LLM_MAX_TOKEN", "researcher"),
        ("REVIEWER_LLM_MAX_TOKEN", "reviewer"),
        ("LIBRARIAN_LLM_MAX_TOKEN", "librarian"),
        ("AUXILIARY_LLM_MAX_TOKEN", "auxiliary"),
        ("TASKFLOW_LLM_MAX_TOKEN", "taskflow"),
        ("COMPRESSION_LLM_MAX_TOKEN", "compression"),
    )

    for key, role_name in subagent_keys:
        sub_ctx = int(config.get(key, 200000))
        if sub_ctx > main_ctx:
            raise TokenGuardError(
                f"{key} = {sub_ctx} exceeds MAIN_LLM_MAX_TOKEN = {main_ctx}; "
                f"the main agent's context window must be >= every subagent role's. "
                f"Raise MAIN_LLM_MAX_TOKEN or lower {key}."
            )

        sub_output = _resolve_role_max_output(config, key)
        if sub_output is not None and main_output is not None and sub_output > main_output:
            raise TokenGuardError(
                f"{role_name}'s max_output = {sub_output} exceeds main agent's = {main_output}; "
                f"the main agent's output window must be >= every subagent role's."
            )
```

### 2.3 spawn 时检查

在 `spawn_subagent_direct` 中，spawn 前检查 subagent 的 context_window 和 max_output 不超过 main agent：

```python
# agent/tools/subagent/spawn/core.py

def _assert_spawn_within_main_budget(
    child_context_window: int | None,
    child_max_output: int | None,
) -> None:
    """Spawn-time guard: subagent windows must not exceed main agent's."""
    from config.features.agent_side.token_guard import TokenGuardError
    from models.LLMs.main_llm import get_max_output_tokens
    from config import models_settings

    main_ctx = int(models_settings.get("MAIN_LLM_MAX_TOKEN", 200000))
    main_output = get_max_output_tokens()

    if child_context_window is not None and child_context_window > main_ctx:
        raise TokenGuardError(
            f"Subagent context_window = {child_context_window} exceeds "
            f"main agent's = {main_ctx}. Lower the subagent's context window "
            f"or raise MAIN_LLM_MAX_TOKEN."
        )

    if child_max_output is not None and main_output and child_max_output > main_output:
        raise TokenGuardError(
            f"Subagent max_output = {child_max_output} exceeds "
            f"main agent's = {main_output}. Lower the subagent's output cap "
            f"or raise the main agent's."
        )
```

在 `spawn_subagent_direct` 的参数校验阶段调用：

```python
async def spawn_subagent_direct(...):
    # ... 参数校验 ...

    # 窗口大小 guard（新增）
    _assert_spawn_within_main_budget(
        child_context_window=resolved_context_window,
        child_max_output=resolved_max_output,
    )

    # ... 现有 spawn 逻辑 ...
```

### 2.4 expert override 也检查

`ExpertConfig` 可以 override `context_window` 和 `max_output_tokens`。这些 override 也要检查不超过 main agent：

```python
# agent/tools/subagent/spawn/core.py _stamp_expert_context 中

if expert_context_window and expert_context_window > main_ctx:
    logger.warning(
        "Expert {} context_window={} exceeds main agent's={}; clamping to main",
        expert_id, expert_context_window, main_ctx,
    )
    expert_context_window = main_ctx  # clamp 而非拒绝——expert override 是运行时的

if expert_max_output and main_output and expert_max_output > main_output:
    logger.warning(
        "Expert {} max_output={} exceeds main agent's={}; clamping to main",
        expert_id, expert_max_output, main_output,
    )
    expert_max_output = main_output
```

expert override 用 **clamp**（截断到 main 的值）而非拒绝——因为 expert override 是运行时配置，拒绝会导致 spawn 失败。clamp 让 spawn 继续但限制在 main 的预算内。

---

## 3. 文件改动

| 文件 | 改动 |
|---|---|
| `config/models_settings.py` | `_CONTEXT_WINDOW_KEYS` 追加 4 个角色 key；新增 `assert_all_context_windows_valid()` + `assert_main_dominates_subagents()` 启动 gate |
| `config/features/agent_side/token_guard.py` | 无改动（`assert_max_token_valid` 和 `MIN_REQUIRED_MAX_TOKEN` 已有） |
| `agent/tools/subagent/spawn/core.py` | 新增 `_assert_spawn_within_main_budget()`；`spawn_subagent_direct` 参数校验阶段调用；`_stamp_expert_context` 的 override clamp |
| `agent/tools/subagent/child_agent_factory.py` | `assert_max_output_valid` 调用扩展到全部角色（已有部分，补全） |

---

## 4. 验证

```bash
# 1. 启动 gate
# a. .models 配置 EXECUTOR_LLM_MAX_TOKEN=100000 → 启动失败（200K 下限）
# b. .models 配置 RESEARCHER_LLM_MAX_TOKEN=300000 > MAIN=200000 → 启动失败（main dominance）
# c. .models 配置全部 200000 → 启动成功

# 2. spawn gate
# a. spawn subagent with context_window=300000 > main 200000 → 拒绝 spawn
# b. spawn subagent with max_output=16000 > main 8192 → 拒绝 spawn
# c. spawn subagent with context_window=200000 = main 200000 → 通过
# d. spawn subagent with context_window=100000 < main 200000 → 通过

# 3. expert override clamp
# a. ExpertConfig context_window=300000 > main 200000 → clamp 到 200000 + warning
# b. ExpertConfig max_output=16000 > main 8192 → clamp 到 8192 + warning

# 4. 全角色 200K 下限
# a. EXECUTOR_LLM_MAX_TOKEN=128000（legacy）→ 自动迁移到 200000
# b. REVIEWER_LLM_MAX_TOKEN=50000 → 启动失败
```

---

## 5. 风险

| 风险 | 缓解 |
|---|---|
| 用户故意给某角色配更大的 context window | 不允许——main agent 必须是最大的；如果某 subagent 需要更大窗口，main agent 也要提升 |
| expert override clamp 改变了用户配置意图 | warning 日志记录 clamp 行为；用户可以看到 "clamping to main" 消息 |
| 启动 gate 太严格阻止用户启动 | 错误消息明确指出哪个 key 不合规 + 怎么修（raise main or lower subagent） |
| 新增 4 个 key 的 128K→200K 迁移 | `_ensure_context_window_floor` 只迁移精确的 legacy 值（128000），不碰用户自定义值 |
