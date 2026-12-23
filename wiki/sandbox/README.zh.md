# 🛡️ 工具沙箱：terminal、python_repl 与 PTC

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> Agent 如何约束模型发起的代码执行：每次子进程创建前无条件做环境变量清洗，可用时套上操作系统原生沙箱，主动绕过沙箱则需要人工审批。

三个工具让模型能在你的机器上执行代码：`terminal`（shell 命令）、`python_repl`（子进程中的 Python），以及 PTC 的 `execute_code`（子进程中一段更长的 Python 脚本，可经 RPC 桥调用真实工具）。一条幻觉或被注入的命令可能从环境变量里读走 API 密钥、把文件写到项目之外、或者触碰其他进程。沙箱层对这三类风险都有约束。

事实来源：`agent/tools/pub_base/env_scrub.py`、`agent/tools/pub_base/sandbox.py`、`agent/tools/pub_base/sandbox_bwrap.py`、`agent/tools/pub_base/sandbox_seatbelt.py`、`agent/tools/pub_base/sandbox_win.py`、`agent/tools/pub_base/shell_resolver.py`、`agent/tools/pub_base/path_utils.py`、`agent/tools/file_tools/`、`agent/tools/terminal/`（core.py 门面 + `_internal/`）、`agent/tools/python_repl.py`、`agent/tools/ptc/runner.py`、`agent/middlewares/humanInTheLoop/`、`agent/middlewares/path_guard/`、`agent/security/command_interception/`。

## 目录

