"""Tests for middleware scaffolding protection.

Mirrors deepagents' ``test_graph.py::TestRequiredMiddlewareNamesCoverage`` and
its exclusion-wiring tests, adapted for Sherry's dual-chain model. The
``TestActualChainCompliance`` block is the real drift guard: it feeds the
*actual* lists produced by ``agent/core.py::_build_middlewares`` and
``spawn/core.py::_build_child_middlewares`` through the validator, so removing
a safety-critical middleware from either chain turns this file red.
"""

from __future__ import annotations
from tests.agent.middlewares._typing import as_any


from typing import Any

import pytest

from agent.core import _build_middlewares
from agent.middlewares import (
    HeartbeatStaleness,
    IterationBudget,
    MaxTokensBoostMiddleware,
    OutputRepetitionGuard,
    Summarization,
    ToolCallNormalize,
    ToolGuardrails,
)
from agent.middlewares.scaffolding import (
    MAIN_REQUIRED_CLASSES,
    MAIN_REQUIRED_NAMES,
    SUBAGENT_REQUIRED_CLASSES,
    SUBAGENT_REQUIRED_NAMES,
    RequiredMiddlewareEntry,
    ScaffoldingViolationError,
    _MAIN_REQUIRED,
    _SUBAGENT_REQUIRED,
    validate_required_middleware,
    verify_required_names_coverage,
)
from agent.tools.subagent.spawn.core import _build_child_middlewares
from agent.tools.subagent.types.functional_role import FunctionalRole

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_CONTEXT_WINDOW = 131_072


class _AliasMiddleware:
    """A non-required stand-in exposing only a custom ``.name`` alias."""

    def __init__(self, alias: str) -> None:
        self._alias = alias

    @property
    def name(self) -> str:
        return self._alias


def _real_subagent_chain(
    functional_role: FunctionalRole = FunctionalRole.GENERAL,
    *,
    session_id: str = "",
) -> list[Any]:
    return _build_child_middlewares(
        auxiliary_llm=None,
        main_llm_context_window=_CONTEXT_WINDOW,
        functional_role=functional_role,
        session_id=session_id,
    )


class TestRequiredNamesCoverage:
    """Drift guard: the derived ``*_REQUIRED_NAMES`` cover every entry."""

    def test_main_names_cover_all_classes(self):
        for entry in _MAIN_REQUIRED:
            assert entry.cls.__name__ in MAIN_REQUIRED_NAMES
            for alias in entry.names:
                assert alias in MAIN_REQUIRED_NAMES

    def test_subagent_names_cover_all_classes(self):
        for entry in _SUBAGENT_REQUIRED:
            assert entry.cls.__name__ in SUBAGENT_REQUIRED_NAMES
            for alias in entry.names:
                assert alias in SUBAGENT_REQUIRED_NAMES

    def test_verify_required_names_coverage_passes(self):
        verify_required_names_coverage()


class TestValidateRequiredMiddleware:
    """Branch coverage for validate_required_middleware()."""

    def test_empty_list_raises(self):
        with pytest.raises(ScaffoldingViolationError, match="empty"):
            validate_required_middleware([], chain="main", entries=_MAIN_REQUIRED)

    def test_missing_class_raises(self):
        incomplete = [
            Summarization(model=None),
            IterationBudget(60),
            OutputRepetitionGuard(),
            MaxTokensBoostMiddleware(),
            ToolCallNormalize(),
            HeartbeatStaleness(),
        ]
        with pytest.raises(ScaffoldingViolationError, match="ToolGuardrails"):
            validate_required_middleware(incomplete, chain="subagent", entries=_SUBAGENT_REQUIRED)

    def test_rejection_message_is_actionable(self):
        with pytest.raises(ScaffoldingViolationError) as excinfo:
            validate_required_middleware(
                [IterationBudget(60)], chain="subagent", entries=_SUBAGENT_REQUIRED
            )
        message = str(excinfo.value)
        assert "subagent" in message
        assert "_SUBAGENT_REQUIRED" in message
        assert "scaffolding.py" in message

    def test_missing_name_raises(self):
        entry = RequiredMiddlewareEntry(ToolGuardrails, ("ToolGuardrailsAlias",))
        with pytest.raises(ScaffoldingViolationError, match="ToolGuardrails"):
            validate_required_middleware([IterationBudget(60)], chain="subagent", entries=(entry,))

    def test_alias_name_satisfies_requirement(self):
        entry = RequiredMiddlewareEntry(ToolGuardrails, ("ToolGuardrailsAlias",))
        validate_required_middleware(
            [_AliasMiddleware("ToolGuardrailsAlias")],
            chain="subagent",
            entries=(entry,),
        )

    def test_subclass_does_not_satisfy_parent_requirement(self):
        class _CustomToolGuardrails(ToolGuardrails):
            pass

        with pytest.raises(ScaffoldingViolationError):
            validate_required_middleware(
                [_CustomToolGuardrails()], chain="subagent", entries=_SUBAGENT_REQUIRED
            )

    def test_all_present_passes(self):
        validate_required_middleware(
            _real_subagent_chain(), chain="subagent", entries=_SUBAGENT_REQUIRED
        )


