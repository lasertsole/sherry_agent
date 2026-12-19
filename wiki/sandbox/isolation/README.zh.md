# 🧱 隔离能力与优先级

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> [Tool Sandbox](../README.zh.md) 的一部分：隔离能力（L1 环境变量清洗、L2 操作系统原生后端、危险命令与敏感文件闸门、HITL 绕过审批，以及文件工具路径门禁）与权威优先级矩阵。

---

## 🧱 隔离能力

### 1. 环境变量清洗（`scrub_env`），L1，无条件

`scrub_env(base_env=None)` 为每个子进程构造安全的环境字典。它是纯函数（只依赖 `os` / `re`，无 IO、无日志），从不修改入参；只检查变量**名**，从不检查值。两个工具的同步与异步创建点都会执行，即使人工批准了 `sandbox=False` 的调用也会执行。

| 规则类别 | 匹配规则 | 结果 | 示例 |
| :------- | :------- | :--- | :--- |
| **按精确名保留** | 变量名精确匹配（大小写不敏感） | 保留，优先级高于一切拒绝规则 | `PATH`、`HOME`、`USER`、`USERNAME`、`LANG`、`TERM`、`TMPDIR`、`TMP`、`TEMP`、`SHELL`、`LOGNAME`、`PYTHONPATH`、`PYTHONUTF8`、`VIRTUAL_ENV`、`COMPUTERNAME`、`SYSTEMROOT`、`SYSTEMDRIVE`、`WINDIR`、`COMSPEC`、`PATHEXT`、`OS`、`PROCESSOR_ARCHITECTURE`、`NUMBER_OF_PROCESSORS`、`APPDATA`、`LOCALAPPDATA`、`USERPROFILE`、`HOMEDRIVE`、`HOMEPATH` |
| **按前缀保留** | 变量名以 `LC_`、`XDG_` 或 `CONDA` 开头 | 保留，优先级高于一切拒绝规则 | `LC_ALL`、`XDG_CONFIG_HOME`、`CONDA_TOKEN` |
| **强制拒绝（项目密钥）** | 变量名精确匹配（大小写不敏感） | 一律丢弃 | `MAIN_LLM_API_KEY`、`AUXILIARY_LLM_API_KEY`、`TAVILY_API_KEY`、`LANGSMITH_API_KEY`、`ITTT_API_KEY`、`VTTT_API_KEY`、`TTI_API_KEY`、`RERANKER_API_KEY`、`EMBEDDING_API_KEY`、`STT_API_KEY` |
| **子串拦截** | 变量名包含 `KEY`、`TOKEN`、`SECRET`、`PASSWORD`、`CREDENTIAL`、`PASSWD`、`AUTH`、`DSN`、`WEBHOOK`、`BEARER`、`APIKEY` 之一（大小写不敏感） | 丢弃 | `MY_CUSTOM_TOKEN`、`AWS_SECRET_ACCESS_KEY` |
| **原样放行** | 不匹配任何规则 | 原样保留 | `EDITOR`、`GIT_AUTHOR_NAME` |

- **优先级**：保留（精确 / 前缀）> 强制拒绝 > 子串拦截。`CONDA_TOKEN` 虽然包含 `TOKEN`，但靠前缀保留规则幸存；仅仅*包含* `PATH` 的名字（如 `KEY_PATH_DELIM`）不算保留名，会被 `KEY` 子串规则拦截。
- 这**不是白名单**：不匹配任何规则的变量原样放行（纯白名单模式会因为丢掉 `PATH` 而弄坏子进程）。
- 被过滤的变量名从不写日志，密钥名不会泄漏到日志里。

### 2. 操作系统原生沙箱后端（L2）

**Linux：bubblewrap（`bwrap`）**。命令被包进一个 list-exec 形式的 argv，参数顺序是承重结构：

```text
bwrap
  --ro-bind / /                              # 整个根文件系统：只读
  --bind <项目根目录> <项目根目录>             # 唯一可写的位置：
  --bind <临时目录> <临时目录>                 # 项目根目录 + 临时目录（相同则去重）
  --ro-bind /var/empty <敏感目录>             # 读遮蔽：用空目录掩蔽敏感目录
  --ro-bind /dev/null <敏感文件>              # 读遮蔽：掩蔽敏感文件
                                             #（无 /var/empty 时回退为 --tmpfs <路径>）
  --tmpfs /tmp  --dev /dev  --proc /proc
  --unshare-all                              # 隔离全部命名空间
  --die-with-parent  --new-session
  --clearenv                                 # 清空环境变量，必须在所有 --setenv 之前
  --setenv <K> <V> ...                       # 只重新注入清洗后的变量
  -- /bin/sh -c "<命令>"                      # 被包装的命令
```

