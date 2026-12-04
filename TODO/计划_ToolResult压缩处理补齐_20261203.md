# 计划：Tool Result 压缩处理补齐（metadata 驱动）

- 日期：2026-12-03
- 状态：**待评审**
- 修订：2026-12-04，从写死名单改为 tool metadata 驱动；更新到 dev 分支（已含 desktop CUA 工具）

---

## 1. 问题

当前 prune_tool_outputs 和 microcompact 用**写死的字符串名单**匹配工具：

```python
# prune — 写死 dict key
_TOOL_SUMMARY_TEMPLATES = {"read_file": ..., "terminal": ...}

# microcompact — 写死 frozenset
"microcompact_compactable_tools": frozenset({"read_file", "terminal", ...})
```

问题：
- 新增工具忘了加名单 → 走 default（泄露前 100 字符）或不被清理
- 工具改名 → 名单失效
- 子 agent 的 code intel 工具（17 个）全部走 default
- 维护散落在 config + pub 两个地方

`parallel_safety.py` 已有双轨制先例——先查写死名单，再查 tool metadata（`concurrent_safe`/`side_effect_scope`）。本计划把 prune 和 microcompact 也改成 metadata 驱动。

---

## 2. 方案：tool metadata 驱动

### 2.1 新增两个 metadata 字段

每个工具定义时声明：

```python
class SkillViewTool(BaseTool):
    name: str = "skill_view"
    metadata: dict = {
        "concurrent_safe": True,             # parallel_safety 已用
        "compactable": True,                 # ← 新增：microcompact 可清理
        "prune_summary": "skill content",    # ← 新增：prune 摘要前缀
    }
```

| 字段 | 类型 | 用途 | 默认 |
|---|---|---|---|
| `compactable` | `bool` | microcompact 可清理 | `False`（保守，新工具默认不清理） |
| `prune_summary` | `str` | prune 摘要前缀（如 `"skill content"`、`"DOM tree"`） | 工具名（fallback） |

### 2.2 prune_tool_outputs 改为从 metadata 读

**文件**：`pub/func/message/tool_output_prune.py`

```python
# 改前：写死 dict
_TOOL_SUMMARY_TEMPLATES = {"read_file": lambda r: ..., "terminal": lambda r: ...}
template = _TOOL_SUMMARY_TEMPLATES.get(tool_name, _DEFAULT_TEMPLATE)

# 改后：从 tool metadata 读
def _summarize_tool_result(tool: BaseTool | None, tool_name: str, result_text: str) -> str:
    content_len = len(result_text)
    meta = getattr(tool, "metadata", None) or {} if tool else {}
    prefix = meta.get("prune_summary") or tool_name

    # 有专属格式的工具保留自定义逻辑
    if tool_name == "terminal":
        return f"[terminal] exit_code={_extract_exit_code(result_text)}, output {content_len} chars"
    if tool_name in ("read_file", "python_repl", "execute_code"):
        return f"[{tool_name}] output {content_len} chars, {_count_lines(result_text)} lines"

    # 通用：metadata.prune_summary 作为前缀
    return f"[{prefix}] {content_len} chars"
```

少数工具（terminal/read_file/python_repl）有专属格式（提取 exit code、行数等），保留自定义逻辑。其余工具用 metadata 的 `prune_summary` 作为前缀。

### 2.3 microcompact 改为从 metadata 读

**文件**：`agent/middlewares/summarization/microcompact.py`

```python
# 改前：写死 frozenset
_COMPACTABLE = SUMMARIZATION["microcompact_compactable_tools"]
if (message.name or "") not in _COMPACTABLE: ...

# 改后：从 tool metadata 读
def _is_compactable(tool_name: str, tools_by_name: dict[str, BaseTool]) -> bool:
    tool = tools_by_name.get(tool_name)
    if tool is None:
        return False
    meta = getattr(tool, "metadata", None) or {}
    return bool(meta.get("compactable", False))
```

### 2.4 删除写死名单