class TestActualChainCompliance:
    """Real-chain drift guard: the assembled lists must pass validation."""

    def test_main_agent_middleware_list_passes(self):
        middleware = _build_middlewares(
            fallback_chain=None,
            auxiliary_llm=None,
            main_llm_context_window=_CONTEXT_WINDOW,
            compression_trigger_ratio=0.8,
        )
        validate_required_middleware(middleware, chain="main", entries=_MAIN_REQUIRED)
        assert MAIN_REQUIRED_CLASSES <= {type(mw) for mw in middleware}

    def test_subagent_middleware_list_passes(self):
        middleware = _real_subagent_chain()
        validate_required_middleware(middleware, chain="subagent", entries=_SUBAGENT_REQUIRED)
        assert SUBAGENT_REQUIRED_CLASSES <= {type(mw) for mw in middleware}

    def test_media_budget_projection_is_required_in_both_chains(self):
        from agent.middlewares.media_pipeline.budget_projection import (
            MediaBudgetProjectionMiddleware,
        )

        main = [
            mw
            for mw in _build_middlewares(
                fallback_chain=None,
                auxiliary_llm=None,
                main_llm_context_window=_CONTEXT_WINDOW,
                compression_trigger_ratio=0.8,
            )
            if not isinstance(mw, MediaBudgetProjectionMiddleware)
        ]
        with pytest.raises(ScaffoldingViolationError, match="MediaBudgetProjection"):
            validate_required_middleware(main, chain="main", entries=_MAIN_REQUIRED)

        child = [
            mw
            for mw in _real_subagent_chain()
            if not isinstance(mw, MediaBudgetProjectionMiddleware)
        ]
        with pytest.raises(ScaffoldingViolationError, match="MediaBudgetProjection"):
            validate_required_middleware(child, chain="subagent", entries=_SUBAGENT_REQUIRED)

    def test_context_eviction_is_required_in_both_chains(self):
        from agent.middlewares.context_eviction import ContextEvictionMiddleware

        main = [
            mw
            for mw in _build_middlewares(
                fallback_chain=None,
                auxiliary_llm=None,
                main_llm_context_window=_CONTEXT_WINDOW,
                compression_trigger_ratio=0.8,
            )
            if not isinstance(mw, ContextEvictionMiddleware)
        ]
        with pytest.raises(ScaffoldingViolationError, match="ContextEviction"):
            validate_required_middleware(main, chain="main", entries=_MAIN_REQUIRED)

        child = [
            mw for mw in _real_subagent_chain() if not isinstance(mw, ContextEvictionMiddleware)
        ]
        with pytest.raises(ScaffoldingViolationError, match="ContextEviction"):
            validate_required_middleware(child, chain="subagent", entries=_SUBAGENT_REQUIRED)

    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            (FunctionalRole.EXECUTOR, 90),
            (FunctionalRole.GENERAL, 60),
            (FunctionalRole.RESEARCHER, 60),
            (FunctionalRole.REVIEWER, 60),
            (FunctionalRole.LIBRARIAN, 60),
        ],
    )
    def test_only_the_executor_gets_the_larger_iteration_budget(self, role, expected):
        middleware = _real_subagent_chain(role)

        budget = next(mw for mw in middleware if isinstance(mw, IterationBudget))

        assert budget.max_iterations == expected

    def test_the_subagent_ceiling_caps_the_role_limit(self, monkeypatch):
        """Preset Roles → Advanced's sub ceiling is a CAP, resolved from the MAIN session."""
        seen: list[str] = []

        def _effective(session_id: str) -> dict:
            seen.append(session_id)
            return {"iteration_budget_sub": 25}

        monkeypatch.setattr("runtime.session.extraction.effective_extraction_config", _effective)
        middleware = _real_subagent_chain(
            FunctionalRole.EXECUTOR, session_id="agent:main-1:subagent:run-1"
        )

        budget = next(mw for mw in middleware if isinstance(mw, IterationBudget))
        assert budget.max_iterations == 25
        # The child key was resolved to the main session, which owns the setting.
        assert seen == ["main-1"]

    @pytest.mark.parametrize(
        ("role", "expected"),
        [(FunctionalRole.EXECUTOR, 90), (FunctionalRole.GENERAL, 60)],
    )
    def test_the_default_ceiling_keeps_each_role_limit(self, monkeypatch, role, expected):
        monkeypatch.setattr(
            "runtime.session.extraction.effective_extraction_config",
            lambda _sid: {"iteration_budget_sub": 90},
        )
        middleware = _real_subagent_chain(role, session_id="agent:main:subagent:x")

        budget = next(mw for mw in middleware if isinstance(mw, IterationBudget))
        assert budget.max_iterations == expected

    def test_a_broken_settings_read_keeps_the_role_limit(self, monkeypatch):
        def _boom(_session_id: str) -> dict:
            raise RuntimeError("settings unavailable")

        monkeypatch.setattr("runtime.session.extraction.effective_extraction_config", _boom)
        middleware = _real_subagent_chain(
            FunctionalRole.EXECUTOR, session_id="agent:main:subagent:x"
        )

        budget = next(mw for mw in middleware if isinstance(mw, IterationBudget))
        assert budget.max_iterations == 90

    def test_compression_llm_is_injected_into_summarization(self):
        """The compression family feeds the summarizer's own model (C1)."""
        compression = object()
        middleware = _build_middlewares(
            fallback_chain=None,
            auxiliary_llm=object(),
            compression_llm=compression,
            main_llm_context_window=_CONTEXT_WINDOW,
            compression_trigger_ratio=0.8,
        )

        summarization = next(mw for mw in middleware if isinstance(mw, Summarization))
        assert summarization._model is compression

    @pytest.mark.asyncio
    async def test_build_graph_validates_before_create_agent(self, monkeypatch):
        """The main graph must fail the build, not call create_agent, when a
        required middleware is missing."""
        from agent import core as agent_core

        class _Checkpointer:
            async def setup(self) -> None:
                return None

            async def aclean_old_checkpoints(self) -> None:
                return None

        async def _checkpointer() -> _Checkpointer:
            return _Checkpointer()

        monkeypatch.setattr(agent_core, "build_async_sqlite_checkpointer", _checkpointer)
        monkeypatch.setattr(agent_core, "build_main_llm", lambda: object())
        monkeypatch.setattr(agent_core, "build_auxiliary_llm", lambda: object())
        monkeypatch.setattr(agent_core, "build_compression_llm", lambda: object())
        monkeypatch.setattr(agent_core, "build_fallback_chain", lambda: object())
        monkeypatch.setattr(agent_core, "get_agent_tools", lambda: [])
        monkeypatch.setattr(agent_core, "_build_middlewares", lambda **_: [])

        create_agent_calls: list[dict[str, Any]] = []

        def _create_agent(**kwargs: Any) -> object:
            create_agent_calls.append(kwargs)
            return object()

        monkeypatch.setattr(agent_core, "create_agent", _create_agent)

        with pytest.raises(ScaffoldingViolationError, match="empty"):
            await agent_core._build_graph(
                temperature=0.8,
                main_llm_context_window=_CONTEXT_WINDOW,
                compression_trigger_ratio=0.8,
            )
        assert create_agent_calls == []


