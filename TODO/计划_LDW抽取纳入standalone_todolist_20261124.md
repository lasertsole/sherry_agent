# 计划：LDW 抽取纳入 standalone todolist — 积木模型（独立编译/独立 replay）

- 日期：2026-11-24
- 状态：**待评审**
- 来源：PTC 和 LDW 的编译入口只消费 TaskFlow 结构，standalone todolist 不产生 LDW 脚本 → replay 管线断裂。用户洞察：todolist 可视为线性 taskflow，且 **TaskFlow 和 todolist 应是可独立编译、独立匹配、独立 replay 的积木**——不 merge 成一个脚本，而是各自编译成独立脚本，replay 时各自独立匹配
- 风险等级：**低-中** —— 新增 `plan_knowledge_from_todolist` + `resolve_plan_knowledge` 返回 list + 调用侧加遍历；不改 `compile_plan_to_workflow`、不改 LDW engine、不改 TaskFlow store、不改 todolist store
- 关系：补齐 [[计划_DelegationPressureGate补todowrite升级路径]] 的 replay 管线断裂；PTC 侧见 [[计划_PTC抽取纳入standalone_todolist_trajectory合成]]

---

## 0. 问题与目标

### 0.1 现状

LDW 编译入口 `plan_knowledge_from_flow`（`ldw/replay.py:97-160`）只读 TaskFlow flow DAG。standalone todolist（无 `flow_id`）→ `_find_flow_id` 返回空 → 返回 None → 不编译 LDW 脚本。

### 0.2 积木模型（核心设计）

**不 merge**——TaskFlow 和 standalone todolist 各自编译成**独立的** LDW 脚本：

```
TaskFlow flow    → plan_key_flow（goal = flow.description）
                 → LDW 脚本 A（独立 journal、独立 replay count）

standalone todo  → plan_key_todo（goal = todo 内容汇总）
                 → LDW 脚本 B（独立 journal、独立 replay count）
```

replay 时各自独立匹配：
- 新任务只匹配 flow 结构 → 脚本 A 命中、B 不命中 → 只 replay flow
- 新任务只匹配 todolist 模式 → 脚本 B 命中、A 不命中 → 只 replay todolist
- 新任务两者都匹配 → 两个都命中 → 各自独立 replay（可拼接）

**拼接发生在 replay 时，不发生在编译时**——可复用的 flow 不会被不可复用的 todo 污染。

### 0.3 为什么不 merge

agent 做一个任务：TaskFlow 部分（结构化 DAG，可复用）+ standalone todolist（临时调试/一次性修复，不可复用）。merge 后编译成一个脚本，replay 时整块一起跑——不可复用的 todo 步骤要么 miss（journal 空，fallback 开销），要么命中不该执行的步骤。积木模型让各自独立匹配，只 replay 命中的部分。

---

## 1. 现状锚点

### 1.1 `plan_knowledge_from_flow` 及其调用点

| 位置 | 调用场景 | 返回 |
|---|---|---|
| `ldw/replay.py:97-160` | `plan_knowledge_from_flow(session_id, *, flow_id)` 定义 | `dict \| None` |
| `ldw/replay.py:285` | `replay_plan()` 算 plan_key | 单个 dict |
| `ldw/replay.py:315` | `replay_plan()` compile-on-miss | 单个 dict |
| `ldw/tool.py:96` | `action="status"` | 单个 dict |
| `ldw/tool.py:131` | `action="compile"` | 单个 dict |
| `ldw/tool.py:149` | `action="replay"` | 单个 dict |

### 1.2 `plan_knowledge_from_flow` 返回结构

```python
{
    "plan_key": replay_plan_key(identity, session_id, goal_text),  # goal-aware
    "plan_name": identity.plan_name,
    "flow_id": flow_id,
    "steps": [{"step_id", "task", "functional_role", "depends_on", ...}],
}
```

### 1.3 todo store schema

`todos` 表（`store_sqlite.py:76-91`）含 `flow_id TEXT`（TaskFlow 关联的有值，standalone 为 NULL）、`step_id TEXT`、`content TEXT`、`status TEXT`、`todo_id INTEGER`。

### 1.4 `compile_plan_to_workflow` 消费侧（不改）

`ldw/compiler.py:87-128` 只消费 `plan_knowledge["steps"]` + `plan_key` / `flow_id` / `plan_name`。不关心来源。

### 1.5 `replay_plan` 签名（不改）

```python
async def replay_plan(session_id, *, plan_key="", variant_input="", flow_id="", force=False, degrade=None) -> dict
```

已经按单个 plan_key 工作——积木模型里每个 item 各调一次。

---

## 2. 设计

### 2.1 新函数 `plan_knowledge_from_todolist`

