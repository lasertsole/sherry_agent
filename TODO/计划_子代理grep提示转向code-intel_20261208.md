# 计划：子代理 grep 提示转向 code-intel（ExecutionAdvisorGate 版）

- 日期：2026-12-08
- 来源：19 次 DeepSWE eval（R1-R9 + dev）中 code-intel 工具使用率 = 0%，子代理 47-250 次工具调用全是 terminal/read_file。
- 方案演进（用户决策）：
  1. grep→rg 无感改写——实测语法差异大（`\|`、`-r`=replace、隐藏/忽略文件语义、rc 码），**不实施**；实测对照表存档在 `参考_rg与grep语义差异实测_20261208.md`；
  2. 拦截封堵版：子代理 grep 直接返回重定向 ToolMessage——**放弃**（会堵死 grep 路径；ToolGuardrails 实测过"46 blocked calls in one turn"的撞墙模式，`agent/middlewares/tool_guardrails/core.py` L999-1004）；
  3. **本版（最终）**：只提示、不拦截。每次 terminal(grep/rg) 命中就在**工具结果末尾**追加一条简短 code-intel 提示；code-intel 一旦被观察到不可用就用**内存变量**静默（不持久化，新 spawn 重新探测）。
  4. **改动 0 前置改名**：`DelegationPressureGate` 的职责早已超出"委派压力"（规划提示、写代码提示、即将加入的 code-intel 提示），改名为 `ExecutionAdvisorGate`，全仓同步引用。
  5. **旧引导计划已合并处理**：`计划_code-intel工具使用引导_20261208.md` 的三项——local_driver ORCHESTRATION_MANDATE 段落、顾问闸门文案、子代理角色提示——在 **dev 仓已全部落地**（2026-12-08 核实），按用户决定**不再写入本计划**，旧文件已删除；本计划只保留尚未落地的部分：把闸门里已硬编码的 code-intel 文案改造为可用性门控版本（§8）。

---

## 1. 架构映射：为什么不是字面复用同一个中间件

原 `DelegationPressureGate`（改名后 `ExecutionAdvisorGate`，下称"顾问闸门"）是**主 agent 专用**：不在 `_build_child_middlewares` 链里，`_active()` 拒绝 `:subagent:` 会话，且 `tests/agent/core/test_middleware_order.py` 有硬断言"A child must never inherit it"。所以两侧分工：

| 侧 | 载体 | 行为 |
|---|---|---|
| **子代理**（code-intel 真正所在处） | 新子链中间件 `SubagentGrepNudge`（advisory） | terminal 的 grep/rg 搜索段命中 → 工具照常执行，**结果末尾追加**提示；永不阻塞 |
| **主 agent**（无 code-intel 工具） | 改名后的 `ExecutionAdvisorGate` 文案增强 | 5/7/12 档消息中加一行"researcher 子代理带 code-intel 工具，把搜索委派出去"；可用性不可用时省略该行 |

两者共用同一个检测器（`detect.py`）和同一个可用性探针（`availability.py`，纯内存）。

---

## 2. 现状核对（dev 仓锚点）

| 事实 | 位置 |
|---|---|
| 子代理链 12 个中间件、位置 0-11 连续；`InvalidToolCallRepairMiddleware` 固定 11（最内层 wrap_model_call） | `agent/middlewares/specs.py:509-521` |
| `ChildBuildContext` 无角色字段（需加 bool，避免 middlewares→tools 枚举 import） | `agent/middlewares/specs.py:114-124` |
| `CODE_INTEL_ROLES` 已在 child factory 导入（general/researcher/librarian/executor 有 code-intel；reviewer 无） | `child_agent_factory.py:17`；`types/functional_role.py:36-43` |
| terminal 已声明 `delegation_pressure: "count"`（主 agent 每次 terminal 调用都计数，含 grep） | `agent/tools/terminal/core.py:154` |
| 工具结果改写惯用法：`result.model_copy(update={"content": ...})` | `agent/middlewares/context_eviction/core.py:295-300`（`_maybe_redact`） |
| 响应容器形状（ToolMessage / 混合列表 / Command）由 `_rewrite_tool_messages` 统一处理 | `agent/middlewares/context_eviction/core.py:134-165` |
| tree-sitter 是**硬依赖**（`tree-sitter>=0.25` + 语言包）→ explore/callers/callees 不依赖 rg | `pyproject.toml:45-49` |
| rg 解析器（进程级缓存）：`resolve_rg() -> str \| None` | `agent/tools/pub_base/rg_resolver.py` |
| ast-grep 解析器：`resolve_sg_binary() -> str \| None` | `agent/tools/code_intel/ast_grep/resolver.py:180` |
| 子代理会话标记 `StateKey.CALLER_SCOPE="subagent"`；子图**每次 spawn 重建** → 中间件实例即"每子代理一份"，内存变量天然隔离 | `child_agent_factory.py:112` |
| import-linter 无 middlewares→tools 禁止条款（顾问闸门已在函数内 import `agent.tools.build_main_tools`） | `pyproject.toml:274-395` |
| ContextEviction 在子链位置 6（**外层**），evicted 预览保头部+尾部 → 追加在**末尾**的提示存活 | `context_eviction/core.py`；AGENTS.md 5+5 行 / char head-tail 规格 |
| 客户端零引用 `delegation_pressure`（改名无前端影响） | `grep -rn ... client/` = 空 |
| 旧引导计划三项 **dev 均已落地**：mandate 段落 `evals/deepswe/local_driver.py:80-101`（已改为不分仓库规模）、闸门硬编码文案 `delegation_pressure/core.py` L203-206/L252-256、角色提示 `spawn/lifecycle.py:890-922`（按用户决定已从本计划删除；工作副本经 dev 同步获得） | 2026-12-08 双仓 grep 核实 |

---

## 3. 改动 0（前置）：改名 `DelegationPressureGate` → `ExecutionAdvisorGate`

