"""Opt-in, bounded IPv4 discovery of the user's own local network.

Safety rules enforced here (never only in the UI):

* the target must be IPv4, inside an allowed private range (RFC 1918 in live mode), no larger
  than 256 addresses, and contained in a subnet currently assigned to the chosen interface
  that the routing table says is on-link;
* only Wi-Fi and Ethernet interfaces qualify (an allow-list): tunnels, VPN/overlay adapters,
  bridges and other virtual or unrecognized interfaces are rejected, as are down interfaces;
* interface and route data must be current (not failing or stale);
* only one job runs at a time, with bounded concurrency, a global probe-rate cap, a per-probe
  timeout and cancellation;
* interface/route data is re-collected right before probing and every few seconds while the
  job runs; eligibility and the network's identity (this Mac's address and MAC, the gateway's
  address and MAC, the SSID) are re-checked, so moving to another network - even one that
  reuses the same subnet - cancels the job and its results are not attributed to it.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.collectors.base import Prober
from app.collectors.fixture import DEMO_NETWORKS
from app.collectors.parsers import RFC1918_NETWORKS
from app.devices import network_context
from app.models import (
    DiscoveryJob,
    DiscoveryLimits,
    DiscoveryProbeResult,
    DiscoveryTargetOption,
    EligibleSubnet,
    EligibleSubnetsResponse,
    IneligibleNote,
    InterfaceInfo,
    NetworkSnapshot,
)

logger = logging.getLogger(__name__)

MAX_ADDRESSES = 256
MAX_TARGET_OPTIONS = 16


class DiscoveryError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.field = field


ALLOWED_INTERFACE_KINDS = frozenset({"wifi", "ethernet"})


@dataclass(frozen=True)
class DiscoveryPolicy:
    allowed_networks: tuple[ipaddress.IPv4Network, ...]
    allowed_description: str
    allow_tunnels: bool = False
    max_addresses: int = MAX_ADDRESSES
    allowed_kinds: frozenset[str] = ALLOWED_INTERFACE_KINDS


LIVE_POLICY = DiscoveryPolicy(RFC1918_NETWORKS, "private RFC 1918 IPv4 ranges (10/8, 172.16/12, 192.168/16)")
# Demo data uses documentation ranges, which are not RFC 1918. They are eligible only in
# fixture mode, where the prober is simulated and never sends packets.
FIXTURE_POLICY = DiscoveryPolicy(DEMO_NETWORKS, "the demo documentation ranges (simulated, no packets sent)")


@dataclass(frozen=True)
class NetworkIdentity:
    """What identifies the attached network, beyond its (often reused) subnet."""

    self_ips: tuple[str, ...]
    interface_mac: str | None
    gateways: tuple[tuple[str, str | None], ...]
    ssid: str | None


def network_identity(snapshot: NetworkSnapshot, interface_id: str, parent: ipaddress.IPv4Network) -> NetworkIdentity:
    iface = next((i for i in snapshot.interfaces if i.id == interface_id), None)
    self_ips = tuple(
        sorted(
            a.ip
            for a in (iface.addresses if iface else [])
            if a.family == "ipv4" and ipaddress.IPv4Address(a.ip) in parent
        )
    )
    gateways = tuple(
        sorted((g.ip, g.mac) for g in snapshot.gateways if g.family == "ipv4" and g.interface_id == interface_id)
    )
    wifi = next((w for w in snapshot.wifi_associations if w.interface_id == interface_id), None)
    return NetworkIdentity(
        self_ips=self_ips,
        interface_mac=iface.current_mac if iface else None,
        gateways=gateways,
        ssid=wifi.ssid if wifi else None,
    )


def identity_change(before: NetworkIdentity, after: NetworkIdentity) -> str | None:
    """Describe how the attached network changed, or None. Unknown values never count as a change,
    and BSSID changes are ignored because roaming between access points of one network is normal."""
    if before.self_ips != after.self_ips:
        return "this Mac's address on the subnet changed"
    if before.interface_mac and after.interface_mac and before.interface_mac != after.interface_mac:
        return "the interface's MAC address changed (private Wi-Fi addresses differ per network)"
    before_gateways, after_gateways = dict(before.gateways), dict(after.gateways)
    if set(before_gateways) != set(after_gateways):
        return "the default gateway changed"
    for ip, mac in before_gateways.items():
        if mac and after_gateways.get(ip) and after_gateways[ip] != mac:
            return "the default gateway's MAC address changed"
    if before.ssid and after.ssid and before.ssid != after.ssid:
        return "the Wi-Fi network (SSID) changed"
    return None


@dataclass
class ValidatedTarget:
    interface_id: str
    network: ipaddress.IPv4Network
    parent: ipaddress.IPv4Network
    targets: list[str]
    identity: NetworkIdentity
    context: str | None


def _ipv4_parents(iface: InterfaceInfo) -> list[ipaddress.IPv4Network]:
    parents = []
    for address in iface.addresses:
        if (
            address.family == "ipv4"
            and address.network
            and address.prefix_length is not None
            and address.prefix_length <= 30
        ):
            network = ipaddress.IPv4Network(address.network)
            if network not in parents:  # several addresses can share one subnet
                parents.append(network)
    return parents


def _self_ips(iface: InterfaceInfo) -> set[str]:
    return {a.ip for a in iface.addresses if a.family == "ipv4"}


def _has_on_link_route(snapshot: NetworkSnapshot, interface_id: str, network: ipaddress.IPv4Network) -> bool:
    return any(
        r.family == "ipv4"
        and r.interface_id == interface_id
        and not r.is_default
        and r.is_on_link
        and r.destination == str(network)
        for r in snapshot.routes
    )


def target_addresses(network: ipaddress.IPv4Network, parent: ipaddress.IPv4Network, self_ips: set[str]) -> list[str]:
    """Addresses to probe: the range minus the parent's network/broadcast and our own IPs."""
    excluded = {parent.network_address, parent.broadcast_address} if parent.prefixlen <= 30 else set()
    return [str(ip) for ip in network if ip not in excluded and str(ip) not in self_ips]


