# 计划：子 agent 开放 todolist + 预算加 30 + 最低预算=默认预算校验

- 日期：2026-12-09
- 三件事：(1) 子 agent 开放 todolist 工具（当前 `scope=main_only` 被拦截）；(2) 子 agent iteration budget +30（worker 60→90, executor 90→120）；(3) 最低预算=默认预算，用户不能在前端设更低，服务启动 + IterationBudget 中间件都校验。

---

## 1. 现状

### 1.1 todolist 对子 agent 不可用

```python
# agent/tools/todolist/tools/__init__.py L89
"scope": "main_only"  # ← 子 agent 的 apply_tool_policy 第一关就删了
```

子 agent 无法用 `todo` 工具规划自己的工作——只能靠 taskflow（父 agent 派的 step）或直接干活。

### 1.2 子 agent iteration budget

```python
# config/features/agent_side/iteration_budget.py
"worker_max_iterations": 60,    # researcher/librarian/general/reviewer
"executor_max_iterations": 90,  # executor（写代码的角色）
```

### 1.3 前端可设更低

```python
# runtime/session/extraction.py
EXTRACTION_MIN_ITERATIONS: Final[int] = 1  # ← 前端可设 1
EXTRACTION_MAX_ITERATIONS: Final[int] = 1_000

# clamp 函数
return max(EXTRACTION_MIN_ITERATIONS, min(EXTRACTION_MAX_ITERATIONS, number))
# 1 ≤ 值 ≤ 1000，没有"不低于默认"的约束
```

## 2. 改动

### 2.1 子 agent 开放 todolist — 改 scope

**文件**：`agent/tools/todolist/tools/__init__.py`

before:
```python
"scope": "main_only"
```

after:
```python
"scope": "both"  # 主 agent + 子 agent 都可用
```

**影响**：
- `apply_tool_policy` 第一关（scope=main_only → 删）不再删 todolist
- 子 agent 能用 `todo` 工具自己规划
- todolist 是 session-scoped 的（每个子 agent 有自己的 session → 独立的 todo 列表）
- `DEFAULT_SUBAGENT_BLOCKED_TOOLS` 不含 todo → 第二关也不拦

### 2.2 子 agent iteration budget +30

**文件**：`config/features/agent_side/iteration_budget.py`

before:
```python
"worker_max_iterations": 60,
"executor_max_iterations": 90,
```

after:
```python
"worker_max_iterations": 90,   # 60 + 30
"executor_max_iterations": 120, # 90 + 30
```

### 2.3 最低预算=默认预算——前端不能设更低

#### 2.3.1 改 MIN 定义

**文件**：`runtime/session/extraction.py`

before:
```python
EXTRACTION_MIN_ITERATIONS: Final[int] = 1
```

after:
```python
# 最低预算 = 默认预算：用户不能在前端设低于默认值
# main 的下限是 ITERATION_BUDGET["main_agent_max_iterations"]
# sub 的下限是 ITERATION_BUDGET["worker_max_iterations"]
# 这两个值在 clamp 时动态读取，不硬编码

def _min_iterations_for(key: str) -> int:
    """The floor for one ceiling: the config default for that role."""
    from config.features import ITERATION_BUDGET
    if "main" in key:
        return ITERATION_BUDGET["main_agent_max_iterations"]
    return ITERATION_BUDGET["worker_max_iterations"]  # sub 的下限 = worker 默认
```

#### 2.3.2 改 clamp 函数

before:
```python
def _clamp_ceiling(value, fallback):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(EXTRACTION_MIN_ITERATIONS, min(EXTRACTION_MAX_ITERATIONS, number))
```

after:
```python
def _clamp_ceiling(value, fallback, *, key: str = ""):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    floor = _min_iterations_for(key) if key else 1
    return max(floor, min(EXTRACTION_MAX_ITERATIONS, number))
```

#### 2.3.3 改校验逻辑（前端提交时）

before:
```python
if not EXTRACTION_MIN_ITERATIONS <= raw <= EXTRACTION_MAX_ITERATIONS:
    raise ExtractionSettingsError(
        f"{key} must be between {EXTRACTION_MIN_ITERATIONS} and {EXTRACTION_MAX_ITERATIONS}"
    )
```

after:
```python
floor = _min_iterations_for(key)
if not floor <= raw <= EXTRACTION_MAX_ITERATIONS:
    raise ExtractionSettingsError(
        f"{key} must be between {floor} (default) and {EXTRACTION_MAX_ITERATIONS}"
    )
```

