# 子 Agent 按角色 cache miss 贡献指标计划

> **日期**: 2026-12-22
> **目标**: DeepSWE eval 报告新增固定指标 `subagent_cache_by_role`，按 functional role（executor / explore / general）拆分子 Agent 的 cache miss 贡献。
> **注意**: `cost_breakdown.cache_miss_usd` 已存在（全局聚合，`runtime_trace.py:216`）。`subagent_cache_by_role` 是**新增字段**，不替换现有的。`functional_role` 只在子 Agent trace 上有（`runtime_trace.py:153`），主 Agent 没有——正确。
> **背景**: 角色合并后需观察 executor vs explore 的 cache miss 分布，判断哪种角色贡献更多 cache miss。

## 现状

`runtime_trace.py:221-296` 的 `cost_summary()` 已有：
- `subagent_cache_hit`：全部子 Agent 聚合命中率（`subagent_cache_read / subagent_input`）
- 每个子 Agent trace 已带 `functional_role`（`runtime_trace.py:153-154`）+ `tokens`（input / cache_read / cache_write）

**缺**：没有按角色拆分 cache miss 贡献。角色合并前的 run 里 role 是 `general`，合并后是 `executor` / `explore`。目前无法区分哪种角色贡献更多 miss。

## 改动

### `evals/shared/runtime_trace.py` — `cost_summary()`

在子 Agent 循环（line 265-268）里加 per-role 累计，输出里加 `subagent_cache_by_role` 字段。

**新增累计变量**（line 244 后）:
```python
role_input: dict[str, int] = {}
role_cache_read: dict[str, int] = {}
role_cache_write: dict[str, int] = {}
role_calls: dict[str, int] = {}
```

**子 Agent 循环改为**（line 265-268）:
```python
for child in children:
    subagent_calls += int(child.get("iterations_used") or 0)
    child_tokens = child.get("tokens") or {}
    c_input = int(child_tokens.get("input") or 0)
    c_read = int(child_tokens.get("cache_read") or 0)
    c_write = int(child_tokens.get("cache_write") or 0)
    subagent_input += c_input
    subagent_cache_read += c_read

    role = child.get("functional_role") or "unknown"
    role_input[role] = role_input.get(role, 0) + c_input
    role_cache_read[role] = role_cache_read.get(role, 0) + c_read
    role_cache_write[role] = role_cache_write.get(role, 0) + c_write
    role_calls[role] = role_calls.get(role, 0) + 1
```

**输出构建**（`return` 前）:
```python
subagent_cache_by_role: dict[str, dict[str, Any]] = {}
total_subagent_miss = 0
for role in role_input:
    miss = max(0, role_input[role] - role_cache_read[role] - role_cache_write.get(role, 0))
    total_subagent_miss += miss
for role in role_input:
    miss = max(0, role_input[role] - role_cache_read[role] - role_cache_write.get(role, 0))
    subagent_cache_by_role[role] = {
        "input_tokens": role_input[role],
        "cache_read_tokens": role_cache_read[role],
        "cache_miss_tokens": miss,
        "cache_hit_rate": (
            round(role_cache_read[role] / role_input[role], 4)
            if role_input[role] else 0
        ),
        "cache_miss_share": (
            round(miss / total_subagent_miss, 4)
            if total_subagent_miss else 0
        ),
        "agent_count": role_calls.get(role, 0),
    }
```

**输出字段**（`return` dict 里 `subagent_cache_hit` 后加）:
```python
"subagent_cache_by_role": subagent_cache_by_role,
```

### 报告输出示例

```json
"subagent_cache_by_role": {
    "executor": {
        "input_tokens": 25000000,
        "cache_read_tokens": 24000000,
        "cache_miss_tokens": 1000000,
        "cache_hit_rate": 0.96,
        "cache_miss_share": 0.75,
        "agent_count": 3
    },
    "explore": {
        "input_tokens": 5000000,
        "cache_read_tokens": 4700000,
        "cache_miss_tokens": 300000,
        "cache_hit_rate": 0.94,
        "cache_miss_share": 0.25,
        "agent_count": 2
    }
}
```

- `cache_miss_share` = 该角色 cache miss / 全部子 Agent cache miss 总和
- 角色合并前的 run 里 role 会是 `general`，合并后是 `executor` / `explore`

## 文件改动

| 文件 | 改动 | 行数 |
|---|---|---|
| `evals/shared/runtime_trace.py` | `cost_summary()` 加 per-role 累计 + 输出字段 | ~25行增 |

## 验证

```bash
# 单元测试
uv run pytest tests/evals/ -q -k "cost_summary"

# 实际 eval run
uv run python -m evals.deepswe.suite --instances 1 --report-dir temp/eval-role-cache
# 检查报告 cost_summary.subagent_cache_by_role 字段
```
