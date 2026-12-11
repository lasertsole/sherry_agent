# 计划：Fork 验证沙箱——git worktree 隔离 + 强制沙箱 + 文件保护

- 建档日期：2026-12-11（已参考 ZCode `packages/services/src/git/managed-worktree/` 的实现细节）
- 状态：**待执行**（前置：`计划_fork基础设施统一` 落地）
- 目标：Gate C Phase 2 和 VERIFY todo 的轻 fork 验证 agent 在隔离的 git worktree 里运行——保留原 agent 的代码不动，fork 写的测试代码不遗留，跑测试强制开沙箱，禁止改已有文件和目录外写。

---

## 0. 问题

| 问题 | 说明 |
|---|---|
| fork 写测试文件污染原项目 | fork agent 在原项目目录里写 `test_verify_*.py`，验证完后这些文件留在项目里 |
| fork 改已有文件 | fork agent 可能 `patch_file` 修改原 agent 写的源文件来"让测试通过" |
| fork 跑测试不安全 | fork agent 可能跑 `pytest`、`python -c` 等有副作用的命令，sandbox 应该强制开但 agent 可以自己关 |
| 目录外写 | fork agent 可能写到项目目录外面 |
| worktree 缺依赖 | `.venv` / `node_modules` 被 shadow git 的 deny_patterns 排除，worktree 里没有，测试 import 失败 |

## 1. 方案：git worktree 隔离

### 1.1 为什么 git worktree 可行

Shadow git 是一个全局 **bare git 仓库**（`APP_HOME/checkpoints/store`），每个项目有独立 ref（`refs/sherry/<hash>`）和独立 index（`indexes/<hash>`）。`git worktree add` 直接从 bare store 创建工作树：

```bash
# 从 shadow git 的 bare store 创建 worktree
GIT_DIR=<store> git worktree add --detach <temp_dir> refs/sherry/<hash>
```

worktree 有自己的 index（`<store>/worktrees/<name>/index`），不与项目的 `indexes/<hash>` 冲突。用户自己的 `.git` 不受影响（ADR-0002 保证）。

> **ZCode 对照**：ZCode 的 `gitWorktreeRepo` 明确拒绝 bare repo（`git rev-parse --show-toplevel` 失败即拒），因为它要从用户仓库 fork 出新任务。我们的场景相反——worktree 就是给 shadow git 的 bare store 用的，`--detach <ref>` 完全支持。其余运维细节（超时、回滚、prune、孤儿判定）全部借鉴 ZCode。

### 1.1.1 为什么用 worktree 而不是临时分支

前提：**Git 分支只是引用（ref），本身不提供工作目录**。要跑测试就必须有独立的工作目录，所以"临时分支（用完销毁）"实际有三种理解：

| 方案 | 实际形态 | 评价 |
|---|---|---|
| A. worktree（detached，无分支） | `git worktree add --detach <dir> <ref>` | ✅ 采用 |
| B. worktree + 临时分支 | `git worktree add -b sherry-fork-<uuid> <dir> <ref>` | 多一条清理路径，无收益 |
| C. 原目录 checkout 临时分支 | `git checkout -b tmp` → fork 在原目录工作 → 切回 + 删分支 | ❌ 危险，并发冲突 |

**A vs B**：
- fork 不提交任何东西——测试文件是丢弃物，验证产物是 verdict 文本，不需要命名 ref 保护 commit（detached 下即便有 commit 也是不可达对象，随 store GC 处理）
- B 的销毁是两步：`worktree remove` + `branch -D`；崩溃恢复也需要两步：`worktree prune` + 扫 `refs/heads/sherry-fork-*`
- A 的销毁一步；崩溃恢复只有 `worktree prune` + 孤儿目录扫描（已规划）
- 并发无差别（都用 uuid 目录名）

**C 被否决**：
- 主 agent 可能同时在项目里工作（fork 跑在 background lane），checkout 会改共享工作区和 HEAD
- fork 写的测试文件是 untracked，checkout 切回不会删它们，需要 `git clean -fd`——会连主 agent 的 untracked 文件一起删
- shadow git 的 `GIT_WORK_TREE` 就是项目目录，checkout 等于直接改写用户项目文件，违反 ADR-0002

