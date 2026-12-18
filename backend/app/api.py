"""REST and WebSocket routes under /api."""

from __future__ import annotations

import asyncio
import logging
import sys

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect, status

from app.config import APP_VERSION
from app.discovery import DiscoveryError
from app.models import (
    ApiError,
    DevicesResponse,
    DiagnosticsResponse,
    DiscoveryJob,
    DiscoveryJobRequest,
    EligibleSubnetsResponse,
    GatewayResolveRequest,
    GatewayResolveResponse,
    GraphResponse,
    HealthResponse,
    RefreshResponse,
    RouteLookupRequest,
    RouteLookupResult,
    SnapshotResponse,
    StateBundle,
)
from app.security import origin_allowed
from app.state import ApiProblem, NetworkStateService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

ERRORS = {
    400: {"model": ApiError},
    403: {"model": ApiError},
    404: {"model": ApiError},
    409: {"model": ApiError},
    422: {"model": ApiError},
    429: {"model": ApiError},
    503: {"model": ApiError},
}


def service_of(request: Request) -> NetworkStateService:
    return request.app.state.service


@router.get("/health", response_model=HealthResponse, tags=["status"])
async def health(request: Request) -> HealthResponse:
    service = service_of(request)
    freshness = service.freshness
    state = "starting" if freshness.state == "starting" else "ok" if freshness.state == "live" else "degraded"
    host = service.host
    return HealthResponse(
        status=state,
        app_version=APP_VERSION,
        platform=sys.platform,
        platform_supported=service.supported,
        os_version=host.os_version,
        mode=service.settings.mode,
        is_demo=service.collector.is_demo,
        revision=service.revision,
        freshness=freshness,
        features=service.feature_statuses(),
        started_at=service.started_at,
    )


@router.get("/state", response_model=StateBundle, responses=ERRORS, tags=["state"])
async def get_state(request: Request) -> StateBundle:
    """Everything the UI needs in one response (also pushed over the WebSocket)."""
    return service_of(request).bundle()


@router.get("/snapshot", response_model=SnapshotResponse, responses=ERRORS, tags=["state"])
async def get_snapshot(request: Request) -> SnapshotResponse:
    service = service_of(request)
    return SnapshotResponse(revision=service.revision, freshness=service.freshness, snapshot=service.require_snapshot())


@router.get("/graph", response_model=GraphResponse, responses=ERRORS, tags=["state"])
async def get_graph(request: Request) -> GraphResponse:
    service = service_of(request)
    service.require_snapshot()
    return GraphResponse(revision=service.revision, graph=service.graph)


@router.get("/devices", response_model=DevicesResponse, responses=ERRORS, tags=["state"])
async def get_devices(request: Request) -> DevicesResponse:
    service = service_of(request)
    service.require_snapshot()
    return DevicesResponse(revision=service.revision, devices=service.devices)


@router.post("/refresh", response_model=RefreshResponse, responses=ERRORS, tags=["actions"])
async def refresh(request: Request) -> RefreshResponse:
    """Collect interfaces, routes and neighbors now (subject to a short cooldown)."""
    service = service_of(request)
    await service.refresh_now()
    return RefreshResponse(status="completed", revision=service.revision, freshness=service.freshness)


@router.post("/route-lookup", response_model=RouteLookupResult, responses=ERRORS, tags=["actions"])
async def route_lookup(body: RouteLookupRequest, request: Request) -> RouteLookupResult:
    """Ask the kernel which route it would use for one IP address. Sends no packets."""
    return await service_of(request).lookup_route(body.destination)


@router.post("/gateways/resolve", response_model=GatewayResolveResponse, responses=ERRORS, tags=["actions"])
async def resolve_gateway(body: GatewayResolveRequest, request: Request) -> GatewayResolveResponse:
    """User-initiated: send one ICMP echo to a gateway, then re-read the neighbor cache."""
    return await service_of(request).resolve_gateway(body.gateway_id)


@router.get("/discovery/eligible-subnets", response_model=EligibleSubnetsResponse, responses=ERRORS, tags=["discovery"])
async def eligible_subnets(request: Request) -> EligibleSubnetsResponse:
    service = service_of(request)
    return service.discovery.eligible(service.collector.is_demo)


@router.post(
    "/discovery/jobs",
    response_model=DiscoveryJob,
    status_code=status.HTTP_202_ACCEPTED,
    responses=ERRORS,
    tags=["discovery"],
)
async def start_discovery(body: DiscoveryJobRequest, request: Request) -> DiscoveryJob:
    return await service_of(request).discovery.start(body.interface_id, body.cidr)


@router.get("/discovery/jobs/{job_id}", response_model=DiscoveryJob, responses=ERRORS, tags=["discovery"])
async def get_discovery_job(job_id: str, request: Request) -> DiscoveryJob:
    return service_of(request).discovery.get(job_id)


@router.post("/discovery/jobs/{job_id}/cancel", response_model=DiscoveryJob, responses=ERRORS, tags=["discovery"])
async def cancel_discovery_job(job_id: str, request: Request) -> DiscoveryJob:
    return await service_of(request).discovery.cancel(job_id)


@router.get("/diagnostics", response_model=DiagnosticsResponse, responses=ERRORS, tags=["status"])
async def diagnostics(request: Request, include_raw: bool = Query(default=False)) -> DiagnosticsResponse:
    """Collector command statuses. Raw output only with NETWORK_EXPLORER_DEBUG=1."""
    service = service_of(request)
    if include_raw and not service.settings.debug:
        raise ApiProblem(403, "debug_disabled", "Raw command output is available only when NETWORK_EXPLORER_DEBUG=1.")
    return service.diagnostics_report(include_raw=include_raw)


@router.websocket("/events")
async def events(websocket: WebSocket) -> None:
    """Live events. Sends a full ``state`` event on connect, then ``state``/``freshness``/``discovery``."""
    service: NetworkStateService = websocket.app.state.service
    if not origin_allowed(websocket.headers.get("origin"), service.settings.allowed_origins):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    queue = service.subscribe()
    try:
        if service.snapshot is not None:
            await websocket.send_text(service.event("state", service.bundle()))
        receiver = asyncio.create_task(_drain_client(websocket))
        try:
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
                if receiver in done:
                    getter.cancel()
                    break
                await websocket.send_text(getter.result())
        finally:
            receiver.cancel()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        service.unsubscribe(queue)


async def _drain_client(websocket: WebSocket) -> None:
    """Consume (and ignore) client messages so disconnects are noticed promptly."""
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
    except (WebSocketDisconnect, RuntimeError):
        return


__all__ = ["ApiProblem", "DiscoveryError", "router"]
