"""User-level JSON prefix rules for command interception.

Only one user-owned file is read: ``SRC_DIR/data/command_rules.json`` (or
``SHERRY_COMMAND_RULES_PATH``).  Project directories are never consulted:
Sherry has no project-trust model, and a cloned repository must not be able to
authorize the agent.  A malformed file disables the rule layer only; builtin
hardline and heuristics stay intact.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from .parser import ParseResult
from .types import CommandContext, Decision

MAX_RULES = 500
VALID_DECISIONS = {
    "allow": Decision.ALLOW,
    "prompt": Decision.PROMPT,
    "forbidden": Decision.FORBIDDEN,
}
VALID_PLATFORMS = {"any", "posix", "windows"}

# path -> (mtime_ns, size, rules)
_CACHE: dict[str, tuple[int, int, tuple[CommandRule, ...]]] = {}


def clear_rules_cache() -> None:
    """Clear the compiled-rules cache (tests and rule edits)."""
    _CACHE.clear()


@dataclass(frozen=True)
class CommandRule:
    """One validated prefix rule."""

    id: str
    pattern: tuple[tuple[str, ...], ...]
    decision: Decision
    platform: str = "any"
    justification: str = ""


@dataclass(frozen=True)
class RuleMatch:
    """A rule matching one parsed segment."""

    rule: CommandRule
    segment_index: int


def _rules_path() -> Path:
    from config.path import resolve_command_rules_path

    return resolve_command_rules_path()


def _parse_pattern(raw: Any, rule_id: str) -> tuple[tuple[str, ...], ...]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"rule {rule_id!r}: pattern must be a non-empty list")
    out: list[tuple[str, ...]] = []
    for token in raw:
        if isinstance(token, str):
            if not token:
                raise ValueError(f"rule {rule_id!r}: empty pattern token")
            out.append((token,))
            continue
        if isinstance(token, dict) and set(token) == {"alts"}:
            alts = token["alts"]
            if (
                not isinstance(alts, list)
                or not alts
                or not all(isinstance(a, str) and a for a in alts)
            ):
                raise ValueError(f"rule {rule_id!r}: alts must be a non-empty list of strings")
            out.append(tuple(alts))
            continue
        raise ValueError(f"rule {rule_id!r}: bad pattern token {token!r}")
    return tuple(out)


def validate_rules_payload(payload: Any) -> tuple[CommandRule, ...]:
    """Validate a decoded JSON payload; raise ValueError on any schema error."""
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ValueError("command rules: expected object with version: 1")
    raw_rules = payload.get("rules")
    if not isinstance(raw_rules, list):
        raise ValueError("command rules: 'rules' must be a list")
    if len(raw_rules) > MAX_RULES:
        raise ValueError(f"command rules: too many rules ({len(raw_rules)} > {MAX_RULES})")
    seen_ids: set[str] = set()
    out: list[CommandRule] = []
    for raw in raw_rules:
        if not isinstance(raw, dict):
            raise ValueError("command rules: each rule must be an object")
        rule_id = raw.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise ValueError("command rules: rule id must be a non-empty string")
        if rule_id in seen_ids:
            raise ValueError(f"command rules: duplicate id {rule_id!r}")
        seen_ids.add(rule_id)
        if raw.get("kind", "prefix") != "prefix":
            raise ValueError(f"rule {rule_id!r}: unsupported kind {raw.get('kind')!r}")
        decision_raw = raw.get("decision")
        if decision_raw not in VALID_DECISIONS:
            raise ValueError(f"rule {rule_id!r}: decision must be allow|prompt|forbidden")
        platform = raw.get("platform", "any")
        if platform not in VALID_PLATFORMS:
            raise ValueError(f"rule {rule_id!r}: platform must be any|posix|windows")
        justification = raw.get("justification", "")
        if not isinstance(justification, str):
            raise ValueError(f"rule {rule_id!r}: justification must be a string")
        pattern = _parse_pattern(raw.get("pattern"), rule_id)
        out.append(
            CommandRule(
                id=rule_id,
                pattern=pattern,
                decision=VALID_DECISIONS[decision_raw],
                platform=platform,
                justification=justification,
            )
        )
    return tuple(out)


def load_rules() -> tuple[CommandRule, ...]:
    """Load and cache the user rule file; fail-open to ``()`` on any error."""
    try:
        path = _rules_path()
        key = str(path)
        try:
            st = path.stat()
        except FileNotFoundError:
            _CACHE.pop(key, None)
            return ()
        cached = _CACHE.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            rules = validate_rules_payload(payload)
        except Exception as exc:  # noqa: BLE001 - malformed file disables this layer only
            logger.warning("command rules: ignoring malformed {}: {}", path, exc)
            rules = ()
        _CACHE[key] = (st.st_mtime_ns, st.st_size, rules)
        return rules
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("command rules: load failed: {}", exc)
        return ()


def _token_eq(left: str, right: str, ctx: CommandContext) -> bool:
    if ctx.platform == "windows":
        return left.casefold() == right.casefold()
    return left == right


def rule_matches_argv(rule: CommandRule, argv: tuple[str, ...], ctx: CommandContext) -> bool:
    if len(argv) < len(rule.pattern):
        return False
    for idx, candidates in enumerate(rule.pattern):
        if not any(_token_eq(argv[idx], cand, ctx) for cand in candidates):
            return False
    return True


def match_rules(parse: ParseResult, ctx: CommandContext) -> list[RuleMatch]:
    """Return every (rule, segment) prefix match in file order."""
    rules = load_rules()
    if not rules:
        return []
    out: list[RuleMatch] = []
    for idx, seg in enumerate(parse.segments):
        if not seg.argv:
            continue
        for rule in rules:
            if rule.platform != "any" and rule.platform != ctx.platform:
                continue
            if rule_matches_argv(rule, seg.argv, ctx):
                out.append(RuleMatch(rule=rule, segment_index=idx))
    return out


def rules_path_for_display() -> str:
    """Path shown in errors/UI (never raises)."""
    try:
        return str(_rules_path())
    except Exception:  # noqa: BLE001
        return os.environ.get("SHERRY_COMMAND_RULES_PATH", "")