**结论**：worktree 提供"独立工作目录 + 共享 object store"这一唯一必要能力；分支不提供目录，只会叠加一层 ref 生命周期管理，所以保持 A（detached worktree，用完销毁）。如果将来需要留存 fork 写的测试文件用于复盘，销毁前把 worktree 内容打包成 artifact 即可（不在本计划范围）。


### 1.2 工作流

```
fork_agent(sandbox=True) 触发
  │
  ├── 1. 快照当前状态
  │     take_snapshot(project_root, "fork-baseline", session_id)
  │     head = shadow_head(session_id, project_root)  → refs/sherry/<hash>
  │
  ├── 2. 创建 worktree（隔离副本）
  │     worktree_dir = <TEMP_DIR>/sherry-fork-<uuid>
  │     git --git-dir=<store> worktree add --detach <worktree_dir> refs/sherry/<hash>
  │     → worktree_dir 里是原 agent 代码的完整副本（源文件，不含 deny_patterns）
  │
  ├── 2.5 链接依赖目录（关键——否则测试 import 失败）
  │     .venv / venv / node_modules / .tox / .nox（存在才链接）
  │     POSIX: os.symlink；Windows: junction（mklink /J，无需管理员）
  │     → worktree 里 `pytest` 能解析依赖，但不复制 GB 级目录
  │
  ├── 3. 写入派生 session 的 project_dir = worktree_dir
  │     fork_session_key = f"{session_id}::fork-verify"
  │     write_project_dir(fork_session_key, worktree_dir)
  │     → 所有工具通过 session_workspace_root(fork_session_key) 看到 worktree_dir
  │
  ├── 4. 运行轻 fork（sandbox 模式）
  │     fork_agent(
  │         mode="light",
  │         session_id=fork_session_key,
  │         system_prompt=<调用方的>,
  │         task=<验证任务>,
  │         sandbox=True,                      # → ForkSandboxGate 生效
  │         max_iterations=10,
  │     )
  │     │
  │     ├── ForkSandboxGate 拦截：
  │     │     terminal → 强制 sandbox=True + PATH 指向源 venv
  │     │     patch_file → 拒绝（不能改已有文件）
  │     │     write_file → 仅 worktree 内新文件
  │     │     read_file → 仅 worktree 内（防 HITL 挂起）
  │     │     其他工具 → 不拦截（code_intel 跟随 session project_dir）
  │     │
  │     ├── fork agent 在 worktree_dir 里：
  │     │     write_file(test_verify_xxx.py) → 新文件，允许
  │     │     terminal("pytest -q") → sandbox 强制开，writable_roots=[worktree_dir]
  │     │     read_file(src/main.py) → 读 worktree_dir 里的副本
  │     │     patch_file(src/main.py) → 拒绝
  │     │
  │     └── 返回 verdict 文本
  │
  ├── 5. 清理（finally，无论成功失败都执行）
  │     先删依赖链接（junction/symlink 不会被 worktree remove 清理干净）
  │     git --git-dir=<store> worktree remove <worktree_dir> --force（5min 超时）
  │     失败 → rm -rf <worktree_dir> + git worktree prune
  │     clear_session_state(fork_session_key)
  │
  └── 6. 原 agent 项目目录——完全未动
```

### 1.3 隔离效果

| 维度 | 原项目目录 | worktree 目录 |
|---|---|---|
| 源代码 | 原 agent 的代码 | 快照副本（相同） |
| 依赖目录 | 原 venv | 链接指向原 venv（只读使用） |
| fork 测试文件 | ❌ 没有 | ✅ 在这里写 |
| fork 改已有文件 | ❌ 不可能 | 被 ForkSandboxGate 拦截 |
| 测试副作用（写文件/DB） | ❌ 不可能 | sandbox 限制在 worktree_dir |
| 清理后 | 不变 | 删除（全部 fork 产物消失） |

## 2. 实现

