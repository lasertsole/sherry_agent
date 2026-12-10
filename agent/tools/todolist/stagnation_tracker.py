"""Continuation stagnation tracker: stagnation detection, backoff cooldown, abort
detection, and recovery-mode accounting for the todo-continuation enforcer.

Modeled on omo ``todo-continuation-enforcer``:

- ``CONTINUATION_COOLDOWN_MS`` → ``_BASE_COOLDOWN_S``
- ``MAX_CONSECUTIVE_FAILURES`` / ``MAX_STAGNATION_COUNT`` → ``_MAX_STAGNATION``
- ``FAILURE_RESET_WINDOW_MS`` → ``_FAILURE_RESET_WINDOW_S``

All state is module-level and per-session. The monotonic clock is read through
``_now`` so tests can drive time deterministically (no real sleeps). The module
is intentionally pure: no I/O, no logging, no event-loop assumptions.
"""

import time

from config.features import TODOLIST_INFRA

# Bound to the feature registry (single source of truth); names preserved.
_MAX_STAGNATION = TODOLIST_INFRA["stagnation_max_stagnation"]
_DIFF_STAGNATION_THRESHOLD = TODOLIST_INFRA["diff_stagnation_threshold"]
_BASE_COOLDOWN_S = TODOLIST_INFRA["stagnation_base_cooldown_s"]
_MAX_COOLDOWN_S = TODOLIST_INFRA["stagnation_max_cooldown_s"]
_FAILURE_RESET_WINDOW_S = TODOLIST_INFRA["stagnation_failure_reset_window_s"]
_MAX_RECOVERY_ATTEMPTS = TODOLIST_INFRA["stagnation_max_recovery_attempts"]
_MAX_CONTINUATION_TURNS = TODOLIST_INFRA["max_continuation_turns"]

# per-session state
_stagnation_count: dict[str, int] = {}
_last_snapshot: dict[str, str] = {}  # session_id → "content=status|..."
#: Working-tree diff hash from the previous continuation turn. Complements the
#: plan-text snapshot: a model can keep the todo text changing while the actual
#: code patch stays byte-identical (repeated "closure flow" passes). An EMPTY
#: hash (non-git project / git failure / fail-open) is never recorded — it
#: breaks the streak instead of counting as "no progress".
_last_diff_hash: dict[str, str] = {}
_diff_stagnation_count: dict[str, int] = {}
_last_inject_time: dict[str, float] = {}  # session_id → last injection timestamp
_last_failure_time: dict[str, float] = {}  # session_id → last stagnation timestamp
_recovery_attempts: dict[str, int] = {}  # session_id → recovery attempts used
#: How many turns the model has not touched ``todo``. A board the agent
#: keeps advancing through TaskFlow can clear the stagnation streak (the plan
#: snapshot changes) while the TODO list quietly rots: this counter is the only
#: signal for that shape.
_turns_since_todowrite: dict[str, int] = {}
#: Consecutive continuation turns whose directive was CONFIRMED delivered
#: (``mark_injected`` only runs after the trigger accepted it). A real user
#: message — or a subagent-completion turn, which is a new event, not a
#: continuation — resets it back to zero.
_continuation_turns: dict[str, int] = {}
#: Consecutive verify-only turns where the system [VERIFY] todo has NO reviewer
#: linked. ``max_verify_respawns`` cannot see this shape (nothing was ever
#: spawned), so this counter drives the "verify yourself and cancel" escape.
#: Reset when a reviewer appears, work re-opens, or the plan itself resets.
_verify_no_reviewer_turns: dict[str, int] = {}
#: Set once the cap is reached: the enforcer stops injecting until a real user
#: message resets the session. Without it the stop directive's own turn would
#: be seen as "plan still incomplete" and get another directive.
_stopped: dict[str, bool] = {}


def _now() -> float:
    """Monotonic clock seam (monkeypatched in tests for determinism)."""
    return time.monotonic()


def _snapshot(todos: list[dict]) -> str:
    """Stable snapshot of the list: content + status per todo, in order."""
    return "|".join(f"{t['content']}={t['status']}" for t in todos)


