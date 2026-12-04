# 计划：统一 Tool Metadata Schema + 注册门禁

- 日期：2026-12-03
- 状态：**待评审**
- 依赖：ToolResult 压缩计划 + DelegationPressure 计划 + parallel_safety 的共同基础

---

## 1. 问题

多个中间件改为 metadata 驱动后，外部工具（MCP / 插件）的 metadata 不完整：

| 字段 | 内置工具 | MCP 工具（当前） |
|---|---|---|
| `high_risk` | 不设（默认 False） | ✅ 注入 True |
| `idempotent` | 不设 | ✅ 注入 False |
| `side_effect_scope` | 不设 | ✅ 注入 "system" |
| `concurrent_safe` | 部分声明 | ❌ 缺失 → parallel_safety 判为不安全 |
| `compactable` | 待加 | ❌ 缺失 → microcompact 不清理 |
| `prune_summary` | 待加 | ❌ 缺失 → 走 default（泄露 100 字符） |
| `delegation_pressure` | 待加 | ❌ 缺失 → 不计入压力 |
| `scope` | 声明 main_only | ❌ 缺失 |

MCP 工具已有部分注入（`mcp_plugin.py:231-235`），但不完整。插件工具、动态注册工具同样缺失。

---

## 2. 方案：统一 Schema + 注册门禁

### 2.1 定义 ToolMetadata schema

**文件**：`agent/tools/pub_base/tool_metadata.py`（新建）

```python
from __future__ import annotations
from typing import TypedDict

class ToolMetadata(TypedDict, total=False):
    """Sherry 工具的统一 metadata schema。

    分两类：
    - **必需字段**：工具定义时必须显式声明，`ensure_tool_metadata` 校验缺失则报错。
      错误的默认值会导致正确性问题（错误的 agent 层级 / 错误的并行行为）。
    - **选填字段**：有安全默认值，缺失时 `ensure_tool_metadata` 自动补全。
    """

    # ══ 必需字段（必须显式声明）═══════════════════════════════════
    scope: str                  # "main_only" | "subagent" | "both"
    # 决定哪些 agent 层级能看到此工具。错误的默认会暴露危险工具给子 agent
    # 或对主 agent 隐藏必需工具。无安全默认值。

    concurrent_safe: bool       # 只读/无副作用，可并行
    # 决定并行执行行为。错误的默认导致并行冲突或过度串行。
    # 工具作者必须显式判断：读操作 True，写操作 False。

    # ══ 选填字段（有安全默认值）═══════════════════════════════════
    # ── parallel_safety 补充 ──
    destructive: bool           # 默认 False：破坏性操作（删除/覆盖）
    side_effect_scope: str      # 默认 "unknown"："none" | "session" | "system"

    # ── ToolResult 压缩 ──
    compactable: bool           # 默认 False：microcompact 可清理旧 result
    prune_summary: str          # 默认 ""（用工具名）：prune 摘要前缀

    # ── DelegationPressure ──
    delegation_pressure: str    # 默认 ""（不计入）："count" | "exclude"

    # ── HITL ──
    high_risk: bool             # 默认 False（MCP 覆盖为 True）：需审批
    idempotent: bool            # 默认 False：幂等操作，重放安全

DEFAULT_TOOL_METADATA: ToolMetadata = {
    "destructive": False,
    "side_effect_scope": "unknown",
    "compactable": False,
    "prune_summary": "",        # 空 = 用工具名
    "delegation_pressure": "",  # 空 = 不计入
    "high_risk": False,
    "idempotent": False,
}

# MCP 工具的默认值（比内置工具更保守）
MCP_TOOL_METADATA: ToolMetadata = {
    **DEFAULT_TOOL_METADATA,
    "concurrent_safe": False,
    "scope": "main_only",
    "destructive": True,        # 未知 → 假设破坏性
    "side_effect_scope": "system",
    "compactable": False,       # 不清理 MCP 结果（内容不可预测）
    "prune_summary": "",        # 用工具名
    "delegation_pressure": "",  # 不计入压力
    "high_risk": True,
    "idempotent": False,
}

#: 必需字段：工具必须显式声明，ensure_tool_metadata 校验缺失则报错
REQUIRED_FIELDS: frozenset[str] = frozenset({"scope", "concurrent_safe"})
```

