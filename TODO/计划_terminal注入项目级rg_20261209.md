# 计划：terminal 注入项目级 rg + 拦截 grep（rg 可用时禁止 grep）

- 日期：2026-12-09（v2：加 grep 拦截）
- 来源：SubagentGrepNudge 触发 10+ 次仍零 code-intel 使用——模型无视提示。改为两步：(1) 把 rg 注入 PATH 让 agent 天然能用；(2) rg 可用时直接拦截 grep 命令，返回工具调用失败 + 引导用 rg。
- 范围：主 agent 和子 agent 的 terminal 工具；仅在有项目目录的 session 中生效。

---

## 1. 设计

```
terminal 调用 → _child_env(session_id)
  │
  ├── 有 project_dir？
  │     ├── YES → resolve_rg() 拿 rg 二进制
  │     │         创建 session 专属 bin 目录，只放 rg shim
  │     │         bin 目录加 PATH 头部
  │     │         → agent 跑 `rg` 能用
  │     └── NO → PATH 不变

terminal 调用 → _check_grep_blocked(command, session_id)
  │
  ├── 命令含 grep/egrep/fgrep？
  │     ├── YES + rg 可用（project session）→ 返回 ToolMessage(status=error)
  │     │     "ripgrep (rg) is available in this project. Use `rg` instead of `grep`.
  │     │      rg is faster, respects .gitignore by default, and shows results in a
  │     │      cleaner format. Example: rg 'pattern' src/ --type py"
  │     └── YES + rg 不可用 → 放行（系统无 rg，grep 是唯一选择）
  └── NO → 放行
```

**两层组合**：
1. PATH 注入——rg 可用，agent 天然会发现并使用
2. grep 拦截——rg 可用时直接拒绝 grep，返回引导消息。agent 别无选择，必须用 rg

**与 SubagentGrepNudge 的关系**：Nudge 在 grep **结果末尾**追加提示（advisory，模型无视）；拦截在 grep **执行前**返回失败（hard block，模型必须换 rg）。拦截比 nudge 更强，但只在 rg 可用时生效——rg 不可用时 grep 照常用。

## 2. 改动

### 2.1 `agent/tools/terminal/core.py` — `_child_env` 注入 rg shim

**文件**：`agent/tools/terminal/core.py`，函数 `_child_env`（备份 L92-101）

**before**：
```python
def _child_env(session_id: str) -> dict[str, str]:
    """Scrubbed child environment, tagged with the session id."""
    env = scrub_env()
    if session_id:
        env["SHERRY_SESSION_ID"] = session_id
    return env
```

**after**：
```python
def _child_env(session_id: str) -> dict[str, str]:
    """Scrubbed child environment, tagged with the session id.

    When the session has a project directory, the resolved ripgrep binary is
    exposed as a ``rg`` command via a per-session shim directory prepended to
    PATH. Outside a project session, PATH is untouched.
    """
    env = scrub_env()
    if session_id:
        env["SHERRY_SESSION_ID"] = session_id
        env = _inject_project_rg(env, session_id)
    return env


def _inject_project_rg(env: dict[str, str], session_id: str) -> dict[str, str]:
    """Prepend a per-session bin dir containing only an ``rg`` shim to PATH.

    Fail-open: any error leaves PATH unchanged.
    """
    try:
        from runtime.session.project_dir import current_project_dir

        project_dir = current_project_dir(session_id)
        if not project_dir:
            return env

        from agent.tools.pub_base.rg_resolver import resolve_rg

        rg_binary = resolve_rg()
        if not rg_binary:
            return env

        from config.path import APP_HOME

        bin_dir = Path(APP_HOME) / "sessions" / session_id / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)

        if os.name == "nt":
            shim = bin_dir / "rg.bat"
            shim.write_text(f'@"{rg_binary}" %*\n', encoding="ascii")
        else:
            shim = bin_dir / "rg"
            shim.write_text(
                f'#!/bin/sh\nexec "{rg_binary}" "$@"\n', encoding="utf-8"
            )
            os.chmod(shim, 0o755)

        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    except Exception:  # noqa: BLE001
        logger.debug("terminal: rg PATH injection skipped for {}", session_id, exc_info=True)
    return env
```

### 2.2 `agent/tools/terminal/core.py` — grep 拦截

在 `_check_dangerous` / `_check_hitl_danger` 之后、执行前，加一个 `_check_grep_blocked`：

