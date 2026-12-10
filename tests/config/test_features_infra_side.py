"""Unit tests for the infra-side feature configuration registry.

Covers ``config/features/infra_side/``:
(a) every instance's keys exactly match its ``TypedDict`` annotations;
(b) spot-checked default values per feature;
(c) ``_build_gateway`` env injection and loopback defaults;
(d) collection-shaped fields (dict / frozenset / tuple / list) keep their type.
"""

import pytest

from config.features import infra_side as fs
from config.features.infra_side.auth import build_auth
from config.features.infra_side.browser_agent import _build_browser_agent
from config.features.infra_side.gateway import _build_gateway
from config.features.infra_side.web_search import build_web_search_config

pytestmark = [pytest.mark.unit]

# (name, instance, TypedDict, spot-checked defaults; GATEWAY is env-sourced and
# exercised by the dedicated builder tests instead).
CASES: list[tuple[str, object, object, dict[str, object]]] = [
    (
        "AUTH",
        fs.AUTH,
        fs.AuthConfig,
        {
            # Shipped defaults: protection off, loopback exempt, HS256, 12h/7d.
            "enabled": False,
            "require_auth_non_loopback": True,
            "session_ttl_seconds": 43200,
            "refresh_ttl_seconds": 604800,
            "jwt_algorithm": "HS256",
            "jwt_secret": "",
            "cookie_name": "sherry_session",
            "refresh_cookie_name": "sherry_refresh",
            "refresh_cookie_path": "/auth/refresh",
            "cookie_samesite": "strict",
            "scrypt_n": 16384,
            "min_password_length": 8,
        },
    ),
    ("BUS", fs.BUS, fs.BusConfig, {"queue_maxsize": 1000}),
    (
        "HTTP_UPLOAD",
        fs.HTTP_UPLOAD,
        fs.HttpUploadConfig,
        {
            "max_image_bytes": 25 * 1024 * 1024,
            "max_audio_bytes": 100 * 1024 * 1024,
            "max_video_bytes": 500 * 1024 * 1024,
        },
    ),
    (
        "RETRY_BACKOFF",
        fs.RETRY_BACKOFF,
        fs.RetryBackoffConfig,
        {
            "jittered_base_delay": 2.0,
            "jittered_max_delay": 60.0,
            "jittered_jitter": 0.3,
            "backoff_floor": 0.1,
            "adaptive_base_delay": 5.0,
            "adaptive_max_delay": 120.0,
        },
    ),
    (
        "SERVER_HTTP",
        fs.SERVER_HTTP,
        fs.ServerHttpConfig,
        {
            "log_dir": "/logs/output",
            "media_dir_name": "media",
            "turn_page_size": 200,
            "audio_default_ext": ".mp3",
            "image_default_ext": ".png",
            "video_default_ext": ".mp4",
            "memory_max_content_length": 8000,
        },
    ),
    (
        "WS_STREAM",
        fs.WS_STREAM,
        fs.WsStreamConfig,
        {
            "max_continuation_retries": 4,
            "max_reasoning_only_retries": 2,
            "drain_error_backoff_s": 1.0,
            "max_flatten_depth": 5,
        },
    ),
    (
        "INPUT_QUEUE",
        fs.INPUT_QUEUE,
        fs.InputQueueConfig,
        {
            "busy_timeout_ms": 5000,
            "init_wait_timeout_s": 10.0,
            "max_active_per_session": 20,
            "expiry_seconds": 86400.0,
            "lock_sweep_threshold": 256,
        },
    ),
    (
        "HEARTBEAT_SERVICE",
        fs.HEARTBEAT_SERVICE,
        fs.HeartbeatServiceConfig,
        {
            "ws_session_id": "default",
            "heartbeat_file_name": "HEARTBEAT.md",
            "max_content_length": 2000,
            "interval_s": 1800,
            "backoff_factor": 2.0,
            "backoff_max_interval_s": 7200.0,
            "backoff_max_consecutive_failures": 5,
        },
    ),
    (
        "CRON_SERVICE",
        fs.CRON_SERVICE,
        fs.CronServiceConfig,
        {
            "min_every_ms": 1000,
            "max_run_history": 20,
            "degraded_threshold": 5,
            "disabled_threshold": 10,
            "degrade_backoff_base_ms": 5000,
            "degrade_backoff_max_ms": 300000,
            "ws_session_id": "default",
        },
    ),
    (
        "SKILL_SCANNER",
        fs.SKILL_SCANNER,
        fs.SkillScannerConfig,
        {
            "cli_timeout": 120,
            "cli_timeout_env_var": "SKILL_SCANNER_TIMEOUT",
            "cache_version": 1,
            "exit_ok": 0,
            "exit_do_not_install": 1,
            "exit_error": 2,
            "fail_closed_on_do_not_install": True,
        },
    ),
    (
        "MES_MEMORY",
        fs.MES_MEMORY,
        fs.MesMemoryConfig,
        {
            "busy_timeout_s": 10.0,
            "connect_attempts": 5,
            "retry_delay_s": 0.2,
            "max_query_tokens": 64,
            "max_token_chars": 64,
            "max_wildcard_terms": 4,
        },
    ),
    (
        "CURATOR_DEFAULTS",
        fs.CURATOR_DEFAULTS,
        fs.CuratorDefaultsConfig,
        {
            "default_interval_hours": 120,
            "default_min_idle_hours": 2,
            "default_stale_after_days": 30,
            "default_archive_after_days": 90,
            "default_consolidate": False,
            "interval_override_min_days": 1,
            "interval_override_max_days": 5,
            "http_interval_min_days": 1,
            "http_interval_max_days": 5,
        },
    ),
    (
        "MESSAGE_PIPELINE",
        fs.MESSAGE_PIPELINE,
        fs.MessagePipelineConfig,
        {
            "slice_last_turn_token_max": 6000,
            "tool_output_dedup_default_protected_tools": frozenset(),
        },
    ),
    (
        "PERIODIC_BACKOFF",
        fs.PERIODIC_BACKOFF,
        fs.PeriodicBackoffConfig,
        {"factor": 2.0, "max_interval_s": 7200.0, "max_consecutive_failures": 5},
    ),
    (
        "CRASH_LOOP",
        fs.CRASH_LOOP,
        fs.CrashLoopConfig,
        {"window_s": 300, "trip_threshold": 3, "retention_s": 3600, "reason_max_len": 200},
    ),
    (
        "SKILLS_TOOLING",
        fs.SKILLS_TOOLING,
        fs.SkillsToolingConfig,
        {
            "speech_daemon_host": "127.0.0.1",
            "speech_daemon_port": 9011,
            "speech_ready_wait_seconds": 8.0,
            "speech_liveness_timeout_seconds": 1.0,
            "speech_http_timeout_seconds": 60.0,
            "speech_server_host": "127.0.0.1",
            "speech_server_port": 9011,
            "video_min_duration_sec": 0.0,
            "video_max_duration_sec": 60.0,
            "skill_creator_max_skill_name_length": 64,
            "wiki_subdir": "wiki",
            "code_wiki_export_max_symbols": 5000,
            "code_wiki_export_max_modules": 12,
            "code_wiki_export_max_diagram_nodes": 50,
            "code_wiki_export_max_class_edges": 40,
            "wiki_lint_low_confidence_ratio": 0.7,
        },
    ),
    (
        "CHANNELS",
        fs.CHANNELS,
        fs.ChannelsConfig,
        {"dep_install_timeout_seconds": 120},
    ),
    (
        "LANE_SYSTEM",
        fs.LANE_SYSTEM,
        fs.LaneSystemConfig,
        {
            "subagent_max_concurrent": 8,
            "background_review_max_concurrent": 4,
            "nested_max_concurrent": 1,
            "lane_wait_warn_ms": 5000,
            "lane_drain_timeout_seconds": 30.0,
        },
    ),
    (
        "GIT_GRAPH",
        fs.GIT_GRAPH,
        fs.GitGraphConfig,
        {"page_size": 40, "max_page_size": 200, "timeout_s": 10.0},
    ),
    (
        "BROWSER_AGENT",
        fs.BROWSER_AGENT,
        fs.BrowserAgentConfig,
        {"max_pages": 8, "screencast_quality": 70, "screenshot_max_bytes": 12 * 1024 * 1024},
    ),
]


