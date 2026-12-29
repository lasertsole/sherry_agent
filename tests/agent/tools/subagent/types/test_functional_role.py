"""FunctionalRole enum values (two runtime modes) and legacy migration."""

import pytest

from agent.tools.subagent.types import (
    ROLE_MIGRATION,
    SPAWN_ALLOWED_CHILD_ROLES,
    FunctionalRole,
    SubagentRunRecord,
)
from agent.tools.subagent.types.functional_role import migrate_role_name

pytestmark = [pytest.mark.unit]


class TestFunctionalRoleEnum:
    def test_enum_values(self):
        assert FunctionalRole.EXECUTOR == "executor"
        assert FunctionalRole.EXPLORE == "explore"

    def test_two_members(self):
        assert len(FunctionalRole) == 2

    def test_value_lookup(self):
        assert FunctionalRole("executor") is FunctionalRole.EXECUTOR
        assert FunctionalRole("explore") is FunctionalRole.EXPLORE

    def test_unknown_value_raises(self):
        with pytest.raises(ValueError):
            FunctionalRole("wizard")

    def test_legacy_names_migrate(self):
        assert ROLE_MIGRATION == {
            "general": "executor",
            "researcher": "explore",
            "librarian": "explore",
        }
        assert migrate_role_name("general") == "executor"
        assert migrate_role_name("researcher") == "explore"
        assert migrate_role_name("librarian") == "explore"
        assert migrate_role_name("explore") == "explore"
        assert migrate_role_name("unknown") == "unknown"

    def test_spawn_allow_list(self):
        assert SPAWN_ALLOWED_CHILD_ROLES[FunctionalRole.EXECUTOR] == {
            FunctionalRole.EXECUTOR,
            FunctionalRole.EXPLORE,
        }
        assert SPAWN_ALLOWED_CHILD_ROLES[FunctionalRole.EXPLORE] == {FunctionalRole.EXPLORE}


class TestRunRecordFunctionalRole:
    def test_defaults_to_executor(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="agent:main:subagent:x",
            requester_session_key="agent:main:session:p",
            task="t",
        )
        assert run.functional_role is FunctionalRole.EXECUTOR

    def test_legacy_payload_without_field_defaults_to_executor(self):
        payload = {
            "run_id": "r1",
            "child_session_key": "agent:main:subagent:x",
            "requester_session_key": "agent:main:session:p",
            "task": "t",
        }
        run = SubagentRunRecord.model_validate(payload)
        assert run.functional_role is FunctionalRole.EXECUTOR

    def test_explicit_role_roundtrips(self):
        run = SubagentRunRecord(
            run_id="r1",
            child_session_key="agent:main:subagent:x",
            requester_session_key="agent:main:session:p",
            task="t",
            functional_role=FunctionalRole.EXPLORE,
        )
        restored = SubagentRunRecord.model_validate(run.model_dump())
        assert restored.functional_role is FunctionalRole.EXPLORE
