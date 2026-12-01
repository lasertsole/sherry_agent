# 计划：read license 持久化 — 共享 SQLite 表 + 重启后 lazy hydration

- 日期：2026-11-24
- 状态：**待评审**
- 来源：对标 ZCode 4.0.0 的 `read-file-state-hydrator`（`apps/zcode-cli/packages/core/src/agent/read-file-state-hydrator.ts`）—— ZCode 把 read state 嵌入 tool part metadata 随 checkpoint 持久化、resume 时 hydrate；Sherry 现仅进程内 `_LICENSES`、不持久化，重启后 CAS 失效。本计划用 Sherry 现有的共享 SQLite 基础设施（`registry.db` + `EvidenceLedger` 模式）实现等价能力
- 风险等级：**低** —— 新增一张 SQLite 表 + lazy hydration + 清理链接入，不改 `_LICENSES` 内存结构、不改 read_file/write_file CAS 逻辑、不改 checkpoint 序列化、不改消息格式；fail-open（表不可读 = 空许可证 = 当前行为）
- 关系：独立于 [[计划_记忆容量预算改为token估算]]

---

## 0. 问题与目标

### 0.1 现状（已逐行核实）

`_LICENSES: OrderedDict`（`read_state.py:75`），进程内、LRU 4096、模块级、**不持久化**。进程重启后清空 → `write_file` 找不到 license → `UnreadFileError` → 强制 re-read（安全但 agent 不被告知"文件在宕机期间被改过"，且多一次工具往返）。

### 0.2 目标

在 `registry.db`（与 `EvidenceLedger` 同库不同表）里加 `read_licenses` 表，`note_read`/`note_overwrite`/`note_edit` 同步 upsert，`forget_license`/`forget_session` 同步 delete，重启后 `licensed()` 首次调用时 lazy hydrate。**CAS 在重启后仍然生效**。

---

## 1. 现状锚点（全部已核实）

### 1.1 read_state.py 现状

| 位置 | 现状 |
|---|---|
| L30-35 | import：`threading` / `OrderedDict` / `dataclass` / `Path`（**无** `sqlite3` / `time` / `logger` / `contextmanager` / `Iterator`） |
| L49-66 | `FileLicense`（frozen dataclass）：`revision: str` / `encoding: str = "utf-8"` / `source: str = "read"` |
| L72-76 | `_MAX_LICENSES = 4096`；`_LICENSES: OrderedDict`；`_LOCK = threading.Lock()` |
| L79-80 | `_key(session_id, path) -> (session_id, str(path))` |
| L83-89 | `_store(session_id, path, revision, encoding, source)` — 内部写 `_LICENSES` + LRU 驱逐 |
| L92-94 | `note_read` → 调 `_store(..., "read")` |
| L97-99 | `note_overwrite` → 调 `_store(..., "overwrite")` |
| L102-118 | `note_edit` → **只在 `key in _LICENSES` 时**更新 revision（保留旧 encoding/source），不发明 license |
| L121-128 | `licensed` → `_LICENSES.get(key)` + move_to_end |
| L131-135 | `forget_session` → 删该会话全部 key |
| L138-149 | `forget_license` → 删单个 key |
| L152-155 | `forget_all` → `_LICENSES.clear()` |
| L24-27 | docstring："The registry is process-local and deliberately not persisted"（本计划改写这条） |

### 1.2 调用方

| 调用方 | 位置 |
|---|---|
| read_file 写 | `read_file.py:947` `note_read(session_id, resolved, revision_id(read_stat), encoding=encoding)` |
| write_file overwrite | `write_file.py:407` `note_overwrite(session_id, resolved, file_revision(resolved), encoding=license.encoding)` |
| write_file append | `write_file.py:353,361` `note_edit(...)` |
| read_file 读 | `read_file.py:205-227` `_unchanged_since_last_read` → `licensed(...)` |
| write_file 读 | `write_file.py` 的 `licensed(...)` |
| patch_file 读 | `patch_file.py` 的 `licensed(...)` |
| **forget_license 调用方** | `summarization/compression.py:89,114`（压缩 read 结果时调） |
| **forget_session 调用方** | **无！** grep 全仓库 `server/` + `agent/`：`forget_session` 只在 `__all__` 和 `__init__.py` 导出，无实际调用方。会话清理链 `purge_session_data` 不调它 |

