"""Module tests for agent/middlewares/iteration_budget/core.py — IterationBudget."""

from tests.agent.middlewares._typing import as_any, as_state

import pytest
from unittest.mock import MagicMock, patch
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from runtime.session.core import SessionRegister
from runtime.session.state_register import StateRegisterMeM


pytestmark = [pytest.mark.module]


class _DictRegister:
    """Minimal non-singleton stand-in for the durable state register."""

    def __init__(self):
        self.values: dict[tuple[str, str], object] = {}

    def set_state(self, session_id: str, key: str, value: object) -> bool:
        self.values[(session_id, str(key))] = value
        return True

    def get_state(self, session_id: str, key: str, default: object = None) -> object:
        return self.values.get((session_id, str(key)), default)

    def delete_state(self, session_id: str, key: str) -> bool:
        return self.values.pop((session_id, str(key)), None) is not None


class TestIterationBudget:
    """Test the IterationBudget middleware."""

    @pytest.fixture
    def fresh_state_register(self, monkeypatch):
        """Provide a fresh StateRegisterMeM."""
        monkeypatch.delitem(SessionRegister._instances, StateRegisterMeM, raising=False)
        reg = StateRegisterMeM()
        yield reg

    def _make_middleware(self, max_iterations=None):
        """Create an IterationBudget with a fresh state register."""
        from agent.middlewares.iteration_budget import IterationBudget

        if max_iterations is None:
            return IterationBudget()
        return IterationBudget(max_iterations=max_iterations)

    def _make_state(self, session_id="test-session"):
        """Create a mock AgentState dict."""
        return {"session_id": session_id}

    def test_init_default_max(self):
        ib = self._make_middleware()
        assert ib.max_iterations == 120

    def test_init_custom_max(self):
        ib = self._make_middleware(max_iterations=10)
        assert ib.max_iterations == 10

    def test_get_session_id(self):
        ib = self._make_middleware()
        state = self._make_state("s1")
        assert ib._get_session_id(as_state(state)) == "s1"

    def test_get_session_id_empty_raises(self):
        ib = self._make_middleware()
        state = {"session_id": "  "}
        with pytest.raises(RuntimeError, match="session_id is required"):
            ib._get_session_id(as_state(state))

    def test_consume_within_budget(self, fresh_state_register):
        ib = self._make_middleware(max_iterations=3)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            assert ib._consume("s1") is True
            assert ib._consume("s1") is True
            assert ib._consume("s1") is True

    def test_consume_exhausts_budget(self, fresh_state_register):
        ib = self._make_middleware(max_iterations=2)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            assert ib._consume("s1") is True  # used=1
            assert ib._consume("s1") is True  # used=2 (at limit)
            assert ib._consume("s1") is False  # used=2 >= max=2, exhausted

    def test_remaining(self, fresh_state_register):
        ib = self._make_middleware(max_iterations=5)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            assert ib._remaining("s1") == 5
            ib._consume("s1")
            assert ib._remaining("s1") == 4

    def test_before_agent_resets_budget(self, fresh_state_register):
        ib = self._make_middleware(max_iterations=3)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            # Consume some budget
            ib._consume("s1")
            ib._consume("s1")
            # Reset via before_agent
            state = self._make_state("s1")
            ib._before_agent_impl(as_state(state))
            assert ib._remaining("s1") == 3

    def test_wrap_model_call_within_budget(self, fresh_state_register):
        ib = self._make_middleware(max_iterations=5)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            request = MagicMock()
            request.state = self._make_state("s1")
            result = ib._wrap_model_call_impl(request)
            assert result is None  # None means proceed to handler

    def test_wrap_model_call_exhausted_returns_terminal(self, fresh_state_register):
        ib = self._make_middleware(max_iterations=1)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            request = MagicMock()
            request.state = self._make_state("s1")
            # Consume budget
            ib._consume("s1")
            result = ib._wrap_model_call_impl(request)
            assert result is not None
            assert (
                "exhausted" in as_any(result.content).lower()
                or "budget" in as_any(result.content).lower()
            )

    def test_tool_calls_make_no_budget_hook(self):
        """A tool-call pair costs ONE unit: only the AIMessage-producing model call."""
        from langchain.agents.middleware import AgentMiddleware

        from agent.middlewares.iteration_budget import IterationBudget

        assert IterationBudget.wrap_tool_call is AgentMiddleware.wrap_tool_call
        assert IterationBudget.awrap_tool_call is AgentMiddleware.awrap_tool_call

    def test_model_calls_are_the_only_consumers(self, fresh_state_register):
        """Tool results, HumanMessages and SystemMessages never charge the counter."""
        ib = self._make_middleware(max_iterations=2)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            state = self._make_state("s1")
            # A pending user message / system reminder in state costs nothing on
            # its own; only the model call that follows it does.
            as_any(state)["messages"] = [HumanMessage(content="hello")]
            assert ib._remaining("s1") == 2

            request = MagicMock()
            request.state = state
            assert ib._wrap_model_call_impl(request) is None  # model call 1
            assert ib._remaining("s1") == 1

            # The ToolMessage result is free; the next model call pays.
            as_any(state)["messages"] = [ToolMessage(content="tool result", tool_call_id="c1")]
            assert ib._remaining("s1") == 1
            assert ib._wrap_model_call_impl(request) is None  # model call 2
            assert ib._remaining("s1") == 0
            terminal = ib._wrap_model_call_impl(request)  # model call 3 refused
            assert isinstance(terminal, AIMessage)

    def test_separate_sessions_independent(self, fresh_state_register):
        ib = self._make_middleware(max_iterations=1)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            assert ib._consume("s1") is True  # s1 used=1
            assert ib._consume("s2") is True  # s2 used=1 (fresh)
            assert ib._consume("s1") is False  # s1 exhausted
            assert ib._consume("s2") is False  # s2 exhausted

    def test_key_constants(self):
        from agent.middlewares.iteration_budget import IterationBudget

        assert IterationBudget._BUDGET_KEY == "iteration_budget"
        assert IterationBudget._USED_KEY == "iteration_budget_used"
        assert not hasattr(IterationBudget, "_RUN_USED_KEY")
        assert not hasattr(IterationBudget, "_RUN_CAP_KEY")

    def test_before_agent_continuation_keeps_used_and_boosted_cap(self, fresh_state_register):
        from agent.middlewares.iteration_budget import IterationBudget
        from runtime import StateKey

        ib = IterationBudget(max_iterations=5)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            fresh_state_register.set_state("s1", ib._BUDGET_KEY, 9)
            fresh_state_register.set_state("s1", ib._USED_KEY, 7)
            fresh_state_register.set_state("s1", StateKey.CONTINUATION_TURN, True)
            ib._before_agent_impl(as_state({"session_id": "s1"}))
            assert fresh_state_register.get_state("s1", ib._BUDGET_KEY) == 9
            assert fresh_state_register.get_state("s1", ib._USED_KEY) == 7
            assert fresh_state_register.get_state("s1", StateKey.CONTINUATION_TURN) is False

            # A normal turn resets both cap (resolver/static) and used.
            ib._before_agent_impl(as_state({"session_id": "s1"}))
            assert fresh_state_register.get_state("s1", ib._BUDGET_KEY) == 5
            assert fresh_state_register.get_state("s1", ib._USED_KEY) == 0

    def test_continuation_boost_series_threshold_and_repeat_guard(self, fresh_state_register):
        from agent.middlewares.iteration_budget.core import try_continuation_boost
        from runtime import StateKey

        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            fresh_state_register.set_state("s1", StateKey.ITERATION_BUDGET, 120)
            fresh_state_register.set_state("s1", StateKey.ITERATION_BUDGET_USED, 50)
            # Remaining 70 > 60 threshold: no boost and no slot consumed.
            assert try_continuation_boost("s1", 120, None, None) is None
            assert fresh_state_register.get_state("s1", StateKey.CONTINUATION_BOOST_COUNT, 0) == 0

            fresh_state_register.set_state("s1", StateKey.ITERATION_BUDGET_USED, 100)
            assert try_continuation_boost("s1", 120, None, None) == 150
            assert fresh_state_register.get_state("s1", StateKey.CONTINUATION_BOOST_COUNT) == 1
            assert fresh_state_register.get_state("s1", StateKey.CONTINUATION_BOOST_TOTAL) == 30

            fresh_state_register.set_state("s1", StateKey.ITERATION_BUDGET_USED, 150)
            assert try_continuation_boost("s1", 120, None, None) == 170
            fresh_state_register.set_state("s1", StateKey.ITERATION_BUDGET_USED, 170)
            assert try_continuation_boost("s1", 120, None, None) == 180
            assert fresh_state_register.get_state("s1", StateKey.CONTINUATION_BOOST_COUNT) == 3
            assert fresh_state_register.get_state("s1", StateKey.CONTINUATION_BOOST_TOTAL) == 60

            fresh_state_register.set_state("s1", StateKey.ITERATION_BUDGET_USED, 180)
            assert try_continuation_boost("s1", 120, None, None) is None
            assert fresh_state_register.get_state("s1", StateKey.ITERATION_BUDGET) == 180

            # Executor series caps at 1.5x (225).
            fresh_state_register.set_state("s2", StateKey.ITERATION_BUDGET, 150)
            fresh_state_register.set_state("s2", StateKey.ITERATION_BUDGET_USED, 120)
            assert try_continuation_boost("s2", 150, None, None) == 188
            fresh_state_register.set_state("s2", StateKey.ITERATION_BUDGET_USED, 188)
            assert try_continuation_boost("s2", 150, None, None) == 214
            fresh_state_register.set_state("s2", StateKey.ITERATION_BUDGET_USED, 214)
            assert try_continuation_boost("s2", 150, None, None) == 225

            # Near-identical long outputs deny the boost (stuck loop).
            fresh_state_register.set_state("s3", StateKey.ITERATION_BUDGET, 120)
            fresh_state_register.set_state("s3", StateKey.ITERATION_BUDGET_USED, 120)
            a = "a" * 300
            b = "a" * 290 + "b" * 10
            assert try_continuation_boost("s3", 120, a, b) is None
            assert fresh_state_register.get_state("s3", StateKey.ITERATION_BUDGET) == 120
            assert fresh_state_register.get_state("s3", StateKey.CONTINUATION_BOOST_COUNT, 0) == 0

            # Short outputs skip similarity entirely and still get the boost.
            assert try_continuation_boost("s3", 120, "same", "same") == 150

    def test_continuation_boost_skips_when_original_cap_is_absent(self):
        from agent.middlewares.iteration_budget.core import try_continuation_boost

        assert try_continuation_boost("missing-cap", 0, None, None) is None
        assert try_continuation_boost("missing-cap", -5, None, None) is None

    def test_cap_resolver_sets_this_turns_ceiling(self, fresh_state_register):
        """The Advanced iteration limit replaces the static cap per session."""
        from agent.middlewares.iteration_budget import IterationBudget

        ib = IterationBudget(max_iterations=5, cap_resolver=lambda sid: 2 if sid == "s1" else 5)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            ib._before_agent_impl(as_state({"session_id": "s1"}))
            assert fresh_state_register.get_state("s1", ib._BUDGET_KEY) == 2
            assert ib._consume("s1") is True
            assert ib._consume("s1") is True
            assert ib._consume("s1") is False  # resolver cap, not the static 5

            # The same process-level instance serves another session with the
            # static fallback; the two counters do not leak into each other.
            ib._before_agent_impl(as_state({"session_id": "s2"}))
            assert fresh_state_register.get_state("s2", ib._BUDGET_KEY) == 5
            assert ib._consume("s2") is True

    def test_cap_resolver_error_keeps_the_static_cap(self, fresh_state_register):
        from agent.middlewares.iteration_budget import IterationBudget

        def _boom(_sid: str) -> int:
            raise RuntimeError("settings unavailable")

        ib = IterationBudget(max_iterations=3, cap_resolver=_boom)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            ib._before_agent_impl(as_state({"session_id": "s1"}))
            assert fresh_state_register.get_state("s1", ib._BUDGET_KEY) == 3

    def test_constructor_and_resolver_are_clamped_to_the_floor(self, fresh_state_register):
        from agent.middlewares.iteration_budget import IterationBudget

        ib = IterationBudget(max_iterations=2, cap_resolver=lambda _sid: 3, floor=5)
        assert ib.max_iterations == 5
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            ib._before_agent_impl(as_state({"session_id": "s1"}))
            assert fresh_state_register.get_state("s1", ib._BUDGET_KEY) == 5

    def test_a_nonpositive_resolution_is_clamped_to_the_floor(self, fresh_state_register):
        from agent.middlewares.iteration_budget import IterationBudget

        ib = IterationBudget(max_iterations=4, cap_resolver=lambda _sid: 0, floor=2)
        with patch(
            "agent.middlewares.iteration_budget.core.state_register_mem", fresh_state_register
        ):
            ib._before_agent_impl(as_state({"session_id": "s1"}))
            assert fresh_state_register.get_state("s1", ib._BUDGET_KEY) == 2