### 2.1 shadow_git.py 新增 worktree 函数

**文件**：`agent/tools/pub_base/shadow_git.py`

```python
WORKTREE_ADD_TIMEOUT_S = 120.0     # ZCode 用 10min；我们项目小，2min 足够
WORKTREE_REMOVE_TIMEOUT_S = 300.0  # ZCode 用 5min

# 从源项目链接进 worktree 的依赖目录（存在才链接）
_DEP_LINK_NAMES = (".venv", "venv", "node_modules", ".tox", ".nox")


def worktree_add(project_root: Path, session_id: str = "") -> Path | None:
    """Create a git worktree from the current shadow git snapshot.

    Checks out the project's current ref (refs/sherry/<hash>) into a temp
    directory. On any failure: rm -rf the temp dir + `git worktree prune`
    (ZCode's rollback pattern), return None.

    Returns the worktree path, or None if shadow git is unavailable.
    """
    root = _resolve_store_root()
    if root is None or not root.exists():
        return None

    ref = shadow_ref(project_root)          # from pub/git_head.py
    if ref is None:
        return None                          # no snapshot yet

    worktree_dir = Path(tempfile.mkdtemp(prefix=f"sherry-fork-{uuid.uuid4().hex[:8]}-"))

    env = {
        **os.environ,
        "GIT_DIR": str(root),
        # Deliberately NOT setting GIT_WORK_TREE / GIT_INDEX_FILE —
        # the worktree manages its own index.
    }
    result = _run_git(
        ["worktree", "add", "--detach", str(worktree_dir), ref],
        env=env,
        cwd=str(root),
        timeout=WORKTREE_ADD_TIMEOUT_S,
    )
    if result.returncode != 0:
        logger.warning("worktree_add failed: {}", (result.stderr or "")[:200])
        _worktree_rollback(root, worktree_dir)   # rm -rf + prune
        return None

    _link_dependency_dirs(Path(project_root), worktree_dir)
    return worktree_dir


def _worktree_rollback(store_root: Path, worktree_dir: Path) -> None:
    """ZCode rollback: force-remove attempt, rm -rf, then prune registrations."""
    env = {**os.environ, "GIT_DIR": str(store_root)}
    _run_git(["worktree", "remove", "--force", str(worktree_dir)],
             env=env, cwd=str(store_root), timeout=WORKTREE_REMOVE_TIMEOUT_S)
    shutil.rmtree(worktree_dir, ignore_errors=True)
    _run_git(["worktree", "prune"], env=env, cwd=str(store_root), timeout=15)


def _link_dependency_dirs(project_root: Path, worktree_dir: Path) -> None:
    """Link dependency dirs (.venv/node_modules/...) from the source project.

    Shadow git excludes bulk dirs from snapshots, so without this link the
    worktree can't import dependencies. Symlink on POSIX; directory junction
    on Windows (no admin needed). Best-effort: failures are logged, not fatal.
    """
    for name in _DEP_LINK_NAMES:
        src = project_root / name
        dst = worktree_dir / name
        if not src.exists() or dst.exists():
            continue
        try:
            if os.name == "nt":
                import subprocess
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
                    capture_output=True, timeout=15, check=True,
                )
            else:
                os.symlink(src, dst, target_is_directory=True)
        except Exception as exc:
            logger.debug("fork worktree: dependency link {} skipped: {}", name, exc)


def worktree_remove(worktree_dir: Path) -> None:
    """Remove a git worktree and its directory (best-effort, never raises).

    Handles the three cases ZCode distinguishes:
    - normal: `git worktree remove --force`
    - removal-leftover (dir remains after git removed registration): rm -rf
    - store gone: rm -rf only
    """
    root = _resolve_store_root()
    if root is not None and root.exists():
        env = {**os.environ, "GIT_DIR": str(root)}
        _run_git(["worktree", "remove", "--force", str(worktree_dir)],
                 env=env, cwd=str(root), timeout=WORKTREE_REMOVE_TIMEOUT_S)
        # Fallback for leftover directory (Windows file locks)
        for attempt in range(3):
            if not worktree_dir.exists():
                break
            shutil.rmtree(worktree_dir, ignore_errors=True)
            if worktree_dir.exists():
                time.sleep(1.0)

    if worktree_dir.exists():
        shutil.rmtree(worktree_dir, ignore_errors=True)
    logger.debug("fork worktree removed: {}", worktree_dir)


def worktree_prune() -> None:
    """Prune stale worktree registrations in the shared store."""
    root = _resolve_store_root()
    if root is None or not root.exists():
        return
    env = {**os.environ, "GIT_DIR": str(root)}
    _run_git(["worktree", "prune"], env=env, cwd=str(root), timeout=15)


def worktree_orphan_dirs() -> list[Path]:
    """List orphan `sherry-fork-*` dirs in TEMP_DIR (startup recovery).

    An orphan is a `sherry-fork-*` directory that is NOT registered in
    `git worktree list --porcelain`. Deletion must re-verify the path
    (realpath, not a symlink, under TEMP_DIR) — ZCode's orphan guard.
    """
    import re
    temp = Path(tempfile.gettempdir())
    candidates = [d for d in temp.glob("sherry-fork-*") if d.is_dir()]

    registered: set[str] = set()
    root = _resolve_store_root()
    if root is not None and root.exists():
        env = {**os.environ, "GIT_DIR": str(root)}
        result = _run_git(["worktree", "list", "--porcelain"],
                          env=env, cwd=str(root), timeout=15)
        if result.returncode == 0:
            for line in (result.stdout or "").splitlines():
                if line.startswith("worktree "):
                    registered.add(os.path.normcase(os.path.realpath(line[9:].strip())))

    orphans = []
    for d in candidates:
        real = os.path.realpath(d)
        # ZCode orphan guard: still under TEMP_DIR, not a symlink, not registered
        try:
            Path(real).relative_to(os.path.realpath(temp))
        except ValueError:
            continue
        if Path(d).is_symlink():
            continue
        if os.path.normcase(real) in registered:
            continue
        orphans.append(d)
    return orphans
```

