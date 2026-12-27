"""Scope x approval-mode policy matrix."""

from __future__ import annotations

import pytest

from agent.security.command_interception import CommandContext, Decision, RiskTier, evaluate_command

pytestmark = [pytest.mark.unit]


def _ctx(scope="main", mode="smart", **kw):
    return CommandContext(scope=scope, approval_mode=mode, **kw)


HARD = "dd of=/dev/sda if=/dev/zero"
CRITICAL = "git push --force origin main"
NORMAL = "pip install requests"
SUSPICIOUS = "echo $(whoami)"
SAFE = "ls -la"


@pytest.mark.parametrize(
    "ctx",
    [
        _ctx(),
        _ctx(mode="manual"),
        _ctx(mode="off"),
        _ctx(mode="confirm_all"),
        _ctx(scope="subagent"),
        _ctx(scope="subagent", inherited_yolo=True),
        _ctx(scope="background", mode="off"),
    ],
)
def test_hardline_is_forbidden_everywhere(ctx):
    result = evaluate_command(HARD, ctx)
    assert result.decision == Decision.FORBIDDEN
    assert result.risk == RiskTier.HARDLINE
    assert result.bypass_sandbox is False


@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        (_ctx(), Decision.PROMPT),
        (_ctx(mode="manual"), Decision.PROMPT),
        (_ctx(mode="off"), Decision.ALLOW),
        (_ctx(mode="confirm_all"), Decision.PROMPT),
        (_ctx(scope="subagent"), Decision.FORBIDDEN),
        (_ctx(scope="subagent", inherited_yolo=True), Decision.ALLOW),
        (_ctx(scope="subagent", mode="off"), Decision.ALLOW),
    ],
)
def test_critical_matrix(ctx, expected):
    result = evaluate_command(CRITICAL, ctx)
    assert result.decision == expected
    assert result.risk == RiskTier.CRITICAL
    assert result.bypass_sandbox is False


@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        (_ctx(), Decision.PROMPT),
        (_ctx(mode="manual"), Decision.PROMPT),
        (_ctx(mode="off"), Decision.ALLOW),
        (_ctx(mode="confirm_all"), Decision.PROMPT),
        (_ctx(scope="subagent"), Decision.ALLOW),
        (_ctx(scope="subagent", mode="off"), Decision.ALLOW),
    ],
)
def test_normal_existing_approval_is_preserved(ctx, expected):
    assert evaluate_command(NORMAL, ctx).decision == expected


@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        (_ctx(), Decision.PROMPT_USER),
        (_ctx(mode="manual"), Decision.PROMPT_USER),
        (_ctx(mode="off"), Decision.ALLOW),
        (_ctx(mode="confirm_all"), Decision.PROMPT_USER),
        (_ctx(scope="subagent"), Decision.FORBIDDEN),
        (_ctx(scope="subagent", inherited_yolo=True), Decision.ALLOW),
    ],
)
def test_suspicious_matrix(ctx, expected):
    result = evaluate_command(SUSPICIOUS, ctx)
    assert result.decision == expected
    assert result.suspicious is True


@pytest.mark.parametrize("scope", ["main", "subagent", "background"])
def test_unmatched_command_is_sandbox_first_allow(scope):
    result = evaluate_command(SAFE, _ctx(scope=scope))
    assert result.decision == Decision.ALLOW
    assert result.bypass_sandbox is False
