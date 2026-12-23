# G2 — 命令策略 DSL + bash 验证管线

> 优先级: P0 | 依赖: 无 | 被依赖: G1(Guardian 调 ExecPolicy)、G9(权限阶梯)

---

## Before(现状)

### 当前代码

**`agent/security/command_interception/types.py:13-28`** — Decision 枚举:
```python
class Decision(StrEnum):
    ALLOW = "allow"
    PROMPT = "prompt"
    PROMPT_USER = "prompt_user"
    FORBIDDEN = "forbidden"
```

**`agent/security/command_interception/rules.py:41-57`** — CommandRule:
```python
@dataclass(frozen=True)
class CommandRule:
    id: str
    pattern: tuple[tuple[str, ...], ...]  # argv 前缀模式(tuple of token tuples)
    decision: Decision
    platform: str = "any"
    justification: str = ""
```

**`agent/security/command_interception/parser.py`** — Segment + ParseResult:
- `_split_segments(raw)` → 按 `&&`/`;`/`|` 拆分段
- `_tokenize(segment)` → shlex 分词
- `ParseResult` 含 `segments: list[Segment]`,每段含 `argv: tuple[str, ...]`

**`agent/security/command_interception/rules.py:165`** — `rule_matches_argv()`:
```python
def rule_matches_argv(rule: CommandRule, argv: tuple[str, ...], ctx: CommandContext) -> bool:
    # 前缀匹配:rule.pattern 的每个 tuple 是 argv 的前缀
```

**`agent/security/command_interception/engine.py:34-66`** — 核心函数:
- `analyze_command(command, ctx)` → `DecisionResult`(调 parser + heuristics + rules)
- `evaluate_command(parse, ctx)` → 匹配 rules + 启发式 → Decision
- `detect_hardline_command(command)` → 检测高危命令
- `detect_dangerous_command(command)` → 检测危险命令

### 当前行为

1. **规则匹配是 argv 前缀匹配**: `rule.pattern = (("git", "push"),)` 匹配 `git push origin main`。不支持 flag 约束、不支持管道目标匹配、不支持子命令通配
2. **无 CommandIntent AST**: parser 输出 `argv: tuple[str, ...]`,无结构化 command/args/flags/pipes/redirects/env 分离
3. **无 6 阶段验证管线**: heuristics.py 是命令特定评估器(`_eval_rm`/`_eval_dd`/`_eval_chmod`),不是分阶段管线
4. **无 sed 验证**: 无 sed 表达式验证(不检查 `w`/`e` 标志的代码执行)
5. **无 ValidationResult 三态**: 只有 Decision(4 态),无 WARN(允许但不阻断 + 警告)
6. **无 sandbox_migration**: 策略结果不影响沙箱级别
7. **无 amend**: 审查批准后不能动态更新规则
8. **无 full_access 判断**: 无 `ExecPolicy.has_full_access()` 方法

### 当前文件结构

```
agent/security/command_interception/
  ├─ __init__.py
  ├─ engine.py         ← analyze_command / evaluate_command / detect_*
  ├─ heuristics.py     ← _eval_rm / _eval_dd / _eval_chmod 等命令特定评估
  ├─ parser.py         ← Segment / ParseResult / _split_segments / _tokenize
  ├─ policy.py         ← 策略装配
  ├─ rules.py          ← CommandRule / rule_matches_argv / load_rules
  ├─ types.py          ← Decision / RiskTier / CommandContext / Finding / DecisionResult
  └─ audit.py
```

---

## After(目标态)

### 新增文件

```
agent/security/exec_policy/           ← 新建:结构化策略引擎
  ├─ __init__.py
  ├─ ast.py               ← CommandIntent AST(command + args + flags + pipes + redirects)
  ├─ matcher.py            ← AST 模式匹配(替代 argv 前缀)
  ├─ engine.py             ← ExecPolicy:match(intent) → Decision
  ├─ amendments.py         ← 动态规则修正(Guardian APPROVED_POLICY_AMENDMENT)
  ├─ sandbox_migration.py  ← Decision → SandboxLevel 映射
  └─ bash_pipeline.py      ← 6 阶段 bash 验证管线
```

