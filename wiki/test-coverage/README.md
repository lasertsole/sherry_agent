# Five-dimension test coverage

Line coverage answers only "was this line executed?". The five-dimension ratchets add semantic coverage that is checked on every PR (assertion) and nightly (the remaining four).

| Dimension | Gate | Baseline | Workflow |
|---|---|---|---|
| Assertion | `scripts/checks/check_assertion_coverage.py` | `assertion_coverage_baseline.json` | `ci.yml` |
| Mutation (experimental, not a gate) | `scripts/checks/check_mutation_coverage.py` | `mutation_coverage_baseline.json` (uninitialized) | `mutation-coverage.yml` |
| Scenario | `scripts/checks/check_scenario_coverage.py` | `scenario_coverage_baseline.json` | `scenario-coverage.yml` |
| Boundary | `scripts/checks/check_boundary_coverage.py` | `boundary_coverage_baseline.json` | `boundary-coverage.yml` |
| Combination | `scripts/checks/check_combination_coverage.py` | `combination_coverage_baseline.json` | `combination-coverage.yml` |

## Ratchet rules

`scripts/checks/ratchet_common.py` is the shared shard loader, merger and comparator. All gates follow the same contract:

- a covered cell may not disappear or drop below its baseline value;
- metadata such as `category`, `layer`, `expected` or `kind` may not drift;
- a cell not present in the registry is rejected instead of silently counted;
- `--update` rewrites a baseline and is allowed only in a reviewed commit that deliberately adds coverage.

The boundary gate also requires all seven exception categories (`null`, `oversize`, `concurrency`, `timeout`, `third_party`, `corruption`, `injection`). The combination gate requires all 28 two-way configuration pairs plus the tenant, data-version and db-state cells. The scenario gate treats the registry as the single source of truth and keeps packaged/LLM runners optional unless explicitly requested.

## Recorders and markers

Backend pytest records marker-driven cells through `tests/conftest.py` and `tests/support/marker_coverage.py`: `scenario`, `boundary`, `combination` and `property` (hypothesis invariants feed the boundary shard). Frontend Vitest writes its own scenario shards through `client/app/composables/__tests__/scenario-setup.ts`.

## Commands

```bash
uv run --no-sync python scripts/checks/check_assertion_coverage.py
uv run --no-sync pytest -q -m scenario tests/agent/middlewares/humanInTheLoop/test_user_flows.py tests/skills/builtin/core/test_edge_cases.py
cd client && pnpm run test:scenario
uv run --no-sync python scripts/checks/check_scenario_coverage.py
uv run --no-sync pytest -q -m "boundary or property"
uv run --no-sync python scripts/checks/check_boundary_coverage.py
uv run --no-sync pytest -q -m combination
uv run --no-sync python scripts/checks/check_combination_coverage.py
```

## Mutation diagnostic (experimental, not a gate)

`mutmut` 3.10 copies only the mutated sources into its sandbox. This repository's taskflow modules import sibling packages that are not copied, so the run can fail for reasons unrelated to the mutants. `mutation-coverage.yml` is therefore a best-effort diagnostic only: it emits a notice and enforces no ratchet, and the all-zero baseline is rejected by `check_mutation_coverage.py` so zero mutants can never be locked in. The assertion gate in `ci.yml` remains the enforced dimension-1 check until a compatible mutation runner is available.
