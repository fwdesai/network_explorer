"""FastAPI application factory: API, WebSocket, error handling and static UI serving."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import router
from app.collectors.base import NetworkCollector, Prober
from app.collectors.fixture import DemoCollector, FixtureProber
from app.collectors.macos import MacOSCollector, MacOSProber
from app.collectors.runner import DiagnosticsLog, SubprocessRunner
from app.config import APP_VERSION, DEV_FRONTEND_PORT, Settings
from app.discovery import FIXTURE_POLICY, LIVE_POLICY, DiscoveryError, DiscoveryPolicy
from app.security import LocalOnlyMiddleware
from app.state import ApiProblem, NetworkStateService

logger = logging.getLogger("network_explorer")

MISSING_UI_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Network Explorer</title>
<style>body{font:15px/1.5 -apple-system,system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem;color:#1f2937}
code{background:#f3f4f6;padding:.1rem .3rem;border-radius:4px}</style></head>
<body><h1>Network Explorer API is running</h1>
<p>The web UI has not been built yet. Run <code>./scripts/start.sh</code> from the repository root
(it builds the UI automatically), or <code>./scripts/dev.sh</code> for hot reload on port 5173.</p>
<p>API health: <a href="/api/health">/api/health</a></p></body></html>"""


def _error(
    status_code: int, code: str, message: str, field: str | None = None, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "field": field}},
        headers=headers,
    )


def build_components(settings: Settings) -> tuple[NetworkCollector, Prober, DiscoveryPolicy, DiagnosticsLog | None]:
    if settings.is_fixture:
        return DemoCollector(), FixtureProber(), FIXTURE_POLICY, None
    diagnostics = DiagnosticsLog(capture_output=settings.debug)
    runner = SubprocessRunner(diagnostics=diagnostics)
    return (
        MacOSCollector(runner, platform_supported=settings.platform_supported),
        MacOSProber(runner),
        LIVE_POLICY,
        diagnostics,
    )


def create_app(
    settings: Settings | None = None,
    *,
    collector: NetworkCollector | None = None,
    prober: Prober | None = None,
    policy: DiscoveryPolicy | None = None,
    poll_loop: bool = True,
) -> FastAPI:
    settings = settings or Settings.from_env()
    default_collector, default_prober, default_policy, diagnostics = build_components(settings)
    service = NetworkStateService(
        settings,
        collector or default_collector,
        prober or default_prober,
        policy or default_policy,
        diagnostics,
        poll_loop=poll_loop,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.debug:
            logger.warning(
                "DEBUG MODE: raw command output (which can include MAC/IP addresses and network names) is kept "
                "in memory and served by /api/diagnostics?include_raw=true. It is never written to logs."
            )
        await service.start()
        try:
            yield
        finally:
            await service.stop()

    app = FastAPI(
        title="Network Explorer",
        version=APP_VERSION,
        description="Local macOS network observability API. Binds to 127.0.0.1 only.",
        lifespan=lifespan,
        docs_url=None,  # Swagger UI loads assets from a CDN; the app makes no external requests.
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.service = service
    app.state.settings = settings

    if settings.dev_mode:  # the Vite dev server origin is trusted only while developing (scripts/dev.sh)
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[f"http://{h}:{DEV_FRONTEND_PORT}" for h in ("127.0.0.1", "localhost")],
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
            allow_credentials=False,
        )
    app.add_middleware(LocalOnlyMiddleware, allowed_origins=settings.allowed_origins)

    @app.exception_handler(ApiProblem)
    async def _api_problem(_: Request, exc: ApiProblem) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message, exc.field, exc.headers)

    @app.exception_handler(DiscoveryError)
    async def _discovery_error(_: Request, exc: DiscoveryError) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message, exc.field)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        first = errors[0] if errors else {}
        location = [str(part) for part in first.get("loc", []) if part != "body"]
        message = first.get("msg", "Invalid request.")
        return _error(422, "invalid_request", message, ".".join(location) or None)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error: %s", type(exc).__name__)
        return _error(500, "internal_error", "Unexpected server error. See the server log for details.")

    app.include_router(router)
    _mount_frontend(app, settings.static_dir)
    return app


def _mount_frontend(app: FastAPI, static_dir: Path | None) -> None:
    index = static_dir / "index.html" if static_dir else None
    if static_dir is None or index is None or not index.is_file():

        @app.get("/", include_in_schema=False)
        async def missing_ui() -> HTMLResponse:
            return HTMLResponse(MISSING_UI_PAGE)

        return

    assets = static_dir / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")
    root = static_dir.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        if path.startswith("api/") or path == "api":
            raise StarletteHTTPException(status_code=404, detail="Not Found")
        try:
            candidate = (static_dir / path).resolve() if path else index
            is_asset = bool(path) and candidate.is_file() and root in candidate.parents
        except (OSError, ValueError):  # e.g. NUL bytes or over-long names in the URL
            raise StarletteHTTPException(status_code=404, detail="Not Found") from None
        if is_asset:
            return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
