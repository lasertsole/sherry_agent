"""Extract an acceptance checklist from a child task's normative clauses.

Children spawned for a TaskFlow step otherwise get the raw task text and write
free-form prose. Turning explicit normative sentences ("must ...", "raise ...",
"reject ...") into a numbered PASS/FAIL checklist makes the self-check answerable
clause by clause instead of "read the plan and agree with it" (measured: a run
passed its verify while missing an explicitly stated rule).

Rules of thumb:
- normative markers follow the eval-side clause set (must/should/shall/raise/
  reject/only/never/charset/return/error ...); one clause per sentence;
- de-duplicated, capped at 20;
- empty result means "nothing to add" — the caller leaves the task untouched.
"""

from __future__ import annotations

import re

#: Normative markers, mirroring the eval-side clause set. Anchored to word
#: boundaries so "mustard"/"erroring" never trigger a false positive.
_NORMATIVE_PATTERNS = (
    re.compile(r"\bmust\b", re.IGNORECASE),
    re.compile(r"\bmust not\b", re.IGNORECASE),
    re.compile(r"\bshould\b", re.IGNORECASE),
    re.compile(r"\bshall\b", re.IGNORECASE),
    re.compile(r"\braise\b", re.IGNORECASE),
    re.compile(r"\breject\b", re.IGNORECASE),
    re.compile(r"\baccept\b", re.IGNORECASE),
    re.compile(r"\bonly\b", re.IGNORECASE),
    re.compile(r"\bnever\b", re.IGNORECASE),
    re.compile(r"\balways\b", re.IGNORECASE),
    re.compile(r"\bcharset\b", re.IGNORECASE),
    re.compile(r"\breturn\b", re.IGNORECASE),
    re.compile(r"\berror\b", re.IGNORECASE),
    re.compile(r"\bencoding\b", re.IGNORECASE),
    # Classification / suppression / directive semantics are normative even
    # when the sentence does not literally say "must" or "only".
    re.compile(
        r"\b(?:increment|increments|count|counts|classif\w*|suppress\w*|"
        r"dominat\w*|blanket|specific|selector\w*|directive\w*|fallback|"
        r"union\w*|intersection\w*|negation|parenthes\w*|skip\w*|"
        r"combine\w*|case-insensitive)\b",
        re.IGNORECASE,
    ),
)

#: Sentence boundaries: periods, newlines, semicolons and full-width stops.
_SENTENCE_SPLIT = re.compile(r"[.\n;。；]")
_MAX_CLAUSES = 32


def extract_acceptance_checklist(task_text: str) -> list[str]:
    """Return numbered-able normative clauses found in ``task_text``.

    Each returned string is a trimmed sentence that contains at least one strong
    normative marker. Order follows the text; duplicates are removed. An empty
    list (blank input, no normative sentence) means the caller should NOT append
    a checklist.
    """
    if not task_text or not task_text.strip():
        return []

    clauses: list[str] = []
    seen: set[str] = set()
    for explicit in extract_explicit_checklist(task_text):
        key = explicit.lower()
        if key not in seen:
            seen.add(key)
            clauses.append(explicit)
    for raw in _SENTENCE_SPLIT.split(task_text):
        if len(clauses) >= _MAX_CLAUSES:
            break
        sentence = raw.strip()
        if len(sentence) < 5:
            continue
        if not any(pattern.search(sentence) for pattern in _NORMATIVE_PATTERNS):
            continue
        key = sentence.lower()
        if key in seen:
            continue
        seen.add(key)
        clauses.append(sentence)
    return clauses[:_MAX_CLAUSES]


