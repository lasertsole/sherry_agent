# FSM matrix coverage

This repository now measures semantic finite-state-machine coverage in addition to line coverage. The matrix suites drive real guards, store CAS operations, event handlers, or composable actions and record what was exercised.

## Coverage dimensions

| Dimension | Meaning | Full target |
|---|---|---|
| State | Every state is observed at least once | `S` |
| Transition | Every `(from, to)` edge is attempted or accepted | `S x S` |
| Pair | Every `(s0, s1, s2)` sequence is driven | `S x S x S` |
| Event | Every `(state, event, next_state)` path is driven | `S x E x S` |

Rejected edges count as covered when the test asserts the real rejection, no-op, or downgrade behaviour. Result enums, display-only mirrors, and pseudo-states such as `BgStatus.UNKNOWN` use state smoke coverage instead of a full transition matrix.

## Test helpers

- Backend: `tests/support/fsm_matrix.py` with `MatrixRecorder`.
- Frontend: `client/app/composables/__tests__/helpers/fsm-coverage.ts`.
- Each test process writes a JSON shard into `temp/fsm-coverage/`; the split runner and Vitest both use isolated shard names.

## Ratchet gate

`scripts/checks/check_fsm_coverage.py` merges the shards and compares them with `scripts/checks/fsm_coverage_baseline.json`.

- A new FSM key not present in the baseline fails.
- A lower covered count in any dimension fails.
- A higher covered count passes.
- `--update` deliberately rewrites the baseline and belongs in a reviewed commit.

## Commands

```bash
uv run --no-sync pytest -q -m fsm tests/agent/tools tests/checks/test_check_fsm_coverage.py
uv run --no-sync pytest -q -m fsm tests/test_fsm_secondary_matrix.py
uv run --no-sync pytest -q -m fsm tests/server/queue/test_user_input_queue_matrix.py
cd client && pnpm run test:fsm
uv run --no-sync python scripts/checks/check_fsm_coverage.py
```

The dedicated GitHub Actions workflow `.github/workflows/fsm-coverage.yml` runs the same flow on pushes and pull requests to `main` and `dev`.