### 1.3 会话清理链（关键发现）

`server/service/session_cleanup_service.py:77-260` 的 `purge_session_data(session_id)` 按序清理：
- (0) `delete_thread_history` → 连 **checkpoint DB** `SRC_DIR/checkpoints/sqlite.db`，删 `checkpoints` + `writes` 表
- (1) MesMemory
- (1.5) input queue
- (2) todo + taskflow
- (2.5) high-risk guard
- (3) HITL flag
- (3.5) background terminals
- (3.6) spawn budget
- (3.7) module-level per-session dicts（guardrail locks / interaction locks / shadow-git state）
- (4) session folder
- (5) plan knowledge
- (6) state registers
- (6.2) PathGuard denials
- (6.5) trajectory store
- (7) **evidence ledger** → `EvidenceLedger.purge_session(session_id)` via `asyncio.to_thread`（best-effort，try/except）
- (8) side chat link

**read_licenses 的清理走 (7.5) 步**，照抄 evidence ledger 的 `asyncio.to_thread` + try/except 模式。**不走 `delete_thread_history`**（它连的是 checkpoint DB，不是 `registry.db`）。

### 1.4 EvidenceLedger 模式（复用模板）

| 位置 | 现状 |
|---|---|
| `pub_base/evidence_ledger.py:130-160` | `EvidenceLedger._connection()` — `sqlite3.connect` + `PRAGMA busy_timeout=5000` + once-per-process `PRAGMA journal_mode=WAL` + `executescript(_SCHEMA)` + `threading.Lock` + `_initialized_paths: set[str]` |
| `evidence_ledger.py:1` | docstring: "SQLite evidence ledger (`src/data/registry.db`, `evidence_events` table)" |
| `evidence_ledger.py` | `purge_session(session_id)` classmethod — `DELETE FROM evidence_events WHERE session_id = ?` |
| `config/path.py:454-462` | `resolve_registry_db_path()` → `SRC_DIR / "data" / "registry.db"` |
| `config/path.py:466-473` | `resolve_evidence_ledger_path()` → 同一个 `registry.db` |
| `tests/agent/tools/pub_base/test_evidence_ledger.py:19-21` | 测试用 `monkeypatch.setattr(EvidenceLedger, "LEDGER_PATH", str(tmp_path / "ledger.db"))` 重定向 |

### 1.5 revision token

| 位置 | 现状 |
|---|---|
| `atomic_write.py:94-103` | `revision_id(stat_result)` → `f"mtime:{st_mtime_ns // 1_000_000}:size:{st_size}"` |
| `atomic_write.py:106` | `file_revision(path)` → `stat` 后调 `revision_id` |

---

## 2. 设计

### 2.1 表 schema

```sql
CREATE TABLE IF NOT EXISTS read_licenses (
    session_id TEXT NOT NULL,
    path       TEXT NOT NULL,
    revision   TEXT NOT NULL,
    encoding   TEXT NOT NULL DEFAULT 'utf-8',
    source     TEXT NOT NULL DEFAULT 'read',
    updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now') * 1000),
    PRIMARY KEY (session_id, path)
) WITHOUT ROWID;
```

- `session_id`：会话 id 字符串（与 `_LICENSES` key 一致，不转 `thread_id` int）
- `path`：resolved 绝对路径字符串
- `revision`：`mtime:<ms>:size:<bytes>` token
- `WITHOUT ROWID`：composite PK `(session_id, path)` 即索引

### 2.2 模块级 DB 连接管理 — 照抄 EvidenceLedger，适配模块级

read_state.py 是模块级函数（不是类），所以 DB plumbing 也是模块级函数：