class TestRoleAgnosticDesign:
    """The single _SUBAGENT_REQUIRED set applies to every child role."""

    def test_subagent_required_is_subset_of_main_required(self):
        assert SUBAGENT_REQUIRED_CLASSES.issubset(MAIN_REQUIRED_CLASSES)

    def test_main_only_middleware_not_in_subagent_required(self):
        expected_main_only = {
            "HumanInTheLoop",
            "MessagePersistenceMiddleware",
            "PathGuard",
            "LLMRetryMiddleware",
            # Required for the main agent only: a child's transcript has no
            # working-directory notice to inject and no media intake of its own.
            "WorkspaceNoticeMiddleware",
            "MultimodalProcessor",
            # A child cannot manage shared TaskFlow state (taskflow tools are
            # main_only), so inbound-intent routing lives on the main agent only.
            "TaskIntentRouterMiddleware",
        }
        main_only = MAIN_REQUIRED_CLASSES - SUBAGENT_REQUIRED_CLASSES
        assert {cls.__name__ for cls in main_only} == expected_main_only

    def test_subagent_required_matches_derived_classes(self):
        assert SUBAGENT_REQUIRED_CLASSES == frozenset(e.cls for e in _SUBAGENT_REQUIRED)


class TestSingleSpecTable:
    """Both required sets are projections of agent/middlewares/specs.py."""

    def test_required_sets_are_the_spec_table_projection(self):
        from agent.middlewares.specs import (
            CHILD,
            MAIN,
            MIDDLEWARE_SPECS,
            required_entries,
        )

        assert _MAIN_REQUIRED == required_entries(MAIN)
        assert _SUBAGENT_REQUIRED == required_entries(CHILD)
        for profile, entries in ((MAIN, _MAIN_REQUIRED), (CHILD, _SUBAGENT_REQUIRED)):
            for entry in entries:
                assert any(
                    spec.class_for(as_any(profile)) is entry.cls and profile in spec.required_in
                    for spec in MIDDLEWARE_SPECS
                ), entry.cls.__name__

    def test_catalog_order_is_derived_from_the_table(self):
        from agent.middlewares.catalog import MIDDLEWARE_ORDER
        from agent.middlewares.specs import main_middleware_order

        assert MIDDLEWARE_ORDER == main_middleware_order()