职责已覆盖：规划提示（todo/taskflow）、委派催促（sessions_spawn/taskflow dispatch）、写代码提示（has_write）、todo 规模升级、以及本计划新增的 code-intel 提示——"DelegationPressure"只是其中一个维度。**改名先行、行为零变化**，后续改动基于新名字。

### 3.1 新名字映射

| 旧 | 新 |
|---|---|
| 类 `DelegationPressureGate` | **`ExecutionAdvisorGate`** |
| 包 `agent/middlewares/delegation_pressure/` | `agent/middlewares/execution_advisor/` |
| 配置模块 `config/features/agent_side/delegation_pressure.py` | `config/features/agent_side/execution_advisor.py` |
| TypedDict `DelegationPressureConfig` / dict `DELEGATION_PRESSURE` | `ExecutionAdvisorConfig` / `EXECUTION_ADVISOR` |
| specs 开关助手 `_delegation_pressure_enabled` | `_execution_advisor_enabled` |
| 状态键 `_STATE_KEY = "delegation_pressure_state"` | `"execution_advisor_state"`（进程内存、按 turn 清零，热更丢一次计数可接受） |
| 提醒 source id `wrap_reminder("delegation_pressure")` / `system_reminder_metadata("delegation_pressure")` | `"execution_advisor"`（客户端/服务端均无按 source 过滤逻辑，已核实） |
| 评测开关环境变量 `SHERRY_EVAL_DELEGATION_PRESSURE` | `SHERRY_EVAL_EXECUTION_ADVISOR`（**旧名保留为别名**：`_active()` 两个都读，一个 release 后再删） |
| 日志前缀字面量 `"DelegationPressureGate: ..."`（core.py 共 9 处：L134/155/177/395/417/428/440/445/456…） | `"ExecutionAdvisorGate: ..."` |
| 测试文件 `test_delegation_pressure.py` / `_plan.py` / `_todo_escalation.py` | `test_execution_advisor.py` / `_plan.py` / `_todo_escalation.py` |

**保留不改**的（显式决策）：
- 工具元数据字段 `"delegation_pressure": "count" | "exclude"`（`agent/tools/pub_base/tool_metadata.py:53` 及 11 个工具文件）——它表达的是"该调用计入委派压力信号"，语义仍然成立，且是独立 schema；只在 `tool_metadata.py` 的 docstring 补一句"该信号由 ExecutionAdvisorGate 消费"。
- 历史 TODO 计划文件中的旧名——它们是带日期的历史记录，不回改。

### 3.2 逐文件改名清单（grep 全量结果）

**代码（必须改）**
1. `agent/middlewares/delegation_pressure/__init__.py` → 目录改名 + `from .core import ExecutionAdvisorGate as ExecutionAdvisorGate` + `__all__`。
2. `agent/middlewares/delegation_pressure/core.py` → `execution_advisor/core.py`：
   - 类名 `class ExecutionAdvisorGate(AfterAgentHooksMixin, BeforeAgentHooksMixin, AgentMiddleware)`；
   - `__all__ = ["ExecutionAdvisorGate"]`（L55）；
   - `require_session_id(state, "ExecutionAdvisorGate: session_id is required")`（L134）；
   - 9 处日志前缀字面量替换；
   - `_STATE_KEY = "execution_advisor_state"`（L57）；
   - 提醒 source id 两处（L182-183）→ `"execution_advisor"`；
   - `_active()`（L107-109）改为：
     ```python
     if os.getenv("SHERRY_EVAL_EXECUTION_ADVISOR") == "1":
         return True
     if os.getenv("SHERRY_EVAL_DELEGATION_PRESSURE") == "1":  # legacy alias
         return True
     return bool(EXECUTION_ADVISOR["enabled"])
     ```
     （`_active` 还要检查 `:subagent:` 拒绝逻辑——保持原样。）
3. `agent/middlewares/specs.py`：
   - L41 `from config.features import DELEGATION_PRESSURE, ITERATION_BUDGET` → `EXECUTION_ADVISOR`；
   - 导入区 `from .delegation_pressure import DelegationPressureGate` → `from .execution_advisor import ExecutionAdvisorGate`；
   - `MiddlewareSpec(name="ExecutionAdvisorGate", cls=ExecutionAdvisorGate, main=ProfileBinding(31, lambda _ctx: ExecutionAdvisorGate(), _execution_advisor_enabled))`；
   - `_delegation_pressure_enabled`（L270-276）→ `_execution_advisor_enabled`，env 检查加旧名别名；
   - L274-275 的 `DELEGATION_PRESSURE["enabled"]` → `EXECUTION_ADVISOR["enabled"]`。
4. `agent/middlewares/catalog.py`：docstring 类名替换。
5. `config/features/agent_side/delegation_pressure.py` → 改名 `execution_advisor.py`：模块 docstring、`class ExecutionAdvisorConfig`、`EXECUTION_ADVISOR: ExecutionAdvisorConfig = {...}`（数值不变）。
6. `config/features/agent_side/__init__.py` L44：`from .execution_advisor import EXECUTION_ADVISOR as EXECUTION_ADVISOR`（TypedDict 一并导出）。
7. `config/features/__init__.py` L39：`EXECUTION_ADVISOR as EXECUTION_ADVISOR`。
8. `evals/external_bench.py` L1022：注释类名。

**测试（必须改）**
9. `tests/agent/core/test_middleware_order.py`：`EXPECTED_ORDER` 里 `"DelegationPressureGate"` → `"ExecutionAdvisorGate"`（L57、L76 两处断言文案）；`SHERRY_EVAL_DELEGATION_PRESSURE`（L91/L142）→ 新名（保留一条旧名别名用例）。
10. `tests/agent/middlewares/test_delegation_pressure.py` → `test_execution_advisor.py`：import、类名、env 名（L39/L206）。
11. `tests/agent/middlewares/test_delegation_pressure_plan.py` → `test_execution_advisor_plan.py`：同上（L46）。
12. `tests/agent/middlewares/test_delegation_pressure_todo_escalation.py` → `test_execution_advisor_todo_escalation.py`：import + `EXECUTION_ADVISOR` 的 monkeypatch.setitem 键（L45-49/L110）。
13. `tests/evals/test_shared_eval_controls.py` L395/L406：env 名。