### 修改文件

- `agent/security/command_interception/types.py` — Decision 加 `WARN` 值
- `agent/security/command_interception/engine.py` — `analyze_command()` 改调 ExecPolicy
- `agent/security/command_interception/parser.py` — 输出 CommandIntent AST(保留 argv 兼容)
- `config/features/agent_side/exec_policy.py` — 新建 ExecPolicyConfig TypedDict

---

## 详细设计

### 1. CommandIntent AST(ast.py)

```python
# agent/security/exec_policy/ast.py

from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum

class CommandIntentClass(StrEnum):
    """命令意图分类(用于验证管线阶段 6:commandSemantics)。"""
    READ_ONLY = "read_only"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    NETWORK = "network"
    PROCESS_MANAGEMENT = "process_management"
    PACKAGE_MANAGEMENT = "package_management"
    SYSTEM_ADMIN = "system_admin"
    UNKNOWN = "unknown"

@dataclass(frozen=True)
class Redirect:
    fd: str           # "stdout" / "stderr" / "stdin"
    target: str       # 文件路径
    append: bool = False

@dataclass(frozen=True)
class CommandIntent:
    """结构化命令意图(从 shell tokens 构建)。"""
    command: str                           # 主命令名(git/python/rm…)
    args: tuple[str, ...] = ()             # 位置参数(非 flag)
    flags: dict[str, str | bool] = field(default_factory=dict)  # -flag / --flag=value
    subcommand: str | None = None          # git commit → subcommand="commit"
    pipes: tuple["CommandIntent", ...] = ()  # 管道链(后续命令)
    redirects: tuple[Redirect, ...] = ()
    env_assignments: dict[str, str] = field(default_factory=dict)  # KEY=val 前缀
    raw: str = ""                          # 原始命令文本(审计)
    intent_class: CommandIntentClass = CommandIntentClass.UNKNOWN

def from_argv(argv: tuple[str, ...], raw: str = "") -> CommandIntent:
    """从 shlex argv 构建 CommandIntent。

    解析逻辑:
    1. 开头 KEY=val → env_assignments
    2. 第一个非 env token → command
    3. 后续 token:
       - 以 - 开头 → flag(--flag=value 拆分为 key+value;-flag → key+True)
       - 非 flag → arg 或 subcommand(第一个 arg 是 subcommand)
    4. | 后的 tokens → pipes(递归 from_argv)
    5. > >> < 2> → redirects
    """
    ...
```

### 2. AST 模式匹配(matcher.py)

```python
# agent/security/exec_policy/matcher.py

from __future__ import annotations
from dataclasses import dataclass, field
from .ast import CommandIntent

@dataclass(frozen=True)
class CommandPattern:
    """AST 模式(替代 argv 前缀匹配)。"""
    command: str | None = None             # None = 通配
    subcommand: str | None = None
    args_any: bool = True                  # True=任意参数;False=须匹配 args_exact
    args_exact: tuple[str, ...] = ()
    flags_required: frozenset[str] = frozenset()    # 必须出现的 flag
    flags_forbidden: frozenset[str] = frozenset()   # 不能出现的 flag
    pipe_to: str | None = None             # 管道目标命令名

def match(pattern: CommandPattern, intent: CommandIntent) -> bool:
    """AST 模式匹配(非正则、非前缀)。

    匹配规则:
    1. pattern.command 非空 → intent.command 须相等(不区分大小写)
    2. pattern.subcommand 非空 → intent.subcommand 须相等
    3. args_any=False → intent.args 须前缀匹配 args_exact
    4. flags_required → 每个 flag 须在 intent.flags 中
    5. flags_forbidden → 每个 flag 不能在 intent.flags 中
    6. pipe_to 非空 → intent.pipes 中须有 command == pipe_to
    """
    if pattern.command is not None and intent.command.lower() != pattern.command.lower():
        return False
    if pattern.subcommand is not None and intent.subcommand != pattern.subcommand:
        return False
    if not pattern.args_any:
        if len(intent.args) < len(pattern.args_exact):
            return False
        for i, expected in enumerate(pattern.args_exact):
            if intent.args[i] != expected:
                return False
    if pattern.flags_required:
        if not pattern.flags_required.issubset(intent.flags.keys()):
            return False
    if pattern.flags_forbidden:
        if pattern.flags_forbidden & intent.flags.keys():
            return False
    if pattern.pipe_to is not None:
        if not any(p.command == pattern.pipe_to for p in intent.pipes):
            return False
    return True
```