```python
import sqlite3
import time
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from loguru import logger
from config.path import resolve_registry_db_path

_LICENSE_SCHEMA = """CREATE TABLE IF NOT EXISTS read_licenses (
    session_id TEXT NOT NULL, path TEXT NOT NULL, revision TEXT NOT NULL,
    encoding TEXT NOT NULL DEFAULT 'utf-8', source TEXT NOT NULL DEFAULT 'read',
    updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now') * 1000),
    PRIMARY KEY (session_id, path)
) WITHOUT ROWID;"""

#: 模块级 DB 路径变量（测试 monkeypatch 这个变量重定向，与 EvidenceLedger.LEDGER_PATH 同模式）
_LICENSE_DB_PATH: str = str(resolve_registry_db_path())

_init_lock = threading.Lock()
_initialized_paths: set[str] = set()


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    """Open a short-lived sync connection to the shared registry DB (fail-open).

    WAL + busy_timeout + once-per-path schema init, exactly like
    EvidenceLedger._connection(). The path is read from the module-level
    _LICENSE_DB_PATH variable so tests can monkeypatch it.
    """
    db_path = _LICENSE_DB_PATH
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        if db_path not in _initialized_paths:
            with _init_lock:
                if db_path not in _initialized_paths:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_LICENSE_SCHEMA)
                    _initialized_paths.add(db_path)
        yield conn
    finally:
        conn.close()
```

**路径解析时机**：`_LICENSE_DB_PATH` 在模块 import 时解析为字符串。测试用 `monkeypatch.setattr(read_state_module, "_LICENSE_DB_PATH", str(tmp_path / "test.db"))` 重定向（与 `EvidenceLedger.LEDGER_PATH` 同模式）。`_initialized_paths` 是 set，重定向后新路径会重新 init schema。

### 2.3 写侧 — `note_read` / `note_overwrite` / `note_edit`

`note_read` 和 `note_overwrite` 走 `_store`（无条件写），persist 也无条件：

```python
def _store(session_id: str, path: Path, revision: str, encoding: str, source: str) -> None:
    key = _key(session_id, path)
    with _LOCK:
        _LICENSES[key] = FileLicense(revision=revision, encoding=encoding, source=source)
        _LICENSES.move_to_end(key)
        while len(_LICENSES) > _MAX_LICENSES:
            _LICENSES.popitem(last=False)
    _persist_upsert(session_id, str(path), revision, encoding, source)  # 新增


def note_read(session_id: str, path: Path, revision: str, encoding: str = "utf-8") -> None:
    _store(session_id, path, revision, encoding, "read")


def note_overwrite(session_id: str, path: Path, revision: str, encoding: str = "utf-8") -> None:
    _store(session_id, path, revision, encoding, "overwrite")
```

**`note_edit` 的 persist 必须有条件**——`note_edit` 只在 `key in _LICENSES` 时更新（不发明 license），persist 也必须只在更新成功时执行：

```python
def note_edit(session_id: str, path: Path, revision: str) -> None:
    key = _key(session_id, path)
    should_persist = False
    persist_encoding = "utf-8"
    persist_source = "read"
    with _LOCK:
        existing = _LICENSES.get(key)
        if existing is not None:
            _LICENSES[key] = FileLicense(revision=revision, encoding=existing.encoding, source=existing.source)
            _LICENSES.move_to_end(key)
            should_persist = True
            persist_encoding = existing.encoding
            persist_source = existing.source
    if should_persist:
        _persist_upsert(session_id, str(path), revision, persist_encoding, persist_source)
```

`_persist_upsert`：

```python
def _persist_upsert(session_id: str, path_str: str, revision: str, encoding: str, source: str) -> None:
    """Upsert one license into the shared SQLite table (fail-open)."""
    try:
        with _db() as conn:
            conn.execute(
                "INSERT INTO read_licenses (session_id, path, revision, encoding, source, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (session_id, path) DO UPDATE SET "
                "revision=excluded.revision, encoding=excluded.encoding, "
                "source=excluded.source, updated_at=excluded.updated_at",
                (session_id, path_str, revision, encoding, source, int(time.time() * 1000)),
            )
            conn.commit()
    except Exception:
        logger.debug("read_state: license persist failed for {} {}", session_id, path_str)
```