#### 2.3.4 服务启动时校验

**文件**：`server/__main__.py`（启动序列里加校验）

```python
# 服务启动时校验：配置里的 iteration budget 不能低于默认值
from config.features import ITERATION_BUDGET
from runtime.session.extraction import global_extraction_config

_g = global_extraction_config()
_main_default = ITERATION_BUDGET["main_agent_max_iterations"]
_sub_default = ITERATION_BUDGET["worker_max_iterations"]
_main = _g.get("iteration_budget_main", _main_default)
_sub = _g.get("iteration_budget_sub", _sub_default)
if _main < _main_default:
    logger.warning(
        "iteration_budget_main={} is below the default {}; clamping to default",
        _main, _main_default,
    )
if _sub < _sub_default:
    logger.warning(
        "iteration_budget_sub={} is below the default {}; clamping to default",
        _sub, _sub_default,
    )
```

#### 2.3.5 IterationBudget 中间件校验

**文件**：`agent/middlewares/iteration_budget/core.py`

在 `__init__` 里加 floor 校验：

```python
class IterationBudget(AgentMiddleware):
    def __init__(self, max_iterations: int, *, cap_resolver=None, floor: int = 1):
        super().__init__()
        if max_iterations < floor:
            logger.warning(
                "IterationBudget: max_iterations={} < floor={}; clamped to floor",
                max_iterations, floor,
            )
            max_iterations = floor
        self._max = max_iterations
        self._cap_resolver = cap_resolver
        ...
```

调用方传入 floor：

```python
# specs.py — _build_main_iteration_budget
return IterationBudget(
    ITERATION_BUDGET["main_agent_max_iterations"],
    cap_resolver=_main_iteration_cap,
    floor=ITERATION_BUDGET["main_agent_max_iterations"],  # ← floor = default
)

# specs.py — _build_child_iteration_budget
return IterationBudget(
    ctx.iteration_limit,
    floor=ITERATION_BUDGET["worker_max_iterations"],  # ← floor = worker default
)
```

#### 2.3.6 前端 bounds 同步

**文件**：`server/service/config/extraction.py`

返回给前端的 bounds 用动态值：

before:
```python
"min_iterations": EXTRACTION_MIN_ITERATIONS,  # 1
"max_iterations": EXTRACTION_MAX_ITERATIONS,  # 1000
```

after:
```python
"min_iterations_main": ITERATION_BUDGET["main_agent_max_iterations"],
"min_iterations_sub": ITERATION_BUDGET["worker_max_iterations"],
"max_iterations": EXTRACTION_MAX_ITERATIONS,
```

前端根据 main/sub 显示不同的 min。

## 3. 改动文件

| 文件 | 动作 |
|---|---|
| `agent/tools/todolist/tools/__init__.py` | scope: `"main_only"` → `"both"` |
| `config/features/agent_side/iteration_budget.py` | worker 60→90, executor 90→120 |
| `runtime/session/extraction.py` | MIN 从 1 改为动态（=默认预算）；clamp + 校验函数加 key 参数 |
| `server/service/config/extraction.py` | bounds 返回动态 min_iterations_main/sub |
| `server/__main__.py` | 启动时校验 budget 不低于默认 |
| `agent/middlewares/iteration_budget/core.py` | `__init__` 加 floor 参数 + clamp |
| `agent/middlewares/specs.py` | `_build_main_iteration_budget` + `_build_child_iteration_budget` 传 floor |
| `client/app/composables/bridge/extraction.ts` | bounds 用动态 min |

## 4. 验证

```bash
# 配置确认
python -c "
from config.features import ITERATION_BUDGET
print('worker:', ITERATION_BUDGET['worker_max_iterations'])  # 90
print('executor:', ITERATION_BUDGET['executor_max_iterations'])  # 120
"

# todolist 对子 agent 可用
python -c "
from agent.tools.subagent.spawn.inherited_tool_policy import apply_tool_policy
from agent.tools import build_main_tools
tools = build_main_tools()
filtered = apply_tool_policy(tools, None, None)
names = [getattr(t, 'name', '') for t in filtered]
assert 'todo' in names, f'todo not in subagent tools: {names}'
print('todo available for subagents ✅')
"

# 前端设更低会被拒
python -c "
from runtime.session.extraction import _clamp_ceiling
# main 默认 180，设 50 → 应该 clamp 到 180
result = _clamp_ceiling(50, 180, key='iteration_budget_main')
assert result == 180, f'expected 180, got {result}'
print('min budget = default ✅')
"
```
