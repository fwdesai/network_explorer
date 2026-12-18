"""Generated frontend artifacts must match the backend models (API contract drift check)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_typescript_types_are_current():
    module = load_script("gen_types")
    assert module.OUTPUT.read_text() == module.render(), "Run ./scripts/gen-types.sh to regenerate frontend types"


def test_frontend_fixture_is_current():
    module = load_script("gen_frontend_fixture")
    assert module.OUTPUT.read_text() == module.render(), "Run .venv/bin/python scripts/gen_frontend_fixture.py"
