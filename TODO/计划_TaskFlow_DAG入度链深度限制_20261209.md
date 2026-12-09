# 计划：TaskFlow DAG 入度限制（≤10）+ 链深度限制（≤20）

- 日期：2026-12-09
- 来源：当前 DAG 只检查环（`_find_dependency_cycle`）和步数（`max_steps_per_flow`），不限制入度（一个 step 的 depends_on 数量）和链深度（最长依赖链长度）。无限入度会导致 aggregate_deps 爆炸上下文；无限链深度会导致调度串行化。
- 设计：在 `validate_steps_list` 里加两个检查——入度 ≤10、最长链 ≤20。与步数上限（100）互补：100 步可以横着铺（宽 DAG），但不能竖着叠（深链）或一个节点挂太多依赖。

---

## 1. 当前校验流程

`validate_steps_list`（`_shared.py:830`）已有检查：
1. step_id 非空 + 唯一
2. task 非空
3. status 合法
4. depends_on 是 list，非空字符串，不自引用
5. depends_on 引用的 id 存在
6. **`_find_dependency_cycle`**：DFS 环检测

调用点：`taskflow_update_steps.py:224`（update_steps 时校验）。

**缺失**：入度限制、链深度限制。

## 2. 新增检查

### 2.1 入度限制（每步 depends_on ≤10）

一个 step 的 `depends_on` 列表长度不超过 10。超过 → 拒绝。

**理由**：
- aggregate_deps 会把每个依赖的结果拼进 task 文本——10 个依赖 × 20KB/结果 = 200KB，已经是上下文里的一大块
- 超过 10 个依赖说明分解粒度太细——应该合并或重排

### 2.2 链深度限制（最长依赖链 ≤20）

从任何 step 出发，沿着 depends_on 反向走，最长路径不超过 20。超过 → 拒绝。

**理由**：
- 链深度 = 串行执行的步数上限（每步等前一步完成）
- 20 步串行链 × 3600s/步 = 20 小时——已经是极端情况
- 超过 20 说明应该并行化（拆成宽 DAG 而非深链）

## 3. 改动

### 3.1 `agent/tools/taskflow/tools/_shared.py` — `validate_steps_list` 加两个检查

在现有检查之后（`_find_dependency_cycle` 之后）追加：

```python
    cycle = _find_dependency_cycle(steps)
    if cycle is not None:
        return f"Error: dependency cycle: {' -> '.join(cycle)}"

    # ── 新增：入度限制 ──
    MAX_INDEGREE = 10
    for step in steps:
        step_id = str(step["step_id"]).strip()
        deps = step.get("depends_on") or []
        if len(deps) > MAX_INDEGREE:
            return (
                f"Error: step '{step_id}' has {len(deps)} dependencies "
                f"(max {MAX_INDEGREE}). Merge or reorder steps to reduce "
                "fan-in."
            )

    # ── 新增：链深度限制 ──
    MAX_CHAIN_DEPTH = 20
    chain_depth = _max_chain_depth(steps)
    if chain_depth > MAX_CHAIN_DEPTH:
        return (
            f"Error: dependency chain depth {chain_depth} exceeds max "
            f"{MAX_CHAIN_DEPTH}. Parallelize steps (widen the DAG instead "
            "of deepening it)."
        )

    return None
```

### 3.2 新增 `_max_chain_depth` 函数

在 `_find_dependency_cycle` 之后追加：

```python
def _max_chain_depth(steps: list) -> int:
    """Return the longest dependency chain length (node count, not edge count).

    A chain step-1 → step-2 → step-3 (each depends on the previous) has
    depth 3. Computed by memoized DFS over the depends_on graph: for each
    node, its depth = 1 + max(depth of its dependencies). A node with no
    dependencies has depth 1.
    """
    graph: dict[str, list[str]] = {
        str(step["step_id"]).strip(): [str(dep).strip() for dep in step.get("depends_on") or []]
        for step in steps
    }
    memo: dict[str, int] = {}

    def _depth(node: str) -> int:
        if node in memo:
            return memo[node]
        deps = graph.get(node, ())
        if not deps:
            memo[node] = 1
            return 1
        # Guard against cycles (already validated, but defensive)
        memo[node] = 1  # temporary mark to break potential cycle
        result = 1 + max((_depth(dep) for dep in deps if dep not in memo or memo[dep] > 0), default=0)
        memo[node] = result
        return result

    return max((_depth(node) for node in graph), default=0)
```

### 3.3 配置化（可选）

如果需要可配置而非硬编码：

```python
# config/features/agent_side/taskflow_infra.py
max_indegree_per_step: int       # 默认 10
max_chain_depth: int             # 默认 20
```

但当前先硬编码——值不需要频繁调整，配置化是后续优化。

## 4. 校验完整流程（改后）

```
validate_steps_list(steps)
  ├── 1. step_id 非空 + 唯一
  ├── 2. task 非空
  ├── 3. status 合法
  ├── 4. depends_on 是 list + 非空 + 不自引用
  ├── 5. depends_on 引用的 id 存在
  ├── 6. _find_dependency_cycle — 环检测（DFS）
  ├── 7. 入度 ≤ 10  ← 新增
  └── 8. 链深度 ≤ 20  ← 新增
```

## 5. 测试

### `tests/agent/tools/taskflow/test_shared_validation.py`（新建或追加）

1. `test_indegree_within_limit` — 10 个 depends_on → 通过
2. `test_indegree_exceeds_limit` — 11 个 depends_on → 拒绝 + 错误消息含 "max 10"
3. `test_chain_depth_within_limit` — 20 步串行链 → 通过
4. `test_chain_depth_exceeds_limit` — 21 步串行链 → 拒绝 + 错误消息含 "max 20"
5. `test_chain_depth_wide_dag` — 10 步并行（无依赖链 >1）→ 通过
6. `test_chain_depth_diamond` — A→B, A→C, B→D, C→D（菱形）→ depth=3 → 通过
7. `test_indegree_zero` — 无 depends_on → 通过
8. `test_chain_depth_single_step` — 1 步 → depth=1 → 通过

## 6. 验证

```bash
uv run --no-sync pytest tests/agent/tools/taskflow/test_shared_validation.py -q
uv run --with ruff ruff check agent/tools/taskflow/tools/_shared.py
uv run --no-sync basedpyright agent/tools/taskflow/tools/_shared.py
```

## 7. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 已有 flow 的 step 入度 >10（历史数据） | validate_steps_list 只在 update_steps 时调用；已有 flow 不重新校验 |
| 已有 flow 的链深度 >20（历史数据） | 同上——只对新写入的 steps 校验 |
| 误拒合法的大 fan-in | 10 个依赖已经是极端值；正常 flow 的 fan-in 通常 ≤5 |
| 误拒合法的长链 | 20 步串行链已经是极端值；正常 flow 的链深度通常 ≤10 |
| 回滚 | 删除两个检查块 + `_max_chain_depth` 函数 |

## 8. 改动文件总表

| 文件 | 动作 |
|---|---|
| `agent/tools/taskflow/tools/_shared.py` | `validate_steps_list` 加入度检查 + 链深度检查；新增 `_max_chain_depth` 函数 |
| `tests/agent/tools/taskflow/test_shared_validation.py` | 新建：8 用例 |
