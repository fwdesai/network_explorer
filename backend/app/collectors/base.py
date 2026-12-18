"""Collector interfaces.

A collector turns OS state into parsed, OS-neutral records. Only a macOS implementation
exists today (``collectors/macos.py``); another platform would implement the same protocol
and reuse the snapshot, graph, discovery and API layers unchanged.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from app.collectors.parsers import (
    ArpExpiry,
    HardwarePort,
    IpconfigSummary,
    ParsedArpEntry,
    ParsedInterface,
    ParsedNdpEntry,
    ParsedRoute,
    ParsedRouteGet,
    PingOutcome,
    ProfilerWifi,
)
from app.models import ErrorKind, HostInfo

# Feature keys and the human labels shown in the UI.
FEATURE_LABELS: dict[str, str] = {
    "interfaces": "Interfaces (ifconfig)",
    "hardware_ports": "Hardware ports (networksetup)",
    "routes_ipv4": "IPv4 routes (netstat)",
    "routes_ipv6": "IPv6 routes (netstat)",
    "default_route": "Default route lookup (route get)",
    "neighbors_ipv4": "IPv4 neighbors (arp)",
    "neighbors_ipv6": "IPv6 neighbors (ndp)",
    "wifi": "Wi-Fi association (ipconfig, system_profiler)",
}
CORE_FEATURES = ("interfaces", "hardware_ports", "routes_ipv4", "routes_ipv6", "default_route")
NEIGHBOR_FEATURES = ("neighbors_ipv4", "neighbors_ipv6")
WIFI_FEATURES = ("wifi",)


@dataclass
class FeatureResult:
    feature: str
    ok: bool
    error_kind: ErrorKind | None = None
    message: str | None = None
    issue_count: int = 0

    @property
    def partial(self) -> bool:
        return self.ok and self.issue_count > 0


@dataclass
class CoreCollection:
    collected_at: datetime
    interfaces: list[ParsedInterface] | None = None
    hardware_ports: list[HardwarePort] | None = None
    routes_v4: list[ParsedRoute] | None = None
    routes_v6: list[ParsedRoute] | None = None
    default_v4: ParsedRouteGet | None = None
    default_v6: ParsedRouteGet | None = None
    features: dict[str, FeatureResult] = field(default_factory=dict)


@dataclass
class NeighborCollection:
    collected_at: datetime
    arp: list[ParsedArpEntry] | None = None
    arp_expiry: list[ArpExpiry] | None = None
    ndp: list[ParsedNdpEntry] | None = None
    features: dict[str, FeatureResult] = field(default_factory=dict)


@dataclass
class WifiCollection:
    collected_at: datetime
    summaries: dict[str, IpconfigSummary] = field(default_factory=dict)
    profiler: dict[str, ProfilerWifi] | None = None
    profiler_error: str | None = None
    summary_errors: dict[str, str] = field(default_factory=dict)
    features: dict[str, FeatureResult] = field(default_factory=dict)


@dataclass
class RouteLookupRaw:
    status: Literal["ok", "no_route", "error", "unsupported"]
    parsed: ParsedRouteGet | None
    message: str | None = None


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class NetworkCollector(Protocol):
    is_demo: bool
    platform_supported: bool

    def host_info(self) -> HostInfo: ...

    def collect_core(self) -> CoreCollection: ...

    def collect_neighbors(self) -> NeighborCollection: ...

    def collect_wifi(self, interfaces: list[str]) -> WifiCollection: ...

    def lookup_route(self, address: IPAddress, zone: str | None) -> RouteLookupRaw: ...


class Prober(Protocol):
    """Single reachability check. Implementations must send at most one probe per call."""

    is_simulated: bool

    def probe(self, ip: str, interface_id: str, timeout_ms: int) -> PingOutcome: ...