def test_model_download_families() -> None:
    """Every Model Config local entry has a download family, and each file names a model_weight target."""
    assert set(fs.MODEL_DOWNLOADS["models"]) == {
        "AUXILIARY_LLM",
        "ITTT",
        "VTTT",
        "RERANKER",
        "EMBEDDING",
    }
    for family, spec in fs.MODEL_DOWNLOADS["models"].items():
        assert spec["files"], family
        for file in spec["files"]:
            assert file["target_dir"].endswith("model_weight"), (family, file["filename"])


def test_all_features_present() -> None:
    # 19 data-driven cases plus GATEWAY, which is env-sourced and covered by
    # the dedicated builder tests below. Pin the count so a new feature object
    # cannot land without a case here (and without the docs claim moving).
    # (GIT_GRAPH joined the cases with the read-only git-graph panel;
    # BROWSER_AGENT with the agent-controllable browser.)
    assert len(CASES) + 1 == 21


@pytest.mark.parametrize(("name", "instance", "typed_dict", "_specimen"), CASES)
def test_keys_match_annotations(
    name: str, instance: dict[str, object], typed_dict: object, _specimen: dict
) -> None:
    assert set(instance) == set(typed_dict.__annotations__), name


@pytest.mark.parametrize(("name", "instance", "typed_dict", "specimen"), CASES)
def test_spot_defaults(name: str, instance: dict, typed_dict: object, specimen: dict) -> None:
    expected_checks = min(3, len(typed_dict.__annotations__))
    assert len(specimen) >= expected_checks, f"{name} needs more spot-checks"
    for key, expected in specimen.items():
        assert instance[key] == expected, f"{name}.{key}"


