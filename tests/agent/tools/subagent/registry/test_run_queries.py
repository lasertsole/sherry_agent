"""Business-identity registry queries: expert / team / superagent ticket label."""

from __future__ import annotations

import pytest

from agent.tools.subagent.registry import (
    clear,
    find_run_by_label,
    list_runs_for_expert,
    list_runs_for_team,
)
from agent.tools.subagent.registry import __all__ as registry_exports
from agent.tools.subagent.registry.memory import set_run
from agent.tools.subagent.types.registry import SubagentRunRecord

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clean():
    clear()
    yield
    clear()


def _make_run(run_id: str, **fields: str | None) -> SubagentRunRecord:
    run = SubagentRunRecord(
        run_id=run_id,
        child_session_key=f"agent:main:subagent:{run_id}",
        requester_session_key="agent:main:session:requester",
        task=f"task {run_id}",
        **fields,
    )
    set_run(run)
    return run


def test_business_queries_are_exported_from_registry_root():
    assert {"list_runs_for_expert", "list_runs_for_team", "find_run_by_label"} <= set(
        registry_exports
    )


def test_list_runs_for_expert_matches_only_the_named_expert():
    alice_a = _make_run("a1", expert_id="alice")
    alice_b = _make_run("a2", expert_id="alice")
    _make_run("b1", expert_id="bob")
    _make_run("none", expert_id=None)

    assert {run.run_id for run in list_runs_for_expert("alice")} == {
        alice_a.run_id,
        alice_b.run_id,
    }
    assert list_runs_for_expert("nobody") == []


def test_list_runs_for_team_matches_only_the_bound_team():
    team_a = _make_run("a1", team_id="team-x")
    _make_run("b1", team_id="team-y")
    _make_run("none", team_id=None)

    assert [run.run_id for run in list_runs_for_team("team-x")] == [team_a.run_id]
    assert list_runs_for_team("unbound") == []


def test_find_run_by_label_returns_the_ticket_owner_only():
    ticket = _make_run("a1", label="t-0123456789abcdef")
    _make_run("b1", label="t-ffffffffffffffff")
    _make_run("none", label=None)

    assert find_run_by_label("t-0123456789abcdef") is ticket
    assert find_run_by_label("missing-ticket") is None
    assert find_run_by_label("") is None