### 2.2 注册门禁：确保每个工具都有完整 metadata

**文件**：`agent/tools/pub_base/tool_metadata.py`（续）

```python
from langchain_core.tools import BaseTool

def ensure_tool_metadata(tool: BaseTool, *, defaults: ToolMetadata | None = None) -> BaseTool:
    """确保工具 metadata 完整。

    内置工具：校验必需字段（scope / concurrent_safe），补全选填字段。
    外部工具（MCP）：用 defaults 补全所有字段（包括必需的，因为外部工具
    不可能预先声明 Sherry 的 metadata）。

    在 build_main_tools() 和 build_subagent_runtime_tools() 的输出上统一调用。
    """
    meta = getattr(tool, "metadata", None)
    if not isinstance(meta, dict):
        meta = {}
        tool.metadata = meta
    base = defaults or DEFAULT_TOOL_METADATA

    # 外部工具（传了 defaults）：直接补全所有字段，包括必需的
    if defaults is not None:
        for key, default_value in base.items():
            meta.setdefault(key, default_value)
        return tool

    # 内置工具：必需字段必须已声明，缺失则报错
    for field in REQUIRED_FIELDS:
        if field not in meta:
            raise ValueError(
                f"Tool '{tool.name}' is missing required metadata field '{field}'. "
                f"Every built-in tool must explicitly declare scope and concurrent_safe. "
                f"Example: metadata = {{'scope': 'main_only', 'concurrent_safe': False}}"
            )

    # 选填字段：补全默认值
    for key, default_value in base.items():
        if key not in meta:
            meta[key] = default_value
    return tool
```

### 2.3 接入注册流程

**文件**：`agent/tools/__init__.py`

```python
from agent.tools.pub_base.tool_metadata import ensure_tool_metadata, MCP_TOOL_METADATA

def build_main_tools() -> list[BaseTool]:
    tools = tool_flatten(_MAIN_TOOLS_BUILDERS)
    # 门禁：确保每个工具的 metadata 完整
    for tool in tools:
        ensure_tool_metadata(tool)
    return tools
```

**文件**：`agent/tools/mcp_plugin.py`

```python
from agent.tools.pub_base.tool_metadata import ensure_tool_metadata, MCP_TOOL_METADATA

def build_mcp_tools(...) -> list[BaseTool]:
    tools = ...  # 从 MCP server 加载
    for tool in tools:
        ensure_tool_metadata(tool, defaults=MCP_TOOL_METADATA)
    return tools
```

### 2.4 子 agent 工具同样门禁

**文件**：`agent/tools/subagent/tools/runtime_tools.py`

```python
def build_subagent_runtime_tools() -> list[BaseTool]:
    for t in _SUBAGENT_RUNTIME_TOOLS:
        t.handle_tool_error = True
        ensure_tool_metadata(t)
    return list(_SUBAGENT_RUNTIME_TOOLS)
```

**文件**：`agent/tools/subagent/spawn/child_agent_factory.py`

code intel 工具同样门禁：
```python
from agent.tools.pub_base.tool_metadata import ensure_tool_metadata
for tool in build_code_intel_tools(session_id=session_id):
    ensure_tool_metadata(tool)
```

---

## 3. 默认值设计原则

| 字段 | 内置默认 | MCP 默认 | 理由 |
|---|---|---|---|
| `concurrent_safe` | `False` | `False` | 保守：未知工具不并行 |
| `destructive` | `False` | `True` | MCP 副作用不可知，假设破坏性 |
| `side_effect_scope` | `"unknown"` | `"system"` | MCP 可能影响系统 |
| `compactable` | `False` | `False` | 不清理未知结果（内容不可预测） |
| `prune_summary` | `""`（用工具名） | `""` | 至少有工具名 |
| `delegation_pressure` | `""`（不计入） | `""` | 不计入压力 |
| `high_risk` | `False` | `True` | MCP 操作需审批（已有逻辑） |
| `idempotent` | `False` | `False` | 不可重放 |
| `scope` | `"main_only"` | `"main_only"` | 默认只主 agent |

