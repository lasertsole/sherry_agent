"""Regression lock: the VERIFY directive is caller self-verification.

The reviewer subagent role is gone. The [VERIFY] todo and its continuation
directive must tell the CALLER to verify the work itself; the old reviewer
report schema, spawns and "linked reviewer" completion rule must be gone.
Intent-drift guidance stays additive: it never replaces the hands-on checks.
"""

from __future__ import annotations


import pytest

pytestmark = [pytest.mark.unit]

_SELF_VERIFY_MARKERS = (
    "[VERIFY TODO]",
    "YOURSELF",
    "no reviewer subagent is spawned for it",
    "Phase 1",
    "Phase 2",
    "patch it back to pending",
    "enter_plan_mode(replan=True)",
)
_ORIGINAL_FINAL_CHECK_RULE = (
    "- Read what you changed (`git diff` / the edited files): confirm it matches the\n"
    "  request, with no stubs, TODOs, placeholders or unrequested scope creep."
)


class TestSystemPromptUntouched:
    def test_intent_anchor_is_not_part_of_the_system_prompt(self):
        """The anchor rides the reminder layer; the cached system prompt is unchanged."""
        from workspace.prompt_builder import build_system_prompt

        assert "Intent Anchor" not in build_system_prompt()


class TestVerifyDirectiveOriginalContract:
    def test_self_verification_directive_is_present(self):
        from agent.middlewares.todo_continuation.core import _VERIFY_DIRECTIVE

        for marker in _SELF_VERIFY_MARKERS:
            assert marker in _VERIFY_DIRECTIVE

    def test_reviewer_spawn_and_report_schema_are_gone(self):
        from agent.middlewares.todo_continuation.core import _VERIFY_DIRECTIVE

        assert "sessions_spawn" not in _VERIFY_DIRECTIVE
        assert "functional_role" not in _VERIFY_DIRECTIVE
        assert '"verified": true' not in _VERIFY_DIRECTIVE
        assert "linked, finished reviewer" not in _VERIFY_DIRECTIVE
        assert "read its report" not in _VERIFY_DIRECTIVE

    def test_final_verification_reminder_keeps_all_original_checks(self):
        from agent.middlewares.todo_continuation.core import _VERIFICATION_REMINDER

        assert _ORIGINAL_FINAL_CHECK_RULE in _VERIFICATION_REMINDER
        assert (
            "- Actually run the checks (tests / typecheck / lint) through the terminal tool."
            in _VERIFICATION_REMINDER
        )
        assert '"Probably works" = NOT verified.' in _VERIFICATION_REMINDER
        assert "Intent Anchor" in _VERIFICATION_REMINDER  # the appended check


class TestVerifyTodoTextOriginalContract:
    @pytest.mark.parametrize(
        "lang,self_verify_marker",
        [
            ("en", "YOURSELF"),
            ("zh", "自行"),
            ("ja", "自分で"),
            ("ko", "직접"),
        ],
    )
    def test_verify_todo_text_tells_the_caller_to_verify_itself(self, lang, self_verify_marker):
        from agent.tools.todolist.service import _VERIFY_BASE_BY_LANG

        text = _VERIFY_BASE_BY_LANG[lang]
        assert self_verify_marker in text
        assert "sessions_spawn" not in text
        assert "functional_role" not in text
        assert "subagent_id" not in text
