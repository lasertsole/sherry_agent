# G14-G16 — Lane 编排策略引擎 + Green Contract + Trust Resolver

> 优先级: P2 | 本文合并 3 个独立子项

---

## G14 — Lane 编排策略引擎

### Before(现状)

**`runtime/lane/core.py:33`** — LaneType + Lane:
```python
class LaneType(StrEnum):
    MAIN = "main"
    SUBAGENT = "subagent"
    BACKGROUND_REVIEW = "background_review"
    NESTED = "nested"

class Lane:
    # 并发槽位管理(acquire/release/drain)
    # 无 merge/retry/escalation 策略决策
```

**当前行为**: lane 只管并发槽位(max_concurrent + acquire + release + drain),无 CI/CD lane 的 merge/retry/escalation/rebase/block 策略决策。无条件组合(And/Or),无 ApprovalToken 条件。

### After(目标态)

#### 新增文件

```
agent/policy/
  ├─ __init__.py
  ├─ engine.py        ← PolicyEngine
  ├─ conditions.py    ← PolicyCondition enum + And/Or
  ├─ actions.py       ← PolicyAction enum + 执行器
  └─ context.py       ← PolicyContext
```

#### 详细设计

```python
# agent/policy/conditions.py

from enum import StrEnum
from dataclasses import dataclass
from typing import Union

@dataclass(frozen=True)
class PolicyCondition:
    """策略条件(可组合)。"""
    kind: str           # "green_at" / "stale_branch" / "lane_completed" / ...
    params: dict = None

    @staticmethod
    def and_(*conditions: "PolicyCondition") -> "PolicyCondition":
        return PolicyCondition(kind="and", params={"children": conditions})

    @staticmethod
    def or_(*conditions: "PolicyCondition") -> "PolicyCondition":
        return PolicyCondition(kind="or", params={"children": conditions})

# 内置条件
GREEN_AT = lambda level: PolicyCondition("green_at", {"level": level})
STALE_BRANCH = PolicyCondition("stale_branch")
LANE_COMPLETED = PolicyCondition("lane_completed")
LANE_RECONCILED = PolicyCondition("lane_reconciled")
REVIEW_PASSED = PolicyCondition("review_passed")
SCOPED_DIFF = PolicyCondition("scoped_diff")
TIMED_OUT = PolicyCondition("timed_out")
RETRY_AVAILABLE = PolicyCondition("retry_available")
REBASE_REQUIRED = PolicyCondition("rebase_required")
APPROVAL_TOKEN_PRESENT = lambda scope: PolicyCondition("approval_token_present", {"scope": scope})
APPROVAL_TOKEN_MISSING = lambda scope: PolicyCondition("approval_token_missing", {"scope": scope})
STARTUP_BLOCKED = PolicyCondition("startup_blocked")
STALE_CLEANUP_REQUIRED = PolicyCondition("stale_cleanup_required")
```

```python
# agent/policy/actions.py

from enum import StrEnum

class PolicyAction(StrEnum):
    MERGE_TO_DEV = "merge_to_dev"
    MERGE_FORWARD = "merge_forward"
    RECOVER_ONCE = "recover_once"
    RETRY = "retry"
    REBASE = "rebase"
    ESCALATE = "escalate"
    CLOSEOUT_LANE = "closeout_lane"
    CLEANUP_SESSION = "cleanup_session"
    CLEANUP_STALE = "cleanup_stale"
    RECONCILE = "reconcile"
    NOTIFY = "notify"
    REQUIRE_APPROVAL_TOKEN = "require_approval_token"
    BLOCK = "block"
    CHAIN = "chain"          # 执行多个动作
```

