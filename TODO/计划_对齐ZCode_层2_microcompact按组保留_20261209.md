# 计划 B：Layer 2 对齐 ZCode——microcompact 改为按组保留

- 日期：2026-12-09
- 目标：与 ZCode 完全一致——按"组"保留（consecutive tool results between assistant messages），保留最近 5 组，所有 compactable 工具统一处理。

---

## 1. ZCode 的实现

```typescript
// ZCode microcompact.ts
DEFAULT_MICROCOMPACT_KEEP_RECENT_TOOL_RESULTS = 5;  // 5 组

// collectCompactableToolResultGroups:
// 遍历消息，遇到 assistant turn 开始新组，连续 tool results 归入同一组
// → groups = [[tool1, tool2], [tool3], [tool4, tool5, tool6], ...]
//
// keepCount = 5 组
// clearGroupCount = groups.length - 5
// toClear = groups.slice(0, clearGroupCount).flat()  // 清最早的组
// toKeep = groups.slice(clearGroupCount)               // 保留最近 5 组
//
// 清理：toClear 里的每个 tool result → content 替换为
//   "[Old tool result content cleared]"
```

## 2. Sherry 当前状态

```python
# Sherry microcompact.py
keep_from = len(messages) - _KEEP_RECENT  # 按消息数保留
# 遍历所有消息，index < keep_from 的 compactable tool result → 替换为 marker
```

**差异**：Sherry 按"消息条数"保留（最近 N 条消息里的 tool result 不清），ZCode 按"组"保留（最近 5 组 tool results 不清）。

**影响**：
- Sherry：如果最近 5 条消息里有 2 条 AIMessage（无 tool calls），则只保留了 3 条 tool results
- ZCode：保留最近 5 组 tool results，每组可能含多个 tool results，总共可能 5-15+ 条

## 3. 改动

### 3.1 `microcompact.py` — 改为按组保留

**文件**：`agent/middlewares/summarization/microcompact.py`

替换 `maybe_local_microcompact` 的保留逻辑：

before:
```python
keep_from = len(messages) - _KEEP_RECENT
updated = list(messages)
saved = 0
for index, message in enumerate(messages):
    if index >= keep_from:
        break
    if not isinstance(message, ToolMessage):
        continue
    if not _is_compactable(message.name or "", tools_by_name or {}):
        continue
    if _has_media(message.content) or _is_cleared(message.content):
        continue
    before = estimate_msg_tokens(message)
    replacement = message.model_copy(update={"content": CLEARED_MARKER})
    saved += max(0, before - estimate_msg_tokens(replacement))
    updated[index] = replacement
```

after:
```python
# ── 按"组"保留（与 ZCode collectCompactableToolResultGroups 对齐）──
# 一组 = 连续的 compactable tool results（在两个 assistant turn 之间）
groups: list[list[int]] = []  # 每组是 message index 列表
current_group: list[int] = []

for index, message in enumerate(messages):
    if isinstance(message, AIMessage) and getattr(message, "tool_calls", None):
        # assistant turn with tool calls → 开始新组
        if current_group:
            groups.append(current_group)
        current_group = []
        continue
    if isinstance(message, ToolMessage):
        if _is_compactable(message.name or "", tools_by_name or {}):
            if not _has_media(message.content) and not _is_cleared(message.content):
                current_group.append(index)
        continue
    # non-tool, non-assistant-with-calls → 组结束
    if current_group:
        groups.append(current_group)
        current_group = []

if current_group:
    groups.append(current_group)

# 保留最近 N 组，清理更早的
keep_count = _KEEP_RECENT  # 5
clear_groups = groups[:-keep_count] if len(groups) > keep_count else []
to_clear: set[int] = set()
for group in clear_groups:
    to_clear.update(group)

updated = list(messages)
saved = 0
for index in sorted(to_clear):
    message = messages[index]
    before = estimate_msg_tokens(message)
    replacement = message.model_copy(update={"content": CLEARED_MARKER})
    saved += max(0, before - estimate_msg_tokens(replacement))
    updated[index] = replacement
```

### 3.2 配置对齐

```python
# config/features/agent_side/summarization.py
"microcompact_keep_recent_tool_results": 5,  # 5 组（已有，值不变）
```

值已经是 5，不需要改。只是保留单位从"消息条数"改为"组数"。

### 3.3 compactable 工具列表对齐

ZCode 硬编码列表：`["Read", "Bash", "Grep", "Glob", "WebFetch", "WebSearch", "Edit", "Write", "ApplyPatch"]`

Sherry 用 tool metadata `compactable` 字段——机制一致，只是发现方式不同。保留不改。

## 4. 改动文件

| 文件 | 动作 |
|---|---|
| `agent/middlewares/summarization/microcompact.py` | 保留逻辑从"消息条数"改为"组数"（~30 行替换） |
