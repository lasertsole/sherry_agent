"""Collect verification evidence and fact-check subagent handoffs.

Two consumers share this module:

* ``collect_evidence_summary`` feeds the LEDGER side of the completion gates:
  Gate C Phase 1 reconciles each step's handoff against the ledger rows (next
  to replay and FAIL / broken / stale rejection), and
  ``SubagentCompletionDrainMiddleware`` runs the same summary as its final
  programmatic check. The ledger is a live fact source there — not a legacy
  log, and nothing in this module removes it.
* The CompletionJudge uses ``verify_step_evidence`` to compare what a child
  CLAIMED (its handoff) against what actually happened (shadow-git dirty paths
  and the per-session trajectory). The evidence ledger is deliberately NOT a
  source there: the judge owns factual verification against the filesystem and
  tool-call history, while ledger reconciliation stays the gates' Phase 1.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from config.features import EVIDENCE_LEDGER

from agent.tools.pub_base.evidence_ledger import EvidenceLedger, derive_evidence_state
from agent.tools.pub_base.shadow_git import dirty_paths

_MAX_TRAJECTORY_EVENTS = 10_000

_VERIFY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "test": ("pytest", "unittest", "jest", "vitest", "mocha", "test"),
    "lint": ("ruff", "eslint", "flake8", "pylint", "clippy", "lint"),
    "build": ("cargo build", "webpack", "vite build", "compile", "build", "tsc"),
    "typecheck": ("basedpyright", "vue-tsc", "tsc --noEmit", "pyright", "typecheck"),
    "format": ("ruff format", "prettier", "rustfmt", "format"),
}
_ALL_VERIFY_KEYWORDS = tuple(
    dict.fromkeys(kw for values in _VERIFY_KEYWORDS.values() for kw in values)
)
_FILE_PATTERNS = (
    re.compile(
        r"\b(?:modified|created|deleted|updated|edited|changed|fixed|wrote|written|added|removed|patched|renamed|implemented|generated|hooked into)\s+(?:file\s+)?([\w./\\-]+\.[A-Za-z0-9]{1,8})(?![\w])",
        re.IGNORECASE,
    ),
)
_URL_PATTERN = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
_RISKY_CALL_PATTERN = re.compile(
    r"(?:\brm\s+-rf\b|\bgit\s+reset\s+--hard\b|\bpip(?:3)?\s+install\b|"
    r"\bnpm\s+(?:install|uninstall)\b|\byarn\s+add\b)",
    re.IGNORECASE,
)
_FAILED_BRANCH_KEYWORD_EXTRACTION = re.compile(
    r"\b("
    r"subprocess|Popen|os\.system|os\.popen|"
    r"pytest|unittest|jest|vitest|mocha|"
    r"regex|re\.compile|re\.match|re\.search|re|"
    r"requests|urllib|http|api|"
    r"shlex|markupsafe|flask|"
    r"open|write|read|"
    r"git|pip|npm|cargo|"
    r"json|yaml|toml|config|"
    r"ast|parser|visitor|node|"
    r"sql|execute|query|cursor|"
    r"render|template|markup|"
    r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*"
    r")",
    re.IGNORECASE,
)
_EXTERNAL_PATH_FRAGMENT = r"(?P<path>/[^\s\"']+|\.\./[^\s\"']+|[A-Za-z]:[\\/][^\s\"']+)"
_EXTERNAL_WRITE_PATTERNS = (
    re.compile(r">>?\s*[\"']?" + _EXTERNAL_PATH_FRAGMENT),
    re.compile(r"\b(?:cp|mv)\b.*\s+[\"']?" + _EXTERNAL_PATH_FRAGMENT),
    re.compile(r"\btee\s+[\"']?" + _EXTERNAL_PATH_FRAGMENT),
    re.compile(r"""open\s*\(\s*["'](?P<path>/[^"']+|\.\./[^"']+)["'][^)]*["']w"""),
)
_EXCLUDE_PREFIXES = ("/tmp/", "/var/tmp/", "/dev/")
# A child often describes an approach by its intent ("regex") while the tool
# call shows the concrete flag ("grep -P"). Keep the alias list tiny and
# explicit so it cannot turn generic prose into false evidence.
_FAILED_BRANCH_ALIASES = {"regex": ("grep -p", "pcre")}


