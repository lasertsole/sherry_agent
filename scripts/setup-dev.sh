#!/usr/bin/env bash
# One-shot development environment setup for Sherry.
# Safe to re-run: every step is idempotent.
set -euo pipefail

cd "$(dirname "$0")/.."

echo "=== Sherry development environment setup ==="

# 1. Python dependencies (uv-managed virtualenv).
echo "[1/4] uv sync"
uv sync

# 2. Frontend dependencies.
echo "[2/4] pnpm install"
(cd client && pnpm install)

# 3. Git hooks (pre-commit, commit-msg and pre-push are all declared in
#    .pre-commit-config.yaml via default_install_hook_types).
#    Clear core.hooksPath first: an AI tracker / tool may point it at a
#    different directory, which silently bypasses .git/hooks/ entirely.
echo "[3/4] pre-commit install"
git config --unset core.hooksPath 2>/dev/null || true
uv run pre-commit install --install-hooks

# NOTE: the server entry point (server/__main__.py) has no --init-only flag,
# so there is no database initialization step here. Start it with
# `uv run python -m server` when you first run the app.

# 4. Verify the environment.
echo "[4/4] verification"
uv run --no-sync python -c \
  "from agent.tools import build_main_tools; print(f'{len(build_main_tools())} tools registered')"
uv run --no-sync lint-imports
(cd client && pnpm run typecheck)

echo "=== Development environment ready ==="
echo "Start backend:  uv run python -m server"
echo "Start frontend: cd client && pnpm dev"
