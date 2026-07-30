#!/usr/bin/env bash
# Start domo-qa. Default serves the built UI from the API on one port.
#   ./run.sh          production-ish: build the UI, serve everything on :8787
#   ./run.sh dev      two processes with hot reload: API :8787, UI :5173
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -d .venv ]]; then
  echo "→ Creating the Python environment…"
  uv venv --python 3.11
  uv pip install -e . pytest
fi

if [[ ! -d web/node_modules ]]; then
  echo "→ Installing UI dependencies…"
  (cd web && npm install)
fi

if [[ "${1:-}" == "dev" ]]; then
  echo "→ API  http://127.0.0.1:8787"
  echo "→ UI   http://localhost:5173  (open this one)"
  .venv/bin/python -m api.cli --reload --no-open &
  API_PID=$!
  trap 'kill $API_PID 2>/dev/null || true' EXIT
  (cd web && npm run dev)
else
  echo "→ Building the UI…"
  (cd web && npm run build)
  exec .venv/bin/python -m api.cli "$@"
fi
