"""In-memory device inventory derived from neighbor-cache and ICMP observations.

Identity is conservative: a device is keyed by interface + network context + MAC when a MAC
is known, otherwise by interface + network context + IP. The network context (the
interface's current subnet) keeps devices from different networks that reuse addresses
from being merged. Nothing is persisted; history lasts for the life of the process.
"""

from __future__ import annotations

import ipaddress
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.models import (
    DeviceAddress,
    DeviceInfo,
    DiscoveryProbeResult,
    IcmpObservation,
    NetworkSnapshot,
)

MAX_DEVICES = 2000
RESPONDED_WINDOW = timedelta(minutes=15)


def network_context(snapshot: NetworkSnapshot, interface_id: str | None) -> str | None:
    """The interface's current network: first routable IPv4 subnet, else IPv6 prefix."""
    iface = next((i for i in snapshot.interfaces if i.id == interface_id), None)
    if iface is None:
        return None
    for family in ("ipv4", "ipv6"):
        for address in iface.addresses:
            if address.family == family and address.scope_kind not in ("link", "host", "multicast") and address.network:
                return address.network
    return "link-local"


def _ip_sort_key(ip: str) -> tuple[int, int, int]:
    try:
        address = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return (9, 0, 0)
    link_local = 1 if address.is_link_local else 0
    return (address.version, link_local, int(address))


@dataclass
class _AddressRecord:
    ip: str
    family: str
    scope: str | None
    sources: set[str] = field(default_factory=set)
    neighbor_state: str | None = None
    in_cache: bool = False
    last_observed_at: datetime | None = None


@dataclass
class _DeviceRecord:
    key: str
    interface_id: str
    network: str | None
    mac: str | None
    first_observed_at: datetime
    last_observed_at: datetime
    addresses: dict[str, _AddressRecord] = field(default_factory=dict)
    sources: set[str] = field(default_factory=set)
    in_cache: bool = False
    ndp_router: bool = False
    last_icmp: IcmpObservation | None = None


def _belongs_to_interface(ip: str, networks: list) -> bool:
    """Neighbor addresses must sit in one of the interface's current subnets (link-local excepted)."""
    address = ipaddress.ip_address(ip)
    if address.is_link_local:
        return True
    return any(address.version == net.version and address in net for net in networks)


def _locally_administered(mac: str | None) -> bool | None:
    if mac is None:
        return None
    return bool(int(mac[0:2], 16) & 0x02)