**文档（活文档同步；历史计划不回改）**
14. `AGENTS.md`：全文中 `DelegationPressureGate` → `ExecutionAdvisorGate`（含中间件链说明与"DelegationPressureGate is a MAIN-agent-only middleware"整段）。
15. `agent/middlewares/README.md` / `README.zh.md` / `README.ja.md` / `README.ko.md`：链序列表、DelegationPressureGate 小节标题与正文（各语言保留译文，仅名字替换 + 一句范围说明）。
16. `wiki/context-governance/system-reminder/README.{md,zh,ja,ko}.md`、`wiki/loop-prevention/README.{md,zh,ja,ko}.md`、`wiki/long-running-tasks/workmode/README.{md,zh,ja,ko}.md`：共 12 个文件的旧名替换。

### 3.3 改名验收

```bash
# 应只剩：legacy 环境变量别名那 1-2 行、工具元数据键（保留）、历史 TODO 计划
grep -rn "DelegationPressure\|delegation_pressure" agent/ config/ tests/ evals/ --include="*.py" | grep -v "__pycache__"
grep -rn "DelegationPressureGate" AGENTS.md agent/middlewares/README*.md wiki/ --include="*.md"
```

一条新测试钉住兼容性：`test_legacy_eval_env_alias_still_arms`（设 `SHERRY_EVAL_DELEGATION_PRESSURE=1` 仍激活闸门）。

---

## 4. 改动 1：新包 `agent/middlewares/subagent_grep_nudge/`

### 4.1 `detect.py`（纯函数，零依赖）

```python
"""grep/rg 文件搜索段识别（子代理 grep 提示使用）。

只认"对文件做文本搜索"的段：段首是 grep/egrep/fgrep/rg，且不是被管道喂入的
输出过滤段（`cmd | grep`）。任何不可判定的形状（裸 &、未闭合引号、$() 词内
出现）一律返回空列表——宁可不提示，也不误提示。
"""
from __future__ import annotations

import re

#: 任一调用即视为该子代理"已接触 code-intel"（仅用于观测/测试，不改变提示节奏）。
CODE_INTEL_TOOL_NAMES: frozenset[str] = frozenset({
    "explore", "callers", "callees", "impact", "path",
    "semantic_code_search",
    "ast_grep_search", "ast_grep_rewrite",
    "lsp_goto_definition", "lsp_find_references", "lsp_workspace_symbol",
    "lsp_call_hierarchy", "lsp_hover", "lsp_rename", "lsp_diagnostics",
    "lsp_format", "lsp_status",
})

_SEARCH_HEADS = frozenset({"grep", "egrep", "fgrep", "rg"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def grep_search_segments(command: str, *, include_rg: bool = True) -> list[str]:
    """返回命令中"对文件做文本搜索"的 grep/rg 段（原文本，供提示引用）。"""
    segments = _split_segments(command)
    if segments is None:
        return []
    hits: list[str] = []
    for text, prev_op in segments:
        if prev_op == "|":
            continue  # 输出过滤（cmd | grep），不是代码搜索
        words = _scan_words(text)
        if not words:
            continue
        i = 0
        while i < len(words) and _ENV_ASSIGN_RE.match(words[i]):
            i += 1
        if i >= len(words):
            continue
        head = words[i].strip("'\"")
        heads = _SEARCH_HEADS if include_rg else _SEARCH_HEADS - {"rg"}
        if head in heads:
            hits.append(text.strip())
    return hits
```

`_split_segments(command) -> list[tuple[str, str]] | None` 与 `_scan_words(text) -> list[str] | None`（同一套引号感知扫描器）：

- 状态：normal / in-single / in-double；normal 与 in-double 下 `\` 吞下一个字符（不 unescape，保留原件）；
- 分隔符：`&&`、`||`、`;`、`|`、`\n`；记录 `(段文本, 前置分隔符)`，首段前置符 `""`；
- 裸 `&`：前一字符是 `>` 或后一字符是 `>`（`>&1`、`&>` 重定向）→ 继续；否则 → `None`（不可判定，不提示）；
- 未闭合引号 → `None`。

### 4.2 `availability.py`（纯内存探针，**绝不持久化**）

```python
"""code-intel 可用性探针：只存在于内存，绝不写入 state_register/DB/SQLite。

语义：
- 探测发生在中间件实例第一次需要判断时（每个子代理 spawn 重建实例 → 重新探测），
  主机之后装上 rg/语言服务器，下一个 spawn 会自动恢复提示；
- 运行中观察到 code-intel 工具自报不可用 → 本实例置 False（仅静默本子代理）；
- 任何异常一律视为"可用"（提示是建议，不应因探测失败而丢失）。
"""
from __future__ import annotations

from loguru import logger

#: 工具结果里出现这些标记 → 该工具自报不可用（code-intel 工具都是 fail-open 的
#: JSON 文本返回值，不会抛异常）。
UNAVAILABLE_MARKERS: tuple[str, ...] = (
    '"available": false',
    "not_installed",
    "binary_missing",
    "provisioning failed",
    "unavailable",
)


