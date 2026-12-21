# Contributing Guide

This project uses automated gates (pre-commit, pre-push, CI) to keep the
codebase consistent. Read this before opening a pull request.

## Development environment

```bash
uv sync                     # Python environment (uv-managed)
cd client && pnpm install   # frontend dependencies
uv run pre-commit install   # install pre-commit / commit-msg / pre-push hooks
```

For a single command that does all of the above and verifies the result, run
`bash scripts/setup-dev.sh`.

Start the services:

```bash
uv run python -m server     # backend (127.0.0.1:8080)
cd client && pnpm dev       # frontend dev server
```

## Code standards

- Python: `ruff` lint + `ruff format`, applied by the pre-commit hook.
- Frontend: `eslint` + `prettier`, applied by the pre-commit hook.
- Types: `basedpyright`, enforced by the pre-push hook.
- Module boundaries: import-linter contracts in `pyproject.toml`, enforced by CI.
- Docs: four-language README parity, link and language gates, enforced by CI.

Useful manual checks:

```bash
uv run --no-sync lint-imports
uv run --no-sync basedpyright agent/
uv run --with ruff ruff check . && uv run --with ruff ruff format --check .
uv run --no-sync python scripts/check_doc_links.py
uv run --no-sync python scripts/check_doc_language.py
uv run --no-sync python scripts/check_docs_parity.py
```

## Pull request workflow

1. Branch from `main`: `git checkout -b feat/xxx`.
2. Follow Angular commitlint for commit messages, e.g. `feat(agent): add xxx`.
3. Pre-commit and pre-push hooks run automatically on commit and push.
4. A PR must pass CI and receive at least one review before merging.
5. After merge, CI runs the full test suite, doc gates and security scan.

## Adding a tool

1. Register the builder in `agent/tools/__init__.py::_MAIN_TOOLS_BUILDERS`.
2. Declare `metadata` on the tool; `scope` and `concurrent_safe` are required.
3. Read `agent/tools/pub_base/tool_metadata.py` for the full metadata contract.

## Adding a middleware

1. Add one row to the correct functional group in
   `agent/middlewares/specs.py` (`TURN_SETUP_SPECS`, `TOOL_EXECUTION_SPECS`,
   `CONTEXT_INTENT_SPECS`, `SAFETY_SPECS`, `PERSISTENCE_SPECS` or
   `SUBAGENT_ADVISORY_SPECS`).
2. Never register a middleware outside the spec table — registration order is
   derived from the table, and each binding's `position` is load-bearing.
3. Read `agent/middlewares/README.md` for the middleware-chain contract.

## Changing architecture

1. Record the architectural decision in the change description before coding.
2. Update the matching subsystem document under `AGENTS/`.
3. If a module boundary changed, update the import-linter contracts in
   `pyproject.toml` at the same time.

## Branch protection (maintainer setup)

These are GitHub repository settings for the `main` branch and cannot be
expressed as files in this repository. A maintainer must configure them in
`Settings -> Branches -> Branch protection rules`:

| Rule | Setting | Reason |
|---|---|---|
| Require a pull request | Enabled (no direct push to `main`) | Force review |
| Required reviews | 0 while solo, 1+ once the team joins | Do not block solo work, enforce review for the team |
| Required status checks | `CI required` | Single fail-closed aggregator over lint, hygiene, tests, docs, security, frontend, Windows and Rust jobs; see `.github/REQUIRED_CHECKS.md` |
| Disallow force pushes | Enabled | Protect history |
| Automatically delete merged branches | Enabled | Keep the branch list clean |
