"""Main-agent tool for compiling and replaying verified LDW workflows."""

from __future__ import annotations

import json
from typing import Any, Literal

from langchain_core.tools import BaseTool
from langchain_core.tools.base import ArgsSchema
from pydantic import BaseModel, Field

from agent.tools.pub_base import SessionId, resolve_tool_session_id
from agent.tools.todolist.knowledge.identity import resolve_session_plan_identity

from .compiler import compile_plan_to_workflow
from .replay import replay_count, replay_plan, resolve_plan_knowledge

from config.features import LDW
from .scripts import find_ldw_script, write_ldw_script


class WorkflowReplayInput(BaseModel):
    """Arguments for ``workflow_replay``."""

    action: Literal["status", "compile", "replay"] = Field(
        default="status",
        description="status: inspect; compile: build ldw__<plan_key>.py from the current flow; replay: run LDW.",
    )
    variant_input: str = Field(
        default="",
        description="The current task's concrete input; it partitions the journal and feeds every step.",
    )
    flow_id: str = Field(
        default="", description="TaskFlow flow id; empty finds the session's first flow."
    )
    plan_key: str = Field(
        default="", description="Plan identity key; empty resolves it from the session."
    )
    force: bool = Field(
        default=False, description="Compile/replay even below the replay-count threshold."
    )
    session_id: SessionId = ""


class WorkflowReplayTool(BaseTool):
    """Compile or replay a verified plan through the vendored LDW core."""

    name: str = "workflow_replay"
    description: str = (
        "Replay a previously verified TaskFlow plan through langchain-dynamic-workflow "
        "(LDW), or inspect/compile its LDW workflow. Use only when the user asks to "
        "replay a known plan; ordinary new work should use TaskFlow. `status` is "
        "read-only; `compile` writes a skill script; `replay` may run leaves."
    )
    args_schema: ArgsSchema | None = WorkflowReplayInput
    metadata: dict[str, Any] | None = {
        "scope": "main_only",
        "concurrent_safe": False,
        "compactable": False,
        "prune_summary": "workflow replay",
        "idempotent": False,
        "idempotent_actions": ("status",),
        "side_effect_scope": "session",
    }

    def _run(self, **kwargs) -> str:
        import asyncio

        return asyncio.run(self._arun(**kwargs))

    async def _arun(
        self,
        action: Literal["status", "compile", "replay"] = "status",
        variant_input: str = "",
        flow_id: str = "",
        plan_key: str = "",
        force: bool = False,
        session_id: str = "",
        run_manager=None,
        **_kwargs,
    ) -> str:
        sid = resolve_tool_session_id(session_id, run_manager)
        if not sid:
            return json.dumps({"ok": False, "error": "no session id"}, ensure_ascii=False)
        identity = resolve_session_plan_identity(sid)
        requested_key = plan_key

        def _source(knowledge: dict) -> str:
            return "flow" if str(knowledge.get("flow_id") or "").strip() else "todolist"

        def _select(
            items: list[dict],
        ) -> list[tuple[dict, str]]:
            """Filter independent building blocks by an explicit plan_key."""
            selected: list[tuple[dict, str]] = []
            for knowledge in items:
                own_key = str(knowledge.get("plan_key") or "").strip()
                effective_key = requested_key or own_key or (identity.key if identity else "")
                if requested_key and own_key and own_key != requested_key:
                    continue
                if not effective_key:
                    continue
                selected.append((knowledge, effective_key))
            return selected

        if action == "status":
            from runtime.session.extraction import flow_extraction_enabled

            items = resolve_plan_knowledge(sid, flow_id=flow_id)
            if not items:
                return json.dumps({"ok": False, "error": "no plan identity"}, ensure_ascii=False)
            selected = _select(items)
            if not selected:
                return json.dumps(
                    {"ok": False, "error": "no plan item matches plan_key"}, ensure_ascii=False
                )
            scripts: list[dict[str, Any]] = []
            for knowledge, effective_key in selected:
                script = find_ldw_script(effective_key)
                scripts.append(
                    {
                        "plan_key": effective_key,
                        "source": _source(knowledge),
                        "replay_count": replay_count(effective_key),
                        "script": str(script) if script else None,
                    }
                )
            first = scripts[0]
            return json.dumps(
                {
                    "ok": True,
                    "enabled": bool(LDW["enabled"]),
                    "flow_extraction_enabled": flow_extraction_enabled(sid),
                    "plan_key": first["plan_key"],
                    "replay_count": first["replay_count"],
                    "min_replays": int(LDW["min_replays"]),
                    "script": first["script"],
                    "has_flow": any(
                        str(knowledge.get("flow_id") or "").strip() for knowledge, _ in selected
                    ),
                    "flow_id": next(
                        (
                            str(knowledge.get("flow_id") or "").strip()
                            for knowledge, _ in selected
                            if str(knowledge.get("flow_id") or "").strip()
                        ),
                        flow_id or None,
                    ),
                    "items": scripts,
                },
                ensure_ascii=False,
            )
        if action == "compile":
            # Preset Roles → Advanced: flow replay compilation is global-only. Refuse a
            # manual compile while it is off; an existing script still replays.
            from runtime.session.extraction import flow_extraction_enabled

            if not flow_extraction_enabled(sid):
                return json.dumps(
                    {
                        "ok": False,
                        "error": (
                            "flow extraction is disabled in settings; "
                            "enable it in Presets & Role → Advanced"
                        ),
                    },
                    ensure_ascii=False,
                )
            items = resolve_plan_knowledge(sid, flow_id=flow_id)
            if not items:
                return json.dumps(
                    {
                        "ok": False,
                        "error": "no TaskFlow DAG or standalone todolist for this plan",
                    },
                    ensure_ascii=False,
                )
            selected = _select(items)
            if not selected:
                return json.dumps(
                    {"ok": False, "error": "no plan item matches plan_key"}, ensure_ascii=False
                )
            results: list[dict[str, Any]] = []
            for knowledge, effective_key in selected:
                meta = compile_plan_to_workflow(knowledge)
                path = write_ldw_script(effective_key, meta)
                results.append(
                    {
                        "plan_key": effective_key,
                        "source": _source(knowledge),
                        "script": str(path) if path else None,
                    }
                )
            first = results[0]
            return json.dumps(
                {
                    "ok": all(result["script"] for result in results),
                    "plan_key": first["plan_key"],
                    "script": first["script"],
                    "items": results,
                },
                ensure_ascii=False,
            )
        items = resolve_plan_knowledge(sid, flow_id=flow_id)
        if not items:
            return json.dumps({"ok": False, "error": "no plan identity"}, ensure_ascii=False)
        selected = _select(items)
        if not selected:
            return json.dumps(
                {"ok": False, "error": "no plan item matches plan_key"}, ensure_ascii=False
            )
        outcomes: list[dict[str, Any]] = []
        for knowledge, effective_key in selected:
            outcome = await replay_plan(
                sid,
                plan_key=effective_key,
                variant_input=variant_input,
                flow_id=knowledge.get("flow_id") or flow_id,
                force=force,
            )
            outcomes.append(
                {
                    "plan_key": effective_key,
                    "source": _source(knowledge),
                    **outcome,
                }
            )
        first = outcomes[0]
        return json.dumps(
            {
                "ok": all(
                    outcome.get("status") in ("ok", "taskflow", "degraded") for outcome in outcomes
                ),
                **first,
                "items": outcomes,
            },
            ensure_ascii=False,
        )


def build_workflow_replay_tool() -> BaseTool:
    """Factory used by the main tool registry."""
    return WorkflowReplayTool()