| 删除 | 文件 |
|---|---|
| `_TOOL_SUMMARY_TEMPLATES` dict | `pub/func/message/tool_output_prune.py` |
| `microcompact_compactable_tools` frozenset | `config/features/agent_side/summarization.py` |
| `READ_ONLY_TOOLS` frozenset | `agent/tools/parallel_safety.py`（改为纯 metadata） |

`parallel_safety.py` 的 `READ_ONLY_TOOLS` 也同步改为纯 metadata——当前双轨制（先查名单再查 metadata）简化为只查 metadata。

---

## 3. 每个工具的 metadata 声明

### 主 agent 工具

| 工具 | `compactable` | `prune_summary` | `concurrent_safe` | 备注 |
|---|:---:|---|:---:|---|
| `read_file` | ✅ | `"file content"` | ✅ | 已在 READ_ONLY_TOOLS |
| `write_file` | ✅ | `"file write"` | ❌ | 已在 microcompact |
| `patch_file` | ✅ | `"patch"` | ❌ | 已在 microcompact |
| `search_files` | ✅ | `"search results"` | ✅ | 已在 READ_ONLY_TOOLS |
| `terminal` | ✅ | `"terminal output"` | ❌ | 专属格式（exit code） |
| `python_repl` | ✅ | `"repl output"` | ❌ | 专属格式（行数） |
| `execute_code` | ✅ | `"code output"` | ❌ | 子 agent 专属 |
| `web_search` | ✅ | `"search results"` | ✅ | |
| `web_fetch` | ✅ | `"page content"` | ✅ | |
| `browser` | ✅ | `"browser"` | ❌ | snapshot/console/network 可大 |
| `browser_evaluate` | ✅ | `"js evaluate"` | ❌ | |
| `skill_view` | ✅ | `"skill content"` | ✅ | |
| `skill_list` | ✅ | `"skill catalog"` | ✅ | |
| `skill_manage` | ❌ | `"skill manage"` | ❌ | 结果可能后续需要 |
| `memory` | ✅ | `"memory"` | ❌ | |
| `image_generation` | ❌ | `"image gen"` | ❌ | 图片不走文本 prune |
| `question` | ❌ | — | ❌ | 短结果 |
| `compact_now` | ❌ | — | ❌ | 短结果 |
| `message_search` | ✅ | `"message search"` | ✅ | 已在 READ_ONLY_TOOLS |
| `terminal_bg` | ✅ | `"bg terminal"` | ✅ | 已在 READ_ONLY_TOOLS |
| `todo` | ❌ | `"todo"` | ❌ | 短结果 |
| `taskflow` | ❌ | `"taskflow"` | ❌ | 短结果 |
| `taskflow_inspect` | ✅ | `"taskflow inspect"` | ✅ | 已在 READ_ONLY_TOOLS |
| `enter_plan_mode` | ❌ | — | ❌ | 短结果 |
| `exit_plan_mode` | ❌ | — | ❌ | 短结果 |
| `amend_intent` | ❌ | — | ❌ | 短结果 |
| `high_risk_guard` | ❌ | — | ❌ | 短结果 |

### 子 agent code intel 工具

| 工具 | `compactable` | `prune_summary` | `concurrent_safe` |
|---|:---:|---|:---:|
| `explore` | ❌ | `"code explore"` | ✅ |
| `callers` | ✅ | `"callers"` | ✅ |
| `callees` | ✅ | `"callees"` | ✅ |
| `impact` | ✅ | `"impact"` | ✅ |
| `path` | ✅ | `"path"` | ✅ |
| `semantic_code_search` | ✅ | `"semantic search"` | ✅ |
| `ast_grep_search` | ✅ | `"ast-grep search"` | ✅ |
| `ast_grep_rewrite` | ❌ | `"ast-grep rewrite"` | ❌ |
| `lsp_goto_definition` | ✅ | `"lsp goto"` | ✅ |
| `lsp_hover` | ❌ | `"lsp hover"` | ✅ | 短结果 |
| `lsp_find_references` | ✅ | `"lsp references"` | ✅ |
| `lsp_workspace_symbol` | ✅ | `"lsp symbols"` | ✅ |
| `lsp_call_hierarchy` | ✅ | `"lsp call hierarchy"` | ✅ |
| `lsp_rename` | ❌ | `"lsp rename"` | ❌ |
| `lsp_diagnostics` | ✅ | `"lsp diagnostics"` | ✅ |
| `lsp_format` | ❌ | `"lsp format"` | ❌ |
| `lsp_status` | ❌ | — | ✅ | 短结果 |

