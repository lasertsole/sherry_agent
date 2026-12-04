# 计划：DelegationPressure 工具分类改为 metadata 驱动

- 日期：2026-12-03
- 状态：**待评审**
- 依赖：与 ToolResult 压缩计划同方向（tool metadata 改造），可并行实施

---

## 1. 问题

DelegationPressure 中间件用两个写死的工具名列表 + 一个硬编码前缀匹配：

```python
# config/features/agent_side/delegation_pressure.py
"pressure_tools": ("read_file", "search_files", "message_search",
    "web_search", "web_fetch", "skill_view", "knowledge",
    "terminal", "terminal_bg", "python_repl")

"excluded_tools": ("browser", "browser_evaluate",
    "browser_navigate", "browser_scroll", "browser_screenshot",
    "browser_press", "browser_type", "browser_click", "browser_snapshot")

# agent/middlewares/delegation_pressure/core.py
def _excluded(self, name):
    return name in self._excluded_tools or name.startswith("browser_")
```

三个问题：
- `pressure_tools` 包含已死的 `"knowledge"` 工具（未注册）
- `excluded_tools` 包含 7 个不注册的 legacy browser 工具名
- `name.startswith("browser_")` 前缀匹配在合并后多余（只有 `browser` 一个工具）

与 ToolResult 压缩计划同样的问题：新增工具要改 config、改名要改 config、维护散落。

---

## 2. 方案：加 `delegation_pressure` metadata 字段

### 2.1 新增字段

每个工具定义时声明：

```python
class ReadFileTool(BaseTool):
    metadata: dict = {
        "concurrent_safe": True,           # parallel_safety 已用
        "compactable": True,               # ToolResult 计划已加
        "prune_summary": "file content",   # ToolResult 计划已加
        "delegation_pressure": "count",    # ← 本计划新增：计入探索压力
    }
```

| 值 | 语义 | 等价当前列表 |
|---|---|---|
| `"count"` | 读/探索操作，计入压力 | `pressure_tools` |
| `"exclude"` | 明确排除，不计压力 | `excluded_tools` + `browser_*` 前缀 |
| 不设 | 默认不计入（保守） | 不在任何列表里 |

### 2.2 中间件改为从 metadata 读

**文件**：`agent/middlewares/delegation_pressure/core.py`

```python
# 改前
self._pressure_tools = frozenset(DELEGATION_PRESSURE["pressure_tools"])
self._excluded_tools = frozenset(DELEGATION_PRESSURE["excluded_tools"])

def _excluded(self, name):
    return name in self._excluded_tools or name.startswith("browser_")

def _pre_tool(self, request):
    name = str(request.tool_call.get("name") or "")
    if self._excluded(name):
        return None
    if name in self._pressure_tools:
        state.read_calls += 1
    return None

# 改后
def _pressure_value(self, name: str, tools_by_name: dict) -> str | None:
    tool = tools_by_name.get(name)
    if tool is None:
        return None
    meta = getattr(tool, "metadata", None) or {}
    return meta.get("delegation_pressure")

def _pre_tool(self, request):
    name = str(request.tool_call.get("name") or "")
    pv = self._pressure_value(name, self._tools_by_name)
    if pv == "exclude":
        return None
    if pv == "count":
        state.read_calls += 1
    return None
```

需要中间件持有 `tools_by_name`（工具名→工具对象映射），在 `__init__` 或 `before_agent` 时从 agent 拿到。

### 2.3 删除写死列表

**文件**：`config/features/agent_side/delegation_pressure.py`

删除 `pressure_tools` 和 `excluded_tools` 两个配置项。删除 `name.startswith("browser_")` 前缀匹配。

---

## 3. 每个工具的 metadata 声明

### `delegation_pressure = "count"`（读/探索操作，计入压力）

| 工具 | 当前在 pressure_tools |
|---|:---:|
| `read_file` | ✅ |
| `search_files` | ✅ |
| `message_search` | ✅ |
| `web_search` | ✅ |
| `web_fetch` | ✅ |
| `skill_view` | ✅ |
| `skill_list` | ✅（当前不在列表，但语义上应计入） |
| `terminal` | ✅ |
| `terminal_bg` | ✅ |
| `python_repl` | ✅ |
| `agents_list` | ✅（当前不在列表，探索操作） |
| `subagents_list` | ✅（当前不在列表，探索操作） |
| `taskflow_inspect` | ✅（当前不在列表，只读探索） |
| `desktop(action="get_state/list_apps/list_windows/check_state")` | 不设（合并工具，action 依赖） |

**注意**：`terminal` 和 `python_repl` 是写操作（`concurrent_safe=False`）但在 pressure_tools 里——它们执行探索性命令时也产生压力。所以 `delegation_pressure` 不能复用 `concurrent_safe`，必须是独立字段。

### `delegation_pressure = "exclude"`（明确排除）

| 工具 | 当前在 excluded_tools |
|---|:---:|
| `browser` | ✅ |
| `browser_evaluate` | ✅ |
| `desktop` | ✅（CUA 操作不是探索） |

### 不设（默认不计入）

所有其他工具：`write_file`、`patch_file`、`memory`、`todo`、`taskflow`、`sessions_spawn`、`question`、`enter_plan_mode` 等。

### 合并工具的特殊处理

`browser` 和 `desktop` 是合并工具（`action=...`），不同 action 的压力性质不同：
- `browser(action="snapshot")` — 探索性，应计入
- `browser(action="click")` — 非探索性，不应计入

但 DelegationPressure 按工具名判断，不看 action。当前 `browser` 整体在 `excluded_tools` 里。保持这个语义：`browser` 和 `desktop` 标为 `"exclude"`，整体不计入压力。

---

## 4. 改动清单

| 文件 | 改动 |
|---|---|
| 每个工具类定义 | 加 `metadata["delegation_pressure"]` = `"count"` / `"exclude"` / 不设 |
| `agent/middlewares/delegation_pressure/core.py` | 删除 `self._pressure_tools` / `self._excluded_tools`；改为从 tool metadata 读；删除 `name.startswith("browser_")` |
| `config/features/agent_side/delegation_pressure.py` | 删除 `pressure_tools` 和 `excluded_tools` 配置项 |

---

## 5. 验收

| 条件 | 结果 |
|---|---|
| `read_file` 调用 | 计入压力（metadata `"count"`） |
| `browser` 调用 | 不计入压力（metadata `"exclude"`） |
| `write_file` 调用 | 不计入压力（不设 metadata） |
| 新增工具 | 只需在类定义加 metadata，不改 config |
| `name.startswith("browser_")` | 删除 |
| `pressure_tools` / `excluded_tools` 配置项 | 删除 |
| `knowledge` 死工具名 | 不在任何列表里（不存在就不可能 drift） |