`agent/tools/ldw/replay.py` 追加：

```python
def plan_knowledge_from_todolist(session_id: str) -> dict[str, Any] | None:
    """Read standalone todos (no flow_id) and turn them into compile input.

    Each standalone todo becomes an independent executor step. The plan_key
    is goal-aware (derived from todo content) so different todolists get
    different scripts — independent matching, independent replay.
    """
    try:
        from agent.tools.todolist.registry.store_sqlite import get_todos_sync

        todos = get_todos_sync(session_id) or []
    except Exception:
        logger.exception("LDW replay: cannot read todos for {}", session_id)
        return None
    work = [
        t for t in todos
        if not str(t.get("flow_id") or "").strip()
        and str(t.get("status") or "").strip() not in ("cancelled",)
    ]
    if len(work) < 1:
        return None
    identity = resolve_session_plan_identity(session_id)
    # goal-aware plan_key: 前 3 条 todo 内容拼接（截 200 字符）
    # 不同 todo 内容 → 不同 goal → 不同 plan_key → 独立匹配
    goal_text = " ".join(
        str(t.get("content") or "").strip() for t in work[:3]
    )[:200].strip() or None
    steps = [{
        "step_id": f"todo-{t.get('todo_id') or 0}",
        "task": str(t.get("content") or ""),
        "functional_role": "executor",
        "depends_on": [],
    } for t in work]
    return {
        "plan_key": replay_plan_key(identity, session_id, goal_text=goal_text),
        "plan_name": identity.plan_name if identity else "",
        "flow_id": "",
        "steps": steps,
    }
```

**关键决策**：
- **只取无 `flow_id` 的 todo**——有 `flow_id` 的已在 flow store 里，不重复
- **`goal_text` = 前 3 条 todo 内容拼接**——不同任务不同 goal → 不同 plan_key → 独立匹配。这与 `plan_knowledge_from_flow` 用 `flow.description` 做 goal 是对称的
- **`depends_on = []`**——独立步骤，LDW 可并行 dispatch
- **`functional_role = "executor"`**——todo 不区分角色

### 2.2 新 wrapper `resolve_plan_knowledge` — 返回 list（积木模型）

```python
def resolve_plan_knowledge(
    session_id: str, *, flow_id: str = ""
) -> list[dict[str, Any]]:
    """Resolve one or more INDEPENDENT plan knowledge items (building blocks).

    Returns 0, 1, or 2 items — each is an independently compilable,
    independently replayable unit with its OWN plan_key, journal and replay
    count. They are NEVER merged:

    - flow knowledge: plan_key from flow.description, real flow_id, rich DAG
    - todo knowledge: plan_key from todo content, empty flow_id, independent steps

    A reusable flow and a non-reusable todolist stay as separate scripts.
    Replay matches each independently — only the ones whose plan_key recurs
    are replayed.
    """
    items: list[dict[str, Any]] = []
    flow_knowledge = plan_knowledge_from_flow(session_id, flow_id=flow_id)
    if flow_knowledge is not None:
        items.append(flow_knowledge)
    todo_knowledge = plan_knowledge_from_todolist(session_id)
    if todo_knowledge is not None:
        items.append(todo_knowledge)
    return items
```

**为什么不 merge**：merge 会把可复用的 flow 和不可复用的 todo 焊进同一个脚本、同一个 plan_key、同一个 journal——replay 时整块一起跑，不可复用的部分污染可复用的部分。积木模型让各自独立编译、独立匹配、独立 replay，只在两者都命中时自然拼接（各自独立跑）。

### 2.3 调用侧改造 — 遍历 list

**`ldw/tool.py`** 的三个 action 改为遍历：

```python
# action="status"
items = resolve_plan_knowledge(sid, flow_id=flow_id)
if not items:
    return json.dumps({"ok": False, "error": "no plan identity"}, ensure_ascii=False)
scripts = []
for knowledge in items:
    effective_key = _effective_key(knowledge)
    # agent 传了显式 plan_key 时，只处理匹配的 item
    if requested_key and effective_key != requested_key:
        continue
    script = find_ldw_script(effective_key)
    scripts.append({
        "plan_key": effective_key,
        "source": "flow" if knowledge.get("flow_id") else "todolist",
        "replay_count": replay_count(effective_key),
        "script": str(script) if script else None,
    })
return json.dumps({"ok": True, "items": scripts, ...}, ensure_ascii=False)

# action="compile"
items = resolve_plan_knowledge(sid, flow_id=flow_id)
if not items:
    return json.dumps({"ok": False, "error": "no TaskFlow DAG or standalone todolist for this plan"}, ...)
results = []
for knowledge in items:
    effective_key = _effective_key(knowledge)
    if requested_key and effective_key != requested_key:
        continue
    meta = compile_plan_to_workflow(knowledge)
    path = write_ldw_script(effective_key, meta)
    results.append({"plan_key": effective_key, "source": "flow" if knowledge.get("flow_id") else "todolist", "script": str(path) if path else None})
return json.dumps({"ok": all(r["script"] for r in results), "items": results}, ...)

# action="replay" (default)
items = resolve_plan_knowledge(sid, flow_id=flow_id)
if not items:
    return json.dumps({"ok": False, "error": "no plan identity"}, ...)
outcomes = []
for knowledge in items:
    effective_key = _effective_key(knowledge)
    if requested_key and effective_key != requested_key:
        continue
    outcome = await replay_plan(sid, plan_key=effective_key, variant_input=variant_input, flow_id=knowledge.get("flow_id") or flow_id, force=force)
    outcomes.append({"plan_key": effective_key, "source": "flow" if knowledge.get("flow_id") else "todolist", **outcome})
return json.dumps({"ok": True, "items": outcomes}, ...)
```

