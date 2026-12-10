"""Auto-discovered contract tests for the whole feature-config registry.

``config/features/`` is the single source of truth for every tool, middleware,
server and runtime tuneable: one ``TypedDict`` (the field contract) plus, for
most modules, one module-level default mapping annotated with that class. A
wrong field name or default changes behaviour globally, so these tests lock the
registry at three levels instead of hand-listing 90 modules:

1. every discovered ``TypedDict`` is non-empty, every key is a legal Python
   identifier, and the required/optional split is enumerable;
2. every runtime default mapping carries exactly the declared keys (no typo,
   no extra key) and every value structurally matches its annotation;
3. the five highest-traffic configs (``BROWSER_AGENT``, ``COMPLETION_JUDGE``,
   ``TASKFLOW_INFRA``, ``TODOLIST_INFRA``, ``TOOLS_TIMEOUTS``) get an explicit
   field-by-field default/type table, and the table may not drift from the
   ``TypedDict`` (an added or removed field fails until the table is updated).

Nested helper ``TypedDict``s that are only used as a field type have no
top-level mapping; they are listed explicitly in ``KNOWN_UNMAPPED`` so a new
unmapped config cannot hide behind a silent skip.
"""

from __future__ import annotations

import typing

import pytest

from config.features import (
    BROWSER_AGENT,
    COMPLETION_JUDGE,
    TASKFLOW_INFRA,
    TODOLIST_INFRA,
    TOOLS_TIMEOUTS,
)
from config.features.agent_side.completion_judge import CompletionJudgeConfig
from config.features.agent_side.taskflow_infra import TaskFlowInfraConfig
from config.features.agent_side.todolist_infra import TodoListInfraConfig
from config.features.agent_side.tools_timeouts import ToolsTimeoutsConfig
from config.features.infra_side.browser_agent import (
    BROWSER_AGENT as BROWSER_AGENT_INSTANCE,
)
from config.features.infra_side.browser_agent import (
    BrowserAgentConfig,
    _build_browser_agent,
)
from config.path import SRC_DIR
from tests.config.features_contract_support import (
    TypedDictRecord,
    discover_typed_dicts,
    value_matches_annotation,
)

pytestmark = [pytest.mark.unit]

TYPED_DICTS = discover_typed_dicts()
MAPPING_CASES = tuple(
    (record, variable, mapping) for record in TYPED_DICTS for variable, mapping in record.mappings
)
MAPPED_RECORDS = tuple(record for record in TYPED_DICTS if record.mappings)
UNMAPPED_RECORDS = tuple(record for record in TYPED_DICTS if not record.mappings)

#: Floors, not exact counts: adding a feature config raises these, never lowers
#: them. They lock the discovery itself — a refactor that stops finding modules
#: must fail here instead of silently shrinking the contract surface.
MIN_DISCOVERED_TYPED_DICTS = 92
MIN_DISCOVERED_RUNTIME_MAPPINGS = 85

#: ``TypedDict``s used only as nested field types (there is no top-level default
#: instance to compare against). Kept as an exact set: an unmapped config that
#: is NOT a known nested spec fails collection of ``test_unmapped_*``.
KNOWN_UNMAPPED = frozenset(
    {
        "CodeEmbedderProfile",
        "CustomThinkingMapping",
        "LocalModelFile",
        "LocalModelSpec",
        "LspRepoLocalRule",
        "LspServerSpec",
        "ThinkingLevelMap",
    }
)


def _record_ids(record: TypedDictRecord) -> str:
    return f"{record.module}.{record.name}"


_RECORD_IDS = [_record_ids(record) for record in TYPED_DICTS]
_MAPPING_IDS = [f"{record.module}.{variable}" for record, variable, _ in MAPPING_CASES]
_UNMAPPED_IDS = [_record_ids(record) for record in UNMAPPED_RECORDS]


def test_discovery_covers_the_registry_surface() -> None:
    assert len(TYPED_DICTS) >= MIN_DISCOVERED_TYPED_DICTS, (
        f"discovered only {len(TYPED_DICTS)} TypedDicts; the registry walk lost modules"
    )
    assert len(MAPPED_RECORDS) >= MIN_DISCOVERED_RUNTIME_MAPPINGS, (
        f"discovered only {len(MAPPED_RECORDS)} TypedDict default mappings"
    )
    names = [record.name for record in TYPED_DICTS]
    assert len(names) == len(set(names)), "TypedDict names must be unique for stable test ids"


