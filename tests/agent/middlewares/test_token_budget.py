"""Session token budget middleware: short-circuit, accumulation, events."""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any, as_state


from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from agent.middlewares.token_budget import core as budget_core
from agent.middlewares.token_budget.core import (
    BUDGET_LIMITED_EVENT,
    BUDGET_WARNING_EVENT,
    ChildTokenBudget,
    TokenBudget,
)
from runtime import StateKey

pytestmark = [pytest.mark.unit]

SESSION = "sess-token-budget"


class _FakeRegister:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], Any] = {}

    def get_state(self, session_id: str, key: str, default: Any = None) -> Any:
        return self.data.get((session_id, key), default)

    def set_state(self, session_id: str, key: str, value: Any) -> bool:
        self.data[(session_id, key)] = value
        return True

    def delete_state(self, session_id: str, key: str) -> bool:
        self.data.pop((session_id, key), None)
        return True


@pytest.fixture()
def registers(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeRegister, _FakeRegister]:
    mem, db = _FakeRegister(), _FakeRegister()
    monkeypatch.setattr(budget_core, "state_register_mem", mem)
    monkeypatch.setattr(budget_core, "state_register_db", db)
    # USD tests need the app-level switch on; with no session USD cap set the
    # token tests are unaffected by it.
    monkeypatch.setattr(budget_core, "usd_cap_enabled", lambda: True)
    budget_core.reset_budget_notice(SESSION)
    return mem, db


@pytest.fixture()
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict]]:
    seen: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(
        budget_core,
        "_notify",
        lambda sid, event, content: seen.append((sid, event, content)),
    )
    return seen


def _request() -> Any:
    return SimpleNamespace(state={"session_id": SESSION})


def _ai(
    *,
    input_tokens: int,
    output_tokens: int,
    model: str = "deepseek-chat",
    usage_extra: dict | None = None,
) -> AIMessage:
    usage = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }
    usage.update(usage_extra or {})
    return AIMessage(
        content="ok",
        usage_metadata=usage,
        response_metadata={"model_name": model},
    )


@pytest.mark.asyncio
async def test_no_cap_passes_through_and_accumulates(registers, events):
    mem, _db = registers
    called: list[bool] = []

    async def handler(_request):
        called.append(True)
        return _ai(input_tokens=100, output_tokens=50)

    result = await TokenBudget().awrap_model_call(_request(), as_any(handler))

    assert isinstance(result, AIMessage) and called == [True]
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USED) == 150
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_COST) == pytest.approx(
        (100 * 0.14 + 50 * 0.28) / 1_000_000
    )
    assert events == []


@pytest.mark.asyncio
async def test_exhausted_cap_short_circuits_without_calling_the_model(registers, events):
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_CAP, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 1000)
    called: list[bool] = []

    async def handler(_request):
        called.append(True)
        return _ai(input_tokens=1, output_tokens=1)

    result = await TokenBudget().awrap_model_call(_request(), as_any(handler))

    assert isinstance(result, AIMessage)
    assert "Token budget exhausted" in result.content
    assert called == []
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_LIMITED) is True
    assert events and events[0][1] == BUDGET_LIMITED_EVENT


@pytest.mark.asyncio
async def test_provider_cost_is_used_verbatim(registers, events):
    mem, _db = registers

    async def handler(_request):
        return _ai(input_tokens=10, output_tokens=20, usage_extra={"cost": 0.0123})

    await TokenBudget().awrap_model_call(_request(), as_any(handler))

    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_COST) == pytest.approx(0.0123)


@pytest.mark.asyncio
async def test_provider_prompt_plus_completion_cost_is_summed(registers, events):
    mem, _db = registers

    async def handler(_request):
        return _ai(
            input_tokens=10,
            output_tokens=20,
            usage_extra={"prompt_cost": 0.005, "completion_cost": 0.003},
        )

    await TokenBudget().awrap_model_call(_request(), as_any(handler))

    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_COST) == pytest.approx(0.008)


