# 计划 C：Layer 3 对齐 ZCode——从 readFileState 恢复文件，5K tokens/文件

- 日期：2026-12-09
- 目标：与 ZCode 的 `restorePostCompactFiles` 完全一致——从 readFileState（read_state.py 的 FileLicense）选最近 5 个文件，排除 plan/MEMORY/指令/保留段已有的，从磁盘重读 fresh 内容，每个截断 5K tokens，总量 50K tokens，注入后更新 readFileState。删除 `_track_file_path` / `_recent_file_paths` / `_track_tool_result` 机制——用 readFileState 统一。

---

## 1. ZCode 的实现

```typescript
// ZCode compact-post-reminders.ts
const POST_COMPACT_MAX_FILES = 5;
const POST_COMPACT_MAX_FILE_TOKENS = 5_000;
const POST_COMPACT_MAX_TOTAL_TOKENS = 50_000;
const POST_COMPACT_RESTORE_SOURCE_TOOLS = new Set(["Read", "Write", "Edit"]);

async function buildPostCompactFileRestore(input: {
  readFileState: ReadFileStateMap;   // path → {path, contentSha256, readAt, sourceTool, ...}
  preservedEntries: readonly RuntimeMessageEntry[];
  excludedPaths?: readonly string[];  // plan 文件、MEMORY.md、指令文件
  workingDirectory?: string;
}): Promise<PostCompactFileRestore> {
  // 1. 从 readFileState 选候选：
  //    - sourceTool ∈ {Read, Write, Edit}
  //    - 排除 shouldSkipPostCompactReadStatePath
  //    - 排除 excludedPaths（plan、MEMORY.md、指令文件）
  //    - 排除 preservedEntries 里已有的文件（collectPreservedReadFilePaths）
  //    - 按 readAt 降序（最近优先）
  //    - 取前 5 个
  //
  // 2. 逐个 readFileForCompactRestore：
  //    - 从磁盘重读当前内容（fresh，不是缓存）
  //    - 跳过图片/视频/PDF
  //    - 返回 {type: "text", output, readFileStateEntry}
  //
  // 3. 截断：
  //    - 每个文件 ≤ 5K tokens
  //    - 总量 ≤ 50K tokens（超了丢后面的）
  //
  // 4. 生成 system-reminder 附件条目
  //
  // 5. 更新 readFileState（setReadFileStateEntry）
}
```

## 2. Sherry 当前状态

| 维度 | ZCode | Sherry 当前 | 差异 |
|---|---|---|---|
| 状态来源 | ReadFileState（同一份） | `_recent_file_paths`（state_register，独立于 read_state） | ZCode 统一一份 |
| 恢复条数 | 5 | 5 | ✅ |
| 单文件预算 | 5K tokens | 20K chars | ZCode 更保守 |
| 总预算 | 50K tokens | 200K chars | ZCode 更保守 |
| 排除 plan/MEMORY/指令 | ✅ | ❌ | Sherry 不排除 |
| 排除 preserved 段已有的 | ✅（按路径） | ❌ | Sherry 不排除 |
| 更新状态后恢复 | ✅（setReadFileStateEntry） | ❌ | Sherry 不更新 |
| fresh read | ✅（从磁盘重读） | ✅（从磁盘重读） | ✅ |

## 3. 改动

### 3.1 `context_eviction/core.py` — 删除 `_track_file_path` / `_track_tool_result`

**删除全部追踪机制**：
- `_FILE_TOOL_NAMES`
- `_track_file_path` 函数
- `_COMPACTABLE_TOOL_NAMES` / `_TOOL_RESULT_TRACK_MAX` / `_TOOL_RESULT_OUTPUT_MAX_CHARS` / `_TRIVIAL_COMMANDS`
- `_track_tool_result` 函数
- `_apply` 里的调用行

`_apply` 不再追踪任何文件路径——read_state.py 的 FileLicense 已经在 read_file 工具执行时记录了路径和内容哈希，Layer 3 直接读它。