@pytest.mark.parametrize("record", TYPED_DICTS, ids=_RECORD_IDS)
def test_typed_dict_declaration_is_well_formed(record: TypedDictRecord) -> None:
    cls = record.cls
    hints = typing.get_type_hints(cls)
    assert hints, f"{record.name} ({record.module}) declares no fields"

    declared = set(hints)
    assert declared == set(cls.__annotations__), (
        f"{record.name}: resolved hints and raw annotations disagree"
    )
    for key in declared:
        assert key.isidentifier(), f"{record.name} declares non-identifier key {key!r}"
        assert not key.startswith("__"), f"{record.name} declares dunder key {key!r}"

    required = set(getattr(cls, "__required_keys__", declared))
    optional = set(getattr(cls, "__optional_keys__", frozenset()))
    assert required | optional == declared, (
        f"{record.name}: required/optional keys do not cover the annotations"
    )
    assert not required & optional, f"{record.name}: a key is both required and optional"


@pytest.mark.parametrize(
    ("record", "variable", "mapping"),
    MAPPING_CASES,
    ids=_MAPPING_IDS,
)
def test_runtime_mapping_keys_match_typed_dict(
    record: TypedDictRecord, variable: str, mapping: dict
) -> None:
    declared = record.declared_keys
    required = record.required_keys
    missing_required = sorted(required - set(mapping))
    extra = sorted(set(mapping) - declared)
    assert not missing_required, f"{variable} is missing required field(s): {missing_required}"
    assert not extra, f"{variable} declares undeclared key(s): {extra}"


@pytest.mark.parametrize(
    ("record", "variable", "mapping"),
    MAPPING_CASES,
    ids=_MAPPING_IDS,
)
def test_runtime_mapping_values_match_annotations(
    record: TypedDictRecord, variable: str, mapping: dict
) -> None:
    hints = typing.get_type_hints(record.cls)
    mismatches = [
        f"{variable}[{key!r}] = {value!r} does not match {hints[key]!r}"
        for key, value in mapping.items()
        if key in hints and not value_matches_annotation(value, hints[key])
    ]
    assert not mismatches, "\n".join(mismatches)


@pytest.mark.parametrize("record", UNMAPPED_RECORDS, ids=_UNMAPPED_IDS)
def test_unmapped_typed_dict_is_a_known_nested_spec(record: TypedDictRecord) -> None:
    assert record.name in KNOWN_UNMAPPED, (
        f"{record.name} has no runtime mapping and is not a known nested spec; "
        "add a default mapping or list it in KNOWN_UNMAPPED"
    )


def test_known_unmapped_allowlist_is_current() -> None:
    discovered = {record.name for record in UNMAPPED_RECORDS}
    assert discovered == set(KNOWN_UNMAPPED), (
        "KNOWN_UNMAPPED is stale: "
        f"missing_from_allowlist={sorted(discovered - set(KNOWN_UNMAPPED))}, "
        f"no_longer_unmapped={sorted(set(KNOWN_UNMAPPED) - discovered)}"
    )


def test_registry_package_reexports_every_runtime_mapping() -> None:
    import config.features as registry

    missing = [
        variable
        for _, variable, mapping in MAPPING_CASES
        if getattr(registry, variable, None) is not mapping
    ]
    assert not missing, f"config.features does not re-export: {sorted(missing)}"


# ---------------------------------------------------------------------------
# High-frequency configs: explicit field/default/type tables.
#
# Every tuple is (field, default, exact runtime type). Values are the shipped
# defaults from the source module. Env-driven fields assert their documented
# default; BROWSER_AGENT is built from an EMPTY env mapping so its defaults are
# deterministic regardless of the developer's DISPLAY.
# ---------------------------------------------------------------------------

BROWSER_AGENT_DEFAULTS = _build_browser_agent({})