```python
# agent/policy/engine.py

from dataclasses import dataclass, field

@dataclass(frozen=True)
class PolicyRule:
    name: str
    condition: PolicyCondition
    action: PolicyAction
    priority: int = 100        # 低=先匹配

@dataclass
class PolicyContext:
    """评估上下文(聚合各状态)。"""
    lane_state: dict           # lane 完成/未完成/在途
    merge_state: dict          # 分支状态(base ahead/behind/stale)
    review_state: dict         # 审查状态(passed/failed/pending)
    token_state: dict          # approval token 存在/缺失
    green_state: dict          # green contract 级别
    retry_state: dict          # 重试可用/已用完

class PolicyEngine:
    """策略引擎:评估条件 → 触发动作。"""

    def __init__(self, rules: list[PolicyRule]):
        self._rules = sorted(rules, key=lambda r: r.priority)

    def evaluate(self, ctx: PolicyContext) -> list[PolicyAction]:
        """评估所有匹配规则,返回按序触发的动作列表。"""
        actions = []
        for rule in self._rules:
            if self._evaluate_condition(rule.condition, ctx):
                actions.append(rule.action)
        return actions

    def _evaluate_condition(self, cond: PolicyCondition, ctx: PolicyContext) -> bool:
        """递归评估条件(含 And/Or 组合)。"""
        if cond.kind == "and":
            return all(self._evaluate_condition(c, ctx)
                       for c in cond.params["children"])
        if cond.kind == "or":
            return any(self._evaluate_condition(c, ctx)
                       for c in cond.params["children"])
        # 原子条件:从 ctx 查状态
        return self._check_atom(cond, ctx)

    def _check_atom(self, cond: PolicyCondition, ctx: PolicyContext) -> bool:
        """检查原子条件。"""
        if cond.kind == "green_at":
            return ctx.green_state.get("level", "") >= cond.params["level"]
        if cond.kind == "lane_completed":
            return ctx.lane_state.get("completed", False)
        if cond.kind == "approval_token_present":
            # 从 G11 ApprovalTokenLedger 查
            from agent.middlewares.humanInTheLoop.approval_tokens import get_ledger
            ledger = get_ledger(ctx.lane_state.get("session_id", ""))
            scope = cond.params["scope"]
            return ledger.verify(scope, executor=ctx.lane_state.get("executor", ""),
                                 auth_version=ctx.lane_state.get("auth_version", 0))
        # ... 其他条件 ...
        return False
```

#### 接入点
- fleet cell lane 完成事件 → PolicyEngine.evaluate() → 动作(merge/retry/escalate/block)
- 依赖: G11(approval token 是条件:ApprovalTokenPresent/Missing)

#### 测试
- [ ] 规则按 priority 排序;全匹配按序触发
- [ ] And/Or 组合
- [ ] 12+ 条件评估(green_at/lane_completed/approval_token_present/…)
- [ ] 13+ 动作返回
- [ ] FSM: condition × ctx_state × expected_actions

---

## G15 — Green Contract 合并就绪契约

### Before(现状)

sherry 无合并就绪契约。lane 完成后直接 merge,无测试已跑/基分支非陈旧/恢复已尝试三项证据要求。无已知 flake 阻止。

### After(目标态)

#### 新增文件

```python
# agent/policy/green_contract.py

from enum import StrEnum
from dataclasses import dataclass

class GreenLevel(StrEnum):
    STANDARD = "standard"
    STRICT = "strict"

class GreenContractRequirement(StrEnum):
    TEST_COMMAND_PROVENANCE = "test_command_provenance"
    BASE_BRANCH_FRESHNESS = "base_branch_freshness"
    RECOVERY_ATTEMPT_CONTEXT = "recovery_attempt_context"

@dataclass
class GreenEvidence:
    tests_passed: bool
    test_command: str | None = None
    base_branch_fresh: bool = False
    base_branch_ahead: int = 0
    recovery_attempted: bool = False
    known_flake: bool = False

@dataclass
class MergeReadiness:
    ready: bool
    blocking_requirements: list[str] = None
    message: str = ""

class GreenContract:
    """合并就绪契约。"""

    REQUIREMENTS = {
        GreenLevel.STANDARD: [
            GreenContractRequirement.TEST_COMMAND_PROVENANCE,
            GreenContractRequirement.BASE_BRANCH_FRESHNESS,
        ],
        GreenLevel.STRICT: [
            GreenContractRequirement.TEST_COMMAND_PROVENANCE,
            GreenContractRequirement.BASE_BRANCH_FRESHNESS,
            GreenContractRequirement.RECOVERY_ATTEMPT_CONTEXT,
        ],
    }

    def merge_ready(self, evidence: GreenEvidence,
                    level: GreenLevel = GreenLevel.STANDARD) -> MergeReadiness:
        """检查合并就绪。"""
        required = self.REQUIREMENTS[level]
        blocking = []
        for req in required:
            if req == GreenContractRequirement.TEST_COMMAND_PROVENANCE:
                if not evidence.tests_passed:
                    blocking.append("tests_not_passed")
            elif req == GreenContractRequirement.BASE_BRANCH_FRESHNESS:
                if not evidence.base_branch_fresh:
                    blocking.append(f"base_branch_stale(ahead={evidence.base_branch_ahead})")
            elif req == GreenContractRequirement.RECOVERY_ATTEMPT_CONTEXT:
                if not evidence.recovery_attempted:
                    blocking.append("recovery_not_attempted")
        # known flake 阻止
        if evidence.known_flake:
            blocking.append("known_flake_detected")
        ready = len(blocking) == 0
        return MergeReadiness(ready=ready, blocking_requirements=blocking,
                             message="all checks passed" if ready else "; ".join(blocking))
```