@pytest.mark.asyncio
async def test_warning_fires_once_at_threshold(registers, events):
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_CAP, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 750)

    async def handler(_request):
        return _ai(input_tokens=50, output_tokens=0)

    await TokenBudget().awrap_model_call(_request(), as_any(handler))
    await TokenBudget().awrap_model_call(_request(), as_any(handler))

    warnings = [event for event in events if event[1] == BUDGET_WARNING_EVENT]
    assert len(warnings) == 1
    assert warnings[0][2]["used"] == 800
    assert warnings[0][2]["cap"] == 1000


@pytest.mark.asyncio
async def test_limited_latch_fires_once(registers, events):
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_CAP, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 950)

    async def handler(_request):
        return _ai(input_tokens=100, output_tokens=0)

    await TokenBudget().awrap_model_call(_request(), as_any(handler))
    await TokenBudget().awrap_model_call(_request(), as_any(handler))

    limited = [event for event in events if event[1] == BUDGET_LIMITED_EVENT]
    assert len(limited) == 1


class TestCacheAwareCost:
    """Anthropic cache reads/writes are priced at their own rates (§6).

    The estimate used to charge every input token at the plain input rate and
    ignore the cache counters entirely, so a cached turn looked exactly as
    expensive as an uncached one — the whole point of caching is the discount.
    """

    @pytest.fixture(autouse=True)
    def _prices(self, monkeypatch: pytest.MonkeyPatch):
        from config.features.infra_side import model_pricing

        table = {
            "claude-sonnet-4": {
                "input": 3.0,
                "output": 15.0,
                "cache_read": 0.3,
                "cache_write": 3.75,
            },
            "_default": {"input": 0.5, "output": 1.5},
        }
        monkeypatch.setitem(model_pricing.MODEL_PRICING, "model_pricing_per_m_tokens", table)
        return table

    def test_a_cache_read_is_charged_the_discount_rate(self):
        message = _ai(
            input_tokens=1000,
            output_tokens=100,
            model="claude-sonnet-4",
            usage_extra={"input_token_details": {"cache_read": 9000}},
        )

        cost = budget_core._cost_delta(message, as_any(message).usage_metadata, 1000, 100)

        # 1000 uncached @3 + 9000 cached @0.3 + 100 out @15
        assert cost == pytest.approx((1000 * 3.0 + 9000 * 0.3 + 100 * 15.0) / 1_000_000)

    def test_a_cache_write_is_charged_the_premium_rate(self):
        message = _ai(
            input_tokens=0,
            output_tokens=0,
            model="claude-sonnet-4",
            usage_extra={"input_token_details": {"cache_creation": 10000}},
        )

        cost = budget_core._cost_delta(message, as_any(message).usage_metadata, 0, 0)

        assert cost == pytest.approx(10000 * 3.75 / 1_000_000)

    def test_a_cached_turn_costs_less_than_the_same_tokens_as_fresh_input(self):
        cached = _ai(
            input_tokens=1000,
            output_tokens=100,
            model="claude-sonnet-4",
            usage_extra={"input_token_details": {"cache_read": 9000}},
        )
        all_fresh = _ai(input_tokens=10000, output_tokens=100, model="claude-sonnet-4")

        cached_cost = budget_core._cost_delta(cached, as_any(cached).usage_metadata, 1000, 100)
        fresh_cost = budget_core._cost_delta(
            all_fresh, as_any(all_fresh).usage_metadata, 10000, 100
        )

        assert cached_cost < fresh_cost

    def test_a_table_without_cache_prices_keeps_the_old_estimate(self, monkeypatch):
        from config.features.infra_side import model_pricing

        monkeypatch.setitem(
            model_pricing.MODEL_PRICING,
            "model_pricing_per_m_tokens",
            {
                "claude-sonnet-4": {"input": 3.0, "output": 15.0},
                "_default": {"input": 0.5, "output": 1.5},
            },
        )
        message = _ai(
            input_tokens=1000,
            output_tokens=0,
            model="claude-sonnet-4",
            usage_extra={"input_token_details": {"cache_read": 9000}},
        )

        cost = budget_core._cost_delta(message, as_any(message).usage_metadata, 1000, 0)

        # Cached tokens fall back to the input rate: no invented discount.
        assert cost == pytest.approx((1000 * 3.0 + 9000 * 3.0) / 1_000_000)

    def test_an_openai_shaped_usage_subtracts_the_cached_subset(self):
        """OpenAI's ``input_tokens`` CONTAINS the cached ones; Anthropic's does not."""
        message = _ai(
            input_tokens=10000,
            output_tokens=0,
            model="claude-sonnet-4",
            usage_extra={"input_token_details": {"cache_read": 9000}},
        )
        message.response_metadata["usage"] = {"prompt_tokens": 10000, "cached_tokens": 9000}

        cost = budget_core._cost_delta(message, as_any(message).usage_metadata, 10000, 0)

        # 1000 uncached @3 + 9000 cached @0.3 — not 10000 uncached.
        assert cost == pytest.approx((1000 * 3.0 + 9000 * 0.3) / 1_000_000)

    def test_deepseek_openai_shaped_token_usage_subtracts_cached_tokens(self, monkeypatch):
        """langchain-openai/deepseek expose the raw usage under ``token_usage``.

        input_tokens already includes the cached subset; missing this key used
        to charge cache_read a second time at the full input rate.
        """
        from config.features.infra_side import model_pricing

        monkeypatch.setitem(
            model_pricing.MODEL_PRICING,
            "model_pricing_per_m_tokens",
            {
                "deepseek-flash": {"input": 0.15, "output": 0.6, "cache_read": 0.003},
                "_default": {"input": 0.5, "output": 1.5},
            },
        )
        message = _ai(
            input_tokens=10000,
            output_tokens=100,
            model="deepseek-flash",
            usage_extra={"input_token_details": {"cache_read": 9000}},
        )
        message.response_metadata["token_usage"] = {
            "prompt_tokens": 10000,
            "completion_tokens": 100,
            "total_tokens": 10100,
            "prompt_cache_hit_tokens": 9000,
            "prompt_cache_miss_tokens": 1000,
        }

        cost = budget_core._cost_delta(message, as_any(message).usage_metadata, 10000, 100)

        assert cost == pytest.approx((1000 * 0.15 + 9000 * 0.003 + 100 * 0.6) / 1_000_000)

    def test_deepseek_raw_prompt_cache_hit_tokens_is_a_fallback(self, monkeypatch):
        from config.features.infra_side import model_pricing

        monkeypatch.setitem(
            model_pricing.MODEL_PRICING,
            "model_pricing_per_m_tokens",
            {
                "deepseek-flash": {"input": 0.15, "output": 0.6, "cache_read": 0.003},
                "_default": {"input": 0.5, "output": 1.5},
            },
        )
        message = _ai(input_tokens=10000, output_tokens=0, model="deepseek-flash")
        message.response_metadata["token_usage"] = {
            "prompt_tokens": 10000,
            "prompt_cache_hit_tokens": 9000,
        }

        cost = budget_core._cost_delta(message, as_any(message).usage_metadata, 10000, 0)

        assert cost == pytest.approx((1000 * 0.15 + 9000 * 0.003) / 1_000_000)

    @pytest.mark.asyncio
    async def test_the_middleware_accumulates_the_discounted_cost(self, registers, events):
        mem, _db = registers

        async def handler(_request):
            return _ai(
                input_tokens=1000,
                output_tokens=0,
                model="claude-sonnet-4",
                usage_extra={"input_token_details": {"cache_read": 9000}},
            )

        await TokenBudget().awrap_model_call(_request(), as_any(handler))

        assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_COST) == pytest.approx(
            (1000 * 3.0 + 9000 * 0.3) / 1_000_000
        )


