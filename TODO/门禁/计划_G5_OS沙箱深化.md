# G5 — OS 沙箱深化(seccomp + seatbelt daemon + Windows service + WSLg)

> 优先级: P1 | 依赖: 无

---

## Before(现状)

### 当前代码

**`agent/tools/pub_base/sandbox.py:129-197`** — SandboxPolicy + NetworkPolicy:
```python
class SandboxPolicy(Enum):
    REQUIRED = "required"
    PREFERRED = "preferred"
    ALLOW = "allow"     # keep host network namespace

class NetworkPolicy(Enum):
    ISOLATE = "isolate"
    ALLOW = "allow"
```

**`agent/tools/pub_base/sandbox.py:483`** — `wrap_backend()` composite 选择:
```python
def wrap_backend(...):
    # bwrap when binary exists, landlock when it does not
    # bwrap OR landlock(二选一,非叠加)
```

**`agent/tools/pub_base/sandbox_bwrap.py:256`** — bwrap 参数:
```python
"--unshare-all",           # 含 PID namespace + net namespace + ipc + uts
*(["--share-net"] if allow_network else []),
"--die-with-parent",
"--new-session",
```

**`agent/tools/pub_base/sandbox_landlock.py:69-74`** — landlock syscall:
```python
_SYSCALL_CREATE_RULESET = 444
_SYSCALL_ADD_RULE = 445
_SYSCALL_RESTRICT_SELF = 446
_LANDLOCK_RULE_PATH_BENEATH = 1
# 只做 path FS restriction,无 seccomp syscall filter
```

**`agent/tools/pub_base/sandbox_seatbelt.py:87`** — seatbelt:
```python
# sandbox-exec -p <profile> -- <cmd...>
# 每次调用 sandbox-exec,无常驻 daemon
# 无独立网络策略 sbpl 文件
```

**`agent/tools/pub_base/sandbox_win.py`** — AppContainer:
```python
# WinSandboxConfig: appcontainer=True, network block, Job Object
# appcontainer_name() / capability_sid() / grant_path() 已有
# 无独立 service 进程
```

### 当前行为

1. **bwrap 或 landlock 二选一**(`sandbox.py:690`),不叠加
2. **无 seccomp**:landlock 只限 path FS,bwrap 只隔离命名空间,均无 syscall filter
3. **seatbelt 无 daemon**:每次调 `sandbox-exec`,无编译 profile 常驻
4. **seatbelt 无网络策略**:无独立 `seatbelt_network_policy.sbpl`
5. **Windows 无独立 service**:AppContainer 在主进程内创建,无独立沙箱 service 进程
6. **无 credential file forwarding**:沙箱内凭证文件不隔离
7. **无 fd mount**:bwrap 用 `--bind`/`--ro-bind`,无 fd-based mount
8. **无 WSLg 支持**:无 WSL 环境检测 + GUI socket 隔离
9. **无容器检测**:不检测是否已在容器内(影响 bwrap 可用性)
10. **terminal 无 kill_on_drop**:超时后可能不真 kill 子进程

### 当前文件结构

```
agent/tools/pub_base/
  ├─ sandbox.py              ← composite 选择 + SandboxPolicy/NetworkPolicy
  ├─ sandbox_bwrap.py        ← bwrap --unshare-all
  ├─ sandbox_landlock.py     ← landlock path FS syscall(444/445/446)
  ├─ sandbox_seatbelt.py     ← sandbox-exec -p(每次调用,无常驻)
  ├─ sandbox_win.py          ← AppContainer + Job Object
  └─ sandbox_guard.py        ← SandboxGuardMixin(工具层沙箱门禁)
```

---

## After(目标态)

### 新增文件