**启动恢复**（`server/__main__.py` 或启动序列）：

```python
from agent.tools.pub_base.shadow_git import worktree_prune, worktree_orphan_dirs

worktree_prune()                       # 清 stale 注册
for _orphan in worktree_orphan_dirs(): # 清未注册目录（realpath+symlink 复核后）
    shutil.rmtree(_orphan, ignore_errors=True)
```

### 2.2 ForkSandboxGate 中间件

**文件**：`pub/fork.py`

```python
class ForkSandboxGate(AgentMiddleware):
    """Forces sandbox constraints on a fork agent.

    - terminal: rewrites sandbox=True (agent can't turn it off) and prepends
      the source venv's bin/Scripts to PATH so bare `pytest` resolves.
      If no sandbox backend → error message (fail-closed for terminal).
    - patch_file: blocked entirely.
    - write_file: only NEW files inside the worktree.
    - read_file: only inside the worktree (external paths would raise HITL,
      which hangs in the background lane).
    - Other tools: pass through (code_intel follows the derived session's
      project_dir = worktree).
    """

    def __init__(self, worktree_dir: Path, venv_dir: Path | None = None) -> None:
        super().__init__()
        self._worktree = worktree_dir.resolve()
        self._venv_dir = venv_dir

    def _inside(self, file_path: str) -> bool:
        p = Path(file_path)
        resolved = (self._worktree / p).resolve() if not p.is_absolute() else p.resolve()
        try:
            resolved.relative_to(self._worktree)
            return True
        except ValueError:
            return False

    @override
    async def awrap_tool_call(self, request, handler):
        from langchain_core.messages import ToolMessage
        tool_name = request.tool_call.get("name", "")
        args = dict(request.tool_call.get("args", {}) or {})

        def _err(msg: str) -> ToolMessage:
            return ToolMessage(
                content=msg,
                tool_call_id=request.tool_call.get("id", ""),
                name=tool_name,
                status="error",
            )

        if tool_name == "terminal":
            # Force sandbox on
            if not args.get("sandbox", False):
                args["sandbox"] = True
                request = request.model_copy(update={
                    "tool_call": {**request.tool_call, "args": args}
                })
            # Fail-closed if backend unavailable
            from agent.tools.pub_base.sandbox import get_backend, read_policy
            if get_backend(read_policy()) is None:
                return _err(
                    "Sandbox is required for terminal in verification fork, but no "
                    "sandbox backend is available. Use read_file for read-only "
                    "verification instead."
                )
            return await handler(request)

        if tool_name == "patch_file":
            return _err("patch_file is blocked in verification fork — only new "
                        "test files may be created with write_file.")

        if tool_name in ("write_file", "read_file"):
            fp = str(args.get("file_path") or args.get("path") or "")
            if fp and not self._inside(fp):
                verb = "write" if tool_name == "write_file" else "read"
                return _err(f"{tool_name} is restricted to the worktree directory "
                            f"({self._worktree}); cannot {verb} {fp}.")
            if tool_name == "write_file" and fp:
                target = (self._worktree / fp).resolve() if not Path(fp).is_absolute() else Path(fp).resolve()
                if target.exists():
                    return _err(f"Cannot modify existing file {fp} in verification "
                                "fork — only new test files are allowed.")

        return await handler(request)
```

