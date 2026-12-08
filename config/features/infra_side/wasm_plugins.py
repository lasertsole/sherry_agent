"""WASM plugin host defaults (in-process, capability-gated function execution).

Env-sourced like ``local_daemons`` so tests can inject a Mapping instead of
depending on the process environment. Every limit is a hard ceiling: a plugin
manifest may only LOWER a limit, never raise it (the host clamps at invoke).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TypedDict


class WasmPluginsConfig(TypedDict):
    """Global guardrails for the in-process WASM plugin host."""

    enabled: bool
    default_timeout_ms: int
    max_timeout_ms: int
    memory_limit_mb: int
    max_memory_mb: int
    fuel_per_ms: int
    max_fuel: int
    max_module_bytes: int
    max_result_bytes: int


def _int_env(env: Mapping[str, str], key: str, default: int, *, minimum: int = 1) -> int:
    raw = str(env.get(key, "")).strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, value)


def _bool_env(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = str(env.get(key, "")).strip().lower()
    if not raw:
        return default
    return raw not in ("false", "0", "no", "off")


def build_wasm_plugins(env: Mapping[str, str] | None = None) -> WasmPluginsConfig:
    """Build the config from an injectable env mapping (fail-safe defaults)."""
    source: Mapping[str, str] = os.environ if env is None else env
    timeout = _int_env(source, "WASM_PLUGIN_TIMEOUT_MS", 10_000)
    max_timeout = _int_env(source, "WASM_PLUGIN_MAX_TIMEOUT_MS", 60_000)
    timeout = min(timeout, max_timeout)
    memory = _int_env(source, "WASM_PLUGIN_MEMORY_MB", 64)
    max_memory = _int_env(source, "WASM_PLUGIN_MAX_MEMORY_MB", 256)
    memory = min(memory, max_memory)
    fuel = _int_env(source, "WASM_PLUGIN_FUEL_PER_MS", 1_000)
    max_fuel = _int_env(source, "WASM_PLUGIN_MAX_FUEL", 120_000_000)
    return {
        "enabled": _bool_env(source, "WASM_PLUGINS_ENABLED", True),
        "default_timeout_ms": timeout,
        "max_timeout_ms": max_timeout,
        "memory_limit_mb": memory,
        "max_memory_mb": max_memory,
        "fuel_per_ms": fuel,
        "max_fuel": max_fuel,
        "max_module_bytes": _int_env(source, "WASM_PLUGIN_MAX_MODULE_BYTES", 64 * 1024 * 1024),
        "max_result_bytes": _int_env(source, "WASM_PLUGIN_MAX_RESULT_BYTES", 4 * 1024 * 1024),
    }


WASM_PLUGINS: WasmPluginsConfig = build_wasm_plugins()
