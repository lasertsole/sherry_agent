# Code-Intel 使用率提升计划

> **日期**: 2026-12-22
> **问题**: eval task 9/10/11 中 code-intel 工具(explore/callers/callees/impact/path/ast_grep/lsp_*)全部 0 次调用。模型完全依赖 rg + read_file。根因：三层失败叠加——(1)eval 不预建索引 (2)没有 rg→explore 的 nudge (3)主 Agent 没有 code-intel 工具。
> **目标**: 让 code-intel 在 eval 中被实际使用，替代部分 rg/read_file 探索。

## 根因分析

| 层 | 问题 | 影响 |
|---|---|---|
| **索引未预建** | eval 不调 `CodeIndexer.index_directory()`，首次 `explore` 调用要等 60s 建索引 | 模型首次调用体验差，之后不再尝试 |
| **LSP 未安装** | `lsp_auto_install=False`，LSP 工具报 not_installed | LSP 工具完全不可用 |
| **无 rg→explore nudge** | `terminal_gate` 只拦 grep→rg，没有从 rg→explore 的引导 | 模型默认用 rg（熟悉、零延迟），没理由切换 |
| **主 Agent 无 code-intel** | code-intel 只注入子 Agent（`child_agent_factory.py:327`），主 Agent 没有 | 主 Agent 自己探索时无法使用 |
| **提示词不被遵循** | system_prompt 标了 "USE FIRST" 但模型忽略 | 没有强制机制，模型选择性跳过 |

## 改动

### 1. Eval 预建索引 — `evals/deepswe/local_driver.py`

eval 启动时（子 Agent spawn 前）为任务项目目录构建 tree-sitter 索引：

```python
# local_driver.py 新增(在 agent init 之前):

def _prebuild_code_intel_index(agent_repo: Path) -> None:
    """Build the code-intel symbol index before spawning subagents."""
    from agent.tools.code_intel.indexer import CodeIndexer
    from config.features import CODE_INTEL
    from config.path import CODE_INTEL_DIR

    db_path = str(CODE_INTEL_DIR / "index.db")
    indexer = CodeIndexer(db_path, CODE_INTEL)
    result = indexer.index_directory(agent_repo, force=False)
    if result.indexed_files > 0:
        logger.info("code-intel index: {} files, {} symbols", result.indexed_files, result.total_symbols)
    else:
        logger.warning("code-intel index: 0 files indexed (unsupported language?)")
```

在 `local_driver.py:_run_one()` 里调用（line 418 `agent_repo` 就绪后、line 425 `_run_worker` 前）：
```python
# local_driver.py _run_one(), line 418-425 之间:
_prebuild_code_intel_index(agent_repo)
```

> 索引按项目根目录存储（`roots.py` 的 per-project 设计），eval 多任务时每个任务独立索引。force=False 避免重复构建。

### 2. rg→explore nudge — 扩展 `terminal_gate` 中间件

在现有 `terminal_gate`（原 `subagent_grep_nudge`）的 `_gate()` 里，grep 检测之后、文件写检测之前，新增 **rg 符号搜索 nudge**：

```python
# agent/middlewares/terminal_gate/core.py 新增:

import re

# rg 命令里搜索符号定义/引用的模式 → 引导用 code-intel
_RG_SYMBOL_PATTERNS: list[tuple[re.Pattern, str]] = [
    # rg "def foo" / rg "class Foo" / rg "function bar" → explore
    (re.compile(r'\brg\b.*["\']?(def|class|function|func|fn)\s+\w+'), "explore"),
    # rg "foo(" 搜函数调用 → callers
    (re.compile(r'\brg\b.*["\']?\w+\s*\('), "callers"),
    # rg --type py "import foo" → explore
    (re.compile(r'\brg\b.*import\s+\w+'), "explore"),
    # rg "from foo import" → explore
    (re.compile(r'\brg\b.*from\s+\w+\s+import'), "explore"),
]

def _check_rg_symbol_search(self, command: str, request) -> ToolMessage | None:
    """When rg is used to search for symbol definitions/calls/imports,
    suggest the equivalent code-intel tool instead of blocking.

    This is a NUDGE (warning + suggestion), not a BLOCK — the rg command
    still runs, but a follow-up ToolMessage suggests the code-intel alternative.
    """
    if not self._code_intel_ready():
        return None  # code-intel not available, don't nudge

    for pattern, suggested_tool in _RG_SYMBOL_PATTERNS:
        if pattern.search(command):
            # 不拦截 — 让 rg 执行，但追加引导
            return None  # nudge 在 wrap_tool_call 的 handler(request) 返回后追加(见下)

    return None
```

