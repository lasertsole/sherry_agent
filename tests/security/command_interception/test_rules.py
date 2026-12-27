"""User-level JSON prefix rules: schema, precedence, cache, fail-open."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.security.command_interception import (
    CommandContext,
    Decision,
    clear_rules_cache,
    evaluate_command,
    load_rules,
    validate_rules_payload,
)
from agent.security.command_interception.rules import RuleMatch
from agent.security.command_interception import rules as rules_mod

pytestmark = [pytest.mark.unit]


def _write(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _rules(*rules):
    return {"version": 1, "rules": list(rules)}


def test_valid_rules_load_and_validate():
    payload = _rules(
        {
            "id": "allow-pip",
            "pattern": ["pip", "install"],
            "decision": "allow",
            "justification": "local dev installs",
        },
        {
            "id": "forbid-force",
            "pattern": ["git", "push", {"alts": ["--force", "-f"]}],
            "decision": "forbidden",
        },
    )
    rules = validate_rules_payload(payload)
    assert [r.id for r in rules] == ["allow-pip", "forbid-force"]
    assert rules[1].pattern[2] == ("--force", "-f")


@pytest.mark.parametrize(
    "payload",
    [
        {"version": 2, "rules": []},
        {"version": 1, "rules": "nope"},
        {"version": 1, "rules": [{"id": "", "pattern": ["ls"], "decision": "allow"}]},
        {"version": 1, "rules": [{"id": "a", "pattern": [], "decision": "allow"}]},
        {"version": 1, "rules": [{"id": "a", "pattern": ["ls"], "decision": "maybe"}]},
        {"version": 1, "rules": [{"id": "a", "pattern": [{"alts": []}], "decision": "allow"}]},
        {
            "version": 1,
            "rules": [{"id": "a", "pattern": ["ls"], "decision": "allow", "platform": "mac"}],
        },
        {
            "version": 1,
            "rules": [
                {"id": "dup", "pattern": ["ls"], "decision": "allow"},
                {"id": "dup", "pattern": ["pwd"], "decision": "allow"},
            ],
        },
    ],
)
def test_invalid_rules_payload_is_rejected(payload):
    with pytest.raises(ValueError):
        validate_rules_payload(payload)


def test_malformed_file_disables_rule_layer_only(tmp_path, monkeypatch):
    path = tmp_path / "rules.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(path))
    clear_rules_cache()

    assert load_rules() == ()
    # Hardline and builtin heuristics are unaffected.
    assert evaluate_command("rm -rf /").decision == Decision.FORBIDDEN
    assert evaluate_command("pip install requests").decision == Decision.PROMPT


def test_user_allow_rule_lifts_normal_prompt(tmp_path, monkeypatch):
    path = _write(
        tmp_path / "rules.json",
        _rules({"id": "allow-pip", "pattern": ["pip", "install"], "decision": "allow"}),
    )
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(path))
    clear_rules_cache()

    result = evaluate_command("pip install requests")
    assert result.decision == Decision.ALLOW
    assert result.rule_id == "allow-pip"
    assert result.rule_source == "user"
    assert result.bypass_sandbox is False


def test_user_allow_rule_cannot_lift_critical_or_hardline(tmp_path, monkeypatch):
    path = _write(
        tmp_path / "rules.json",
        _rules(
            {"id": "allow-anything", "pattern": ["git"], "decision": "allow"},
            {"id": "allow-rm", "pattern": ["rm"], "decision": "allow"},
        ),
    )
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(path))
    clear_rules_cache()

    critical = evaluate_command("git push --force origin main")
    assert critical.decision == Decision.PROMPT
    assert critical.risk.value == "critical"
    hard = evaluate_command("rm -rf /")
    assert hard.decision == Decision.FORBIDDEN
    assert hard.risk.value == "hardline"


def test_user_forbidden_rule_wins_in_every_mode_and_scope(tmp_path, monkeypatch):
    path = _write(
        tmp_path / "rules.json",
        _rules({"id": "no-ls", "pattern": ["ls"], "decision": "forbidden"}),
    )
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(path))
    clear_rules_cache()

    result = evaluate_command("ls -la", CommandContext(approval_mode="off"))
    assert result.decision == Decision.FORBIDDEN
    assert result.rule_id == "no-ls"
    assert (
        evaluate_command("ls -la", CommandContext(scope="subagent")).decision == Decision.FORBIDDEN
    )


def test_user_prompt_rule_creates_prompt(tmp_path, monkeypatch):
    path = _write(
        tmp_path / "rules.json",
        _rules({"id": "ask-echo", "pattern": ["echo", "secret"], "decision": "prompt"}),
    )
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(path))
    clear_rules_cache()

    result = evaluate_command("echo secret hi")
    assert result.decision == Decision.PROMPT
    assert result.rule_id == "ask-echo"


def test_rule_platform_and_casefold_on_windows(tmp_path, monkeypatch):
    path = _write(
        tmp_path / "rules.json",
        _rules(
            {
                "id": "win-forbid",
                "pattern": ["Curl"],
                "decision": "forbidden",
                "platform": "windows",
            },
            {
                "id": "posix-allow",
                "pattern": ["pip", "install"],
                "decision": "allow",
                "platform": "posix",
            },
        ),
    )
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(path))
    clear_rules_cache()

    assert evaluate_command("curl x", CommandContext()).decision == Decision.ALLOW
    win = evaluate_command("CURL x", CommandContext(platform="windows", shell="cmd"))
    assert win.decision == Decision.FORBIDDEN and win.rule_id == "win-forbid"
    assert evaluate_command("pip install x").decision == Decision.ALLOW


def test_rules_cache_reloads_when_file_changes(tmp_path, monkeypatch):
    path = _write(
        tmp_path / "rules.json",
        _rules({"id": "allow-pip", "pattern": ["pip", "install"], "decision": "allow"}),
    )
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(path))
    clear_rules_cache()
    assert evaluate_command("pip install requests").decision == Decision.ALLOW

    path.write_text(
        json.dumps(
            _rules({"id": "forbid-pip", "pattern": ["pip", "install"], "decision": "forbidden"})
        ),
        encoding="utf-8",
    )
    clear_rules_cache()
    result = evaluate_command("pip install requests")
    assert result.decision == Decision.FORBIDDEN


def test_mixed_segments_need_all_prompts_lifted(tmp_path, monkeypatch):
    path = _write(
        tmp_path / "rules.json",
        _rules({"id": "allow-pip", "pattern": ["pip", "install"], "decision": "allow"}),
    )
    monkeypatch.setenv("SHERRY_COMMAND_RULES_PATH", str(path))
    clear_rules_cache()

    assert evaluate_command("pip install x").decision == Decision.ALLOW
    mixed = evaluate_command("pip install x && npm publish")
    assert mixed.decision == Decision.PROMPT


def test_match_rule_helper_returns_segment_index():
    rules = validate_rules_payload(_rules({"id": "a", "pattern": ["ls"], "decision": "allow"}))
    from agent.security.command_interception.parser import parse_command

    parse = parse_command("echo hi && ls -la")
    matches = [
        RuleMatch(rule=r, segment_index=1)
        for r in rules
        if rules_mod.rule_matches_argv(r, parse.segments[1].argv, CommandContext())
    ]
    assert matches[0].segment_index == 1