```
agent/tools/pub_base/
  ├─ sandbox_seccomp.py          ← 新建:seccomp BPF filter(白名单 syscall)
  ├─ sandbox_win_service.py      ← 新建:Windows 独立沙箱 service 进程
  ├─ sandbox_credential.py       ← 新建:凭证文件转发
  ├─ sandbox_wslg.py             ← 新建:WSLg 检测 + GUI socket 隔离
  ├─ sandbox_container_detect.py ← 新建:容器环境检测
  └─ sbpl/                       ← 新建:seatbelt 策略文件目录
      ├─ base_policy.sbpl
      ├─ network_policy.sbpl
      ├─ credential_files.sbpl
      └─ read_only_platform.sbpl
```

### 修改文件

- `agent/tools/pub_base/sandbox.py` — composite 改为 bwrap AND seccomp AND landlock 三层叠加
- `agent/tools/pub_base/sandbox_bwrap.py` — 增加 fd mount + seccomp 注入
- `agent/tools/pub_base/sandbox_seatbelt.py` — daemon 模式 + 加载 sbpl 策略文件
- `agent/tools/pub_base/sandbox_win.py` — 能力 SID 细化 + ACL 扩展
- `agent/tools/terminal/core.py` — kill_on_drop + 硬超时

---

## 详细设计

### 1. seccomp filter(sandbox_seccomp.py)

```python
# agent/tools/pub_base/sandbox_seccomp.py

"""Linux seccomp BPF filter — 限制子进程 syscall 子集。

通过 bwrap --seccomp <fd> 注入(需生成 seccomp JSON 传给 bwrap),
或通过 prctl(PR_SET_SECCOMP) 在子进程内自限。
"""

import json

# 白名单 syscall(允许的)
ALLOWED_SYSCALLS: frozenset[str] = frozenset({
    # 文件 IO
    "read", "write", "open", "openat", "openat2", "close", "close_range",
    "stat", "fstat", "lstat", "newfstatat", "statx", "lseek",
    "mmap", "mprotect", "munmap", "mremap", "msync", "madvise",
    "brk", "mlock", "munlock",
    # 信号
    "rt_sigaction", "rt_sigprocmask", "rt_sigreturn", "sigaltstack",
    # IO 多路复用
    "select", "pselect6", "poll", "ppoll", "epoll_create1", "epoll_ctl",
    "epoll_wait", "epoll_pwait", "io_uring_setup", "io_uring_enter",
    # pipe/fifo
    "pipe", "pipe2", "dup", "dup2", "dup3",
    # socket(网络,仅在 allow_network 时)
    "socket", "socketpair", "connect", "listen", "accept", "accept4",
    "bind", "getsockname", "getpeername", "setsockopt", "getsockopt",
    "shutdown", "sendto", "recvfrom", "sendmsg", "recvmsg",
    "sendmmsg", "recvmmsg",
    # 进程
    "clone", "clone3", "fork", "vfork", "execve", "execveat",
    "exit", "exit_group", "wait4", "waitid",
    # 时间
    "clock_gettime", "clock_getres", "time", "gettimeofday", "nanosleep",
    # ioctl(受限)
    "ioctl",
    # fcntl
    "fcntl", "flock",
    # 目录
    "getdents", "getdents64", "readlink", "readlinkat",
    "getcwd", "chdir", "fchdir",
    # 内存
    "mincore",
    # 其他安全
    "arch_prctl", "set_tid_address", "set_robust_list",
    "rseq", "getrandom", "urandom",
})

# 黑名单 syscall(明确拒绝,即使不在白名单也列出用于审计)
DENIED_SYSCALLS: frozenset[str] = frozenset({
    "ptrace", "process_vm_readv", "process_vm_writev",   # 进程注入/窥探
    "mount", "umount2", "pivot_root", "swapon", "swapoff",  # 挂载
    "reboot", "kexec_load", "kexec_file_load",              # 内核
    "init_module", "finit_module", "delete_module",         # 内核模块
    "iopl", "ioperm",                                       # I/O 权限
    "setuid", "setgid", "setreuid", "setregid",             # 提权
    "setresuid", "setresgid", "setfsuid", "setfsgid",
    "keyctl", "add_key", "request_key",                     # 内核密钥环
    "perf_event_open", "kcmp",                              # 侧信道
    "personality",                                          # 改变进程个性
    "chroot",                                               # 改根
    "pivot_root",
    "unshare",                                              # 防止逃逸命名空间
    "setns",                                                # 防止进入命名空间
})

def build_seccomp_json(allow_network: bool = False) -> str:
    """生成 seccomp JSON(bwrap --seccomp 格式)。

    bwrap 接受 JSON 格式的 seccomp filter:
    {"defaultAction": "SCMP_ACT_ERRNO", "architectures": [...], "syscalls": [...]}
    """
    syscalls = []
    all_allowed = set(ALLOWED_SYSCALLS)
    if not allow_network:
        # 移除网络相关 syscall
        network_syscalls = {"socket", "socketpair", "connect", "listen",
                           "accept", "accept4", "bind", "getsockname",
                           "getpeername", "setsockopt", "getsockopt",
                           "shutdown", "sendto", "recvfrom", "sendmsg",
                           "recvmsg", "sendmmsg", "recvmmsg"}
        all_allowed -= network_syscalls

    syscalls.append({
        "names": sorted(all_allowed),
        "action": "SCMP_ACT_ALLOW",
    })
    syscalls.append({
        "names": sorted(DENIED_SYSCALLS),
        "action": "SCMP_ACT_ERRNO",
    })

    return json.dumps({
        "defaultAction": "SCMP_ACT_ERRNO",
        "architectures": ["SCMP_ARCH_X86_64", "SCMP_ARCH_AARCH64"],
        "syscalls": syscalls,
    })


def write_seccomp_filter(allow_network: bool = False) -> str:
    """生成 seccomp JSON 到临时文件,返回路径(供 bwrap --seccomp 使用)。"""
    import tempfile, os
    content = build_seccomp_json(allow_network)
    fd, path = tempfile.mkstemp(suffix=".seccomp", prefix="sherry_sandbox_")
    with os.fdopen(fd, "w") as f:
        f.write(content)
    return path
```

