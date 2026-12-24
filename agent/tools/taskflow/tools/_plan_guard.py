"""Plan-time guards for TaskFlow: transitive-dependency reduction and constraint checks.

Kept outside the planner tool module so both ``taskflow_plan`` and
``taskflow_replan`` (and tests) share one implementation without coupling it to
the tool decorators.
"""

from __future__ import annotations

import re
from typing import Any

from loguru import logger

from ._shared import compute_chains

_WRITE_VERB_RE = re.compile(
    r"(?i)\b(?:add|write|create|modify|edit|update|change|introduce|generate|rewrite)\b|"
    r"(?:添加|编写|新增|修改|更新|改写)"
)
_TEST_WORD_RE = re.compile(r"(?i)\btests?\b|测试")
_TEST_PATH_RE = re.compile(
    r"(?i)(?:^|[\s/`'\"(])(?:tests?/|__tests__/|specs?/)|"
    r"\.(?:test|spec)\.[a-z0-9]+|(?:^|/)test_[^/\s]+\.py|[^/\s]+_test\.py"
)
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+|\n+")
_COMMIT_TASK_RE = re.compile(
    r"(?i)\bgit\s+(?:commit|push)\b|"
    r"\b(?:commit|push)\b[^.\n]{0,30}\b(?:changes|work|code|all|everything|branch|remote|origin)\b|"
    r"(?:提交|推送)(?:代码|修改|更改|变更|改动|分支|全部)?"
)
# A negation cue that governs a commit/push action in the same clause.  Do not
# match a bare ``git commit`` here: a clause saying "do not run `git commit`"
# must be recognized as a prohibition, while "Run `git commit`" is a request.
_COMMIT_BAN_RE = re.compile(
    r"(?i)(?:"
    r"(?:do\s+not|don'?t|never|must\s+not|should\s+not|without|avoid|no)\b"
    r"[^.;\n]{0,60}\b(?:git\s+)?(?:commit\w*|push\w*)\b|"
    r"\bno\s+(?:git\s+)?(?:commit\w*|push\w*)\b|"
    r"\buncommitted\b|"
    r"(?:不要|不得|不能|禁止|请勿|不)(?:要|得|能)?[^。；\n]{0,20}(?:提交|推送|commit|push)"
    r")"
)
_TEST_BAN_RE = re.compile(
    r"(?i)(?:"
    r"(?:do\s+not|don'?t|never|must\s+not|should\s+not|without|avoid|no)\b"
    r"[^.;\n]{0,40}\btests?\b|"
    r"\bno\s+test\w*\b|"
    r"(?:不要|不得|不能|禁止|请勿|不)(?:要|得|能)?[^。；\n]{0,20}测试"
    r")"
)
_ONLY_FILE_CONSTRAINT_RE = re.compile(
    r"(?i)\bonly\s+(?:modify|edit|change|touch|update)\s+[`'\"]?([^\s,;`'\"]+)"
)
_VERIFICATION_RE = re.compile(
    r"(?i)\b(?:verify|verification|validate|validation|test|tests|testing|check|"
    r"lint|typecheck|audit|review|acceptance)\b|验证|测试|检查|验收|审计"
)
_IMPLEMENTATION_RE = re.compile(
    r"(?i)\b(?:implement|add|fix|update|write|modify|create|refactor|patch|edit|"
    r"develop|support|change|remove|rename|migrate)\b|实现|修复|修改|添加|新增|编写"
)