class TestInheritedDefaultCap:
    """A session that never set its own cap inherits the app-config default."""

    def test_effective_cap_prefers_the_session_value(self, registers, monkeypatch):
        mem, _db = registers
        monkeypatch.setattr(budget_core, "default_token_cap", lambda: 900_000)

        # No session value → the app default.
        assert budget_core.effective_cap(SESSION) == 900_000

        # An explicit 0 means "unlimited", NOT "inherit".
        mem.set_state(SESSION, StateKey.TOKEN_BUDGET_CAP, 0)
        assert budget_core.effective_cap(SESSION) == 0

        mem.set_state(SESSION, StateKey.TOKEN_BUDGET_CAP, 5000)
        assert budget_core.effective_cap(SESSION) == 5000

    def test_the_default_is_read_from_sherry_jsonc_once(self, monkeypatch):
        import config.sherry_settings as sherry_settings

        budget_core.clear_default_token_cap_cache()
        calls: list[int] = []

        def _load():
            calls.append(1)
            return {"TOKEN_BUDGET_DEFAULT_CAP": 12_000}

        monkeypatch.setattr(sherry_settings, "load_sherry_settings", _load)

        assert budget_core.default_token_cap() == 12_000
        assert budget_core.default_token_cap() == 12_000
        assert len(calls) == 1, "the value is cached for the process"

        budget_core.clear_default_token_cap_cache()

    def test_a_broken_setting_reads_as_unlimited(self, monkeypatch):
        import config.sherry_settings as sherry_settings

        budget_core.clear_default_token_cap_cache()

        def _boom():
            raise RuntimeError("no config")

        monkeypatch.setattr(sherry_settings, "load_sherry_settings", _boom)
        assert budget_core.default_token_cap() == 0
        budget_core.clear_default_token_cap_cache()

    @pytest.mark.asyncio
    async def test_an_inherited_default_short_circuits_the_model_call(
        self, registers, events, monkeypatch
    ):
        mem, _db = registers
        monkeypatch.setattr(budget_core, "default_token_cap", lambda: 1000)
        mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 1000)
        called: list[bool] = []

        async def handler(_request):
            called.append(True)
            return _ai(input_tokens=1, output_tokens=1)

        result = await TokenBudget().awrap_model_call(_request(), as_any(handler))

        assert "Token budget exhausted" in as_any(result).content
        assert called == []
        assert events and events[0][2]["cap"] == 1000

    @pytest.mark.asyncio
    async def test_an_explicitly_unlimited_session_ignores_a_positive_default(
        self, registers, events, monkeypatch
    ):
        mem, _db = registers
        monkeypatch.setattr(budget_core, "default_token_cap", lambda: 10)
        mem.set_state(SESSION, StateKey.TOKEN_BUDGET_CAP, 0)
        mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 1_000_000)

        async def handler(_request):
            return _ai(input_tokens=5, output_tokens=5)

        result = await TokenBudget().awrap_model_call(_request(), as_any(handler))

        assert as_any(result).content == "ok", "no budget message: the session is unlimited"
        assert events == []


