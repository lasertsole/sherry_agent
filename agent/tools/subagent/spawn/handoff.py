"""Child handoff parsing and result-text extraction.

A child's final answer is one JSON object envelope; its ``handoff`` sub-object
carries the five EXPERIENCE fields about its own layer.
:func:`_extract_handoff_json` prefers that raw JSON sub-object and still accepts
the legacy prompt-bound fenced block appended to prose (missing/malformed
input fails open to ``None``). :func:`_extract_result_text` walks a child's
final state backwards to the last substantive assistant text and strips the
top-level ``handoff`` key from returned JSON.

Kept apart from the spawn pipeline so the handoff contract (and the legacy
``failed_paths`` → ``failed_branches`` normalization) has one home.
"""

import json
import re


#: The five EXPERIENCE fields a child reports about ITS OWN layer. Metadata
#: (depth/label/children/outcome) is code-assembled later — a model that echoes
#: them back is stripped here so layers cannot smuggle each other's data.
_HANDOFF_FIELDS = (
    "task_understanding",
    "discovered_hard_constraints",
    "locked_decisions",
    "failed_branches",
    "success_steps",
)
_HANDOFF_JSON_BLOCK = re.compile(r"```json\s*\n(.*?)```", re.DOTALL)


def _normalise_handoff(data: dict) -> dict:
    """Project one parsed handoff, accepting the pre-rename ``failed_paths`` key."""
    result = {key: data[key] for key in _HANDOFF_FIELDS if key in data}
    if "failed_branches" not in result:
        legacy = data.get("failed_paths")
        if isinstance(legacy, list):
            result["failed_branches"] = [
                {
                    "branch": str(item.get("branch") or item.get("path") or ""),
                    "failure_reason": str(item.get("failure_reason") or ""),
                }
                for item in legacy
                if isinstance(item, dict)
            ]
    elif isinstance(result.get("failed_branches"), list):
        result["failed_branches"] = [
            {
                "branch": str(item.get("branch") or item.get("path") or ""),
                "failure_reason": str(item.get("failure_reason") or ""),
            }
            for item in result["failed_branches"]
            if isinstance(item, dict)
        ]
    return result


def _extract_handoff_json(result_text: str | None) -> dict | None:
    """The child's handoff, or None (fail-open).

    Two shapes are accepted for backwards compatibility:
    1. The new single-JSON answer's ``handoff`` sub-object (raw JSON or fenced);
    2. The legacy prompt-bound ```json handoff block appended to prose.
    The LAST parseable source carrying at least one experience field wins;
    metadata fields are dropped here (program-injected later). An older child
    that still emitted ``failed_paths`` is normalized to ``failed_branches``.
    """
    if not result_text:
        return None
    stripped = result_text.strip()
    if stripped:
        try:
            data = json.loads(stripped)
        except (json.JSONDecodeError, TypeError):
            data = None
        if isinstance(data, dict):
            nested = data.get("handoff")
            if isinstance(nested, dict) and any(
                key in nested for key in (*_HANDOFF_FIELDS, "failed_paths")
            ):
                return _normalise_handoff(nested)
            if any(key in data for key in (*_HANDOFF_FIELDS, "failed_paths")):
                return _normalise_handoff(data)
    for raw in reversed(_HANDOFF_JSON_BLOCK.findall(result_text)):
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        nested = data.get("handoff")
        if isinstance(nested, dict) and any(
            key in nested for key in (*_HANDOFF_FIELDS, "failed_paths")
        ):
            return _normalise_handoff(nested)
        if not any(key in data for key in (*_HANDOFF_FIELDS, "failed_paths")):
            continue
        return _normalise_handoff(data)
    return None


def _strip_handoff_from_text(text: str | None) -> str | None:
    """Return *text* with the top-level ``handoff`` key removed when it is JSON."""
    if text is None:
        return None
    stripped = text.strip()
    if not stripped:
        return text
    try:
        data = json.loads(stripped)
    except (json.JSONDecodeError, TypeError):
        return text
    if isinstance(data, dict) and "handoff" in data:
        data.pop("handoff", None)
        return json.dumps(data, ensure_ascii=False, default=str)
    return text


def _extract_handoff_from_agent_result(agent_result: dict[str, object] | None) -> dict | None:
    """Extract the handoff from a raw child invocation result (before result stripping)."""
    if not agent_result or not isinstance(agent_result, dict):
        return None
    structured = agent_result.get("structured_response")
    if structured is not None:
        dump = getattr(structured, "model_dump", None)
        if callable(dump):
            structured = dump()
        if isinstance(structured, dict):
            nested = structured.get("handoff")
            if isinstance(nested, dict) and any(
                key in nested for key in (*_HANDOFF_FIELDS, "failed_paths")
            ):
                return _normalise_handoff(nested)
            if any(key in structured for key in (*_HANDOFF_FIELDS, "failed_paths")):
                return _normalise_handoff(structured)
    raw = _raw_result_text(agent_result)
    return _extract_handoff_json(raw)


