"""Business invariants of the summarization / context-compaction pipeline.

Field presence and types are covered by ``test_features_contracts``; this
module locks the threshold ordering, ratio ranges, protected-tool set and the
depth-budget formula that keep compaction bounded.
"""

import pytest

from config.features.agent_side.summarization import SUMMARIZATION, effective_summary_max_tokens

pytestmark = [pytest.mark.unit]


def test_compaction_thresholds_are_strictly_ordered() -> None:
    """Archive before memory; preemptive trim before reactive compression."""
    assert 0 < SUMMARIZATION["archive_threshold"] < SUMMARIZATION["memory_threshold"]
    assert (
        0
        < SUMMARIZATION["compress_ratio"]
        < SUMMARIZATION["preemptive_truncate_ratio"]
        < SUMMARIZATION["compression_trigger_ratio"]
        < 1
    )


def test_every_ratio_leaves_room_and_head_tail_fit_one_window() -> None:
    """A ratio of 1 would evict everything; head+tail must not overlap."""
    ratios = (
        SUMMARIZATION["compress_ratio"],
        SUMMARIZATION["preemptive_truncate_ratio"],
        SUMMARIZATION["compression_trigger_ratio"],
        SUMMARIZATION["preserve_ratio"],
        SUMMARIZATION["target_truncate_ratio"],
        SUMMARIZATION["last_turn_ratio_threshold"],
        SUMMARIZATION["truncate_budget_ratio"],
        SUMMARIZATION["min_effectiveness_pct"],
        SUMMARIZATION["microcompact_threshold_ratio"],
    )
    assert all(0 < ratio < 1 for ratio in ratios)
    assert SUMMARIZATION["content_head_ratio"] + SUMMARIZATION["content_tail_ratio"] <= 1


def test_token_budgets_run_from_aggressive_to_total() -> None:
    """Tighter trims must not exceed looser caps; preserved bounds stay ordered."""
    assert (
        0
        < SUMMARIZATION["aggressive_truncate_tokens"]
        < SUMMARIZATION["max_tool_output_tokens"]
        < SUMMARIZATION["summary_total_max_tokens"]
    )
    assert 0 < SUMMARIZATION["summary_item_tokens_short"] <= SUMMARIZATION["summary_item_tokens"]
    assert SUMMARIZATION["min_preserve_tokens"] < SUMMARIZATION["max_preserve_tokens"]


def test_protected_tools_is_a_non_empty_frozen_set() -> None:
    """A mutable set would let one tool drop protection for the whole run."""
    assert isinstance(SUMMARIZATION["protected_tools"], frozenset)
    assert SUMMARIZATION["protected_tools"]
    assert "memory" in SUMMARIZATION["protected_tools"]


def test_effective_summary_budget_grows_toward_shallow_layers() -> None:
    """Every level above the deepest gets the step for its extra history."""
    base = SUMMARIZATION["summary_total_max_tokens_base"]
    step = SUMMARIZATION["summary_total_max_tokens_depth_step"]
    max_depth = 4
    budgets = [effective_summary_max_tokens(depth, max_depth) for depth in range(max_depth + 1)]
    assert budgets == [base + (max_depth - depth) * step for depth in range(max_depth + 1)]
    assert budgets[-1] == base
    assert all(wide > narrow for wide, narrow in zip(budgets, budgets[1:]))


def test_effective_summary_budget_clamps_out_of_range_depths() -> None:
    """Depth outside [0, max_spawn_depth] cannot inflate or deflate the budget."""
    max_depth = 3
    base = SUMMARIZATION["summary_total_max_tokens_base"]
    step = SUMMARIZATION["summary_total_max_tokens_depth_step"]
    assert effective_summary_max_tokens(-100, max_depth) == effective_summary_max_tokens(
        0, max_depth
    )
    assert effective_summary_max_tokens(100, max_depth) == base
    assert effective_summary_max_tokens(max_depth, max_depth) == base
    assert effective_summary_max_tokens(0, max_depth) == base + max_depth * step