> **设计决策：nudge 而非 block**。rg 仍然执行（不破坏工作流），但在 ToolMessage 结果后追加一条引导："tip: for symbol exploration, `explore('foo')` / `callers('foo')` is faster than rg + read_file"。模型可以选择下次用 code-intel。
>
> 如果 block rg（像 grep 那样），模型可能卡住——rg 是唯一可靠的文本搜索 fallback。nudge 更安全。
>
> **仅对子 Agent 生效**：主 Agent 没有 code-intel 工具（不在 `_MAIN_TOOLS_BUILDERS` 里），nudge 对它无意义。`specs.py` 绑定时主 Agent 传 `include_code_intel=False`，子 Agent 传 `code_intel_available=ctx.code_intel_available`。`_code_intel_ready()` 检查 `_include_code_intel` flag，主 Agent 返回 False → nudge 不触发。主 Agent 用 rg 搜符号不受干扰。

**nudge 实现**：在 `wrap_tool_call` 里 `handler(request)` 返回后修改 response（现有 `_degrade_if_rg_missing` 就是这个模式，`core.py:138`）。**没有 `after_tool_call` hook**（LangChain 中间件无此 hook）：

```python
# core.py wrap_tool_call (line 130-141), 在现有 _degrade_if_rg_missing 之后新增:

def wrap_tool_call(self, request, handler):
    blocked = self._gate(request)
    if blocked is not None:
        return blocked
    response = handler(request)
    # 现有: self._degrade_if_rg_missing(response)
    # 新增: rg 符号搜索 nudge
    if self._is_terminal(request) and self._code_intel_ready():
        command = self._commands_text(request.tool_call.get("args") or {})
        nudge = self._rg_nudge_text(command)
        if nudge:
            # response 可能是 ToolMessage 或 Command — 只处理 ToolMessage
            from langchain_core.messages import ToolMessage
            if isinstance(response, ToolMessage) and response.status != "error":
                response.content = str(response.content) + "\n\n" + nudge
    return response

def _rg_nudge_text(self, command: str) -> str | None:
    if not self._code_intel_ready():
        return None
    for pattern, tool in _RG_SYMBOL_PATTERNS:
        if pattern.search(command):
            return (
                f"Tip: for symbol navigation, consider using `{tool}` instead of rg.\n"
                f"- `explore('symbol_name')` — find definition + call paths\n"
                f"- `callers('symbol_name')` — who calls this symbol\n"
                f"- `impact('symbol_name')` — blast radius of modifying it\n"
                f"These use the pre-built code index and are faster than rg + read_file."
            )
    return None
```

### 3. `_code_intel_ready()` 检查 — `terminal_gate/core.py`

nudge 前检查 code-intel 是否真的可用（索引已建 + 子 Agent 标志）：

```python
def _code_intel_ready(self) -> bool:
    """True when code-intel is available for this agent.

    Main agent has _include_code_intel=False (specs.py:618) → always False.
    Subagent has _include_code_intel=True (default) → check index DB exists.
    """
    if not getattr(self, '_include_code_intel', False):
        return False  # main agent, no code-intel tools
    try:
        from config.path import CODE_INTEL_DIR
        from pathlib import Path
        db = Path(CODE_INTEL_DIR) / "index.db"
        return db.exists() and db.stat().st_size > 0
    except Exception:
        return False
```

> `_include_code_intel` 是构造函数参数（`core.py:47`），specs.py 绑定时主 Agent 传 `False`，子 Agent 传 `True`（默认）。**nudge 只对子 Agent 生效。**

### 6. Eval LSP 预装（可选，P2）

在 eval 环境预装 pylsp（Python 项目）：