```python
# Match grep as a COMMAND (start of command or after pipe/&&/||/;), not as
# part of another command like `git grep` or `echo grep`.
# Patterns: "grep ..." at start, or "| grep ..." / "&& grep ..." etc.
_GREP_COMMAND_PATTERN = re.compile(
    r'(?:^|\|\s*|&&\s*|\|\|\s*|;\s*)'
    r'(grep|egrep|fgrep)\b'
)

_GREP_BLOCKED_MESSAGE = (
    "ripgrep (rg) is available in this project. Use `rg` instead of `grep`.\n"
    "rg is faster, respects .gitignore by default, and shows results in a\n"
    "cleaner format. Examples:\n"
    "  rg 'pattern'                    # search current dir recursively\n"
    "  rg 'pattern' src/ --type py     # search only Python files\n"
    "  rg 'pattern' -i                 # case-insensitive\n"
    "  rg 'pattern' -l                 # list files with matches only\n"
    "  rg 'pattern' -A 5 -B 2          # show context lines"
)


def _check_grep_blocked(joined: str, session_id: str) -> None:
    """When rg is available (project session), block grep/egrep/fgrep commands.

    Only blocks grep as a standalone command (start of line or after pipe/&&/||/;).
    `git grep` is NOT blocked (grep is a subcommand of git, not a standalone call).
    Raises ToolException with a message guiding the agent to use rg instead.
    No-op when rg is not available.
    """
    if not _GREP_COMMAND_PATTERN.search(joined):
        return
    # Check if rg is available for this session
    try:
        from runtime.session.project_dir import current_project_dir

        if not current_project_dir(session_id):
            return  # no project dir → don't block grep
    except Exception:
        return  # fail-open
    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        if not resolve_rg():
            return  # rg not installed → don't block grep
    except Exception:
        return  # fail-open
    raise ToolException(_GREP_BLOCKED_MESSAGE)
```

**调用位置**（`_run` 和 `_arun` 中，`_check_hitl_danger` 之后）：

```python
        self._check_dangerous(cmd_str)
        self._check_hitl_danger(cmd_str)
        self._check_grep_blocked(cmd_str, bound_session)  # ← 新增
```

### 2.3 导入

`terminal/core.py` 已导入 `re`、`ToolException`、`logger`。`resolve_rg`、`current_project_dir` 在函数内 lazy import。

### 2.4 terminal 工具描述（可选更新）

```python
description: str = "Run shell commands on this Linux machine."
```

不变。不主动告知 agent 有 rg 或 grep 被拦截——agent 会在第一次 grep 失败时收到引导消息。

## 3. 拦截逻辑边界

| 场景 | 行为 |
|---|---|
| `grep -rn 'foo' .` + rg 可用 | **拦截**：返回错误 + rg 引导 |
| `grep -rn 'foo' .` + rg 不可用 | **放行**：grep 正常执行 |
| `cat file \| grep pattern` + rg 可用 | **拦截**：管道里的 grep 也拦（`\| grep` 匹配） |
| `rg 'foo' .` | **放行**：rg 不拦截 |
| `git grep 'foo'` | **放行**：grep 前是 `git `（空格），不匹配 `(?:^\|\|\s*...)grep`——git 是独立命令 |
| `echo "grep"` | **放行**：echo 在前，grep 不在命令起始位置 |

**误判风险**：正则 `(?:^|\|\s*|&&\s*|\|\|\s*|;\s*)(grep|egrep|fgrep)\b` 只匹配命令起始位置的 grep（行首、管道后、&&/||/; 后），不匹配 `git grep`（git 在前）、`echo grep`（echo 在前）。极低误判风险。

## 4. 不改的

| 项 | 理由 |
|---|---|
| `resolve_rg()` | 已有，不改 |
| `search_files` 工具 | 独立工具，不受影响 |
| SubagentGrepNudge | 保留——nudge 引导 code-intel 结构工具，拦截强制 rg，互补 |
| microcompact / dedup | 不受影响 |

## 5. 测试

### `tests/agent/tools/test_terminal_rg_injection.py`（新建）

1. `test_rg_injected_when_project_dir` — PATH 含 bin 目录，shim 存在
2. `test_rg_not_injected_without_project_dir` — PATH 不变
3. `test_grep_blocked_when_rg_available` — grep 命令 + rg 可用 → ToolException + 消息含 "rg"
4. `test_grep_allowed_when_rg_unavailable` — grep 命令 + rg 不可用 → 不抛异常
5. `test_grep_allowed_without_project_dir` — grep 命令 + 无 project_dir → 不抛异常
6. `test_rg_not_blocked` — `rg 'foo'` → 不抛异常
7. `test_git_grep_not_blocked` — `git grep 'foo'` → 不抛异常
8. `test_fail_open_on_error` — resolve_rg 抛异常 → grep 放行

## 6. 验证命令

```bash
uv run --no-sync pytest tests/agent/tools/test_terminal_rg_injection.py -q
uv run --with ruff ruff check agent/tools/terminal/core.py
uv run --no-sync basedpyright agent/tools/terminal/core.py
```

## 7. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 误判（echo/变量名含 grep） | eval 场景几乎不发生；可后续改成只匹配命令开头 |
| agent 卡在 grep 循环 | 不会——错误消息直接告诉它用 rg 和示例，模型会切换 |
| rg 二进制失效 | resolve_rg 返回 None → grep 不拦截，正常放行 |
| 回滚 | 删除 `_check_grep_blocked` 调用行 + `_inject_project_rg` 调用行 |

## 8. 改动文件总表

| 文件 | 动作 |
|---|---|
| `agent/tools/terminal/core.py` | `_child_env` 加 rg 注入 + `_check_grep_blocked` 拦截 + `_run`/`_arun` 调用 |
| `tests/agent/tools/test_terminal_rg_injection.py` | 新建：8 用例 |
