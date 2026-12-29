"""Board scope and id validation tests."""

from __future__ import annotations

import pytest

from agent.tools.board.scope import (
    BoardScope,
    validate_board_id,
    validate_task_id,
)

pytestmark = [pytest.mark.unit]


def test_board_scope_context_var_set_reset_require():
    assert BoardScope.current() is None
    token = BoardScope.set("alpha")
    try:
        assert BoardScope.current() == "alpha"
        assert BoardScope.require() == "alpha"
        assert BoardScope.require("beta") == "beta"
    finally:
        BoardScope.reset(token)
    assert BoardScope.current() is None


def test_id_validation_rejects_bad_values():
    assert validate_board_id("alpha-1") == "alpha-1"
    assert validate_task_id("task_1.sub") == "task_1.sub"
    with pytest.raises(ValueError):
        validate_board_id("Bad")
    with pytest.raises(ValueError):
        validate_task_id("../escape")
    with pytest.raises(ValueError):
        BoardScope.require()