### 2. sandbox.py composite 修改(三层叠加)

```python
# agent/tools/pub_base/sandbox.py:483 — wrap_backend 改为三层

def wrap_backend(command: list[str], *, allow_network: bool, ...) -> list[str]:
    """Composite: bwrap AND seccomp AND landlock(三层叠加,非二选一)。"""
    # 1. bwrap(命名空间隔离)
    bwrap_available = _probe_bwrap()
    if bwrap_available:
        from .sandbox_seccomp import write_seccomp_filter
        seccomp_path = write_seccomp_filter(allow_network)
        command = _bwrap_wrap(command, allow_network, seccomp_fd_path=seccomp_path)
    else:
        # 2. landlock(path FS restriction,bwrap 不可用时)
        from .sandbox_landlock import LandlockBackend
        landlock = LandlockBackend()
        if landlock.probe():
            command = landlock.wrap(command, ...)

    # 3. seccomp(在 bwrap 不可用时通过 prctl 注入;bwrap 可用时经 --seccomp)
    if not bwrap_available:
        command = _seccomp_prctl_wrap(command, allow_network)

    return command
```

### 3. sandbox_bwrap.py 增强(fd mount + seccomp)

```python
# agent/tools/pub_base/sandbox_bwrap.py — 增加 seccomp fd + fd-based mount

def build_bwrap_args(command, *, allow_network, seccomp_fd_path=None,
                     fd_mounts=None, credential_files=None):
    args = [
        "bwrap",
        "--unshare-all",
        *(["--share-net"] if allow_network else []),
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        # ... 现有 bind mounts ...
    ]
    # 新增:seccomp filter
    if seccomp_fd_path:
        args.extend(["--seccomp", seccomp_fd_path])
    # 新增:fd-based mounts(比 --bind 更细粒度)
    if fd_mounts:
        for fd, dest in fd_mounts:
            args.extend([f"--fd-{fd}", dest])
    # 新增:credential file forwarding(只暴露需要的凭证)
    if credential_files:
        for cred_path, dest in credential_files:
            args.extend(["--ro-bind", str(cred_path), str(dest)])
    return args
```

