#!/usr/bin/env python3
"""Write frontend/tests/fixtures/state.json: a StateBundle produced by the real backend
pipeline in fixture mode (documentation addresses, synthetic MACs, no commands executed).

Timestamps are pinned so the file is deterministic. Run after changing the models or the
demo data:  .venv/bin/python scripts/gen_frontend_fixture.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.collectors.fixture import DemoCollector, FixtureProber  # noqa: E402
from app.config import Settings  # noqa: E402
from app.discovery import FIXTURE_POLICY  # noqa: E402
from app.state import NetworkStateService  # noqa: E402

OUTPUT = ROOT / "frontend" / "tests" / "fixtures" / "state.json"
PINNED = "2026-01-01T12:00:00Z"


def pin_timestamps(value):
    if isinstance(value, dict):
        return {
            k: (PINNED if (k.endswith("_at") or k == "at") and isinstance(v, str) else pin_timestamps(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [pin_timestamps(v) for v in value]
    return value


async def build() -> dict:
    settings = Settings(mode="fixture", static_dir=None)
    service = NetworkStateService(
        settings, DemoCollector(), FixtureProber(delay_seconds=0), FIXTURE_POLICY, poll_loop=False
    )
    await service.start()
    await service.collect(core=True, neighbors=True, wifi=True)
    return pin_timestamps(service.bundle().model_dump(mode="json"))


def render() -> str:
    return json.dumps(asyncio.run(build()), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    content = render()
    if "--check" in sys.argv:
        if not OUTPUT.exists() or OUTPUT.read_text() != content:
            print(f"{OUTPUT.relative_to(ROOT)} is out of date. Run scripts/gen_frontend_fixture.py", file=sys.stderr)
            sys.exit(1)
        print("Frontend fixture is up to date.")
        sys.exit(0)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(content)
    print(f"Wrote {OUTPUT.relative_to(ROOT)}")
