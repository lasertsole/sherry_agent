# Sherry 运行时问题：剩余修复计划（2026-12-10）

> 配套文档：`TODO/sherry-runtime-bugs-evidence.md`、`TODO/post-compaction-deviations.md`。
> 本文只列**尚未实施**的项；已修复的三项见 §0，不再展开。

## 0. 已修复（本轮）

| 项 | 改动 | 回归测试 |
|---|---|---|
| `ast_grep_search` / `ast_grep_rewrite` 把“无匹配”报成错误 | `agent/tools/code_intel/ast_grep/runner.py`：退出码 1（无匹配、stderr 空）→ `ok=True, records=[]` | `tests/agent/tools/code_intel/ast_grep/test_runner.py`（exit 1、搜索空结果、改写预览空结果） |
| `terminal` 缺 `commands` 时自造 `[None]`、不认 `command` | `agent/tools/terminal/_internal/schema.py`：只把裸字符串包成 list；接受 `command` 别名；缺失交给 pydantic 报 `Field required` | `tests/agent/middlewares/humanInTheLoop/test_hitl_characterization.py` |
| VERIFY todo 在“始终没有 reviewer”时无法关闭 | `agent/middlewares/todo_continuation/core.py` + `agent/tools/todolist/stagnation_tracker.py` + `config/features/agent_side/todolist_infra.py`：`verify_no_reviewer_turns`（2）轮后注入 `[SYSTEM DIRECTIVE: VERIFY WITHOUT A REVIEWER]`，复用 exhausted 标志允许 cancel | `tests/agent/middlewares/test_plan_continuation.py`（4 条） |

## 1. P1 · `python_repl` 的 import 失败不可诊断

**现象**：`import subprocess` → `ImportError('__import__ not found')`（报告第 5 项）。

**定性**：受限 builtins 去掉了 `__import__` 是安全设计，不是 bug；但错误是解释器内部噪声，
工具描述（上游原文）也没有说明不能用 import，模型会反复试。

**改动点**：
1. `agent/tools/python_repl.py::_run_with_timeout` 在 `validate_restricted_code` 之后加一次
   `ast.parse` 扫描 `ast.Import` / `ast.ImportFrom`（**不要**放进共用的
   `agent/tools/pub_base/safe_exec.py`：PTC 有受控 `__import__` 白名单，会被误伤），
   命中即返回一句明确提示：
   `Error: python_repl runs with restricted builtins and cannot import modules. Use terminal (shell / rg) or the file tools instead.`
2. 可选：在 `PythonReplInput` 的 description 里加一句同样的限制（需同步
   `tests/agent/tools/test_tool_schema_goldens.py` 的金快照）。

**验收**：新增单测：`query="import os"` 不启动子进程、返回上述提示；普通代码不受影响；
PTC 的 import 白名单测试保持通过。

## 2. P2 · 两份证据文档的归因需要纠正

两份文档把两件事归给 Sherry 产品缺陷，实际是驱动脚本的选择：

1. **`GraphRecursionError`（R1 / 第 1 项）**：`/tmp/sherry_anon_shortterm.py:38,114` 把
   `recursion_limit` 显式设为 1000 / 1200；`pub/func/build_agent_config.py` 不设置该值，
   生产走 LangGraph 默认 **10007**（`.venv/.../langgraph/_internal/_config.py:43`）。
   应改为“驱动脚本把预算压到库默认的十分之一”，而不是“Sherry 递归预算耗尽”。
   产品侧可选的改进是“接近上限时注入收尾指令”，属新特性，不列入本计划。
2. **final answer 未捕获（第 2 项）**：`/tmp/sherry_anon_shortterm.py:67-76` 只找
   “无 `tool_calls` 的 AIMessage”，132-148 的空消息重入只是重放状态。应改为脚本层问题；
   修复方式是改用 `agent/state_port.py` 读最后一条 assistant 文本，或把“回合以工具调用
   结束”单独记一类。

**改动点**：编辑两份文档对应段落（只改定性与证据指向，不改历史事实）；`R1` 代号保留，
但在原因表里注明“外部驱动参数”。

## 3. P2 · 驱动脚本（仓库外，`/tmp/sherry_anon_shortterm.py`）

1. 去掉 `RECURSION_LIMIT` 的 1000 默认值，或至少提到 10007 并显式打印；
2. `final_text()` 改为读最后一条 `AIMessage`（含 tool_calls 时取 content），并在
   报告里区分 `ended_on_tool_call` / `interrupted` / `no_assistant_text`；
3. 若要长期复用，建议移入 `scripts/eval/` 或 Anon 仓库，而不是留在 `/tmp`。

## 4. P3 · 文件工具的易用性（非 bug，可选）

- `read_file` 传目录时返回目录列表而不是单行错误（`read_file.py:542-546`）；
- `search_files` 传文件时按单文件搜索（`search_files.py:348-352`）；
- `search_files.context` 超过 5 时截断而不是校验失败（`search_files.py:272-277`）。

这三项只减少无效工具轮次，不影响正确性；建议在前四项完成后再评估。

## 5. 不在本计划内

- Anon 侧已修复/已记录的项（四语 i18n、可选链赋值、乐队总谱页面、WAV 导出、倚音时序、
  MIDI 导入、dynamics→velocity）属于另一个仓库的目标偏差，不在这里重复。
- `write_file` 拒绝覆盖未读文件是既定保护，不改。
