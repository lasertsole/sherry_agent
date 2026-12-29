"""Shared background-review scaffolding: locks and the session model/tool selectors.

The fork AGENTS themselves are built by the unified ``agent/fork.py``
(``build_fork_agent`` / ``fork_agent``); this module keeps only the pieces the
review jobs share around that call:

* the cross-job in-flight locks and the task-retention set;
* ``_session_tool_face`` — the session's tool list in the main face's order,
  for prefix-cache parity;
* ``_build_session_model`` — a fresh main-model instance matching the session's
  last turn (override + thinking variant), also for prefix parity.
"""

import asyncio
from typing import Any

from langchain_core.tools import BaseTool

from agent.fork import ForkStateSchema
from runtime import StateKey, state_register_mem

#: Every fork's state schema (``session_id`` carried through the graph).
StateSchema = ForkStateSchema


_SKILL_REVIEW_LOCK_KEY = StateKey.SKILL_REVIEW_LOCK


_BACKGROUND_REVIEW_MEMORY_LOCK_KEY = StateKey.BACKGROUND_REVIEW_MEMORY_LOCK


# Keeps scheduled background-review coroutines referenced until they complete (asyncio
# holds only weak references to tasks).
_BACKGROUND_REVIEW_TASKS: set[asyncio.Task[None]] = set()


def _background_reviews_locked(session_id: str) -> bool:
    """True while a memory review or skill review is in flight."""
    return bool(
        state_register_mem.get_state(session_id, _BACKGROUND_REVIEW_MEMORY_LOCK_KEY, False)
        or state_register_mem.get_state(session_id, _SKILL_REVIEW_LOCK_KEY, False)
    )


def _session_tool_face(session_id: str) -> list[BaseTool]:
    """The tools the session's turn actually binds, in the same order.

    The provider's prefix cache is keyed on the request prefix, and the tool
    block is part of it — a review that binds a different tool list (or a
    different order) misses the cache at the very first token. Every main tool
    is always available now (the per-session tool selection was removed), so the
    review mirrors the process-wide list verbatim.
    """
    from agent import get_agent_tools

    return list(get_agent_tools())


def _build_session_model(session_id: str) -> Any:
    """A fresh main-model instance matching this session's last turn.

    Built from the CONFIGURATION the turn used (``current_session_model_config``)
    rather than a captured instance: the graph is rebuilt — and its transport
    pools closed — every turn, so a captured client can outlive its loop;
    a fresh instance with the same provider/model/thinking/temperature
    serialises the identical body and still hits the provider's prefix cache.
    No descriptor known (no main-chain call yet in this process, e.g. a session
    restored from disk right at a compaction) builds the env-default model.
    """
    from agent.middlewares.thinking_control.core import current_session_model_config

    # models/__init__ exports lazily via __getattr__ (invisible to pyright);
    # resolving the package attributes at CALL time is the seam tests patch.
    from models import build_main_llm, build_main_llm_for_profile  # pyright: ignore[reportAttributeAccessIssue]

    config = current_session_model_config(session_id) or {}
    override = config.get("override")
    temperature = config.get("temperature")
    thinking_kwargs = dict(config.get("thinking_kwargs") or {})
    custom_mapping = config.get("custom_mapping") or None
    # The learned model-cap label's THINKING aspect applies to background
    # reviews too: a review is a MULTI-TURN call (prefix + instruction), and on
    # a reasoning-mode model that rejects exactly that (deepseek-flash: "The
    # `reasoning_content` in the thinking mode must be passed back") every
    # review dies 400 — fail-open, so each compaction silently skips its
    # review. A session whose turn config was never recorded (a child session)
    # would otherwise rebuild the env default with thinking ON; the persisted
    # degradation label overrides that for its model.
    from agent.tools.subagent import model_caps

    if override:
        cap_provider = str(override.get("provider") or "")
        cap_model = str(override.get("model") or "")
    else:
        from models.LLMs.main_llm import api_name as _main_model, model_provider as _main_provider

        cap_provider, cap_model = str(_main_provider or ""), str(_main_model or "")
    if (
        cap_model
        and model_caps.strategy_for(model_caps.get_level(cap_provider, cap_model)).thinking_off
    ):
        thinking_kwargs["thinking"] = False
    if override:
        return build_main_llm_for_profile(
            provider=override.get("provider"),
            model=override["model"],
            api_key=override.get("api_key"),
            base_url=override.get("base_url"),
            temperature=temperature,
            custom_mapping=custom_mapping,
            **thinking_kwargs,
        )
    return build_main_llm(temperature=temperature, custom_mapping=custom_mapping, **thinking_kwargs)