### 3. ExecPolicy 引擎(engine.py)

```python
# agent/security/exec_policy/engine.py

from __future__ import annotations
from dataclasses import dataclass, field
from agent.security.command_interception.types import Decision

@dataclass(frozen=True)
class PolicyRule:
    """一条策略规则。"""
    name: str
    pattern: CommandPattern         # AST 模式
    decision: Decision              # ALLOW / PROMPT / PROMPT_USER / FORBIDDEN / WARN
    rationale: str = ""
    sandbox_level: str | None = None  # "read_only" / "workspace_write" / "danger_full_access"
    priority: int = 100             # 低=先匹配(默认 100)

class ExecPolicy:
    """策略引擎:CommandIntent → Decision。"""

    def __init__(self, rules: list[PolicyRule]):
        self._rules = sorted(rules, key=lambda r: r.priority)
        self._amendments: list[PolicyRule] = []
        self._full_access_mode: bool = False

    def match(self, intent: CommandIntent) -> Decision:
        """匹配 CommandIntent → Decision。

        顺序:
        1. amendments 优先(Guardian 动态修正)
        2. 静态规则(按 priority 排序)
        3. 默认 PROMPT(未知命令需审批)
        """
        for rule in self._amendments:
            if matcher.match(rule.pattern, intent):
                return rule.decision
        for rule in self._rules:
            if matcher.match(rule.pattern, intent):
                return rule.decision
        return Decision.PROMPT

    def has_full_access(self, action: str) -> bool:
        """G1 Guardian decide_approval() 调用:当前是否 full_access 模式。"""
        return self._full_access_mode

    def add_amendment(self, rule: PolicyRule) -> None:
        """G1 Guardian APPROVED_POLICY_AMENDMENT → 动态加规则。"""
        self._amendments.append(rule)

    def set_full_access(self, enabled: bool) -> None:
        self._full_access_mode = enabled
```

### 4. 6 阶段 bash 验证管线(bash_pipeline.py)