`--clearenv` 出现在所有 `--setenv` 之前，两者结合才把清洗后的字典变成真正的环境变量白名单。根文件系统只读；写入只能落在项目根目录和临时目录。

**读遮蔽。** `--ro-bind / /` 只是让"读"处处可行，并不无害：没有掩蔽时模型可以 `cat ~/.ssh/id_rsa`。因此 Linux 与 macOS 后端都会掩蔽一份默认敏感路径清单 `DEFAULT_DENY_READ_PATHS`——`~/.ssh`、`~/.aws`、`~/.gnupg`、`~/.config/gh`、`~/.docker`——每次调用由 `_sensitive_read_paths()` 解析，并可用环境变量 `SHERRY_DENY_READ_PATHS` 扩展（以 `os.pathsep` 分隔，展开 `~`；空项跳过、顺序保留、去重）。bwrap 的读遮蔽会在每个存在的目录上挂载空目录（对敏感文件则 `--ro-bind /dev/null`）；不存在的路径直接跳过（本来就没有东西可读，而且 bwrap 无法在只读根绑定之下创建挂载点）；主机没有 `/var/empty` 时目录回退为 `--tmpfs <路径>`。遮蔽挂载位于可写绑定**之后**，因此可写的项目根目录永远无法重新暴露被掩蔽的路径。

**macOS：Seatbelt（`sandbox-exec`）**。命令以 `sandbox-exec -p <profile> -- <cmd...>` 运行，profile 如下：

```text
(version 1)
(allow default)
(deny file-write*)
(deny file-read* (subpath "<敏感路径>"))            # 每个敏感路径一条，展开 ~
(deny file-read* (regex #"(^|/)\.env$"))           # 任意深度的 .env / .env.*
(deny file-read* (regex #"(^|/)\.env\."))
(allow file-write* (subpath "<项目根目录>"))
(allow file-write* (subpath "<临时目录>"))
(allow file-write* (literal "/dev/null"))
(allow file-write* (literal "/dev/tty"))
```

顺序即规范：`(allow default)` 之下的 `(deny file-write*)` 表示"除文件写入外全部放行"，随后用显式 allow 重新打开两个可写路径以及 `/dev/null`、`/dev/tty` 两个字面量。读遮蔽的 `deny file-read*` 规则紧跟在 `(deny file-write*)` 之后：每个敏感路径一条 `subpath` 规则（默认清单与 bwrap 相同，同样支持 `SHERRY_DENY_READ_PATHS` 扩展），另加两条正则覆盖任意位置的 `.env` / `.env.*`。不存在的路径照样拒绝——对不存在路径的拒绝无害。路径通过 `json.dumps` 嵌入，路径里的引号或反斜杠无法逃逸成注入的 sbpl 片段。

**Windows：AppContainer + 受限令牌 + Job Object（`WinSandboxBackend`）**。Windows 没有 `bwrap` 也没有 `sandbox-exec`，`wrap()` 又不能改变进程创建属性，所以后端返回一个小 launcher（`python -c` 执行 zlib 压缩、base64 编码的源码），由它在启动命令前完成内核级工作：