def _stringify(value: Any) -> str:
    """Compact text form used by matchers and prompt rendering."""
    if isinstance(value, str):
        return value
    import json

    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def read_flow_evidence(flow_id: str, sessions: Iterable[str] | None = None) -> list[str]:
    """Files a flow touched, derived from its evidence rows (fail-open)."""
    rows = EvidenceLedger.read_for_flow(flow_id)
    if not rows:
        return []
    allowed = (
        {str(key).strip() for key in sessions if str(key).strip()} if sessions is not None else None
    )
    paths: list[str] = []
    for row in rows:
        if allowed is not None and str(row.get("session_id") or "") not in allowed:
            continue
        for value in row.get("modified_files") or []:
            path = str(value or "").strip()
            if path:
                paths.append(path)
        stale_path = str(row.get("file_path") or "").strip()
        if stale_path:
            paths.append(stale_path)
    limit = max(1, int(EVIDENCE_LEDGER["changed_paths_limit"]))
    return list(dict.fromkeys(paths))[:limit]


@dataclass(frozen=True)
class EvidenceState:
    """Structured classification of the rows behind ``collect_evidence_summary``.

    Gates read this instead of searching rendered command text, so a command
    that literally mentions ``FAIL`` or ``[stale]`` can never masquerade as a
    failed/stale verification row.
    """

    rows: int = 0
    has_failure: bool = False
    has_broken: bool = False
    has_stale: bool = False
    has_fresh_pass: bool = False

    def is_blocking(self) -> bool:
        """True when the rows should block completion.

        A failed or re-verified-broken row always blocks. A stale row blocks
        only when the flow has no current passing verification to supersede
        the historical invalidation; once fresh verification exists, old stale
        rows are advisory history, not a reason to deadlock the finish loop.
        """
        if self.has_failure or self.has_broken:
            return True
        return self.has_stale and not self.has_fresh_pass


def _read_evidence_groups(
    session_key: str | None = None,
    session_keys: Iterable[str] | None = None,
    flow_id: str | None = None,
) -> tuple[list[str], dict[str, list[dict]]]:
    """Read and group evidence rows for the summary and state views."""
    keys = [key for key in [session_key, *(session_keys or [])] if str(key or "").strip()]
    ordered = list(dict.fromkeys(str(key) for key in keys))
    flow_id = str(flow_id or "").strip()
    if not ordered and not flow_id:
        return [], {}

    grouped = EvidenceLedger.read_for_keys(ordered)
    if flow_id:
        by_flow = EvidenceLedger.read_for_flow(flow_id)
        grouped = {}
        for row in by_flow:
            grouped.setdefault(str(row.get("session_id") or ""), []).append(row)
        ordered = list(dict.fromkeys(str(row.get("session_id") or "") for row in by_flow))
    return ordered, grouped


def collect_evidence_state(
    session_key: str | None = None,
    session_keys: Iterable[str] | None = None,
    flow_id: str | None = None,
) -> EvidenceState | None:
    """Return structured status flags for the same rows the summary renders."""
    ordered, grouped = _read_evidence_groups(session_key, session_keys, flow_id)
    if not ordered:
        return None

    rows = 0
    has_failure = False
    has_broken = False
    has_stale = False
    has_fresh_pass = False
    for key in ordered:
        records = grouped.get(key) or []
        for index, row in enumerate(records):
            if row.get("event"):
                continue
            rows += 1
            status = str(row.get("status") or "unknown")
            if status == "failed":
                has_failure = True
            broken, stale = derive_evidence_state(records, index)
            has_broken = has_broken or broken
            has_stale = has_stale or stale
            if status == "passed" and not broken and not stale:
                has_fresh_pass = True
    if rows == 0:
        return None
    return EvidenceState(
        rows=rows,
        has_failure=has_failure,
        has_broken=has_broken,
        has_stale=has_stale,
        has_fresh_pass=has_fresh_pass,
    )