```python
# agent/security/exec_policy/bash_pipeline.py

from __future__ import annotations
from dataclasses import dataclass
from enum import StrEnum
from .ast import CommandIntent, CommandIntentClass

class ValidationResult(StrEnum):
    ALLOW = "allow"
    BLOCK = "block"
    WARN = "warn"

@dataclass
class PipelineOutput:
    result: ValidationResult
    stage: str               # 哪个阶段触发的
    message: str = ""

def validate(intent: CommandIntent, mode: str) -> PipelineOutput:
    """6 阶段 bash 验证管线。

    阶段(按序,任一 BLOCK 即停止):
    1. readOnlyValidation — mode=read_only 时 block 写命令
    2. destructiveCommandWarning — rm -rf / dd / mkfs → WARN
    3. modeValidation — 命令意图分类与当前 mode 不匹配 → BLOCK
    4. sedValidation — sed 的 w/e 标志(代码执行)→ BLOCK
    5. pathValidation — 路径穿越(/etc/passwd / ../../)→ BLOCK
    6. commandSemantics — 分类意图(ReadOnly/Write/Destructive/Network)
    """
    for stage_fn in (_validate_read_only, _validate_destructive,
                     _validate_mode, _validate_sed,
                     _validate_path, _validate_semantics):
        output = stage_fn(intent, mode)
        if output.result == ValidationResult.BLOCK:
            return output
    return PipelineOutput(ValidationResult.ALLOW, "all_passed")

def _validate_read_only(intent: CommandIntent, mode: str) -> PipelineOutput:
    """阶段 1:read-only 模式下阻止写命令。"""
    if mode != "read_only":
        return PipelineOutput(ValidationResult.ALLOW, "readOnlyValidation")
    # 硬化允许列表:拒绝 shell metachar 命令
    write_cmds = {"rm", "mv", "cp", "mkdir", "rmdir", "chmod", "chown",
                  "dd", "mkfs", "mount", "umount", "shutdown", "reboot"}
    if intent.command in write_cmds:
        return PipelineOutput(ValidationResult.BLOCK, "readOnlyValidation",
                             f"{intent.command} is a write command in read-only mode")
    # git 子命令:只允许 read-only 子集
    if intent.command == "git" and intent.subcommand:
        git_read_only = {"status", "log", "diff", "show", "branch", "ls-files",
                        "rev-parse", "blame", "cat-file", "ls-tree", "remote"}
        if intent.subcommand not in git_read_only:
            return PipelineOutput(ValidationResult.BLOCK, "readOnlyValidation",
                                 f"git {intent.subcommand} is not read-only")
    return PipelineOutput(ValidationResult.ALLOW, "readOnlyValidation")

def _validate_destructive(intent: CommandIntent, mode: str) -> PipelineOutput:
    """阶段 2:破坏性命令警告(不阻断,但 WARN)。"""
    destructive = {"dd", "mkfs", "shred"}
    if intent.command in destructive:
        return PipelineOutput(ValidationResult.WARN, "destructiveCommandWarning",
                             f"{intent.command} is destructive")
    if intent.command == "rm" and "-rf" in intent.flags or "--force" in intent.flags:
        # 检查 -r 和 -f 同时出现
        has_r = "r" in intent.flags or intent.command == "rm"
        has_f = "f" in intent.flags or "force" in intent.flags
        if has_r and has_f:
            return PipelineOutput(ValidationResult.WARN, "destructiveCommandWarning",
                                 "rm -rf is destructive")
    return PipelineOutput(ValidationResult.ALLOW, "destructiveCommandWarning")

def _validate_mode(intent: CommandIntent, mode: str) -> PipelineOutput:
    """阶段 3:命令意图分类与当前 mode 不匹配 → BLOCK。"""
    cls = _classify(intent)
    intent.intent_class = cls
    if mode == "read_only" and cls in (CommandIntentClass.WRITE, CommandIntentClass.DESTRUCTIVE):
        return PipelineOutput(ValidationResult.BLOCK, "modeValidation",
                             f"{cls.value} command in read-only mode")
    if mode == "workspace_write" and cls == CommandIntentClass.DESTRUCTIVE:
        return PipelineOutput(ValidationResult.BLOCK, "modeValidation",
                             f"{cls.value} command in workspace_write mode")
    return PipelineOutput(ValidationResult.ALLOW, "modeValidation")

def _validate_sed(intent: CommandIntent, mode: str) -> PipelineOutput:
    """阶段 4:sed 的 w/e 标志(代码执行/文件写入)→ BLOCK。"""
    if intent.command != "sed":
        return PipelineOutput(ValidationResult.ALLOW, "sedValidation")
    # 检查 args 中的 sed 表达式是否含 w 或 e 标志
    for arg in intent.args:
        # sed -e 'expression' 或 sed 'expression'
        if arg.startswith("-"):
            continue
        if "\\;w " in arg or ";w " in arg or "\\;e " in arg or ";e " in arg:
            return PipelineOutput(ValidationResult.BLOCK, "sedValidation",
                                 f"sed expression contains w/e flag (code execution)")
    return PipelineOutput(ValidationResult.ALLOW, "sedValidation")

def _validate_path(intent: CommandIntent, mode: str) -> PipelineOutput:
    """阶段 5:路径穿越检测。"""
    dangerous_paths = {"../", "/etc/", "/proc/", "/sys/", "/dev/"}
    all_tokens = list(intent.args) + [v for v in intent.flags.values() if isinstance(v, str)]
    for token in all_tokens:
        for dp in dangerous_paths:
            if dp in token:
                return PipelineOutput(ValidationResult.BLOCK, "pathValidation",
                                     f"path contains {dp}")
    return PipelineOutput(ValidationResult.ALLOW, "pathValidation")

def _validate_semantics(intent: CommandIntent, mode: str) -> PipelineOutput:
    """阶段 6:命令意图分类(供后续策略引擎用)。"""
    # 分类已在 _validate_mode 中设置到 intent.intent_class
    return PipelineOutput(ValidationResult.ALLOW, "commandSemantics")

def _classify(intent: CommandIntent) -> CommandIntentClass:
    """命令意图分类。"""
    cmd = intent.command
    if cmd in {"cat", "ls", "head", "tail", "grep", "find", "wc", "sort",
               "uniq", "diff", "file", "stat", "du", "df", "ps", "top",
               "env", "whoami", "hostname", "uname", "date", "echo"}:
        return CommandIntentClass.READ_ONLY
    if cmd in {"rm", "dd", "mkfs", "shred", "shutdown", "reboot"}:
        return CommandIntentClass.DESTRUCTIVE
    if cmd in {"curl", "wget", "ssh", "scp", "rsync", "nc"}:
        return CommandIntentClass.NETWORK
    if cmd in {"kill", "killall", "pkill", "nohup", "bg", "fg"}:
        return CommandIntentClass.PROCESS_MANAGEMENT
    if cmd in {"apt", "yum", "dnf", "pip", "npm", "pnpm", "cargo"}:
        return CommandIntentClass.PACKAGE_MANAGEMENT
    if cmd in {"chmod", "chown", "mount", "umount", "useradd", "usermod"}:
        return CommandIntentClass.SYSTEM_ADMIN
    if cmd in {"cp", "mv", "mkdir", "rmdir", "touch", "tee"}:
        return CommandIntentClass.WRITE
    return CommandIntentClass.UNKNOWN
```