def code_intel_ready() -> bool:
    """粗探针：code-intel 是否至少有一条能出结果的路。

    tree-sitter 是 pyproject 硬依赖（tree-sitter>=0.25 + 语言包），explore/
    callers/callees 不依赖 rg；rg 只影响 explore 的降级检索与 search_files。
    顺序：tree-sitter 可导入 → True；否则 rg / ast-grep 二进制任一可用 → True。
    """
    try:
        import tree_sitter  # noqa: F401

        return True
    except Exception:
        pass
    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        if resolve_rg():
            return True
    except Exception:
        logger.debug("code-intel probe: rg resolver failed", exc_info=True)
    try:
        from agent.tools.code_intel.ast_grep.resolver import resolve_sg_binary

        return resolve_sg_binary() is not None
    except Exception:
        return False


def result_reports_unavailable(content: str) -> bool:
    """结果文本是否自报不可用（大小写不敏感的子串标记）。"""
    lowered = content.lower()
    return any(marker in lowered for marker in UNAVAILABLE_MARKERS)
```

### 4.3 `core.py`（advisory 中间件本体）

```python
"""SubagentGrepNudge：子代理每次 shell 文本搜索都收到一条 code-intel 提示。

哲学与 ExecutionAdvisorGate 一致：只劝不拦。terminal 调用照常执行，仅在
工具结果末尾追加一条短提示 —— grep 的路径永远畅通。

可用性用内存变量（实例属性，随 spawn 重建），绝不持久化：观察到 code-intel
自报不可用就静默本子代理；下一个 spawn 重新探测，之后可用则恢复提示。
"""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from langchain_core.messages import ToolMessage
from loguru import logger

from agent.middlewares.base import AgentMiddleware
from agent.trajectory_events import record_trajectory_event
from config.features import SUBAGENT_GREP_NUDGE
from langgraph.types import Command

from .availability import code_intel_ready, result_reports_unavailable
from .detect import CODE_INTEL_TOOL_NAMES, grep_search_segments


class SubagentGrepNudge(AgentMiddleware):
    """Child-only advisory: every shell text search result gains a code-intel hint."""

    def __init__(self, *, code_intel_available: bool = True) -> None:
        super().__init__()
        self._enabled = bool(SUBAGENT_GREP_NUDGE["enabled"])
        self._warn_on_rg = bool(SUBAGENT_GREP_NUDGE["warn_on_rg"])
        self._role_ok = bool(code_intel_available)
        #: 内存变量：None=未探测；False=本子代理内静默（不持久化）。
        self._ready: bool | None = None
        self._nudges = 0

    def _is_ready(self) -> bool:
        if self._ready is None:
            self._ready = self._role_ok and code_intel_ready()
        return self._ready

    @staticmethod
    def _commands_text(args: dict[str, Any]) -> str:
        commands = args.get("commands", "")
        if isinstance(commands, list):
            return " && ".join(str(c) for c in commands)
        return str(commands)

    def _apply(self, request: "ToolCallRequest", response: Any) -> Any:
        if not self._enabled or not self._is_ready():
            return response
        name = str(request.tool_call.get("name", ""))
        if name in CODE_INTEL_TOOL_NAMES:
            # 运行时观察：工具自报不可用 → 本子代理静默（内存变量）。
            text = _first_text(response)
            if text and result_reports_unavailable(text):
                self._ready = False
                logger.info(
                    "SubagentGrepNudge: code-intel reported unavailable; "
                    "quiet for this child session"
                )
            return response
        if name != "terminal":
            return response
        segments = grep_search_segments(
            self._commands_text(request.tool_call.get("args", {}) or {}),
            include_rg=self._warn_on_rg,
        )
        if not segments:
            return response
        self._nudges += 1
        session_id = str((request.state or {}).get("session_id") or "")
        record_trajectory_event(
            session_id,
            "grep_nudged",
            {
                "segments": len(segments),
                "nudge_index": self._nudges,
                "segment": segments[0][:200],
            },
        )
        logger.debug("SubagentGrepNudge: hint appended for {}", segments[0][:120])
        # 结果照常返回，只在末尾追加提示 —— 永不阻塞。
        return _append_tool_result_suffix(response, _nudge_suffix(segments[0]))

    @override
    def wrap_tool_call(self, request, handler):
        return self._apply(request, handler(request))

    @override
    async def awrap_tool_call(self, request, handler):
        return self._apply(request, await handler(request))
```

### 4.4 提示文本（按 pattern 形态定制，保持短小）

```python
_DEF_LIKE_RE = re.compile(r"\b(?:def|class|import|from)\b")
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")


def _extract_pattern(segment: str) -> str:
    """从 grep 段提取 pattern（-e 值或首个位置参数），尽力而为。"""
    words = _scan_words(segment) or []
    for i, word in enumerate(words):
        if word == "-e" and i + 1 < len(words):
            return words[i + 1].strip("'\"")
        if word.startswith("-e") and len(word) > 2:
            return word[2:].strip("'\"")
    for word in words[1:]:  # 跳过 grep 命令本身
        if not word.startswith("-"):
            return word.strip("'\"")
    return ""


def _nudge_suffix(segment: str) -> str:
    parts = ["\n\n[code-intel nudge] Shell text search detected; code-intelligence tools are available:"]
    pattern = _extract_pattern(segment)
    if pattern and _DEF_LIKE_RE.search(pattern):
        parts.append('- `explore(query="<name>")` — definition + source + call paths')
    elif pattern and _IDENTIFIER_RE.fullmatch(pattern):
        parts.append(
            "- `explore(query=...)` / `callers(symbol=...)` / `callees(symbol=...)` "
            "— symbol lookup and call graphs"
        )
    else:
        parts.append(
            '- `ast_grep_search(pattern=...)` — syntax-aware structural search'
        )
    parts.append("- `lsp_find_references(symbol=...)` — when a language server is installed")
    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        if resolve_rg():  # 进程内已缓存，开销一次 stat 级
            parts.append(
                "- `search_files(pattern=...)` — ripgrep plain-text search "
                "(configs/logs/literals)"
            )
    except Exception:  # noqa: BLE001 - 提示组装绝不失败
        pass
    parts.append("Prefer them for code navigation in ANY repository; terminal search stays fine for raw text.")
    return "\n".join(parts)
