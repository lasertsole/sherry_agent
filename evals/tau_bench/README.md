# TAU-bench

The tool-use agent benchmark: a simulated business API (airline / retail), a
user simulator (another model), and the package's own reward over the final
state + expected actions. The adapter wraps the environment's API tools as
real Sherry tools and drives the official multi-turn loop
(`env.reset` → agent turns → `env.step(Action)` → user simulator →
`env.calculate_reward`) in `evals/tau_bench/api_wrapper.py`.

## Prerequisites

1. `pip install tau-bench` (plus its `litellm` dependency) into this venv.
   A host without the package SKIPS (exit 3) before any model call.
2. `MAIN_LLM_API_KEY` — also used by the eval-only user simulator by default.
   Override with `TAU_USER_PROVIDER` / `TAU_USER_MODEL` / `TAU_USER_API_KEY` /
   `TAU_USER_API_BASE` (e.g. `main` model provider defaults to
   `MAIN_LLM_PROVIDER` + `MAIN_LLM_NAME`). The simulator lives entirely under
   `evals/` and does not change product configuration.
3. `TAU_MAX_TURNS` (default 10) bounds agent/user turns per task; `--timeout`
   bounds each task's episode.

## Run

```bash
uv run python evals/evals.py tau_bench --dry-run
uv run python evals/evals.py tau_bench --scene retail --all --batch 0-49
uv run python evals/evals.py tau_bench --scene airline --all
```

A local tasks JSON may override the package's list
(`TAU_BENCH_DATA_DIR/tasks.json`; records carry `scene` / `instructions` /
`expected_actions` / `outputs` — the README of the dataset documents the
schema; unknown shapes refuse loudly).

## Grading fidelity

The official Tau-bench environment reward is used for every real episode:

- tools execute through `env.step(Action(name, kwargs))`, so `env.actions` and
  the simulated database stay on the official path;
- final assistant messages are sent as `respond` actions to the package user
  simulator; the loop stops on `env_resp.done`, `###STOP###`, timeout, or turn
  budget;
- `env.calculate_reward()` produces `reward` / `info` (`r_actions`, outputs)
  and the result's `resolved` is `reward >= 1 - 1e-6`.

The legacy generic checker remains only as a fallback for old/fake envs that
lack `reset/step/calculate_reward`, and reports `grading =
"generic_checker_fallback"` so it cannot be confused with the official score.

Each task report also carries `runtime_trace`, `diagnostics`, `error_trace`,
`tokens` (agent + eval user-simulator cost, `cost_basis=list_price_estimate`)
and top-level `diagnostics` / `cost_summary` summaries using the shared
DeepSWE trace tooling (`evals.shared.runtime_trace` +
`evals.deepswe.diagnostics`).