1. **AppContainer** —— 每用户 profile（`CreateAppContainerProfile`，已存在则 `DeriveAppContainerSidFromAppContainerName`）给出包 SID。launcher 给该 SID 在 `writable_roots` 上添加可继承的读写/执行/删除 ACE，并给命令自身的可执行文件、venv 的基础解释器（`pyvenv.cfg` 的 `home`，以及 `Lib`/`DLLs`/`python*.dll`）和 launcher 自己的解释器授予读+执行。`UpdateProcThreadAttribute(PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES)` + `EXTENDED_STARTUPINFO_PRESENT` 让进程**运行在容器内**：只能写被授权的根、只能读包 SID 可读的内容；配置要求断网时不授予 `internetClient` 能力，出站 socket 在 connect 阶段被拒绝。系统目录（`%SystemRoot%`、`%ProgramFiles%`）本身已给 `ALL APPLICATION PACKAGES` 读+执行，直接跳过。后端的 `wrap()`（父进程侧）会在**所有**路径（无论 AppContainer 开启还是关闭）把 `%TEMP%`/`%TMP%` 指向某个被授权的可写根，让需要临时空间的工具在不扩大写面的前提下正常工作；launcher 源码本身并不改写这两个变量。
2. **受限令牌** —— 对调用方自己的令牌执行 `OpenProcessToken` + `CreateRestrictedToken(DISABLE_MAX_PRIVILEGE)`。子进程失去全部特权（不能调试其他进程、加载驱动、夺取所有权），不需要管理员。`DISABLE_MAX_PRIVILEGE` 保留 `SeChangeNotifyPrivilege`，这样容器可以穿越已获授权的路径，而不必给每一级祖先目录加 ACE。
3. **Job Object** —— `ActiveProcessLimit`（`SHERRY_WIN_SANDBOX_MAX_PROCESSES`，默认 50）、`JobMemoryLimit`（`SHERRY_WIN_SANDBOX_MAX_MEMORY_MB`，默认 4096）与 `KILL_ON_JOB_CLOSE`。fork bomb 或 OOM 被围堵；杀掉 launcher（工具的 timeout 路径）会连命令及全部后代一起杀掉。子进程以**挂起状态**创建并加入 job 后再恢复，绑定窗口内无法 spawn 逃逸进程。
4. **stdout/stderr 传递** —— 工具把子进程 stdout 指向 FILE 句柄，launcher 把可继承副本交给命令（`STARTUPINFO.hStdOutput/hStdError` + `STARTF_USESTDHANDLES` + `bInheritHandles`）。没有这一步，沙箱输出无处可去。

每一层独立 fail-open——AppContainer profile/创建失败会退回受限令牌路径，`CreateProcessAsUserW` 退回 `CreateProcessW`，令牌失败保留全部特权，job 失败只剩令牌——每次失败都带 Win32 错误码写到 stderr，因此禁止某一层的主机策略是明示降级而不是拒绝运行。`SHERRY_WIN_SANDBOX_APPCONTAINER=0` 关闭 AppContainer 层（沙箱 shell 恢复 Git Bash）。两条刻意的 Windows 限制：**MSYS2/Git Bash 无法在 AppContainer 内初始化**（其运行时需要全局命名对象），所以受沙箱的 shell 是 `cmd.exe`；DACL 授权与 profile 是持久的，命令结束后被授权的根上会留下 `S-1-15-2-…` ACE（以及一个 AppContainer profile）。
**探测（可用性检查）**。所有后端都实现 `probe() -> bool` 并缓存结果，但**缓存作用域不同**：`BwrapBackend` 与 `SeatbeltBackend` 使用**类级缓存**（每个进程只探测一次，失败结果同样缓存）；`WinSandboxBackend` 使用**实例级缓存**（`self._probe_cache`），且其惰性工厂在每次 `get_backend()` 调用时都新建实例——因此在 Windows 上探测实际是每次分发都重跑，而不是每进程一次：

- `BwrapBackend.probe()`：以 3 秒超时冒烟运行 `bwrap --ro-bind / / --proc /proc --dev /dev true`。二进制存在并不代表可用；Ubuntu 24.04+ 的 AppArmor 非特权 user namespace 限制可以在 uid-map 阶段杀死所有 bwrap，所以真实的冒烟运行才是诚实的检查。
- `SeatbeltBackend.probe()`：仅 `shutil.which("sandbox-exec")`；sbpl 没有基于退出码的冒烟探测可用。
- `WinSandboxBackend.probe()`：本机上 `OpenProcessToken` + `CreateRestrictedToken` + `CreateJobObject` 全部成功；任一失败时，`auto` 就像缺少 `bwrap` 二进制一样降级（`required` 则拒绝）。AppContainer 不参与探测：拒绝该 profile 的主机仍会得到受限令牌 + Job Object（按本节编号为第 2、3 层），因此是降级而非拒绝。

**PTC 复用这套后端。** `execute_code`（程序化工具调用）不暴露 `sandbox` 开关，因此在任何策略下都表现得像 `sandbox=True` 调用：后端可用时包装 `[sys.executable, script_path]`；`SANDBOX_POLICY=required` 且无后端时返回 `status: "sandbox_unavailable"` 信封且不派生子进程；`SANDBOX_POLICY=auto` 且无后端时同样返回 `status: "sandbox_unavailable"` 且不派生子进程（PTC 无 HITL 路径，因此拒绝降级）；只有 `off` 才无沙箱运行。PTC 传入 `allow_network=True`，bwrap 因此在 `--unshare-all` 旁加上 `--share-net`：子进程必须能连到父进程的 loopback RPC 监听，写/读沙箱不变。Windows 上同一标志还会抑制 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK`：launcher 给 AppContainer 授予 `internetClient` 能力以便子进程连到该监听，文件/读隔离不变。因此即使设置 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK=1`，Windows 下的 PTC 子进程仍保留出站网络——这是有意的设计权衡，不是防火墙绕过。见 [PTC 页](../../ptc/README.zh.md)。

