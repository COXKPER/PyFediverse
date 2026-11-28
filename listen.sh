#!/usr/bin/env bash
# Start PyFediverse. Usage: ./listen.sh [--reload]
# Env: HOST (default 0.0.0.0), PORT (default 8000)
set -euo pipefail

cd "$(dirname "$0")"

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"
PY=".venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "Creating virtualenv..."
  python3 -m venv .venv
  "$PY" -m pip install --quiet --upgrade pip
  "$PY" -m pip install --quiet -r requirements.txt
fi

# --reload is opt-in: it spawns a watcher process and slows cold starts.
RELOAD=()
if [ "${1:-}" = "--reload" ] || [ "${RELOAD:-0}" = "1" ]; then
  RELOAD=(--reload)
fi

echo "PyFediverse listening on http://${HOST}:${PORT}  (Ctrl+C to stop)"
exec "$PY" -m uvicorn app.main:app --host "$HOST" --port "$PORT" "${RELOAD[@]}"