def require_current_data(snapshot: NetworkSnapshot) -> None:
    """Refuse to act on interface/route data that is failing or stale (last good data is kept for display)."""
    for status in snapshot.collection:
        if status.feature in ("interfaces", "routes_ipv4") and status.state not in ("ok", "partial"):
            raise DiscoveryError(
                "stale_data",
                f"{status.label} is {status.state}, so the network state is not current. Discovery is unavailable until it recovers.",
                503,
            )


def _kind_problem(iface: InterfaceInfo, policy: DiscoveryPolicy) -> tuple[str, str] | None:
    if iface.kind == "loopback":
        return "interface_ineligible", "The loopback interface cannot be used for discovery."
    if iface.kind == "tunnel":
        if policy.allow_tunnels:
            return None
        return "tunnel_excluded", "VPN and tunnel interfaces are excluded from discovery."
    if iface.kind not in policy.allowed_kinds:
        return (
            "interface_ineligible",
            f"Discovery runs only on Wi-Fi and Ethernet interfaces; {iface.id} is classified as "
            f"'{iface.kind}' (virtual, bridge, overlay-VPN and unrecognized adapters are excluded).",
        )
    return None


def validate_discovery_request(
    snapshot: NetworkSnapshot | None, interface_id: str, cidr: str, policy: DiscoveryPolicy
) -> ValidatedTarget:
    if snapshot is None:
        raise DiscoveryError("not_ready", "No network snapshot is available yet.", 503)
    try:
        network = ipaddress.ip_network(cidr.strip(), strict=True)
    except ValueError:
        raise DiscoveryError(
            "invalid_cidr", f"{cidr!r} is not a network in CIDR notation with the host bits cleared.", field="cidr"
        ) from None
    if not isinstance(network, ipaddress.IPv4Network):
        raise DiscoveryError("ipv6_not_supported", "Active discovery supports IPv4 ranges only.", field="cidr")
    if network.is_loopback or network.is_multicast or network.is_link_local or network.is_unspecified:
        raise DiscoveryError(
            "not_private", "Loopback, multicast, link-local and unspecified ranges cannot be scanned.", field="cidr"
        )
    if not any(network.subnet_of(allowed) for allowed in policy.allowed_networks):
        raise DiscoveryError("not_private", f"Only {policy.allowed_description} can be scanned.", field="cidr")
    if network.num_addresses > policy.max_addresses:
        raise DiscoveryError(
            "too_large",
            f"{network} has {network.num_addresses} addresses; the limit is {policy.max_addresses}. "
            "Choose a /24 or smaller subsection of the connected subnet.",
            field="cidr",
        )

    iface = next((i for i in snapshot.interfaces if i.id == interface_id), None)
    if iface is None:
        raise DiscoveryError(
            "unknown_interface", f"Interface {interface_id!r} is not currently present.", field="interface_id"
        )
    problem = _kind_problem(iface, policy)
    if problem is not None:
        raise DiscoveryError(problem[0], problem[1], field="interface_id")
    if not iface.admin_up or iface.link_active is False:
        raise DiscoveryError("interface_down", f"{iface.id} is not up.", field="interface_id")

    parent = next((p for p in _ipv4_parents(iface) if network.subnet_of(p)), None)
    if parent is None:
        raise DiscoveryError(
            "not_assigned", f"{network} is not inside a subnet currently assigned to {iface.id}.", field="cidr"
        )
    if not _has_on_link_route(snapshot, iface.id, parent):
        raise DiscoveryError(
            "not_on_link", f"The routing table has no on-link route for {parent} on {iface.id}.", field="cidr"
        )
    require_current_data(snapshot)
    targets = target_addresses(network, parent, _self_ips(iface))
    if not targets:
        raise DiscoveryError("empty_range", f"{network} contains no addresses to probe.", field="cidr")
    return ValidatedTarget(
        interface_id=iface.id,
        network=network,
        parent=parent,
        targets=targets,
        identity=network_identity(snapshot, iface.id, parent),
        context=network_context(snapshot, iface.id),
    )


