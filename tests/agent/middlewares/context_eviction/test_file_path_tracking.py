"""File-path tracking lives in the _BOTH chain and writes to the ROOT session.

The main agent and every subagent register ContextEvictionMiddleware, so a file
tool call in either pipeline must record its path in ``state_register`` under
the *root* session id. Compression's ``_restore_recent_files`` reads that same
root-scoped list, which is what lets a post-compaction prompt re-inject the
file content instead of forcing a re-read.

Locked invariants:
- read_file / write_file / patch_file are tracked; other tools are ignored;
- both ``path`` and ``file_path`` argument spellings work;
- a child session id (``agent:<root>:subagent:<uuid>``) writes to ``<root>``;
- duplicates are collapsed and the list is capped at 20 entries;
- fail-open: a malformed tool call never raises.
"""

from __future__ import annotations

import pytest

from agent.middlewares.context_eviction.core import _track_file_path
from runtime import state_register_mem

pytestmark = [pytest.mark.unit]

_KEY = "_recent_file_paths"


def _child_sid(root: str) -> str:
    return f"agent:{root}:subagent:abc123"


def test_read_file_tracked_under_root_for_child_session(sid: str):
    child = _child_sid(sid)
    _track_file_path(child, {"name": "read_file", "args": {"path": "/repo/a.py"}})
    assert state_register_mem.get_state(sid, _KEY, []) == ["/repo/a.py"]
    assert state_register_mem.get_state(child, _KEY, []) == []


def test_write_file_and_patch_file_are_tracked(sid: str):
    for name in ("write_file", "patch_file"):
        _track_file_path(sid, {"name": name, "args": {"file_path": f"/repo/{name}.py"}})
    assert state_register_mem.get_state(sid, _KEY, []) == [
        "/repo/write_file.py",
        "/repo/patch_file.py",
    ]


def test_non_file_tools_are_ignored(sid: str):
    _track_file_path(sid, {"name": "terminal", "args": {"command": "cat /repo/a.py"}})
    assert state_register_mem.get_state(sid, _KEY, []) == []


def test_duplicate_paths_are_not_recorded_twice(sid: str):
    for _ in range(3):
        _track_file_path(sid, {"name": "read_file", "args": {"path": "/repo/a.py"}})
    assert state_register_mem.get_state(sid, _KEY, []) == ["/repo/a.py"]


def test_path_list_is_capped_at_twenty(sid: str):
    for i in range(25):
        _track_file_path(sid, {"name": "read_file", "args": {"path": f"/repo/f{i}.py"}})
    paths = state_register_mem.get_state(sid, _KEY, [])
    assert len(paths) == 20
    assert paths[0] == "/repo/f5.py"
    assert paths[-1] == "/repo/f24.py"


def test_swarm_child_session_also_writes_to_root(sid: str):
    swarm = f"agent:{sid}:swarm:worker-1"
    _track_file_path(swarm, {"name": "read_file", "args": {"path": "/repo/swarm.py"}})
    assert state_register_mem.get_state(sid, _KEY, []) == ["/repo/swarm.py"]


@pytest.mark.parametrize(
    "tool_call",
    [
        {},
        {"name": "read_file"},
        {"name": "read_file", "args": {}},
        {"name": "read_file", "args": {"path": ""}},
    ],
)
def test_malformed_tool_calls_are_fail_open(sid: str, tool_call: dict):
    _track_file_path(sid, tool_call)
    assert state_register_mem.get_state(sid, _KEY, []) == []