def _raw_result_text(agent_result: dict[str, object] | None) -> str | None:
    """Extract the final answer text WITHOUT stripping the handoff sub-object."""
    if not agent_result or not isinstance(agent_result, dict):
        return None

    structured = agent_result.get("structured_response")
    if structured is not None:
        dump = getattr(structured, "model_dump", None)
        if callable(dump):
            structured = dump()
        try:
            return json.dumps(structured, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(structured)

    messages = agent_result.get("messages") or []
    if not isinstance(messages, list) or not messages:
        return None

    for msg in reversed(messages):
        content = getattr(msg, "content", None)
        if not content:
            continue
        if isinstance(content, str):
            if content.strip():
                return content
            continue
        if isinstance(content, list):
            # Multimodal content-block list — extract and concat text items
            texts: list[str] = []
            for item in content:
                if isinstance(item, str) and item.strip():
                    texts.append(item)
                elif isinstance(item, dict) and item.get("type") == "text":
                    t = item.get("text", "")
                    if str(t).strip():
                        texts.append(str(t))
            if texts:
                return "\n".join(texts)
            continue
        # Fallback: any other non-empty content is treated as result text
        text = str(content).strip()
        if text:
            return text

    return None


def _extract_result_text(
    agent_result: dict[str, object] | None, *, strip_handoff: bool = True
) -> str | None:
    """Extract the final assistant answer from a child agent's invocation result.

    The last message in the returned state is frequently an ``AIMessage`` with
    empty content (containing only ``tool_calls``) or a ``ToolMessage`` — both
    carry tool output rather than the subagent's final answer. This walks the
    message list *backwards* to the last message that contains substantive text,
    flattening multimodal content-block lists into plain text. With
    ``strip_handoff`` (default), a JSON answer's ``handoff`` sub-object is
    removed from the returned business/result text; the stored handoff comes
    from :func:`_extract_handoff_from_agent_result` or the pre-strip text.
    """
    raw = _raw_result_text(agent_result)
    if raw is None or not strip_handoff:
        return raw
    return _strip_handoff_from_text(raw)


def build_fallback_handoff(
    *,
    task: str,
    writable_dirs: list[str] | None,
    reason: str,
    interrupted: bool = False,
) -> dict:
    """Synthesize a handoff for a run that ended without producing one.

    A killed / timed-out / errored child may never reach its handoff JSON. The
    parent still needs the experience: at minimum, which writes were blocked by
    the writable_dirs scope (so a re-spawn with a wider scope knows what tried
    and failed) and the original task for context. Always returns a dict in the
    same five-field shape as a parsed handoff.
    """
    understanding = task[:300] if task else ""
    if interrupted:
        understanding = f"(incomplete — agent was interrupted) {understanding}".strip()
    failed: list[dict] = []
    if writable_dirs:
        failed.append(
            {
                "branch": "writable_dirs constraint",
                "failure_reason": (
                    f"Run ended ({reason}) with writes confined to "
                    f"writable_dirs={writable_dirs}. Any rejected write targets "
                    "should be handled by a re-spawn with the needed scope."
                ),
            }
        )
    return {
        "task_understanding": understanding,
        "discovered_hard_constraints": [],
        "locked_decisions": [],
        "failed_branches": failed,
        "success_steps": [],
    }


def build_continuation_task(prev_handoff: dict | None, new_task: str) -> str:
    """Inject a previous child's handoff into a replacement child's task.

    ``success_steps`` become "already done — do NOT re-do"; ``failed_branches``
    become "blocked/failed — do NOT retry". The replacement starts from where
    the previous child left off instead of repeating its exploration. A missing
    or malformed handoff returns the task unchanged.
    """
    if not prev_handoff or not isinstance(prev_handoff, dict):
        return new_task
    lines: list[str] = [new_task, "", "## Previous Child Context"]

    success = prev_handoff.get("success_steps") or []
    if isinstance(success, list) and success:
        lines.append("Already done (do NOT re-do):")
        for step in success[:10]:
            desc = step.get("step") if isinstance(step, dict) else str(step)
            if desc:
                lines.append(f"  - {desc}")

    failed = prev_handoff.get("failed_branches") or []
    if isinstance(failed, list) and failed:
        lines.append("\nBlocked/failed approaches (do NOT retry):")
        for branch in failed[:5]:
            if isinstance(branch, dict):
                lines.append(
                    f"  - {branch.get('branch', '?')}: {branch.get('failure_reason', '?')}"
                )
            else:
                lines.append(f"  - {branch}")

    lines.append("\nContinue from where the previous child left off.")
    return "\n".join(lines)


# Backwards/plan-compatible alias.
_build_continuation_task = build_continuation_task
