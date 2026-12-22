"""Subagent completion-judge / goal-loop configuration.

The completion judge combines deterministic handoff fact checks with an
auxiliary-LLM semantic verdict. Hard factual contradictions yield FAILED with
feedback before the LLM is called; otherwise the judge returns DONE, CONTINUE
or DRIFTED. A CONTINUE or DRIFTED verdict injects the judge's guidance and the
subagent runs another turn (goal loop) up to ``goal_max_turns`` turns. A model
or parse failure is fail-open to DONE, so a judge outage cannot trap a child in
the loop.

``enabled`` is the master switch: with it off, neither the goal loop nor a
single judge call happens, whatever ``goal_max_turns`` a caller passes —
``goal_max_turns=1`` was the old implicit workaround and a caller could raise
it back on.

One judge call is skipped even while enabled: a first turn that produced a
result AND left the deterministic verification with no hard contradictions and
at least one success-path evidence check. The judge could only restate what
those checks already prove, so a simple spawn ("read this file") no longer pays
for it.
"""

from typing import Literal, TypedDict


class CompletionJudgeConfig(TypedDict):
    """Tuneables for the subagent completion judge and its goal loop."""

    enabled: bool
    """Master switch for the goal loop and every judge call it would make."""

    goal_max_turns: int
    """Goal-loop turn safety net (including the first turn); continuation boost
    is the primary budget limiter, this caps runaway loops if boost misbehaves."""

    fact_check: bool
    """Whether handoff claims are verified against shadow git and trajectory."""

    max_retries: int
    """Maximum FAILED verdicts retried by TaskFlow resume."""

    max_result_chars: int
    """Result-text limit handed to the judge prompt."""

    on_judge_error: Literal["block", "pass"]
    """How resume treats a judge outage: block (safe default) or pass (legacy)."""


COMPLETION_JUDGE: CompletionJudgeConfig = {
    "enabled": True,
    # Safety net: 1 opening turn + 3 decreasing boost rounds + 1 spare turn.
    "goal_max_turns": 5,
    "fact_check": True,
    "max_retries": 2,
    "max_result_chars": 8000,
    "on_judge_error": "block",
}