def collect_evidence_summary(
    session_key: str | None = None,
    session_keys: Iterable[str] | None = None,
    flow_id: str | None = None,
) -> str | None:
    """Build a human-readable evidence summary for the judge prompt.

    Scope by ONE key (``session_key``) or by several (``session_keys``). A
    flow-scoped read uses ``flow_id`` ONLY and never widens to unrelated
    sessions. Rows are grouped per session in one pass so staleness derivation
    remains scoped to the same session.
    """
    ordered, grouped = _read_evidence_groups(session_key, session_keys, flow_id)
    if not ordered:
        return None

    lines: list[str] = []
    for key in ordered:
        records = grouped.get(key)
        if not records:
            continue
        for index, row in enumerate(records):
            if row.get("event"):
                continue
            status = row.get("status", "unknown")
            icon = "pass" if status == "passed" else "FAIL" if status == "failed" else "?"
            broken, stale = derive_evidence_state(records, index)
            tag = " [broken]" if broken else " [stale]" if stale else ""
            lines.append(
                f"  [{icon}] {row.get('kind', 'unknown')}: `{row.get('command', '')}`{tag}"
            )
    return "\n".join(lines) or None


# ---------------------------------------------------------------------------
# Handoff fact checking (CompletionJudge)
# ---------------------------------------------------------------------------


def _normalize_success_steps(raw: Any) -> list[str]:
    """Accept both free-text and the current dict-shaped ``success_steps``."""
    if not isinstance(raw, list):
        return []
    claims: list[str] = []
    for item in raw:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            parts = [
                str(item.get(key) or "").strip() for key in ("step", "tool", "params", "outcome")
            ]
            text = " | ".join(part for part in parts if part)
        else:
            text = str(item).strip()
        if text:
            claims.append(text)
    return claims


def extract_file_claims(success_steps: list[str]) -> list[str]:
    """File paths a child explicitly says it modified/created.

    Paths merely read, inspected, searched, referenced in params, or described
    as absent are NOT modification claims; treating them as dirty-path
    requirements produced false CompletionJudge contradictions (e.g. a
    read-only ``README.md`` / ``popular_actions.js`` mention).
    """
    claims: list[str] = []
    for step in success_steps:
        for pattern in _FILE_PATTERNS:
            claims.extend(match.strip() for match in pattern.findall(step))
    # A dotted Python symbol such as ``Metrics.note_suppression`` is not a
    # file path: require a short alphanumeric extension (or a directory
    # separator, already accepted by the pattern).
    claims = [
        claim
        for claim in claims
        if "/" in claim or "\\" in claim or re.fullmatch(r"[^\\/]+\.[A-Za-z0-9]{1,8}", claim)
    ]
    return list(dict.fromkeys(claims))


def extract_verification_claims(success_steps: list[str]) -> list[str]:
    """Verification commands a child says it ran."""
    claims: list[str] = []
    for step in success_steps:
        lowered = step.lower()
        if any(keyword in lowered for keyword in _ALL_VERIFY_KEYWORDS):
            claims.append(step)
    return list(dict.fromkeys(claims))


def extract_source_claims(success_steps: list[str]) -> list[str]:
    """URLs a child says it fetched."""
    claims: list[str] = []
    for step in success_steps:
        claims.extend(match.strip() for match in _URL_PATTERN.findall(step))
    return list(dict.fromkeys(claims))


def verification_claims_from_handoff(handoff: dict | None) -> list[str]:
    """Verification claims from a child's handoff, normalised to text."""
    if not isinstance(handoff, dict):
        return []
    steps = _normalize_success_steps(handoff.get("success_steps"))
    return [claim for claim in steps if extract_verification_claims([claim])]


def find_matching_evidence(claim: str, evidence_rows: list[dict]) -> dict | None:
    """Find the ledger row backing a verification claim, if any.

    A missing match is a soft warning (command spellings differ); a matched
    row with status ``failed`` is a hard contradiction and Gate C rejects it.
    """
    lowered = claim.lower()
    for row in evidence_rows:
        if row.get("event"):
            continue
        command = str(row.get("command") or "").lower()
        if not command:
            continue
        keywords = _VERIFY_KEYWORDS.get(str(row.get("kind") or ""), _ALL_VERIFY_KEYWORDS)
        if any(keyword in lowered and keyword in command for keyword in keywords):
            return row
    return None