```

### 4.5 结果追加助手（镜像 ContextEviction 的容器形状）

```python
def _first_text(value: Any) -> str:
    """取响应里第一个 ToolMessage 的字符串内容（哨兵观察用）。"""
    if isinstance(value, ToolMessage):
        return value.content if isinstance(value.content, str) else ""
    if isinstance(value, (list, tuple)):
        for item in value:
            text = _first_text(item)
            if text:
                return text
    if isinstance(value, Command):
        update = value.update
        if isinstance(update, dict) and update.get("messages") is not None:
            return _first_text(update["messages"])
        if isinstance(update, list):
            return _first_text(update)
    return ""


def _append_tool_result_suffix(value: Any, suffix: str) -> Any:
    """给每个 ToolMessage 内容追加 suffix（容器形状同 _rewrite_tool_messages）。

    ToolMessage 是 pydantic 模型：用 model_copy(update=...) 保留 id/name/status/
    artifact 等全部字段（ContextEviction._maybe_redact 的同一惯用法）。
    """
    if isinstance(value, ToolMessage):
        if not isinstance(value.content, str):
            return value
        return value.model_copy(update={"content": value.content + suffix})
    if isinstance(value, (list, tuple)):
        rewritten = [_append_tool_result_suffix(item, suffix) for item in value]
        if all(new is old for new, old in zip(rewritten, value, strict=True)):
            return value
        return type(value)(rewritten)
    if isinstance(value, Command):
        update = value.update
        if isinstance(update, dict) and update.get("messages") is not None:
            rewritten = _append_tool_result_suffix(update["messages"], suffix)
            if rewritten is not update["messages"]:
                return replace(value, update={**update, "messages": rewritten})
        elif isinstance(update, list):
            rewritten = _append_tool_result_suffix(update, suffix)
            if rewritten is not update:
                return replace(value, update=rewritten)
    return value
```

### 4.6 `__init__.py`

```python
"""Child-only advisory: shell text search gets a code-intel hint (never blocks)."""

from .core import SubagentGrepNudge as SubagentGrepNudge

__all__ = ["SubagentGrepNudge"]
```

---

## 5. 改动 2：`agent/middlewares/specs.py`

### 5.1 `ChildBuildContext` 加字段

before（L114-124）末尾：
```python
    compression_threshold: int
```
after：
```python
    compression_threshold: int
    #: 子代理角色是否有 code-intel 工具（reviewer 没有 → 提示闸门静默）。
    code_intel_available: bool = True
```

导入区加：`from .subagent_grep_nudge import SubagentGrepNudge`

### 5.2 新增 spec 行（放在 `InvalidToolCallRepairMiddleware` 行之后，L521-533 之间）

```python
    # Child-only ADVISORY middleware (never blocks): every shell text-search
    # result gains a short code-intel hint. The main agent is excluded by
    # design — its terminal calls feed ExecutionAdvisorGate, whose messages
    # name the code-intel tools researcher subagents carry. Position 12 is the
    # child chain's innermost slot; this class implements only wrap_tool_call,
    # so InvalidToolCallRepairMiddleware remains the innermost wrap_model_call
    # layer.
    MiddlewareSpec(
        name="SubagentGrepNudge",
        cls=SubagentGrepNudge,
        child=ProfileBinding(
            12,
            lambda ctx: SubagentGrepNudge(code_intel_available=ctx.code_intel_available),
        ),
    ),
```

- 位置 0-11 → 12 仍连续，`_validate_table()` 通过；
- 开关（`SUBAGENT_GREP_NUDGE["enabled"]`）在实例内读，不用 `when`——链序恒定，次序测试在关闭态也不漂移；
- 不加 `required_in`（可关闭的建议层，非安全基线）。

---

## 6. 改动 3：`child_agent_factory.py::_build_child_middlewares`

before（`build_child_middlewares` 调用）：
```python
            compression_threshold=_compression_threshold_for_children(main_llm_context_window),
        )
    )
```
after：
```python
            compression_threshold=_compression_threshold_for_children(main_llm_context_window),
            # reviewer is outside CODE_INTEL_ROLES: the nudge must stay silent
            # for a role that has no code-intel tools to point at.
            code_intel_available=functional_role in CODE_INTEL_ROLES,
        )
    )
```

---

## 7. 改动 4：配置 `config/features/agent_side/subagent_grep_nudge.py`（新文件）

```python
"""Subagent grep nudge: shell text search gets a code-intel hint (advisory)."""

import os
from collections.abc import Mapping
from typing import TypedDict


