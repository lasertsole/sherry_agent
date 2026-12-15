"""2-way configuration combination matrix (28 pairwise cells).

Each cell sets two independent feature flags to their alternative values and
checks the value through the same registry read path a consumer uses. No agent
or LLM is started; this is a binding/initialization smoke matrix.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from tests.support.combination_matrix import (
    config_cell_id,
    pairs,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_PARAMS = [
    pytest.param(
        left,
        right,
        marks=pytest.mark.combination(
            config_cell_id(left, right),
            kind="config",
            layer="backend",
            expected="both alternative values bind at the consumer read path",
        ),
    )
    for left, right in pairs()
]


@pytest.mark.parametrize(("left", "right"), _PARAMS)
def test_pair_binds_both_alternatives(left, right) -> None:
    """Two alternative config values must be readable together."""
    with (
        patch.dict(left.registry, {left.key: left.alternative}),
        patch.dict(right.registry, {right.key: right.alternative}),
    ):
        assert left.read() == left.alternative
        assert right.read() == right.alternative