async def _read_tool_calls(session_id: str, *, turn_id: str | None = None) -> list[dict[str, Any]]:
    """``tool_start`` events from the session trajectory (fail-open).

    ``turn_id`` (the run id on a chain session) isolates one step's tool calls
    from earlier steps' history in the same session.
    """
    if not session_id:
        return []
    try:
        # agent/** must not import server/**; the server assembly registers the
        # trajectory reader as a runtime hook.
        from runtime import hooks

        reader = hooks.resolve(hooks.READ_TRAJECTORY)
        if reader is None:
            return []
        events = await reader(session_id, limit=_MAX_TRAJECTORY_EVENTS)
    except Exception:
        logger.debug(
            "Evidence verification: trajectory read failed for {}",
            session_id,
            exc_info=True,
        )
        return []
    calls: list[dict[str, Any]] = []
    for event in events or []:
        if not isinstance(event, dict) or event.get("kind") != "tool_start":
            continue
        if turn_id and str(event.get("turn_id") or "") != str(turn_id):
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        calls.append(
            {
                "tool_name": str(payload.get("tool_name") or ""),
                "args": payload.get("args") or {},
                "seq": int(event.get("seq") or 0),
            }
        )
    calls.sort(key=lambda call: int(call["seq"]))
    return calls


def _path_matches(path: str, candidates: Iterable[str]) -> bool:
    """Exact, basename or suffix match between a claimed path and a dirty path."""
    target = str(path or "").strip().lstrip("./")
    if not target:
        return False
    target_name = target.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    for candidate in candidates:
        value = str(candidate or "").strip().lstrip("./")
        if not value:
            continue
        if target == value or value.endswith(f"/{target}") or target.endswith(f"/{value}"):
            return True
        candidate_name = value.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if target_name and target_name == candidate_name:
            return True
    return False


