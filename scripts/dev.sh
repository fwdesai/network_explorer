#!/usr/bin/env bash
# Development mode: FastAPI with auto-reload (port 8765) + Vite dev server with hot reload
# (http://127.0.0.1:5173, proxying /api and the WebSocket to the backend).
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

MODE="${NETWORK_EXPLORER_MODE:-live}"
if ! is_macos && [ "$MODE" != "fixture" ]; then
  fail "Live collection requires macOS. Use: NETWORK_EXPLORER_MODE=fixture $0"
fi

PYTHON="$(find_python)" || { python_help; fail "No Python ${MIN_PYTHON}+ interpreter found."; }
require_node
ensure_venv "$PYTHON" "$BACKEND_DIR/requirements-dev.txt"
ensure_node_modules

PORT="$(backend_port)"
port_in_use "$PORT" && fail "Port ${PORT} is already in use (backend). Set NETWORK_EXPLORER_PORT to another port."
port_in_use 5173 && fail "Port 5173 is already in use (Vite dev server)."

# Each child gets its own process group so cleanup can stop everything it spawned.
set -m
BACKEND_PID=""
FRONTEND_PID=""
cleanup() {
  trap - INT TERM EXIT
  for pid in "$FRONTEND_PID" "$BACKEND_PID"; do
    [ -n "$pid" ] && kill -TERM -- "-$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
  exit 0
}
trap cleanup INT TERM EXIT

info "Backend (auto-reload) on http://127.0.0.1:${PORT}"
(cd "$BACKEND_DIR" && NETWORK_EXPLORER_RELOAD=1 exec "$VENV_PY" -m app) &
BACKEND_PID=$!

info "Vite dev server on http://127.0.0.1:5173  ← open this"
(cd "$FRONTEND_DIR" && exec ./node_modules/.bin/vite --clearScreen false) &
FRONTEND_PID=$!

# Stop both as soon as either exits (or on Ctrl+C).
while kill -0 "$BACKEND_PID" 2>/dev/null && kill -0 "$FRONTEND_PID" 2>/dev/null; do
  sleep 1
done