**受保护子路径与网络策略。** 在可写绑定之后，`read_only_subpaths` 以更晚的 `--ro-bind` 重新挂载为只读（`.git/hooks`、`.git/config`、`.sherry`；`SANDBOX_PROTECTED_SUBPATHS` 可追加）。Seatbelt 在写允许规则之后追加 `(deny file-write* (subpath ...))`。`SANDBOX_NETWORK=allow` 在 bwrap 上加 `--share-net`；`deny` 保持 bwrap 的私有网络命名空间、在 Seatbelt 追加 `(deny network*)`、在 Windows 强制 `block_network=true`；`inherit` 维持各后端默认（bwrap 断网、Seatbelt/Landlock 联网、Windows 跟随 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK`）。Landlock 没有网络钩子且无法回收只读子路径，只记一次 warning 并声明 `supports_read_only_subpaths = False`。Windows 后端当前也不强制执行 `read_only_subpaths`（一次 warning，能力标记 False）。

### 3. Command interception gate (all execution paths)

`SafeShellTool._run/_arun` 在 spawn 之前调用统一引擎（`agent/security/command_interception/`）；主链 HITL 的 `ApprovalPipeline.check_command` 消费同一结果，子代理 / PTC / LDW 经 terminal 工具自动继承。

- **解析器**：引号感知 POSIX 分段（`&&` / `||` / `;` / `|` / 换行）；去包装 `sudo` / `env` / `nohup` / `command` / `exec` / `time`（深度 ≤ 8）；`sh|bash|zsh|dash|fish -c` 与 `cmd /c` 递归（深度 ≤ 3、变体 ≤ 32）；保留重定向 token。Windows 窄支持：cmd 壳下 `&` 拆分、PowerShell `-Command` 字面递归、`-EncodedCommand` 判可疑。`$()`、反引号、`eval`、here-doc、ANSI-C 引号、`base64 -d | sh` 标记为可疑构造，不做完整语义解析。
- **Hardline**（所有 scope 与访问模式，永不可覆盖）：force `rm` 作用于绝对/根目标或 `--no-preserve-root`、`mkfs`、任意参数顺序的 `dd of=/dev/*`、`shutdown` / `reboot` / `halt` / `poweroff`、fork bomb、绝对根上的 `chmod` / `chown`、块设备重定向、`sysctl -w`、`iptables -F` → 工具层 `ToolException("Blocked: unsafe command.")`，主链 HITL 直接拒绝。
- **Critical**（主链 `PROMPT`；非主链 `FORBIDDEN`，继承 `sandbox_operator` 时例外）：递归强制 `rm`、破坏性 git 命令、远程管道进 shell、破坏性 SQL、publish、云元数据/loopback 写 SSRF、Windows 强制删除/URL 执行等。旧 47 条危险模式在主链仍弹审批（如 `pip install`、`rm -r`）；未命中命令维持沙箱优先 `ALLOW`。本地引号内文字（`git commit -m "explain rm -rf /"`）不再误报 hardline。
- **可疑构造**：主链 `PROMPT_USER`（SMART 不可自动批准），非主链 `FORBIDDEN`；YOLO / 继承 `sandbox_operator` 除 hardline 外放行。可选用户级 JSON 规则（`SRC_DIR/data/command_rules.json`、`SHERRY_COMMAND_RULES_PATH`）可收紧或消除主链普通 prompt，但不可放开 hardline/critical/可疑；`bypass_sandbox` 恒为 False。
- **保留旧 terminal 检查**：`_check_dangerous` / `_check_hitl_danger` 是引擎的兼容包装（git 破坏性命令仍抛 `_HITL_DANGER_MESSAGE`；hardline/递归 rm 等抛 `Blocked: unsafe command.`）；`DANGEROUS_COMMAND_REGEX` 继续导出供测试/patch 兼容。

**Project-rg 注入与 grep 门禁。** 在显式项目绑定会话中（`project_dir_source(session_id) == "session"`），`_inject_project_rg()` 把每会话 shim 目录 `SESSIONS_DIR/<sid>/bin` 前置到 `PATH`，以 `rg` 暴露解析到的 ripgrep 二进制。grep 门禁位于中间件层（`SubagentGrepNudge`，主链与子链都启用）：当 `resolve_rg()` 找到二进制时，任何调用 `grep` / `egrep` / `fgrep` 的 terminal 命令（含复合命令、管道、子 shell、`xargs`、`find -exec`、shell `-c`）都会在执行前被拒绝并返回 rg 指引错误。`rg` 与 `git grep` 永不拦截；ripgrep 不可用或 terminal 结果报告 rg 缺失时，门禁降级为放行，grep 仍可作回退。

**敏感文件门禁（`_SENSITIVE_FILE_PATTERNS`，仅 terminal）。** `_run` 与 `_arun` 中 `_check_sensitive_file_access(cmd_str)` 在 `_check_command_policy` **之后**、spawn **之前**运行：六条编译正则任一命中 joined 命令串就抛 `ToolException("Blocked: sensitive file access. …")`（`_SENSITIVE_FILE_MESSAGE`），绝不创建子进程，并引导模型改用 `read_file`（其外部路径走人工审批）：

| 模式 | 覆盖 |
| :------ | :------ |
| `(cat\|head\|tail\|less\|more) … /etc/(passwd\|shadow\|sudoers)` | 系统凭据文件 |
| `(cat\|head\|tail) … .env` | `.env` / `.env.*` 读取 |
| `cp … .ssh/` | 复制 SSH 材料 |
| `curl … -d @… .env` | 上传泄漏 dotenv |
| `(cat\|head\|tail) … ~/.ssh/`, `(cat\|head\|tail) … ~/.aws/` | 主目录凭据 |

**这是缓解，不是屏障。** `dd`、`sed`、`python -c "open(…)"`、`$(< file)`、shell 变量、glob、heredoc 都能绕过字面正则——真正的读取屏障是上方 L2 读遮蔽（[§2](#2-操作系统原生沙箱后端l2)），而批准后的 `sandbox=False` 本就故意无沙箱。正则是为了拦住显而易见的常见尝试并引导到审批流。

### 4. 人工审批的绕过通道

服务端 `sandbox=False` 的调用是主动绕过请求；模型无法发出（`terminal` / `python_repl` 的 schema 不含 `sandbox` 字段——2026-11-09 审计 H2），因此这条路径服务于内部/诊断调用方。在运行 `HumanInTheLoop` 中间件、且未开启 YOLO 的**主会话**图里，`after_model` 会把该调用停在 LangGraph 的 `interrupt()` 上：

- 中断载荷展示完整工具调用（工具名、参数、命令或 query），`allowed_decisions: ["approve", "reject"]`。
- **批准**（`{"decisions": [{"type": "approve"}]}`）：调用按原参数执行。环境变量仍然清洗、cwd 仍然钳制在项目根目录、命令拦截引擎仍然生效。已批准的绕过会跳过智能审批和危险命令的二次询问，因为人工批准的就是这一次完整调用；硬线黑名单在此之前已经跑过。
- **拒绝**（或没有决定）：结果被替换为内容为 `User denied: <msg>. <BLOCKED_MESSAGE>` 的错误 `ToolMessage`。命令绝不执行，也不会触发第二次中断。`GraphInterrupt` 会被重新抛出，绝不被吞掉。
- **YOLO 模式**（`is_yolo_mode`：`config.yolo_mode`，或 `ApprovalMode.OFF`，或环境变量 `SHERRY_YOLO_MODE` 为 `1` / `true` / `yes`）：跳过中断，调用直接执行（环境变量清洗仍然生效）。
- **后台 / 子代理作用域**：heartbeat 与 cron 工具被标记 `caller_scope="background"`；子代理管线标记 `caller_scope="subagent"`。那些图里没有 HITL 中间件，所以由工具层直接以 `ToolException` 硬拒 `sandbox=False`。那里不存在中断，也不需要。

### 5. 外部文件路径门禁（文件工具）

与上面的 L1/L2 沙箱相互独立，文件工具（`read_file`、`write_file`、`patch_file`、`search_files` 等）的每个路径都经过 `agent/tools/pub_base/path_utils.py::resolve_external_path()`，它按顺序执行六层检查：

1. **位于 `ROOT_DIR` 或会话的项目目录之内** —— 作为安全路径直接返回。会话绑定的项目目录（其工具解析所用的根）永远不算“外部”：无论工具经由哪条路径来询问，该目录本身及其下所有文件都不会触发审批。
2. **YOLO 排除列表** —— 安全地板：`~/.ssh/`、`~/.aws/`、`~/.gnupg/`、`~/.config/gcloud/`、`~/.env`、`~/.gitconfig`、`~/.npmrc`、`~/.pypirc`，可通过 `sherry.jsonc` 的 `yolo_deny_paths` 扩展。命中即在此拒绝，后面的任何一层都无法越过：YOLO 模式、allowlist 命中、子代理授权继承都在此止步。
3. **YOLO 模式** —— 全局放行，直接返回路径。
4. **会话 allowlist** —— 精确路径条目与目录条目（以 `/` 结尾，匹配该目录及其全部后代）仅在本会话有效，并由子代理继承。
5. **未获授权的子代理** —— 拒绝：子代理永远不能自行批准新路径。
6. **主会话** —— HITL 中断，`allowed_decisions: ["approve", "approve_dir", "yolo", "reject"]`：
   - `approve` —— 仅允许该文件（本会话有效，子代理继承）；
   - `approve_dir` —— 允许该文件所在的整个目录（本会话内前缀匹配，子代理同样继承）；
   - `yolo` —— 永久允许所有外部路径；
   - `reject` —— 拒绝本次访问。

在 `resolve_project_path()`（ROOT_DIR 一侧的流程）内部，路径在任何文件 I/O 之前要过三道结构门，随后每次打开都拒绝符号链接作为路径最后一段（`O_NOFOLLOW`）；该模块还把模型可见路径统一渲染为不含 `ROOT_DIR` 的虚拟路径。这些机制与搜索 containment 过滤详见 §6；在任何工具执行前筛选路径参数的 `PathGuard` 中间件见 §7。

### 6. 文件工具路径门禁：三道结构门、no-follow I/O 与虚拟路径

文件工具不依赖沙箱进程：每个项目路径都由 `agent/tools/pub_base/path_utils.py` 在进程内解析。`resolve_project_path()` 在工具触碰文件系统之前按顺序执行三道门；一旦它拒绝某个路径，工具的 `except PathOutOfBoundsError` 分支就会把它改道到 §5 的外部路径 HITL 流程。

1. **字符串级拒绝（`_reject_traversal_input`）。** `~` 前缀或任何 `..` 分量都会在任何文件系统访问之前被 `PathOutOfBoundsError` 拒绝。检查按分量进行（`Path(file_path).parts`），刻意不做子串判定：子串判定会误伤 `foo..bar`、`配置..md` 这类合法名称。
2. **Containment（越界拦截）。** 相对路径先拼到 `ROOT_DIR`（`~` 提前展开），再执行 `resolve()`；`resolved != ROOT_DIR and not resolved.is_relative_to(ROOT_DIR)` 即抛 `PathOutOfBoundsError`。`ROOT_DIR` 本身允许。
3. **符号链接环检测（`_raise_if_symlink_loop`）。** `Path.resolve()` 遇到符号链接环会静默停下并把环链接本身返回；若解析结果是符号链接，`stat()` 会把这种情况映射为 `OSError(ELOOP)`（Linux/macOS，或 Windows `winerror` 1921）并重新抛出，而不是留到后续以令人困惑的方式失败。

**No-follow I/O（`_open_no_follow`）。** 每次读写都经 `os.open(path, flags | O_NOFOLLOW, mode)` 打开，因此路径最后一段不允许是符号链接：在校验与打开之间被换入的链接无法把 I/O 重定向到 `ROOT_DIR` 之外——TOCTOU 窗口就此闭合。拒绝时抛 `OSError(ELOOP)`，与 Linux/macOS 原生错误码一致；Windows 没有 `O_NOFOLLOW`，辅助函数回退为显式的 `path.is_symlink()` 检查并抛出同一错误。`read_file`（读）、`write_file`（写，以及 `.py` 追加/格式化流程中的读）与 `patch_file`（读 + 写）都走这条路径。

**虚拟路径回显。** `to_virtual_path()` 把 `ROOT_DIR` 之下的真实路径映射为虚拟路径（`/src/main.py`）。`display_path()` 正常时返回该虚拟路径；目标在根之外或无法解析（捕获 `ValueError` / `OSError` / `RuntimeError`）时回退为 `real_path.name or "/"`——因此 `ROOT_DIR` 绝不泄漏。`safe_error_detail()` 只返回 `OSError.strerror`（如 `Permission denied`）或 `UnicodeDecodeError.reason`（`invalid start byte`）；其他异常的文本被刻意丢弃，因为通用异常文本可能内嵌真实根路径（例如 `Path.rglob` 中途抛出的错误），只保留异常类型名。净效果：模型可见的结果与错误信息都不含真实项目根路径。

**搜索 containment（`_stays_within_root`）。** `os.walk` 不会进入目录符号链接，但文件符号链接仍会出现在列表里。两种搜索模式都用 `_stays_within_root(candidate, root)`（`candidate.resolve().relative_to(root.resolve())`，遇 `ValueError` / `OSError` / `RuntimeError` 即跳过）过滤每个命中，因此经符号链接解析到搜索树之外的文件绝不会返回——指向 `/etc/passwd` 的文件符号链接会被跳过。搜索根本身始终是已解析路径（项目内搜索还额外受 `ROOT_DIR` 约束），所以已获批准的外部目录搜索仍可正常工作。

**扫描边界。** 两种模式还通过 `TOOLS_TIMEOUTS`（`config/features/agent_side/tools_timeouts.py`）限制扫描本身：`file_tools_search_time_budget_s`（默认 5.0 秒）到期即停止遍历，`file_tools_search_max_matches`（默认 10,000）限制收集到的命中数，`file_tools_search_prune_dirs`（默认 `proc`、`sys`、`dev`）在 `dirnames[:]` 中被过滤，伪文件系统绝不会被进入。被截断的扫描绝不静默：JSON 结果会带上 `scan_truncated: true`、`scan_stop_reason`（`time_budget` / `max_matches`）与提示；剪枝发生时另有 `pruned_dir_count`。调用开始时预算就已耗尽的情况会在两个引擎启动前被直接拒绝——只靠 ripgrep 看门狗会把先跑完的小目录误报为完整结果——同样返回 `time_budget` 标记。文件名匹配走 `fnmatch`（不支持花括号展开），因此无需展开数上限。

**与 deepagents 参考实现的设计差异。** 参考实现把每个路径锚定到虚拟命名空间（`virtual_mode`），使穿越在设计上不可能；Sherry 则保留真实文件系统路径——`prompt_builder`、技能工具与 terminal 的 cwd 都依赖它们——改在解析**之后**做 containment（上文三道门），并用 `O_NOFOLLOW` 关闭 TOCTOU。其 `BackendProtocol`、`CompositeBackend`、`StateBackend` 与完整的虚拟路径命名空间被刻意弃用：那是架构重写，而 Sherry 没有多后端场景。

### 7. `PathGuard` 中间件

**模块：** `agent/middlewares/path_guard/core.py` · **类：** `PathGuard(AgentMiddleware)` · **钩子：** 仅 `wrap_tool_call` / `awrap_tool_call`

文件工具的门禁只能保护真正走到它们的调用；`PathGuard` 是注册在主 Agent 链中 `ToolCallNormalize` 正后方的调用点筛选器（`agent/core.py`）。由于列表顺序即 wrap 钩子的外层顺序，它运行在 `ToolGuardrails` **之内**（`ToolGuardrails` → `PathGuard` → 工具）：拒绝会作为普通错误 `ToolMessage` 交给 ToolGuardrails 评估，与其他工具失败一视同仁。worker / 子代理链不注册它——子工具保有自己的门禁，且子代理的外部访问本就硬拒绝。

筛选刻意保守：

- 只检查参数名 `file_path` / `path` / `directory` / `dir` 的字符串值；形如 `scheme://` 的 URL 跳过，非路径语义不会被误读为文件系统路径；
- `..` 穿越分量用共享的 `has_traversal_component` 判定拒绝——先做 URL 解码与反斜杠规范化，`%2e%2e` 与 `..\` 无法溜过；纯点分量（`...`）同样算穿越；
- 能被 `resolve_project_path()` 接受的路径原样放行；
- 解析到 `ROOT_DIR` 之外的值**除非**命中硬拒绝下限，否则放行：`_SYSTEM_DENY_PATHS`（`/etc/passwd`、`/etc/shadow`、`/etc/sudoers`）或 YOLO 排除列表（`_is_yolo_denied`）；
- 其余外部路径交给工具自身的 `resolve_external_path()` HITL 流程——中间件从不改写参数、从不触发中断，因此一次调用只产生一次审批决定（工具在执行时还会再跑同一道门；在这里拦截等于做两次决定）；
- 缺失 / 无法解析的目标与未知异常类都放行给工具，由工具负责自己的错误呈现。

拒绝时 `PathGuard` 记录一条警告，并返回结构化错误 `ToolMessage`（`status="error"`，保留原 `tool_call_id` 与工具名），不执行工具。

**命令字符串筛查。** `terminal(commands=…)` / `python_repl(query=…)` 的字符串同样会按硬拒绝下限与 sherry 自身的读/写允许列表做静态筛查：命令按 `&&` / `||` / `;` / 换行切分，字面 `cd` 目标会按段更新有效项目根目录，相对目标按该根目录解析——未绑定会话默认使用 `resolve_default_project_dir()`（`SHERRY_PROJECT_DIR`）。因此 `cd other_repo && >> app/core.py` 放行，而 `cd <ROOT_DIR> && > app/core.py` 仍被拒绝。它还会作为无沙箱/降级时的静态兜底，拒绝解析到 `.git/hooks`、`.git/config`、`.sherry`（或 `SANDBOX_PROTECTED_SUBPATHS` 追加项）的命令写目标。base64、shell 变量和运行时拼接路径仍能绕开静态扫描；真正的边界仍是 OS 沙箱。

**第二道防线。** 四个文件工具都保留自己的 `resolve_project_path()` / `resolve_external_path()` 调用，代码中标记为 `# redundant: path_guard middleware handles this — kept as the second line of defense`（`read_file`、`write_file`、`patch_file`、`search_files`）。中间件是外层筛选器，用于兜住可能忘记自检的工具；每工具门禁仍是权威，外部路径依旧走人工审批流程。中间件侧的细节见 [Middlewares README §PathGuard](../../../agent/middlewares/README.zh.md#pathguard)。

### 8. 工具结果与人类消息的体积治理

沙箱约束子进程**能做什么**；一个配套层约束工具结果**能携带多少**。`ContextEvictionMiddleware`（主 Agent 管线）把超过 20 000 字符的通用工具结果卸载到 `SESSIONS_DIR/<session_id>/evicted/`，在 graph state 中只留 head/tail 预览与 `read_file` 指针；把 `read_file` 输出切片为前 4 000 字符；并把超长（> 200 000 字符）的尾部人类消息卸载到同一目录 —— state 保留全文，只截断模型视图。P1-2 溢出尾部裁剪随后在不调 LLM 的情况下把尾部工具结果替换为 stub，而每份载荷都能从 MesMemory 或驱逐文件恢复。完整细节：[上下文治理](../../context-governance/README.zh.md)。

## 📊 优先级矩阵

权威表格来自 `agent/tools/pub_base/sandbox.py`，由 `tests/agent/tools/test_sandbox_matrix.py` 逐格测试：

| # | 策略 | `sandbox` 标志 | 后端可用？ | 调用方作用域 | 结果 |
| :- | :--- | :------------- | :--------- | :----------- | :--- |
| 1 | `required` | `True` | 是 | 任意 | 在后端包装内执行（list-exec，环境已清洗） |
| 2 | `required` | `True` | 否 | 任意 | `RuntimeError` / 工具错误；不产生任何子进程 |
| 3 | `required` | `False` | （不查询） | 任意 | 工具层 `ToolException`，绝不是 `GraphInterrupt`；不产生子进程 |
| 4 | `auto` | `False` | （不查询） | 主会话，非 YOLO | HITL 中断：批准 → 执行（仍清洗），拒绝 → 错误 `ToolMessage` |
| 5 | `auto` | `True` | 否 | 主会话（非 YOLO） | 降级：先弹沙箱绕过 HITL 卡；批准 → 无沙箱执行（环境仍清洗），拒绝/headless → 拒绝。恰好一条 INFO 日志 |
| 6 | `off` | `True` / `False` | 从不探测 | 主会话 | 无沙箱、无审批、无警告；直接执行 |

补充说明：

- `auto` + `True` + 后端可用的行为与第 1 格相同：经后端包装执行。
- 调用方作用域守卫是策略处理之前的工具层检查：任何非主会话作用域（`subagent`、`background`）请求 `sandbox=False` 都会在所有策略下被 `ToolException` 硬拒，因为那些图里不存在审批中断。因此第 4 格的中断只对主会话调用触发。
- **PTC（`execute_code`）** 不单列一行，因为它不暴露 `sandbox` 开关：每次运行都等同于 `sandbox=True` 列。`required` + 无后端返回 `sandbox_unavailable`（第 2 格的同类：派生之前即拒绝）；`auto` + 无后端降级并恰好一条警告（第 5 格的同类）；`off` 从不包装。