BROWSER_AGENT_ROWS: list[tuple[str, object, type]] = [
    ("enabled", 0, int),
    ("enabled_env_var", "SHERRY_BROWSER_AGENT_ENABLED", str),
    ("headless", 1, int),
    ("headless_env_var", "SHERRY_BROWSER_HEADLESS", str),
    ("executable", "", str),
    ("executable_env_var", "SHERRY_BROWSER_EXECUTABLE", str),
    (
        "executable_candidates",
        ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"),
        tuple,
    ),
    ("user_data_dir", str(SRC_DIR / "data" / "browser-profile"), str),
    ("max_pages", 8, int),
    ("idle_timeout_s", 1800.0, float),
    ("idle_sweep_interval_s", 60.0, float),
    ("launch_timeout_s", 20.0, float),
    ("nav_timeout_s", 15.0, float),
    ("op_timeout_s", 8.0, float),
    ("screenshot_max_bytes", 12 * 1024 * 1024, int),
    ("screencast_quality", 70, int),
    ("screencast_max_width", 1600, int),
    ("screencast_max_height", 1200, int),
    ("snapshot_max_elements", 200, int),
    ("snapshot_max_text_chars", 4000, int),
    ("allow_evaluate", 0, int),
    ("allow_evaluate_env_var", "SHERRY_BROWSER_ALLOW_EVALUATE", str),
    ("debug_capture", 1, int),
    ("debug_capture_env_var", "SHERRY_BROWSER_DEBUG_CAPTURE", str),
    ("debug_buffer_max", 200, int),
    ("auto_screenshot", 0, int),
    ("auto_screenshot_env_var", "SHERRY_BROWSER_AUTO_SCREENSHOT", str),
    ("auto_screenshot_max_bytes", 512 * 1024, int),
    ("wait_default_timeout_s", 5.0, float),
]

COMPLETION_JUDGE_ROWS: list[tuple[str, object, type]] = [
    ("enabled", True, bool),
    ("goal_max_turns", 5, int),
    ("fact_check", True, bool),
    ("max_retries", 2, int),
    ("max_result_chars", 8000, int),
    ("on_judge_error", "block", str),
]

TASKFLOW_INFRA_ROWS: list[tuple[str, object, type]] = [
    ("busy_timeout_ms", 5000, int),
    ("init_wait_timeout_s", 10.0, float),
    ("persist_max_attempts", 3, int),
    ("wait_all_min_poll_interval_seconds", 0.05, float),
    ("wait_all_default_timeout_seconds", 300.0, float),
    ("wait_all_default_poll_interval_seconds", 0.5, float),
    ("waiting_timeout_hours", 24, int),
    ("stale_action_hours", 12, int),
    ("unreferenced_flow_grace_seconds", 300.0, float),
    ("finish_nudge_max", 2, int),
    ("finish_failure_limit", 2, int),
    ("finish_protocol_violation_limit", 3, int),
    ("max_total_flows_per_session", 200, int),
    ("prune_debounce_seconds", 60.0, float),
    ("max_steps_per_flow", 20, int),
    ("max_flows_per_session", 20, int),
    ("auto_kill_on_detach", True, bool),
    ("max_parallel_dispatch", 4, int),
    ("auto_dispatch_initial_ready", True, bool),
    ("auto_dispatch_all_ready_on_resume", True, bool),
    ("taskflow_reminder_cooldown_when_ready", 1, int),
    ("heartbeat_timeout_s", 600.0, float),
    ("deadlock_tool_fail_count", 3, int),
    ("deadlock_judge_fail_count", 5, int),
    ("deadlock_no_progress_s", 1800.0, float),
    ("reviewer_checklist_enabled", True, bool),
    ("aggregate_result_per_dep_max_chars", 4000, int),
    ("aggregate_result_total_max_chars", 16000, int),
]

TODOLIST_INFRA_ROWS: list[tuple[str, object, type]] = [
    ("store_busy_timeout_ms", 5000, int),
    ("store_init_wait_timeout_s", 10.0, float),
    ("position_shift_offset", 1_000_000, int),
    ("orphan_flow_on_drop", "refuse", str),
    ("trigger_sweep_after_replace", True, bool),
    ("stagnation_max_stagnation", 3, int),
    ("diff_stagnation_threshold", 2, int),
    ("stagnation_base_cooldown_s", 2.0, float),
    ("stagnation_max_cooldown_s", 60.0, float),
    ("stagnation_failure_reset_window_s", 300, int),
    ("stagnation_max_recovery_attempts", 2, int),
    ("todo_write_nudge_turns", 10, int),
    ("continuation_self_idle_wait_s", 30.0, float),
    ("continuation_self_idle_poll_s", 0.5, float),
    ("max_continuation_turns", 15, int),
    ("verify_todo_enabled", True, bool),
    ("max_verify_respawns", 2, int),
    ("verify_no_reviewer_turns", 2, int),
    ("verify_settle_wait_s", 30.0, float),
]

