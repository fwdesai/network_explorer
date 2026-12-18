#!/usr/bin/env bash
# Regenerate frontend artifacts derived from the backend models:
#   frontend/src/types/api.gen.ts and frontend/tests/fixtures/state.json
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
[ -x "$VENV_PY" ] || fail "Run ./scripts/start.sh or ./scripts/dev.sh once to create .venv."
"$VENV_PY" "$REPO_ROOT/scripts/gen_types.py"
"$VENV_PY" "$REPO_ROOT/scripts/gen_frontend_fixture.py"