def _bool_env(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = str(env.get(key, "")).strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


class SubagentGrepNudgeConfig(TypedDict):
    """Advisory-only; the terminal call is never blocked.

    enabled=False 整体回滚（实例仍在链里，序遍历不变）。
    warn_on_rg=False 只对 grep 提示，放过 rg。
    """

    enabled: bool
    warn_on_rg: bool


SUBAGENT_GREP_NUDGE: SubagentGrepNudgeConfig = {
    "enabled": _bool_env(os.environ, "SUBAGENT_GREP_NUDGE", True),
    "warn_on_rg": _bool_env(os.environ, "SUBAGENT_GREP_NUDGE_RG", True),
}
```

导出注册（两处，照既有 `X as X` 风格）：
- `config/features/agent_side/__init__.py`：L44 改名 `EXECUTION_ADVISOR` 附近加 `from .subagent_grep_nudge import SUBAGENT_GREP_NUDGE as SUBAGENT_GREP_NUDGE`（TypedDict 一并导出）；
- `config/features/__init__.py`：L39 改名附近同名再导出。

回滚：`SUBAGENT_GREP_NUDGE=0`。

---

## 8. 改动 5：主 agent —— `ExecutionAdvisorGate` 文案（门控化，合并旧引导计划）

**背景与调和**：旧引导计划已在 dev 的 `_plan_message` / `_warn_message` 里内置了 code-intel 句子（硬编码）。本改动把这两句**替换为可用性门控的 `_code_intel_hint()`**——一个机制、不重复、code-intel 不可用时不劝。**提示词规则（用户定）**：任何提示词不得按仓库规模分级——凡是代码仓库都引导使用 code-intel；dev 的 ORCHESTRATION_MANDATE 已同步改为 "EVERY code repository — small, medium or large"。若目标机的闸门文案尚无这些句子（旧版代码），直接按 `after` 落地即可。

（以下代码基于改动 0 改名后的文件 `agent/middlewares/execution_advisor/core.py`；行号为改名前的 dev 状态。）

### 8.1 `__init__` 加内存探针缓存

L124-130 附近：
```python
    def __init__(self) -> None:
        super().__init__()
        self._tool_availability: tuple[bool, bool] | None = None
        self._tools_by_name: dict[str, Any] | None = None
        #: 内存变量：None=未探测；False=本图构建内不出现 code-intel 文案。
        self._code_intel_ready: bool | None = None
```

### 8.2 新增提示行助手（文本保留旧计划的丰富信息）

```python
    def _code_intel_hint(self) -> str:
        """researcher/executor code-intel 提示；不可用时返回空串（内存缓存，绝不持久化）。"""
        if self._code_intel_ready is None:
            try:
                from agent.middlewares.subagent_grep_nudge.availability import (
                    code_intel_ready,
                )

                self._code_intel_ready = code_intel_ready()
            except Exception:  # noqa: BLE001 - 文案增强不得影响闸门
                self._code_intel_ready = False
        if not self._code_intel_ready:
            return ""
        return (
            "\nResearcher subagents carry code-intel tools (explore, callers, "
            "callees, semantic_code_search, ast_grep_search, LSP); executor "
            "subagents also have lsp_goto_definition / lsp_find_references / "
            "ast_grep_search / lsp_format. Use them for ANY code repository, "
            "regardless of size — they are more precise than read_file + grep "
            "for code exploration. Delegate the search instead of grepping "
            "yourself."
        )
```

### 8.3 三处消息改造（before/after 对照 dev 现状）

**`_plan_message`**（dev L197-210）before：
```python
        return (
            f"PLANNING NUDGE: You have made {calls} read/exploration calls "
            "without creating a task plan. Before diving deeper, consider:\n"
            + "\n".join(tips)
            + "\nA plan helps you track progress, delegate effectively, and avoid "
            "missing steps. For code exploration, spawn a researcher subagent "
            "(`sessions_spawn` with `functional_role='researcher'`) — it has "
            "code-intelligence tools (explore, callers, callees, "
            "semantic_code_search) that are faster than reading every file. "
            "This is advisory — proceed without a plan if the task "
            "is simple enough."
        )
```
after：
```python
        return (
            f"PLANNING NUDGE: You have made {calls} read/exploration calls "
            "without creating a task plan. Before diving deeper, consider:\n"
            + "\n".join(tips)
            + "\nA plan helps you track progress, delegate effectively, and avoid "
            "missing steps."
            + self._code_intel_hint()
            + "\nThis is advisory — proceed without a plan if the task "
            "is simple enough."
        )
```

**`_warn_message`**（dev L252-260）before：
```python
        return (
            f"You have made {calls} read/exploration calls this turn.\n"
            "Consider delegating the remaining work: call `sessions_spawn` with\n"
            "functional_role='researcher' for read-only research (it has code-intelligence\n"
            "tools: explore, callers, callees, semantic_code_search, ast_grep_search),\n"
            "or 'executor' for implementation/test work (it has lsp_goto_definition,\n"
            "lsp_find_references, ast_grep_search, lsp_format). Tools remain available."
            + no_write_suffix
        )
```
after：
```python
        return (
            f"You have made {calls} read/exploration calls this turn.\n"
            "Consider delegating the remaining work: call `sessions_spawn` with\n"
            "functional_role='researcher' for read-only research, or 'executor' for\n"
            "implementation/test work. Tools remain available."
            + self._code_intel_hint()
            + no_write_suffix
        )
```

**`_escalated_message`**（dev L293-302，else 分支）before 结尾：
```python
            "instead of delegating will waste the turn's time budget." + no_write_suffix
        )
```
after：
```python
            "instead of delegating will waste the turn's time budget."
            + self._code_intel_hint()
            + no_write_suffix
        )
