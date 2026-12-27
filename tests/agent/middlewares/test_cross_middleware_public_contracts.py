"""D19 step 1: public contracts replacing cross-middleware private imports.

Two pure helpers used to be imported across middleware boundaries via their
underscore-prefixed names (``_watermark_key``, ``_is_internal_completion``).
They now have public names as the ownership contract, while the original private
names remain as aliases so existing callers and monkeypatches stay effective.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.middlewares import context_eviction, iteration_budget
from agent.middlewares.message_persistence import prepare
from agent.middlewares.subagent_completion_drain import core as drain_core

pytestmark = [pytest.mark.unit]


def test_watermark_key_public_and_private_alias_are_identical():
    assert prepare._watermark_key is prepare.watermark_key
    assert "watermark_key" in prepare.__all__
    assert context_eviction.core.watermark_key is prepare.watermark_key

    msg = SimpleNamespace(id="msg-1", content="hello", type="human", additional_kwargs={})
    assert prepare.watermark_key(msg) == "msg-1"


def test_is_internal_completion_public_and_private_alias_are_identical():
    assert drain_core._is_internal_completion is drain_core.is_internal_completion
    assert "is_internal_completion" in drain_core.__all__
    assert iteration_budget.core.is_internal_completion is drain_core.is_internal_completion

    internal = SimpleNamespace(metadata={"internal": True, "provenance": "subagent_completion"})
    other = SimpleNamespace(metadata={"internal": True, "provenance": "something_else"})
    assert drain_core.is_internal_completion(internal) is True
    assert drain_core.is_internal_completion(other) is False
