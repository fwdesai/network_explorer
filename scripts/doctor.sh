#!/usr/bin/env bash
# Read-only diagnostics: prerequisites, macOS commands, port and build state. Changes nothing.
set -uo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

problems=0
bad() { printf '  %s✗%s %s\n' "$RED" "$RESET" "$*"; problems=$((problems + 1)); }
note() { printf '  %s!%s %s\n' "$YELLOW" "$RESET" "$*"; }

echo "${BOLD}Network Explorer doctor${RESET} (read-only)"

echo "System"
if is_macos; then
  ok "macOS $(sw_vers -productVersion 2>/dev/null) on $(uname -m)"
  major="$(sw_vers -productVersion 2>/dev/null | cut -d. -f1)"
  if [ -n "$major" ] && [ "$major" -lt 14 ]; then note "macOS 15 (Sequoia) or newer is the supported target; older releases may work partially."; fi
  if clt_installed; then ok "Xcode Command Line Tools present"; else note "Xcode Command Line Tools not installed (only needed if you use the system git/python)"; fi
else
  bad "Not macOS ($(uname -s)). Only demo mode works here: NETWORK_EXPLORER_MODE=fixture ./scripts/start.sh"
fi

echo "Prerequisites"
if PY="$(find_python)"; then ok "Python: $PY ($("$PY" --version 2>&1))"; else bad "Python ${MIN_PYTHON}+ not found (https://www.python.org/downloads/macos/)"; fi
if command -v node >/dev/null 2>&1; then
  if node_version_ok; then ok "Node.js $(node -p 'process.versions.node')"; else bad "Node.js $(node -p 'process.versions.node') is older than ${MIN_NODE_MAJOR}.${MIN_NODE_MINOR}"; fi
else
  bad "Node.js not found (https://nodejs.org/en/download)"
fi
if command -v npm >/dev/null 2>&1; then ok "npm $(npm --version 2>/dev/null)"; else bad "npm not found"; fi
GIT="$(command -v git 2>/dev/null || true)"
if usable_binary "$GIT"; then ok "$("$GIT" --version)"; else note "git not found (needed only to clone or update the repository)"; fi

if is_macos; then
  echo "macOS network commands (exit status only; output is not shown)"
  check_cmd() {
    local label="$1"; shift
    if [ ! -x "$1" ]; then bad "$label: $1 missing"; return; fi
    if "$@" >/dev/null 2>&1; then ok "$label"; else note "$label exited with status $? (the app will show this feature as unavailable)"; fi
  }
  check_cmd "ifconfig -a" /sbin/ifconfig -a
  check_cmd "networksetup -listallhardwareports" /usr/sbin/networksetup -listallhardwareports
  check_cmd "netstat -rn (IPv4)" /usr/sbin/netstat -rn -f inet
  check_cmd "netstat -rn (IPv6)" /usr/sbin/netstat -rn -f inet6
  check_cmd "arp -an" /usr/sbin/arp -an
  check_cmd "ndp -an" /usr/sbin/ndp -an
  check_cmd "route -n get default" /sbin/route -n get default
  for tool in /sbin/ping /sbin/ping6 /usr/sbin/ipconfig /usr/sbin/system_profiler /usr/sbin/scutil; do
    if [ -x "$tool" ]; then ok "$tool present"; else note "$tool missing (optional features will be unavailable)"; fi
  done
  wifi="$(/usr/sbin/networksetup -listallhardwareports 2>/dev/null | awk '/^Hardware Port: (Wi-Fi|AirPort)$/{getline; sub(/^Device: /, ""); print}' | tr '\n' ' ')"
  if [ -n "$wifi" ]; then ok "Wi-Fi interface(s) from hardware ports: $wifi"; else note "No Wi-Fi hardware port reported (wired-only Macs are supported)"; fi
fi

echo "Project"
if ! PORT="$(backend_port 2>/dev/null)"; then
  bad "NETWORK_EXPLORER_PORT='${NETWORK_EXPLORER_PORT:-}' is not a valid port (1024-65535)"
elif port_in_use "$PORT"; then
  note "Port $PORT is in use (Network Explorer may already be running; or set NETWORK_EXPLORER_PORT)"
else
  ok "Port $PORT is free"
fi
if [ -x "$VENV_PY" ]; then ok ".venv exists ($("$VENV_PY" --version 2>&1))"; else note ".venv not created yet (start.sh creates it)"; fi
if [ -d "$FRONTEND_DIR/node_modules" ]; then ok "frontend/node_modules installed"; else note "frontend dependencies not installed yet (start.sh runs npm ci)"; fi
if [ -f "$FRONTEND_DIR/dist/index.html" ]; then ok "web UI built"; else note "web UI not built yet (start.sh builds it)"; fi

echo
if [ "$problems" -eq 0 ]; then
  echo "${GREEN}No blocking problems found.${RESET} Start with: ./scripts/start.sh"
else
  echo "${RED}${problems} blocking problem(s) found.${RESET}"
  exit 1
fi
