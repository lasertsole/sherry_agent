# 计划：dev 仓 file path tracking + file restore 对齐

- 日期：2026-12-07（R3 修订：2026-12-08，加 session ID 不匹配修复）
- 目标：让 dev 仓的 main agent 和 subagent 在 file path tracking 和 file restore 上完全对齐

---

## 1. 当前 dev 仓状态

- file path tracking 在 `message_persistence/core.py`（`awrap_tool_call`）→ **main-only**，子 agent 不覆盖
- `_restore_recent_files` 在 `compression.py` 扫描 `original_messages` 找 ToolMessage → **已验证失败**（消息被压缩清除）
- `overflow.py` 已有简单版调用 → **正确，不用改**

## 2. 目标状态

- file path tracking 在 `context_eviction/core.py`（`_apply`）→ **`_BOTH`**，主+子都覆盖
- `_restore_recent_files` 在 `compression.py` 读 `state_register._recent_file_paths` → **已验证成功**
- `overflow.py` 不变
- **子 agent 写路径时用 root session ID** → 主 agent 压缩时能读到子 agent 记录的路径

## 3. 为什么这 3 个改动覆盖子 agent

改动 1 和 2 把 file path tracking 从 `message_persistence/core.py`（只在 main 链）移到 `context_eviction/core.py`（在 `_BOTH` 链）。`_BOTH` = `specs.py` 的 `required_in=_BOTH`，意味着 ContextEviction 中间件在主 agent 和子 agent 的中间件链中**都注册**。子 agent 调 read_file/write_file/patch_file 时，ContextEviction 的 `_apply` 也会执行 `_track_file_path`，把文件路径写入 `state_register._recent_file_paths`。

改动 3 替换 `_restore_recent_files` 函数体。这个函数在 `CompressionMixin` 中，而 `Summarization`（继承 `CompressionMixin`）也在 `_BOTH` 链中。子 agent 压缩时也会调 `_restore_recent_files`，从 `state_register` 读路径、从磁盘读文件内容、注入为 `compress_exclude=True` 的 HumanMessage。

因此：**不需要单独给子 agent 加代码**，3 个改动都在 `_BOTH` 链的中间件里，主和子自动覆盖。

---

## 4. Session ID 不匹配问题（R3 新增）

### 问题

子 agent 的 session ID 是 `agent:<root>:subagent:<uuid>`（如 `agent:evals-deepswe-local-xxx:subagent:abc123`）。主 agent 的 session ID 是 `<root>`（如 `evals-deepswe-local-xxx`）。

`_track_file_path` 用当前 session_id 写入 state_register。子 agent 调 read_file 时，路径写入 `agent:evals-deepswe-local-xxx:subagent:abc123` 的 state。但主 agent 压缩时 `_restore_recent_files` 读 `evals-deepswe-local-xxx` 的 state → **0 条路径**。

### 修复

`_track_file_path` 写入时用 `root_session_id(session_id)` 解析出 root session ID，写入 root 的 state。这样主 agent 和子 agent 压缩时都能读到所有路径。

**文件**：`agent/middlewares/context_eviction/core.py`

**before**（`_track_file_path` 函数内，搜索 `from runtime import state_register_mem as _srm`）：
```python
        from runtime import state_register_mem as _srm
        existing = _srm.get_state(session_id, "_recent_file_paths", []) or []
        fp_str = str(fpath)
        if fp_str not in existing:
            existing.append(fp_str)
            if len(existing) > 20:
                existing = existing[-20:]
            _srm.set_state(session_id, "_recent_file_paths", existing)
```

**after**：
```python
        # Write to the ROOT session's state_register, not the current (possibly child) session.
        # Subagent session IDs are like "agent:<root>:subagent:<uuid>" — root_session_id
        # extracts "<root>" so the main agent's compression can read paths recorded by children.
        from runtime.session.extraction import root_session_id
        root_sid = root_session_id(session_id)
        from runtime import state_register_mem as _srm
        existing = _srm.get_state(root_sid, "_recent_file_paths", []) or []
        fp_str = str(fpath)
        if fp_str not in existing:
            existing.append(fp_str)
            if len(existing) > 20:
                existing = existing[-20:]
            _srm.set_state(root_sid, "_recent_file_paths", existing)
```

**依赖**：`runtime/session/extraction.py` 的 `root_session_id()` 函数（已存在于 dev 仓）：
```python
def root_session_id(session_id: str) -> str:
    """The MAIN session a (possibly nested) child session belongs to."""
    sid = (session_id or "").strip()
    if sid.startswith("agent:"):
        parts = sid.split(":")
        if len(parts) >= 4 and parts[2] in ("subagent", "swarm"):
            return parts[1]
    return sid
```

---

## 5. 改动清单（3 个文件，含 session ID 修复）

### 改动 1：`agent/middlewares/message_persistence/core.py` — 删除

删除 `_FILE_TOOL_NAMES` 常量 + `_track_file_path` 函数（搜索 `_FILE_TOOL_NAMES = frozenset` 到 `except Exception: pass`）。

删除 `awrap_tool_call` 中的调用（搜索 `_track_file_path(session_id, request.tool_call)`，删这一行）。

### 改动 2：`agent/middlewares/context_eviction/core.py` — 添加（含 session ID 修复）