def reduce_transitive_deps(
    steps: list[dict],
    *,
    target_ids: set[str] | None = None,
) -> None:
    """Remove transitive dependencies from ``depends_on`` in place.

    If ``step-3`` depends on ``[step-1, step-2]`` and ``step-2`` depends on
    ``step-1``, ``step-1`` is removed from ``step-3``.  True diamonds
    (``b`` and ``c`` both depend on ``a``; ``d`` depends on ``b`` and ``c``)
    are preserved.  ``target_ids`` limits mutation to those steps (replan keeps
    completed steps immutable while still using them for ancestor lookup).
    """
    if not isinstance(steps, list) or not steps:
        return
    by_id: dict[str, dict] = {}
    for step in steps:
        if not isinstance(step, dict):
            continue
        sid = str(step.get("step_id") or "").strip()
        if sid and sid not in by_id:
            by_id[sid] = step
    if not by_id:
        return

    deps_map: dict[str, list[str]] = {}
    for sid, step in by_id.items():
        raw = step.get("depends_on") or []
        valid: list[str] = []
        for dep in raw:
            dep_id = str(dep or "").strip()
            if dep_id and dep_id in by_id and dep_id != sid and dep_id not in valid:
                valid.append(dep_id)
        deps_map[sid] = valid

    def ancestors(sid: str) -> set[str]:
        found: set[str] = set()
        stack = list(deps_map.get(sid, []))
        while stack:
            dep = stack.pop()
            if dep in found or dep == sid:
                continue
            found.add(dep)
            stack.extend(deps_map.get(dep, []))
        return found

    for sid in list(by_id):
        if target_ids is not None and sid not in target_ids:
            continue
        deps = deps_map.get(sid, [])
        if len(deps) <= 1:
            continue
        ancestor_sets = {dep: ancestors(dep) for dep in deps}
        to_remove: set[str] = set()
        for dep in deps:
            if any(dep in ancestor_sets[other] for other in deps if other != dep):
                to_remove.add(dep)
        if not to_remove:
            continue
        original = [str(dep).strip() for dep in (by_id[sid].get("depends_on") or [])]
        by_id[sid]["depends_on"] = [dep for dep in original if dep not in to_remove]
        logger.debug(
            "transitive dep reduction: step {} removed {} from depends_on",
            sid,
            sorted(to_remove),
        )


def _normalise_path(raw: Any) -> str:
    path = str(raw or "").strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("/")


def _is_test_path(path: Any) -> bool:
    normalised = _normalise_path(path)
    if not normalised:
        return False
    lower = normalised.lower()
    parts = [part for part in lower.split("/") if part]
    if any(part in {"test", "tests", "__tests__", "spec", "specs"} for part in parts[:-1]):
        return True
    name = parts[-1] if parts else lower
    if name in {"test", "tests", "spec", "specs"}:
        return True
    return bool(
        name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
        or name.startswith("spec_")
    )


def _paths_overlap(left: list[str], right: list[str]) -> str | None:
    for a in left:
        for b in right:
            if not a or not b:
                continue
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                return a if len(a) <= len(b) else b
    return None


def _descendants(steps: list[dict]) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {}
    for step in steps:
        if not isinstance(step, dict):
            continue
        sid = str(step.get("step_id") or "").strip()
        if not sid:
            continue
        deps = {str(dep).strip() for dep in (step.get("depends_on") or []) if str(dep).strip()}
        graph[sid] = deps
    descendants: dict[str, set[str]] = {}
    for sid in graph:
        found: set[str] = set()
        stack = [sid]
        seen: set[str] = set()
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            for candidate, deps in graph.items():
                if node in deps and candidate not in found:
                    found.add(candidate)
                    stack.append(candidate)
        descendants[sid] = found
    return descendants


def _clauses(task: str) -> list[str]:
    return [part.strip() for part in _CLAUSE_SPLIT_RE.split(task or "") if part.strip()]


def _task_writes_tests(task: str) -> bool:
    for clause in _clauses(task):
        if _TEST_BAN_RE.search(clause):
            continue
        if "TestAgent_" in clause:
            return True
        if _WRITE_VERB_RE.search(clause) and _TEST_WORD_RE.search(clause):
            return True
        if _TEST_PATH_RE.search(clause) and _WRITE_VERB_RE.search(clause):
            return True
    return False


def _task_requests_commit(task: str) -> bool:
    for clause in _clauses(task):
        if _COMMIT_TASK_RE.search(clause) and not _COMMIT_BAN_RE.search(clause):
            return True
    return False


def _is_verification_step(step: dict) -> bool:
    task = str(step.get("task") or "")
    return bool(_VERIFICATION_RE.search(task)) and not bool(_IMPLEMENTATION_RE.search(task))


