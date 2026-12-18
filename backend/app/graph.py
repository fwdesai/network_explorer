"""Evidence-driven graph projection.

Every edge states what kind of evidence supports it and where that evidence came from:

* solid  - system-verified (interface list, routing table, OS-reported Wi-Fi association)
* dashed - observed on the same link (ARP/NDP neighbor cache)
* dotted - inferred or no longer verified (matching MACs, ICMP-only replies, stale entries)

Neighbors are attached to the interface whose cache reported them, never under the gateway,
and the gateway is never presented as the Wi-Fi access point. Layout is left to the UI.
"""

from __future__ import annotations

from app.models import DeviceInfo, GraphEdge, GraphNode, NetworkGraph, NetworkSnapshot, RouteInfo

MAX_DEVICES_PER_INTERFACE = 40

_FAMILY_LABEL = {"ipv4": "IPv4", "ipv6": "IPv6"}


def _primary_address(iface, family: str = "ipv4") -> str | None:
    for address in iface.addresses:
        if address.family == family and address.scope_kind not in ("link", "multicast"):
            return f"{address.ip}/{address.prefix_length}" if address.prefix_length is not None else address.ip
    return None


def _device_priority(device: DeviceInfo) -> tuple[int, int]:
    order = {
        "responded_to_ping": 0,
        "observed_in_neighbor_cache": 1,
        "no_icmp_response": 2,
        "not_recently_observed": 3,
    }[device.observation_status]
    return (0 if "route_next_hop" in device.roles else 1, order)


