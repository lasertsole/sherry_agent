#!/bin/bash
# Fleet mode launcher: one Ingress (:8081) owning browser auth + the SPA,
# plus one loopback Sherry cell per tenant (:20100-20299) with its own
# SHERRY_HOME, workspace and SQLite stores.
#
# First boot seeds administrator 'admin' / 'Sherry@2026' and an 'admin' cell;
# change the password at first login. Add more cells/accounts with:
#   python -m fleet create --tenant team-a
#   python -m fleet user-add --username alice --password '...' --tenant team-a
#   python -m fleet user-tenant-add --username admin --tenant team-a
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

if [ -x "./.venv/bin/python" ]; then
    PY="./.venv/bin/python"
elif [ -x "./.venv/Scripts/python.exe" ]; then
    PY="./.venv/Scripts/python.exe"
else
    echo "Failed to find .venv interpreter (looked in bin/ and Scripts/), exiting" >&2
    exit 1
fi

mkdir -p src/data logs
SECRET_FILE="src/data/fleet_jwt_secret"
if [ ! -f "$SECRET_FILE" ]; then
    "$PY" -c "import secrets; open('$SECRET_FILE', 'w').write(secrets.token_urlsafe(48))"
fi

# A stable secret keeps browser sessions valid across Ingress restarts.
export SHERRY_INGRESS_JWT_SECRET="${SHERRY_INGRESS_JWT_SECRET:-$(cat "$SECRET_FILE")}"
# Lets a freshly created cell serve before its owner has configured a 200K model.
export SHERRY_DESKTOP="${SHERRY_DESKTOP:-1}"
export SHERRY_INGRESS_HOST="${SHERRY_INGRESS_HOST:-127.0.0.1}"
export SHERRY_INGRESS_PORT="${SHERRY_INGRESS_PORT:-8081}"
export PUBLIC_BASE_URL="${PUBLIC_BASE_URL:-http://localhost:${SHERRY_INGRESS_PORT}}"
export SHERRY_INGRESS_ALLOWED_ORIGINS="${SHERRY_INGRESS_ALLOWED_ORIGINS:-http://localhost:${SHERRY_INGRESS_PORT},http://127.0.0.1:${SHERRY_INGRESS_PORT}}"

# The shared SPA must talk to the Ingress on the same origin (HTTP + WebSocket).
if [ ! -f "client/.output/public/200.html" ]; then
    echo "Building SPA with VITE_API_BACK_URL=same-origin ..."
    (cd client && VITE_API_BACK_URL=same-origin pnpm generate)
fi

echo "Starting Fleet Ingress at ${PUBLIC_BASE_URL}"
exec "$PY" -m fleet serve