### 5. sandbox 迁移(sandbox_migration.py)

```python
# agent/security/exec_policy/sandbox_migration.py

from agent.security.command_interception.types import Decision

def decision_to_sandbox_level(decision: Decision) -> str | None:
    """Decision → SandboxLevel 映射。

    用于:策略结果影响沙箱级别(read-only → WorkspaceOnly;destructive → 需 full_access)。
    """
    mapping = {
        Decision.ALLOW: None,              # 不改变当前沙箱级别
        Decision.PROMPT: "workspace_write", # 需审批 → 降级到 workspace_write
        Decision.PROMPT_USER: "workspace_write",
        Decision.FORBIDDEN: None,          # 阻止执行,不涉及沙箱
        Decision.WARN: None,               # 警告但不改变沙箱
    }
    return mapping.get(decision)
```

### 6. 动态规则修正(amendments.py)

```python
# agent/security/exec_policy/amendments.py

from __future__ import annotations
from .engine import PolicyRule, ExecPolicy
from .matcher import CommandPattern

def create_amendment(
    name: str,
    command: str,
    subcommand: str | None = None,
    decision: "Decision" = None,
    rationale: str = "",
) -> PolicyRule:
    """G1 Guardian APPROVED_POLICY_AMENDMENT 时创建动态规则。

    例:用户批准了 `git push` → 创建 amendment 允许 `git push` 在本会话内 ALLOW。
    """
    pattern = CommandPattern(command=command, subcommand=subcommand)
    return PolicyRule(name=name, pattern=pattern, decision=decision,
                     rationale=rationale, priority=50)  # amendment 优先 < 静态规则
```