### 4. sandbox_seatbelt.py 增强(daemon + sbpl)

```python
# agent/tools/pub_base/sandbox_seatbelt.py — daemon 模式

_seatbelt_daemon: subprocess.Popen | None = None

def start_seatbelt_daemon() -> None:
    """启动 seatbelt daemon(常驻,持有编译后的 profile)。"""
    global _seatbelt_daemon
    if _seatbelt_daemon is not None:
        return
    # 编译 sbpl 策略文件为单个 profile
    profile = _compile_sbpl_files([
        "sbpl/base_policy.sbpl",
        "sbpl/network_policy.sbpl",
        "sbpl/credential_files.sbpl",
        "sbpl/read_only_platform.sbpl",
    ])
    # daemon 进程持有 profile,子进程经 daemon fork
    _seatbelt_daemon = subprocess.Popen(
        ["sandbox-exec", "-D", "-p", profile],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)

def wrap_with_seatbelt(command: list[str], *, daemon: bool = True) -> list[str]:
    """用 seatbelt 包装命令(daemon 模式 or 每次调用)。"""
    if daemon and _seatbelt_daemon:
        # daemon 模式:经 IPC 发送命令到 daemon
        return ["sandbox-exec", "-D", "-p", _compiled_profile, "--", *command]
    else:
        # fallback:每次调用(现有行为)
        profile = _build_profile_from_sbpl()
        return ["sandbox-exec", "-p", profile, "--", *command]
```

### 5. sandbox_win_service.py(Windows 独立沙箱 service)

```python
# agent/tools/pub_base/sandbox_win_service.py

"""Windows 独立沙箱 service 进程(对齐 codex MXC service 架构)。

主进程通过 IPC(pipe)发送执行请求到沙箱 service;
service 在 AppContainer 内执行命令并返回结果。
"""

import subprocess
import json
import sys

class SandboxWinService:
    """Windows 沙箱 service:独立进程,管理 AppContainer 生命周期。"""

    def __init__(self):
        self._process: subprocess.Popen | None = None
        self._pipe_in = None
        self._pipe_out = None

    def start(self) -> None:
        """启动沙箱 service 子进程。"""
        # service 脚本在 AppContainer 内运行
        self._process = subprocess.Popen(
            [sys.executable, "-m", "agent.tools.pub_base._sandbox_win_service_main"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            creationflags=_get_appcontainer_flags())

    def execute(self, command: list[str], timeout: float = 30.0) -> dict:
        """发送执行请求到 service,等待结果。"""
        request = json.dumps({"command": command, "timeout": timeout})
        self._pipe_in.write(request + "\n")
        self._pipe_in.flush()
        response = self._pipe_out.readline()
        return json.loads(response)

    def stop(self) -> None:
        """关闭 service。"""
        if self._process:
            self._pipe_in.write(json.dumps({"action": "stop"}) + "\n")
            self._process.wait(timeout=5)

# 全局 service 实例
_service: SandboxWinService | None = None

def get_service() -> SandboxWinService:
    global _service
    if _service is None:
        _service = SandboxWinService()
        _service.start()
    return _service
```

### 6. sandbox_win.py 增强(能力 SID 细化)

