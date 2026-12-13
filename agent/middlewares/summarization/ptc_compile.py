"""PTC replay-script compilation (job 5): one script per successful TaskFlow step, written after the skill judge accepts the update."""

import asyncio
import json
from typing import Any
from loguru import logger
from config.features import PTC
from runtime.lane import LaneType, lane_slot
from .skill_review import changed_skill_paths


def _review_skill_names(text: str) -> list[str]:
    """The skill names in the review's final JSON block (best-effort)."""
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return []
    try:
        payload = json.loads(text[start : end + 1])
    except (TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    return [str(name) for name in payload.get("skills") or [] if str(name).strip()]


def _owning_skill_after_review(
    before: Any,
    after: Any,
    review_text: str,
) -> tuple[str, str] | None:
    """Pick the skill that owns this plan's PTC scripts.

    Prefer the skill the review says it updated; fall back to the first changed
    SKILL.md. Returns ``(leaf_skill_name, SKILL.md text)`` or ``None``.
    """
    changed = changed_skill_paths(before, after)
    skill_mds = sorted(
        path
        for path in changed
        if path.endswith("SKILL.md") and path in getattr(after, "files", {})
    )
    if not skill_mds:
        return None

    preferred = _review_skill_names(review_text)
    selected = None
    for name in preferred:
        leaf = name.rsplit("/", 1)[-1]
        for rel in skill_mds:
            parent = rel.rsplit("/", 1)[0]
            if parent.rsplit("/", 1)[-1] == leaf:
                selected = rel
                break
        if selected:
            break
    if selected is None:
        selected = skill_mds[0]
    parent = selected.rsplit("/", 1)[0]
    if not parent:
        return None
    try:
        content = after.files[selected].decode("utf-8")
    except (KeyError, UnicodeDecodeError):
        return None
    return parent.rsplit("/", 1)[-1], content


def _step_task(context: dict[str, Any], step_id: str, fallback: str) -> str:
    for todo in context.get("todos") or []:
        if str(todo.get("step_id") or "") == step_id:
            text = str(todo.get("content") or "").strip()
            if text:
                return text
    for run in context.get("subagent_runs") or []:
        if str(run.get("step_id") or "") == step_id:
            text = str(run.get("task") or "").strip()
            if text:
                return text
    return fallback[:4_000]


def _ptc_tool_signatures(allowed_tools: set[str]) -> list[str]:
    from agent.tools import build_main_tools
    from agent.tools.ptc.stub_generator import tool_specs_from_base_tools

    by_name = {getattr(tool, "name", ""): tool for tool in build_main_tools()}
    tools = [by_name[name] for name in sorted(allowed_tools) if name in by_name]
    rendered: list[str] = []
    for spec in tool_specs_from_base_tools(tools):
        params = ", ".join(
            name if default is None else f"{name}={default}" for name, default in spec.params
        )
        rendered.append(f"{spec.name}({params})")
    return rendered


async def _step_evidence_hits_blocker(steps: list[dict[str, Any]], session_id: str) -> bool:
    """Whether this step's evidence names a call the high-risk scan would stop.

    A script compiled from a keyword-bearing command can only fail at replay
    time (the PTC RPC gate refuses the inner call), so refusing to compile it
    keeps the replay path honest and avoids a permanently failing script. The
    scan uses the session's LIVE blocker list; a disabled guard or an
    unreadable store means "compile as before" (fail-open).
    """
    from agent.tools.pub_base.high_risk_gate import replay_path_gate_enabled

    if not replay_path_gate_enabled() or not session_id:
        return False
    from agent.tools.pub_base.high_risk_guard_store import (
        default_store as high_risk_store,
        scan_high_risk_keywords,
    )

    try:
        store = high_risk_store()
        blockers = await asyncio.to_thread(store.load_active_blockers, session_id)
    except Exception:  # noqa: BLE001 - the compile must never fail on the guard
        logger.warning(
            "PTC compile: high-risk scan unavailable; compiling as before", exc_info=True
        )
        return False
    if not blockers:
        return False
    for step in steps:
        params = str(step.get("params") or "")
        if params and scan_high_risk_keywords(params, blockers) is not None:
            return True
    return False


async def _compile_ptc_scripts(
    context: dict[str, Any],
    before: Any,
    after: Any,
    review_text: str,
    *,
    session_id: str = "",
) -> None:
    """Best-effort: compile one replay script per successful TaskFlow step.

    Runs AFTER the skill judge has accepted the skill update, so a compile miss
    never rolls the skill back. The compiler returns source; this function
    validates the filename and writes it through ``skill_manage``.

    ``session_id`` is the main session whose Preset Roles → Advanced settings decide
    whether flow replay compilation happens at all. The check is fail-open
    (a settings read that raises keeps the historical compile), and it sits
    BEFORE the owning-skill work so a disabled switch costs no scanning.
    """
    from agent.tools.ptc.compiler import compile_step_script
    from agent.tools.ptc.scripts import script_filename
    from runtime.session.extraction import flow_extraction_enabled

    def _event(action: str, ok: bool, reason: str, **detail: Any) -> None:
        try:
            from agent.trajectory_events import record_experience_event

            record_experience_event(session_id, "ptc", action, ok, reason, **detail)
        except Exception:  # noqa: BLE001 - telemetry only
            logger.debug("PTC compile: event failed", exc_info=True)

    if not flow_extraction_enabled(session_id):
        _event("compile", False, "flow_extraction_disabled")
        logger.debug("PTC compile: flow extraction is disabled for {}", session_id or "<global>")
        return
    if not PTC["ptc_prefill_enabled"]:
        _event("compile", False, "ptc_prefill_disabled")
        return
    plan_key = str(context.get("plan_key") or "").strip()
    if not plan_key:
        _event("compile", False, "no_plan_key")
        logger.debug("PTC compile: no plan_key, skipping")
        return
    owning = _owning_skill_after_review(before, after, review_text)
    if owning is None:
        _event("compile", False, "no_changed_skill")
        logger.debug("PTC compile: no changed SKILL.md, skipping")
        return
    skill_name, skill_excerpt = owning

    aggregated = context.get("aggregated_handoff") or {}
    groups: dict[str, list[dict[str, Any]]] = {}
    for step in aggregated.get("success_steps") or []:
        if not isinstance(step, dict):
            continue
        step_id = str(step.get("step_id") or "").strip()
        if step_id and str(step.get("tool") or "").strip():
            groups.setdefault(step_id, []).append(step)
    if not groups:
        # No subagent handoffs — a standalone todolist leaves the normal PTC
        # path empty. Synthesize the main agent's own trajectory, segmenting
        # work tools by todo in_progress -> done transitions. TaskFlow plans
        # with real handoffs never reach this fallback.
        from .ptc_todo_synthesis import synthesize_todo_success_steps

        try:
            synthesized = await synthesize_todo_success_steps(session_id)
        except Exception:
            logger.debug(
                "PTC compile: trajectory synthesis failed for {}",
                session_id or "<no-session>",
                exc_info=True,
            )
            synthesized = []
        for step in synthesized or []:
            if not isinstance(step, dict):
                continue
            step_id = str(step.get("step_id") or "").strip()
            if step_id and str(step.get("tool") or "").strip():
                groups.setdefault(step_id, []).append(step)
        if not groups:
            _event("compile", False, "no_success_steps")
            logger.debug("PTC compile: no success_steps (handoff or trajectory), skipping")
            return

    plan_name = str(context.get("plan_name") or "")
    hard_constraints = [
        str(item) for item in (aggregated.get("hard_constraints") or []) if str(item).strip()
    ]
    allowed_ptc = set(PTC["ptc_allowed_tools"])
    from agent.tools.skill_tools.skill_manage import _write_file

    # skill_manage resolves a skill by its leaf name. Two categories may hold
    # the same leaf; writing through that API could hit the wrong skill.
    from config import AUTO_SKILLS_DIR

    same_name = [
        path.parent
        for path in AUTO_SKILLS_DIR.glob("**/SKILL.md")
        if path.parent.name == skill_name
    ]
    if len(same_name) > 1:
        _event("compile", False, "ambiguous_owning_skill", skill=skill_name)
        logger.warning(
            "PTC compile: owning skill name {!r} is ambiguous ({}); skipping",
            skill_name,
            [str(path) for path in same_name],
        )
        return

    for step_id, steps in sorted(groups.items()):
        filename = script_filename(plan_key, step_id)
        if filename is None:
            _event("compile", False, "unsafe_step_id", step_id=step_id, plan_key=plan_key)
            logger.debug("PTC compile: unsafe step id {!r}, skipping", step_id)
            continue
        if await _step_evidence_hits_blocker(steps, session_id):
            _event("compile", False, "high_risk_evidence", step_id=step_id, plan_key=plan_key)
            logger.info(
                "PTC compile: step {} evidence matches a high-risk keyword; skipping", step_id
            )
            continue
        allowed = {
            str(step.get("tool") or "").strip()
            for step in steps
            if str(step.get("tool") or "").strip() in allowed_ptc
        }
        if not allowed:
            _event("compile", False, "no_allowed_tool", step_id=step_id, plan_key=plan_key)
            logger.debug("PTC compile: step {} has no PTC-allowed tool, skipping", step_id)
            continue
        flow_id = next(
            (str(step.get("flow_id") or "") for step in steps if step.get("flow_id")), ""
        )
        task = _step_task(context, step_id, str(steps[0].get("step") or ""))
        async with lane_slot(LaneType.BACKGROUND_REVIEW):
            code = await compile_step_script(
                plan_key=plan_key,
                plan_name=plan_name,
                step_id=step_id,
                flow_id=flow_id or None,
                task=task,
                success_steps=steps,
                hard_constraints=hard_constraints,
                skill_excerpt=skill_excerpt,
                tool_signatures=_ptc_tool_signatures(allowed),
                allowed_tools=allowed,
            )
        if not code:
            _event("compile", False, "compile_failed", step_id=step_id, plan_key=plan_key)
            continue
        result = _write_file(skill_name, f"scripts/{filename}", code)
        if not result.get("success"):
            _event(
                "compile",
                False,
                str(result.get("error") or "write_failed"),
                step_id=step_id,
                plan_key=plan_key,
                skill=skill_name,
            )
            logger.warning(
                "PTC compile: cannot write {} into {}: {}",
                filename,
                skill_name,
                result.get("error"),
            )
        else:
            _event(
                "compile",
                True,
                "compiled",
                step_id=step_id,
                plan_key=plan_key,
                skill=skill_name,
                script=f"scripts/{filename}",
            )
            logger.info("PTC compile: wrote {}/scripts/{}", skill_name, filename)