# ── Per-turn budget: main + descendants ─────────────────────────────────────

CHILD = "agent:main:subagent:token-budget-test"


@pytest.mark.asyncio
async def test_per_turn_counters_reset_and_include_main(registers):
    mem, _db = registers
    budget = TokenBudget()
    budget._before_agent_impl(as_state({"session_id": SESSION}))
    turn_id = mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_ID)
    assert isinstance(turn_id, str) and turn_id

    async def handler(_request):
        return _ai(input_tokens=100, output_tokens=50)

    await budget.awrap_model_call(_request(), as_any(handler))

    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED) == 150
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_MAIN_USED) == 150
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CHILD_USED) == 0
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USED) == 150

    # A new turn resets the turn counters but keeps the session total.
    budget._before_agent_impl(as_state({"session_id": SESSION}))
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED) == 0
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USED) == 150


@pytest.mark.asyncio
async def test_turn_cap_short_circuits_without_calling_the_model(registers):
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CAP, 100)
    budget = TokenBudget()
    budget._before_agent_impl(as_state({"session_id": SESSION}))
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED, 100)
    called: list[bool] = []

    async def handler(_request):
        called.append(True)
        return _ai(input_tokens=1, output_tokens=1)

    result = await budget.awrap_model_call(_request(), as_any(handler))

    assert isinstance(result, AIMessage)
    assert "Turn token budget exhausted" in result.content
    assert called == []
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_LIMITED) is True