def eligible_subnets(
    snapshot: NetworkSnapshot | None, policy: DiscoveryPolicy, is_demo: bool
) -> EligibleSubnetsResponse:
    subnets: list[EligibleSubnet] = []
    notes: list[IneligibleNote] = []
    if snapshot is None:
        return EligibleSubnetsResponse(subnets=[], ineligible=[], max_addresses=policy.max_addresses, is_demo=is_demo)
    try:
        require_current_data(snapshot)
    except DiscoveryError as exc:
        notes.append(IneligibleNote(interface_id="*", reason=exc.message))
        return EligibleSubnetsResponse(
            subnets=[], ineligible=notes, max_addresses=policy.max_addresses, is_demo=is_demo
        )
    gateway_ips = {(g.interface_id, g.ip) for g in snapshot.gateways if g.family == "ipv4"}
    for iface in snapshot.interfaces:
        parents = _ipv4_parents(iface)
        if iface.kind == "loopback" or not parents:
            continue
        problem = _kind_problem(iface, policy)
        if problem is not None:
            reason = "VPN/tunnel interfaces are excluded by default." if problem[0] == "tunnel_excluded" else problem[1]
            notes.append(IneligibleNote(interface_id=iface.id, reason=reason))
            continue
        if not iface.admin_up or iface.link_active is False:
            notes.append(IneligibleNote(interface_id=iface.id, reason="Interface is not up."))
            continue
        self_ips = _self_ips(iface)
        for parent in parents:
            if not any(parent.subnet_of(allowed) for allowed in policy.allowed_networks):
                notes.append(
                    IneligibleNote(interface_id=iface.id, reason=f"{parent} is outside {policy.allowed_description}.")
                )
                continue
            if not _has_on_link_route(snapshot, iface.id, parent):
                notes.append(IneligibleNote(interface_id=iface.id, reason=f"No on-link route for {parent}."))
                continue
            self_ip = next((ip for ip in self_ips if ipaddress.IPv4Address(ip) in parent), "")
            gateway = next(
                (ip for (if_id, ip) in gateway_ips if if_id == iface.id and ipaddress.IPv4Address(ip) in parent), None
            )
            subnets.append(
                EligibleSubnet(
                    interface_id=iface.id,
                    interface_display_name=iface.display_name,
                    network=str(parent),
                    address_count=parent.num_addresses,
                    self_ip=self_ip,
                    within_limit=parent.num_addresses <= policy.max_addresses,
                    targets=_target_options(parent, self_ips, self_ip, gateway, policy.max_addresses),
                )
            )
    return EligibleSubnetsResponse(
        subnets=subnets, ineligible=notes, max_addresses=policy.max_addresses, is_demo=is_demo
    )


