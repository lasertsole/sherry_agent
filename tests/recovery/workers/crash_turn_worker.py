"""Worker: create a dangling tool-call checkpoint, signal readiness, then park.

Run by the parent recovery test under a temp SHERRY_HOME/SHERRY_WORKSPACE_DIR.
The parent SIGKILLs this process; a second worker resumes from the same
checkpoint and heals the dangling call.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


async def main() -> None:
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage, HumanMessage

    from agent.checkpointer.async_sqlite_checkpointer import build_async_sqlite_checkpointer
    from pub.func import build_agent_config

    session_id = os.environ["RECOVERY_SESSION_ID"]
    marker = Path(os.environ["RECOVERY_MARKER"])
    checkpointer = await build_async_sqlite_checkpointer()
    model = GenericFakeChatModel(messages=iter([AIMessage(content="noop")]))
    graph = create_agent(model=model, tools=[], checkpointer=checkpointer, system_prompt="x")
    config = build_agent_config(session_id)
    dangling = [
        HumanMessage(content="run the tool"),
        AIMessage(
            content="",
            tool_calls=[{"id": "call-1", "name": "terminal", "args": {"commands": ["sleep 30"]}}],
        ),
    ]
    await graph.aupdate_state(config, {"messages": dangling}, as_node="model")
    marker.write_text("checkpoint-written", encoding="utf-8")
    # Park until the parent kills the process group.
    while True:
        time.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
