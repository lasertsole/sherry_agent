"""The ``knowledge`` tool: plan-aware knowledge write / read / list.

Writes happen during skill review (background-review agent, on todo completion); reads
are on-demand lookups by the main agent before similar work. Access is isolated
per plan identity: a session may only read / write / list knowledge for plans
it is associated with (state ``plan_ref``, todos ``plan_ref``, or a boulder work
whose ``session_ids`` include the session — see ``ownership.py``), and the
storage key derives from the canonical plan path (``identity.py``), so
same-named plan files in different sessions are physically isolated while
collaborators of one plan file share a directory. Invalid input and ownership
denials are returned as ``"Error: ..."`` text — the repo's error-as-text
contract — never raised. The tool carries ``background_review``/``main_only`` metadata so
the background-review allowlist accepts it and the subagent tool policy keeps it on the
main agent.
"""

from typing import Annotated, Literal

from langchain_core.tools import tool
from langgraph.prebuilt.tool_node import InjectedState
from loguru import logger

from .identity import resolve_plan_identity
from .knowledge_store import KnowledgeStore, Layer


def _deny(action: str, plan_name: str, session_id: str) -> str:
    """Diagnosable denial: names both the plan and the reason."""
    logger.warning(
        "knowledge {} denied for plan '{}': not associated with session '{}'",
        action,
        plan_name,
        session_id,
    )
    return (
        f"Error: knowledge {action} denied for plan '{plan_name}': the plan is not "
        f"associated with this session ('{session_id}'). A plan is accessible only "
        "through the session's plan_ref, a todos plan_ref, or a boulder work whose "
        "session_ids include this session."
    )


def _deny_missing_session(action: str) -> str:
    """Denial when the graph state carried no session_id at all."""
    logger.warning("knowledge {} denied: no session_id available in state", action)
    return (
        f"Error: knowledge {action} denied: no session_id is available, so plan "
        "ownership cannot be verified."
    )


@tool("knowledge")
async def knowledge(
    action: Literal["write", "read", "list"],
    plan_name: str | None = None,
    layer: Layer | None = None,
    data: dict | None = None,
    position: int | None = None,
    wave_index: int | None = None,
    session_id: Annotated[str, InjectedState("session_id")] = "",
) -> str:
    """Plan-aware knowledge store. Write during extraction, read before similar work.

    Ownership isolation: a session can only access plans it is associated with
    (its plan_ref, a todo plan_ref, or a boulder work whose session_ids include
    the session). Multi-session work on the same plan stays fully available to
    every listed session.

    Actions:
      - write: Write knowledge data (background-review agent during skill review)
      - read:  Read knowledge for a plan (main agent, on-demand)
      - list:  List this session's plans that have knowledge files

    Read examples:
      knowledge(action="read", plan_name="implement-auth")
        -> Returns plan summary + task index
      knowledge(action="read", plan_name="implement-auth", layer="task", position=0)
        -> Returns full failure_set/success_path/method for task 0
      knowledge(action="read", plan_name="implement-auth", layer="wave", wave_index=0)
        -> Returns wave-level failure/success patterns
      knowledge(action="read", plan_name="implement-auth", layer="plan")
        -> Returns full plan summary
      knowledge(action="read", plan_name="implement-auth", layer="handoff")
        -> Returns the RAW code-merged handoff tree (per-layer experience data)
      knowledge(action="read", plan_name="implement-auth", layer="success")
        -> Returns the plan-level aggregate success steps (replayable order)

    Write examples:
      knowledge(action="write", plan_name="...", layer="task", position=0, data={...})
      knowledge(action="write", plan_name="...", layer="wave", wave_index=0, data={...})
      knowledge(action="write", plan_name="...", layer="plan", data={...})
      knowledge(action="write", plan_name="...", layer="success", data={"aggregate_success_steps": [...]})
    """
    sid = session_id if isinstance(session_id, str) else ""

    match action:
        case "write":
            if not plan_name or not data or not layer:
                return "Error: write requires plan_name, layer, and data"
            if not sid:
                return _deny_missing_session("write")
            identity = resolve_plan_identity(sid, plan_name)
            if identity is None:
                return _deny("write", plan_name, sid)
            try:
                path = await KnowledgeStore.write(
                    identity,
                    layer=layer,
                    data=data,
                    position=position,
                    wave_index=wave_index,
                )
            except ValueError as e:
                return f"Error: {e}"
            return f"Knowledge written to {path}"

        case "read":
            if not plan_name:
                return "Error: read requires plan_name"
            if not sid:
                return _deny_missing_session("read")
            identity = resolve_plan_identity(sid, plan_name)
            if identity is None:
                return _deny("read", plan_name, sid)
            return KnowledgeStore.read_formatted(
                identity,
                layer=layer,
                position=position,
                wave_index=wave_index,
            )

        case "list":
            if not sid:
                logger.debug("knowledge list: empty session_id; no plans to list")
                return "No knowledge files found."
            plans = KnowledgeStore.list_plans(sid)
            if not plans:
                return "No knowledge files found."
            lines = ["Available plans with knowledge:"]
            for identity in plans:
                summary = KnowledgeStore.read_summary(identity)
                method = summary.get("method", "unknown") if summary else None
                label = f"{identity.plan_name} (key: {identity.key}"
                lines.append(f"  - {label}, method: {method})" if method else f"  - {label})")
            return "\n".join(lines)

        case _:
            return f"Unknown action: {action}"


# Background-review allowlist + subagent tool-policy tags (mirrors skill_manage).
knowledge.metadata = {
    **(knowledge.metadata or {}),
    "background_review": True,
    "scope": "main_only",
    "idempotent": False,
    # read/list are lookups; write mutates the plan's knowledge file.
    "idempotent_actions": ("read", "list"),
}


__all__ = ["Layer", "knowledge"]
