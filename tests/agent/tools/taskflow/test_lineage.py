"""Flow lineage: ``resumed_from`` / ``superseded_by`` and the active-read filter.

A flow that replaces an earlier one records the pair — the successor's
``resumed_from`` pointer and the predecessor's ``superseded_by`` back-pointer —
so the evolution is traceable, while the replaced flow stops counting as an
active flow (the continuation enforcer, the progress panel and the per-session
flow cap all read through ``get_active_flows_sync``). The columns live in the
current schema; rows with no lineage keep NULL (= no link).
"""

from agent.tools.taskflow.tools._shared import tool_coroutine
from pathlib import Path

import pytest

from agent.tools.taskflow.config import TaskFlowStatus
from agent.tools.taskflow.registry import store_sqlite
from agent.tools.taskflow.tools.taskflow_create import taskflow_create
from agent.tools.taskflow.tools.taskflow_summary import taskflow_summary

pytestmark = [pytest.mark.unit]

_SESSION = "sess-lineage"


async def _create(flow_id: str, *, resumed_from: str | None = None) -> str:
    return await tool_coroutine(taskflow_create)(
        session_id=_SESSION,
        flow_id=flow_id,
        description=f"lineage probe {flow_id}",
        resumed_from=resumed_from,
    )


@pytest.mark.asyncio
async def test_create_without_a_predecessor_leaves_both_pointers_null(isolated_db: Path):
    out = await _create("flow-solo")

    assert out.startswith("TaskFlow created"), out
    flow = await store_sqlite.get_flow("flow-solo", _SESSION)
    assert flow is not None
    assert flow["resumed_from"] is None
    assert flow["superseded_by"] is None


@pytest.mark.asyncio
async def test_replacing_a_flow_stamps_both_pointers(isolated_db: Path):
    assert (await _create("flow-old")).startswith("TaskFlow created")

    out = await _create("flow-new", resumed_from="flow-old")

    assert out.startswith("TaskFlow created"), out
    assert "resumed_from=flow-old" in out

    successor = await store_sqlite.get_flow("flow-new", _SESSION)
    assert successor is not None
    assert successor["resumed_from"] == "flow-old"
    assert successor["superseded_by"] is None

    predecessor = await store_sqlite.get_flow("flow-old", _SESSION)
    assert predecessor is not None
    assert predecessor["superseded_by"] == "flow-new"
    assert predecessor["resumed_from"] is None
    # Superseding makes the predecessor terminal, so it BUMPS the revision: a
    # writer still holding the pre-supersede revision must lose its CAS rather
    # than resurrect a cancelled flow.
    assert predecessor["expected_revision"] == 2
    assert predecessor["status"] == TaskFlowStatus.CANCELLED.value
    assert predecessor["terminal_reason"] == "superseded"


@pytest.mark.asyncio
async def test_a_superseded_flow_leaves_the_active_read_but_stays_on_the_board(
    isolated_db: Path,
):
    await _create("flow-doomed")
    assert [f["flow_id"] for f in store_sqlite.get_active_flows_sync(_SESSION)] == ["flow-doomed"]

    await _create("flow-heir", resumed_from="flow-doomed")

    active = [f["flow_id"] for f in store_sqlite.get_active_flows_sync(_SESSION)]
    assert active == ["flow-heir"]
    # The history view still shows it, with the back-pointer attached.
    board = {f["flow_id"]: f for f in store_sqlite.get_all_flows_sync(_SESSION, "all")}
    assert set(board) == {"flow-doomed", "flow-heir"}
    assert board["flow-doomed"]["superseded_by"] == "flow-heir"


@pytest.mark.asyncio
async def test_unknown_predecessor_is_refused_without_creating_anything(isolated_db: Path):
    out = await _create("flow-orphan", resumed_from="flow-missing")

    assert out.startswith("Error:"), out
    assert "flow-missing" in out
    assert await store_sqlite.get_flow("flow-orphan", _SESSION) is None


@pytest.mark.asyncio
async def test_a_self_referential_lineage_is_refused(isolated_db: Path):
    out = await _create("flow-ouroboros", resumed_from="flow-ouroboros")

    assert out.startswith("Error:"), out
    assert await store_sqlite.get_flow("flow-ouroboros", _SESSION) is None


@pytest.mark.asyncio
async def test_summary_names_the_lineage(isolated_db: Path):
    await _create("flow-ancestor")
    await _create("flow-descendant", resumed_from="flow-ancestor")

    descendant = await tool_coroutine(taskflow_summary)(
        flow_id="flow-descendant", session_id=_SESSION
    )
    ancestor = await tool_coroutine(taskflow_summary)(flow_id="flow-ancestor", session_id=_SESSION)

    assert "resumed_from: flow-ancestor" in descendant
    assert "superseded_by: flow-descendant" in ancestor


@pytest.mark.asyncio
async def test_mark_superseded_is_session_scoped(isolated_db: Path):
    await _create("flow-mine")

    marked = await store_sqlite.mark_flow_superseded(
        "flow-mine", "flow-elsewhere", session_id="some-other-session"
    )

    assert marked is False
    flow = await store_sqlite.get_flow("flow-mine", _SESSION)
    assert flow is not None
    assert flow["superseded_by"] is None


@pytest.mark.asyncio
async def test_a_pre_supersede_revision_loses_its_cas(isolated_db: Path):
    """P3-8: superseding bumps the revision, so a stale writer cannot resurrect.

    Without the bump, a caller that read the flow before the supersede would
    still match the revision and be free to write a plan into a flow that is now
    CANCELLED — the successor and the zombie would both be live.
    """
    assert (await _create("flow-old")).startswith("TaskFlow created")
    before = await store_sqlite.get_flow("flow-old", _SESSION)
    assert before is not None

    await store_sqlite.mark_flow_superseded("flow-old", "flow-new", session_id=_SESSION)

    with pytest.raises(store_sqlite.FlowConflictError):
        await store_sqlite.update_flow(
            "flow-old",
            before["expected_revision"],
            session_id=_SESSION,
            state={"steps": [], "results": []},
        )