def check_stagnation(session_id: str, todos: list[dict]) -> bool:
    """Return True when the snapshot has been unchanged ``_MAX_STAGNATION`` times.

    On an unchanged snapshot the streak increments and the failure time is
    refreshed. On a changed snapshot the streak is cleared only when the last
    recorded failure is older than ``_FAILURE_RESET_WINDOW_S``; otherwise it is
    retained (an oscillation is still progress-stall evidence).
    """
    snapshot = _snapshot(todos)
    if _last_snapshot.get(session_id) == snapshot:
        _stagnation_count[session_id] = _stagnation_count.get(session_id, 0) + 1
        _last_failure_time[session_id] = _now()
    else:
        last_fail = _last_failure_time.get(session_id)
        if last_fail and (_now() - last_fail) > _FAILURE_RESET_WINDOW_S:
            _stagnation_count[session_id] = 0
        else:
            _stagnation_count[session_id] = _stagnation_count.get(session_id, 0)
    _last_snapshot[session_id] = snapshot
    return _stagnation_count.get(session_id, 0) >= _MAX_STAGNATION


def check_diff_stagnation(session_id: str, diff_hash: str) -> bool:
    """Return True when the code patch has not changed for N continuation turns.

    ``diff_hash`` is the working-tree diff fingerprint taken at turn end. An
    unchanged hash across consecutive continuation turns means the model is
    churning (e.g. editing the plan while never changing the code); a changed
    hash means real progress and clears the streak. An EMPTY hash is the
    fail-open signal (non-git project, git unavailable, read failure): it clears
    the streak and stores nothing, so a non-git session can never be flagged.

    This runs in parallel with the plan-text ``check_stagnation`` — either one
    firing stops the continuation gate.
    """
    if not diff_hash:
        _last_diff_hash.pop(session_id, None)
        _diff_stagnation_count.pop(session_id, None)
        return False
    if _last_diff_hash.get(session_id) == diff_hash:
        _diff_stagnation_count[session_id] = _diff_stagnation_count.get(session_id, 0) + 1
    else:
        _diff_stagnation_count[session_id] = 0
    _last_diff_hash[session_id] = diff_hash
    return _diff_stagnation_count.get(session_id, 0) >= _DIFF_STAGNATION_THRESHOLD


def record_diff_baseline(session_id: str, diff_hash: str) -> None:
    """Set the diff fingerprint as a fresh baseline with a zero streak.

    A real user turn (or a turn with step children in flight) is a new event:
    whatever the patch looked like, it must not inherit an earlier no-progress
    streak. An empty hash (fail-open) clears the diff state entirely.
    """
    if not diff_hash:
        _last_diff_hash.pop(session_id, None)
        _diff_stagnation_count.pop(session_id, None)
        return
    _last_diff_hash[session_id] = diff_hash
    _diff_stagnation_count[session_id] = 0


def is_in_cooldown(session_id: str) -> bool:
    """True while the exponential-backoff cooldown since the last injection holds.

    Cooldown = ``min(_BASE_COOLDOWN_S * 2^min(failures, 5), _MAX_COOLDOWN_S)``.
    """
    last = _last_inject_time.get(session_id)
    if last is None:
        return False
    failures = _stagnation_count.get(session_id, 0)
    cooldown = min(_BASE_COOLDOWN_S * (2 ** min(failures, 5)), _MAX_COOLDOWN_S)
    return (_now() - last) < cooldown


def mark_injected(session_id: str) -> None:
    """Record a CONFIRMED injection: timestamp it and count the turn.

    This is the one chokepoint every continuation/recovery/stop directive
    passes through after the trigger accepted it, so the count here is the
    live number of consecutive continuation turns — a failed trigger never
    increments it (that turn simply retries next turn).
    """
    _last_inject_time[session_id] = _now()
    _continuation_turns[session_id] = _continuation_turns.get(session_id, 0) + 1


