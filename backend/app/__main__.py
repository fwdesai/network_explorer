"""Entry point: ``python -m app`` (run from the backend directory)."""

from __future__ import annotations

import errno
import logging
import os
import socket
import sys

import uvicorn

from app.config import BIND_HOST, ConfigError, Settings


def _port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((BIND_HOST, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return False
            raise
    return True


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    reload = os.environ.get("NETWORK_EXPLORER_RELOAD") == "1"
    if not reload and not _port_available(settings.port):
        print(
            f"Port {settings.port} on {BIND_HOST} is already in use. Network Explorer may already be running at "
            f"http://{BIND_HOST}:{settings.port}/ - or choose another port, e.g. "
            f"NETWORK_EXPLORER_PORT={settings.port + 1} ./scripts/start.sh",
            file=sys.stderr,
        )
        return 1

    if not settings.platform_supported and not settings.is_fixture:
        print("Note: live collection requires macOS. Use NETWORK_EXPLORER_MODE=fixture for demo data.", file=sys.stderr)

    mode = "DEMO DATA (fixture mode)" if settings.is_fixture else "live macOS collectors"
    if reload:
        hint = f"API on http://{BIND_HOST}:{settings.port}/api (dev mode: use the Vite URL printed by dev.sh)"
    else:
        hint = f"Open http://{BIND_HOST}:{settings.port}/ in your browser. Press Ctrl+C to stop."
    print(f"\n  Network Explorer ({mode})\n  {hint}\n", flush=True)

    if reload:
        uvicorn.run(
            "app.main:create_app",
            factory=True,
            host=BIND_HOST,
            port=settings.port,
            reload=True,
            reload_dirs=[os.path.dirname(os.path.abspath(__file__))],
            log_level="info",
            access_log=False,
        )
    else:
        from app.main import create_app

        uvicorn.run(create_app(settings), host=BIND_HOST, port=settings.port, log_level="info", access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