**`_effective_key` 是 `_arun` 内的闭包**（`tool.py:84-88`），捕获 `requested_key` 和 `identity`。闭包对每个 item 调用：`requested_key` 为空时返回 item 自己的 `plan_key`；非空时返回 `requested_key`。**循环里加 `if requested_key and effective_key != requested_key: continue`**——agent 传了显式 `plan_key` 时只处理匹配的 item，跳过不匹配的。

**`ldw/replay.py` 的 `replay_plan`** — 不改签名，两处适配：

L285（plan_key 为空时解析）：
```python
# 旧：
if not plan_key:
    knowledge = plan_knowledge_from_flow(sid, flow_id=flow_id)
    plan_key = str((knowledge or {}).get("plan_key") or "")
# 新：取 list 第一个 item 的 plan_key（flow 优先于 todo，向后兼容）
if not plan_key:
    items = resolve_plan_knowledge(sid, flow_id=flow_id)
    plan_key = str((items[0] if items else {}).get("plan_key") or "")
```

L315（compile-on-miss）：
```python
# 旧：
knowledge = plan_knowledge_from_flow(sid, flow_id=flow_id)
if knowledge is None:
    return {"status": "no_workflow", ...}
# 新：在 list 里找到与当前 plan_key 匹配的 item
items = resolve_plan_knowledge(sid, flow_id=flow_id)
knowledge = next((k for k in items if k.get("plan_key") == plan_key), None)
if knowledge is None:
    return {"status": "no_workflow", ...}
```

### 2.4 `tool.py` 返回格式变化

返回从单个结果改为 `{"items": [...]}` 列表。这是 API 层面的 breaking change（agent 消费的 JSON 结构变了），但 `workflow_replay` 是 main-only 工具，agent 首次调用时看到新格式即可适应。

### 2.5 边界情况

| 场景 | 行为 |
|---|---|
| 只有 flow | list = [flow_knowledge] → 1 个脚本 ✅ |
| 只有 standalone todolist | list = [todo_knowledge] → 1 个脚本 ✅ |
| **有 flow + 有 standalone todo（积木）** | list = [flow_knowledge, todo_knowledge] → 2 个独立脚本、2 个 plan_key、2 份 journal ✅ |
| 有 flow + 0 条 standalone todo | list = [flow_knowledge] → 1 个脚本 ✅ |
| 无 flow 无 todo | list = [] → error "no plan" ✅ |
| todo goal_text 为空（全部空 content） | `goal_text = None` → path-based plan_key（与现有空 description 行为一致）✅ |
| TaskFlow-linked todo + standalone todo 混合 | linked todo 在 flow store 里（flow_knowledge 包含）；standalone todo 在 todo store 里（todo_knowledge 包含）→ 不重复 ✅ |

---

## 3. 实施步骤

| # | 内容 | 文件 | 改动量 |
|---|---|---|---|
| 1 | `plan_knowledge_from_todolist(session_id)` | `agent/tools/ldw/replay.py` | +35 行 |
| 2 | `resolve_plan_knowledge` 返回 `list[dict]` | `replay.py` | +15 行 |
| 3 | `tool.py` 三个 action 改为遍历 list | `ldw/tool.py:96,131,149` | 改 ~40 行 |
| 4 | `replay.py` compile-on-miss 改为 list 查找 | `replay.py:285,315` | 改 ~6 行 |
| 5 | 测试 | `tests/agent/tools/ldw/test_replay.py` + `test_tool.py` | +100 行 |

**不改**：`compile_plan_to_workflow`（compiler.py）、LDW engine（`_engine.py`）、`replay_plan` 签名、taskflow_adapter、TaskFlow store、todolist store、skill review / PTC 路径。

---

## 4. 验收

