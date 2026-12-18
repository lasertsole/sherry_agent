# last_user_idx 一致性修复计划

> **日期**: 2026-12-17
> **问题**: `compression.py:706-713` 的 `last_user_idx` 保护用裸 `isinstance(messages[i], HumanMessage)` 而非 `is_user_message(messages[i])`,与摘要侧所有其他读取者不一致。system-reminder 的 HumanMessage 理论上能匹配,虽然注入顺序保证实际无害,但属于代码一致性缺陷。

## 问题验证

### 不一致的代码

`agent/middlewares/summarization/compression.py:705-716`:

```python
if not self._compress_last_turn:
    last_user_idx = next(
        (
            i
            for i in range(len(messages) - 1, -1, -1)
            if isinstance(messages[i], HumanMessage),  # ← 裸 isinstance
        ),
        None,
    )
    if last_user_idx is not None and cutoff > last_user_idx:
        cutoff = last_user_idx
```

### 摘要侧的一致用法(对比)

| 调用方 | 文件:行号 | 判断方式 |
|---|---|---|
| `_serialize_for_summary` | `summary_generation.py:254` | `is_user_message(msg)` |
| `_build_static_fallback_summary` | `summary_generation.py:389` | `is_user_message(msg)` |
| `_latest_human_eviction_ref` | `summary_generation.py:365` | `is_user_message(msg)` |
| **`last_user_idx`** | `compression.py:706` | **`isinstance(..., HumanMessage)`** ← 不一致 |

### 实际无害的原因(但仍应修)

1. reminder_catalog 注入顺序: reminder 放在用户消息**之前**(`dynamic.py:155-162`),真实用户消息在最后
2. 反向扫描从末尾开始,先命中真实用户消息,不会落到 reminder 上
3. 最坏情况(子 agent/cron session 的 tail 以 reminder 结尾且无后续用户消息): `last_user_idx` 落在 reminder 上 → cutoff 被提前拉回 → **过度保护**(多留消息不压缩),不会把 reminder 当用户请求填入 `latest_user_request`

### 为什么要修

- 代码一致性: 摘要侧 4 个调用方中 3 个用 `is_user_message`,只有这里用裸 `isinstance`
- 防御性: 如果未来注入顺序变化(reminder 出现在用户消息之后),裸 `isinstance` 会误匹配
- 可读性: `is_user_message` 明确表达意图("找最后一条真实用户消息"),裸 `isinstance` 需要读者自己推断

## 设计方案

### 改动: `compression.py:706` 一行

```python
# 旧:
if isinstance(messages[i], HumanMessage),
# 新:
if is_user_message(messages[i]),
```

### import

`compression.py` 已 import `_SUMMARY_LC_SOURCE`(`:53`)和 `_filter_summary_messages`(`:56`)from `summary_generation`,但**未 import `is_user_message`**。需新增:

```python
from pub.func.message.classify import is_user_message
```

放在文件顶部的 import 区(与现有 `from pub.func.message.system_reminder import ...` 等并列,如果有的话;或在 `:53` 附近)。

### 副作用分析

改后,`last_user_idx` 只匹配 `metadata.origin == "user"` 的 HumanMessage。影响:

- **正常用户会话**: 无变化(用户消息 `origin == "user"`,与之前 `isinstance` 结果一致)
- **子 agent/cron 会话**: 如果 tail 里没有 `origin == "user"` 的消息(子 agent 的输入来源是 task/cron),`last_user_idx` 变成 `None` → 不做 cutoff 回拉保护。这是**正确的**——子 agent/cron 会话没有"用户消息"需要保护,之前的裸 `isinstance` 会误保护 reminder/注入消息
- **file restore 消息**(`compression.py:251-254` 的 `[Post-compact file restore]` HumanMessage,`metadata={"internal": True}`): 不再被 `last_user_idx` 匹配。这是**正确的**——file restore 不是用户消息,不应触发 cutoff 保护

## 关联功能

| 关联功能 | 文件:行号 | 关系 | 说明 |
|---|---|---|---|
| `_determine_cutoff` | `compression.py:685-717` | **直接改动** | `last_user_idx` 判断从 `isinstance` 改为 `is_user_message` |
| `is_user_message` | `pub/func/message/classify.py:25-47` | **依赖** | 正向测试 `metadata.origin == "user"` |
| `_serialize_for_summary` | `summary_generation.py:254` | **一致化目标** | 已用 `is_user_message`,改动后一致 |
| `_build_static_fallback_summary` | `summary_generation.py:389` | **一致化目标** | 已用 `is_user_message` |
| `_latest_human_eviction_ref` | `summary_generation.py:365` | **一致化目标** | 已用 `is_user_message` |
| reminder_catalog 注入 | `dynamic.py:113-130` | **被动受益** | reminder 的 HumanMessage 不再被 `last_user_idx` 误匹配 |
| file restore 消息 | `compression.py:251-254` | **被动受益** | `[Post-compact file restore]` 不再被误匹配 |

## 可能影响的功能

| 功能 | 影响 | 风险 | 原因 |
|---|---|---|---|
| **cutoff 位置** | 子 agent/cron 会话可能不再做 `last_user_idx` 回拉保护 | **低** | 这些会话没有 `origin == "user"` 的消息,回拉保护本就不该触发 |
| **正常用户会话** | 无变化 | **低** | 用户消息 `origin == "user"`,匹配结果与 `isinstance` 一致 |
| **压缩后 file restore** | file restore 消息不再触发 cutoff 保护 | **低(正面)** | file restore 不是用户消息,不应被保护 |

## 测试清单

### 必须回归

| 测试 | 覆盖什么 |
|---|---|
| `last_user_idx` 不匹配 reminder | tail 末尾是 reminder HumanMessage → `last_user_idx` 为 None 或指向更早的真实用户消息 |
| `last_user_idx` 匹配真实用户消息 | tail 末尾是 `origin == "user"` 的 HumanMessage → 正常保护 |
| `last_user_idx` 不匹配 file restore | tail 含 `[Post-compact file restore]` HumanMessage → 不触发回拉 |
| 子 agent 会话无用户消息 | 全部消息 `origin != "user"` → `last_user_idx` 为 None → 不回拉 |

### 现有测试回归

| 测试 | 文件 | 需更新? |
|---|---|---|
| 压缩 cutoff 测试 | `tests/agent/middlewares/test_compression*.py` | 验证现有 cutoff 行为不变(正常用户会话) |

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `agent/middlewares/summarization/compression.py` | +import `is_user_message` ~1行; 改 `isinstance` → `is_user_message` ~1行 | ~2行 |
| `tests/agent/middlewares/test_last_user_idx.py` | 新文件 | ~40行 |

**总计**: ~42行

## 验证命令

```bash
uv run pytest tests/agent/middlewares/test_last_user_idx.py -q
uv run pytest tests/agent/middlewares/test_compression*.py -q -k "not llm_e2e"
uv run pytest tests/agent/middlewares -q -k "not llm_e2e"
uv run --with ruff ruff check agent/middlewares/summarization/compression.py
```