**before**（搜索 `_SESSION_ID_ERROR = "ContextEvictionMiddleware: session_id is required"`）：
```python
_READ_FILE_TOOL = "read_file"
_SESSION_ID_ERROR = "ContextEvictionMiddleware: session_id is required"
```

**after**：
```python
_READ_FILE_TOOL = "read_file"
_SESSION_ID_ERROR = "ContextEvictionMiddleware: session_id is required"

_FILE_TOOL_NAMES = frozenset({"read_file", "write_file", "patch_file"})


def _track_file_path(session_id: str, tool_call: dict[str, Any]) -> None:
    """Record file paths touched by file tools into state_register."""
    try:
        name = str(tool_call.get("name", "") or "")
        if name not in _FILE_TOOL_NAMES:
            return
        args = tool_call.get("args", {}) or {}
        fpath = args.get("path") or args.get("file_path")
        if not fpath:
            return
        # Write to the ROOT session's state_register, not the current (possibly child) session.
        from runtime.session.extraction import root_session_id
        root_sid = root_session_id(session_id)
        from runtime import state_register_mem as _srm
        existing = _srm.get_state(root_sid, "_recent_file_paths", []) or []
        fp_str = str(fpath)
        if fp_str not in existing:
            existing.append(fp_str)
            if len(existing) > 20:
                existing = existing[-20:]
            _srm.set_state(root_sid, "_recent_file_paths", existing)
    except Exception:
        pass
```

**before**（`_apply` 方法，搜索 `lambda message: self._maybe_evict(message, session_id)` 后的 `)` ）：
```python
                response = _rewrite_tool_messages(
                    response, lambda message: self._maybe_evict(message, session_id)
                )
```

**after**：
```python
                response = _rewrite_tool_messages(
                    response, lambda message: self._maybe_evict(message, session_id)
                )
                _track_file_path(session_id, request.tool_call)
```

### 改动 3：`agent/middlewares/summarization/compression.py` — 替换函数体

添加 `import json`（搜索 `import re`，在前面加 `import json`）。

替换 `_restore_recent_files` 函数体（搜索 `def _restore_recent_files`，替换整个 try 块为 state_register 方案）：

```python
def _restore_recent_files(
    final_messages: list[AnyMessage],
    original_messages: list[AnyMessage],
    session_id: str,
) -> list[AnyMessage]:
    """Re-read recently touched files from disk and inject as a system-reminder."""
    try:
        from runtime import state_register_mem as _srm
        raw_paths = _srm.get_state(session_id, "_recent_file_paths", [])
        if not isinstance(raw_paths, list):
            raw_paths = []
        file_paths: list[str] = []
        seen: set[str] = set()
        for p in reversed(raw_paths):
            ps = str(p)
            if ps not in seen:
                seen.add(ps)
                file_paths.append(ps)
            if len(file_paths) >= _POST_COMPACT_MAX_FILES:
                break
        if not file_paths:
            return final_messages
        restore_blocks: list[str] = []
        total_chars = 0
        for fpath in file_paths:
            try:
                p = Path(fpath)
                if not p.is_file():
                    continue
                content = p.read_text(encoding="utf-8", errors="replace")
                if len(content) > _POST_COMPACT_MAX_FILE_CHARS:
                    content = content[:_POST_COMPACT_MAX_FILE_CHARS] + "\n... (truncated)"
                if total_chars + len(content) > _POST_COMPACT_MAX_TOTAL_CHARS:
                    break
                restore_blocks.append(f"### {fpath}\n```\n{content}\n```")
                total_chars += len(content)
            except OSError:
                continue
        if not restore_blocks:
            return final_messages
        restore_text = (
            "[Post-compact file restore] — these files were recently read/written. "
            "Do NOT re-read them; the content below is current.\n\n"
            + "\n\n".join(restore_blocks)
        )
        restore_msg = HumanMessage(
            content=restore_text,
            metadata={"internal": True, "compress_exclude": True},
        )
        return [restore_msg, *final_messages]
    except Exception:
        logger.debug("post-compact file restore failed (fail-open) for {}", session_id)
        return final_messages
```

注意：`_restore_recent_files` 用 `session_id`（主 agent 的）读 state_register。因为改动 2 中 `_track_file_path` 用 `root_session_id` 写入，主 agent 的 session_id 就是 root，所以能读到子 agent 记录的路径。

---

## 6. 不用改的

- `overflow.py` — dev 已有正确版本
- `delegation_pressure/core.py` — `has_write` 等功能已对齐
- `skill_review_runner.py` / `memory_review.py` — 已对齐
- `completion_message.py` — 已有 `compress_exclude`
- `local_driver.py` — prompt 已对齐
- `terminal/core.py` — regex 已对齐
- `runtime/session/extraction.py` — `root_session_id()` 已存在，不需要新增

---

## 7. 验收

| 条件 | 结果 |
|---|---|
| `message_persistence/core.py` 无 `_track_file_path` | ✅ |
| `context_eviction/core.py` 有 `_track_file_path`（用 `root_session_id`） | ✅ |
| `compression.py` `_restore_recent_files` 读 `state_register._recent_file_paths` | ✅ |
| `overflow.py` 不变 | ✅ |
| 子 agent 调 read_file 后 root session 的 state_register 有路径 | ✅ |
| 主 agent 压缩后 file restore 触发 | 待测试 |
| 子 agent 压缩后 file restore 触发 | 待测试 |