```python
# local_driver.py 或 eval setup:
def _ensure_lsp_installed():
    """Install Python LSP server for eval (if not present)."""
    import shutil
    if shutil.which("pylsp") is None:
        import subprocess
        subprocess.check_call(["pip", "install", "python-lsp-server[all]"])
        logger.info("Installed pylsp for eval LSP tools")
```

> P2 优先级——LSP 工具比 tree-sitter 工具更重（需要服务器生命周期管理），先让 tree-sitter 工具用起来，LSP 后续再加。

## 优先级

| 优先级 | 改动 | 预期效果 |
|---|---|---|
| **P0** | §1 eval 预建索引 | 消除冷启动，`explore` 首次调用即返回 |
| **P0** | §2 rg→explore nudge | 模型用 rg 搜符号时被引导到 explore |
| **P2** | §4 eval LSP 预装 | LSP 工具可用 |

> **主 Agent 不注入 code-intel**：主 Agent 职责是协调，不是探索。给它 code-intel 会鼓励自己探索而非委托。详细分析见对话记录。

## 文件改动总览

| 文件 | 改动 | 行数 |
|---|---|---|
| `evals/deepswe/local_driver.py` | +`_prebuild_code_intel_index()` ~15行; 在 `_run_one()` line 418-425 间调用 ~2行 | ~17行 |
| `agent/middlewares/subagent_grep_nudge/core.py` | +`_RG_SYMBOL_PATTERNS` ~5行; +`_rg_nudge_text()` ~15行; +`_code_intel_ready()` ~10行; `wrap_tool_call` 在 `handler(request)` 后追加 nudge ~5行 | ~35行 |
| `evals/deepswe/local_driver.py` (P2) | +`_ensure_lsp_installed()` ~8行 | ~8行 |
| 测试 | nudge 检测 + 索引预建 | ~40行 |

**总计**: ~52行(P0) + ~8行(P2) + ~40行测试 ≈ 100行

## 验证

```bash
# nudge 检测
uv run pytest tests/agent/middlewares/terminal_gate/ -q -k "rg_nudge"

# 主 Agent code-intel 工具注入
uv run pytest tests/agent/tools/ -q -k "code_intel and main"

# 索引预建
uv run pytest tests/evals/ -q -k "code_intel_index"

# 实际 eval(验证 code-intel 调用 > 0)
uv run python -m evals.deepswe.suite --instances 1 --report-dir temp/eval-codeintel-test
# 检查报告: code_intel_summary.total_code_intel_calls > 0
```

## 风险

- **nudge 可能被模型忽略**: nudge 是建议非强制，模型可能继续用 rg。如果 nudge 无效，可以升级为 block（像 grep→rg 那样），但需要确保 explore 能覆盖 rg 的搜索场景（目前不能——explore 只搜符号，不搜纯文本）。
- **索引构建失败**: 某些项目可能没有支持的文件类型(.py/.ts/.rs/.go/.js)。`index_directory` 返回 0 files → `_code_intel_ready()` 返回 False → nudge 关闭。安全降级。
- **主 Agent 工具膨胀**: `_MAIN_TOOLS_BUILDERS` 已有 26 个 builder，加 code-intel 后工具数增加 5 个。可能影响模型工具选择（工具越多选择越难）。缓解: 只注入 5 个只读工具，不注入 LSP/ast_grep/PTC。
- **per-project 索引路径冲突**: 主 Agent 和子 Agent 共享同一个 `CODE_INTEL_DIR/index.db`（per-project）。如果同时读写，可能有 SQLite 锁冲突。缓解: 索引是只读查询（explore/callers 等），写只在 `index_directory` 时发生（eval 启动时一次性）。运行时只读，无冲突。
- **rg nudge 的假阳性**: `rg "def test_"` 是搜测试函数定义，引导到 explore 合理。但 `rg "default"` 搜配置值里的 "default" 字符串，不应引导。模式匹配 `\b(def|class|function)\s+\w+` 只匹配符号定义语法，不匹配普通文本。但仍可能有边缘 case。缓解: nudge 是建议，rg 仍然执行，假阳性只是多余的建议文本。