@pytest.mark.asyncio
async def test_child_usage_is_attributed_to_the_parent_turn(registers):
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_ID, "turn-1")
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CAP, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, 0)
    mem.set_state(
        CHILD,
        StateKey.TOKEN_BUDGET_PARENT,
        {"session_id": SESSION, "turn_id": "turn-1"},
    )

    async def handler(_request):
        return _ai(input_tokens=200, output_tokens=100)

    result = await ChildTokenBudget().awrap_model_call(
        as_any(SimpleNamespace)(state={"session_id": CHILD}), as_any(handler)
    )

    assert as_any(result).content == "ok"
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USED) == 300
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED) == 300
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_MAIN_USED) == 0
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CHILD_USED) == 300

    # After the parent moved to a new turn, an old child only adds to the
    # session total (never to the new turn's counters).
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_ID, "turn-2")
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED, 0)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, 0)

    await ChildTokenBudget().awrap_model_call(
        as_any(SimpleNamespace)(state={"session_id": CHILD}), as_any(handler)
    )
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USED) == 600
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED) == 0
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CHILD_USED) == 0


GRANDCHILD = "agent:main:subagent:token-budget-grandchild"
GREAT_GRANDCHILD = "agent:main:subagent:token-budget-great-grandchild"


@pytest.mark.asyncio
async def test_every_nesting_level_rolls_up_to_the_root_turn(registers):
    """Every nesting level attributes to the ROOT session, not its parent child."""
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_ID, "turn-1")
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CAP, 10_000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 50)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED, 50)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_MAIN_USED, 50)
    attr = {"session_id": SESSION, "turn_id": "turn-1"}
    for child in (CHILD, GRANDCHILD, GREAT_GRANDCHILD):
        mem.set_state(child, StateKey.TOKEN_BUDGET_PARENT, attr)

    async def handler(_request):
        return _ai(input_tokens=100, output_tokens=50)

    for child in (CHILD, GRANDCHILD, GREAT_GRANDCHILD):
        await ChildTokenBudget().awrap_model_call(
            as_any(SimpleNamespace)(state={"session_id": child}), as_any(handler)
        )

    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USED) == 500
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED) == 500
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_MAIN_USED) == 50
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CHILD_USED) == 450


@pytest.mark.asyncio
async def test_grandchild_is_cut_off_by_the_root_turn_cap(registers):
    """A deep child checks the ROOT's aggregate before calling the model."""
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_ID, "turn-1")
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CAP, 1_000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED, 1_000)
    mem.set_state(
        GRANDCHILD,
        StateKey.TOKEN_BUDGET_PARENT,
        {"session_id": SESSION, "turn_id": "turn-1"},
    )
    called: list[bool] = []

    async def handler(_request):
        called.append(True)
        return _ai(input_tokens=1, output_tokens=1)

    result = await ChildTokenBudget().awrap_model_call(
        as_any(SimpleNamespace)(state={"session_id": GRANDCHILD}), as_any(handler)
    )

    assert isinstance(result, AIMessage)
    assert "Turn token budget exhausted" in result.content
    assert called == []
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_LIMITED) is True


