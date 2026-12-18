"""Snapshot service: polling, freshness tracking, change detection and event fan-out.

One asyncio task schedules collections (interfaces/routes every ``poll_seconds``, neighbors
every ``neighbor_poll_seconds``, Wi-Fi metadata every ``wifi_poll_seconds``). Collections
run in worker threads under a single lock, so they never overlap and the API stays
responsive. A new revision is published only when the content changes; timestamp-only
updates are sent as lightweight freshness events.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel

from app.collectors import parsers
from app.collectors.base import (
    CORE_FEATURES,
    FEATURE_LABELS,
    NEIGHBOR_FEATURES,
    WIFI_FEATURES,
    CoreCollection,
    FeatureResult,
    NetworkCollector,
    Prober,
)
from app.collectors.runner import DiagnosticsLog
from app.config import Settings
from app.devices import DeviceStore
from app.discovery import DiscoveryManager, DiscoveryPolicy, ValidatedTarget, identity_change, network_identity
from app.graph import build_graph
from app.models import (
    SCHEMA_VERSION,
    CommandDiagnostic,
    DataWarning,
    DeviceInfo,
    DiagnosticsResponse,
    DiscoveryJob,
    FeatureStatus,
    Freshness,
    FreshnessEvent,
    GatewayResolveResponse,
    HostInfo,
    NetworkGraph,
    NetworkSnapshot,
    RouteInfo,
    RouteLookupResult,
    StateBundle,
)
from app.snapshot import build_snapshot

logger = logging.getLogger(__name__)

STALE_FACTOR = 3.0
# Adaptive polling: with no browser connected for a while, collect less often to avoid needless
# subprocess churn. A new viewer triggers an immediate collection and the normal cadence.
IDLE_FACTOR = 3.0
IDLE_AFTER_SECONDS = 30.0
ROUTE_LOOKUP_NOTE = (
    "This is the route macOS selects for this destination (a kernel routing-table lookup). "
    "No packet was sent, and it does not show whether the destination is reachable."
)


class ApiProblem(Exception):
    """An error that maps to a structured, non-200 API response."""

    def __init__(
        self, status_code: int, code: str, message: str, field: str | None = None, headers: dict[str, str] | None = None
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.field = field
        self.headers = headers or {}


def utcnow() -> datetime:
    return datetime.now(UTC)


class FeatureTracker:
    def __init__(self, feature: str, interval: float):
        self.feature = feature
        self.interval = interval
        self.last_attempt_at: datetime | None = None
        self.last_success_at: datetime | None = None
        self.last_result: FeatureResult | None = None

    def record(self, result: FeatureResult, at: datetime) -> None:
        self.last_attempt_at = at
        self.last_result = result
        if result.ok:
            self.last_success_at = at

    def status(self, now: datetime, supported: bool) -> FeatureStatus:
        label = FEATURE_LABELS.get(self.feature, self.feature)
        base = dict(
            feature=self.feature,
            label=label,
            last_attempt_at=self.last_attempt_at,
            last_success_at=self.last_success_at,
            interval_seconds=self.interval,
        )
        if not supported:
            return FeatureStatus(
                **base, state="unsupported", error_kind="unsupported", message="Live collection requires macOS."
            )
        result = self.last_result
        if result is None:
            return FeatureStatus(**base, state="pending")
        if not result.ok:
            return FeatureStatus(**base, state="failing", error_kind=result.error_kind, message=result.message)
        if self.last_success_at and now - self.last_success_at > timedelta(seconds=self.interval * STALE_FACTOR + 2):
            return FeatureStatus(**base, state="stale", message="No successful collection recently.")
        if result.partial:
            return FeatureStatus(**base, state="partial", error_kind="parse_error", message=result.message)
        return FeatureStatus(**base, state="ok", message=result.message)


class NetworkStateService:
    def __init__(
        self,
        settings: Settings,
        collector: NetworkCollector,
        prober: Prober,
        policy: DiscoveryPolicy,
        diagnostics: DiagnosticsLog | None = None,
        *,
        poll_loop: bool = True,
    ):
        self.settings = settings
        self.collector = collector
        self.prober = prober
        self.diagnostics = diagnostics
        self.poll_loop = poll_loop
        self.supported = settings.is_fixture or settings.platform_supported
        self.started_at = utcnow()
        self.revision = 0
        self.host: HostInfo = HostInfo(display_name="This Mac", platform="macOS", os_version=None, architecture=None)
        self._core: CoreCollection | None = None
        self._neighbors = None
        self._wifi = None
        self._snapshot: NetworkSnapshot | None = None
        self._graph = NetworkGraph(nodes=[], edges=[])
        self._devices: list[DeviceInfo] = []
        self._freshness = Freshness(state="starting", last_success_at=None, message="Collecting the first snapshot…")
        self._fingerprint: str | None = None
        self._collect_lock = asyncio.Lock()
        # Wi-Fi metadata (system_profiler) is slow, so it has its own lock and never blocks
        # interface/route polling, manual refreshes or discovery.
        self._wifi_lock = asyncio.Lock()
        self._wifi_task: asyncio.Task | None = None
        self._last_wifi_at = 0.0
        self._subscribers: set[asyncio.Queue[str]] = set()
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._last_refresh = 0.0
        self._next_due = {"core": 0.0, "neighbors": 0.0, "wifi": 0.0}
        self._last_viewer_at = time.monotonic()
        self.device_store = DeviceStore()
        intervals = {
            **dict.fromkeys(CORE_FEATURES, settings.poll_seconds),
            **dict.fromkeys(NEIGHBOR_FEATURES, settings.neighbor_poll_seconds),
            **dict.fromkeys(WIFI_FEATURES, settings.wifi_poll_seconds),
        }
        self.trackers = {feature: FeatureTracker(feature, interval) for feature, interval in intervals.items()}
        self.discovery = DiscoveryManager(
            prober=prober,
            policy=policy,
            snapshot_provider=lambda: self._snapshot,
            on_update=self._on_discovery_update,
            on_finished=self._on_discovery_finished,
            refresh=self._discovery_refresh,
            concurrency=settings.discovery_concurrency,
            rate_per_second=settings.discovery_rate_per_second,
            timeout_ms=settings.discovery_timeout_ms,
        )

    # -- lifecycle -------------------------------------------------------------------------

    async def start(self) -> None:
        try:
            self.host = await asyncio.to_thread(self.collector.host_info)
        except Exception:  # noqa: BLE001 - host label is cosmetic
            logger.warning("could not read host information")
        if not self.supported:
            logger.warning("live collection requires macOS; serving an empty snapshot")
            async with self._collect_lock:
                await self._rebuild()
            return
        await self.collect(core=True, neighbors=True)
        # Wi-Fi metadata is slow (system_profiler); fetch it right after the first snapshot.
        self._next_due["wifi"] = time.monotonic()
        if self.poll_loop:
            self._task = asyncio.create_task(self._loop(), name="network-poller")

    async def stop(self) -> None:
        await self.discovery.shutdown()
        for task in (self._task, self._wifi_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    async def _loop(self) -> None:
        while True:
            now = time.monotonic()
            due = {name for name, at in self._next_due.items() if at <= now}
            if "wifi" in due:
                self._start_wifi_collection()
            if "core" in due or "neighbors" in due:
                try:
                    await self.collect(core="core" in due, neighbors="neighbors" in due)
                except Exception:
                    logger.exception("collection cycle failed")
                    for name in due - {"wifi"}:
                        self._next_due[name] = time.monotonic() + self.settings.poll_seconds
            timeout = max(0.2, min(self._next_due.values()) - time.monotonic())
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=timeout)
            except TimeoutError:
                pass
            self._wake.clear()

    # -- collection ------------------------------------------------------------------------

    def _interval(self, seconds: float) -> float:
        if self.discovery.is_active:
            return seconds  # keep revalidation data current while probing
        if self._subscribers:
            self._last_viewer_at = time.monotonic()
            return seconds
        idle = time.monotonic() - self._last_viewer_at > IDLE_AFTER_SECONDS
        return seconds * IDLE_FACTOR if idle else seconds

    def _address_fingerprint(self) -> tuple:
        interfaces = (self._core.interfaces if self._core else None) or []
        return tuple(sorted((i.name, tuple(sorted(a.ip for a in i.addresses))) for i in interfaces))

    async def collect(self, *, core: bool = False, neighbors: bool = False, wifi: bool = False) -> bool:
        changed = False
        if core or neighbors or not wifi:
            async with self._collect_lock:
                if core:
                    before = self._address_fingerprint()
                    result = await asyncio.to_thread(self.collector.collect_core)
                    self._core = self._merge_core(self._core, result)
                    self._record(result.features, result.collected_at)
                    self._next_due["core"] = time.monotonic() + self._interval(self.settings.poll_seconds)
                    if not neighbors and self._core.interfaces is not None and self._address_fingerprint() != before:
                        neighbors = True  # addresses changed: cached neighbors may belong to the previous network
                if neighbors:
                    result = await asyncio.to_thread(self.collector.collect_neighbors)
                    self._neighbors = result
                    self._record(result.features, result.collected_at)
                    self._next_due["neighbors"] = time.monotonic() + self._interval(self.settings.neighbor_poll_seconds)
                changed = await self._rebuild()
        if wifi:
            changed = await self._collect_wifi() or changed
        return changed

    def _start_wifi_collection(self) -> None:
        if self._wifi_task is not None and not self._wifi_task.done():
            return
        self._next_due["wifi"] = time.monotonic() + self._interval(self.settings.wifi_poll_seconds)
        self._wifi_task = asyncio.create_task(self._collect_wifi_safely(), name="wifi-collector")

    async def _collect_wifi_safely(self) -> None:
        try:
            await self._collect_wifi()
        except Exception:
            logger.exception("Wi-Fi collection failed")

    async def _collect_wifi(self) -> bool:
        async with self._wifi_lock:
            self._last_wifi_at = time.monotonic()
            core = self._core
            names = parsers.wifi_interface_names(core.hardware_ports, core.interfaces) if core else []
            result = await asyncio.to_thread(self.collector.collect_wifi, names)
            self._next_due["wifi"] = time.monotonic() + self._interval(self.settings.wifi_poll_seconds)
        async with self._collect_lock:
            self._wifi = result
            self._record(result.features, result.collected_at)
            return await self._rebuild()

    def _record(self, features: dict[str, FeatureResult], at: datetime) -> None:
        for feature, result in features.items():
            tracker = self.trackers.get(feature)
            if tracker is None:
                continue
            previous = tracker.last_result
            tracker.record(result, at)
            if previous is None or previous.ok != result.ok:
                logger.info("collector %s: %s", feature, "ok" if result.ok else f"failing ({result.error_kind})")

    @staticmethod
    def _merge_core(old: CoreCollection | None, new: CoreCollection) -> CoreCollection:
        """Keep the last good data for a core feature whose collection just failed (marked stale/failing)."""
        if old is None:
            return new

        def failed(feature: str) -> bool:
            return feature in new.features and not new.features[feature].ok

        if failed("interfaces") and old.interfaces is not None:
            new.interfaces = old.interfaces
        if failed("hardware_ports") and old.hardware_ports is not None:
            new.hardware_ports = old.hardware_ports
        if failed("routes_ipv4") and old.routes_v4 is not None:
            new.routes_v4 = old.routes_v4
        if failed("routes_ipv6") and old.routes_v6 is not None:
            new.routes_v6 = old.routes_v6
        # A failed kernel default-route lookup is never replaced by an older answer: the snapshot
        # falls back to the (fresh) routing table for that family and says so.
        return new

    async def _rebuild(self) -> bool:
        """Rebuild derived state. Caller must hold ``_collect_lock``."""
        now = utcnow()
        statuses = [tracker.status(now, self.supported) for tracker in self.trackers.values()]
        snapshot = build_snapshot(
            host=self.host,
            is_demo=self.collector.is_demo,
            captured_at=now,
            core=self._core,
            neighbors=self._neighbors,
            wifi=self._wifi,
            collection=statuses,
        )
        if not self.supported:
            snapshot.warnings.insert(
                0,
                DataWarning(
                    code="unsupported_platform",
                    message="Live collection requires macOS. Run with NETWORK_EXPLORER_MODE=fixture to explore demo data.",
                    feature="platform",
                    severity="error",
                ),
            )
        self.device_store.observe_snapshot(snapshot)
        devices = self.device_store.devices(snapshot, now)
        graph = build_graph(snapshot, devices)
        freshness = self._compute_freshness(statuses)
        fingerprint = self._fingerprint_of(snapshot, devices, freshness)
        changed = fingerprint != self._fingerprint
        self._snapshot, self._devices, self._graph, self._freshness = snapshot, devices, graph, freshness
        if changed:
            self._fingerprint = fingerprint
            self.revision += 1
            await self._broadcast("state", self.bundle())
        else:
            await self._broadcast("freshness", FreshnessEvent(freshness=freshness, collection=statuses))
        await self.discovery.revalidate_active()
        return changed

    def _compute_freshness(self, statuses: list[FeatureStatus]) -> Freshness:
        core = [s for s in statuses if s.feature in ("interfaces", "routes_ipv4")]
        successes = [s.last_success_at for s in core if s.last_success_at]
        last_success = min(successes) if len(successes) == len(core) else None
        if not self.supported:
            return Freshness(state="failing", last_success_at=None, message="Live collection requires macOS.")
        if all(s.state == "pending" for s in core):
            return Freshness(state="starting", last_success_at=None, message="Collecting the first snapshot…")
        failing = [s for s in core if s.state == "failing"]
        if failing:
            return Freshness(
                state="failing", last_success_at=last_success, message=f"{failing[0].label}: {failing[0].message}"
            )
        if any(s.state == "stale" for s in core):
            return Freshness(
                state="stale", last_success_at=last_success, message="Collection has not succeeded recently."
            )
        return Freshness(state="live", last_success_at=last_success, message=None)

    @staticmethod
    def _fingerprint_of(snapshot: NetworkSnapshot, devices: list[DeviceInfo], freshness: Freshness) -> str:
        """Hash of content that matters; capture/observation timestamps are excluded."""
        data: dict[str, Any] = {
            "snapshot": snapshot.model_dump(
                mode="json",
                exclude={
                    "captured_at": True,
                    "neighbors": {"__all__": {"observed_at"}},
                    "collection": {"__all__": {"last_attempt_at", "last_success_at"}},
                },
            ),
            "devices": [
                d.model_dump(
                    mode="json",
                    exclude={
                        "first_observed_at": True,
                        "last_observed_at": True,
                        "addresses": {"__all__": {"last_observed_at"}},
                    },
                )
                for d in devices
            ],
            "freshness": freshness.state,
        }
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    # -- read models -----------------------------------------------------------------------

    @property
    def snapshot(self) -> NetworkSnapshot | None:
        return self._snapshot

    @property
    def freshness(self) -> Freshness:
        return self._freshness

    @property
    def graph(self) -> NetworkGraph:
        return self._graph

    @property
    def devices(self) -> list[DeviceInfo]:
        return self._devices

    def feature_statuses(self) -> list[FeatureStatus]:
        now = utcnow()
        return [t.status(now, self.supported) for t in self.trackers.values()]

    def require_snapshot(self) -> NetworkSnapshot:
        if self._snapshot is None:
            raise ApiProblem(503, "not_ready", "The first network snapshot has not been collected yet.")
        return self._snapshot

    def bundle(self) -> StateBundle:
        return StateBundle(
            revision=self.revision,
            snapshot=self.require_snapshot(),
            graph=self._graph,
            devices=self._devices,
            freshness=self._freshness,
            discovery=self.discovery.latest(),
        )

    # -- events ----------------------------------------------------------------------------

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=32)
        idle = not self._subscribers and time.monotonic() - self._last_viewer_at > IDLE_AFTER_SECONDS
        self._subscribers.add(queue)
        self._last_viewer_at = time.monotonic()
        if idle:  # data may be up to IDLE_FACTOR intervals old: refresh now for the new viewer
            self._next_due["core"] = self._next_due["neighbors"] = time.monotonic()
            self._wake.set()
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._subscribers.discard(queue)

    def event(self, event_type: str, payload: BaseModel) -> str:
        return json.dumps(
            {
                "event_type": event_type,
                "schema_version": SCHEMA_VERSION,
                "sent_at": utcnow().isoformat().replace("+00:00", "Z"),
                "revision": self.revision,
                "payload": payload.model_dump(mode="json"),
            }
        )

    async def _broadcast(self, event_type: str, payload: BaseModel) -> None:
        if not self._subscribers:
            return
        message = self.event(event_type, payload)
        for queue in list(self._subscribers):
            if queue.full():
                _drop_one(queue)
            queue.put_nowait(message)

    # -- actions ---------------------------------------------------------------------------

    async def refresh_now(self) -> None:
        if not self.supported:
            raise ApiProblem(409, "unsupported_platform", "Live collection requires macOS.")
        now = time.monotonic()
        remaining = self._last_refresh + self.settings.refresh_cooldown_seconds - now
        if remaining > 0:
            raise ApiProblem(
                429,
                "refresh_cooldown",
                f"A refresh just ran. Try again in {remaining:.1f} s.",
                headers={"Retry-After": str(max(1, round(remaining)))},
            )
        self._last_refresh = now
        await self.collect(core=True, neighbors=True)
        if time.monotonic() - self._last_wifi_at > 15:  # system_profiler is slow; don't rerun it on every click
            self._start_wifi_collection()

    async def lookup_route(self, destination: str) -> RouteLookupResult:
        text = destination.strip()
        address_text, zone = parsers.split_zone(text)
        address = parsers.parse_ip(address_text)
        if address is None:
            raise ApiProblem(
                422,
                "invalid_destination",
                "Enter a single IPv4 or IPv6 address. Hostnames and options are not accepted.",
                "destination",
            )
        if zone is not None:
            known = {i.id for i in (self._snapshot.interfaces if self._snapshot else [])}
            if not isinstance(address, ipaddress.IPv6Address) or not address.is_link_local:
                raise ApiProblem(
                    422,
                    "invalid_destination",
                    "A %zone suffix is only valid on IPv6 link-local addresses.",
                    "destination",
                )
            if not parsers.INTERFACE_NAME_RE.match(zone) or zone not in known:
                raise ApiProblem(
                    422, "invalid_destination", f"Unknown interface {zone!r} in zone suffix.", "destination"
                )
        family = "ipv4" if isinstance(address, ipaddress.IPv4Address) else "ipv6"
        raw = await asyncio.to_thread(self.collector.lookup_route, address, zone)
        looked_up_at = utcnow()
        display = str(address) + (f"%{zone}" if zone else "")
        base: dict[str, Any] = dict(
            destination=display,
            family=family,
            looked_up_at=looked_up_at,
            interface_id=None,
            gateway=None,
            gateway_kind=None,
            gateway_scope=None,
            route_destination=None,
            route_mask=None,
            route_cidr=None,
            flags=[],
            source_address=None,
            source_address_status="unavailable",
            mtu=None,
            matched_route_id=None,
            match_confidence="none",
            note=ROUTE_LOOKUP_NOTE,
        )
        if raw.status != "ok" or raw.parsed is None:
            explanation = {
                "no_route": "The kernel has no route for this destination.",
                "unsupported": "Route lookup is unavailable on this platform.",
            }.get(raw.status, "The route lookup failed.")
            return RouteLookupResult(**base, status=raw.status, match_explanation=explanation, message=raw.message)

        parsed = raw.parsed
        local_ips = {a.ip for i in (self._snapshot.interfaces if self._snapshot else []) for a in i.addresses}
        gateway = gateway_kind = gateway_scope = None
        if parsed.gateway:
            gateway, gateway_kind, gateway_scope, _ = parsers.classify_gateway(parsed.gateway)
            if gateway_kind == "ip" and gateway in local_ips:
                gateway_kind = "local"
        cidr = _route_get_cidr(parsed, family)
        matched, explanation = _match_route(
            self._snapshot.routes if self._snapshot else [], family, cidr, parsed, gateway
        )
        mtu_text = parsed.metrics.get("mtu", "")
        source = parsed.if_address.split("%")[0] if parsed.if_address else None
        base.update(
            interface_id=parsed.interface,
            gateway=gateway,
            gateway_kind=gateway_kind,
            gateway_scope=gateway_scope,
            route_destination=parsed.destination,
            route_mask=parsed.mask,
            route_cidr=cidr,
            flags=parsed.flags,
            source_address=source,
            source_address_status="available" if source else "unavailable",
            mtu=int(mtu_text) if mtu_text.isdigit() and int(mtu_text) > 0 else None,
            matched_route_id=matched.id if matched else None,
            match_confidence="exact" if matched else "none",
        )
        return RouteLookupResult(**base, status="ok", match_explanation=explanation, message=None)

    async def resolve_gateway(self, gateway_id: str) -> GatewayResolveResponse:
        snapshot = self.require_snapshot()
        gateway = next((g for g in snapshot.gateways if g.id == gateway_id), None)
        if gateway is None:
            raise ApiProblem(404, "unknown_gateway", "That gateway is not in the current snapshot.", "gateway_id")
        if gateway.mac_status == "not_applicable" or gateway.interface_id is None:
            return GatewayResolveResponse(
                gateway_id=gateway_id,
                icmp_result="not_attempted",
                rtt_ms=None,
                gateway=gateway,
                message="This gateway is reached through an interface without link-layer addresses, so there is no MAC to resolve.",
            )
        outcome = await asyncio.to_thread(
            self.prober.probe, gateway.ip, gateway.interface_id, self.settings.discovery_timeout_ms
        )
        await self.collect(neighbors=True)
        updated = next((g for g in self.require_snapshot().gateways if g.id == gateway_id), None)
        if updated is not None and updated.mac:
            message = f"The neighbor cache now associates {updated.ip} with {updated.mac}."
        elif outcome.result == "responded":
            message = "The gateway replied, but no link-layer address appeared in the neighbor cache."
        elif outcome.result == "did_not_respond":
            message = "No ICMP reply (the gateway may ignore pings) and no neighbor-cache association yet."
        else:
            message = f"The reachability check could not run: {outcome.message or 'unknown error'}."
        return GatewayResolveResponse(
            gateway_id=gateway_id, icmp_result=outcome.result, rtt_ms=outcome.rtt_ms, gateway=updated, message=message
        )

    def diagnostics_report(self, include_raw: bool) -> DiagnosticsResponse:
        commands = []
        if self.diagnostics is not None:
            for record in self.diagnostics.latest_by_command():
                commands.append(
                    CommandDiagnostic(
                        command=" ".join([record.name, *record.args]),
                        status=record.status,
                        returncode=record.returncode,
                        duration_ms=record.duration_ms,
                        started_at=record.started_at,
                        stdout=record.stdout if include_raw else None,
                        stderr=record.stderr if include_raw else None,
                    )
                )
        return DiagnosticsResponse(
            debug_enabled=self.settings.debug,
            privacy_note=(
                "Raw command output may contain MAC addresses, IP addresses and network names. It is kept in memory "
                "only, never logged or sent anywhere, and is returned only when NETWORK_EXPLORER_DEBUG=1."
            ),
            features=self.feature_statuses(),
            commands=commands,
        )

    # -- discovery hooks -------------------------------------------------------------------

    async def _on_discovery_update(self, job: DiscoveryJob) -> None:
        await self._broadcast("discovery", job)

    async def _discovery_refresh(self) -> None:
        await self.collect(core=True)

    async def _on_discovery_finished(
        self, job: DiscoveryJob, target: ValidatedTarget, unchanged: bool
    ) -> dict[str, str]:
        """Associate MACs and record results, but only while still attached to the scanned network."""
        if not unchanged:
            return {}
        await self.collect(neighbors=True)
        snapshot = self.require_snapshot()
        if identity_change(target.identity, network_identity(snapshot, target.interface_id, target.parent)):
            logger.info("discovery job %s: network changed after the scan; results not attributed", job.id)
            return {}
        interface_id = target.interface_id
        macs = {
            n.ip: n.mac for n in snapshot.neighbors if n.interface_id == interface_id and n.mac and n.family == "ipv4"
        }
        responded = {r.ip for r in job.results if r.result == "responded"}
        results = [r.model_copy(update={"mac": macs.get(r.ip)}) if r.ip in responded else r for r in job.results]
        self.device_store.record_probe_results(snapshot, interface_id, results, job.id, network=target.context)
        async with self._collect_lock:
            await self._rebuild()
        return {ip: mac for ip, mac in macs.items() if ip in responded}


def _drop_one(queue: asyncio.Queue[str]) -> None:
    """Make room in a slow client's queue, dropping the oldest non-``state`` event first.

    ``state`` events carry full data; losing one would leave the client on old data. (The client
    also refetches when it notices a revision gap.)"""
    items: list[str] = []
    while not queue.empty():
        items.append(queue.get_nowait())
    victim = next((i for i, m in enumerate(items) if not m.startswith('{"event_type": "state"')), 0)
    if items:
        items.pop(victim)
    for item in items:
        queue.put_nowait(item)


def _route_get_cidr(parsed: parsers.ParsedRouteGet, family: str) -> str | None:
    destination = parsed.destination
    if not destination:
        return None
    if destination == "default":
        return "0.0.0.0/0" if family == "ipv4" else "::/0"
    address_text, _ = parsers.split_zone(destination)
    address = parsers.parse_ip(address_text)
    if address is None:
        return None
    full = 32 if family == "ipv4" else 128
    prefix: int | None = None
    if parsed.mask and parsed.mask != "default":
        prefix = (
            parsers.netmask_to_prefix(parsed.mask) if family == "ipv4" else parsers.ipv6_mask_to_prefix(parsed.mask)
        )
    elif "HOST" in parsed.flags:
        prefix = full
    if prefix is None:
        return None
    if prefix == full:
        return str(address)
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


def _match_route(
    routes: list[RouteInfo], family: str, cidr: str | None, parsed: parsers.ParsedRouteGet, gateway: str | None
) -> tuple[RouteInfo | None, str]:
    if cidr is None:
        return None, "The kernel's answer did not include enough detail to match a routing-table row."
    candidates = [
        r for r in routes if r.family == family and r.destination == cidr and r.interface_id == parsed.interface
    ]
    if cidr.endswith("/0"):
        selected = [r for r in candidates if r.is_selected_default]
        if selected:
            return selected[0], "Matched the kernel-selected default route."
        candidates = [r for r in candidates if gateway is None or r.gateway == gateway]
    if not candidates:
        return None, "No routing-table row matched exactly; the kernel's answer is shown as reported."
    unscoped = [r for r in candidates if not r.is_scoped]
    if len(candidates) == 1 or len(unscoped) == 1:
        match = candidates[0] if len(candidates) == 1 else unscoped[0]
        return match, f"Matched routing-table row {match.destination_raw} via {match.interface_id}."
    return None, "Several routing-table rows match; none is highlighted to avoid guessing."