class TestGatewayBuilder:
    """``GATEWAY`` is env-sourced; verify both injection and defaults."""

    def test_injected_env_values(self) -> None:
        built = _build_gateway({"API_HOST": "0.0.0.0", "API_PORT": "9999"})
        assert (built["api_host"], built["api_port"]) == ("0.0.0.0", 9999)

    def test_empty_env_uses_loopback_defaults(self) -> None:
        built = _build_gateway({})
        assert (built["api_host"], built["api_port"]) == ("127.0.0.1", 8080)

    def test_default_origins_are_tauri_only(self) -> None:
        built = _build_gateway({})

        assert "tauri://localhost" in built["allowed_origins"]
        # Dev-server origins are opt-in (audit M4): a packaged backend must not
        # let a local page on :3000 fetch /auth/token.
        assert not any(":3000" in origin for origin in built["allowed_origins"])

    def test_dev_origins_are_an_explicit_override(self) -> None:
        built = _build_gateway(
            {"SHERRY_ALLOWED_ORIGINS": "tauri://localhost,http://localhost:3000"}
        )

        assert built["allowed_origins"] == ["tauri://localhost", "http://localhost:3000"]

    def test_auth_env_injection(self) -> None:
        built = build_auth(
            {
                "SHERRY_AUTH_ENABLED": "true",
                "SHERRY_AUTH_REQUIRE_NON_LOOPBACK": "0",
                "SHERRY_AUTH_SESSION_TTL": "3600",
                "SHERRY_AUTH_SECRET": "s3cret",
                "SHERRY_AUTH_COOKIE_SECURE": "yes",
            }
        )
        assert built["enabled"] is True
        assert built["require_auth_non_loopback"] is False
        assert built["session_ttl_seconds"] == 3600
        assert built["jwt_secret"] == "s3cret"
        assert built["cookie_secure"] is True
        # The hashing parameters are not env-tunable on purpose.
        assert built["scrypt_n"] == 16384

    def test_auth_defaults_off_without_env(self) -> None:
        built = build_auth({})
        assert built["enabled"] is False
        assert built["jwt_secret"] == ""
        assert built["jwt_algorithm"] == "HS256"

    def test_auth_ignores_a_malformed_ttl(self) -> None:
        built = build_auth({"SHERRY_AUTH_SESSION_TTL": "not-a-number"})
        assert built["session_ttl_seconds"] == 43200

    def test_gateway_keys_match_annotations(self) -> None:
        assert set(fs.GATEWAY) == set(fs.GatewayConfig.__annotations__)