**persist 在 `_LOCK` 外**——SQLite 有自己的 `busy_timeout` 管并发；`_LOCK` 只保护内存 `_LICENSES`。

### 2.4 删除侧 — `forget_license` / `forget_session` / `forget_all`

```python
def forget_license(session_id: str, path: Path) -> None:
    key = _key(session_id, path)
    with _LOCK:
        _LICENSES.pop(key, None)
    _persist_delete(session_id, str(path))  # 新增


def forget_session(session_id: str) -> None:
    with _LOCK:
        for key in [k for k in _LICENSES if k[0] == session_id]:
            del _LICENSES[key]
    _HYDRATED_SESSIONS.discard(session_id)  # 新增：允许重建会话重新 hydrate
    _persist_delete_session(session_id)     # 新增


def forget_all() -> None:
    """Drop every license (tests; a restart has the same effect)."""
    with _LOCK:
        _LICENSES.clear()
    _HYDRATED_SESSIONS.clear()              # 新增：测试隔离
    # _initialized_paths 不清：测试用 monkeypatch 重定向 _LICENSE_DB_PATH，
    # 新路径自然不在 _initialized_paths 里 → 下次 _db() 会重新 init。
```

`_persist_delete` / `_persist_delete_session`（fail-open，同 `_persist_upsert` 模式）：

```python
def _persist_delete(session_id: str, path_str: str) -> None:
    try:
        with _db() as conn:
            conn.execute("DELETE FROM read_licenses WHERE session_id=? AND path=?",
                         (session_id, path_str))
            conn.commit()
    except Exception:
        logger.debug("read_state: license delete failed for {} {}", session_id, path_str)

def _persist_delete_session(session_id: str) -> None:
    try:
        with _db() as conn:
            conn.execute("DELETE FROM read_licenses WHERE session_id=?", (session_id,))
            conn.commit()
    except Exception:
        logger.debug("read_state: session license delete failed for {}", session_id)
```

### 2.5 读侧 — lazy hydration（核心）

```python
_HYDRATED_SESSIONS: set[str] = set()

def licensed(session_id: str, path: Path) -> FileLicense | None:
    _ensure_hydrated(session_id)
    key = _key(session_id, path)
    with _LOCK:
        entry = _LICENSES.get(key)
        if entry is not None:
            _LICENSES.move_to_end(key)
    return entry

def _ensure_hydrated(session_id: str) -> None:
    """Lazy-load a session's persisted licenses into _LICENSES (once per process)."""
    if session_id in _HYDRATED_SESSIONS:
        return
    _HYDRATED_SESSIONS.add(session_id)
    try:
        with _db() as conn:
            rows = conn.execute(
                "SELECT path, revision, encoding, source FROM read_licenses WHERE session_id=?",
                (session_id,),
            ).fetchall()
        with _LOCK:
            for row in rows:
                key = (session_id, row["path"])
                # 不覆盖已存在的内存条目：note_read 可能在 hydrate 的 SELECT
                # 和 fill 之间写入更新的 revision，hydrate 不应回退它。
                if key not in _LICENSES:
                    _LICENSES[key] = FileLicense(
                        revision=row["revision"],
                        encoding=row["encoding"],
                        source=row["source"],
                    )
    except Exception:
        logger.debug("read_state: license hydrate failed for {}", session_id)
```

**关键竞态防护**：`if key not in _LICENSES` 防止 hydrate 的 SELECT 结果（可能是旧的）覆盖 `note_read` 刚写入的更新条目。`_ensure_hydrated` 在 `licensed()` 入口调用——write 操作（`note_read` 等）不需要调 hydrate，因为它们自己写内存 + SQLite，hydrate 后续加载时会读到同样的 SQLite 状态。