TOOLS_TIMEOUTS_ROWS: list[tuple[str, object, type]] = [
    ("web_search_timeout_seconds", 15, int),
    ("web_search_retry_backoff_min_s", 5, int),
    ("web_search_retry_backoff_max_s", 45, int),
    ("web_search_retry_max_attempts", 3, int),
    # Env-driven (TERMINAL_DEFAULT_TIMEOUT_SECONDS / PYTHON_REPL_TIMEOUT_SECONDS):
    # the shipped default is asserted; the env sweep lives in `.env` handling.
    ("terminal_timeout_seconds", 120, int),
    ("terminal_max_timeout_seconds", 600, int),
    ("fd_write_threshold_bytes", 100_000, int),
    ("python_repl_timeout_seconds", 120, int),
    ("ptc_timeout_seconds", 120, int),
    ("sandbox_bwrap_probe_timeout_seconds", 3, int),
    ("message_search_max_session_chars", 100_000, int),
    ("message_search_checkpoint_fallback_enabled", True, bool),
    ("skill_view_max_name_length", 64, int),
    ("skill_view_max_description_length", 1024, int),
    ("skill_manage_max_name_length", 64, int),
    ("skill_manage_max_description_length", 1024, int),
    ("skill_manage_max_skill_content_chars", 100_000, int),
    ("skill_manage_umbrella_skill_char_target", 15_000, int),
    ("skill_manage_max_skill_file_bytes", 1_048_576, int),
    ("file_tools_read_default_limit", 500, int),
    ("file_tools_read_max_limit", 2000, int),
    ("web_fetch_timeout_seconds", 30, int),
    ("web_fetch_local_timeout_seconds", 10, int),
    ("web_fetch_max_bytes", 10_485_760, int),
    ("web_fetch_max_output_chars", 50_000, int),
    ("session_messages_token_budget", 4000, int),
    ("session_messages_per_message_token_budget", 500, int),
    ("read_file_token_budget", 4000, int),
    ("read_file_budget_ratio", 0.85, float),
    ("read_file_max_line_tokens", 4000, int),
    ("read_file_max_whole_read_bytes", 262_144, int),
    ("read_file_fast_path_threshold_bytes", 10_485_760, int),
    ("read_file_stream_chunk_bytes", 65_536, int),
    ("read_image_max_bytes", 20 * 1024 * 1024, int),
    ("pdf_max_file_bytes", 20 * 1024 * 1024, int),
    ("pdf_max_pages_per_request", 20, int),
    ("pdf_render_timeout_s", 120.0, float),
    ("pdf_render_dpi", 100, int),
    ("file_tools_search_default_limit", 50, int),
    ("file_tools_search_max_limit", 200, int),
    ("file_tools_search_max_context", 5, int),
    ("file_tools_search_max_matches", 10_000, int),
    ("file_tools_search_time_budget_s", 5.0, float),
    ("file_tools_search_prune_dirs", ["proc", "sys", "dev"], list),
    ("question_option_max_length", 30, int),
    ("question_min_length", 2, int),
    ("question_custom_max_length", 6, int),
    ("user_terminal_timeout_seconds", 120, int),
]

HIGH_FREQUENCY_CONFIGS = [
    ("BROWSER_AGENT", BROWSER_AGENT_DEFAULTS, BrowserAgentConfig, BROWSER_AGENT_ROWS),
    ("COMPLETION_JUDGE", COMPLETION_JUDGE, CompletionJudgeConfig, COMPLETION_JUDGE_ROWS),
    ("TASKFLOW_INFRA", TASKFLOW_INFRA, TaskFlowInfraConfig, TASKFLOW_INFRA_ROWS),
    ("TODOLIST_INFRA", TODOLIST_INFRA, TodoListInfraConfig, TODOLIST_INFRA_ROWS),
    ("TOOLS_TIMEOUTS", TOOLS_TIMEOUTS, ToolsTimeoutsConfig, TOOLS_TIMEOUTS_ROWS),
]

