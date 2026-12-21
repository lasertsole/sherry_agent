# DeepSWE Eval 补齐 code-intel 使用指标计划

> **日期**: 2026-12-21
> **目标**: 为 deepswe eval 补齐 code-intel 工具使用次数指标，与 gaia suite 对齐
> **现状**: deepswe 不 import `code_intel_tracker` / `score_reporter`，report 里无 code-intel 指标。gaia 已完整接入。

## 改动

### 1. per-task 指标 — `evals/deepswe/suite.py`

在 `:1294`(`exploration` 之后)加:

```python
from evals.shared.code_intel_tracker import analyze_code_intel

# 在 per-task result 构建处(~:1294)
result["code_intel_usage"] = analyze_code_intel(
    task.task_id,
    result["tool_names"],  # 已在 :1253 备好
    messages,              # 需从 session 读取(见下)
)
```

`messages` 来源: gaia 用 `read_messages(session_id)` 从 checkpoint 读。deepswe 的 `local_agent_worker.py` / `local_driver.py` 已有 session_id，可在 task 执行后读 messages 传入。

如果 deepswe 的 per-task 构建处拿不到 messages(可能 session 已关闭)，替代方案: 只传 `tool_names`，跳过 `record_transcript`(降级检测)。`analyze_code_intel` 的 `record_transcript` 是可选的(messages 为空时跳过)。

```python
# 降级方案(无 messages):
result["code_intel_usage"] = analyze_code_intel(
    task.task_id,
    result["tool_names"],
    [],  # 空 messages → 跳过 degraded 检测，仍有 tool_calls / total / lsp_vs_grep_ratio
)
```

### 2. 顶层汇总 — `evals/deepswe/suite.py`

在 `:921`(`skill_eval` 之后)加:

```python
from evals.shared.score_reporter import code_intel_summary

# 在 report dict 构建处(~:921)
report["code_intel_summary"] = code_intel_summary(results)
```

`code_intel_summary`(`score_reporter.py:107-131`)聚合所有 task 的 `code_intel_usage`，输出:
- `total_code_intel_calls`(全部 task 的 code-intel 调用总数)
- `by_tool`(per-tool 计数，按次数降序)
- `degraded_calls` / `degraded_rate`(降级调用数/率)
- `lsp_vs_grep_ratio`(精确工具 vs grep 的比例)
- `code_intel_available`(是否有 code-intel 工具被调用)

### 3. messages 获取 — `evals/deepswe/local_agent_worker.py` 或 `local_driver.py`

在 task 执行完成后、result 构建前，读取 session messages:

```python
from agent.state_port import read_messages

# task 执行后
messages = await read_messages(session_id)
# 传入 result 构建
```

如果 `read_messages` 在 task 结束后 session 已关闭时不可用，改在 task 执行流程内缓存 messages(执行结束时立即读)。

### 4. external_bench publish 对齐 — `evals/external_bench.py`

`publish`(`:1424-1481`)目前只打印 `aggregate`。加一行打印 `code_intel_summary`:

```python
# 在 publish 的打印段(~:1440)
if "code_intel_summary" in report:
    ci = report["code_intel_summary"]
    logger.info("Code-intel: total={}, by_tool={}, degraded={}, lsp_vs_grep={}",
                ci.get("total_code_intel_calls", 0),
                ci.get("by_tool", {}),
                ci.get("degraded_calls", 0),
                ci.get("lsp_vs_grep_ratio", {}))
```

## 输出指标

补齐后 deepswe report 新增:

| 指标 | 层级 | 说明 |
|---|---|---|
| `code_intel_usage.tool_calls` | per-task | per-tool 计数字典(`{"explore": 5, "lsp_goto_definition": 3, ...}`) |
| `code_intel_usage.total_code_intel_calls` | per-task | code-intel 工具调用总数 |
| `code_intel_usage.degraded_calls` | per-task | 降级调用数(fail-open/错误) |
| `code_intel_usage.degraded_reasons` | per-task | 降级原因(前 10 条) |
| `code_intel_usage.lsp_vs_grep_ratio` | per-task | 精确工具 vs grep 比例 |
| `code_intel_usage.code_intel_available` | per-task | 是否有 code-intel 被调用 |
| `code_intel_summary.total_code_intel_calls` | 顶层 | 全部 task 汇总 |
| `code_intel_summary.by_tool` | 顶层 | per-tool 汇总 |
| `code_intel_summary.degraded_calls` / `degraded_rate` | 顶层 | 降级汇总 |
| `code_intel_summary.lsp_vs_grep_ratio` | 顶层 | 精确 vs grep 比例汇总 |

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `evals/deepswe/suite.py` | +`analyze_code_intel` per-task ~5行; +`code_intel_summary` 顶层 ~3行 | ~8行 |
| `evals/deepswe/local_agent_worker.py` 或 `local_driver.py` | +读 messages 传入 ~5行 | ~5行 |
| `evals/external_bench.py` | +publish 打印 code_intel_summary ~5行 | ~5行 |

**总计**: ~18行

## 验证

```bash
# 跑一个 deepswe task，检查 report 里有没有 code_intel 字段
uv run pytest tests/evals/test_deepswe_tool_batching.py -q  # 现有测试不 break

# 检查 report JSON
# 跑完后 cat results_dir/report.json | jq '.code_intel_summary'
# cat results_dir/report.json | jq '.tasks[0].code_intel_usage'
```

## 风险

- **messages 读取时机**: task 结束后 session 可能已关闭。如果 `read_messages` 失败，降级为空 messages(跳过 degraded 检测，仍有 tool_calls 统计)。
- **`tool_names` 数据完整性**: `suite.py:1253` 的 `tool_names` 是从每轮 `tool_names` 累加的 dict。如果 code-intel 工具名拼写不一致(如 `lsp_goto_definition` vs `lsp_goto_definition_tool`)，tracker 的 `CODE_INTEL_TOOLS` 匹配会漏。需确认 deepswe 的 `tool_names` key 与 `CODE_INTEL_TOOLS` 一致。