**PATH 注入说明**：`terminal` 工具的 env 由工具自己构造（`_resolve_sandbox_argv`）。若需要让裸 `pytest` 命中源 venv，两个方案：
1. 依赖 `_link_dependency_dirs` 的 `.venv` 链接——`uv run pytest` / `.venv/bin/pytest` 都能用相对路径解析（worktree/.venv 指向源 venv）。
2. 任务文本里显式给出命令（推荐）：`Run tests with: <source_venv>/bin/python -m pytest -q`（Windows: `Scripts\python.exe`）。

计划采用方案 1（链接）为主。若 fork 用 `uv run`，`uv` 可能尝试在 worktree 重建 venv——任务文本中提示优先用 `.venv/bin/python -m pytest` 形式。

### 2.3 fork_agent() 新增 sandbox 参数

**文件**：`pub/fork.py`

```python
async def fork_agent(
    *,
    mode: ForkMode = "light",
    session_id: str,
    system_prompt: str,
    task: str,
    model: BaseChatModel,
    tools: Sequence[BaseTool] | None = None,
    allowed_tool_names: set[str] | None = None,
    max_iterations: int = 15,
    lane: Literal["background_review", "subagent", "main"] = "background_review",
    messages: list[BaseMessage] | None = None,
    # heavy-only params
    fork_turn_num: int | None = None,
    child_session_id: str = "",
    register_cleanup: bool = True,
    # sandbox params (NEW)
    sandbox: bool = False,
) -> ForkResult:
```

`sandbox=True` 的额外逻辑（agent 构建之前，try/finally 包裹）：

```python
    worktree_dir: Path | None = None
    fork_session_key = session_id
    sandbox_gate: ForkSandboxGate | None = None

    if sandbox:
        from agent.tools.pub_base.shadow_git import take_snapshot, worktree_add
        from agent.tools.pub_base.path_utils import session_workspace_root
        from runtime.session.project_dir import write_project_dir

        project_root = session_workspace_root(session_id)
        if project_root is None:
            logger.warning("fork sandbox: no project_root, running unsandboxed")
            sandbox = False
        else:
            take_snapshot(Path(project_root), "fork-baseline", session_id=session_id)
            worktree_dir = worktree_add(Path(project_root), session_id=session_id)
            if worktree_dir is None:
                logger.warning("fork sandbox: worktree creation failed, running unsandboxed")
                sandbox = False
            else:
                fork_session_key = f"{session_id}::fork-verify"
                write_project_dir(fork_session_key, str(worktree_dir))
                venv = Path(project_root) / ".venv"
                sandbox_gate = ForkSandboxGate(
                    worktree_dir, venv_dir=venv if venv.is_dir() else None,
                )
                logger.info("fork sandbox: worktree at {}", worktree_dir)

    middleware = [ForkToolGate(allowed_tool_names)]
    if sandbox_gate is not None:
        middleware.append(sandbox_gate)
    middleware.extend([ToolCallNormalize(), ToolGuardrails(), IterationBudget(max_iterations)])

    run_session_id = fork_session_key if sandbox else session_id
    try:
        agent = create_agent(...)
        result_text = await _run_in_lane(agent, run_session_id, input_messages, lane)
    finally:
        if worktree_dir is not None:
            from agent.tools.pub_base.shadow_git import worktree_remove
            from runtime.session.project_dir import clear_session_state
            worktree_remove(worktree_dir)          # 内部 rm -rf 兜底，不抛
            try:
                clear_session_state(fork_session_key)
            except Exception:
                logger.debug("fork sandbox: state cleanup skipped")
```

