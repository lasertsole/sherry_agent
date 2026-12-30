"""Fail-closed verifiers for desktop CUA tasks.

Three verifier kinds are supported, in descending order of reliability:
``artifact`` (a target file exists and matches), ``check_state`` (the
accessibility state contains the expected text/elements), and
``window_title`` (the app exposes a window with an expected title). A missing
semantic backend or an unknown verifier kind is unjudged/failed, never a pass.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .fixtures import DesktopTask

_MAX_ARTIFACT_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class VerifierResult:
    """One verifier verdict; ``status`` is verified/failed/unjudged."""

    status: str
    reason: str
    evidence: dict[str, Any]

    @property
    def verified(self) -> bool:
        """Whether the verifier positively confirmed the expected state."""
        return self.status == "verified"


def expand_placeholders(text: str, workspace: Path) -> str:
    """Expand the task-level ``{workspace}`` placeholder (and nothing else)."""
    return str(text).replace("{workspace}", str(workspace))


def _artifact_path(verifier: dict[str, Any], workspace: Path) -> Path:
    raw = expand_placeholders(str(verifier.get("path") or "").strip(), workspace)
    path = Path(raw).expanduser()
    return path if path.is_absolute() else workspace / path


def verify_artifact(verifier: dict[str, Any], workspace: Path) -> VerifierResult:
    """Check an artifact file plus optional regex/contains/equality rules."""
    path = _artifact_path(verifier, workspace)
    if not path.is_file():
        return VerifierResult("failed", f"artifact not found: {path}", {"path": str(path)})
    payload = path.read_bytes()
    if len(payload) > _MAX_ARTIFACT_BYTES:
        return VerifierResult(
            "failed",
            f"artifact exceeds {_MAX_ARTIFACT_BYTES} bytes: {path}",
            {"path": str(path), "bytes": len(payload)},
        )
    text = payload.decode("utf-8", "replace")
    checks: dict[str, Any] = {"path": str(path), "bytes": len(payload)}
    expect = verifier.get("expect") if isinstance(verifier.get("expect"), dict) else {}
    pattern = str(verifier.get("pattern") or expect.get("pattern") or "").strip()
    if pattern:
        matched = bool(re.search(pattern, text))
        checks["pattern"] = pattern
        checks["pattern_matched"] = matched
        if not matched:
            return VerifierResult("failed", f"pattern {pattern!r} not found in {path}", checks)
    contains = str(verifier.get("content_contains") or expect.get("content_contains") or "").strip()
    if contains:
        matched = contains in text
        checks["content_contains"] = contains
        checks["content_matched"] = matched
        if not matched:
            return VerifierResult("failed", f"text {contains!r} not found in {path}", checks)
    equals = verifier.get("content_equals")
    if equals is None and "content_equals" in expect:
        equals = expect.get("content_equals")
    if equals is not None:
        expected = str(equals)
        checks["content_equals"] = expected
        if text != expected:
            return VerifierResult("failed", f"content mismatch in {path}", checks)
    return VerifierResult("verified", f"artifact verified: {path}", checks)


async def verify_window_title(verifier: dict[str, Any], service: Any) -> VerifierResult:
    """Check that ``list_windows(app)`` contains the expected title substring."""
    app = str(verifier.get("app") or "").strip()
    expect = verifier.get("expect") if isinstance(verifier.get("expect"), dict) else {}
    wanted = str(expect.get("title_contains") or verifier.get("title_contains") or "").strip()
    if not wanted:
        return VerifierResult("failed", "window_title verifier needs title_contains", {})
    output = str(await service.list_windows(app))
    titles: list[str] = []
    for line in output.splitlines()[1:]:
        match = re.match(r"^\s*\[[^\]]+\]\s*(.*)$", line)
        if match:
            titles.append(match.group(1).strip())
    matched = any(wanted.lower() in title.lower() for title in titles)
    evidence = {"app": app, "wanted": wanted, "titles": titles}
    if not matched:
        return VerifierResult(
            "failed",
            f"no window for {app!r} contains {wanted!r}",
            evidence,
        )
    return VerifierResult("verified", f"window title matched: {wanted}", evidence)


def _state_element_count(state_text: str) -> int:
    return len(re.findall(r"^\s*\[e\d+\]", state_text, flags=re.MULTILINE))


async def verify_check_state(verifier: dict[str, Any], service: Any) -> VerifierResult:
    """Check accessibility state text, element count, or a check_state target."""
    app = str(verifier.get("app") or "").strip()
    expect = verifier.get("expect") if isinstance(verifier.get("expect"), dict) else {}
    evidence: dict[str, Any] = {"app": app}
    index = expect.get("index", verifier.get("index"))
    state_target = str(
        expect.get("state_target") or verifier.get("state_target") or "visible"
    ).strip()
    if index is not None:
        expected_state = bool(expect.get("state_expected", expect.get("expected", True)))
        output = str(await service.check_state(app, int(index), state_target))
        matched_state = re.search(r"=(\w+)\s*$", output)
        actual = matched_state.group(1).lower() == "true" if matched_state else False
        evidence.update({"index": int(index), "state_target": state_target, "actual": actual})
        if actual != expected_state:
            return VerifierResult(
                "failed",
                f"check_state target mismatch for {app}[{index}]: {output}",
                evidence,
            )
        return VerifierResult("verified", f"check_state matched: {state_target}", evidence)
    state_text = str(await service.get_state(app))
    evidence["state_chars"] = len(state_text)
    count = _state_element_count(state_text)
    min_elements = expect.get("min_elements")
    if min_elements is not None:
        evidence["min_elements"] = int(min_elements)
        evidence["elements"] = count
        if count < int(min_elements):
            return VerifierResult(
                "failed",
                f"state has {count} element(s), expected at least {min_elements}",
                evidence,
            )
    needles = expect.get("state_contains") or verifier.get("state_contains") or []
    if isinstance(needles, str):
        needles = [needles]
    needles = [str(needle) for needle in needles if str(needle)]
    evidence["state_contains"] = needles
    lower = state_text.lower()
    missing = [needle for needle in needles if needle.lower() not in lower]
    if missing:
        return VerifierResult(
            "failed",
            f"state is missing expected text: {missing}",
            evidence,
        )
    return VerifierResult("verified", "check_state matched", evidence)


async def verify_task(
    task: DesktopTask,
    workspace: Path,
    *,
    service: Any | None = None,
    semantic_available: bool | None = None,
) -> VerifierResult:
    """Evaluate one task against its verifier, fail-closed on unavailable data."""
    if task.backend_requirement == "semantic":
        if semantic_available is None:
            from agent.tools.desktop._service import backend

            semantic_available = bool(getattr(backend(), "semantic", False))
        if not semantic_available:
            return VerifierResult(
                "unjudged",
                "semantic accessibility backend is unavailable",
                {"backend_requirement": "semantic"},
            )
    kind = str(task.verifier.get("kind") or "")
    if kind == "artifact":
        return verify_artifact(task.verifier, workspace)
    if service is None:
        from agent.tools.desktop._service import DesktopService

        service = DesktopService()
    try:
        if kind == "window_title":
            return await verify_window_title(task.verifier, service)
        if kind == "check_state":
            return await verify_check_state(task.verifier, service)
    except Exception as exc:  # noqa: BLE001 - verifier failure is never a pass
        return VerifierResult(
            "failed",
            f"verifier raised {type(exc).__name__}: {exc}",
            {"kind": kind},
        )
    return VerifierResult("failed", f"unknown verifier kind: {kind!r}", {"kind": kind})


__all__ = [
    "VerifierResult",
    "expand_placeholders",
    "verify_artifact",
    "verify_check_state",
    "verify_task",
    "verify_window_title",
]