```python
# agent/tools/pub_base/sandbox_win.py — 新增能力 SID

# 现有: appcontainer_sid(), capability_sid(), grant_path()
# 新增:
INTERNET_CAPABILITY = "internetClient"        # 已有
LOCAL_NETWORK_CAPABILITY = "internetClientServer"  # 新增:本地网络
FILE_SYSTEM_CAPABILITY = "documentsLibrary"   # 新增:文件系统细粒度

def build_security_capabilities(
    *, allow_network: bool, writable_roots: list[Path]
) -> dict:
    """构建安全能力(对齐 codex sandbox_win 加固)。"""
    capabilities = {
        "appcontainer_sid": appcontainer_sid(_appcontainer_name()),
        "capabilities": [capability_sid(INTERNET_CAPABILITY)] if allow_network else [],
        "acl_grants": [],
    }
    # 细粒度 ACL: writable_roots 的路径授权
    for root in writable_roots:
        capabilities["acl_grants"].append(grant_path(str(root), "write"))
    # 新增:registry key ACL(限制 HKLM/HKCU 只读)
    capabilities["acl_grants"].append(grant_registry_read_only())
    # 新增:named pipe ACL
    capabilities["acl_grants"].append(grant_named_pipe("\\\\.\\pipe\\sherry-sandbox"))
    return capabilities

def grant_registry_read_only() -> dict:
    """Registry key 只读 ACL。"""
    return {"type": "registry", "key": "HKLM\\Software", "access": "read"}

def grant_named_pipe(pipe_path: str) -> dict:
    """Named pipe ACL。"""
    return {"type": "pipe", "path": pipe_path, "access": "read_write"}
```

### 7. sandbox_credential.py(凭证文件转发)

```python
# agent/tools/pub_base/sandbox_credential.py

"""凭证文件转发:沙箱内只暴露需要的凭证文件。"""

from pathlib import Path

def forward_credentials(
    credentials: list[tuple[Path, Path]],  # (host_path, sandbox_path)
) -> list[tuple[str, str]]:
    """准备凭证文件转发列表(供 bwrap --ro-bind 或 AppContainer ACL)。

    只转发明确列出的凭证文件,其他凭证在沙箱内不可达。
    """
    forward_list = []
    for host_path, sandbox_path in credentials:
        if not host_path.exists():
            continue
        forward_list.append((str(host_path), str(sandbox_path)))
    return forward_list
```

### 8. sandbox_wslg.py(WSLg 检测)

```python
# agent/tools/pub_base/sandbox_wslg.py

"""WSLg 环境检测 + GUI socket 隔离。"""

import os
from pathlib import Path

def detect_wslg() -> bool:
    """检测是否在 WSL/WSLg 环境中。"""
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    if Path("/mnt/wslg").exists():
        return True
    return False

def isolate_wslg_sockets() -> list[tuple[str, str]]:
    """返回 GUI socket 转发规则(供 bwrap --bind)。

    WSLg 的 X11/Wayland socket 需要转发到沙箱内,
    但只暴露 GUI socket,不暴露其他 /tmp 内容。
    """
    sockets = []
    if Path("/tmp/.X11-unix").exists():
        sockets.append(("/tmp/.X11-unix", "/tmp/.X11-unix"))
    if Path("/mnt/wslg").exists():
        sockets.append(("/mnt/wslg", "/mnt/wslg"))
    return sockets
```

### 9. sandbox_container_detect.py(容器检测)

```python
# agent/tools/pub_base/sandbox_container_detect.py

"""容器环境检测:检测是否已在 Docker/Podman/Kubernetes 容器内。"""

import os
from pathlib import Path
from dataclasses import dataclass

@dataclass
class ContainerEnvironment:
    in_container: bool
    container_engine: str = ""  # "docker" / "podman" / "kubernetes" / ""
    markers: list[str] = None

def detect_container() -> ContainerEnvironment:
    """检测容器环境(对齐 claudecode detect_container_environment)。"""
    markers = []
    # /.dockerenv
    if Path("/.dockerenv").exists():
        markers.append("/.dockerenv")
    # /run/.containerenv
    if Path("/run/.containerenv").exists():
        markers.append("/run/.containerenv")
    # env vars
    for var in ("container", "DOCKER_HOST", "KUBERNETES_SERVICE_HOST"):
        if os.environ.get(var):
            markers.append(f"env:{var}")
    # /proc/1/cgroup
    try:
        cgroup = Path("/proc/1/cgroup").read_text()
        if "docker" in cgroup:
            markers.append("cgroup:docker")
        elif "containerd" in cgroup:
            markers.append("cgroup:containerd")
        elif "kubepods" in cgroup:
            markers.append("cgroup:kubernetes")
    except Exception:
        pass

    in_container = len(markers) > 0
    engine = "docker" if any("docker" in m for m in markers) else \
             "podman" if any("containerenv" in m for m in markers) else \
             "kubernetes" if any("kubernetes" in m.lower() for m in markers) else ""
    return ContainerEnvironment(in_container=in_container,
                               container_engine=engine,
                               markers=markers)

def resolve_sandbox_status() -> dict:
    """沙箱状态诚实报告(对齐 claudecode resolve_sandbox_status)。"""
    container = detect_container()
    return {
        "in_container": container.in_container,
        "container_engine": container.container_engine,
        "bwrap_available": _probe_bwrap() and not container.in_container,
        "fallback_reason": "in_container" if container.in_container else None,
    }
```