class DeviceStore:
    def __init__(self) -> None:
        self._records: dict[str, _DeviceRecord] = {}
        self._lock = threading.Lock()

    # -- observations ----------------------------------------------------------------------

    def observe_snapshot(self, snapshot: NetworkSnapshot) -> None:
        kinds = {i.id: i.kind for i in snapshot.interfaces}
        contexts = {i.id: network_context(snapshot, i.id) for i in snapshot.interfaces}
        subnets = {
            i.id: [ipaddress.ip_network(a.network) for a in i.addresses if a.network and a.scope_kind != "link"]
            for i in snapshot.interfaces
        }
        with self._lock:
            for record in self._records.values():
                record.in_cache = False
                for address in record.addresses.values():
                    address.in_cache = False
            for neighbor in snapshot.neighbors:
                if neighbor.is_self or neighbor.is_multicast or neighbor.is_broadcast or neighbor.interface_id is None:
                    continue
                if neighbor.mac is None:
                    # An incomplete entry only means macOS tried to resolve the address and got no
                    # link-layer reply (pings to unused addresses create many). Not evidence of a device.
                    continue
                if kinds.get(neighbor.interface_id) in (None, "loopback"):
                    continue
                if not _belongs_to_interface(neighbor.ip, subnets.get(neighbor.interface_id, [])):
                    continue  # left over from a previous network: not evidence for the current one
                context = contexts.get(neighbor.interface_id)
                identity = f"mac:{neighbor.mac}" if neighbor.mac else f"ip:{neighbor.ip}"
                key = f"{neighbor.interface_id}|{context}|{identity}"
                record = self._records.get(key)
                if record is None:
                    record = _DeviceRecord(
                        key=key,
                        interface_id=neighbor.interface_id,
                        network=context,
                        mac=neighbor.mac,
                        first_observed_at=neighbor.observed_at,
                        last_observed_at=neighbor.observed_at,
                    )
                    self._records[key] = record
                record.last_observed_at = max(record.last_observed_at, neighbor.observed_at)
                record.in_cache = True
                record.sources.add(neighbor.source)
                record.ndp_router = record.ndp_router or neighbor.is_router
                address = record.addresses.get(neighbor.ip)
                if address is None:
                    address = _AddressRecord(ip=neighbor.ip, family=neighbor.family, scope=neighbor.scope)
                    record.addresses[neighbor.ip] = address
                address.sources.add(neighbor.source)
                address.neighbor_state = neighbor.state
                address.in_cache = True
                address.last_observed_at = neighbor.observed_at
            self._merge_ip_records()
            self._prune()

    def record_probe_results(
        self,
        snapshot: NetworkSnapshot,
        interface_id: str,
        results: list[DiscoveryProbeResult],
        job_id: str | None,
        network: str | None = None,
    ) -> None:
        """Record ICMP results. ``network`` is the network context captured when the job started."""
        context = network or network_context(snapshot, interface_id)
        with self._lock:
            for result in results:
                if result.result == "not_attempted" or result.probed_at is None:
                    continue
                record = self._find_by_ip(interface_id, context, result.ip)
                if record is None:
                    if result.result != "responded":
                        continue  # a non-response is not evidence that a device exists
                    record = _DeviceRecord(
                        key=f"{interface_id}|{context}|ip:{result.ip}",
                        interface_id=interface_id,
                        network=context,
                        mac=None,
                        first_observed_at=result.probed_at,
                        last_observed_at=result.probed_at,
                    )
                    self._records[record.key] = record
                record.last_icmp = IcmpObservation(
                    result=result.result,
                    ip=result.ip,
                    at=result.probed_at,
                    rtt_ms=result.rtt_ms,
                    job_id=job_id,
                    message=result.message,
                )
                if result.result == "responded":
                    record.last_observed_at = max(record.last_observed_at, result.probed_at)
                    record.sources.add("icmp")
                    family = "ipv4" if ":" not in result.ip else "ipv6"
                    address = record.addresses.setdefault(
                        result.ip, _AddressRecord(ip=result.ip, family=family, scope=None)
                    )
                    address.sources.add("icmp")
                    address.last_observed_at = result.probed_at
            self._merge_ip_records()
            self._prune()

    def _find_by_ip(self, interface_id: str, context: str | None, ip: str) -> _DeviceRecord | None:
        fallback = None
        for record in self._records.values():
            if record.interface_id == interface_id and record.network == context and ip in record.addresses:
                if record.mac is not None:
                    return record
                fallback = record
        if fallback is None:
            fallback = self._records.get(f"{interface_id}|{context}|ip:{ip}")
        return fallback

    def _merge_ip_records(self) -> None:
        """Fold IP-only records into a MAC record that now claims the same address."""
        claims: dict[tuple[str, str | None, str], _DeviceRecord] = {}
        for record in self._records.values():
            if record.mac is not None:
                for ip in record.addresses:
                    claims[(record.interface_id, record.network, ip)] = record
        for key in [k for k, r in self._records.items() if r.mac is None]:
            record = self._records[key]
            owner = next(
                (
                    claims[c]
                    for c in ((record.interface_id, record.network, ip) for ip in record.addresses)
                    if c in claims
                ),
                None,
            )
            if owner is None:
                continue
            owner.first_observed_at = min(owner.first_observed_at, record.first_observed_at)
            owner.last_observed_at = max(owner.last_observed_at, record.last_observed_at)
            owner.sources |= record.sources
            if record.last_icmp and (owner.last_icmp is None or record.last_icmp.at > owner.last_icmp.at):
                owner.last_icmp = record.last_icmp
            for ip, address in record.addresses.items():
                target = owner.addresses.setdefault(
                    ip, _AddressRecord(ip=ip, family=address.family, scope=address.scope)
                )
                target.sources |= address.sources
            del self._records[key]

    def _prune(self) -> None:
        if len(self._records) <= MAX_DEVICES:
            return
        ordered = sorted(self._records.values(), key=lambda r: r.last_observed_at)
        for record in ordered[: len(self._records) - MAX_DEVICES]:
            del self._records[record.key]

    # -- projection ------------------------------------------------------------------------

    def devices(self, snapshot: NetworkSnapshot, now: datetime) -> list[DeviceInfo]:
        gateway_ips = {(g.interface_id, g.ip) for g in snapshot.gateways}
        next_hops: dict[tuple[str | None, str], list[str]] = {}
        for route in snapshot.routes:
            if route.gateway_kind == "ip" and route.gateway and not route.is_default:
                next_hops.setdefault((route.interface_id, route.gateway), []).append(route.destination)
        contexts = {i.id: network_context(snapshot, i.id) for i in snapshot.interfaces}
        with self._lock:
            records = list(self._records.values())
        devices = [self._to_device(r, gateway_ips, next_hops, contexts, now) for r in records]
        devices.sort(
            key=lambda d: (
                d.interface_id or "",
                not d.in_current_network,
                _ip_sort_key(d.addresses[0].ip) if d.addresses else (9, 0, 0),
            )
        )
        return devices

    @staticmethod
    def _to_device(
        record: _DeviceRecord,
        gateway_ips: set[tuple[str | None, str]],
        next_hops: dict[tuple[str | None, str], list[str]],
        contexts: dict[str, str | None],
        now: datetime,
    ) -> DeviceInfo:
        ips = sorted(record.addresses, key=_ip_sort_key)
        roles: list[str] = []
        if any((record.interface_id, ip) in gateway_ips for ip in ips):
            roles.append("default_gateway")
        hop_destinations = [d for ip in ips for d in next_hops.get((record.interface_id, ip), [])]
        if hop_destinations:
            roles.append("route_next_hop")
        if record.ndp_router:
            roles.append("ipv6_router")

        if "default_gateway" in roles:
            label, confidence = "Default gateway", "high"
            basis = f"An address of this device is the next hop of a default route on {record.interface_id} (routing table)."
        elif hop_destinations:
            extra = f" (+{len(hop_destinations) - 1} more)" if len(hop_destinations) > 1 else ""
            label, confidence = f"Next hop for {hop_destinations[0]}{extra}", "high"
            basis = "The routing table forwards these destinations to this address."
        elif record.ndp_router:
            label, confidence = "IPv6 router", "medium"
            basis = "The IPv6 neighbor cache flags this neighbor as a router."
        else:
            label, confidence = "Observed device", "low"
            basis = "Identified only by observed addresses; name and device-type identification are not attempted."

        evidence: list[str] = []
        if record.sources & {"arp", "ndp"}:
            evidence.append("neighbor_cache")
        if "icmp" in record.sources:
            evidence.append("icmp_response")
        if "default_gateway" in roles or hop_destinations:
            evidence.append("system_route")

        icmp = record.last_icmp
        responded_recently = icmp is not None and icmp.result == "responded" and now - icmp.at <= RESPONDED_WINDOW
        if responded_recently:
            status = "responded_to_ping"
        elif record.in_cache:
            status = "observed_in_neighbor_cache"
        elif icmp is not None and icmp.result == "did_not_respond":
            status = "no_icmp_response"
        else:
            status = "not_recently_observed"

        return DeviceInfo(
            key=record.key,
            interface_id=record.interface_id,
            network=record.network,
            mac=record.mac,
            mac_locally_administered=_locally_administered(record.mac),
            addresses=[
                DeviceAddress(
                    ip=a.ip,
                    family=a.family,  # type: ignore[arg-type]
                    scope=a.scope,
                    sources=sorted(a.sources),  # type: ignore[arg-type]
                    neighbor_state=a.neighbor_state,
                    in_neighbor_cache=a.in_cache,
                    last_observed_at=a.last_observed_at or record.last_observed_at,
                )
                for a in (record.addresses[ip] for ip in ips)
            ],
            hostname=None,
            label=label,
            label_confidence=confidence,  # type: ignore[arg-type]
            label_basis=basis,
            roles=roles,  # type: ignore[arg-type]
            evidence=evidence,  # type: ignore[arg-type]
            sources=sorted(record.sources),  # type: ignore[arg-type]
            first_observed_at=record.first_observed_at,
            last_observed_at=record.last_observed_at,
            in_current_neighbor_cache=record.in_cache,
            in_current_network=contexts.get(record.interface_id) == record.network,
            observation_status=status,  # type: ignore[arg-type]
            last_icmp=icmp,
        )