```

现有测试只断言子串（"PLANNING NUDGE" / "sessions_spawn"），新增/替换不破坏；补断言见 §12。

---

## 9. 改动 6（P1）：`explore` 无命中时内部降级到 rg

提示会引导模型去 `explore`；若符号索引无命中，explore 必须给出**真实结果**，否则等于让它撞另一堵墙：

1. `agent/tools/code_intel/query/models.py`（L136-147）：`ExploreResult` 末尾加 `degraded: bool = False`；
2. 新文件 `agent/tools/code_intel/query/degrade.py`：`rg_content_hits(pattern, root, limit=20)`——`resolve_rg()` 拿二进制，`subprocess.run([rg, "--hidden","--no-ignore","-g","!.git","-n","-m",str(limit),"--no-heading",pattern,root], timeout=10)`，fail-open 返回 `[]`（rg 缺失/超时/rc∉{0,1}）；
3. `agent/tools/code_intel/query/core.py` explore 的 `if not matches:` 分支（L157-171）：先 `hits = rg_content_hits(query, root)`，有命中 → `ExploreResult(query=query, degraded=True, suggestion="No symbol matched; content search (ripgrep) found:\n" + "\n".join(hits))`；否则维持旧建议文本；
4. 若 `agent/tools/code_intel/tools.py` 是手写序列化，补输出 `degraded` 字段。

---

## 10. 测试清单

### 改名（改动 0）
1. `test_legacy_eval_env_alias_still_arms` — `SHERRY_EVAL_DELEGATION_PRESSURE=1` 仍激活 ExecutionAdvisorGate（兼容别名）。
2. 既有三份 `test_execution_advisor*.py`（改名后）全部通过；`test_middleware_order.py` 的 `EXPECTED_ORDER` 含 `"ExecutionAdvisorGate"`。

### 新文件 `tests/agent/middlewares/test_subagent_grep_nudge.py`

**detect（纯函数）**
3. `test_detects_recursive_grep` — `grep -rn 'daemon\|watch' tests/` → 1 段。
4. `test_detects_after_and_operator` — `cd x && grep -rn foo .` → 1 段。
5. `test_pipe_filtering_allowed` — `pytest -q | grep FAILED` → `[]`。
6. `test_stdin_grep_first_segment` — `grep -n foo < file` → 1 段。
7. `test_quoted_grep_not_detected` — `echo "grep foo"` → `[]`。
8. `test_git_grep_allowed` — `git grep foo` → `[]`。
9. `test_env_prefix_detected` — `FOO=1 grep -rn x .` → 1 段。
10. `test_bare_background_ampersand_ineligible` — `sleep 1 & grep x` → `[]`。
11. `test_redirect_ampersand_not_background` — `cmd 2>&1 | grep x` → `[]`（管道）。
12. `test_rg_detected_by_default` — `rg foo src/` → 1 段。
13. `test_rg_allowed_when_warn_on_rg_off` — `include_rg=False` → `[]`。
14. `test_subshell_grep_allowed` — `X=$(grep -rn a .)` → `[]`。
15. `test_unterminated_quote_ineligible` — `grep -rn 'a` → `[]`。
16. `test_list_commands_joined` — `["cd x", "grep -rn y ."]` → 1 段。

**nudge（建议语义）**
17. `test_grep_result_gets_suffix` — handler 恰好执行 1 次；结果 content 以 `[code-intel nudge]` 段结尾；`tool_call_id`/`name`/`status` 保留。
18. `test_never_blocks` — 返回的仍是 handler 的 ToolMessage（不是替换/错误态）。
19. `test_non_search_terminal_untouched` — `pytest -q` → 内容不变。
20. `test_pipe_filter_untouched` — `pytest -q | grep FAILED` → 内容不变。
21. `test_role_without_code_intel_silent` — `code_intel_available=False`（reviewer）→ 无后缀。
22. `test_disabled_silent` — `SUBAGENT_GREP_NUDGE["enabled"]=False` → 无后缀。
23. `test_probe_unavailable_silent` — monkeypatch `code_intel_ready`→False → 无后缀。
24. `test_runtime_unavailable_marker_mutes` — 先让 explore 返回 `{"available": false, ...}` → 后续 grep 无后缀；并断言 `state_register_mem` 中**没有**本中间件的键（内存变量语义）。
25. `test_new_instance_reprobes` — 新建实例（monkeypatch ready True）→ 后缀恢复。
26. `test_rg_missing_drops_search_files_line` — monkeypatch `resolve_rg`→None → 后缀不含 `search_files`。
27. `test_commands_list_form_suffixed` — 列表形式含 grep → 有后缀。
28. `test_non_string_content_untouched` — content 非 str → 原样返回、不崩溃。
29. `test_trajectory_event_recorded` — monkeypatch `record_trajectory_event`，断言 kind=`grep_nudged`。
30. `test_suffix_survives_when_result_is_command` — Command 形态也能追加（混合列表）。

**链装配**
31. `test_child_chain_includes_nudge_last` — 与更新后的 `SUBAGENT_EXPECTED_ORDER` 一致。
32. `test_main_chain_excludes_nudge` — 主链无 `SubagentGrepNudge`。
33. `test_role_flag_passed` — reviewer 构建 → 实例 `_role_ok` False（或行为断言：无后缀）。

### 更新既有测试
34. `tests/agent/core/test_middleware_order.py` — `SUBAGENT_EXPECTED_ORDER`（L58-71）末尾加 `"SubagentGrepNudge"`；主链 `EXPECTED_ORDER` 不动并补反向断言。
35. `tests/agent/middlewares/test_execution_advisor_plan.py`（改名后）— 新增两条：
    - `test_messages_mention_code_intel_when_ready`（monkeypatch `code_intel_ready`→True，断言 `researcher`/`explore` 子串出现在 7/12 档文案）；
    - `test_messages_omit_code_intel_when_unavailable`（→False，断言不出现）。
36. `tests/agent/middlewares/test_scaffolding.py` — 若存在整链期望列表则同步（`_SUBAGENT_REQUIRED` 不变）。

### P1（若做）
37. `tests/agent/tools/code_intel/test_explore_degrade.py` — 空索引+文件含标识符 → `degraded=True` 且 suggestion 含 `file:line`；rg 缺失/超时 → 旧建议文本。

---

## 11. 验证命令（目标机）

```bash
# 改动 0：改名（行为零变化）
uv run --no-sync pytest tests/agent/middlewares/test_execution_advisor.py tests/agent/middlewares/test_execution_advisor_plan.py tests/agent/middlewares/test_execution_advisor_todo_escalation.py -q
uv run --no-sync pytest tests/agent/core/test_middleware_order.py tests/evals/test_shared_eval_controls.py -q

# 改动 1-6
uv run --no-sync pytest tests/agent/middlewares/test_subagent_grep_nudge.py -q
uv run --no-sync pytest tests/agent/middlewares/ -q -k "not llm_e2e"
uv run --no-sync pytest tests/agent/tools/code_intel/test_explore_degrade.py -q       # P1

# 静态检查与文档门
uv run --with ruff ruff check agent/middlewares config/features && uv run --with ruff ruff format --check agent/middlewares config/features
uv run --no-sync basedpyright agent/middlewares/
uv run --no-sync lint-imports
uv run --no-sync python scripts/check_docs_parity.py
uv run --no-sync python scripts/check_doc_links.py

```