class TestBrowserAgentBuilder:
    """``BROWSER_AGENT`` is env-sourced; verify injection, defaults and the
    DISPLAY-dependent headless default (built from the passed mapping, never
    from an import-time snapshot)."""

    def test_feature_is_off_by_default(self) -> None:
        built = _build_browser_agent({})
        assert built["enabled"] == 0
        assert built["allow_evaluate"] == 0

    def test_env_injection(self) -> None:
        built = _build_browser_agent(
            {
                "SHERRY_BROWSER_AGENT_ENABLED": "true",
                "SHERRY_BROWSER_ALLOW_EVALUATE": "1",
                "SHERRY_BROWSER_EXECUTABLE": "/opt/chrome",
            }
        )
        assert built["enabled"] == 1
        assert built["allow_evaluate"] == 1
        assert built["executable"] == "/opt/chrome"

    def test_headless_default_follows_the_display(self) -> None:
        assert _build_browser_agent({})["headless"] == 1
        assert _build_browser_agent({"DISPLAY": ":99"})["headless"] == 0
        assert (
            _build_browser_agent({"DISPLAY": ":99", "SHERRY_BROWSER_HEADLESS": "1"})["headless"]
            == 1
        )

    def test_browser_keys_match_annotations(self) -> None:
        assert set(fs.BROWSER_AGENT) == set(fs.BrowserAgentConfig.__annotations__)

    def test_debug_capture_defaults_on_and_is_env_switchable(self) -> None:
        assert _build_browser_agent({})["debug_capture"] == 1
        assert _build_browser_agent({})["debug_buffer_max"] == 200
        assert _build_browser_agent({"SHERRY_BROWSER_DEBUG_CAPTURE": "0"})["debug_capture"] == 0


class TestCollectionFieldTypes:
    """Map / frozenset / tuple / list fields keep their declared container type."""

    def test_maps_are_dicts(self) -> None:
        assert isinstance(fs.SERVER_HTTP["audio_content_type_to_ext"], dict)
        assert isinstance(fs.SERVER_HTTP["image_content_type_to_ext"], dict)
        assert isinstance(fs.SERVER_HTTP["video_content_type_to_ext"], dict)
        assert isinstance(fs.SERVER_HTTP["skills_disk_to_category"], dict)

    def test_map_spot_members(self) -> None:
        assert fs.SERVER_HTTP["audio_content_type_to_ext"]["audio/mpeg"] == ".mp3"
        assert fs.SERVER_HTTP["image_content_type_to_ext"]["image/jpeg"] == ".jpg"
        assert fs.SERVER_HTTP["video_content_type_to_ext"]["video/mp4"] == ".mp4"
        assert fs.SERVER_HTTP["skills_disk_to_category"]["plugins"] == "third_party"

    def test_frozensets_are_frozensets(self) -> None:
        assert isinstance(fs.SERVER_HTTP["knowledge_graph_allowed_ext"], frozenset)
        assert isinstance(fs.SERVER_HTTP["skills_skip_dirs"], frozenset)
        assert isinstance(fs.SERVER_HTTP["skills_skip_suffixes"], frozenset)
        assert isinstance(fs.SERVER_HTTP["env_split_out_keys"], frozenset)
        assert isinstance(
            fs.MESSAGE_PIPELINE["tool_output_dedup_default_protected_tools"], frozenset
        )

    def test_frozenset_members(self) -> None:
        assert fs.SERVER_HTTP["knowledge_graph_allowed_ext"] == frozenset(
            {".pdf", ".docx", ".txt", ".md"}
        )
        assert fs.SERVER_HTTP["skills_skip_dirs"] == frozenset(
            {"__pycache__", ".git", ".venv", "node_modules"}
        )
        assert fs.SERVER_HTTP["skills_skip_suffixes"] == frozenset({".pyc", ".pyo"})
        # The .env-side split-out set holds only the sherry.jsonc keys now: the
        # model and network keys are derived from their own registries.
        assert fs.SERVER_HTTP["env_split_out_keys"] == frozenset(
            {"TOOL_CALL_TIMEOUT_MINUTES", "LOG_LEVEL", "WORKSPACE_TEMPLATE_LANG"}
        )
        assert fs.MESSAGE_PIPELINE["tool_output_dedup_default_protected_tools"] == frozenset()

    def test_tuples_are_tuples(self) -> None:
        assert isinstance(fs.SERVER_HTTP["subagent_public_fields"], tuple)
        assert isinstance(fs.SERVER_HTTP["env_group_prefixes"], tuple)
        assert isinstance(fs.WS_STREAM["stream_diag_headers"], tuple)
        assert isinstance(fs.HEARTBEAT_SERVICE["main_llm_env_vars"], tuple)


