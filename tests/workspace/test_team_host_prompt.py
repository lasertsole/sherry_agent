"""The opt-in expert-team host block in build_system_prompt (Mode 1 unchanged)."""

from __future__ import annotations

import pytest

from runtime import StateKey, state_register_db, state_register_mem
from workspace.prompt_builder import build_system_prompt

pytestmark = [pytest.mark.unit]


@pytest.fixture
def clean_session():
    sid = "team-prompt-test"
    for register in (state_register_mem, state_register_db):
        register.clear_session(sid)
    yield sid
    for register in (state_register_mem, state_register_db):
        register.clear_session(sid)


def test_mode1_prompt_has_no_host_block(clean_session):
    prompt = build_system_prompt(session_id=clean_session)
    assert "## Expert Team Host" not in prompt


def test_bound_session_gets_host_block(clean_session):
    state_register_mem.set_state(
        clean_session, StateKey.TEAM_HOST_PROMPT, "You coordinate; do not work."
    )
    state_register_db.set_state(
        clean_session, StateKey.TEAM_HOST_PROMPT, "You coordinate; do not work."
    )
    prompt = build_system_prompt(session_id=clean_session)
    assert "## Expert Team Host" in prompt
    assert "You coordinate; do not work." in prompt


def test_db_fallback_when_mem_missing(clean_session):
    state_register_db.set_state(clean_session, StateKey.TEAM_HOST_PROMPT, "DB-only persona.")
    prompt = build_system_prompt(session_id=clean_session)
    assert "DB-only persona." in prompt


def test_empty_host_prompt_is_noop(clean_session):
    state_register_mem.set_state(clean_session, StateKey.TEAM_HOST_PROMPT, "   ")
    prompt = build_system_prompt(session_id=clean_session)
    assert "## Expert Team Host" not in prompt