行为冒烟（不跑 LLM）：
```bash
uv run python - <<'PY'
from agent.middlewares.subagent_grep_nudge.detect import grep_search_segments
print(grep_search_segments(r"grep -rn 'daemon\|watch' tests/"))   # 1 段
print(grep_search_segments("pytest -q | grep FAILED"))            # []
print(grep_search_segments("cd src && grep -rn foo ."))           # 1 段
PY
```

eval 验收口径：重跑同一 DeepSWE 任务，子代理日志出现 `grep_nudged` 轨迹事件（每次 grep 一条），且之后出现 ≥1 次 code-intel 工具调用；grep 本身**零阻塞**（terminal 调用次数与提示数一致，无"重定向错误"）。

---

## 12. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 改名遗漏引用（导入/字符串/文档） | §3.2 全量清单来自 `grep -rln`；§3.3 验收 grep + 全量测试；`SHERRY_EVAL_DELEGATION_PRESSURE` 旧名保留别名 |
| 改名碰坏活的 turn 计数 | `_STATE_KEY` 是 state_register 进程内存、按 turn 清零；热更最多丢一个 turn 的计数（可接受，已注明） |
| §8 替换硬编码文案后丢失旧计划内容 | `_code_intel_hint()` 保留了原两句的完整信息（researcher 与 executor 的工具清单），并加了可用性门控 |
| 提示刷屏（连续 N 次 grep = N 条后缀） | 后缀固定 ~4 行短文本；不阻塞、不占模型往返；用户明确要求"匹配一次警告一次" |
| 模型无视提示继续 grep | 这正是"只提示"的接受面：grep 路径畅通，行为不退化；效果靠 eval 指标（`grep_nudged` 后 code-intel 调用率）观测 |
| code-intel 真不可用却还在劝 | 三层静默：角色门控（reviewer）、实例探针（tree-sitter/rg/sg 都无 → False）、运行时观察（工具自报 `"available": false`/`not_installed`/`binary_missing` → 本子代理静默）；**全是内存变量**，新 spawn 重新探测 |
| 主机后来装上 rg/LSP 仍被旧状态压住 | 不写 state_register/DB/配置文件，实例随 spawn 重建 → 自动恢复 |
| 后缀被 ContextEviction 截掉 | 提示追加在**末尾**；eviction 的 5+5 行 / char head-tail 预览保尾部，后缀存活（测试 17 覆盖） |
| 链序漂移 | `MIDDLEWARE_SPECS` 单源 + `_validate_table()` + 次序测试钉死 |
| 整体回滚 | 改名后无回滚需求（纯重命名）；提示层回滚 `SUBAGENT_GREP_NUDGE=0` |

---

## 13. 改动文件总表

| 文件 | 动作 |
|---|---|
| **改动 0（改名）** | |
| `agent/middlewares/delegation_pressure/` → `execution_advisor/` | 目录改名；`__init__.py`、`core.py` 类名/`__all__`/日志前缀/`_STATE_KEY`/提醒 source id/env 别名 |
| `agent/middlewares/specs.py` | 导入 + spec 行名 + `_execution_advisor_enabled` + env 名（跨改动 2，一次改完） |
| `agent/middlewares/catalog.py` | docstring 类名 |
| `config/features/agent_side/delegation_pressure.py` → `execution_advisor.py` | 文件改名 + `ExecutionAdvisorConfig`/`EXECUTION_ADVISOR` |
| `config/features/agent_side/__init__.py` / `config/features/__init__.py` | 导出改名 |
| `evals/external_bench.py` | L1022 注释类名 |
| `tests/agent/core/test_middleware_order.py` | `EXPECTED_ORDER` 字符串 + env 名（跨改动 1 的 `SUBAGENT_EXPECTED_ORDER` 一起改） |
| `tests/agent/middlewares/test_delegation_pressure*.py` ×3 | 改名 `test_execution_advisor*.py` + import/类名/env/配置键 |
| `tests/evals/test_shared_eval_controls.py` | env 名 |
| `AGENTS.md`；`agent/middlewares/README.{md,zh,ja,ko}.md`；`wiki/context-governance/system-reminder/README.{md,zh,ja,ko}.md`、`wiki/loop-prevention/README.{md,zh,ja,ko}.md`、`wiki/long-running-tasks/workmode/README.{md,zh,ja,ko}.md` | 旧名替换（历史 TODO 计划不回改） |
| **改动 1-5（建议层）** | |
| `agent/middlewares/subagent_grep_nudge/__init__.py` | 新建 |
| `agent/middlewares/subagent_grep_nudge/detect.py` | 新建（§4.1） |
| `agent/middlewares/subagent_grep_nudge/availability.py` | 新建（§4.2，纯内存探针） |
| `agent/middlewares/subagent_grep_nudge/core.py` | 新建（§4.3-4.5） |
| `agent/middlewares/specs.py` | `ChildBuildContext.code_intel_available` + 新 spec 行（§5） |
| `agent/tools/subagent/spawn/child_agent_factory.py` | 传 `code_intel_available`（§6） |
| `config/features/agent_side/subagent_grep_nudge.py` | 新建（§7） |
| `config/features/agent_side/__init__.py` / `config/features/__init__.py` | 导出新配置 |
| `agent/middlewares/execution_advisor/core.py` | 内存探针 + `_code_intel_hint()` + 三处消息门控化（§8） |
| **改动 7（P1）** | |
| `agent/tools/code_intel/query/degrade.py` | 新建 |
| `agent/tools/code_intel/query/models.py` / `query/core.py` / `tools.py` | 修改 |
| `tests/agent/tools/code_intel/test_explore_degrade.py` | 新建 |