### 7. types.py 修改

```python
# agent/security/command_interception/types.py:13 — 加 WARN

class Decision(StrEnum):
    ALLOW = "allow"
    PROMPT = "prompt"
    PROMPT_USER = "prompt_user"
    FORBIDDEN = "forbidden"
    WARN = "warn"           # 新增:允许执行但警告
```

### 8. parser.py 修改

```python
# agent/security/command_interception/parser.py — ParseResult 增加 intent 字段

@dataclass
class ParseResult:
    segments: list[Segment]
    intents: list["CommandIntent"] = field(default_factory=list)  # 新增:AST

def parse(command: str, ctx: CommandContext) -> ParseResult:
    result = _split_and_tokenize(command)  # 现有逻辑
    # 新增:为每个 segment 构建 CommandIntent
    from agent.security.exec_policy.ast import from_argv
    for seg in result.segments:
        intent = from_argv(seg.argv, raw=seg.raw)
        result.intents.append(intent)
    return result
```

### 9. engine.py 修改

```python
# agent/security/command_interception/engine.py:34 — analyze_command 改调 ExecPolicy

def analyze_command(command: str, ctx: CommandContext) -> DecisionResult:
    parse = _parse(command, ctx)
    # 新增:先跑 6 阶段 bash 验证管线
    from agent.security.exec_policy.bash_pipeline import validate
    from agent.security.exec_policy.engine import get_exec_policy
    for intent in parse.intents:
        pipeline_result = validate(intent, ctx.mode)
        if pipeline_result.result == "block":
            return DecisionResult(decision=Decision.FORBIDDEN, ...)
        if pipeline_result.result == "warn":
            # 记录警告但不阻止
            ...
    # 新增:ExecPolicy AST 模式匹配(替代 argv 前缀)
    policy = get_exec_policy()
    for intent in parse.intents:
        decision = policy.match(intent)
        if decision != Decision.ALLOW:
            return DecisionResult(decision=decision, ...)
    # 保留:现有 heuristics 作为 fallback
    findings = _suspicious_findings(parse)
    ...
```

---

## 实现步骤

### Step 1: 创建 exec_policy/ 骨架
- [ ] `mkdir agent/security/exec_policy/`
- [ ] `__init__.py` 导出 `ExecPolicy` / `CommandIntent` / `CommandPattern` / `PolicyRule` / `validate`

### Step 2: 实现 ast.py
- [ ] `CommandIntentClass` enum(8 值)
- [ ] `Redirect` dataclass
- [ ] `CommandIntent` dataclass
- [ ] `from_argv(argv, raw)` — 从 shlex argv 构建 AST(env/command/subcommand/args/flags/pipes/redirects)

### Step 3: 实现 matcher.py
- [ ] `CommandPattern` dataclass(command/subcommand/args_any/args_exact/flags_required/flags_forbidden/pipe_to)
- [ ] `match(pattern, intent)` — 6 条匹配规则

### Step 4: 实现 bash_pipeline.py
- [ ] `ValidationResult` enum(ALLOW/BLOCK/WARN)
- [ ] `PipelineOutput` dataclass
- [ ] `validate(intent, mode)` — 6 阶段管线
- [ ] `_validate_read_only` — 硬化允许列表 + git read-only 子命令集
- [ ] `_validate_destructive` — rm -rf / dd / mkfs / shred → WARN
- [ ] `_validate_mode` — 意图分类与 mode 不匹配 → BLOCK
- [ ] `_validate_sed` — w/e 标志 → BLOCK
- [ ] `_validate_path` — `../` / `/etc/` / `/proc/` → BLOCK
- [ ] `_validate_semantics` — 分类到 intent.intent_class
- [ ] `_classify(intent)` — 命令意图分类