_FIELD_CASES: list[tuple[str, dict, str, object, type]] = []
_FIELD_IDS: list[str] = []
for _config_name, _instance, _typed_dict, _rows in HIGH_FREQUENCY_CONFIGS:
    for _key, _expected, _expected_type in _rows:
        _FIELD_CASES.append((_config_name, _instance, _key, _expected, _expected_type))
        _FIELD_IDS.append(f"{_config_name}.{_key}")


@pytest.mark.parametrize(
    ("config_name", "instance", "key", "expected", "expected_type"),
    _FIELD_CASES,
    ids=_FIELD_IDS,
)
def test_high_frequency_config_field_contract(
    config_name: str,
    instance: dict,
    key: str,
    expected: object,
    expected_type: type,
) -> None:
    assert key in instance, f"{config_name} is missing field {key!r}"
    actual = instance[key]
    assert actual == expected, f"{config_name}[{key!r}] = {actual!r}, expected {expected!r}"
    assert type(actual) is expected_type, (
        f"{config_name}[{key!r}] has type {type(actual).__name__}, "
        f"expected {expected_type.__name__}"
    )


@pytest.mark.parametrize(
    ("config_name", "instance", "typed_dict", "rows"),
    HIGH_FREQUENCY_CONFIGS,
    ids=[case[0] for case in HIGH_FREQUENCY_CONFIGS],
)
def test_high_frequency_contract_covers_every_field(
    config_name: str,
    instance: dict,
    typed_dict: type,
    rows: list[tuple[str, object, type]],
) -> None:
    declared = set(typing.get_type_hints(typed_dict))
    described = {key for key, _, _ in rows}
    assert described == declared, (
        f"{config_name} contract table drifted: "
        f"not_in_table={sorted(declared - described)}, "
        f"not_in_typed_dict={sorted(described - declared)}"
    )
    assert set(instance) == declared, (
        f"{config_name} runtime keys drifted from its TypedDict: "
        f"missing={sorted(declared - set(instance))}, "
        f"extra={sorted(set(instance) - declared)}"
    )


def test_browser_agent_headless_follows_display() -> None:
    assert _build_browser_agent({})["headless"] == 1
    assert _build_browser_agent({"DISPLAY": ":0"})["headless"] == 0


def test_browser_agent_builder_applies_env_overrides() -> None:
    built = _build_browser_agent(
        {
            "SHERRY_BROWSER_AGENT_ENABLED": "1",
            "SHERRY_BROWSER_HEADLESS": "0",
            "SHERRY_BROWSER_EXECUTABLE": "  /usr/bin/chromium  ",
            "SHERRY_BROWSER_ALLOW_EVALUATE": "true",
            "SHERRY_BROWSER_DEBUG_CAPTURE": "0",
            "SHERRY_BROWSER_AUTO_SCREENSHOT": "1",
            "DISPLAY": ":99",
        }
    )
    assert built["enabled"] == 1
    assert built["headless"] == 0
    assert built["executable"] == "/usr/bin/chromium"
    assert built["allow_evaluate"] == 1
    assert built["debug_capture"] == 0
    assert built["auto_screenshot"] == 1


def test_browser_agent_module_constant_matches_empty_env_build() -> None:
    assert set(BROWSER_AGENT) == set(BROWSER_AGENT_INSTANCE)
    assert set(BROWSER_AGENT) == set(BROWSER_AGENT_DEFAULTS)


def test_tool_timeout_and_limit_invariants() -> None:
    assert (
        TOOLS_TIMEOUTS["web_search_retry_backoff_min_s"]
        < TOOLS_TIMEOUTS["web_search_retry_backoff_max_s"]
    )
    assert (
        TOOLS_TIMEOUTS["file_tools_read_default_limit"]
        <= TOOLS_TIMEOUTS["file_tools_read_max_limit"]
    )
    assert (
        TOOLS_TIMEOUTS["file_tools_search_default_limit"]
        <= TOOLS_TIMEOUTS["file_tools_search_max_limit"]
    )
    assert (
        TOOLS_TIMEOUTS["python_repl_timeout_seconds"]
        <= TOOLS_TIMEOUTS["terminal_max_timeout_seconds"]
    )