def _single_file_target(steps: list[dict], hard_constraints: list[str]) -> str | None:
    paths: set[str] = set()
    for step in steps:
        if not isinstance(step, dict):
            continue
        for field in ("allowed_paths", "file_deps"):
            raw = step.get(field)
            if not isinstance(raw, list):
                continue
            for item in raw:
                normalised = _normalise_path(item)
                if normalised:
                    paths.add(normalised)
    if len(paths) == 1:
        return next(iter(paths))
    constraint_paths: set[str] = set()
    for constraint in hard_constraints:
        for match in _ONLY_FILE_CONSTRAINT_RE.finditer(str(constraint)):
            path = _normalise_path(match.group(1).strip("`'\".,;"))
            if path:
                constraint_paths.add(path)
    if len(constraint_paths) == 1:
        return next(iter(constraint_paths))
    return None


def validate_plan_against_constraints(
    steps: list[dict],
    hard_constraints: list[str],
) -> list[str]:
    """Return actionable violation messages for plan-time guardrails.

    Checks:
    - forbidden commit/push steps when a hard constraint forbids committing;
    - forbidden test modification/writing when a hard constraint forbids it;
    - overlapping ``allowed_paths`` written by independent (non-sequential) steps;
    - a single-file target split across more than two implementation steps in
      different chains.
    """
    violations: list[str] = []
    constraints_text = "\n".join(str(item) for item in (hard_constraints or []))
    forbids_commit = bool(_COMMIT_BAN_RE.search(constraints_text))
    forbids_test_edit = bool(_TEST_BAN_RE.search(constraints_text))

    list_steps = [step for step in steps if isinstance(step, dict)]
    if forbids_commit:
        for step in list_steps:
            task = str(step.get("task") or "")
            if _task_requests_commit(task):
                violations.append(
                    f"step '{step.get('step_id')}' asks to run git commit/push, "
                    "but a hard constraint forbids committing"
                )

    if forbids_test_edit:
        for step in list_steps:
            sid = str(step.get("step_id") or "")
            task = str(step.get("task") or "")
            if _task_writes_tests(task):
                violations.append(
                    f"step '{sid}' asks to write/modify tests, "
                    "but a hard constraint forbids modifying test files"
                )
            allowed = step.get("allowed_paths") or []
            if isinstance(allowed, list):
                bad = [str(path) for path in allowed if _is_test_path(path)]
                if bad:
                    violations.append(
                        f"step '{sid}' allowed_paths includes test path(s) {bad}, "
                        "but a hard constraint forbids modifying test files"
                    )

    # Scope boundary: independent branches must not write overlapping paths.
    descendants = _descendants(list_steps)
    path_steps: list[tuple[str, list[str]]] = []
    for step in list_steps:
        sid = str(step.get("step_id") or "")
        allowed = step.get("allowed_paths") or []
        if not isinstance(allowed, list):
            continue
        paths = [p for p in (_normalise_path(item) for item in allowed) if p]
        if paths:
            path_steps.append((sid, paths))
    for i in range(len(path_steps)):
        sid_a, paths_a = path_steps[i]
        for j in range(i + 1, len(path_steps)):
            sid_b, paths_b = path_steps[j]
            if sid_b in descendants.get(sid_a, set()) or sid_a in descendants.get(sid_b, set()):
                continue
            overlap = _paths_overlap(paths_a, paths_b)
            if overlap is not None:
                violations.append(
                    f"steps '{sid_a}' and '{sid_b}' are independent branches that both "
                    f"declare allowed_paths overlapping '{overlap}'"
                )

    single_file = _single_file_target(list_steps, hard_constraints or [])
    if single_file is not None:
        impl_steps = [step for step in list_steps if not _is_verification_step(step)]
        if len(impl_steps) > 2:
            chains = compute_chains(list_steps)
            chain_ids = {
                str(chains.get(str(step.get("step_id") or ""), ("", ""))[0]) for step in impl_steps
            }
            if len(chain_ids) > 1 or "" in chain_ids:
                violations.append(
                    f"single-file target '{single_file}' is split across "
                    f"{len(impl_steps)} implementation steps in different chains; "
                    "keep it to at most two implementation steps on one linear chain"
                )
    return violations


def format_plan_violations(violations: list[str], *, header: str | None = None) -> str:
    """Render validation violations for a one-shot planner correction prompt."""
    title = header or "Your previous plan was rejected for these reason(s):"
    lines = [title]
    lines.extend(f"- {item}" for item in violations)
    lines.append("Fix every listed violation and return the corrected JSON array only.")
    return "\n".join(lines)


__all__ = [
    "format_plan_violations",
    "reduce_transitive_deps",
    "validate_plan_against_constraints",
]
