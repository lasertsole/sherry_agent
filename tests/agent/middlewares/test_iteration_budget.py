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
        assert IterationBudget._RUN_USED_KEY == "run_iteration_used"
        assert IterationBudget._RUN_CAP_KEY == "run_iteration_cap"

    def test_run_budget_accumulates_across_turns(self, fresh_state_register):
        from agent.middlewares.iteration_budget import IterationBudget

        db = _DictRegister()
        ib = IterationBudget(max_iterations=5)
        with (
            patch(
                "agent.middlewares.iteration_budget.core.state_register_mem",
                fresh_state_register,
            ),
            patch("agent.middlewares.iteration_budget.core.state_register_db", db),
        ):
            fresh_state_register.set_state("s1", ib._RUN_CAP_KEY, 3)
            ib._before_agent_impl(as_state({"session_id": "s1"}))
            assert ib._consume("s1") is True  # run 1
            assert ib._consume("s1") is True  # run 2

            ib._before_agent_impl(as_state({"session_id": "s1"}))
            assert fresh_state_register.get_state("s1", ib._USED_KEY) == 0
            assert fresh_state_register.get_state("s1", ib._RUN_USED_KEY) == 2

            assert ib._consume("s1") is True  # run 3 (at cap)
            assert fresh_state_register.get_state("s1", ib._RUN_USED_KEY) == 3
            assert ib._consume("s1") is False  # blocked attempt recorded as cap+1
            assert fresh_state_register.get_state("s1", ib._USED_KEY) == 1
            assert fresh_state_register.get_state("s1", ib._RUN_USED_KEY) == 4
            assert db.get_state("s1", ib._RUN_USED_KEY) == 4

    def test_run_budget_zero_keeps_legacy_unlimited_turns(self, fresh_state_register):
        from agent.middlewares.iteration_budget import IterationBudget

        db = _DictRegister()
        ib = IterationBudget(max_iterations=2)
        with (
            patch(
                "agent.middlewares.iteration_budget.core.state_register_mem",
                fresh_state_register,
            ),
            patch("agent.middlewares.iteration_budget.core.state_register_db", db),
        ):
            fresh_state_register.set_state("s1", ib._RUN_CAP_KEY, 0)
            for _turn in range(3):
                ib._before_agent_impl(as_state({"session_id": "s1"}))
                assert ib._consume("s1") is True
                assert ib._consume("s1") is True
                assert ib._consume("s1") is False
            assert fresh_state_register.get_state("s1", ib._RUN_USED_KEY, 0) == 0

    def test_run_budget_recovers_from_db_after_memory_loss(self, fresh_state_register):
        from agent.middlewares.iteration_budget import IterationBudget

        db = _DictRegister()
        ib = IterationBudget(max_iterations=5)
        db.set_state("s1", ib._RUN_CAP_KEY, 2)
        db.set_state("s1", ib._RUN_USED_KEY, 2)
        with (
            patch(
                "agent.middlewares.iteration_budget.core.state_register_mem",
                fresh_state_register,
            ),
            patch("agent.middlewares.iteration_budget.core.state_register_db", db),
        ):
            assert ib._consume("s1") is False
            assert db.get_state("s1", ib._RUN_USED_KEY) == 3
            assert fresh_state_register.get_state("s1", ib._RUN_CAP_KEY) == 2
            assert fresh_state_register.get_state("s1", ib._RUN_USED_KEY) == 3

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