class TestPackageAggregator:
    """The package must re-export both registry halves from one place."""

    def test_reexports_both_halves(self) -> None:
        import config.features as features

        for name in (
            "SUMMARIZATION",
            "MODEL_BACKEND",
            "GATEWAY",
            "CRON_SERVICE",
            "CHANNELS",
            "LANE_SYSTEM",
            "validate_lane_config",
        ):
            assert hasattr(features, name), name


class TestLaneConfig:
    """The shipped lane limits must satisfy their own invariant on every CPU count."""

    @pytest.mark.parametrize("cpu_count", [1, 4, 8, 12, 16, 64, 256])
    def test_resolved_main_concurrency_is_always_invariant_safe(
        self, monkeypatch: pytest.MonkeyPatch, cpu_count: int
    ) -> None:
        from config.features.infra_side import lane_system

        monkeypatch.setattr(lane_system.os, "cpu_count", lambda: cpu_count)

        resolved = lane_system._resolve_main_concurrency()
        floor = (
            lane_system.LANE_SYSTEM["subagent_max_concurrent"]
            + lane_system.LANE_SYSTEM["background_review_max_concurrent"]
        )

        assert floor <= resolved <= 16

    def test_shipped_default_passes_validation(self) -> None:
        from config.features.infra_side import lane_system

        lane_system.validate_lane_config()

    def test_starved_main_lane_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from config.features.infra_side import lane_system

        monkeypatch.setattr(
            lane_system,
            "LANE_SYSTEM",
            {**lane_system.LANE_SYSTEM, "main_max_concurrent": 1},
        )

        with pytest.raises(ValueError, match="MAIN lane"):
            lane_system.validate_lane_config()

    @pytest.mark.parametrize(
        "key",
        ["subagent_max_concurrent", "background_review_max_concurrent", "nested_max_concurrent"],
    )
    def test_non_positive_lane_limits_are_rejected(
        self, monkeypatch: pytest.MonkeyPatch, key: str
    ) -> None:
        from config.features.infra_side import lane_system

        monkeypatch.setattr(lane_system, "LANE_SYSTEM", {**lane_system.LANE_SYSTEM, key: 0})

        with pytest.raises(ValueError, match=key):
            lane_system.validate_lane_config()


class TestWebSearchBuilder:
    """``WEB_SEARCH_CONFIG`` is env-sourced; verify defaults and injection.

    The instance URL and the backend default come from the ``.env`` the Model Network
    panel writes, so the contract test builds it from an injected mapping instead
    of asserting the process environment's snapshot (which differs between a
    developer's machine and CI).
    """

    def test_defaults_without_env(self) -> None:
        built = build_web_search_config({})

        assert built["default_backend"] == "tavily"
        assert built["searxng_url"] == ""
        assert built["searxng_proxy"] == ""
        assert built["searxng_engines"] == ""
        assert built["searxng_categories"] == ""
        assert built["searxng_verify_tls"] is True

    def test_injected_env_values(self) -> None:
        built = build_web_search_config(
            {
                "WEB_SEARCH_DEFAULT_BACKEND": "SearXNG",
                "SEARXNG_URL": "  http://localhost:8888  ",
                "SEARXNG_PROXY": "http://127.0.0.1:7890",
                "SEARXNG_ENGINES": "google,bing",
                "SEARXNG_CATEGORIES": "it",
                "SEARXNG_VERIFY_TLS": "false",
            }
        )

        assert built["default_backend"] == "searxng"
        assert built["searxng_url"] == "http://localhost:8888"
        assert built["searxng_proxy"] == "http://127.0.0.1:7890"
        assert built["searxng_engines"] == "google,bing"
        assert built["searxng_categories"] == "it"
        assert built["searxng_verify_tls"] is False

    def test_an_unknown_backend_name_degrades_to_tavily(self) -> None:
        built = build_web_search_config({"WEB_SEARCH_DEFAULT_BACKEND": "google"})

        assert built["default_backend"] == "tavily"