def extract_explicit_checklist(task_text: str) -> list[str]:
    """Numbered/bullet items under an explicit acceptance-checklist heading.

    A task may already carry a clean checklist (the eval prompt and a user task
    both do); those items are authoritative even when a line lacks a normative
    keyword (e.g. "aliases are silently ignored under as_list"). Stops at the
    next Markdown heading so a later numbered list is not swept in.
    """
    if not task_text:
        return []
    heading = re.search(r"(?im)^\s*(?:#{1,6}\s*)?acceptance checklist\b[^\n]*\n", task_text)
    if heading is None:
        return []
    clauses: list[str] = []
    for line in task_text[heading.end() :].splitlines():
        if re.match(r"^\s*#{1,6}\s", line):
            break
        item = re.match(r"^\s*(?:\d+[.)]|[-*])\s+(.+?)\s*$", line)
        if item:
            value = item.group(1).strip()
            if value:
                clauses.append(value)
        if len(clauses) >= _MAX_CLAUSES:
            break
    return clauses


#: Marker the eval side checks to avoid appending a second checklist.
ACCEPTANCE_CHECKLIST_LABEL = "ACCEPTANCE CHECKLIST"

#: Marker for the generic edge-case audit appended after the checklist.
EDGE_CASE_AUDIT_LABEL = "EDGE-CASE VERIFICATION"

EDGE_CASE_AUDIT_BLOCK = (
    f"{EDGE_CASE_AUDIT_LABEL} — before reporting done:\n"
    "- For each checklist clause, test at least one boundary case: restricted/partial\n"
    "  configuration, default/empty input, precedence or line-order interaction, and\n"
    "  counter/state classification.\n"
    "- When a rule classifies or classifies by a resolved value, test a restricted/partial\n"
    "  configuration where an explicit selector/input equals the whole enabled/configured\n"
    "  set; assert it stays specific and is NOT reclassified as the blanket/default case.\n"
    "- For paired begin/end or open/close scopes with indentation auto-close, test an\n"
    "  opening directive inside an indented multi-line construct whose next physical line\n"
    "  is a less-indented closing/grouping line of the SAME statement: opening takes effect\n"
    "  on that next physical line (not retroactively), only earlier scopes auto-close\n"
    "  before it, and the new scope must NOT auto-close on its own activation line; the\n"
    "  closing/continuation line is covered (plus statement-wide propagation when\n"
    "  specified). Indentation auto-close applies at logical-line boundaries, not to\n"
    "  closing/continuation lines of an open multi-line construct.\n"
    "- If a spec sentence is ambiguous, test both literal interpretations with a temporary\n"
    "  script under /tmp (never modify repository tests) and state which interpretation you chose;\n"
    "  do not add promotion/reclassification rules the task does not state.\n"
    "- Check the final diff against every checklist clause (not only the repository test\n"
    "  suite); if this is a verification step, re-read the full Original User Requirements\n"
    "  instead of relying on prior step summaries.\n"
    "- Report every clause as PASS/FAIL with the exact command/output in the handoff."
)


def append_edge_case_audit(task_text: str) -> str:
    """Append the generic Edge-Case Audit once, after an existing checklist."""
    if EDGE_CASE_AUDIT_LABEL in task_text:
        return task_text
    return task_text.rstrip() + "\n\n" + EDGE_CASE_AUDIT_BLOCK


def augment_task_with_checklist(task_text: str, clauses: list[str] | tuple[str, ...]) -> str:
    """Append a numbered PASS/FAIL checklist and edge-case audit to ``task_text``.

    Idempotent: an existing checklist gets the audit appended once; a task with
    both blocks is returned unchanged. Empty clauses leave the task untouched.
    """
    if not clauses:
        return task_text
    if ACCEPTANCE_CHECKLIST_LABEL in task_text:
        return append_edge_case_audit(task_text)
    lines = "\n".join(f"{i}. {clause}" for i, clause in enumerate(clauses, 1))
    with_checklist = (
        task_text.rstrip()
        + "\n\n"
        + ACCEPTANCE_CHECKLIST_LABEL
        + " — verify each clause, answer PASS or FAIL:\n"
        + lines
    )
    return append_edge_case_audit(with_checklist)
