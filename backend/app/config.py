"""Runtime configuration from optional environment variables (no .env file required)."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

APP_VERSION = "0.1.0"
BIND_HOST = "127.0.0.1"  # Loopback only. Exposing the service to the LAN is not supported.
DEFAULT_PORT = 8765
DEV_FRONTEND_PORT = 5173
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATIC_DIR = REPO_ROOT / "frontend" / "dist"


class ConfigError(ValueError):
    pass


def _number(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number (got {raw!r}).") from None
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be between {minimum:g} and {maximum:g} (got {raw!r}).")
    return value


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    mode: Literal["live", "fixture"] = "live"
    port: int = DEFAULT_PORT
    poll_seconds: float = 5.0
    neighbor_poll_seconds: float = 10.0
    wifi_poll_seconds: float = 60.0
    refresh_cooldown_seconds: float = 2.0
    debug: bool = False
    static_dir: Path | None = DEFAULT_STATIC_DIR
    platform: str = field(default_factory=lambda: sys.platform)
    discovery_concurrency: int = 8
    discovery_rate_per_second: float = 20.0
    discovery_timeout_ms: int = 1000
    dev_mode: bool = False  # set by scripts/dev.sh; trusts the Vite dev server origin

    @property
    def is_fixture(self) -> bool:
        return self.mode == "fixture"

    @property
    def platform_supported(self) -> bool:
        return self.platform == "darwin"

    @property
    def allowed_origins(self) -> set[str]:
        origins = set()
        for host in ("127.0.0.1", "localhost"):
            origins.add(f"http://{host}:{self.port}")
            if self.dev_mode:
                origins.add(f"http://{host}:{DEV_FRONTEND_PORT}")
        return origins

    @classmethod
    def from_env(cls) -> Settings:
        mode = os.environ.get("NETWORK_EXPLORER_MODE", "live").strip().lower() or "live"
        if mode not in ("live", "fixture"):
            raise ConfigError(f"NETWORK_EXPLORER_MODE must be 'live' or 'fixture' (got {mode!r}).")
        port = _number("NETWORK_EXPLORER_PORT", DEFAULT_PORT, 1024, 65535)
        if port != int(port):
            raise ConfigError("NETWORK_EXPLORER_PORT must be an integer.")
        poll = _number("NETWORK_EXPLORER_POLL_SECONDS", 5.0, 1.0, 300.0)
        neighbor_default = max(10.0, poll * 2)
        static_override = os.environ.get("NETWORK_EXPLORER_STATIC_DIR")
        return cls(
            mode=mode,  # type: ignore[arg-type]
            port=int(port),
            poll_seconds=poll,
            neighbor_poll_seconds=_number("NETWORK_EXPLORER_NEIGHBOR_POLL_SECONDS", neighbor_default, 2.0, 600.0),
            wifi_poll_seconds=_number("NETWORK_EXPLORER_WIFI_POLL_SECONDS", 60.0, 15.0, 3600.0),
            debug=_flag("NETWORK_EXPLORER_DEBUG"),
            dev_mode=_flag("NETWORK_EXPLORER_RELOAD"),
            static_dir=Path(static_override) if static_override else DEFAULT_STATIC_DIR,
        )