def _target_options(
    parent: ipaddress.IPv4Network, self_ips: set[str], self_ip: str, gateway: str | None, max_addresses: int
) -> list[DiscoveryTargetOption]:
    if parent.num_addresses <= max_addresses:
        candidates = [parent]
    else:
        new_prefix = 24 if parent.prefixlen < 24 else parent.prefixlen
        priority: list[ipaddress.IPv4Network] = []
        for anchor in (self_ip, gateway):
            if anchor:
                block = ipaddress.IPv4Network(f"{anchor}/{new_prefix}", strict=False)
                if block not in priority:
                    priority.append(block)
        rest = []
        for block in parent.subnets(new_prefix=new_prefix):
            if len(priority) + len(rest) >= MAX_TARGET_OPTIONS:
                break
            if block not in priority:
                rest.append(block)
        candidates = priority + rest
    options = []
    for block in candidates:
        contains_self = bool(self_ip) and ipaddress.IPv4Address(self_ip) in block
        contains_gateway = gateway is not None and ipaddress.IPv4Address(gateway) in block
        notes = [n for n, flag in (("this Mac", contains_self), ("the default gateway", contains_gateway)) if flag]
        label = str(block) + (f" (contains {' and '.join(notes)})" if notes else "")
        options.append(
            DiscoveryTargetOption(
                cidr=str(block),
                address_count=block.num_addresses,
                probe_count=len(target_addresses(block, parent, self_ips)),
                contains_self=contains_self,
                contains_gateway=contains_gateway,
                label=label,
            )
        )
    return options


# --------------------------------------------------------------------------------------
# Job execution
# --------------------------------------------------------------------------------------


class RateLimiter:
    """Global probe-rate cap shared by all workers of a job."""

    def __init__(self, rate_per_second: float):
        self.interval = 1.0 / rate_per_second if rate_per_second > 0 else 0.0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + self.interval
        delay = slot - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)


@dataclass
class _Job:
    id: str
    interface_id: str
    cidr: str
    created_at: datetime
    target: ValidatedTarget
    results: dict[str, DiscoveryProbeResult]
    state: str = "idle"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_reason: str | None = None
    errors: list[str] = field(default_factory=list)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


