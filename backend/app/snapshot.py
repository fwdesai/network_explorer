"""Combine parsed collector output into the canonical ``NetworkSnapshot``.

This is where OS-level records become facts with explicit status: interface kinds are
classified conservatively, the kernel-selected default route is marked, gateways get a MAC
only when a neighbor-cache association exists, and missing data stays missing.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from app.collectors import parsers
from app.collectors.base import (
    CORE_FEATURES,
    NEIGHBOR_FEATURES,
    CoreCollection,
    FeatureResult,
    NeighborCollection,
    WifiCollection,
)
from app.models import (
    DataStatus,
    DataWarning,
    FeatureStatus,
    GatewayInfo,
    HostInfo,
    InterfaceAddress,
    InterfaceInfo,
    NeighborInfo,
    NetworkSnapshot,
    RouteInfo,
    WifiAssociation,
)

_TUNNEL_RE = re.compile(r"^(utun|ipsec|ppp|tun|tap|gif|stf|wg)\d*$")
_VIRTUAL_PREFIXES = {
    "awdl": "Apple Wireless Direct Link",
    "llw": "Low-latency WLAN",
    "bridge": "Bridge",
    "vlan": "VLAN",
    "bond": "Link aggregate",
    "ap": "Virtual Wi-Fi interface",
    "vmenet": "Virtual machine network",
    "vmnet": "Virtual machine network",
    "feth": "Virtual Ethernet pair",
    "pktap": "Packet tap",
}
_TUNNEL_NAMES = {
    "utun": "Tunnel",
    "ipsec": "IPsec tunnel",
    "ppp": "PPP link",
    "gif": "Generic tunnel",
    "stf": "6to4 tunnel",
    "wg": "WireGuard tunnel",
}
_ETHERNET_PORT_RE = re.compile(r"ethernet|\blan\b", re.IGNORECASE)


def _prefix_of(name: str) -> str:
    match = re.match(r"^[A-Za-z]+", name)
    return match.group(0).lower() if match else name


def classify_interface(
    iface: parsers.ParsedInterface, port: parsers.HardwarePort | None, wifi_devices: set[str]
) -> tuple[str, str]:
    """Return ``(kind, display_name)``. Unknown interfaces are ``other`` rather than guessed."""
    name = iface.name
    prefix = _prefix_of(name)
    flags = set(iface.flags)
    os_type = (iface.os_type or "").lower()
    if name in wifi_devices:
        return "wifi", port.name if port else "Wi-Fi"
    if "LOOPBACK" in flags or prefix == "lo":
        return "loopback", "Loopback"
    if _TUNNEL_RE.match(name) or "POINTOPOINT" in flags:
        return "tunnel", _TUNNEL_NAMES.get(prefix, "Tunnel")
    if prefix in _VIRTUAL_PREFIXES:
        return "virtual", port.name if port else _VIRTUAL_PREFIXES[prefix]
    if (port and _ETHERNET_PORT_RE.search(port.name)) or os_type in ("ethernet", "usb ethernet"):
        return "ethernet", port.name if port else "Ethernet"
    return "other", port.name if port else "Interface"


def _network_of(ip: str, prefix: int | None) -> str | None:
    if prefix is None:
        return None
    try:
        return str(ipaddress.ip_network(f"{ip}/{prefix}", strict=False))
    except ValueError:
        return None


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("|".join(parts).encode()).hexdigest()[:10]
    return f"{prefix}-{digest}"


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()


@dataclass
class _DefaultSelection:
    route: RouteInfo | None
    method: str  # route_get | route_get_unmatched | table_fallback | none | unknown


def build_snapshot(
    *,
    host: HostInfo,
    is_demo: bool,
    captured_at: datetime,
    core: CoreCollection | None,
    neighbors: NeighborCollection | None,
    wifi: WifiCollection | None,
    collection: list[FeatureStatus],
) -> NetworkSnapshot:
    warnings: list[DataWarning] = []
    ports = (core.hardware_ports if core else None) or []
    port_by_device = {p.device: p for p in ports if p.device}
    parsed_interfaces = (core.interfaces if core else None) or []
    wifi_devices = set(parsers.wifi_interface_names(ports, parsed_interfaces))
    index_to_name = {i.index: i.name for i in parsed_interfaces if i.index is not None}
    hardware_ports_failed = bool(
        core and core.features.get("hardware_ports") and not core.features["hardware_ports"].ok
    )

    interfaces = [
        _build_interface(i, port_by_device.get(i.name), wifi_devices, hardware_ports_failed) for i in parsed_interfaces
    ]
    iface_by_name = {i.id: i for i in interfaces}
    local_ips = {a.ip for i in interfaces for a in i.addresses}
    broadcasts = {a.broadcast for i in interfaces for a in i.addresses if a.broadcast}

    parsed_routes = []
    if core:
        parsed_routes = (core.routes_v4 or []) + (core.routes_v6 or [])
    routes = _build_routes(parsed_routes, index_to_name, local_ips)

    selections = {
        "ipv4": _select_default(
            routes, "ipv4", core.default_v4 if core else None, core is not None and core.routes_v4 is not None
        ),
        "ipv6": _select_default(
            routes, "ipv6", core.default_v6 if core else None, core is not None and core.routes_v6 is not None
        ),
    }
    for family, selection in selections.items():
        if selection.route is not None:
            selection.route.is_selected_default = True
            iface = iface_by_name.get(selection.route.interface_id or "")
            if iface is not None and family not in iface.default_route_families:
                iface.default_route_families.append(family)  # type: ignore[arg-type]
        label = "IPv4" if family == "ipv4" else "IPv6"
        if selection.method == "table_fallback":
            warnings.append(
                DataWarning(
                    code=f"default_route_{family}_derived",
                    message=f"The {label} default route was taken from the routing table because the kernel lookup was unavailable.",
                    feature="default_route",
                )
            )
        elif selection.method == "none":
            warnings.append(
                DataWarning(
                    code=f"no_default_route_{family}",
                    message=f"No unscoped {label} default route: {label} traffic to other networks has no default next hop.",
                    feature="default_route",
                    severity="warning" if family == "ipv4" else "info",
                )
            )
        elif selection.method == "route_get_unmatched":
            warnings.append(
                DataWarning(
                    code=f"default_route_{family}_unmatched",
                    message=f"The kernel reported an {label} default route that could not be matched to a routing-table row.",
                    feature="default_route",
                )
            )

    neighbor_infos = _build_neighbors(neighbors, local_ips, broadcasts)
    neighbor_failed = {
        f: bool(neighbors and neighbors.features.get(f) and not neighbors.features[f].ok) for f in NEIGHBOR_FEATURES
    }
    gateways = _build_gateways(routes, iface_by_name, neighbors, neighbor_failed)

    wifi_associations = [_build_wifi(i, wifi) for i in interfaces if i.kind == "wifi"]

    for iface in interfaces:
        routable = any(a.scope_kind not in ("link", "host", "multicast") for a in iface.addresses)
        iface.is_significant = bool(
            iface.default_route_families
            or (routable and iface.kind != "loopback")
            or iface.kind == "wifi"
            or (iface.kind == "ethernet" and iface.link_active)
        )

    warnings = _feature_warnings(core, neighbors, wifi) + warnings
    return NetworkSnapshot(
        captured_at=captured_at,
        is_demo=is_demo,
        host=host,
        interfaces=interfaces,
        routes=routes,
        gateways=gateways,
        neighbors=neighbor_infos,
        wifi_associations=wifi_associations,
        warnings=warnings,
        collection=collection,
    )


# --------------------------------------------------------------------------------------
# Interfaces
# --------------------------------------------------------------------------------------


def _build_interface(
    parsed: parsers.ParsedInterface,
    port: parsers.HardwarePort | None,
    wifi_devices: set[str],
    hardware_ports_failed: bool,
) -> InterfaceInfo:
    kind, display_name = classify_interface(parsed, port, wifi_devices)
    no_link_layer = kind in ("loopback", "tunnel")
    current_mac = None if parsers.is_zero_mac(parsed.mac) else parsed.mac
    if current_mac:
        current_status: DataStatus = "available"
    elif no_link_layer:
        current_status = "not_applicable"
    else:
        current_status = "unavailable"

    hardware_mac = port.mac if port and not parsers.is_zero_mac(port.mac) else None
    if hardware_mac:
        hardware_status: DataStatus = "available"
    elif no_link_layer:
        hardware_status = "not_applicable"
    elif hardware_ports_failed:
        hardware_status = "error"
    else:
        hardware_status = "unavailable"

    addresses = [
        InterfaceAddress(
            family=a.family,
            ip=a.ip,
            prefix_length=a.prefix_length,
            network=_network_of(a.ip, a.prefix_length),
            scope=a.scope,
            scope_kind=parsers.address_scope_kind(a.ip),  # type: ignore[arg-type]
            peer=a.peer,
            broadcast=a.broadcast,
            flags=a.flags,
        )
        for a in parsed.addresses
    ]
    link_active = None
    if parsed.status == "active":
        link_active = True
    elif parsed.status == "inactive":
        link_active = False
    return InterfaceInfo(
        id=parsed.name,
        index=parsed.index,
        kind=kind,  # type: ignore[arg-type]
        display_name=display_name,
        hardware_port=port.name if port else None,
        os_type=parsed.os_type,
        flags=parsed.flags,
        admin_up="UP" in parsed.flags,
        running="RUNNING" in parsed.flags,
        link_active=link_active,
        mtu=parsed.mtu,
        media=parsed.media,
        current_mac=current_mac,
        current_mac_status=current_status,
        current_mac_locally_administered=parsers.is_locally_administered(current_mac),
        hardware_mac=hardware_mac,
        hardware_mac_status=hardware_status,
        private_mac_mode="unknown",
        addresses=addresses,
        default_route_families=[],
        is_significant=False,
    )


# --------------------------------------------------------------------------------------
# Routes and default selection
# --------------------------------------------------------------------------------------


def _build_routes(
    parsed_routes: list[parsers.ParsedRoute], index_to_name: dict[int, str], local_ips: set[str]
) -> list[RouteInfo]:
    routes: list[RouteInfo] = []
    seen: dict[str, int] = {}
    for pr in parsed_routes:
        flags = pr.flags
        gateway_kind = pr.gateway_kind
        if gateway_kind == "ip" and pr.gateway in local_ips:
            gateway_kind = "local"
        is_default = pr.destination in ("0.0.0.0/0", "::/0")
        full = 32 if pr.family == "ipv4" else 128
        is_scoped = "I" in flags
        gateway_key = pr.gateway if gateway_kind in ("ip", "local", "interface") else gateway_kind
        key = "|".join(
            [
                pr.family,
                pr.destination,
                pr.destination_scope or "",
                pr.interface or "",
                "I" if is_scoped else "",
                gateway_key,
            ]
        )
        route_id = _stable_id("r4" if pr.family == "ipv4" else "r6", key)
        count = seen.get(route_id, 0)
        seen[route_id] = count + 1
        if count:
            route_id = f"{route_id}-{count + 1}"
        try:
            dest_net = ipaddress.ip_network(pr.destination, strict=False)
            is_multicast_dest = dest_net.is_multicast
            is_loopback_dest = dest_net.is_loopback
        except ValueError:
            is_multicast_dest = is_loopback_dest = False
        routes.append(
            RouteInfo(
                id=route_id,
                family=pr.family,
                destination=pr.destination,
                destination_raw=pr.destination_raw,
                destination_scope=pr.destination_scope,
                prefix_length=pr.prefix_length,
                gateway=pr.gateway,
                gateway_raw=pr.gateway_raw,
                gateway_kind=gateway_kind,  # type: ignore[arg-type]
                gateway_scope=pr.gateway_scope,
                gateway_interface_id=index_to_name.get(pr.link_index) if pr.link_index is not None else None,
                interface_id=pr.interface,
                flags=flags,
                is_default=is_default,
                is_scoped=is_scoped,
                is_selected_default=False,
                is_on_link="G" not in flags,
                is_host="H" in flags or pr.prefix_length == full,
                # ARP/NDP neighbor host entry (resolved: MAC gateway; unresolved: link#N). Routes for this
                # Mac's own addresses live on the loopback interface and are not neighbor entries.
                is_link_layer_entry="L" in flags
                and "H" in flags
                and pr.gateway_kind in ("mac", "link")
                and not (pr.interface or "").startswith("lo"),
                is_multicast="m" in flags or is_multicast_dest,
                is_loopback=is_loopback_dest or (pr.interface or "").startswith("lo"),
                has_expiry=bool(pr.expire_raw and pr.expire_raw.isdigit()),
            )
        )
    return routes


def _select_default(
    routes: list[RouteInfo], family: str, lookup: parsers.ParsedRouteGet | None, table_available: bool
) -> _DefaultSelection:
    if not table_available:
        return _DefaultSelection(None, "unknown")
    defaults = [r for r in routes if r.family == family and r.is_default]
    if lookup is not None and lookup.status == "ok" and lookup.interface:
        gateway = parsers.classify_gateway(lookup.gateway)[0] if lookup.gateway else None
        candidates = [r for r in defaults if r.interface_id == lookup.interface]

        def gateway_matches(route: RouteInfo) -> bool:
            return gateway is None or route.gateway == gateway

        for predicate in (
            lambda r: not r.is_scoped and gateway_matches(r),
            gateway_matches,
            lambda r: not r.is_scoped,
        ):
            matches = [r for r in candidates if predicate(r)]
            if matches:
                return _DefaultSelection(matches[0], "route_get")
        return _DefaultSelection(None, "route_get_unmatched")
    if lookup is not None and lookup.status == "not_in_table":
        return _DefaultSelection(None, "none")
    unscoped = [r for r in defaults if not r.is_scoped]
    if unscoped:
        return _DefaultSelection(unscoped[0], "table_fallback")
    return _DefaultSelection(None, "none")


# --------------------------------------------------------------------------------------
# Neighbors and gateways
# --------------------------------------------------------------------------------------


def _build_neighbors(
    neighbors: NeighborCollection | None, local_ips: set[str], broadcasts: set[str]
) -> list[NeighborInfo]:
    if neighbors is None:
        return []
    observed_at = neighbors.collected_at
    expiry = {(e.ip, e.interface): e for e in (neighbors.arp_expiry or [])}
    result: list[NeighborInfo] = []
    for entry in neighbors.arp or []:
        exp = expiry.get((entry.ip, entry.interface))
        expired = bool(exp and exp.expired)
        if entry.incomplete:
            state = "incomplete"
        elif entry.permanent:
            state = "permanent"
        elif expired:
            state = "expired"
        else:
            state = "complete"
        address = ipaddress.IPv4Address(entry.ip)
        result.append(
            NeighborInfo(
                id=f"arp-{entry.interface or 'unknown'}-{entry.ip}",
                ip=entry.ip,
                family="ipv4",
                scope=None,
                interface_id=entry.interface,
                mac=entry.mac,
                source="arp",
                state=state,
                is_permanent=entry.permanent,
                is_expired=expired,
                is_router=False,
                is_self=entry.ip in local_ips,
                is_multicast=address.is_multicast
                or (parsers.is_multicast_mac(entry.mac) and entry.mac != "ff:ff:ff:ff:ff:ff"),
                is_broadcast=entry.mac == "ff:ff:ff:ff:ff:ff"
                or entry.ip in broadcasts
                or entry.ip == "255.255.255.255",
                observed_at=observed_at,
            )
        )
    for entry in neighbors.ndp or []:
        address = ipaddress.IPv6Address(entry.ip)
        result.append(
            NeighborInfo(
                id=f"ndp-{entry.interface or 'unknown'}-{entry.ip}",
                ip=entry.ip,
                family="ipv6",
                scope=entry.scope,
                interface_id=entry.interface,
                mac=entry.mac,
                source="ndp",
                state=parsers.NDP_STATES.get(entry.state_letter or "", None) if not entry.incomplete else "incomplete",
                is_permanent=entry.permanent,
                is_expired=entry.expired,
                is_router=entry.router,
                is_self=entry.ip in local_ips,
                is_multicast=address.is_multicast,
                is_broadcast=False,
                observed_at=observed_at,
            )
        )
    return result


def _build_gateways(
    routes: list[RouteInfo],
    iface_by_name: dict[str, InterfaceInfo],
    neighbors: NeighborCollection | None,
    neighbor_failed: dict[str, bool],
) -> list[GatewayInfo]:
    gateways: dict[tuple[str, str, str, str], GatewayInfo] = {}
    for route in routes:
        if not route.is_default or route.gateway_kind != "ip" or route.gateway is None:
            continue
        key = (route.family, route.gateway, route.gateway_scope or "", route.interface_id or "")
        existing = gateways.get(key)
        if existing is not None:
            existing.route_ids.append(route.id)
            existing.is_selected_default = existing.is_selected_default or route.is_selected_default
            continue
        gateway_id = f"gw-{route.family}-{_slug(route.gateway)}-{route.interface_id or 'unknown'}"
        mac, status, source, state, is_router = _resolve_gateway_mac(
            route, iface_by_name, neighbors, neighbor_failed, routes
        )
        gateways[key] = GatewayInfo(
            id=gateway_id,
            ip=route.gateway,
            family=route.family,
            scope=route.gateway_scope,
            interface_id=route.interface_id,
            mac=mac,
            mac_status=status,
            mac_source=source,  # type: ignore[arg-type]
            neighbor_state=state,
            route_ids=[route.id],
            is_selected_default=route.is_selected_default,
            is_router=is_router,
        )
    ordered = sorted(gateways.values(), key=lambda g: (not g.is_selected_default, g.family, g.interface_id or "", g.ip))
    return ordered


def _resolve_gateway_mac(
    route: RouteInfo,
    iface_by_name: dict[str, InterfaceInfo],
    neighbors: NeighborCollection | None,
    neighbor_failed: dict[str, bool],
    routes: list[RouteInfo],
) -> tuple[str | None, DataStatus, str | None, str | None, bool | None]:
    iface = iface_by_name.get(route.interface_id or "")
    if iface is not None and (iface.kind in ("tunnel", "loopback") or iface.current_mac_status == "not_applicable"):
        return None, "not_applicable", None, None, None

    source = "arp" if route.family == "ipv4" else "ndp"
    feature = "neighbors_ipv4" if route.family == "ipv4" else "neighbors_ipv6"
    state: str | None = None
    is_router: bool | None = None
    if neighbors is not None:
        if route.family == "ipv4":
            for entry in neighbors.arp or []:
                if entry.ip == route.gateway and entry.interface in (route.interface_id, None):
                    if entry.mac:
                        return entry.mac, "available", "arp", "permanent" if entry.permanent else "complete", None
                    state = "incomplete"
        else:
            for entry in neighbors.ndp or []:
                same_link = entry.interface == route.interface_id or (
                    entry.scope and entry.scope == route.gateway_scope
                )
                if entry.ip == route.gateway and same_link:
                    is_router = entry.router
                    if entry.mac:
                        letter_state = parsers.NDP_STATES.get(entry.state_letter or "")
                        return entry.mac, "available", "ndp", letter_state, entry.router
                    state = "incomplete"

    # The routing table's cloned link-layer host entries mirror the neighbor cache.
    for candidate in routes:
        if (
            candidate.family == route.family
            and candidate.is_link_layer_entry
            and candidate.gateway_kind == "mac"
            and candidate.destination == route.gateway
            and candidate.interface_id == route.interface_id
            and candidate.gateway
        ):
            return candidate.gateway, "available", source, state, is_router

    if neighbor_failed.get(feature) or neighbors is None:
        return None, "error" if neighbor_failed.get(feature) else "unavailable", None, state, is_router
    return None, "unavailable", None, state, is_router


# --------------------------------------------------------------------------------------
# Wi-Fi association metadata
# --------------------------------------------------------------------------------------

_PERMISSION_MESSAGE = (
    "macOS withheld some Wi-Fi details (marked permission required). Revealing them usually requires "
    "Location Services authorization, which this app does not request; core features do not depend on them."
)


def _build_wifi(iface: InterfaceInfo, wifi: WifiCollection | None) -> WifiAssociation:
    def empty(status: DataStatus, message: str, associated: bool | None = None) -> WifiAssociation:
        return WifiAssociation(
            interface_id=iface.id,
            status=status,
            associated=associated,
            ssid=None,
            ssid_status=status,
            bssid=None,
            bssid_status=status,
            channel=None,
            channel_band=None,
            channel_width=None,
            rssi_dbm=None,
            noise_dbm=None,
            signal_status=status,
            phy_mode=None,
            security=None,
            tx_rate_mbps=None,
            sources=[],
            message=message,
        )

    if wifi is None:
        return empty("unavailable", "Wi-Fi association details have not been collected yet.")
    summary = wifi.summaries.get(iface.id)
    profile = (wifi.profiler or {}).get(iface.id)
    if summary is None and profile is None:
        if iface.id in wifi.summary_errors or wifi.profiler_error:
            reasons = [wifi.summary_errors.get(iface.id), wifi.profiler_error]
            return empty("error", "Wi-Fi details could not be read: " + "; ".join(r for r in reasons if r))
        return empty("unavailable", "macOS did not report Wi-Fi association details for this interface.")

    sources = []
    if summary is not None:
        sources.append("ipconfig getsummary")
    if profile is not None:
        sources.append("system_profiler SPAirPortDataType")

    associated: bool | None = None
    if profile is not None and profile.status:
        associated = profile.status == "connected"
    elif summary is not None and summary.link_active is not None:
        associated = summary.link_active
    if associated is None and iface.link_active is False:
        associated = False
    if associated is False:
        result = empty("not_applicable", "Not associated with a Wi-Fi network.", associated=False)
        result.status = "unavailable"
        result.sources = sources
        return result

    ssid = (summary.ssid if summary else None) or (profile.ssid if profile else None)
    ssid_redacted = bool((summary and summary.ssid_redacted) or (profile and profile.ssid_redacted))
    ssid_status: DataStatus = "available" if ssid else "permission_required" if ssid_redacted else "unavailable"
    bssid = summary.bssid if summary else None
    bssid_status: DataStatus = (
        "available" if bssid else "permission_required" if (summary and summary.bssid_redacted) else "unavailable"
    )
    rssi = profile.rssi_dbm if profile else None
    if rssi is not None:
        signal_status: DataStatus = "available"
    elif profile is None and wifi.profiler_error:
        signal_status = "error"
    else:
        signal_status = "unavailable"
    security = parsers.humanize_security(summary.security) if summary and summary.security else None
    security = security or (profile.security if profile else None)
    message = _PERMISSION_MESSAGE if "permission_required" in (ssid_status, bssid_status) else None
    return WifiAssociation(
        interface_id=iface.id,
        status="available",
        associated=associated,
        ssid=ssid,
        ssid_status=ssid_status,
        bssid=bssid,
        bssid_status=bssid_status,
        channel=profile.channel if profile else None,
        channel_band=profile.band if profile else None,
        channel_width=profile.width if profile else None,
        rssi_dbm=rssi,
        noise_dbm=profile.noise_dbm if profile else None,
        signal_status=signal_status,
        phy_mode=profile.phy_mode if profile else None,
        security=security,
        tx_rate_mbps=profile.tx_rate_mbps if profile else None,
        sources=sources,
        message=message,
    )


# --------------------------------------------------------------------------------------
# Warnings
# --------------------------------------------------------------------------------------


def _feature_warnings(
    core: CoreCollection | None, neighbors: NeighborCollection | None, wifi: WifiCollection | None
) -> list[DataWarning]:
    results: Iterable[FeatureResult] = [
        *(core.features.values() if core else []),
        *(neighbors.features.values() if neighbors else []),
        *(wifi.features.values() if wifi else []),
    ]
    warnings: list[DataWarning] = []
    for result in results:
        if not result.ok:
            severity = "error" if result.feature in CORE_FEATURES else "warning"
            warnings.append(
                DataWarning(
                    code=f"{result.feature}_{result.error_kind or 'error'}",
                    message=result.message or f"{result.feature} collection failed.",
                    feature=result.feature,
                    severity=severity,  # type: ignore[arg-type]
                )
            )
        elif result.partial:
            warnings.append(
                DataWarning(
                    code=f"{result.feature}_parse_issues",
                    message=result.message or "Some output could not be parsed.",
                    feature=result.feature,
                )
            )
    return warnings
