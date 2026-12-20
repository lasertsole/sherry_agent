"""Property tests for the token estimator used by compaction guards."""

from __future__ import annotations

import pytest
from hypothesis import given, strategies as st

from pub.func.estimate_tokens import estimate_text_tokens

pytestmark = [pytest.mark.property, pytest.mark.unit]


@given(text=st.text(max_size=256))
def test_adding_ascii_never_decreases_tokens(text: str) -> None:
    """Appending one ASCII char cannot reduce the estimated token count."""
    assert estimate_text_tokens(text + "a") >= estimate_text_tokens(text)


@given(chunks=st.lists(st.text(max_size=32), max_size=12))
def test_whole_text_estimate_is_at_least_each_chunk(chunks: list[str]) -> None:
    """The concatenated text must estimate no less than any individual chunk."""
    whole = estimate_text_tokens("".join(chunks))
    assert all(estimate_text_tokens(chunk) <= whole for chunk in chunks)