### 2.6 新增 `purge_read_licenses` — 会话清理链接入

```python
def purge_read_licenses(session_id: str) -> int:
    """Delete all persisted read licenses for one session (best-effort).

    Called from ``purge_session_data`` alongside ``EvidenceLedger.purge_session``.
    Returns the number of deleted rows, or 0 on failure.
    """
    try:
        with _db() as conn:
            cursor = conn.execute(
                "DELETE FROM read_licenses WHERE session_id=?", (session_id,)
            )
            conn.commit()
            return cursor.rowcount
        # 内存侧也清（forget_session 会被 purge_session_data 调用，但双重保险）
    except Exception:
        logger.debug("read_state: purge_read_licenses failed for {}", session_id)
        return 0
```

`__all__` 追加 `"purge_read_licenses"`。

**接入 `purge_session_data`**（`server/service/session_cleanup_service.py`），在 step (7) evidence ledger 之后追加 step (7.5)：

```python
    # (7.5) Read licenses — persisted file-read state for this session.
    try:
        from agent.tools.pub_base.read_state import purge_read_licenses

        removed_licenses = await asyncio.to_thread(purge_read_licenses, session_id)
        if removed_licenses:
            logger.debug(f"Deleted {removed_licenses} read license(s) for session_id={session_id}")
    except Exception as e:
        logger.warning(f"Failed to purge read licenses for session_id={session_id}: {e}")
```

**同时清内存**：在 step (3.7) 的 module-level 清理块里追加 `forget_session(session_id)`：

```python
    try:
        from agent.tools.pub_base.read_state import forget_session
        forget_session(session_id)
    except Exception:
        logger.warning(f"Failed to clear read licenses for session_id={session_id}: {e}")
```

**为什么不把内存清理放在 step (7.5)**：step (3.7) 是"module-level per-session dicts"的清理位置，与 guardrail locks / shadow-git state 同类；step (7.5) 是 SQLite 行清理，与 evidence ledger 同类。分开符合现有清理链的分层。

### 2.7 Boot orphan sweep — 防止废弃会话无限积累

废弃会话（用户开了不用、不删）的 `read_licenses` 行不会被 `purge_session_data` 清理。加一个 boot-time 按 `updated_at` 截断的 sweep，和 `server/__main__.py:310-345` 现有的 boot 清理链（`clean_checkpoints_at_boot` / `reconcile_at_boot` / `auto_adjourn_at_boot`）同模式、同 fail-open 语义。

```python
#: 读 license 的保留天数。超过该天数未更新的行视为废弃会话残留，boot 时删除。
_LICENSE_TTL_DAYS = 30

def purge_stale_read_licenses(ttl_days: int = _LICENSE_TTL_DAYS) -> int:
    """Boot sweep: delete read_licenses not touched in ``ttl_days`` days.

    A license older than the TTL is stale by definition — the file's
    mtime:size token is long expired (the file almost certainly changed),
    so keeping it serves no CAS purpose. Fail-open: a locked DB never
    blocks startup. Returns the number of deleted rows.
    """
    cutoff_ms = int((time.time() - ttl_days * 86400) * 1000)
    try:
        with _db() as conn:
            cursor = conn.execute(
                "DELETE FROM read_licenses WHERE updated_at < ?", (cutoff_ms,)
            )
            conn.commit()
            return cursor.rowcount
    except Exception:
        logger.debug("read_state: stale license purge failed")
        return 0
```

`__all__` 追加 `"purge_stale_read_licenses"`。

**接入 boot**（`server/__main__.py`，在 `auto_adjourn_at_boot` 之后、`run_restart_recovery` 之前）：