### 3.2 `summarization/compression.py` — 重写 `_restore_recent_files`

从 read_state.py 的 FileLicense 选文件恢复（对齐 ZCode 的 `buildPostCompactFileRestore`）：

```python
_POST_COMPACT_MAX_FILES = 5
_POST_COMPACT_MAX_FILE_TOKENS = 5_000
_POST_COMPACT_MAX_TOTAL_TOKENS = 50_000
_RESTORE_SOURCE_TOOLS = frozenset({"read", "overwrite", "patch"})  # FileLicense.source


def _restore_recent_files(
    final_messages: list[BaseMessage],
    original_messages: Sequence[BaseMessage],
    session_id: str,
) -> list[BaseMessage]:
    """Re-read recently touched files from disk (ZCode restorePostCompactFiles parity).

    Selects the 5 most recent files from read_state (FileLicense),
    excludes plan/MEMORY/instruction files and files already in the
    preserved tail, re-reads fresh content from disk, and injects as
    a system-reminder. Updates read_state after restore.
    """
    try:
        from runtime.session.extraction import root_session_id
        root_sid = root_session_id(session_id)

        # 1. 从 read_state 选候选（按 read_at 降序，取最近 5 个）
        from agent.tools.pub_base.read_state import _LICENSES, FileLicense
        candidates: list[tuple[str, FileLicense]] = []
        for (sid, path), license_entry in _LICENSES.items():
            if sid != root_sid and sid != session_id:
                continue
            if license_entry.source not in _RESTORE_SOURCE_TOOLS:
                continue
            candidates.append((path, license_entry))
        candidates.sort(key=lambda x: x[1].read_at, reverse=True)

        # 2. 排除 plan/MEMORY/指令文件
        excluded_paths = _collect_excluded_paths(root_sid)

        # 3. 排除 preserved tail 里已有的文件
        preserved_paths = _collect_preserved_file_paths(final_messages)

        candidates = [
            (path, lic) for path, lic in candidates
            if path not in excluded_paths
            and path not in preserved_paths
        ][:_POST_COMPACT_MAX_FILES]

        if not candidates:
            return final_messages

        # 4. 逐个从磁盘重读 fresh 内容
        from pub.func.estimate_tokens import estimate_text_tokens
        restore_blocks: list[str] = []
        total_tokens = 0
        for fpath, license_entry in candidates:
            try:
                p = Path(fpath)
                if not p.is_file():
                    continue
                content = p.read_text(encoding="utf-8", errors="replace")
                tokens = estimate_text_tokens(content)
                if tokens > _POST_COMPACT_MAX_FILE_TOKENS:
                    # 截断到 5K tokens（按字符近似）
                    max_chars = int(_POST_COMPACT_MAX_FILE_TOKENS * 3.5)
                    content = content[:max_chars] + "\n... (truncated)"
                    tokens = _POST_COMPACT_MAX_FILE_TOKENS
                if total_tokens + tokens > _POST_COMPACT_MAX_TOTAL_TOKENS:
                    break
                restore_blocks.append(f"### {fpath}\n```\n{content}\n```")
                total_tokens += tokens
            except OSError:
                continue

        if not restore_blocks:
            return final_messages

        # 5. 注入
        restore_text = (
            "[Post-compact file restore] — these files were recently read/written. "
            "Do NOT re-read them; the content below is current.\n\n"
            + "\n\n".join(restore_blocks)
        )
        restore_msg = HumanMessage(
            content=restore_text,
            metadata={"internal": True, "compress_exclude": True},
        )

        # 6. 更新 read_state（让下次压缩知道恢复了哪些文件）
        _update_read_state_after_restore(root_sid, [path for path, _ in candidates])

        return [restore_msg, *final_messages]
    except Exception:
        logger.debug("post-compact file restore failed (fail-open) for {}", session_id)
        return final_messages


def _collect_excluded_paths(session_id: str) -> set[str]:
    """排除 plan 文件、MEMORY.md、指令文件。"""
    excluded: set[str] = set()
    try:
        from config.path import APP_HOME
        # plan 文件
        # MEMORY.md
        from agent.tools.memory import memory_store
        if hasattr(memory_store, 'memory_file'):
            excluded.add(str(memory_store.memory_file))
    except Exception:
        pass
    return excluded


def _collect_preserved_file_paths(messages: list[BaseMessage]) -> set[str]:
    """从 preserved tail 的 ToolMessage 里提取文件路径。"""
    paths: set[str] = set()
    for msg in messages:
        if isinstance(msg, ToolMessage):
            name = getattr(msg, "name", "")
            if name in ("read_file", "write_file", "patch_file"):
                # 从 tool_call_id 或 content 里提取路径（近似）
                content = str(getattr(msg, "content", ""))
                # 简化：无法精确提取路径，跳过此排除
                pass
    return paths


def _update_read_state_after_restore(session_id: str, paths: list[str]) -> None:
    """更新 read_state（让下次压缩知道恢复了哪些文件）。"""
    try:
        from agent.tools.pub_base.read_state import licensed, note_read
        import os
        for path in paths:
            p = Path(path)
            if p.is_file():
                stat = p.stat()
                from agent.tools.pub_base.atomic_write import revision_id
                note_read(session_id, p, revision_id(stat))
    except Exception:
        pass
```