### 子 agent 运行时工具

| 工具 | `compactable` | `prune_summary` | `concurrent_safe` |
|---|:---:|---|:---:|
| `sessions_spawn` | ❌ | — | ❌ | 短状态 |
| `sessions_kill` | ❌ | — | ❌ | 短结果 |
| `sessions_send` | ❌ | — | ❌ | 短结果 |
| `sessions_steer` | ❌ | — | ❌ | 短结果 |
| `sessions_yield` | ❌ | — | ❌ | 短结果 |
| `agents_list` | ✅ | `"agents list"` | ✅ |
| `subagents_list` | ✅ | `"subagents list"` | ✅ |

### 待实现

dev 分支已实现 `desktop`（12 action：screenshot/get_state/click/drag/type/press_key/scroll/list_apps/list_windows/focus_app/set_value/check_state）。`web_search`/`web_fetch` 尚未合并为 `web`。

| 工具 | `compactable` | `prune_summary` | `concurrent_safe` | 状态 |
|---|:---:|---|:---:|---|
| `desktop` | ✅ | `"desktop"` | ❌ | ✅ 已实现（dev） |
| `web`（合并后） | ✅ | `"web"` | ✅ | 待合并 |

---

## 4. 实施顺序与依赖

本计划与其他合并计划有依赖关系：

```
推荐顺序：
  1. 先实施 ToolResult 计划（metadata 改造）
     → 在当前工具名上加 metadata（taskflow_flow/taskflow_step/todowrite/todoread/web_search/web_fetch）
  2. 再实施合并计划（todo/taskflow/web）
     → 工具改名时 metadata 跟着走，无需再改 prune/microcompact/parallel_safety
```

如果合并计划先实施：
- 工具名已改（taskflow/todo/web），ToolResult 计划直接在新工具名上加 metadata
- 不影响实施，但 metadata 表里的 `web_search`/`web_fetch`/`taskflow_flow` 等条目应改为合并后的 `web`/`taskflow`

## 5. 改动清单

| 文件 | 改动 |
|---|---|
| 每个工具类定义 | 加 `metadata["compactable"]` + `metadata["prune_summary"]` |
| `pub/func/message/tool_output_prune.py` | `_summarize_tool_result` 改为从 tool metadata 读 `prune_summary`；删除 `_TOOL_SUMMARY_TEMPLATES` dict（保留 terminal/read_file/python_repl 专属格式） |
| `agent/middlewares/summarization/microcompact.py` | `_COMPACTABLE` 改为从 tool metadata 读 `compactable`；需要传入 `tools_by_name` |
| `agent/tools/parallel_safety.py` | `READ_ONLY_TOOLS` 删除，`tool_is_parallel_safe` 改为纯 metadata（已有 `concurrent_safe`/`side_effect_scope` 逻辑） |
| `config/features/agent_side/summarization.py` | 删除 `microcompact_compactable_tools` 配置项 |

---

## 5. 验收

| 条件 | 结果 |
|---|---|
| 新增工具只需在工具类定义里加 `metadata` | 自动被 prune/microcompact/parallel_safety 覆盖 |
| 工具改名 | metadata 跟着工具走，名单不会失效 |
| 子 agent code intel 工具 | 有 `compactable=True` 的自动被清理，无需写死 |
| `_TOOL_SUMMARY_TEMPLATES` dict 不存在 | 从 metadata 读 `prune_summary` |
| `microcompact_compactable_tools` frozenset 不存在 | 从 metadata 读 `compactable` |
| `READ_ONLY_TOOLS` frozenset 不存在 | 从 metadata 读 `concurrent_safe` |
| terminal/read_file 保留专属格式 | exit code、行数等仍提取 |