**原则**：外部工具默认保守（不并行/不清理/不计压力/高风险），内置工具按声明。

---

## 4. 与其他计划的关系

| 计划 | 用到的字段 | 依赖 |
|---|---|---|
| ToolResult 压缩 | `compactable` / `prune_summary` | 本计划提供 schema + 门禁 |
| DelegationPressure | `delegation_pressure` | 本计划提供 schema + 门禁 |
| parallel_safety | `concurrent_safe` / `destructive` / `side_effect_scope` | 本计划补全缺失字段 |

**实施顺序**：本计划先实施（定义 schema + 门禁），其他计划再改中间件消费逻辑。

---

## 5. 改动清单

| 文件 | 改动 |
|---|---|
| `agent/tools/pub_base/tool_metadata.py` | 新建：ToolMetadata schema + DEFAULT + MCP 默认 + ensure_tool_metadata |
| `agent/tools/__init__.py` | build_main_tools() 加门禁调用 |
| `agent/tools/mcp_plugin.py` | 替换现有 metadata 注入为 ensure_tool_metadata(defaults=MCP_TOOL_METADATA) |
| `agent/tools/subagent/tools/runtime_tools.py` | build_subagent_runtime_tools() 加门禁 |
| `agent/tools/subagent/spawn/child_agent_factory.py` | code intel 工具加门禁 |

---

## 6. 内部工具 metadata 适配表

当前没有任何内部工具同时声明 `scope` + `concurrent_safe`（两个必需字段）。以下为适配后的完整声明。

### 主 agent 工具

| 工具 | `scope` | `concurrent_safe` | `compactable` | `prune_summary` | `delegation_pressure` | 当前状态 |
|---|---|:---:|:---:|---|---|---|
| `read_file` | main_only | True | True | `"file content"` | count | 有 idempotent，缺 scope/concurrent |
| `write_file` | main_only | False | True | `"file write"` | — | 无 metadata |
| `patch_file` | main_only | False | True | `"patch"` | — | 无 metadata |
| `search_files` | main_only | True | True | `"search results"` | count | 有 idempotent，缺 scope/concurrent |
| `terminal` | main_only | False | True | `"terminal output"` | count | 有部分 metadata |
| `terminal_bg` | main_only | True | True | `"bg terminal"` | count | 无 metadata |
| `python_repl` | main_only | False | True | `"repl output"` | count | 有部分 metadata |
| `memory` | main_only | False | True | `"memory"` | — | 有 scope，缺 concurrent |
| `web_search` | main_only | True | True | `"search results"` | count | 无 metadata |
| `web_fetch` | main_only | True | True | `"page content"` | count | 无 metadata |
| `browser` | main_only | False | True | `"browser"` | exclude | 有 MAIN_ONLY |
| `browser_evaluate` | main_only | False | True | `"js evaluate"` | exclude | 有 MAIN_ONLY |
| `desktop` | main_only | False | True | `"desktop"` | exclude | 有 MAIN_ONLY |
| `skill_view` | main_only | True | True | `"skill content"` | count | 有 scope，缺 concurrent |
| `skill_list` | main_only | True | True | `"skill catalog"` | count | 有 idempotent |
| `skill_manage` | main_only | False | False | `"skill manage"` | — | 有 idempotent |
| `taskflow_flow` | main_only | False | False | — | — | 无 metadata |
| `taskflow_step` | main_only | False | False | — | — | 无 metadata |
| `taskflow_inspect` | main_only | True | True | `"taskflow inspect"` | count | 无 metadata |
| `sessions_spawn` | main_only | False | False | — | — | 无 metadata |
| `sessions_kill` | main_only | False | False | — | — | 无 metadata |
| `sessions_send` | main_only | False | False | — | — | 无 metadata |
| `sessions_steer` | main_only | False | False | — | — | 无 metadata |
| `sessions_yield` | main_only | False | False | — | — | 无 metadata |
| `agents_list` | main_only | True | True | `"agents list"` | count | 无 metadata |
| `subagents_list` | main_only | True | True | `"subagents list"` | count | 无 metadata |
| `message_search` | main_only | True | True | `"message search"` | count | 无 metadata |
| `question` | main_only | False | False | — | — | 无 metadata |
| `compact_now` | main_only | False | False | — | — | 有 idempotent+scope |
| `image_generation` | main_only | False | False | — | — | 有 _SCOPE_METADATA |
| `enter_plan_mode` | main_only | False | False | — | — | 无 metadata |
| `exit_plan_mode` | main_only | False | False | — | — | 有部分 metadata |
| `amend_intent` | main_only | False | False | — | — | 有部分 metadata |
| `high_risk_guard` | main_only | False | False | — | — | 无 metadata |
| `workflow_replay` | main_only | False | False | `"workflow replay"` | — | 有 scope |