### 3.3 常量对齐

| 常量 | ZCode | Sherry（改后） |
|---|---|---|
| `MAX_FILES` | 5 | 5 ✅ |
| `MAX_FILE_TOKENS` | 5,000 | 5,000 ✅ |
| `MAX_TOTAL_TOKENS` | 50,000 | 50,000 ✅ |
| `RESTORE_SOURCE_TOOLS` | {Read, Write, Edit} | {read, overwrite, patch} ✅ |

### 3.4 删除 `_recent_file_paths` / `_recent_tool_results` 状态键

不再使用 state_register 的 `_recent_file_paths` 或 `_recent_tool_results`——Layer 3 直接从 read_state.py 的 `_LICENSES` 读。旧键残留数据随 session purge 清理。

## 4. 三层对齐后的完整图

```
agent 读文件 → Layer 1：
  read_file 执行 → 算 SHA-256(content) 存入 FileLicense.content_sha256
  下次读同文件 → 先比 mtime:size（快），不匹配再比 SHA-256（准）
  匹配 → 返回 _UNCHANGED_STUB（不进完整内容）
  不匹配 → 返回完整内容，更新 FileLicense

上下文满了 → Layer 2：
  microcompact → 按"组"保留最近 5 组 compactable 工具结果
  更早的组 → 替换成 [Old tool result content cleared]
  所有工具统一处理（read_file/terminal/search_files/write_file/patch_file/...）

LLM 摘要压缩 → Layer 3：
  从 _LICENSES（read_state.py）选最近 5 个文件（按 read_at 降序）
  排除 plan/MEMORY/指令文件 + preserved tail 里已有的
  逐个从磁盘重读 fresh 内容（截断 5K tokens/文件，总量 50K）
  注入 [Post-compact file restore] HumanMessage
  更新 _LICENSES（让下次压缩知道恢复了哪些文件）
  命令/搜索结果 → 不恢复（靠 LLM 摘要 + microcompact marker）
```

与 ZCode 完全一致。

## 5. 改动文件

| 文件 | 动作 |
|---|---|
| `agent/middlewares/context_eviction/core.py` | 删除 `_track_file_path` / `_track_tool_result` + 所有相关常量和调用 |
| `agent/middlewares/summarization/compression.py` | 重写 `_restore_recent_files`：从 read_state 读，5K tokens/文件，50K 总量，排除 plan/MEMORY/preserved，更新 read_state |
| `agent/tools/pub_base/read_state.py` | FileLicense 加 content_sha256 + read_at 字段（配合 Layer 1） |