### 2.4 ForkResult 扩展

```python
@dataclass
class ForkResult:
    session_id: str
    result_text: str
    fork_mode: ForkMode
    sandboxed: bool = False      # NEW: whether worktree sandbox was active
```

## 3. 调用方改动

### 3.1 Gate C Phase 2

```python
result = await fork_agent(
    mode="light",
    session_id=creator_session_key,
    system_prompt=system_prompt,
    task=task,
    model=build_taskflow_llm(),
    max_iterations=10,
    lane="background_review",
    sandbox=True,                # ← NEW
)
```

### 3.2 VERIFY todo

```python
result = await fork_agent(
    mode="light",
    session_id=session_id,
    system_prompt=system_prompt,
    task=task,
    model=build_taskflow_llm(),
    max_iterations=30,
    lane="background_review",
    sandbox=True,                # ← NEW
)
```

## 4. 安全保证矩阵

| 威胁 | 防护层 | 机制 |
|---|---|---|
| fork 写测试文件到原项目 | worktree 隔离 | fork 在 worktree_dir 工作，原项目目录不可见 |
| fork 改已有源文件 | ForkSandboxGate | `patch_file` 拒绝；`write_file` 对已存在文件拒绝 |
| fork 写到 worktree 外 | ForkSandboxGate | `write_file` 路径必须 `relative_to(worktree_dir)` |
| fork 读 worktree 外（HITL 挂起） | ForkSandboxGate | `read_file` 同样限制在 worktree 内，直接返回错误 |
| fork 跑测试有副作用 | 强制 sandbox | terminal 的 `sandbox` 参数被重写为 `True`，不可关闭 |
| sandbox backend 不可用 | fail-closed（terminal 层） | terminal 返回错误，fork 改用 read_file 验证 |
| fork 写的测试文件遗留 | worktree 清理 | `worktree remove --force`；失败 `rm -rf` + prune |
| fork 崩溃导致 worktree 泄漏 | finally 清理 + 启动恢复 | finally 强制清理；启动时 prune + 孤儿目录删除 |
| 孤儿目录误删 | 路径复核 | realpath 在 TEMP_DIR 内、非 symlink、未注册才删（ZCode 同款） |
| 测试 import 不到依赖 | 依赖链接 | `.venv`/`node_modules` symlink（Windows junction） |

## 5. fail-open 层次

| 层 | 行为 | 理由 |
|---|---|---|
| Phase 1 确定性检查 | **不 fail-open** | 安全门，hard_failures 直接拒绝 |
| worktree 创建失败 | fail-open（降级无 sandbox） | shadow git 不可用不能阻塞验证 |
| sandbox backend 不可用 | terminal fail-closed，fork 整体 fail-open | 不跑不安全测试；fork 可改用 read-only 验证 |
| fork 预算耗尽 | fail-open | Phase 1 是安全网 |
| fork 异常 | fail-open | Phase 1 是安全网 |
| worktree 清理失败 | 警告日志 + 启动恢复 | 不阻塞验证结果 |

## 6. 启动恢复与残留清理

```python
# server 启动序列
from agent.tools.pub_base.shadow_git import worktree_prune, worktree_orphan_dirs

worktree_prune()                        # 清 stale 注册（.git 已删的）
for d in worktree_orphan_dirs():        # 清未注册目录（realpath+symlink 复核）
    shutil.rmtree(d, ignore_errors=True)
```

