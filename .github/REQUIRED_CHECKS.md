# Required checks

Branch protection for `main` should require one status check: **`CI required`**
(the `required` job at the end of `.github/workflows/ci.yml`).

`CI required` runs with `if: always()` and validates the dependency results
against the expected jobs for the current event and path filters:

- always: `changes`, `version`, `lint`, `hygiene`
- code changes or manual dispatch: `test`, `security-scan`, `frontend-test`,
  `client-windows`
- code or docs changes, or manual dispatch: `docs-gate`
- Rust changes or manual dispatch: `rust-checks`

A failed, cancelled, or unexpected skipped dependency turns `CI required` red.
Separate workflows (`FSM coverage ratchet`, `Recovery coverage ratchet`,
`Blob size`) are not yet aggregated through a cross-workflow gate; that
migration is tracked in the remaining TODO plan.