### 10. terminal kill_on_drop(core.py 修改)

```python
# agent/tools/terminal/core.py — 子进程创建处加 kill_on_drop

proc = subprocess.Popen(
    ...,
    kill_on_drop=True,  # 新增:父进程退出时真 kill
)
# timeout 后
proc.kill()  # SIGKILL(非 terminate/SIGTERM)
```

---

## 实现步骤

- [ ] Step 1: `sandbox_seccomp.py` — ALLOWED/DENIED syscall 列表 + `build_seccomp_json()` + `write_seccomp_filter()`
- [ ] Step 2: `sandbox.py:483` `wrap_backend()` — 改为 bwrap AND seccomp AND landlock 三层
- [ ] Step 3: `sandbox_bwrap.py` — 加 `--seccomp` + fd mount + credential file `--ro-bind`
- [ ] Step 4: `sbpl/` 4 个策略文件 + `sandbox_seatbelt.py` daemon 模式 + `_compile_sbpl_files()`
- [ ] Step 5: `sandbox_win_service.py` — 独立 service 进程 + IPC + AppContainer 生命周期
- [ ] Step 6: `sandbox_win.py` — `build_security_capabilities()` 细化 + `grant_registry_read_only()` + `grant_named_pipe()`
- [ ] Step 7: `sandbox_credential.py` — `forward_credentials()` 凭证文件转发
- [ ] Step 8: `sandbox_wslg.py` — `detect_wslg()` + `isolate_wslg_sockets()`
- [ ] Step 9: `sandbox_container_detect.py` — `detect_container()` + `resolve_sandbox_status()`
- [ ] Step 10: `terminal/core.py` — `kill_on_drop=True` + `proc.kill()` 硬超时
- [ ] Step 11: `config/features/infra_side/sandbox.py` — 加 seccomp/seatbelt_daemon/win_service/wslg 配置

---

## 测试

- [ ] `test_seccomp.py`: 白名单 syscall 允许;ptrace/mount/setuid 被拒;网络 syscall 在 allow_network=False 时被拒;JSON 格式正确
- [ ] `test_composite.py`: bwrap + seccomp + landlock 三层同时生效;bwrap 不可用时 seccomp via prctl
- [ ] `test_seatbelt_daemon.py`: daemon 启动;4 个 sbpl 文件编译;daemon 模式 wrap
- [ ] `test_sandbox_win_service.py`: service 启动/IPC/execute/stop;AppContainer 创建
- [ ] `test_sandbox_win_capabilities.py`: 能力 SID 细化;registry ACL;named pipe ACL
- [ ] `test_credential_forwarding.py`: 只暴露配置的凭证;其他凭证不可达
- [ ] `test_wslg.py`: detect_wslg 检测;GUI socket 转发规则
- [ ] `test_container_detect.py`: dockerenv/containerenv/cgroup/env var 检测;bwrap_available 在容器内=False
- [ ] `test_kill_on_drop.py`: 父进程退出 → 子进程被 kill;超时 → SIGKILL
- [ ] FSM: platform × sandbox_backend × syscall × container × expected(block/allow)
