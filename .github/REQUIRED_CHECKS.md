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
The eight dimension coverage ratchets live as independent jobs in
`coverage-ratchets.yml`, and the changed-blob-size check runs inside `ci.yml`'s
`hygiene` job; none of them is a required branch-protection status check.