class TestLocalDaemonsBuilder:
    """``LOCAL_DAEMONS`` is env-sourced; verify defaults and overrides.

    Excluded from ``CASES`` for the same reason as ``GATEWAY`` / ``WEB_SEARCH``:
    a developer's environment may legitimately override a port or budget, so the
    contract is pinned through the injected-env builder instead of the process
    snapshot.
    """

    def test_defaults_without_env(self) -> None:
        built = fs.build_local_daemons({})

        assert built["host"] == "127.0.0.1"
        assert built["embed_port"] == 9012
        assert built["reranker_port"] == 9013
        assert built["auxiliary_port"] == 9014
        assert built["vision_port"] == 9015
        assert built["embed_idle_timeout_s"] == 600.0
        assert built["auxiliary_n_ctx"] == 40960
        assert built["embed_daemon_enabled"] is True
        assert built["auxiliary_daemon_enabled"] is True
        assert built["vision_daemon_enabled"] is True
        assert built["max_batch_inputs"] == 256

    def test_the_daemon_host_is_env_overridable(self) -> None:
        """A multi-tenant host binds one shared daemon outside loopback."""
        assert fs.build_local_daemons({"LOCAL_DAEMON_HOST": "0.0.0.0"})["host"] == "0.0.0.0"
        assert fs.build_local_daemons({"LOCAL_DAEMON_HOST": "  "})["host"] == "127.0.0.1"

    def test_env_overrides(self) -> None:
        built = fs.build_local_daemons(
            {
                "EMBEDDING_DAEMON_PORT": "19012",
                "AUXILIARY_LLM_N_CTX": "8192",
                "EMBEDDING_DAEMON_IDLE_TIMEOUT_S": "60",
                "AUXILIARY_LLM_DAEMON_ENABLED": "false",
                "VISION_LLM_DAEMON_PORT": "19015",
            }
        )

        assert built["embed_port"] == 19012
        assert built["auxiliary_n_ctx"] == 8192
        assert built["embed_idle_timeout_s"] == 60.0
        assert built["auxiliary_daemon_enabled"] is False
        assert built["vision_port"] == 19015

    def test_invalid_values_fall_back_to_defaults(self) -> None:
        built = fs.build_local_daemons(
            {
                "EMBEDDING_DAEMON_PORT": "not-a-port",
                "AUXILIARY_LLM_N_CTX": "1024",
                "EMBEDDING_DAEMON_IDLE_TIMEOUT_S": "1",
            }
        )

        assert built["embed_port"] == 9012
        assert built["auxiliary_n_ctx"] == 40960  # below the 2048 floor
        assert built["embed_idle_timeout_s"] == 600.0  # below the 5 s floor

    def test_instance_carries_every_declared_key(self) -> None:
        assert set(fs.LOCAL_DAEMONS) == set(fs.LocalDaemonsConfig.__annotations__)


class TestWasmPluginsBuilder:
    """WASM plugin guardrails are env-sourced and clamped to hard ceilings."""

    def test_defaults(self) -> None:
        built = fs.build_wasm_plugins({})
        assert built["enabled"] is True
        assert built["default_timeout_ms"] == 10_000
        assert built["memory_limit_mb"] == 64
        assert built["fuel_per_ms"] == 1_000
        assert built["max_module_bytes"] == 64 * 1024 * 1024

    def test_env_overrides(self) -> None:
        built = fs.build_wasm_plugins(
            {
                "WASM_PLUGINS_ENABLED": "false",
                "WASM_PLUGIN_TIMEOUT_MS": "5000",
                "WASM_PLUGIN_MEMORY_MB": "128",
                "WASM_PLUGIN_FUEL_PER_MS": "2000",
            }
        )
        assert built["enabled"] is False
        assert built["default_timeout_ms"] == 5000
        assert built["memory_limit_mb"] == 128
        assert built["fuel_per_ms"] == 2000

    def test_limits_are_clamped_to_ceiling(self) -> None:
        built = fs.build_wasm_plugins(
            {
                "WASM_PLUGIN_TIMEOUT_MS": "9999999",
                "WASM_PLUGIN_MEMORY_MB": "9999",
            }
        )
        assert built["default_timeout_ms"] == built["max_timeout_ms"]
        assert built["memory_limit_mb"] == built["max_memory_mb"]

    def test_invalid_values_fall_back(self) -> None:
        built = fs.build_wasm_plugins(
            {"WASM_PLUGIN_TIMEOUT_MS": "bad", "WASM_PLUGIN_MEMORY_MB": "0"}
        )
        assert built["default_timeout_ms"] == 10_000
        assert built["memory_limit_mb"] == 1  # minimum floor

    def test_instance_carries_every_declared_key(self) -> None:
        assert set(fs.WASM_PLUGINS) == set(fs.WasmPluginsConfig.__annotations__)