```python
    # Read-license orphan sweep: delete persisted read licenses not touched in
    # 30 days. A stale license's mtime:size token is expired anyway, so the
    # rows serve no CAS purpose. Fail-open like the other boot sweeps.
    from agent.tools.pub_base.read_state import purge_stale_read_licenses

    try:
        removed = purge_stale_read_licenses()
        if removed:
            logger.info("purged {} stale read license(s) at boot", removed)
    except Exception:
        logger.exception("read-license orphan sweep failed; starting anyway")
```

**为什么按时间而不是按 session 存活性截断**：checkpoint DB 和 `registry.db` 是不同的 SQLite 文件，不能跨库 JOIN 查"哪些 session_id 还有 checkpoint"。`updated_at` 在表里，一条 SQL 搞定。30 天没活动的会话，其 license 的 `mtime:size` token 早已失效（文件几乎肯定被改过），删掉不影响 CAS 正确性——重启后 hydrate 读到空 → `UnreadFileError` → re-read（安全的 fail-open）。

**TTL 可配置**：`_LICENSE_TTL_DAYS = 30` 是模块级常量，需要时可通过 env / `sherry.jsonc` 提升为配置项。MVP 用硬编码常量。

### 2.8 与现有机制的交互

| 机制 | 交互 |
|---|---|
| read_file 的 stub 逻辑 | `licensed()` hydrate 后返回正确 license → stub 逻辑不变 ✅ |
| write_file/patch_file 的 CAS | `licensed()` hydrate 后返回 license → CAS 生效 → 重启后 `StaleWriteError` 仍能捕获外部修改 ✅ |
| `forget_license`（summarization 压缩，`compression.py:114`） | 内存 + SQLite 双删 → 压缩后的 license 不在表里 → 重启后不恢复 ✅ |
| `forget_session`（**原来无调用方**，本计划在 step (3.7) 接入） | 内存 + SQLite 双删 + `_HYDRATED_SESSIONS` 清理 ✅ |
| `purge_session_data`（会话删除） | step (3.7) 清内存 + step (7.5) 清 SQLite 行 ✅ |
| boot orphan sweep（废弃会话残留） | boot 时按 `updated_at` 删 30 天未更新的行 ✅（§2.7） |
| `delete_thread_history`（checkpoint 清理） | **不改**——它连 checkpoint DB，不是 `registry.db`；read_licenses 清理走 step (7.5) ✅ |
| `EvidenceLedger`（同库不同表） | 两个表独立、各自管 schema、共享 WAL；`_initialized_paths` 各自跟踪 ✅ |
| checkpoint resume（消息重放） | 重放不调 `note_read` → `_LICENSES` 仍空 → `licensed()` 首次调用时 hydrate from SQLite ✅ |
| 跨进程（fleet 多 cell） | 每个 cell 有自己的 `APP_HOME` → 自己的 `registry.db`；WAL 支持同进程多连接 + 跨进程并发读 ✅ |

### 2.9 边界情况

| 场景 | 行为 |
|---|---|
| `registry.db` 不存在 | `_db()` 的 `sqlite3.connect` 自动创建 → `executescript(_LICENSE_SCHEMA)` 建表 → 空表 hydrate → 空许可证 → fail-open |
| 表不存在（旧 `registry.db` 升级） | once-per-path schema init 建表 → 同上 |
| SQLite 写失败（磁盘满 / 锁超时） | `_persist_upsert` 异常捕获 → 内存 `_LICENSES` 仍正确 → 重启后丢 → `UnreadFileError` 兜底 |
| 并发写（多线程同一会话） | `_LOCK` 序列化内存写；SQLite `busy_timeout=5000` 序列化 DB 写 ✅ |
| hydrate 与 note 竞态 | `if key not in _LICENSES` 防止 hydrate 覆盖更新条目 ✅（§2.5） |
| 旧会话无持久化数据（升级前） | hydrate 发现表空 → 空许可证 → agent re-read → `note_read` 创建行 → 自愈 ✅ |
| 废弃会话残留 | boot orphan sweep 删 30 天未更新的行（§2.7）；一个被遗忘的会话最多积累 30 天的行，之后自动清理 ✅ |
| 测试隔离 | `forget_all()` 清 `_LICENSES` + `_HYDRATED_SESSIONS`；测试 monkeypatch `_LICENSE_DB_PATH` 重定向到 `tmp_path` ✅ |