def build_graph(snapshot: NetworkSnapshot, devices: list[DeviceInfo]) -> NetworkGraph:
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    iface_by_id = {i.id: i for i in snapshot.interfaces}
    routes_by_id = {r.id: r for r in snapshot.routes}

    nodes.append(
        GraphNode(
            id="host",
            type="host",
            label=snapshot.host.display_name,
            sublabel="This Mac" if not snapshot.is_demo else "Demo host",
            entity_id="host",
            interface_id=None,
            status="active",
            badges=[],
            default_visible=True,
        )
    )

    for iface in snapshot.interfaces:
        badges = [f"Default route ({_FAMILY_LABEL[f]})" for f in iface.default_route_families]
        if iface.kind == "wifi":
            badges.append("Wi-Fi")
        status = "active" if iface.link_active or (iface.link_active is None and iface.running) else "inactive"
        if not iface.admin_up:
            status = "inactive"
        sublabel = " · ".join(x for x in (iface.id, _primary_address(iface) or _primary_address(iface, "ipv6")) if x)
        visible = iface.is_significant and iface.kind != "loopback"
        nodes.append(
            GraphNode(
                id=f"if:{iface.id}",
                type="interface",
                label=iface.display_name,
                sublabel=sublabel,
                entity_id=iface.id,
                interface_id=iface.id,
                status=status,  # type: ignore[arg-type]
                badges=badges,
                default_visible=visible,
            )
        )
        edges.append(
            GraphEdge(
                id=f"e:host:{iface.id}",
                source="host",
                target=f"if:{iface.id}",
                evidence_kind="system_interface",
                line_style="solid",
                label=None,
                explanation=f"macOS lists interface {iface.id} on this Mac.",
                source_reference="ifconfig -a -v",
                route_ids=[],
                default_visible=visible,
            )
        )

    # Non-default routes whose next hop is an IP, grouped by (interface, next hop).
    next_hop_routes: dict[tuple[str | None, str], list[RouteInfo]] = {}
    for route in snapshot.routes:
        if route.gateway_kind == "ip" and route.gateway and not route.is_default:
            next_hop_routes.setdefault((route.interface_id, route.gateway), []).append(route)

    gateway_node_by_ip: dict[tuple[str | None, str], str] = {}
    mac_to_gateway_nodes: dict[str, list[str]] = {}
    for gateway in snapshot.gateways:
        node_id = f"gw:{gateway.id}"
        gateway_node_by_ip[(gateway.interface_id, gateway.ip)] = node_id
        iface = iface_by_id.get(gateway.interface_id or "")
        visible = gateway.is_selected_default or bool(iface and iface.is_significant)
        family = _FAMILY_LABEL[gateway.family]
        kind_label = f"{'Default' if gateway.is_selected_default else 'Scoped default'} gateway ({family})"
        badges = []
        if gateway.mac_status == "unavailable":
            badges.append("MAC unresolved")
        elif gateway.mac_status == "not_applicable":
            badges.append("No link-layer address")
        elif gateway.mac_status == "error":
            badges.append("MAC unknown (neighbor cache unreadable)")
        nodes.append(
            GraphNode(
                id=node_id,
                type="gateway",
                label=gateway.ip + (f"%{gateway.scope}" if gateway.scope else ""),
                sublabel=kind_label,
                entity_id=gateway.id,
                interface_id=gateway.interface_id,
                status="active",
                badges=badges,
                default_visible=visible,
            )
        )
        if gateway.mac:
            mac_to_gateway_nodes.setdefault(gateway.mac, []).append(node_id)
        routes = [routes_by_id[r] for r in gateway.route_ids if r in routes_by_id]
        extra = next_hop_routes.pop((gateway.interface_id, gateway.ip), [])
        flags = "".join(routes[0].flags) if routes else ""
        selected_text = "kernel-selected " if gateway.is_selected_default else "interface-scoped "
        explanation = (
            f"The {selected_text}{family} default route sends traffic to next hop {gateway.ip} via {gateway.interface_id}"
            f" (flags {flags}). This verifies the routing decision, not the physical path,"
            " and does not mean this gateway is the Wi-Fi access point."
        )
        if extra:
            explanation += " Also the next hop for: " + ", ".join(r.destination for r in extra) + "."
        edges.append(
            GraphEdge(
                id=f"e:{gateway.interface_id}:{node_id}",
                source=f"if:{gateway.interface_id}",
                target=node_id,
                evidence_kind="system_route",
                line_style="solid",
                label="default" if gateway.is_selected_default else "default (scoped)",
                explanation=explanation,
                source_reference=f"netstat -rnW -f {'inet' if gateway.family == 'ipv4' else 'inet6'}; route -n get default",
                route_ids=[r.id for r in routes] + [r.id for r in extra],
                default_visible=visible,
            )
        )

    # Same MAC behind two gateway addresses (e.g. IPv4 + IPv6 router): an inference.
    for mac, node_ids in mac_to_gateway_nodes.items():
        for other in node_ids[1:]:
            edges.append(
                GraphEdge(
                    id=f"e:samemac:{node_ids[0]}:{other}",
                    source=node_ids[0],
                    target=other,
                    evidence_kind="inferred",
                    line_style="dotted",
                    label="same MAC",
                    explanation=(
                        f"Both next hops resolve to link-layer address {mac}, so they are probably the same device. "
                        "This is inferred from matching MACs and not otherwise verified."
                    ),
                    source_reference="arp -an; ndp -an",
                    route_ids=[],
                    default_visible=True,
                )
            )

    for association in snapshot.wifi_associations:
        if association.bssid_status != "available" or not association.bssid:
            continue
        iface = iface_by_id.get(association.interface_id)
        node_id = f"ap:{association.interface_id}"
        nodes.append(
            GraphNode(
                id=node_id,
                type="access_point",
                label=association.ssid or "Wi-Fi access point",
                sublabel=f"BSSID {association.bssid}",
                entity_id=association.interface_id,
                interface_id=association.interface_id,
                status="active",
                badges=[],
                default_visible=bool(iface and iface.is_significant),
            )
        )
        edges.append(
            GraphEdge(
                id=f"e:{association.interface_id}:{node_id}",
                source=f"if:{association.interface_id}",
                target=node_id,
                evidence_kind="wifi_association",
                line_style="solid",
                label="associated",
                explanation=f"macOS reports {association.interface_id} is associated with BSSID {association.bssid}.",
                source_reference=", ".join(association.sources),
                route_ids=[],
                default_visible=bool(iface and iface.is_significant),
            )
        )

    by_interface: dict[str, list[DeviceInfo]] = {}
    for device in devices:
        if device.interface_id is None or not device.in_current_network:
            continue
        if any((device.interface_id, a.ip) in gateway_node_by_ip for a in device.addresses):
            continue  # represented by its gateway node
        by_interface.setdefault(device.interface_id, []).append(device)

    for interface_id, iface_devices in by_interface.items():
        iface = iface_by_id.get(interface_id)
        visible = bool(iface and iface.is_significant)
        iface_devices.sort(key=_device_priority)
        shown, hidden = iface_devices[:MAX_DEVICES_PER_INTERFACE], iface_devices[MAX_DEVICES_PER_INTERFACE:]
        for device in shown:
            nodes.append(_device_node(device, visible))
            edges.append(_device_edge(device, next_hop_routes, visible))
        if hidden:
            group_id = f"group:{interface_id}"
            nodes.append(
                GraphNode(
                    id=group_id,
                    type="device_group",
                    label=f"+{len(hidden)} more",
                    sublabel="See the Devices view",
                    entity_id=None,
                    interface_id=interface_id,
                    status="unknown",
                    badges=[],
                    default_visible=visible,
                    hidden_count=len(hidden),
                )
            )
            edges.append(
                GraphEdge(
                    id=f"e:{interface_id}:{group_id}",
                    source=f"if:{interface_id}",
                    target=group_id,
                    evidence_kind="neighbor_cache",
                    line_style="dashed",
                    label=None,
                    explanation=f"{len(hidden)} more neighbors observed on {interface_id}, grouped to keep the map readable.",
                    source_reference="arp -an; ndp -an",
                    route_ids=[],
                    default_visible=visible,
                )
            )
    return NetworkGraph(nodes=nodes, edges=edges)