### 4.1 测试用例

1. `plan_knowledge_from_todolist("s1")`：3 条 standalone todo → 返回 dict，`step_id = "todo-<id>"`，`goal_text` = 前 3 条内容拼接
2. `plan_knowledge_from_todolist("s1")`：1 条 → 返回 1-step dict（不返回 None）
3. `plan_knowledge_from_todolist("s1")`：3 条 TaskFlow-linked（有 `flow_id`）+ 2 条 standalone → 只返回 2 条 standalone
4. `plan_knowledge_from_todolist("s1")`：空 → None
5. `plan_knowledge_from_todolist("s1")`：异常 → None、不抛
6. **`resolve_plan_knowledge("s1")`：只有 flow → 返回 [flow_knowledge]**
7. **`resolve_plan_knowledge("s1")`：只有 todo → 返回 [todo_knowledge]**
8. **`resolve_plan_knowledge("s1")`：有 flow + 有 todo → 返回 [flow_knowledge, todo_knowledge]（2 个独立 item，不 merge）**
9. **`resolve_plan_knowledge("s1")`：无 flow 无 todo → 返回 []**
10. **`resolve_plan_knowledge("s1")`：flow + todo，两个 plan_key 不同**（flow 的 goal = flow.description，todo 的 goal = todo 内容）→ 独立匹配
11. `workflow_replay(action="status")`：flow + todo → 返回 `{"items": [{source: "flow", ...}, {source: "todolist", ...}]}`
12. `workflow_replay(action="compile")`：flow + todo → 编译 2 个独立脚本，各自写入不同文件名（不同 plan_key）
13. `workflow_replay(action="replay")`：flow + todo → 各自独立 replay（独立 journal / fallback）
14. `replay_plan("s1", plan_key=todo_key)`：compile-on-miss 在 list 里找到匹配 plan_key 的 todo_knowledge → 编译 → replay
15. `workflow_replay(action="compile")`：无 flow 无 todo → error

### 4.2 手测

- agent 做 task A：用 TaskFlow flow（5 步）+ standalone todolist（3 条调试 todo）→ `workflow_replay(action="compile")` → 编译出 2 个独立脚本（flow_key + todo_key）
- 做 task B（与 task A 的 flow 结构类似、todo 不同）→ `workflow_replay(action="replay")` → flow 脚本命中（plan_key 匹配）、todo 脚本不命中 → **只 replay flow，不跑 task A 的调试 todo** ✅
- 做 task C（与 task A 的 todo 模式类似、flow 不同）→ todo 脚本命中、flow 不命中 → 只 replay todo ✅
- 做 task A 再次 → 两个都命中 → 各自独立 replay ✅

---

## 5. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 返回格式从单个改为 list（API breaking） | `workflow_replay` 是 main-only 工具，agent 首次调用看到新格式即适应；格式变更前先跑一轮 eval 验证 agent 能消费 `{"items": [...]}` |
| 两个独立 replay 各自 fallback 创建 TaskFlow flow，同一会话出现两个 flow | taskflow_adapter 创建新 flow 时用不同的 `ldw-<key>-<uuid>` 前缀（已有逻辑），两个 flow 独立调度、不冲突 ✅ |
| todo 的 goal_text（前 3 条拼接）不够区分性 | 200 字符通常够区分不同任务；若碰撞（两个不同 todo 列表前 3 条恰好相同），后续 todo 不参与 goal → plan_key 碰撞 → replay 误命中 → taskflow fallback 会发现 DAG 不匹配 → L2 正常跑（不崩，只是多一次 fallback 开销） |
| `replay_plan` 的 compile-on-miss 在 list 里找不到匹配 plan_key | `next(..., None)` → knowledge 为 None → 返回 `{"status": "no_workflow"}`（现有行为）✅ |
| PTC 与 LDW 的 plan_key 不一致 | PTC 用 `context["plan_key"]`（`_build_plan_context` 设的 `identity.key`，path-based）；LDW 用 `replay_plan_key(identity, session_id, goal_text)`（goal-aware）。两者是**独立系统**（PTC 脚本 lookup 在 `spawn/ptc_prefill.py`，LDW 脚本 lookup 在 `replay.py`），不交叉引用——plan_key 不一致不影响正确性 ✅ |

### Kill criteria

- 若 agent 消费 `{"items": [...]}` 格式困难（eval 失败率上升），降级方案：`workflow_replay` 保留单个返回格式，但内部遍历 list、合并结果为一个 dict（牺牲 API 清晰度换兼容性）
- 若两个独立 replay 在同一会话创建两个 TaskFlow flow 导致调度冲突，降级方案：replay 时只跑第一个命中的脚本（flow 优先于 todo），第二个跳过——牺牲并行 replay 换简单性