def continuation_turns(session_id: str) -> int:
    """Consecutive continuation turns delivered for this session."""
    return _continuation_turns.get(session_id, 0)


def continuation_cap() -> int:
    """The configured consecutive-continuation ceiling."""
    return _MAX_CONTINUATION_TURNS


def is_stopped(session_id: str) -> bool:
    """True once the cap was hit: no more injections until a user message."""
    return _stopped.get(session_id, False)


def mark_stopped(session_id: str) -> None:
    """Latch the cap for this session (the stop directive was delivered)."""
    _stopped[session_id] = True


def reset_continuation_turns(session_id: str) -> None:
    """Reset the continuation counter + stop latch (a real user turn arrived).

    Deliberately does NOT touch the stagnation/recovery state: the model may
    still be in the same stall, and the user's message does not prove progress.
    The verify-no-reviewer streak is plan-phase state, not turn-type state: a
    user message that leaves the verify todo alone does not reset it (the escape
    must stay bounded even then). It clears with the plan (``reset``) or when a
    reviewer is linked / work re-opens.
    """
    _continuation_turns.pop(session_id, None)
    _stopped.pop(session_id, None)


def record_verify_no_reviewer_turn(session_id: str) -> int:
    """Count one verify-only turn with no reviewer linked; return the streak."""
    _verify_no_reviewer_turns[session_id] = _verify_no_reviewer_turns.get(session_id, 0) + 1
    return _verify_no_reviewer_turns[session_id]


def verify_no_reviewer_turns(session_id: str) -> int:
    """Consecutive verify-only turns without a linked reviewer."""
    return _verify_no_reviewer_turns.get(session_id, 0)


def reset_verify_no_reviewer_turns(session_id: str) -> None:
    """Clear the verify-no-reviewer streak (reviewer linked / work re-opened)."""
    _verify_no_reviewer_turns.pop(session_id, None)


def should_enter_recovery(session_id: str) -> bool:
    """True when the session is stagnant and recovery attempts remain."""
    if _stagnation_count.get(session_id, 0) >= _MAX_STAGNATION:
        return _recovery_attempts.get(session_id, 0) < _MAX_RECOVERY_ATTEMPTS
    return False


def enter_recovery(session_id: str) -> None:
    """Consume a recovery attempt and clear the streak it responds to."""
    _stagnation_count[session_id] = 0
    _recovery_attempts[session_id] = _recovery_attempts.get(session_id, 0) + 1


def record_turn(session_id: str) -> None:
    """Count one more turn without a ``todo`` call (per agent turn)."""
    _turns_since_todowrite[session_id] = _turns_since_todowrite.get(session_id, 0) + 1


def record_todowrite(session_id: str) -> None:
    """The model used ``todo``: the todo list just got refreshed."""
    _turns_since_todowrite[session_id] = 0


def turns_since_todowrite(session_id: str) -> int:
    """Turns since the last ``todo`` for this session (0 = this turn)."""
    return _turns_since_todowrite.get(session_id, 0)


def reset(session_id: str) -> None:
    """Clear all tracker state for a session (user takeover / all todos done)."""
    _stagnation_count.pop(session_id, None)
    _last_snapshot.pop(session_id, None)
    _last_diff_hash.pop(session_id, None)
    _diff_stagnation_count.pop(session_id, None)
    _last_inject_time.pop(session_id, None)
    _last_failure_time.pop(session_id, None)
    _recovery_attempts.pop(session_id, None)
    _turns_since_todowrite.pop(session_id, None)
    _continuation_turns.pop(session_id, None)
    _verify_no_reviewer_turns.pop(session_id, None)
    _stopped.pop(session_id, None)


def is_abort_error(error: Exception) -> bool:
    """True when ``error`` is an abort-class failure (user cancel / timeout).

    An aborted turn must never trigger continuation: the user or the runtime
    deliberately stopped the work.
    """
    error_str = str(error).lower()
    abort_markers = [
        "abort",
        "cancelled",
        "interrupted by user",
        "operation cancelled",
        "timeout",
    ]
    return any(marker in error_str for marker in abort_markers)