def _device_node(device: DeviceInfo, visible: bool) -> GraphNode:
    primary = device.addresses[0].ip if device.addresses else "unknown address"
    badges = []
    if device.observation_status == "responded_to_ping":
        badges.append("Responded to ping")
    elif device.observation_status == "no_icmp_response":
        badges.append("No ICMP response")
    if "ipv6_router" in device.roles:
        badges.append("IPv6 router")
    if any(a.neighbor_state == "incomplete" for a in device.addresses) and device.mac is None:
        badges.append("Unresolved")
    status = {
        "responded_to_ping": "active",
        "observed_in_neighbor_cache": "active",
        "no_icmp_response": "unknown",
        "not_recently_observed": "inactive",
    }[device.observation_status]
    extra = len(device.addresses) - 1
    return GraphNode(
        id=f"dev:{device.key}",
        type="device",
        label=primary + (f" +{extra}" if extra > 0 else ""),
        sublabel=device.mac or "MAC unknown",
        entity_id=device.key,
        interface_id=device.interface_id,
        status=status,  # type: ignore[arg-type]
        badges=badges,
        default_visible=visible,
    )


def _device_edge(
    device: DeviceInfo, next_hop_routes: dict[tuple[str | None, str], list[RouteInfo]], visible: bool
) -> GraphEdge:
    node_id = f"dev:{device.key}"
    edge_id = f"e:{device.interface_id}:{node_id}"
    hop_routes = [r for a in device.addresses for r in next_hop_routes.get((device.interface_id, a.ip), [])]
    if hop_routes:
        destinations = ", ".join(r.destination for r in hop_routes)
        return GraphEdge(
            id=edge_id,
            source=f"if:{device.interface_id}",
            target=node_id,
            evidence_kind="system_route",
            line_style="solid",
            label="next hop",
            explanation=f"The routing table forwards {destinations} to this neighbor via {device.interface_id}.",
            source_reference="netstat -rnW",
            route_ids=[r.id for r in hop_routes],
            default_visible=visible,
        )
    cache_sources = [s for s in device.sources if s in ("arp", "ndp")]
    if device.in_current_neighbor_cache:
        tool = " and ".join("ARP" if s == "arp" else "NDP" for s in cache_sources) or "neighbor"
        return GraphEdge(
            id=edge_id,
            source=f"if:{device.interface_id}",
            target=node_id,
            evidence_kind="neighbor_cache",
            line_style="dashed",
            label=None,
            explanation=(
                f"Present in the {tool} cache for {device.interface_id}: this address was on the same link recently. "
                "Not a physical wire, a Wi-Fi association, or proof the device is online now."
            ),
            source_reference="; ".join(f"{s} -an" for s in cache_sources) or "neighbor cache",
            route_ids=[],
            default_visible=visible,
        )
    if device.observation_status == "responded_to_ping" and not cache_sources:
        explanation = (
            f"Replied to an ICMP echo sent via {device.interface_id}. Same-link presence is inferred from the on-link "
            "subnet; no link-layer address was observed."
        )
        evidence = "icmp_response"
    else:
        explanation = (
            f"Previously observed on {device.interface_id} but not in the current neighbor cache; the association "
            "is no longer verified."
        )
        evidence = "inferred"
    return GraphEdge(
        id=edge_id,
        source=f"if:{device.interface_id}",
        target=node_id,
        evidence_kind=evidence,  # type: ignore[arg-type]
        line_style="dotted",
        label=None,
        explanation=explanation,
        source_reference="ICMP discovery" if evidence == "icmp_response" else "device history",
        route_ids=[],
        default_visible=visible,
    )