---

## 3. 实施步骤

| # | 内容 | 文件 | 改动量 | 验证 |
|---|---|---|---|---|
| 1 | import 补全 + `_LICENSE_SCHEMA` / `_LICENSE_DB_PATH` / `_init_lock` / `_initialized_paths` / `_db()` | `agent/tools/pub_base/read_state.py` | +35 行 | 编译 |
| 2 | `_persist_upsert` / `_persist_delete` / `_persist_delete_session` | `read_state.py` | +25 行 | 步骤 6 单测 |
| 3 | `_store` 追加 persist 调用；`note_edit` 条件 persist | `read_state.py` | +12 行 | 步骤 6 单测 |
| 4 | `forget_license` / `forget_session` / `forget_all` 追加 persist + `_HYDRATED_SESSIONS` 清理 | `read_state.py` | +6 行 | 步骤 6 单测 |
| 5 | `_HYDRATED_SESSIONS` + `_ensure_hydrated` + `licensed()` 调 hydrate + `purge_read_licenses` + `purge_stale_read_licenses` + `_LICENSE_TTL_DAYS` + `__all__` 追加 | `read_state.py` | +40 行 | 步骤 6 单测 |
| 6 | 单元测试 | `tests/agent/tools/pub_base/test_read_state.py`（新建或已有追加） | +140 行 | `uv run pytest tests/agent/tools/pub_base/test_read_state.py -q` |
| 7 | `purge_session_data` step (3.7) 追加 `forget_session` + step (7.5) 追加 `purge_read_licenses` | `server/service/session_cleanup_service.py` | +12 行 | 步骤 9 集成测 |
| 8 | boot orphan sweep 接入（`auto_adjourn_at_boot` 之后） | `server/__main__.py` | +8 行 | 步骤 9 集成测 |
| 9 | 集成测试 | `tests/server/service/test_session_cleanup_service.py` + boot sweep 用例 | +40 行 | `uv run pytest tests/server/service/test_session_cleanup_service.py -q` |
| 10 | 回归门 | — | — | `uv run pytest tests/agent/tools/pub_base/ tests/agent/tools/test_read_file.py tests/server/service/test_session_cleanup_service.py -q` |

**不改**：`read_file.py` / `write_file.py` / `patch_file.py`（CAS 逻辑不动）、`atomic_write.py`（revision token 不动）、`delete_thread_history`（checkpoint DB 不动）、checkpoint 序列化、消息格式、ToolNode、`EvidenceLedger`（同库不同表）、UI、REST。

---

## 4. 验收

### 4.1 测试用例

**`test_read_state.py`**（`monkeypatch.setattr(read_state, "_LICENSE_DB_PATH", str(tmp_path / "test.db"))` 重定向，照 `test_evidence_ledger.py:19-21` 模式）：

1. `note_read("s1", path, rev)` → `read_licenses` 表一行 `{session_id="s1", path, revision=rev, source="read"}`
2. `note_read` 两次同一路径不同 revision → 表里一行（upsert），revision 是最新的
3. `note_overwrite` → 表行 `source="overwrite"`
4. `note_edit("s1", path, new_rev)` —— **当 license 存在** → 表行 revision 更新；**当 license 不存在** → 表无行（不发明 license）
5. `forget_license("s1", path)` → 表该行删除 + 内存清
6. `forget_session("s1")` → 表该会话全部行删除 + 内存清 + `_HYDRATED_SESSIONS.discard("s1")`
7. 模拟重启：`forget_all()` → `licensed("s1", path)` → `_ensure_hydrated` 从 SQLite 恢复 → 返回正确 license（revision / encoding / source 逐字段一致）
8. hydrate 不覆盖：先 `note_read("s1", path, rev_new)` → 再 `_ensure_hydrated("s1")`（模拟 hydrate 晚到）→ `licensed("s1", path).revision == rev_new`（不被 hydrate 的旧 SQLite 值覆盖）
9. 表不存在 → `_db()` 自动建表 → `licensed()` 返回 None
10. SQLite 写失败（mock `_db` 抛异常）→ `note_read` 内存仍正确、不抛
11. `purge_read_licenses("s1")` → 表该会话行全删，返回删除数
12. `purge_stale_read_licenses(ttl_days=30)` → 只删 `updated_at` 早于 30 天前的行；近期行保留；返回删除数
13. `forget_all()` → `_LICENSES` 清空 + `_HYDRATED_SESSIONS` 清空