### Step 5: 实现 engine.py
- [ ] `PolicyRule` dataclass(name/pattern/decision/rationale/sandbox_level/priority)
- [ ] `ExecPolicy` 类(`match()` / `has_full_access()` / `add_amendment()` / `set_full_access()`)
- [ ] 内置规则集(git read-only ALLOW / git push PROMPT / rm -rf WARN / curl NETWORK PROMPT…)

### Step 6: 实现 sandbox_migration.py + amendments.py
- [ ] `decision_to_sandbox_level()` 映射
- [ ] `create_amendment()` 工厂函数

### Step 7: 修改现有 command_interception
- [ ] `types.py:13` — Decision 加 WARN
- [ ] `parser.py` — ParseResult 加 intents 字段;`parse()` 构建 CommandIntent
- [ ] `engine.py:34` — `analyze_command()` 先跑 bash_pipeline 再跑 ExecPolicy.match(),heuristics 作 fallback

### Step 8: config 注册
- [ ] `config/features/agent_side/exec_policy.py` — ExecPolicyConfig TypedDict(rules/default_decision/full_access_mode/enabled)
- [ ] `config/features/__init__.py` — 注册

### Step 9: 接入 G1 Guardian
- [ ] G1 `decision.py` 的 `decide_approval()` 调 `ExecPolicy.has_full_access(action)`
- [ ] G1 `APPROVED_POLICY_AMENDMENT` → `ExecPolicy.add_amendment(create_amendment(...))`

---

## 测试

### test_ast.py
- [ ] `from_argv(["git", "push", "origin", "main"])` → command="git", subcommand="push", args=("origin", "main")
- [ ] `from_argv(["python", "-m", "pytest", "-v"])` → flags={"m": "pytest", "v": True}
- [ ] `from_argv(["KEY=val", "cmd"])` → env_assignments={"KEY": "val"}
- [ ] `from_argv(["ls", "|", "grep", "foo"])` → pipes=[CommandIntent(command="grep", args=("foo",))]
- [ ] `from_argv(["echo", "hi", ">", "out.txt"])` → redirects=[Redirect(fd="stdout", target="out.txt")]

### test_matcher.py
- [ ] `CommandPattern(command="git")` matches intent("git", subcommand="push")
- [ ] `CommandPattern(command="git", subcommand="push")` 不匹配 intent("git", subcommand="pull")
- [ ] `CommandPattern(flags_required={"f"})` 不匹配 intent 无 -f
- [ ] `CommandPattern(flags_forbidden={"r"})` 不匹配 intent 有 -r
- [ ] `CommandPattern(pipe_to="grep")` 匹配 intent 有 pipe 到 grep

### test_bash_pipeline.py
- [ ] read_only mode + `rm` → BLOCK(stage=readOnlyValidation)
- [ ] read_only mode + `git status` → ALLOW
- [ ] read_only mode + `git push` → BLOCK(stage=readOnlyValidation)
- [ ] `rm -rf /` → WARN(stage=destructiveCommandWarning)
- [ ] `dd if=/dev/zero` → WARN
- [ ] `sed 'w /tmp/x'` → BLOCK(stage=sedValidation)
- [ ] `cat /etc/passwd` → BLOCK(stage=pathValidation)
- [ ] `ls` → ALLOW(all_passed)

### test_engine.py
- [ ] 内置规则 `git status` → ALLOW
- [ ] 内置规则 `git push` → PROMPT
- [ ] 未知命令 → PROMPT(默认)
- [ ] amendment 优先于静态规则
- [ ] `has_full_access()` 在 set_full_access(True) 后返回 True

### test_sandbox_migration.py
- [ ] ALLOW → None
- [ ] PROMPT → "workspace_write"
- [ ] FORBIDDEN → None

### FSM 矩阵(`-m fsm`)
- [ ] command × mode × flags × pipe_target × expected_validation_result × expected_decision