# ── USD hard cap ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_usd_cap_short_circuits_when_cost_reached(registers, events):
    """A USD cap fences a session even with token headroom left."""
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP, 0.05)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_COST, 0.05)
    called: list[bool] = []

    async def handler(_request):
        called.append(True)
        return _ai(input_tokens=1, output_tokens=1)

    result = await TokenBudget().awrap_model_call(_request(), as_any(handler))

    assert isinstance(result, AIMessage)
    assert "USD budget exhausted" in result.content
    assert called == []
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED) is True
    limited = [event for event in events if event[1] == BUDGET_LIMITED_EVENT]
    assert limited and limited[0][2]["scope"] == "usd"


@pytest.mark.asyncio
async def test_usd_warning_fires_once_at_threshold(registers, events):
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP, 1.0)

    async def handler(_request):
        return _ai(input_tokens=10, output_tokens=20, usage_extra={"cost": 0.40})

    budget = TokenBudget()
    await budget.awrap_model_call(_request(), as_any(handler))
    await budget.awrap_model_call(_request(), as_any(handler))

    warnings = [event for event in events if event[1] == BUDGET_WARNING_EVENT]
    assert len(warnings) == 1
    assert warnings[0][2]["scope"] == "usd"
    assert warnings[0][2]["usd_cap"] == 1.0


@pytest.mark.asyncio
async def test_usd_cap_limited_fires_once(registers, events):
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP, 0.5)

    async def handler(_request):
        return _ai(input_tokens=10, output_tokens=20, usage_extra={"cost": 0.30})

    budget = TokenBudget()
    await budget.awrap_model_call(_request(), as_any(handler))  # cost 0.30
    await budget.awrap_model_call(_request(), as_any(handler))  # cost 0.60 -> limited

    limited = [event for event in events if event[1] == BUDGET_LIMITED_EVENT]
    assert len(limited) == 1
    assert limited[0][2]["scope"] == "usd"


@pytest.mark.asyncio
async def test_no_usd_cap_leaves_behavior_unchanged(registers, events):
    """Only a token cap set: no USD events and no USD latch."""
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_CAP, 1000)

    async def handler(_request):
        return _ai(input_tokens=10, output_tokens=20, usage_extra={"cost": 0.50})

    budget = TokenBudget()
    await budget.awrap_model_call(_request(), as_any(handler))

    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED) is None
    assert all(event[2].get("scope") != "usd" for event in events)


@pytest.mark.asyncio
async def test_token_cap_wins_when_both_reached(registers, events):
    """Both caps exhausted: pre-call reports the token cap (checked first)."""
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_CAP, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP, 0.05)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_COST, 0.05)
    called: list[bool] = []

    async def handler(_request):
        called.append(True)
        return _ai(input_tokens=1, output_tokens=1)

    result = await TokenBudget().awrap_model_call(_request(), as_any(handler))

    assert "Token budget exhausted" in result.content
    assert called == []


@pytest.mark.asyncio
async def test_app_switch_off_disables_usd_cap_even_with_a_session_cap(
    registers, events, monkeypatch: pytest.MonkeyPatch
):
    """With TOKEN_BUDGET_USD_ENABLED off, a stored session cap is inert."""
    mem, _db = registers
    monkeypatch.setattr(budget_core, "usd_cap_enabled", lambda: False)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP, 0.01)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_COST, 5.0)
    assert budget_core.effective_usd_cap(SESSION) == 0.0

    called: list[bool] = []

    async def handler(_request):
        called.append(True)
        return _ai(input_tokens=10, output_tokens=20, usage_extra={"cost": 1.0})

    result = await TokenBudget().awrap_model_call(_request(), as_any(handler))

    assert as_any(result).content == "ok", "USD cap is off: no budget message"
    assert called == [True]
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED) is None
    assert all(event[2].get("scope") != "usd" for event in events)


