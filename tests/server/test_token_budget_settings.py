"""Per-session token budget settings: park/promote, state, reset."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import pytest

from runtime import StateKey
from server.service import session_settings_kv as settings_kv
from server.service import session_settings_service as service
from server.service import token_budget_service as budget_service

pytestmark = [pytest.mark.unit]

SESSION = "sess-budget-settings"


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


class _FakeQueue:
    async def list_active(self, _session_key: str) -> list:
        return []


@asynccontextmanager
async def _null_lock(_session_id: str):
    yield


@pytest.fixture()
def registers(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeRegister, _FakeRegister]:
    mem, db = _FakeRegister(), _FakeRegister()
    monkeypatch.setattr(settings_kv, "state_register_mem", mem)
    monkeypatch.setattr(settings_kv, "state_register_db", db)
    monkeypatch.setattr(settings_kv, "turn_active", lambda _sid: False)
    monkeypatch.setattr(
        "server.service.input_queue_service._get_session_lock", lambda _sid: _null_lock(_sid)
    )
    monkeypatch.setattr(
        "server.service.input_queue_service.get_default_queue", lambda: _FakeQueue()
    )
    # App-level USD switch on for the USD tests; harmless to the token tests.
    monkeypatch.setattr(budget_service, "usd_cap_enabled", lambda: True)
    return mem, db


@pytest.mark.asyncio
async def test_apply_idle_writes_the_live_cap(registers):
    mem, _db = registers

    pending = await service.apply_token_budget_choice(SESSION, 5000)

    assert pending is False
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CAP) == 5000
    assert service.get_token_budget_state(SESSION)["cap"] == 5000


@pytest.mark.asyncio
async def test_apply_busy_parks_then_promotes(registers, monkeypatch: pytest.MonkeyPatch):
    mem, _db = registers

    def _busy(_sid: str) -> bool:
        return True

    monkeypatch.setattr(settings_kv, "turn_active", _busy)
    pending = await service.apply_token_budget_choice(SESSION, 9000)

    assert pending is True
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CAP) is None
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CAP_PENDING) == {"value": 9000}

    promoted = service.promote_pending_settings_sync(SESSION)

    assert str(StateKey.TOKEN_BUDGET_CAP) in promoted
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CAP) == 9000
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CAP_PENDING) is None


@pytest.mark.asyncio
async def test_a_promoted_cap_clears_the_exhausted_latch(registers, monkeypatch):
    """Raising the cap mid-turn must land with a fresh latch at promotion."""
    mem, _db = registers
    await service.apply_token_budget_choice(SESSION, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_LIMITED, True)
    monkeypatch.setattr(settings_kv, "turn_active", lambda _sid: True)

    await service.apply_token_budget_choice(SESSION, 5000)
    service.promote_pending_settings_sync(SESSION)

    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CAP) == 5000
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_LIMITED) is None
    assert service.get_token_budget_state(SESSION)["limited"] is False


@pytest.mark.asyncio
async def test_reset_clears_usage_but_keeps_the_cap(registers):
    mem, _db = registers
    await service.apply_token_budget_choice(SESSION, 5000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USED, 2000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_COST, 0.25)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_LIMITED, True)

    state = service.reset_token_budget(SESSION)

    assert state == {
        "cap": 5000,
        "session_cap": 5000,
        "default_cap": 0,
        "inherited": False,
        "used": 0,
        "cost": 0.0,
        "limited": False,
        "pending": False,
        "usd_enabled": True,
        "usd_cap": None,
        "session_usd_cap": None,
        "usd_limited": False,
        "usd_pending": False,
        "usd_warn_threshold": 0.80,
        "turn_cap": None,
        "session_turn_cap": None,
        "default_turn_cap": 0,
        "inherited_turn": True,
        "turn_used": 0,
        "turn_main_used": 0,
        "turn_child_used": 0,
        "turn_cost": 0.0,
        "turn_limited": False,
        "turn_pending": False,
        "turn_id": "",
    }
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CAP) == 5000


@pytest.mark.asyncio
async def test_clearing_the_cap_clears_the_latched_flag(registers):
    mem, _db = registers
    await service.apply_token_budget_choice(SESSION, 1000)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_LIMITED, True)

    pending = await service.apply_token_budget_choice(SESSION, None)

    assert pending is False
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_CAP) is None
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_LIMITED) is None


@pytest.mark.asyncio
async def test_state_reports_inheritance_and_the_app_default(
    registers, monkeypatch: pytest.MonkeyPatch
):
    # The service holds its own reference to the helper (module-scope import).
    monkeypatch.setattr(budget_service, "default_token_cap", lambda: 9000)

    state = service.get_token_budget_state(SESSION)
    assert state["inherited"] is True
    assert state["session_cap"] is None
    assert state["default_cap"] == 9000
    assert state["cap"] == 9000, "the inherited cap is what gets enforced"

    # A session's own cap wins…
    await service.apply_token_budget_choice(SESSION, 4000)
    own = service.get_token_budget_state(SESSION)
    assert own["inherited"] is False and own["session_cap"] == 4000 and own["cap"] == 4000
    assert own["default_cap"] == 9000

    # …and an explicit 0 is "unlimited", not "inherit".
    await service.apply_token_budget_choice(SESSION, 0)
    unlimited = service.get_token_budget_state(SESSION)
    assert unlimited["inherited"] is False and unlimited["session_cap"] == 0
    assert unlimited["cap"] is None

    # Clearing the choice goes back to inheriting the default.
    await service.apply_token_budget_choice(SESSION, None)
    inherited_again = service.get_token_budget_state(SESSION)
    assert inherited_again["inherited"] is True and inherited_again["cap"] == 9000


@pytest.mark.asyncio
async def test_apply_turn_cap_inherits_and_reports_its_own_state(
    registers, monkeypatch: pytest.MonkeyPatch
):
    mem, _db = registers
    monkeypatch.setattr(budget_service, "default_turn_cap", lambda: 5000)

    pending = await service.apply_turn_token_budget_choice(SESSION, 2000)
    assert pending is False
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CAP) == 2000
    state = service.get_token_budget_state(SESSION)
    assert state["turn_cap"] == 2000
    assert state["session_turn_cap"] == 2000
    assert state["inherited_turn"] is False

    await service.apply_turn_token_budget_choice(SESSION, None)
    inherited = service.get_token_budget_state(SESSION)
    assert inherited["turn_cap"] == 5000
    assert inherited["session_turn_cap"] is None
    assert inherited["inherited_turn"] is True
    assert inherited["default_turn_cap"] == 5000


@pytest.mark.asyncio
async def test_reset_clears_the_turn_counters_too(registers):
    mem, _db = registers
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_USED, 777)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_CHILD_USED, 333)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_TURN_LIMITED, True)

    state = service.reset_token_budget(SESSION)

    assert state["turn_used"] == 0
    assert state["turn_child_used"] == 0
    assert state["turn_limited"] is False


@pytest.mark.asyncio
async def test_usd_cap_idle_write_and_state(registers):
    mem, _db = registers

    pending = await service.apply_usd_budget_choice(SESSION, 5.0)

    assert pending is False
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP) == 5.0
    state = service.get_token_budget_state(SESSION)
    assert state["usd_cap"] == 5.0
    assert state["session_usd_cap"] == 5.0
    assert state["usd_limited"] is False
    assert state["usd_pending"] is False
    assert state["usd_warn_threshold"] == 0.80


@pytest.mark.asyncio
async def test_usd_cap_busy_parks_then_promotes(registers, monkeypatch: pytest.MonkeyPatch):
    mem, _db = registers
    monkeypatch.setattr(settings_kv, "turn_active", lambda _sid: True)

    pending = await service.apply_usd_budget_choice(SESSION, 2.5)

    assert pending is True
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP) is None
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP_PENDING) == {"value": 2.5}
    assert service.get_token_budget_state(SESSION)["usd_cap"] == 2.5
    assert service.get_token_budget_state(SESSION)["usd_pending"] is True

    promoted = service.promote_pending_settings_sync(SESSION)
    assert str(StateKey.TOKEN_BUDGET_USD_CAP) in promoted
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP) == 2.5
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP_PENDING) is None


@pytest.mark.asyncio
async def test_a_promoted_usd_cap_clears_the_latch(registers, monkeypatch: pytest.MonkeyPatch):
    mem, _db = registers
    await service.apply_usd_budget_choice(SESSION, 1.0)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED, True)
    monkeypatch.setattr(settings_kv, "turn_active", lambda _sid: True)

    await service.apply_usd_budget_choice(SESSION, 5.0)
    service.promote_pending_settings_sync(SESSION)

    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP) == 5.0
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED) is None
    assert service.get_token_budget_state(SESSION)["usd_limited"] is False


@pytest.mark.asyncio
async def test_clearing_the_usd_cap_clears_the_latch(registers):
    mem, _db = registers
    await service.apply_usd_budget_choice(SESSION, 1.0)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED, True)

    pending = await service.apply_usd_budget_choice(SESSION, None)

    assert pending is False
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_CAP) is None
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED) is None
    assert service.get_token_budget_state(SESSION)["usd_cap"] is None


@pytest.mark.asyncio
async def test_switch_off_hides_effective_usd_cap_but_keeps_session_value(
    registers, monkeypatch: pytest.MonkeyPatch
):
    mem, _db = registers
    await service.apply_usd_budget_choice(SESSION, 2.0)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED, True)

    monkeypatch.setattr(budget_service, "usd_cap_enabled", lambda: False)
    state = service.get_token_budget_state(SESSION)

    assert state["usd_enabled"] is False
    assert state["usd_cap"] is None, "no USD fence is enforced while off"
    assert state["usd_limited"] is False
    assert state["session_usd_cap"] == 2.0, "stored value survives the switch-off"


@pytest.mark.asyncio
async def test_usd_cap_rejects_negative_and_bool(registers):
    with pytest.raises(ValueError):
        await service.apply_usd_budget_choice(SESSION, -1.0)
    with pytest.raises(ValueError):
        await service.apply_usd_budget_choice(SESSION, True)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_reset_clears_usd_latch_but_keeps_the_cap(registers):
    mem, _db = registers
    await service.apply_usd_budget_choice(SESSION, 3.0)
    mem.set_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED, True)

    state = service.reset_token_budget(SESSION)

    assert state["usd_cap"] == 3.0
    assert state["usd_limited"] is False
    assert mem.get_state(SESSION, StateKey.TOKEN_BUDGET_USD_LIMITED) is None