### 子 agent code intel 工具

| 工具 | `scope` | `concurrent_safe` | `compactable` | `prune_summary` |
|---|---|:---:|:---:|---|
| `explore` | code_intel | True | False | `"code explore"` |
| `callers` | code_intel | True | True | `"callers"` |
| `callees` | code_intel | True | True | `"callees"` |
| `impact` | code_intel | True | True | `"impact"` |
| `path` | code_intel | True | True | `"path"` |
| `semantic_code_search` | code_intel | True | True | `"semantic search"` |
| `ast_grep_search` | code_intel | True | True | `"ast-grep search"` |
| `ast_grep_rewrite` | code_intel | False | False | `"ast-grep rewrite"` |
| `lsp_goto_definition` | code_intel | True | True | `"lsp goto"` |
| `lsp_hover` | code_intel | True | False | — |
| `lsp_find_references` | code_intel | True | True | `"lsp references"` |
| `lsp_workspace_symbol` | code_intel | True | True | `"lsp symbols"` |
| `lsp_call_hierarchy` | code_intel | True | True | `"lsp call hierarchy"` |
| `lsp_rename` | code_intel | False | False | `"lsp rename"` |
| `lsp_diagnostics` | code_intel | True | True | `"lsp diagnostics"` |
| `lsp_format` | code_intel | False | False | `"lsp format"` |
| `lsp_status` | code_intel | True | False | — |

### 适配方式

`MAIN_ONLY` 常量扩展为包含 `scope`，但 `concurrent_safe` 每个工具单独声明（值不同）：

```python
# agent/tools/pub_base/_shared.py（或各工具共享位置）
MAIN_ONLY = {"scope": "main_only"}
CODE_INTEL = {"scope": "code_intel"}

# 每个工具类
class ReadFileTool(BaseTool):
    metadata: dict = {
        **MAIN_ONLY,
        "concurrent_safe": True,
        "compactable": True,
        "prune_summary": "file content",
        "delegation_pressure": "count",
    }
```

### 适配工作量

- 主 agent 工具：~34 个 × 1 行 metadata 声明
- 子 agent code intel 工具：17 个 × 1 行 metadata 声明
- 总计：~51 行机械改动，每个工具照表填值

---

## 6. 验收

| 条件 | 结果 |
|---|---|
| 内置工具 | metadata 完整（声明的保留，缺失的补默认） |
| MCP 工具 | metadata 用 MCP 默认值（high_risk=True 等） |
| 插件/动态工具 | metadata 用内置默认值 |
| 新增 MCP server | 工具自动获得保守 metadata，无需手动配置 |
| 中间件读 metadata | 任何工具都有值，不需要 fallback 逻辑 |
| `mcp_plugin.py` 的手写 setdefault | 删除，由 ensure_tool_metadata 统一处理 |