#### 接入: G14 PolicyEngine 的 `GreenAt{level}` 条件调 `GreenContract.merge_ready()`

#### 测试
- [ ] standard: tests + base_fresh → ready;缺 tests → blocking
- [ ] strict: tests + base_fresh + recovery → ready;缺 recovery → blocking
- [ ] known_flake → blocking(即使其他全过)
- [ ] FSM: level × evidence × expected_ready

---

## G16 — Trust Resolver 工作区信任门

### Before(现状)

**`client/app/components/OnboardingDialog.vue`** — 前端首次运行对话框(非路径级 trust resolver)。后端无工作区信任判断。无 allowlist/denylist + glob 匹配。

### After(目标态)

#### 新增文件

```python
# agent/security/trust_resolver.py

from enum import StrEnum
from pathlib import Path
from dataclasses import dataclass, field
import fnmatch, subprocess

class TrustDecision(StrEnum):
    NOT_REQUIRED = "not_required"
    AUTO_TRUST = "auto_trust"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"

@dataclass
class TrustAllowlistEntry:
    pattern: str               # glob 模式
    worktree_subpattern: str | None = None  # 子模式(worktree 路径)
    reason: str = ""

@dataclass
class TrustConfig:
    allowlisted: list[TrustAllowlistEntry] = field(default_factory=list)
    denied: list[Path] = field(default_factory=list)

class TrustResolver:
    """工作区信任门:首次打开工作区时决定是否可信。"""

    def __init__(self, config: TrustConfig):
        self._config = config

    def resolve(self, workspace_path: Path) -> TrustDecision:
        """解析工作区信任状态。"""
        path_str = str(workspace_path.resolve())

        # 1. denylist 优先
        for denied in self._config.denied:
            if path_str == str(denied.resolve()):
                return TrustDecision.DENY

        # 2. allowlist glob 匹配
        for entry in self._config.allowlisted:
            if self._match_entry(entry, path_str):
                return TrustDecision.AUTO_TRUST

        # 3. 否则 → 需审批
        return TrustDecision.REQUIRE_APPROVAL

    def _match_entry(self, entry: TrustAllowlistEntry, path: str) -> bool:
        """glob 匹配(支持 * ? 递归)。"""
        if fnmatch.fnmatch(path, entry.pattern):
            if entry.worktree_subpattern:
                # 检查 worktree 子模式
                return fnmatch.fnmatch(path, entry.worktree_subpattern)
            return True
        return False

def extract_repo_name(workspace_path: Path) -> str | None:
    """用 git rev-parse --show-toplevel 定位仓库根(非遍历祖先)。"""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(workspace_path), capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return None
```

#### 接入点
- 首次打开工作区时调 `TrustResolver.resolve()`;REQUIRE_APPROVAL → HITL 审批
- 与 G9 权限阶梯互补:trust 决定"工作区是否可信",权限阶梯决定"可信工作区内允许什么"

#### config

```python
# config/features/infra_side/trust_resolver.py
class TrustResolverConfig(TypedDict, total=False):
    enabled: bool
    allowlisted: list[dict]     # [{"pattern": "/home/user/*", "reason": "user home"}]
    denied: list[str]
    auto_trust_new: bool        # 新工作区自动信任(默认 False)

TRUST_RESOLVER: TrustResolverConfig = {
    "enabled": False,
    "allowlisted": [],
    "denied": [],
    "auto_trust_new": False,
}
```

#### 测试
- [ ] allowlist glob 匹配 → AUTO_TRUST
- [ ] denylist 优先 → DENY(即使在 allowlist 中)
- [ ] 无匹配 → REQUIRE_APPROVAL
- [ ] glob * ? 递归匹配
- [ ] extract_repo_name 用 git rev-parse
- [ ] FSM: path × allowlisted × denied × expected
