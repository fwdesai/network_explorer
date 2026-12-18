#!/usr/bin/env bash
# Bootstrap (first run) and start Network Explorer: one local server for the API and the UI.
#   ./scripts/start.sh
# Optional: NETWORK_EXPLORER_PORT=8766, NETWORK_EXPLORER_MODE=fixture, NETWORK_EXPLORER_NO_BROWSER=1
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

MODE="${NETWORK_EXPLORER_MODE:-live}"
if ! is_macos; then
  if [ "$MODE" = "fixture" ]; then
    warn "Not macOS: running with demo data only (NETWORK_EXPLORER_MODE=fixture)."
  else
    fail "Network Explorer reads live network state on macOS only. On other systems, try demo data: NETWORK_EXPLORER_MODE=fixture $0"
  fi
fi

PYTHON="$(find_python)" || { python_help; fail "No Python ${MIN_PYTHON}+ interpreter found."; }
require_node

ensure_venv "$PYTHON"
ensure_node_modules
ensure_frontend_build

PORT="$(backend_port)"
URL="http://127.0.0.1:${PORT}/"
if port_in_use "$PORT"; then
  fail "Port ${PORT} is already in use. If Network Explorer is already running, open ${URL} - otherwise choose another port: NETWORK_EXPLORER_PORT=$((PORT + 1)) $0"
fi

info "Starting Network Explorer on ${URL} (mode: ${MODE}). Press Ctrl+C to stop."
if [ "${NETWORK_EXPLORER_NO_BROWSER:-0}" != "1" ] && is_macos && [ -t 1 ]; then
  # Open the browser once the server answers. Best effort: failure never stops the launch.
  SERVER_PID=$$
  (
    for _ in $(seq 1 60); do
      kill -0 "$SERVER_PID" 2>/dev/null || exit 0
      if curl -fsS -o /dev/null "${URL}api/health" 2>/dev/null; then
        /usr/bin/open "$URL" >/dev/null 2>&1 || true
        exit 0
      fi
      sleep 0.5
    done
  ) &
fi

cd "$BACKEND_DIR"
# exec replaces this shell, so Ctrl+C goes straight to the server and nothing is left behind.
exec "$VENV_PY" -m app