**`test_session_cleanup_service.py`**（加 1 用例）：

14. `purge_session_data("s1")` → `read_licenses` 表里 `session_id="s1"` 的行全部删除 + `_LICENSES` 里该会话的内存条目也清

**`test_read_file.py`**（加 2 用例）：

15. 重启后 CAS：`note_read` → `forget_all()`（模拟重启）→ 文件未改 → `licensed()` hydrate → license.revision == 当前 `file_revision` → write_file CAS 通过
16. 重启后 stale：`note_read` → `forget_all()` → 外部修改文件 → `licensed()` hydrate → license.revision != 当前 `file_revision` → write_file `StaleWriteError`

### 4.2 手测清单

- agent read_file `a.py` → 杀 Sherry 进程 → 重启 → 不动 `a.py` → agent write_file `a.py` → 直接写成功（CAS 通过，无 `UnreadFileError`）
- agent read_file `a.py` → 杀进程 → 重启 → 在 IDE 里改 `a.py` → agent write_file `a.py` → `StaleWriteError`（"File changed on disk since it was read"）
- agent read_file `a.py` → 杀进程 → 重启 → agent read_file `a.py` → 返回 stub（"file unchanged"）而非全文
- 删除会话 → `registry.db` 的 `read_licenses` 表里该会话的行全部删除 + `_LICENSES` 内存也清

---

## 5. 风险与缓解

| 风险 | 缓解 |
|---|---|
| SQLite 读写拖慢工具调用 | 单行 upsert / select by PK < 0.1ms（`WITHOUT ROWID` composite PK 即索引）；只在 note/forget 时写、首次 licensed 时读一次（lazy + `_HYDRATED_SESSIONS` 去重） |
| `registry.db` 与 `EvidenceLedger` 共享 WAL 争用 | 两表各自 once-per-path schema init；`busy_timeout=5000` 处理偶发锁；`EvidenceLedger` 在同库已稳定运行 |
| SQLite 写失败 | `_persist_*` 全部 fail-open（异常 + debug 日志）→ 内存 `_LICENSES` 仍正确 → 重启后丢 → `UnreadFileError` 兜底 |
| hydrate 与 note 竞态 | `if key not in _LICENSES` 防止覆盖（§2.5）✅ |
| `forget_session` 原来无调用方 | 本计划在 `purge_session_data` step (3.7) 接入 → 会话删除时内存 + SQLite 双清 ✅ |
| 废弃会话无限积累 | boot orphan sweep 按 `updated_at` 删 30 天未更新的行（§2.7）✅ |
| fleet cell 隔离 | 每个 cell 有自己的 `APP_HOME` → 自己的 `registry.db` ✅ |
| 测试隔离 | `monkeypatch.setattr(read_state, "_LICENSE_DB_PATH", str(tmp_path / "test.db"))` + `forget_all()` ✅ |

### Kill criteria

- 若实测 SQLite upsert 在 HDD / network mount 上拖慢工具调用 > 50ms，降级方案：批量写（note 时只改内存 + 标 dirty，轮次结束时一次性 flush）——代价是进程崩溃时丢最后一轮
- 若 `registry.db` 的 WAL 争用与 `EvidenceLedger` 冲突，降级方案：独立 DB 文件 `SRC_DIR/data/read_licenses.db`——代价是多一个连接