与 ZCode 的差异：ZCode **不做自动 GC**（worktree 是用户资源，只能从设置页删）；我们的 worktree 是**一次性验证资源**，所以 finally 自动清理 + 启动恢复是必须的。

## 7. Windows 兼容性

| 问题 | 处理 |
|---|---|
| `git worktree add` | ✅ Git for Windows 支持 |
| 目录链接 | junction（`mklink /J`）无需管理员；symlink 需要开发者模式——优先 junction |
| worktree remove 文件锁 | `--force` + `rm -rf` 重试 3 次（间隔 1s），ZCode 的 `removal-leftover` 分类同款 |
| 路径大小写 | `os.path.normcase` 比较注册路径 |
| TEMP_DIR | `tempfile.mkdtemp` 跨平台 |

## 8. 改动文件

| 文件 | 动作 |
|---|---|
| `agent/tools/pub_base/shadow_git.py` | 新增 `worktree_add/remove/prune/orphan_dirs` + `_link_dependency_dirs` + `_worktree_rollback` |
| `pub/fork.py` | 新增 `ForkSandboxGate`；`fork_agent()` 新增 `sandbox` 参数 + worktree 生命周期（try/finally） |
| `agent/tools/taskflow/tools/taskflow_finish.py` | Gate C Phase 2 加 `sandbox=True` |
| `agent/tools/todolist/verify_gate.py` | VERIFY todo 加 `sandbox=True` |
| `server/__main__.py`（启动序列） | `worktree_prune()` + 孤儿目录清理 |

## 9. 验证

```bash
# 函数可 import
python -c "
from agent.tools.pub_base.shadow_git import worktree_add, worktree_remove, worktree_prune, worktree_orphan_dirs
from pub.fork import ForkSandboxGate, fork_agent
import inspect
assert 'sandbox' in inspect.signature(fork_agent).parameters
print('all importable, sandbox param present')
"

# 调用方传 sandbox=True
grep -n "sandbox=True" agent/tools/taskflow/tools/taskflow_finish.py agent/tools/todolist/verify_gate.py

# 启动恢复
grep -n "worktree_prune\|worktree_orphan_dirs" server/__main__.py

# 手动场景验证
# 1. 项目有 .venv → take_snapshot → worktree_add → worktree 里 .venv 是 junction/symlink，pytest 可跑
# 2. worktree 里 write_file(新测试文件) → 成功
# 3. worktree 里 write_file(已有文件) → 被拦截
# 4. worktree 里 patch_file → 被拦截
# 5. terminal(sandbox=False) → 被重写为 sandbox=True
# 6. read_file(../外部路径) → 被拦截（不触发 HITL）
# 7. worktree_remove → temp 目录消失，原项目目录无变化
# 8. 模拟崩溃（kill 进程）→ 重启 → worktree_prune + orphan 清理掉残留
```

## 10. 风险

| 风险 | 缓解 |
|---|---|
| worktree 创建慢（大项目） | linked tree 共享 objects，接近 `git checkout` 速度；2min 超时 |
| shadow git 没有 snapshot | `worktree_add` 返回 None → 降级无 sandbox（fail-open） |
| 依赖链接失败（权限） | best-effort，日志记录；任务文本给出显式 venv 路径后备 |
| `uv run` 在 worktree 重建 venv | 任务文本提示用 `.venv/bin/python -m pytest`；`.venv` 链接存在时 uv 会复用 |
| Windows 文件锁 | `--force` + `rm -rf` 重试 3 次 + 启动恢复 |
| worktree 泄漏 | finally + 启动 prune + 孤儿目录复核删除 |
| 派生 session key 的 state_register 残留 | finally `clear_session_state(fork_session_key)` |
| git worktree 与 shadow git index 冲突 | worktree 独立 index，不共用 `indexes/<hash>` |
| fork 测试依赖 secrets（被 deny_patterns 排除） | 验证场景不需要 secrets；缺 secret 的测试失败属于合理结果 |