class DiscoveryManager:
    def __init__(
        self,
        *,
        prober: Prober,
        policy: DiscoveryPolicy,
        snapshot_provider: Callable[[], NetworkSnapshot | None],
        on_update: Callable[[DiscoveryJob], Awaitable[None]],
        on_finished: Callable[[DiscoveryJob, ValidatedTarget, bool], Awaitable[dict[str, str]]],
        refresh: Callable[[], Awaitable[object]] | None = None,
        concurrency: int = 8,
        rate_per_second: float = 20.0,
        timeout_ms: int = 1000,
        revalidate_seconds: float = 2.0,
        refresh_seconds: float = 4.0,
        progress_interval: float = 0.25,
    ):
        self.prober = prober
        self.refresh = refresh
        self.refresh_seconds = refresh_seconds
        self.policy = policy
        self.snapshot_provider = snapshot_provider
        self.on_update = on_update
        self.on_finished = on_finished
        self.concurrency = concurrency
        self.rate_per_second = rate_per_second
        self.timeout_ms = timeout_ms
        self.revalidate_seconds = revalidate_seconds
        self.progress_interval = progress_interval
        self._jobs: OrderedDict[str, _Job] = OrderedDict()
        self._active: _Job | None = None
        self._start_lock = asyncio.Lock()

    @property
    def is_active(self) -> bool:
        return self._active is not None and self._active.state in ("idle", "running")

    @property
    def limits(self) -> DiscoveryLimits:
        return DiscoveryLimits(
            concurrency=self.concurrency,
            rate_per_second=self.rate_per_second,
            timeout_ms=self.timeout_ms,
            max_addresses=self.policy.max_addresses,
        )

    def eligible(self, is_demo: bool) -> EligibleSubnetsResponse:
        return eligible_subnets(self.snapshot_provider(), self.policy, is_demo)

    async def start(self, interface_id: str, cidr: str) -> DiscoveryJob:
        async with self._start_lock:
            if self._active is not None and self._active.state in ("idle", "running"):
                raise DiscoveryError(
                    "job_running", "A discovery job is already running. Cancel it or wait for it to finish.", 409
                )
            target = validate_discovery_request(self.snapshot_provider(), interface_id, cidr, self.policy)
            job = _Job(
                id=uuid.uuid4().hex[:12],
                interface_id=target.interface_id,
                cidr=str(target.network),
                created_at=datetime.now(UTC),
                target=target,
                results={
                    ip: DiscoveryProbeResult(
                        ip=ip, result="not_attempted", rtt_ms=None, probed_at=None, message=None, mac=None
                    )
                    for ip in target.targets
                },
            )
            self._jobs[job.id] = job
            while len(self._jobs) > 10:
                self._jobs.popitem(last=False)
            self._active = job
            job.task = asyncio.create_task(self._run(job))
            logger.info("discovery job %s started (%d targets)", job.id, len(target.targets))
            return self.to_model(job, include_results=False)

    async def cancel(self, job_id: str, reason: str = "Cancelled by user.") -> DiscoveryJob:
        job = self._jobs.get(job_id)
        if job is None:
            raise DiscoveryError("unknown_job", f"No discovery job with id {job_id!r}.", 404)
        if job.state in ("idle", "running"):
            job.cancel_reason = job.cancel_reason or reason
            job.cancel_event.set()
            if job.task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(job.task), timeout=self.timeout_ms / 1000 + 5)
                except (TimeoutError, asyncio.CancelledError):
                    pass
        return self.to_model(job, include_results=True)

    def get(self, job_id: str) -> DiscoveryJob:
        job = self._jobs.get(job_id)
        if job is None:
            raise DiscoveryError("unknown_job", f"No discovery job with id {job_id!r}.", 404)
        return self.to_model(job, include_results=True)

    def latest(self) -> DiscoveryJob | None:
        job = self._active or (next(reversed(self._jobs.values())) if self._jobs else None)
        return self.to_model(job, include_results=job.state not in ("idle", "running")) if job else None

    def _problem(self, job: _Job) -> str | None:
        """Why the job may no longer run against the current snapshot, or None."""
        try:
            current = validate_discovery_request(self.snapshot_provider(), job.interface_id, job.cidr, self.policy)
        except DiscoveryError as exc:
            prefix = "Stopped" if exc.code in ("stale_data", "not_ready") else "Network changed"
            return f"{prefix}: {exc.message}"
        change = identity_change(job.target.identity, current.identity)
        return f"Network changed: {change}." if change else None

    async def revalidate_active(self) -> None:
        job = self._active
        if job is None or job.state not in ("idle", "running") or job.cancel_event.is_set():
            return
        problem = self._problem(job)
        if problem:
            job.cancel_reason = job.cancel_reason or problem
            job.cancel_event.set()

    async def _refresh(self) -> None:
        if self.refresh is not None:
            try:
                await self.refresh()
            except Exception:  # noqa: BLE001 - a failed refresh shows up as stale data on revalidation
                logger.warning("discovery could not refresh network state")

    async def shutdown(self) -> None:
        job = self._active
        if job is not None and job.task is not None and not job.task.done():
            job.cancel_reason = "Server shutting down."
            job.cancel_event.set()
            job.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job.task

    def to_model(self, job: _Job, include_results: bool) -> DiscoveryJob:
        results = list(job.results.values())
        counts = {"responded": 0, "did_not_respond": 0, "error": 0, "not_attempted": 0}
        for result in results:
            counts[result.result] += 1
        return DiscoveryJob(
            id=job.id,
            interface_id=job.interface_id,
            cidr=job.cidr,
            state=job.state,  # type: ignore[arg-type]
            is_simulated=self.prober.is_simulated,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
            total=len(results),
            completed=len(results) - counts["not_attempted"],
            responded=counts["responded"],
            did_not_respond=counts["did_not_respond"],
            errors=counts["error"],
            not_attempted=counts["not_attempted"],
            cancel_reason=job.cancel_reason,
            error_summary=job.errors[:10],
            limits=self.limits,
            results_included=include_results,
            results=results if include_results else [],
        )

    async def _run(self, job: _Job) -> None:
        # Re-collect interfaces/routes and revalidate immediately before the first probe.
        await self._refresh()
        problem = self._problem(job)
        if problem:
            job.state = "failed"
            job.errors.append(problem)
            job.finished_at = datetime.now(UTC)
            await self._publish(job, final=True)
            return

        job.state = "running"
        job.started_at = datetime.now(UTC)
        await self._publish(job)
        queue: deque[str] = deque(job.target.targets)
        limiter = RateLimiter(self.rate_per_second)
        last_progress = 0.0

        async def worker() -> None:
            nonlocal last_progress
            while queue and not job.cancel_event.is_set():
                ip = queue.popleft()
                await limiter.acquire()
                if job.cancel_event.is_set():
                    break
                try:
                    outcome = await asyncio.to_thread(self.prober.probe, ip, job.interface_id, self.timeout_ms)
                    result, rtt, message = outcome.result, outcome.rtt_ms, outcome.message
                except Exception as exc:  # noqa: BLE001 - one bad probe must not stop the job
                    result, rtt, message = "error", None, type(exc).__name__
                if result == "error" and message and len(job.errors) < 10:
                    job.errors.append(f"{ip}: {message}")
                job.results[ip] = DiscoveryProbeResult(
                    ip=ip, result=result, rtt_ms=rtt, probed_at=datetime.now(UTC), message=message, mac=None
                )
                now = time.monotonic()
                if now - last_progress >= self.progress_interval:
                    last_progress = now
                    await self._publish(job)

        workers = [asyncio.create_task(worker()) for _ in range(max(1, self.concurrency))]
        try:
            pending = set(workers)
            last_refresh = time.monotonic()
            while pending:
                _, pending = await asyncio.wait(pending, timeout=self.revalidate_seconds)
                if pending and not job.cancel_event.is_set():
                    if time.monotonic() - last_refresh >= self.refresh_seconds:
                        last_refresh = time.monotonic()
                        await self._refresh()
                    await self.revalidate_active()
            for task in workers:
                if task.exception() is not None:
                    job.errors.append(f"worker error: {type(task.exception()).__name__}")
        except asyncio.CancelledError:
            job.cancel_event.set()
            for task in workers:
                task.cancel()
            raise
        finally:
            job.finished_at = datetime.now(UTC)
            if job.cancel_event.is_set():
                job.state = "cancelled"
            else:
                job.state = "completed"

        try:
            # Results are attributed only if this is still the network that was scanned.
            unchanged = self._problem(job) is None
            if not unchanged:
                logger.info("discovery job %s: network changed; results will not be attributed", job.id)
            macs = await self.on_finished(self.to_model(job, include_results=True), job.target, unchanged)
            for ip, mac in macs.items():
                existing = job.results.get(ip)
                if existing is not None and existing.result == "responded":
                    job.results[ip] = existing.model_copy(update={"mac": mac})
        except Exception:
            logger.exception("discovery post-processing failed")
        logger.info("discovery job %s finished: %s", job.id, job.state)
        await self._publish(job, final=True)

    async def _publish(self, job: _Job, final: bool = False) -> None:
        try:
            await self.on_update(self.to_model(job, include_results=final))
        except Exception:
            logger.exception("failed to publish discovery update")