def _basename_in_text(path: str, text: str) -> bool:
    """Whether a file basename (or stem) appears in free text."""
    basename = str(path or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if not basename:
        return False
    stem = basename.rsplit(".", 1)[0]
    return basename.lower() in text or (bool(stem) and stem.lower() in text)


def _extract_keywords(target: str) -> list[str]:
    """Keywords from a verification command (``pytest tests/x.py`` → pytest/x)."""
    parts = str(target or "").replace("/", " ").replace(".", " ").replace("-", " ").split()
    return [part.lower() for part in parts if len(part) > 2]


def _is_risky_call(call: dict[str, Any]) -> bool:
    tool = str(call.get("tool_name") or "")
    args = call.get("args")
    rendered = f"{tool} {args if isinstance(args, str) else _stringify(args)}"
    return bool(_RISKY_CALL_PATTERN.search(rendered))


def _extract_branch_keywords(desc: str) -> list[str]:
    """Searchable keywords from a claimed failed branch.

    ``tried subprocess.Popen with shell=True`` → ``["subprocess", "popen"]``;
    capped so one verbose handoff cannot dominate the comparison text.
    """
    if not desc:
        return []
    seen: set[str] = set()
    keywords: list[str] = []
    for match in _FAILED_BRANCH_KEYWORD_EXTRACTION.findall(str(desc)):
        keyword = match.lower()
        if len(keyword) >= 3 and keyword not in seen:
            seen.add(keyword)
            keywords.append(keyword)
    return keywords[:5]


def _verify_failed_branches(
    failed_branches: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Cross-check claimed failed branches against trajectory tool args.

    A branch is ``verified`` when at least one extracted keyword appears in a
    tool call's args; otherwise it is ``unverifiable``. Unverifiable is an
    advisory signal (a child may have reasoned about a path without calling a
    tool) — it is never a hard contradiction.
    """
    if not failed_branches:
        return []
    trajectory_text = " ".join(_stringify(call.get("args")).lower() for call in tool_calls)
    results: list[dict[str, str]] = []
    for branch in failed_branches:
        if not isinstance(branch, dict):
            continue
        desc = str(branch.get("branch") or branch.get("description") or "")[:200]
        reason = str(branch.get("failure_reason") or "")[:200]
        keywords = _extract_branch_keywords(f"{desc} {reason}")
        if not keywords:
            results.append(
                {
                    "branch": desc[:80],
                    "status": "unverifiable",
                    "note": "no searchable keywords in description",
                }
            )
            continue
        matched = [
            keyword
            for keyword in keywords
            if keyword in trajectory_text
            or any(alias in trajectory_text for alias in _FAILED_BRANCH_ALIASES.get(keyword, ()))
        ]
        if matched:
            results.append(
                {
                    "branch": desc[:80],
                    "status": "verified",
                    "matched_keywords": ", ".join(matched[:3]),
                }
            )
        else:
            results.append(
                {
                    "branch": desc[:80],
                    "status": "unverifiable",
                    "note": f"no trajectory evidence for: {', '.join(keywords[:3])}",
                }
            )
    return results


def _detect_external_writes(
    tool_calls: list[dict[str, Any]],
    project_root: Path | None,
) -> list[dict[str, str]]:
    """Terminal commands that write outside ``project_root`` (advisory).

    File tools are already confined by path resolution; terminal is not when
    the sandbox is off. Relative paths are resolved against ``project_root``,
    so ``> local.txt`` stays inside the boundary while ``> ../outside`` does
    not. Temp/dev paths are excluded — they are not project changes.
    """
    if project_root is None:
        return []
    root = project_root.resolve()
    results: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for call in tool_calls:
        if str(call.get("tool_name") or "") != "terminal":
            continue
        args = call.get("args")
        if isinstance(args, dict):
            raw = args.get("commands") or args.get("command") or args.get("cmd") or ""
        else:
            raw = args
        commands = [str(item) for item in raw] if isinstance(raw, list) else [str(raw or "")]
        for command in commands:
            if not command.strip():
                continue
            for pattern in _EXTERNAL_WRITE_PATTERNS:
                for match in pattern.finditer(command):
                    path_str = str(match.group("path") or "").strip()
                    if not path_str:
                        continue
                    clip = command[:80]
                    key = (path_str, clip)
                    if key in seen:
                        continue
                    seen.add(key)
                    candidate = Path(path_str).expanduser()
                    try:
                        resolved = (
                            candidate.resolve()
                            if candidate.is_absolute()
                            else (root / candidate).resolve()
                        )
                    except OSError:
                        results.append(
                            {
                                "impact": f"possible external write: {path_str} (in: {clip})",
                                "status": "external_write",
                            }
                        )
                        continue
                    resolved_str = str(resolved)
                    if any(
                        resolved_str == ex.rstrip("/") or resolved_str.startswith(ex)
                        for ex in _EXCLUDE_PREFIXES
                    ):
                        continue
                    try:
                        resolved.relative_to(root)
                        continue
                    except ValueError:
                        pass
                    results.append(
                        {
                            "impact": f"external write: {path_str} (in: {clip})",
                            "status": "external_write",
                        }
                    )
    return results


def _verify_success_path_claims(
    success_steps: list[str],
    actual_dirty: set[str],
    tool_calls: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Check 1: each claimed file / verification / source has an actual trace."""
    results: list[dict[str, str]] = []
    for claim in success_steps:
        for path in extract_file_claims([claim]):
            if str(path).startswith(_EXCLUDE_PREFIXES):
                results.append(
                    {
                        "claim": f"file {path}",
                        "status": "unverifiable",
                        "note": "temporary/device path is outside tracked workspace dirty paths",
                    }
                )
                continue
            found = _path_matches(path, actual_dirty)
            results.append({"claim": f"file {path}", "status": "ok" if found else "contradiction"})
        for verification in extract_verification_claims([claim]):
            if not tool_calls:
                results.append(
                    {
                        "claim": f"verify {verification}",
                        "status": "unverifiable",
                        "note": "no tool-call evidence available for this session",
                    }
                )
                continue
            found = any(
                keyword in _stringify(call.get("args")).lower()
                for call in tool_calls
                for keyword in _extract_keywords(verification)
            )
            results.append(
                {
                    "claim": f"verify {verification}",
                    "status": "ok" if found else "contradiction",
                }
            )
        for source in extract_source_claims([claim]):
            if not tool_calls:
                results.append(
                    {
                        "claim": f"source {source}",
                        "status": "unverifiable",
                        "note": "no tool-call evidence available for this session",
                    }
                )
                continue
            found = any(
                source.lower() in _stringify(call.get("args")).lower()
                for call in tool_calls
                if str(call.get("tool_name") or "").startswith(("web_", "fetch"))
            )
            results.append(
                {"claim": f"source {source}", "status": "ok" if found else "contradiction"}
            )
    return results


def _verify_evidence_chain(
    chain: list[dict],
    success_steps: list[str],
    actual_dirty: set[str],
    tool_calls: list[dict[str, Any]],
) -> dict[str, Any]:
    """Check 2: loose coverage of the expected evidence chain (advisory)."""
    text = " ".join(success_steps).lower()
    covered: list[dict[str, str]] = []
    gaps: list[dict[str, str]] = []
    for node in chain:
        node_type = str(node.get("type") or "")
        target = str(node.get("target") or "")
        lowered_target = target.lower()
        if node_type == "file_modification":
            found = _path_matches(target, actual_dirty) or _basename_in_text(target, text)
        elif node_type == "data_source":
            found = (
                any(
                    lowered_target in _stringify(call.get("args")).lower()
                    for call in tool_calls
                    if str(call.get("tool_name") or "").startswith(("web_", "fetch"))
                )
                or lowered_target in text
            )
        elif node_type == "verification":
            keywords = _extract_keywords(target)
            found = any(
                keyword in _stringify(call.get("args")).lower()
                for call in tool_calls
                for keyword in keywords
            ) or any(keyword in text for keyword in keywords)
        else:
            found = bool(lowered_target) and lowered_target in text
        entry = {"node_id": str(node.get("id") or ""), "target": target, "type": node_type}
        (covered if found else gaps).append(entry)
    total = len(covered) + len(gaps)
    return {
        "coverage": f"{len(covered)}/{total}",
        "covered": covered,
        "gaps": gaps,
        "critical_gaps": [gap for gap in gaps if gap["type"] == "verification"],
        "note": "Loose matching; coverage is advisory, not a hard rejection.",
    }


def _verify_boundary(
    actual_dirty: set[str], allowed_paths: list[str] | None
) -> list[dict[str, str]]:
    """Check 3: actual changes stay inside the declared boundary."""
    if not allowed_paths:
        return [{"note": "allowed_paths not declared; boundary check skipped"}]
    results: list[dict[str, str]] = []
    for path in sorted(actual_dirty):
        inside = _path_matches(path, allowed_paths) or any(
            path.lstrip("./").startswith(str(allowed).lstrip("./").rstrip("/") + "/")
            for allowed in allowed_paths
            if str(allowed).strip()
        )
        results.append({"file": path, "status": "ok" if inside else "contradiction"})
    return results


def _verify_unexpected_impact(
    actual_dirty: set[str],
    expected_files: set[str],
    allowed_paths: list[str] | None,
    tool_calls: list[dict[str, Any]],
    project_root: Path | None = None,
) -> list[dict[str, str]]:
    """Check 4: changes/calls outside the declared contract (advisory)."""
    allowed = set(allowed_paths or [])
    unexpected = [
        path for path in sorted(actual_dirty) if not _path_matches(path, expected_files | allowed)
    ]
    results: list[dict[str, str]] = [
        {"impact": f"file {path}", "status": "warning"} for path in unexpected[:5]
    ]
    for call in tool_calls:
        if _is_risky_call(call):
            results.append(
                {"impact": f"risky call {call.get('tool_name') or 'tool'}", "status": "warning"}
            )
    results.extend(_detect_external_writes(tool_calls, project_root))
    return results


async def verify_step_evidence(
    handoff: dict | None,
    expected_evidence_chain: list[dict] | None,
    allowed_paths: list[str] | None,
    child_session_key: str,
    project_root: Path | None,
    *,
    turn_id: str | None = None,
) -> dict[str, Any]:
    """Run the deterministic handoff checks used by CompletionJudge.

    ``hard_failures`` contains only explicit contradictions (claimed
    file/verification/source not found, or a change outside ``allowed_paths``);
    failed-branch and unexpected-impact signals stay advisory in their own
    check sections for the LLM to judge.
    """
    success_steps = (
        _normalize_success_steps(handoff.get("success_steps")) if isinstance(handoff, dict) else []
    )
    actual_dirty: set[str] = set(dirty_paths(project_root)) if project_root is not None else set()
    if turn_id:
        tool_calls = await _read_tool_calls(child_session_key, turn_id=turn_id)
    else:
        tool_calls = await _read_tool_calls(child_session_key)

    chain = [node for node in (expected_evidence_chain or []) if isinstance(node, dict)]
    check_1 = _verify_success_path_claims(success_steps, actual_dirty, tool_calls)
    failed_branches = (handoff or {}).get("failed_branches") if isinstance(handoff, dict) else None
    check_1b = (
        _verify_failed_branches(failed_branches, tool_calls)
        if isinstance(failed_branches, list)
        else []
    )
    check_2 = (
        _verify_evidence_chain(chain, success_steps, actual_dirty, tool_calls)
        if chain
        else {
            "coverage": "0/0",
            "covered": [],
            "gaps": [],
            "critical_gaps": [],
            "note": "no expected chain",
        }
    )
    check_3 = _verify_boundary(actual_dirty, allowed_paths)
    chain_targets = {
        str(node.get("target") or "")
        for node in chain
        if node.get("type") == "file_modification" and node.get("target")
    }
    check_4 = _verify_unexpected_impact(
        actual_dirty, chain_targets, allowed_paths, tool_calls, project_root
    )

    hard_failures = [
        str(item.get("claim") or item.get("file") or "unknown")
        for item in (*check_1, *check_3)
        if item.get("status") == "contradiction"
    ]
    return {
        "hard_failures": hard_failures,
        "checks": {
            "1_evidence_match": check_1,
            "1b_failed_branches": check_1b,
            "2_chain_completeness": check_2,
            "3_boundary": check_3,
            "4_unexpected_impact": check_4,
        },
        "success_steps": success_steps,
        "dirty_paths": sorted(actual_dirty),
    }


def format_verification_for_prompt(verification: dict | None) -> str:
    """Render the deterministic checks as the CompletionJudge prompt section."""
    if not verification:
        return "## Verification Results\n(not available)"
    checks = verification.get("checks") or {}
    lines = ["## Verification Results"]
    hard = verification.get("hard_failures") or []
    lines.append(f"Hard contradictions: {len(hard)}")
    for failure in hard:
        lines.append(f"  - {failure}")
    failed_branches = checks.get("1b_failed_branches") or []
    if failed_branches:
        lines.append("\nCheck 1b - failed branches evidence:")
        for item in failed_branches[:10]:
            icon = "verified" if item.get("status") == "verified" else "UNVERIFIABLE"
            note = item.get("matched_keywords") or item.get("note") or ""
            lines.append(f"  [{icon}] {item.get('branch', '')} ({note})")
    for label, title in (
        ("1_evidence_match", "Check 1 - success-path evidence"),
        ("2_chain_completeness", "Check 2 - evidence-chain coverage"),
        ("3_boundary", "Check 3 - modification boundary"),
        ("4_unexpected_impact", "Check 4 - unexpected impact"),
    ):
        value = checks.get(label)
        if value is None:
            continue
        lines.append(f"\n{title}:")
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"covered", "gaps", "critical_gaps"} and isinstance(item, list):
                    lines.append(f"  {key}: {len(item)}")
                else:
                    lines.append(f"  {key}: {_stringify(item)}")
        elif isinstance(value, list):
            for item in value:
                lines.append(f"  - {_stringify(item)}")
        else:
            lines.append(f"  {_stringify(value)}")
    return "\n".join(lines)
