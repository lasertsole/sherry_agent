# 计划：彻底删除 max_total_spawns_per_session 机制

- 日期：2026-12-09
- 来源：`max_total_spawns_per_session=50` 是一个 session 生命周期 spawn 总量上限。并发已有 `max_children_per_agent=5` + `subagent_max_concurrent=8` + iteration budget，不需要再叠加一个生命周期总量上限。直接删除整个机制——函数、模块、计数器、config 字段、测试，全部清除。

---

## 1. 删除清单

| 文件 | 删除内容 |
|---|---|
| `agent/tools/subagent/registry/spawn_budget.py` | **整文件删除**——计数器模块（`_spawn_counts`、`increment_spawn_count`、`total_spawns`、`reset_spawn_count`、`clear_all`） |
| `agent/tools/subagent/spawn/depth.py` | `validate_total_spawns` 函数（L46-59） |
| `agent/tools/subagent/spawn/validation.py` | `from ..registry.spawn_budget import total_spawns`（L19）；`from .depth import` 里的 `validate_total_spawns`（L25）；调用块 L194-196（`allowed, reason = validate_total_spawns(total_spawns(...))` + if not allowed return） |
| `agent/tools/subagent/spawn/core.py` | `from .depth import` 里的 `validate_total_spawns as validate_total_spawns`（L55） |
| `agent/tools/subagent/registry/run_manager.py` | `from . import spawn_budget`（L23）；`spawn_budget.increment_spawn_count(...)`（L121） |
| `agent/tools/subagent/registry/memory.py` | `from . import spawn_budget`（L17）；`spawn_budget.clear_all()`（L166） |
| `agent/tools/subagent/config.py` | `max_total_spawns_per_session: int = 50` 字段 + 注释（L20-23） |
| `tests/agent/tools/subagent/test_spawn_budget.py` | **整文件删除** |
| `tests/agent/tools/subagent/test_config.py` | `assert c.max_total_spawns_per_session == 50`（L15） |

## 2. 逐文件改动

### 2.1 删除 `spawn_budget.py`

```bash
rm agent/tools/subagent/registry/spawn_budget.py
```

### 2.2 `depth.py` — 删除 `validate_total_spawns` 函数

删除 L46-59：
```python
def validate_total_spawns(current_count: int) -> tuple[bool, str]:
    """Check whether the requesting session has spent its lifetime spawn budget."""
    config = get_config()
    if current_count >= config.max_total_spawns_per_session:
        return (False, f"Total spawns ...")
    return True, ""
```

### 2.3 `validation.py` — 删除 import + 调用块

删除 import：
```python
from ..registry.spawn_budget import total_spawns  # 删
from .depth import (
    get_subagent_depth,
    validate_spawn_depth,
    validate_concurrent_children,
    validate_total_spawns,  # 删
)
```

删除调用块（在 `validate_concurrent_children` 检查之后）：
```python
    # Lifetime budget: ...  # 删注释
    allowed, reason = validate_total_spawns(total_spawns(requester_session_key))  # 删
    if not allowed:  # 删
        return child_depth, SpawnResult(status="forbidden", error=reason)  # 删
    return child_depth, None  # 保留（这是函数的正常返回）
```

### 2.4 `core.py` — 删除 import

```python
from .depth import (
    validate_spawn_depth as validate_spawn_depth,
    validate_concurrent_children as validate_concurrent_children,
    validate_total_spawns as validate_total_spawns,  # 删
)
```

### 2.5 `run_manager.py` — 删除 import + 调用

```python
from . import spawn_budget  # 删
# ...
spawn_budget.increment_spawn_count(spawned_by or requester_session_key)  # 删
```

### 2.6 `memory.py` — 删除 import + 调用

```python
from . import spawn_budget  # 删
# ...
spawn_budget.clear_all()  # 删
```

### 2.7 `config.py` — 删除字段

```python
    # Lifetime spawn budget ...  # 删注释
    max_total_spawns_per_session: int = 50  # 删字段
```

### 2.8 删除测试

```bash
rm tests/agent/tools/subagent/test_spawn_budget.py
```

`test_config.py` 里删除 `assert c.max_total_spawns_per_session == 50`。

## 3. 不删的

| 项 | 理由 |
|---|---|
| `validate_spawn_depth` | 嵌套深度限制，保留 |
| `validate_concurrent_children` | 并发限制，保留 |
| `max_children_per_agent` | 并发上限，保留 |
| `max_spawn_depth` / `MAX_SPAWN_DEPTH_CAP` | 深度上限，保留 |
| SUBAGENT lane | 全局并发，保留 |

## 4. 验证

```bash
# 残留检查（应为空）
grep -rn "validate_total_spawns\|spawn_budget\|max_total_spawns\|increment_spawn_count\|total_spawns\|reset_spawn_count" agent/ config/ tests/ --include="*.py" 2>/dev/null | grep -v __pycache__

# 语法
python -c "import ast; ast.parse(open('agent/tools/subagent/spawn/depth.py').read()); print('depth ok')"
python -c "import ast; ast.parse(open('agent/tools/subagent/spawn/validation.py').read()); print('validation ok')"
python -c "import ast; ast.parse(open('agent/tools/subagent/spawn/core.py').read()); print('core ok')"
python -c "import ast; ast.parse(open('agent/tools/subagent/registry/run_manager.py').read()); print('run_manager ok')"
python -c "import ast; ast.parse(open('agent/tools/subagent/registry/memory.py').read()); print('memory ok')"
python -c "import ast; ast.parse(open('agent/tools/subagent/config.py').read()); print('config ok')"

# import 冒烟
python -c "from agent.tools import build_main_tools; print(f'tools: {len(build_main_tools())}')"
```

## 5. 改动文件总表

| 文件 | 动作 |
|---|---|
| `agent/tools/subagent/registry/spawn_budget.py` | **删除文件** |
| `agent/tools/subagent/spawn/depth.py` | 删除 `validate_total_spawns` 函数 |
| `agent/tools/subagent/spawn/validation.py` | 删除 import + 调用块 |
| `agent/tools/subagent/spawn/core.py` | 删除 import |
| `agent/tools/subagent/registry/run_manager.py` | 删除 import + 调用 |
| `agent/tools/subagent/registry/memory.py` | 删除 import + 调用 |
| `agent/tools/subagent/config.py` | 删除字段 |
| `tests/agent/tools/subagent/test_spawn_budget.py` | **删除文件** |
| `tests/agent/tools/subagent/test_config.py` | 删除一行断言 |