@pytest.mark.asyncio
async def test_child_usd_cost_is_attributed_and_fenced(registers, events):
    """A child's cost adds to the root's USD cap and can short-circuit it."""
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP, 0.05)
    mem.set_state(
        CHILD,
        StateKey.TOKEN_BUDGET_PARENT,
        {"session_id": SESSION, "turn_id": "turn-usd"},
    )

    async def handler(_request):
        return _ai(input_tokens=10, output_tokens=20, usage_extra={"cost": 0.03})

    child = ChildTokenBudget()
    await child.awrap_model_call(
        as_any(SimpleNamespace)(state={"session_id": CHILD}), as_any(handler)
    )
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_COST) == pytest.approx(0.03)

    # Second call pushes cost to 0.06 -> post-call trips the cap latch.
    await child.awrap_model_call(
        as_any(SimpleNamespace)(state={"session_id": CHILD}), as_any(handler)
    )
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED) is True

    # Third call is short-circuited before reaching the model.
    called: list[bool] = []

    async def handler2(_request):
        called.append(True)
        return _ai(input_tokens=10, output_tokens=20, usage_extra={"cost": 10})

    result = await child.awrap_model_call(
        as_any(SimpleNamespace)(state={"session_id": CHILD}), as_any(handler2)
    )
    assert "USD budget exhausted" in result.content
    assert called == []


@pytest.mark.asyncio
async def test_main_trace_keys_accumulate_input_output_and_cache(registers, events):
    """The eval trace keys break down tokens on the calling session itself."""
    mem, _db = registers

    async def handler(_request):
        return _ai(
            input_tokens=100,
            output_tokens=50,
            usage_extra={
                "input_token_details": {"cache_read": 60, "cache_creation": 20},
            },
        )

    await TokenBudget().awrap_model_call(_request(), as_any(handler))
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USED) == 150  # total unchanged
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_INPUT_USED) == 100
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_OUTPUT_USED) == 50
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CACHE_READ) == 60
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CACHE_WRITE) == 20


@pytest.mark.asyncio
async def test_child_trace_keys_stay_on_child_not_parent(registers, events):
    """Budget rolls up to the parent, trace breakdown stays on the child."""
    mem, _db = registers
    mem.set_state(
        CHILD,
        StateKey.TOKEN_BUDGET_PARENT,
        {"session_id": SESSION, "turn_id": "turn-1"},
    )

    async def handler(_request):
        return _ai(input_tokens=200, output_tokens=100)

    await ChildTokenBudget().awrap_model_call(
        as_any(SimpleNamespace)(state={"session_id": CHILD}), as_any(handler)
    )
    # Budget rollup still on parent (contract unchanged).
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USED) == 300
    # Trace keys live on the child so evals can attribute per-agent spend.
    assert mem.get_state(CHILD, StateKey.TOKEN_BUDGET_INPUT_USED) == 200
    assert mem.get_state(CHILD, StateKey.TOKEN_BUDGET_OUTPUT_USED) == 100
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_INPUT_USED) is None


@pytest.mark.asyncio
async def test_first_model_usage_event_fires_once_with_cache_split(registers, events, monkeypatch):
    import agent.trajectory_events as trajectory_events

    captured: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(
        trajectory_events,
        "record_trajectory_event",
        lambda sid, kind, payload: captured.append((sid, kind, payload)),
    )

    async def handler(_request):
        return _ai(
            input_tokens=1000,
            output_tokens=20,
            usage_extra={"input_token_details": {"cache_read": 600, "cache_creation": 100}},
        )

    await TokenBudget().awrap_model_call(_request(), as_any(handler))
    await TokenBudget().awrap_model_call(_request(), as_any(handler))

    first = [item for item in captured if item[1] == "first_model_usage"]
    assert len(first) == 1
    assert first[0][0] == SESSION
    assert first[0][2] == {
        "input_tokens": 1000,
        "output_tokens": 20,
        "cache_read_tokens": 600,
        "cache_write_tokens": 100,
        "cache_miss_tokens": 300,
    }