- [概览与威胁模型](#-概览与威胁模型)
- [隔离能力与优先级](isolation/README.zh.md)
- [landlock 兜底](#landlock-兜底linux无-bwrap)
  - [🧱 隔离能力](isolation/README.zh.md#-隔离能力)
  - [📊 优先级矩阵](isolation/README.zh.md#-优先级矩阵)
- [实现与架构](#%EF%B8%8F-实现与架构)
- [配置与使用](#%EF%B8%8F-配置与使用)
- [命令拦截引擎](#command-interception-engine)
- [测试](#-测试)
- [诚实声明与局限](#%EF%B8%8F-诚实声明与局限)

## 🎯 概览与威胁模型

| 风险面 | 没有沙箱时 | 防线 |
| :----- | :--------- | :--- |
| **环境变量中的密钥** | 子进程继承全部变量，包括 `*_API_KEY` | L1 环境变量清洗 |
| **文件系统写入** | 子进程可以写到 agent 用户能写的任何地方 | L2 操作系统沙箱：Windows 用 AppContainer，Linux / macOS 用 bwrap / Seatbelt |
| **文件系统读取** | 子进程可以读 `~/.ssh`、`.env`、各类凭据库 | L2 读遮蔽（敏感路径掩蔽，Linux / macOS；Windows 由 AppContainer 的包身份隔离）+ terminal 敏感文件正则 |
| **文件工具路径参数** | 工具调用让 `read_file` 读取穿越路径或硬拒绝路径 | §5 外部路径门禁 + §6 三道结构门 + §7 `PathGuard`（外部路径仍走 HITL） |
| **Shell 命令参数** | `terminal(commands=…)` / `python_repl(query=…)` 里点名凭据文件 —— 这些不是路径参数，路径门禁看不到 | §7 `PathGuard` 的命令筛查（硬拒绝名单 + sherry 自身允许列表，并跟踪字面 `cd`；其余外部路径交给 OS 沙箱） |
| **进程 / 会话作用域** | 子进程共享命名空间，且可能在父进程结束后存活 | L2 `--unshare-all`、`--die-with-parent`；Windows 用 Job Object（`ActiveProcessLimit`、`JobMemoryLimit`、`KILL_ON_JOB_CLOSE`） |
| **主动绕过** | 服务端调用方请求 `sandbox=False` | 人工审批门（HITL）——处于 `full_access` 的会话跳过它；LLM schema 不再暴露该开关 |
| **类自省逃逸** | `().__class__.__base__.__subclasses__()` 不经 `open`/`__import__` 就触达 `os`/`subprocess` | AST 守卫（`pub_base/safe_exec.py`）在子进程启动前拒绝 dunder 属性访问——包括通过**字面量 `str.format`/`format_map` 字段**到达 dunder（`"{0.__class__}".format(x)`）；非字面量模板仍允许，因为格式化只会返回字符串 |
| **程序化工具调用（PTC）** | 生成的 `execute_code` 子脚本调用真实工具，可能直接触达文件系统 | L1 环境变量清洗 + L2 操作系统沙箱包装（与 `terminal` / `python_repl` 同一后端）+ 受限内建（无 `getattr`/`type`/`dir`/`vars`）+ 导入白名单 + 同一 AST 守卫 |

两层防线、一道门，外加文件工具独立的一套路径防御栈：

- **L1. 环境变量清洗**（`scrub_env`）：无条件、在每个子进程创建点执行，即使人工批准了 `sandbox=False` 也不例外。它除了按名称剔除密钥变量，还会以高于自身白名单的优先级**阻止启动钩子变量**（`PYTHONPATH`、`BASH_ENV`、`ENV`、`NODE_OPTIONS` 等），使子进程永远不会加载由父环境设置者指定的脚本或模块；加载器变量（`LD_PRELOAD`、`LD_LIBRARY_PATH` 等）仅在 `SHERRY_STRICT_ENV_HIJACK=1` 下阻止——容器运行时会真的设置它们，剔除后所有子进程都起不来。
- **L2. 操作系统原生沙箱**：Linux 用 bubblewrap，macOS 用 Seatbelt，Windows 用 **AppContainer**（每用户包 SID，只能访问被授权的可写根）+ **受限令牌**（移除全部特权）+ **Job Object**（进程/内存上限、kill-on-close）——写入围堵、读取隔离与可选的断网（见[§2](isolation/README.zh.md#2-操作系统原生沙箱后端l2)）。
- **人工审批门**：服务端 `sandbox=False` 的绕过只可能发生在主会话，且必须经过 HITL 中断审批。模型无法主动请求：`terminal` 与 `python_repl` 的调用 schema 已不含 `sandbox` 字段（2026-11-09 审计 H2），策略由服务端掌握。 用户把会话切到**完全访问**后，由它派生的子代理会继承这个选择（spawn 时打上 `sandbox_operator` 标记），因此在没有 OS 沙箱后端的机器上，子代理也能走 AUTO 降级——该会话的审批门本来就是用户主动关掉的。
- **PTC（`execute_code`）**：仅 executor 可用且不暴露 `sandbox` 开关，因此始终请求沙箱——子进程 argv 由同一套 L2 后端包装。`SANDBOX_POLICY=required` 与 `auto` 在后端不可用时都会拒绝该次运行——PTC 没有 HITL 路径，因此绝不降级（只有显式 `off` 才无沙箱运行；见[隔离 §2](isolation/README.zh.md#2-操作系统原生沙箱后端l2)）。
- **文件工具路径门禁**（[隔离 §5–§7](isolation/README.zh.md#5-外部文件路径门禁文件工具)）：`resolve_project_path()` 的三道结构门与 `O_NOFOLLOW` I/O、虚拟路径回显、搜索 containment、六层外部路径审批流，以及 `PathGuard` 中间件筛选。

## ⚙️ 实现与架构

### 策略：`SandboxPolicy`

从 `SANDBOX_POLICY` 环境变量解析出的三个状态：

| 取值 | 含义 |
| :--- | :--- |
| `required`（推荐部署值；随包 `.env` 是 `auto`） | 后端不可用 ⇒ 拒绝命令，绝不无沙箱运行 |
| `auto` | 后端不可用 ⇒ 主会话的交互调用先走沙箱绕过 HITL 审批卡（headless 回合自动拒绝；confirm-all 的卡片会附带说明）。子代理/后台调用与 PTC 直接拒绝（无 HITL 路径）；只有显式 `off` 才无沙箱运行 |
| `off` | 完全关闭沙箱 |

`read_policy()` 在环境变量未设置时仍回退 `auto`（已在运行的安装保持其既有配置）；但随包 `.env` 的值是 `auto`；部署时应显式设为 `required`，因为 在后端根本无法运行的主机上，`auto` 会让每一条交互式 shell 命令先弹审批卡（headless 命令被拒绝），而 PTC 直接拒绝运行（无 HITL 路径）。这不是假设，而是实测：**内核不支持 user namespace** 的主机（Ubuntu 24.04 默认 AppArmor 策略，或 PRoot/容器主机）里 `bwrap` 二进制在，却不可用。启动时会打印实际生效的策略与后端（`sandbox: policy=… backend=… available=…`），`required` 不可用会以 ERROR 打出修复命令，`SANDBOX_STRICT_BOOT=1` 则直接拒绝启动；运行期可用 `GET /sandbox/status` 查询同一份状态。

`parse_policy` 先去空白、再大小写不敏感匹配，未知取值抛 `ValueError`：安全配置写错了必须大声失败，绝不静默回退。`read_policy()` **每次**调用都执行 `os.getenv`（不做导入期缓存），运行期修改变量立即生效。

### 后端契约与分发

`SandboxBackend` 是所有后端实现的 ABC：

- `probe() -> bool`：绝不抛异常；后端自己捕获探测异常并返回 `False`。
- `wrap(cmd, env, writable_roots) -> (argv, env)`：返回包装后的 argv 与 env，以 list 形式直接 exec（不经 shell）。`writable_roots` 是该命令**唯一**的可写面（即调用会话的项目目录；`terminal` / `python_repl` 还会追加该会话自己的 `SESSIONS_DIR/<session_id>` 私有目录 —— plans、attachments、uploads、`evicted/` 预览与 scratch 文件；共享归一化函数会追加 `TEMP_DIR`，因为沙箱自身需要可写临时目录）。该参数**必填**，空列表抛 `ValueError` —— 给它默认值会让任何忘记传参的调用点悄悄退回「整个 `ROOT_DIR` 可写」，而那正是本契约要堵死的写绕过。 契约还接受加法式的 `read_only_subpaths` 与 `network_policy` 关键字参数（旧 `allow_network`/`wrap_backend` 调用保持兼容）。

`get_backend(policy)` 的分发逻辑：

1. `OFF` 立即返回 `None`：不探测、不导入、不碰子进程。
2. 按 `platform.system()` 查平台注册表并由已注册工厂构造后端。Linux 使用**组合工厂**：仅当 `BwrapBackend.probe()` 成功时返回 `BwrapBackend`，否则回退到 `LandlockBackend`（因此没有 `bwrap` 的精简容器仍能获得内核 LSM 沙箱，而不是完全无沙箱运行）。macOS → `SeatbeltBackend`，Windows → `WinSandboxBackend`，都注册为**惰性导入**工厂（`ImportError` 视为"不可用"，绝不是崩溃）。没有注册工厂的平台没有后端。`register_sandbox_backend(system, factory)` 可新增/替换；重复注册默认拒绝（`replace=True` 才覆盖）。
3. 后端存在但 `probe()` 失败：`REQUIRED` 抛出 `RuntimeError("Required sandbox unavailable on {system}")`；`AUTO` / `OFF` 返回 `None`。

### 工具集成

`SafeShellTool`（名称 `terminal`）与 `TimedPythonREPLTool`（名称 `python_repl`）的 `_run`/`_arun` 仍保留内部 `sandbox: bool = True` 参数供服务端调用，但它**不在** LLM 可见的 schema 中（terminal 为 `commands`/`run_in_background`/`timeout`，python_repl 为 `query`/`timeout`）；模型伪造的 `sandbox=false` 会被 schema 校验丢弃。PTC 的 `ExecuteCodeTool`（名称 `execute_code`）完全没有 `sandbox` 参数——它仅归 executor，且始终请求沙箱。

- **沙箱路径**：由 `backend.sandbox_shell(cmd_str)` 提供 shell，再由 `backend.wrap(shell_argv, env, roots)` 包装。POSIX 用 `/bin/sh -c`；Windows 在 AppContainer 开启时用 `cmd.exe /c`（Git Bash/MSYS2 无法在 AppContainer 内初始化），`SHERRY_WIN_SANDBOX_APPCONTAINER=0` 时恢复 Git Bash（没有 bash 才退回 `COMSPEC`）。python_repl 与 PTC 子进程同理。包装后的 argv 以 list 形式 exec，完全不带 shell 参数。 `roots` 来自**会话的项目目录**（`current_project_dir(session_id)` / PTC 子进程的 cwd）—— 与命令的 cwd 同源，因此可写面与工作目录永不打架；绑定在仓库之外的项目目录可写（此前是 EROFS），而仓库本身不可写（此前可写，那正是 terminal 绕过外部路径门禁的通道）。`terminal` 与 `python_repl` 还会追加该会话自己的 `SESSIONS_DIR/<session_id>` 私有目录（`with_own_session_root`，按需创建）：它是文件工具本就可免 HITL 读写的私有运行态，使会话即使绑定了别的项目目录，也能创建、修改、删除（`rm`）自己的文件。只追加这**一个**会话目录 —— 共享的 sessions 根目录与其他会话仍只读。PTC 保持其 cwd。
- **裸跑会被记录**：证据账本里的命令行携带 `sandboxed: false`，而沙箱绕过审批卡片会标注 `⚠ UNSANDBOXED` 并说明含义 —— 人工审批时看得到，事后审计也查得到。
- **回退路径（无可用后端）**：平台没有后端、策略为 `off` 或 `probe()` 失败时——terminal 用 `" && "` 拼接命令，有 Git Bash 就用它，否则退回 `shell=True`；python_repl 以 list 形式启动 `[sys.executable, "-c", script]`。主 HITL 路径会在工具执行**之前**批准这次降级；headless 回合则自动拒绝，子代理/后台调用与 PTC 直接拒绝（无审批路径）。
- **`python_repl` 的图片返回**：子进程暴露 `emit_image(path)`；路径随结果信封回传，工具经 `native_image_content` 返回 `[text, image_block]`（与 `browser_screenshot` 同一套能力检测与缩放）——无原生视觉的模型仍拿到文本与路径。受限 builtins 没有 `open`/`__import__`，所以文件必须**已经存在**（由其它工具写出，或代码能说出已知路径）；文件缺失时降级为纯文本，REPL 自己生成不了图表（无法 import matplotlib）。
- **所有路径都无条件执行**：`env=scrub_env()` 与 `cwd=str(ROOT_DIR)`（cwd 钳制）。两个工具共用同一个前台默认墙钟（默认 120 秒：`TERMINAL_TIMEOUT`，`PYTHON_REPL_TIMEOUT` 跟随 terminal 的默认值），都接受单次调用的 `timeout`（上限 `terminal_max_timeout_seconds`，即 600 秒）。超时时，除裸 sleep 外都会转后台登记到共享的 terminal 后台任务表（输出保留，可用 `terminal_bg(action='output', ...)` 读取，压缩后也会重注入），仅裸 sleep 被杀死；PTC 强制执行自己的 `ptc_timeout_seconds` 并对子进程组发 SIGKILL。
- **错误呈现**：`REQUIRED` 且无后端时，terminal 把 `RuntimeError` 包成 `ToolException`（经 `handle_tool_error=True` 原样呈现）；python_repl 直接抛出原始 `RuntimeError`；PTC 在派生子进程之前返回 `status: "sandbox_unavailable"` 信封。
- **降级日志**：当这次调用想要沙箱、但后端不存在且策略不是 `off` 时，`terminal` / `python_repl` 记录恰好一条 loguru INFO，然后无沙箱执行——主 HITL 路径此前已经展示并批准了沙箱绕过卡：

  - `terminal: sandbox unavailable (policy=auto) — running unsandboxed (HITL-gated when an operator is in scope)`
  - `python_repl: sandbox unavailable (policy=auto) — running unsandboxed (HITL-gated when an operator is in scope)`
  - PTC 在结果信封中返回 `status: sandbox_unavailable` 且不启动子进程；只有 `SANDBOX_POLICY=off` 才无沙箱运行

  裸跑会被记录：该命令的证据账本行携带 `sandboxed: false`，而沙箱绕过审批卡片会把请求标注为 `⚠ UNSANDBOXED`（降级变体为 `⚠ OS SANDBOX UNAVAILABLE`）并写明含义。于是这个事实在两个方向上都留痕 —— 审批的人看得到，事后审计账本也查得到。

## 🛠️ 配置与使用

### `SANDBOX_POLICY`

```bash
# .env 或 shell 环境变量
SANDBOX_POLICY=auto      # required | auto | off（大小写不敏感，默认：auto）
```

非法取值在首次使用时抛 `ValueError`，而不是静默使用默认值。该变量在每次工具调用时重新读取，可以运行期切换。

### `SANDBOX_STRICT_BOOT`

```bash
# .env 或 shell 环境
SANDBOX_STRICT_BOOT=1    # SANDBOX_POLICY=required 未满足时拒绝启动
```

默认（未设置）只告警，让没有可用沙箱的开发机仍能启动。

### `SANDBOX_READ_ALLOWLIST` / `SANDBOX_READ_EXTRA`

```bash
# .env 或 shell 环境
SANDBOX_READ_ALLOWLIST=1              # 默认关闭：先跑 scripts/sandbox_smoke.py
SANDBOX_READ_EXTRA="~/.cache:~/.local/share"
```

开启后，读面不再是「整个文件系统只读挂载」：沙箱只挂载系统目录（`/usr`、`/bin`、`/lib`、`/etc` …）、解析出的 `writable_roots` 与 `SANDBOX_READ_EXTRA`（默认 `~/.cache`，npm/pip/uv 缓存所在），并用空视图盖掉 `/home` `/root` `/mnt` `/media` `/srv` `/run`（bwrap），或在 Seatbelt 里改为默认拒绝读取、只重开上述路径。**默认关闭**，因为两个后端都从未在「沙箱真能运行」的机器上验证过：请先在目标主机上执行 `uv run --no-sync python scripts/sandbox_smoke.py`（它会探测写面、读面，并在 `SANDBOX_READ_ALLOWLIST=1` 时验证未列入白名单的读取会失败）。不开白名单时，沙箱内仍可读取任意用户文件（只有 5 个凭据路径与 `.env` 文件被遮蔽）。

### `SHERRY_DENY_READ_PATHS`

```bash
# .env 或 shell 环境变量（以 os.pathsep 分隔；~ 会被展开）
SHERRY_DENY_READ_PATHS="~/.kube:~/.config/gcloud"
```

向两个操作系统后端的读遮蔽清单追加路径（[隔离 §2](isolation/README.zh.md#2-操作系统原生沙箱后端l2) 中的默认清单始终包含）。该变量在每次 `wrap()` 调用时读取。

### `SANDBOX_NETWORK`

```bash
# .env 或 shell 环境（terminal/python_repl 每次沙箱调用时读取）
SANDBOX_NETWORK=inherit   # inherit | deny | allow | ask（默认 inherit）
```

- `inherit`（默认）：保持各后端既有行为——bwrap 断网（`--unshare-all` 不传 `--share-net`），Seatbelt/Landlock 保持宿主网络，Windows 跟随 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK`。
- `deny`：bwrap 保持私有网络命名空间（不加 `--share-net`）；Seatbelt 追加 `(deny network*)`；Windows 对 AppContainer 强制 `block_network=true`；Landlock 没有网络钩子，只记一次 warning 并保持宿主网络（明确的能力限制）。
- `allow`：bwrap 加 `--share-net`；Seatbelt 不变；Windows 保留 `internetClient`；Landlock 不变。
- `ask`：默认按 `deny` 断网；逐次 `network_access=true` 请求会向主会话操作员弹一次性审批（headless 与子代理请求直接拒绝），批准后仅本次调用传 `ALLOW`。
- PTC（`execute_code`）为 loopback RPC 桥保持 `allow_network=True`，不受此开关影响。
- 沙箱内网络命令失败（`curl`/`wget`/git-remote 非零退出）且策略为 `deny` 时，错误文本末尾追加 `network disabled by SANDBOX_NETWORK=deny`。

### `SANDBOX_PROTECTED_SUBPATHS`

```bash
# 可选的额外项目相对路径（os.pathsep 分隔；默认路径始终受保护）
SANDBOX_PROTECTED_SUBPATHS=".git/objects/info"
```

每个可写根内保持只读的路径：`.git/hooks`、`.git/config`、`.sherry`（整个 `.git` 不设只读，`git add` / `git commit` 仍可正常工作）。env 条目**追加**到默认列表，必须为相对路径、不含 `..`、解析后仍在项目根内（非法条目抛 `ValueError`）。bwrap 用更晚的 `--ro-bind` 覆盖挂载；Seatbelt 在可写 allow 规则之后追加 `(deny file-write* (subpath ...))`。Landlock（allowlist）与 Windows 后端无法从已授权根内扣除子路径：记一次 warning 并声明 `supports_read_only_subpaths = False`。terminal、python_repl 与 PTC 都会按各自项目根传入这些路径。作为无沙箱/降级时的静态兜底，`PathGuard` 也会拒绝解析到这些受保护路径的命令写目标。

### Per-call sandbox requests (`network_access` / `extra_writable_roots`)

`terminal` 与 `python_repl` 都接受两个模型可见的请求字段（绝不是 `sandbox` 开关）：

- `network_access: bool = false`：在 `SANDBOX_NETWORK=ask` 或 `inherit` 下需要主会话 HITL 审批卡（一次性）；`deny` 直接拒绝，`allow` 时冗余，headless/子代理 fail-closed；批准后仅本次调用向后台传 `ALLOW`。
- `extra_writable_roots: list[str] = []`：最多 3 个仅本次调用生效的额外绝对已存在目录。HITL 卡展示命令与每个解析后的路径；审批一次性合并进本次 `writable_roots`（不持久化），并同样经过 `protected_subpaths_for` 保护。校验拒绝 `/`、home 及其祖先、凭据/读拒绝树、`.git` 内部、受保护路径、相对/不存在路径、子代理和 `SANDBOX_POLICY=off`。

### Windows 沙箱上限（`SHERRY_WIN_SANDBOX_*`）

```bash
# .env 或 shell 环境变量（每次 wrap() 调用时读取）
SHERRY_WIN_SANDBOX_MAX_PROCESSES=50     # Job Object ActiveProcessLimit（钳制到 1..10000）
SHERRY_WIN_SANDBOX_MAX_MEMORY_MB=4096   # Job Object JobMemoryLimit（钳制到 64..1048576）
SHERRY_WIN_SANDBOX_BLOCK_NETWORK=0      # 1 = 不授予 internetClient 能力（AppContainer 无网络）
SHERRY_WIN_SANDBOX_APPCONTAINER=1       # 0 = 只用受限令牌 + Job Object，沙箱 shell 恢复 Git Bash
```

无法解析的取值会回退到默认值并记一条 WARNING。launcher 对每一层无法应用的限制都会带 Win32 错误码写到 stderr，命令仍照常运行（fail-open）。

### 模型看到什么

模型看到的是 terminal 的 `commands` / `run_in_background` / `timeout` / `network_access` / `extra_writable_roots` 与 python_repl 的 `query` / `network_access` / `extra_writable_roots`——没有 `sandbox` 字段；两个请求字段是按次经审批的授权，不是沙箱开关。开关仍留在 `_run`/`_arun` 上供服务端调用，默认 `True`；工具再按策略决定：`required` 拒绝内部 `sandbox=False`，子代理/后台作用域同样拒绝，主会话才提供下方的 HITL 审批卡。

### 用户如何批准或拒绝

服务端调用方在主会话（非 YOLO）中请求 `sandbox=False` 时，图会停在 `HumanInTheLoop.after_model` 中断上。审批策略读取原始调用参数，因此内部/诊断调用仍能触发审批卡，尽管模型已无法产生该字段。前端渲染这次动作（工具名、完整参数、命令或 query），并提供两个决定：

- **approve**：以 `{"decisions": [{"type": "approve"}]}` 恢复；调用立即执行（环境已清洗，无操作系统沙箱）。
- **reject**：以 `{"decisions": [{"type": "reject", "message": "..."}]}` 恢复；工具结果变成错误 `ToolMessage`（`User denied: <msg>. <BLOCKED_MESSAGE>`），什么都不会执行。

终端审批卡片只有在后端把 `session` 放进 `allowed_decisions` 时才显示 **本会话允许**：即真正到达卡片的可缓存普通命令。选择后会把命令前两个词的模式写入 session allowlist，后续匹配命令不再弹卡；**approve** 仍只放行本次。危险命令、变更前确认模式和 clawhub 远程执行不提供也不写入 session 缓存；即使之前存过匹配模式，危险命令也会跳过 session allowlist。

### landlock 兜底（Linux，无 bwrap）

`agent/tools/pub_base/sandbox_landlock.py` 是第二个 Linux 后端：bwrap 缺失时（精简容器、distroless 镜像），内核级 landlock LSM（Linux 5.13+）不需要任何外部二进制就能限制命令。规则是**允许清单**——系统树（`/usr /bin /sbin /lib /lib64 /etc /opt /dev /proc /sys`）只读，调用方的可写根与 `/dev/null` 可读写——因此 `~/.ssh` 等凭据目录被**默认排除**（比 bwrap 的遮挡更强，比"整个文件系统只读"更严格）。landlock 只能限制**调用进程自身**，所以 `wrap()` 返回一个启动器——`python -I -c <loader> -- <真实命令>`——先应用规则（ctypes，系统调用号 444-446，先 `PR_SET_NO_NEW_PRIVS`）再 `execvp` 真实命令；规则放在一个环境变量里，加载器会把它弹出。初始化失败以 126 退出：沙箱**失败即关闭**，与 `required` 下缺失 bwrap 一致。冻结构建与非 x86_64/aarch64 机器报告不支持，保持原派发。REFER（ABI v2）与 TRUNCATE（ABI v3）随内核扩展受控集合。`probe()` 不只看 ABI 号：它会通过启动器真实 smoke-test 执行一次 `/bin/true`（与 bwrap 的 probe 一致）并缓存结果——因为嵌套/容器化主机可能暴露了 ABI，却在 `restrict_self` 之后拒绝 `execve`（seccomp/`no_new_privs` 相互作用）；此时它如实报告不可用，`AUTO` 策略下降级。该发行版布局中不存在的固定只读路径（如 usrmerge 下的 `/lib64`）会被跳过——为不存在的路径跳过允许清单规则不会扩大访问面。测试：`tests/agent/tools/pub_base/test_sandbox_landlock.py`（probe/规则/工厂，含 smoke-test 成功与 exec 被拒两条路径；真实系统调用路径需要 5.13+ 内核）。

## Command Interception Engine

统一命令拦截引擎（`agent/security/command_interception/`）为所有执行路径给出一条判定：`SafeShellTool._run/_arun` 在运行时调用，主链 HITL 审批管线消费同一结果，子代理 / PTC / LDW 经 terminal 工具自动继承。

- **解析器**：引号感知的 POSIX 分段（未加引号的 `&&` / `||` / `;` / `|` / 换行）；去包装 `sudo` / `env` / `nohup` / `command` / `exec` / `time`（深度 ≤ 8）；`sh|bash|zsh|dash|fish -c` 与 `cmd /c` 递归（深度 ≤ 3、变体 ≤ 32）；超过 32 段上限时保留被跳过的尾部 `truncated_tail`；引擎追加 `truncated_command`（主链 `PROMPT_USER` / 非主链 `FORBIDDEN`），并只对尾部补跑旧危险模式与 hardline 正则兜底。保留重定向 token。Windows 做窄支持：cmd 壳下按 `&` 拆分、`powershell -Command` 字面递归、`-EncodedCommand` 判可疑。
- **Hardline**（所有 scope、所有访问模式，永不可覆盖）：force `rm` 作用于绝对/根目标或 `--no-preserve-root`、`mkfs`、任意参数顺序的 `dd of=/dev/*`、`shutdown` / `reboot` / `halt` / `poweroff`、fork bomb、绝对根上的 `chmod` / `chown`、块设备重定向、`sysctl -w`、`iptables -F`。
- **Critical**（主链 `PROMPT`；非主链 `FORBIDDEN`，继承 `sandbox_operator` 时例外）：递归强制 `rm`、破坏性 git 命令（`push --force` / `--force-with-lease` / `--delete`、`reset --hard`、`checkout -- .`、`restore .`、`clean -fd`）、远程管道进 shell、破坏性 SQL、publish、云元数据/loopback 写 SSRF、Windows 的 `del /f`、`rd /s /q`、`Remove-Item -Force`、URL 执行、`format` / `diskpart`。
- **保留既有审批**：旧的 47 条危险模式（`pip install`、`rm -r`、docker/kubectl 等）在主链仍然弹审批；未命中命令维持沙箱优先的 `ALLOW`。本地命令引号内文字（`git commit -m "explain rm -rf /"`）不再误报 hardline。
- **可疑构造**（`$(...)`、反引号、`eval`、here-doc、ANSI-C 引号、`base64 -d | sh`、`-EncodedCommand`）：主链 `PROMPT_USER`（SMART 预审不能自动批准），非主链 `FORBIDDEN`；YOLO / 继承的 `sandbox_operator` 仍除 hardline 外放行。
- **用户规则**：可选 `SRC_DIR/data/command_rules.json`（`SHERRY_COMMAND_RULES_PATH` 覆盖），schema v1，前缀规则支持 `alts` 与 `allow` / `prompt` / `forbidden`，按 mtime 缓存；坏文件只禁用规则层。刻意不读取项目规则（没有项目信任模型）。用户 `allow` 规则可消除主链普通 prompt，但不可放开 hardline / critical / 可疑，也绝不免除 OS 沙箱——`bypass_sandbox` 按设计拒绝，OS 沙箱仍是权威边界。
- **审计**：每次判定可写入 fail-open 的 `command_interception` trajectory 事件（`decision`、`risk`、`rule_id`、`heuristic_id`、`segment`、`scope`、`platform`、`source`）。
- **测试**：`tests/security/command_interception/`（解析器、启发式、策略矩阵、规则、Windows、审计、集成）与 `tests/perf/test_command_interception_perf.py`；既有 HITL / terminal / subagent / PTC / LDW 套件保持全绿。

## 🧪 测试

| 测试套件 | 覆盖内容 |
| :------- | :------- |
| `tests/agent/tools/test_sandbox_matrix.py` | 14 个测试，逐格覆盖矩阵行为（第 1-5 格每个工具一次，第 6 格四次），包括真实图上的 HITL 中断与"恰好一条 INFO"的降级断言 |
| `tests/agent/tools/pub_base/test_env_scrub.py` | 清洗规则、优先级、保留/拒绝边界（50 个测试） |
| `tests/agent/tools/pub_base/test_sandbox_policy.py` | 策略解析、严格 `ValueError`、即时读取语义、平台分发 |
| `tests/agent/tools/pub_base/test_sandbox_bwrap.py` / `test_sandbox_seatbelt.py` | argv / profile 构造（含读遮蔽挂载）、探测缓存（子进程全部 mock），以及 1 条可选的真实 bwrap 读遮蔽冒烟测试 |
| `tests/agent/tools/pub_base/test_sandbox_win.py` | 配置解析 / 钳制 / 回退、launcher payload 保真（引号、`%`、换行）、launcher 源码的分层存在性守卫、探测缓存；以及在 Windows 上真实覆盖 stdout/stderr/退出码/cwd/环境变量传递、进程上限、内存上限、kill-on-close、AppContainer 写入/读取围堵、网络开关与关闭 AppContainer 的回退 |
| `tests/agent/tools/pub_base/test_terminal_tool.py` / `test_python_repl_tool.py` | 工具层守卫（危险命令 / 敏感文件正则）、query-only schema、启动形态、受限内建屏障、启动前拒绝自省 |
| `tests/security/command_interception/` + `test_sandbox_readonly_network.py` | 统一命令拦截（解析/启发式/策略/规则/审计）与沙箱只读子路径/网络策略矩阵 |
| `tests/agent/tools/test_terminal_rg_injection.py` | 项目级 rg PATH shim（`SESSIONS_DIR/<sid>/bin/rg`）；grep 门禁由 `tests/agent/middlewares/test_terminal_gate.py` 覆盖 |
| `tests/agent/tools/pub_base/test_safe_exec.py` | AST 守卫：正常代码通过；dunder 属性 / 字面量 `str.format` 的 dunder 字段 / `__builtins__` / 语法错误带行号拒绝 |
| `tests/agent/tools/pub_base/test_path_utils.py` | 外部路径流程、三道结构门、符号链接环处理、虚拟路径回显 |
| `tests/agent/tools/file_tools/test_path_hardening.py` / `test_virtual_paths.py` / `test_search_containment.py` / `test_search_bounds.py` | 经 `O_NOFOLLOW` 拒绝符号链接 / TOCTOU、虚拟路径、搜索结果 containment、扫描边界 |
| `tests/agent/middlewares/test_path_guard.py` | `PathGuard` 筛选：穿越分量、硬拒绝下限、外部路径放行、结构化错误 `ToolMessage` |
| `tests/agent/middlewares/humanInTheLoop/test_hitl_characterization.py` | 19 个测试，锁定沙箱改造前的 HITL / terminal 遗留行为 |
| `tests/agent/middlewares/humanInTheLoop/test_hitl_sandbox_bypass.py` | 17 个测试，覆盖绕过审批流、YOLO 直通、作用域标记 |
| `tests/agent/tools/subagent/test_inherited_tool_policy.py` | `caller_scope="subagent"` 标记 |
| `tests/agent/tools/ptc/test_rpc_auth.py` / `test_sandbox_integration.py` / `test_runner_hardening.py` / `test_runner.py` | PTC RPC 一次性 token 握手；PTC 沙箱策略映射；runner token 生命周期与后端包装；自省逃逸在启动前被拒 |

矩阵测试全局 patch `subprocess.Popen`，在工具模块接缝处 stub `get_backend`，并通过环境变量设置 `SANDBOX_POLICY`，让真实的 `read_policy` 在每一格中运行。

## ⚠️ 诚实声明与局限

- **bwrap 与 Seatbelt 的构造逻辑只做了单元测试，未在真实 Linux/macOS 机器上验证。** 后端源码的 docstring 明确写了这一点（"仅验证构造逻辑，未在 Linux/macOS 实机验证"）；所有后端测试都 mock 了 subprocess，读遮蔽另有 1 条可选的真实 bwrap 冒烟测试（探测失败即跳过）。可以信任包装出的 argv，但还不构成真实的隔离保证。
- **Windows 上三层均已生效，但 shell 有一处刻意变化。** 每用户 AppContainer profile 给命令一个包 SID；launcher 在 `writable_roots` 上授予继承式写权限（新老文件都生效），并对 shell 与 venv 的基础解释器（读 `pyvenv.cfg` 的 `home`）授予读+执行，因此 venv 的 `python.exe` 仍可用。受限令牌移除全部特权，Job Object 限制进程/内存并在 launcher 死亡时杀掉整棵树，不授予 `internetClient` 能力即断网。真实端到端测试覆盖写/读围堵、网络开关、stdout/stderr/退出码、上限与 kill-on-close。**Git Bash（MSYS2）无法在 AppContainer 内启动**，因此受沙箱的 shell 是 `cmd.exe`——仅 POSIX 的语法（`;`、`$()`、`export`）在那里不可用；需要 Git Bash 就设 `SHERRY_WIN_SANDBOX_APPCONTAINER=0`（失去文件/网络围堵，保留受限令牌 + Job Object）。DACL 授权会持久留在被授权的根上（只有包 SID 获得读写），AppContainer profile 不会在运行期删除。
- **敏感文件正则是缓解，不是屏障。** 它只匹配字面命令形态；`dd`、`sed`、`python -c "open(…)"`、`$(< file)`、变量与通配符都能绕过。后端存在时，真正的读屏障是操作系统读遮蔽。
- **`python_repl` 没有对应的敏感文件正则。** terminal 专属门禁（[隔离 §3](isolation/README.zh.md#3-command-interception-gate-all-execution-paths)）不覆盖它；它的包装脚本限制内建（不含 `open`/`__import__`/`getattr`/`type`/`dir`/`vars`），并且 `pub_base/safe_exec.py` 会在子进程启动前拒绝 dunder 属性访问——这是一道不同且更窄的控制，读敏感环境仍需 OS 沙箱兜底。
- **PTC 继承同一套后端的局限。** `execute_code` 在后端可用时用 L2 后端包装子进程，并静态拒绝自省逃逸（受限内建不含 `getattr`/`type`/`dir`/`vars`，且禁止 dunder 属性）；在 `SANDBOX_POLICY=auto` 且无可用后端时现在会**拒绝运行**（PTC 无 HITL 中间件，降级从来不是审批制的）——只有显式 `off` 才无沙箱运行；PTC 传入 `allow_network=True`，bwrap 因此在 `--unshare-all` 旁加上 `--share-net` 以保持 loopback RPC 桥可达；Windows 上同一标志会抑制 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK`（AppContainer 获得 `internetClient`），因此即使该变量设为 `1`，PTC 子进程仍保留出站网络——文件/读隔离不变；`terminal` 与 `python_repl` 仍使用私有网络命名空间。PTC 的一次性 RPC token 及其 `/proc/<pid>/environ` 残余见 [PTC 页](../ptc/README.zh.md)。
- **`SANDBOX_NETWORK=deny` 是尽力隔离，不是按主机防火墙。** bwrap 保持私有网络命名空间，Seatbelt 追加 `(deny network*)`，Windows 强制 `block_network=true`；Landlock 没有网络钩子，只记一次 warning 并保留宿主网络。`inherit`（默认）保持各后端既有行为；PTC 为 loopback RPC 桥保持 `allow_network=True`。
- **降级路径在主路径上需审批，其余路径仅靠工具层。** `auto` + 无后端：主会话的 `terminal` / `python_repl` 先弹沙箱绕过卡再无沙箱执行；headless 回合自动拒绝；confirm-all 的卡片附带说明；YOLO 按设计绕过（激活时会记警告）。子代理链、后台图与 PTC 没有 HITL 中间件，因此在 `auto` 且无后端时会在启动前直接拒绝（`_deny_unsandboxed_degrade`）；只有显式 `off` 保留无沙箱路径。随包 `.env` 是 `auto`；需要硬保证请设 `required`，`SANDBOX_STRICT_BOOT=1` 还会拒绝启动。
- **命令路径筛查是缓解层，不是屏障。** 它拒绝**字面点名**硬拒路径（凭据/系统文件、YOLO 拒绝名单）或经允许列表指向 sherry 自身目录树的命令，并按字面 `cd` 分段解析相对目标；`base64 -d | sh`、变量/运行时拼接仍天然绕过它。真正的边界是 OS 沙箱。
- **环境变量清洗只看名字。** 存放在不含任何被拦截子串名字下（也不在拒绝名单里）的密钥会原样通过。没有值扫描，也没有动态密钥检测，这是有意为之。
- **不宣称、也未配置 seccomp/AppArmor profile 或按主机网络防火墙。** 隔离能力来自 [隔离 §2](isolation/README.zh.md#2-操作系统原生沙箱后端l2) 的 bwrap / Seatbelt 构造、Windows 的 AppContainer + 受限令牌 + Job Object，以及上面的尽力式 `SANDBOX_NETWORK=deny` 开关。`SHERRY_WIN_SANDBOX_BLOCK_NETWORK` 移除 AppContainer 的 `internetClient` 能力；这些都不是按主机防火墙。
