#!/usr/bin/env bash
# Shared helpers for start.sh, dev.sh and doctor.sh.
# Compatible with the bash 3.2 that ships with macOS; does not rely on a shell profile.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$REPO_ROOT/backend"
FRONTEND_DIR="$REPO_ROOT/frontend"
VENV_DIR="$REPO_ROOT/.venv"
VENV_PY="$VENV_DIR/bin/python"
MIN_PYTHON="3.11"
MIN_NODE_MAJOR=22
MIN_NODE_MINOR=12

# Common install locations, in case the calling shell's PATH is minimal.
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"

if [ -t 1 ]; then
  BOLD=$'\033[1m'; RED=$'\033[31m'; YELLOW=$'\033[33m'; GREEN=$'\033[32m'; RESET=$'\033[0m'
else
  BOLD=""; RED=""; YELLOW=""; GREEN=""; RESET=""
fi

info() { printf '%s==>%s %s\n' "$BOLD" "$RESET" "$*"; }
warn() { printf '%swarning:%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
fail() { printf '%serror:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }
ok() { printf '  %s✓%s %s\n' "$GREEN" "$RESET" "$*"; }

is_macos() { [ "$(uname -s)" = "Darwin" ]; }

# /usr/bin/python3 and /usr/bin/git are stubs that open an installer dialog when the Xcode
# Command Line Tools are missing. Never invoke them in that case.
clt_installed() { /usr/bin/xcode-select -p >/dev/null 2>&1; }

usable_binary() {
  local path="$1"
  [ -n "$path" ] && [ -x "$path" ] || return 1
  case "$path" in
    /usr/bin/python3 | /usr/bin/git) if is_macos && ! clt_installed; then return 1; fi ;;
  esac
  return 0
}

# sha256 of the concatenated contents of the given files.
sha256_of() {
  if command -v shasum >/dev/null 2>&1; then cat "$@" | shasum -a 256 | awk '{print $1}'; else cat "$@" | sha256sum | awk '{print $1}'; fi
}

# Prints the path of the first Python >= 3.11. Honors NETWORK_EXPLORER_PYTHON.
find_python() {
  local candidate path
  for candidate in "${NETWORK_EXPLORER_PYTHON:-}" python3 python3.14 python3.13 python3.12 python3.11 \
    /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3; do
    [ -n "$candidate" ] || continue
    path="$(command -v "$candidate" 2>/dev/null || true)"
    usable_binary "$path" || continue
    if "$path" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      echo "$path"
      return 0
    fi
  done
  return 1
}

python_help() {
  cat >&2 <<EOF
Network Explorer needs Python ${MIN_PYTHON} or newer.
  • Download the macOS installer from https://www.python.org/downloads/macos/
  • or, if you use Homebrew (optional):  brew install python@3.13
Then run this script again. To pick a specific interpreter:
  NETWORK_EXPLORER_PYTHON=/path/to/python3 $0
EOF
}

node_version_ok() {
  local version major minor
  version="$(node -p 'process.versions.node' 2>/dev/null)" || return 1
  major="${version%%.*}"
  minor="${version#*.}"; minor="${minor%%.*}"
  [ "$major" -gt "$MIN_NODE_MAJOR" ] || { [ "$major" -eq "$MIN_NODE_MAJOR" ] && [ "$minor" -ge "$MIN_NODE_MINOR" ]; }
}

node_help() {
  cat >&2 <<EOF
Network Explorer needs Node.js ${MIN_NODE_MAJOR}.${MIN_NODE_MINOR}+ with npm (the current LTS release is recommended).
  • Download the LTS installer from https://nodejs.org/en/download
  • or, if you use Homebrew (optional):  brew install node
Then run this script again.
EOF
}

require_node() {
  command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 || { node_help; fail "Node.js/npm not found."; }
  node_version_ok || { node_help; fail "Node.js $(node -p 'process.versions.node') is too old."; }
}

# Create or reuse the repo-local virtual environment and install pinned dependencies.
ensure_venv() {
  local python="$1" requirements="${2:-$BACKEND_DIR/requirements.txt}" stamp want
  if [ -x "$VENV_PY" ] && ! "$VENV_PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
    warn "Existing .venv is unusable or too old; recreating it."
    rm -rf "$VENV_DIR"
  fi
  if [ ! -x "$VENV_PY" ]; then
    info "Creating Python virtual environment in .venv ($("$python" --version 2>&1))"
    "$python" -m venv "$VENV_DIR" || fail "Could not create the virtual environment with $python."
  fi
  stamp="$VENV_DIR/.requirements-$(basename "$requirements").sha256"
  # requirements-dev.txt includes requirements.txt, so hash both.
  want="$(sha256_of "$BACKEND_DIR/requirements.txt" "$requirements")"
  if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$want" ]; then
    info "Installing pinned Python dependencies ($(basename "$requirements"))"
    "$VENV_PY" -m pip install --disable-pip-version-check --no-input --quiet -r "$requirements" ||
      fail "pip install failed. Check your internet connection (needed only for the first install)."
    echo "$want" >"$stamp"
  fi
}

# Install frontend dependencies from the committed lockfile when missing or out of date.
ensure_node_modules() {
  local stamp="$FRONTEND_DIR/node_modules/.network-explorer-lock.sha256" want
  want="$(sha256_of "$FRONTEND_DIR/package-lock.json")"
  if [ ! -d "$FRONTEND_DIR/node_modules" ] || [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$want" ]; then
    info "Installing frontend dependencies (npm ci)"
    (cd "$FRONTEND_DIR" && npm ci --no-audit --no-fund --loglevel=error) ||
      fail "npm ci failed. Check your internet connection (needed only for the first install)."
    echo "$want" >"$stamp"
  fi
}

# Build the UI when dist/ is missing or older than any frontend source file.
ensure_frontend_build() {
  local index="$FRONTEND_DIR/dist/index.html" newer=""
  if [ -f "$index" ]; then
    newer="$(find "$FRONTEND_DIR/src" "$FRONTEND_DIR/index.html" "$FRONTEND_DIR/package-lock.json" \
      "$FRONTEND_DIR/vite.config.ts" "$FRONTEND_DIR/tsconfig.json" -newer "$index" -print 2>/dev/null | head -n 1)"
  fi
  if [ ! -f "$index" ] || [ -n "$newer" ]; then
    info "Building the web UI"
    (cd "$FRONTEND_DIR" && npm run --silent build) || fail "Frontend build failed."
  fi
}

backend_port() {
  local port="${NETWORK_EXPLORER_PORT:-8765}"
  case "$port" in
    '' | *[!0-9]*) fail "NETWORK_EXPLORER_PORT must be a number between 1024 and 65535 (got '$port')." ;;
  esac
  if [ "$port" -lt 1024 ] || [ "$port" -gt 65535 ]; then
    fail "NETWORK_EXPLORER_PORT must be between 1024 and 65535 (got '$port')."
  fi
  echo "$port"
}

port_in_use() {
  local lsof_bin
  lsof_bin="$(command -v lsof 2>/dev/null || echo /usr/sbin/lsof)"
  [ -x "$lsof_bin" ] && "$lsof_bin" -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}
