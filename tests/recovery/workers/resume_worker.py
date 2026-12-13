"""Worker: reopen the checkpoint after a crash and heal the dangling turn.

Prints one JSON object; the parent asserts on it. Runs against the same temp
SHERRY_HOME/SHERRY_WORKSPACE_DIR as the crashed worker.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _has_dangling(messages: list[object]) -> bool:
    answered: set[str] = set()
    pending: set[str] = set()
    for message in messages:
        kind = getattr(message, "type", "")
        if kind == "tool":
            answered.add(str(getattr(message, "tool_call_id", "") or ""))
        elif kind == "ai":
            for call in getattr(message, "tool_calls", None) or []:
                if isinstance(call, dict):
                    pending.add(str(call.get("id") or ""))
    return bool(pending - answered)


async def main() -> None:
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from agent.checkpointer.async_sqlite_checkpointer import build_async_sqlite_checkpointer
    from agent.state_port import heal_interrupted_turn
    from pub.func import build_agent_config

    session_id = os.environ["RECOVERY_SESSION_ID"]
    checkpointer = await build_async_sqlite_checkpointer()
    model = GenericFakeChatModel(messages=iter([AIMessage(content="noop")]))
    graph = create_agent(model=model, tools=[], checkpointer=checkpointer, system_prompt="x")
    config = build_agent_config(session_id)

    before = await graph.aget_state(config)
    messages = list((before.values or {}).get("messages", []))
    dangling_before = _has_dangling(messages)

    result = await heal_interrupted_turn(session_id, config, "", "cancelled", graph=graph)

    after = await graph.aget_state(config)
    healed_messages = list((after.values or {}).get("messages", []))
    marker = next(
        (
            message
            for message in healed_messages
            if str(getattr(message, "id", "") or "").startswith("interrupted-")
        ),
        None,
    )
    print(
        json.dumps(
            {
                "dangling_before": dangling_before,
                "healed_calls": int(result.healed_calls),
                "marker_written": bool(result.wrote_checkpointer),
                "marker_present": marker is not None,
                "dangling_after": _has_dangling(healed_messages),
                "message_count": len(healed_messages),
            }
        ),
        flush=True,
    )
    await checkpointer.aclose()


if __name__ == "__main__":
    asyncio.run(main())
