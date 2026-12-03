# 计划：清理 microcompact 闲置触发死代码

- 日期：2026-12-03
- 状态：**待评审**
- 来源：microcompact 的 `time_based` 闲置触发逻辑（`_resolve_trigger` 的 idle 分支）是 ZCode parity 的意图，但接线错误——`maybe_local_microcompact` 只在压缩流程内部的 `_run_non_llm_strategies` 中调用，而压缩只在 `effective_tokens >= threshold` 时触发。闲置触发永远不可能独立于 token 压力运行，是死代码。

---

## 1. 死代码定位

| 位置 | 代码 | 问题 |
|---|---|---|
| `microcompact.py::_resolve_trigger` | `if now_ms - last_assistant_completed_at_ms >= _IDLE_MINUTES * 60_000: return "time_based"` | 只在压缩流程内调用，进入压缩流程时 token 已达阈值，必定走 `token_pressure` 分支 |
| `microcompact.py::_IDLE_MINUTES` | `SUMMARIZATION["microcompact_idle_threshold_minutes"]` | 配置项无实际消费者 |
| `overflow.py::_mark_assistant_completed` | `self._last_assistant_completed_ms[session_id] = time.monotonic() * 1000` | 只为 microcompact 闲置触发服务，但该触发永远不走 |
| `compression.py` 第 522 行 | `last_assistant_completed_at_ms=self._last_assistant_completed_ms.get(session_id)` | 传给 microcompact 但永远不触发 time_based |
| `core.py` 第 294 行 | `self._last_assistant_completed_ms: dict[str, float] = {}` | 字段声明，只为上述服务 |

## 2. 两个选项

### 选项 A：删除死代码（推荐）

承认闲置触发在当前架构下不可行，删除相关代码和配置。

### 选项 B：提到 before_model 独立运行（真正实现 ZCode parity）

把 `maybe_local_microcompact` 提到 `before_model` 钩子中独立运行，不依赖压缩流程触发。需要：在 `before_model` 中检查闲置时间 → 如果超阈值就跑 microcompact → 清理旧 tool result。但 `before_model` 不改 messages（只读 state），需要走 `RemoveMessage` 或 state 更新路径，改动面大。

## 3. 推荐：选项 A

删除死代码，不自欺欺人。如果将来真需要闲置触发，单独出计划做选项 B。

## 4. 改动（选项 A）

| 文件 | 改动 |
|---|---|
| `agent/middlewares/summarization/microcompact.py` | `_resolve_trigger` 删除 `time_based` 分支，只保留 `token_pressure`；删除 `_IDLE_MINUTES` 常量 |
| `agent/middlewares/summarization/overflow.py` | 删除 `_mark_assistant_completed` 方法及其两处调用（第 795、839 行） |
| `agent/middlewares/summarization/core.py` | 删除 `_last_assistant_completed_ms` 字段声明（第 294 行） |
| `agent/middlewares/summarization/compression.py` | 删除 `last_assistant_completed_at_ms` 参数传递（第 522 行） |
| `agent/middlewares/summarization/microcompact.py` | 删除 `maybe_local_microcompact` 的 `last_assistant_completed_at_ms` 和 `now_ms` 参数 |
| `config/features/agent_side/summarization.py` | 删除 `microcompact_idle_threshold_minutes` 配置项 |
| `tests/agent/middlewares/test_microcompact.py` | 删除 time_based 相关测试 |

## 5. 不做

- 不做选项 B（提到 before_model 独立运行）——改动面大，当前无需求
- 不删 `maybe_local_microcompact` 本身——`token_pressure` 触发路径有效
- 不删 `prune_tool_outputs` / `dedup_tool_outputs`——它们独立于 microcompact

## 6. 验收

- microcompact 只在 token 压力达到阈值时触发（压缩流程内）
- 不再有 `time_based` / `_IDLE_MINUTES` / `_last_assistant_completed_ms` 相关代码
- microcompact 测试只覆盖 `token_pressure` 触发
- 现有 `token_pressure` 路径行为不变
