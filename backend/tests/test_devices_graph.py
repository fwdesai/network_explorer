"""Device identity and evidence-driven graph projection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.devices import DeviceStore
from app.graph import MAX_DEVICES_PER_INTERFACE, build_graph
from app.models import DiscoveryProbeResult
from conftest import runner_with, snapshot_from

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def devices_for(snapshot, store=None, now=NOW):
    store = store or DeviceStore()
    store.observe_snapshot(snapshot)
    return store, store.devices(snapshot, now)


def probe(ip, result, at=NOW):
    return DiscoveryProbeResult(
        ip=ip, result=result, rtt_ms=1.0 if result == "responded" else None, probed_at=at, message=None, mac=None
    )


def test_demo_devices_identity_and_labels(demo_snapshot):
    _, devices = devices_for(demo_snapshot)
    by_first_ip = {d.addresses[0].ip: d for d in devices}
    gateway = by_first_ip["192.0.2.1"]
    assert gateway.label == "Default gateway" and gateway.label_confidence == "high"
    assert {"default_gateway", "ipv6_router"} <= set(gateway.roles)
    assert {a.ip for a in gateway.addresses} >= {
        "192.0.2.1",
        "2001:db8:10::1",
        "fe80::5e:10ff:fe00:1",
    }  # grouped by MAC
    assert "system_route" in gateway.evidence and "neighbor_cache" in gateway.evidence

    peer = by_first_ip["192.0.2.20"]
    assert [a.ip for a in peer.addresses] == ["192.0.2.20", "fe80::20:1"]  # ARP + NDP entries share a MAC
    assert peer.label == "Observed device" and peer.label_confidence == "low" and peer.hostname is None
    assert peer.observation_status == "observed_in_neighbor_cache" and peer.in_current_network

    # An incomplete ARP entry stays in the raw neighbor list but is not evidence that a device exists.
    assert "192.0.2.33" not in by_first_ip
    assert any(n.ip == "192.0.2.33" and n.state == "incomplete" for n in demo_snapshot.neighbors)

    assert not any(a.ip in ("192.0.2.10", "2001:db8:10::10") for d in devices for a in d.addresses)  # never "self"
    assert not any(a.ip in ("192.0.2.255", "224.0.0.251") for d in devices for a in d.addresses)  # broadcast/multicast


def test_network_change_does_not_merge_devices():
    store = DeviceStore()
    first = snapshot_from(runner_with())
    store.observe_snapshot(first)

    moved = runner_with()
    moved.overrides[("ifconfig", "-a", "-v")] = (
        (moved.directory / "ifconfig.txt")
        .read_text()
        .replace(
            "inet 192.0.2.10 netmask 0xffffff00 broadcast 192.0.2.255",
            "inet 203.0.113.10 netmask 0xffffff00 broadcast 203.0.113.255",
        )
    )
    moved.overrides[("arp", "-an")] = "? (203.0.113.20) at 2:0:5e:99:0:20 on en7 ifscope [ethernet]\n"
    moved.overrides[("ndp", "-an")] = "Neighbor Linklayer Address Netif Expire St Flgs Prbs\n"
    second = snapshot_from(moved)
    store.observe_snapshot(second)
    devices = store.devices(second, NOW)
    current = [d for d in devices if d.in_current_network]
    previous = [d for d in devices if not d.in_current_network]
    assert [d.addresses[0].ip for d in current] == ["203.0.113.20"]
    assert {d.network for d in previous} == {"192.0.2.0/24"}
    assert all(d.observation_status == "not_recently_observed" for d in previous)


def test_ip_record_merges_into_mac_record_when_resolved():
    store = DeviceStore()
    snapshot = snapshot_from(runner_with())
    store.observe_snapshot(snapshot)
    store.record_probe_results(snapshot, "en7", [probe("192.0.2.33", "responded")], "job1")

    resolved = runner_with()
    resolved.overrides[("arp", "-an")] = "? (192.0.2.33) at 2:0:5e:10:0:33 on en7 ifscope [ethernet]\n"
    later = snapshot_from(resolved)
    store.observe_snapshot(later)
    matches = [d for d in store.devices(later, NOW) if any(a.ip == "192.0.2.33" for a in d.addresses)]
    assert len(matches) == 1
    device = matches[0]
    assert device.mac == "02:00:5e:10:00:33"
    assert set(device.sources) == {"arp", "icmp"} and device.last_icmp and device.last_icmp.result == "responded"
    assert device.observation_status == "responded_to_ping"


def test_probe_results_statuses():
    store = DeviceStore()
    snapshot = snapshot_from(runner_with())
    store.observe_snapshot(snapshot)
    store.record_probe_results(
        snapshot,
        "en7",
        [
            probe("192.0.2.50", "did_not_respond"),
            probe("192.0.2.51", "responded"),
            probe("192.0.2.20", "did_not_respond"),
        ],
        "job1",
    )
    by_ip = {d.addresses[0].ip: d for d in store.devices(snapshot, NOW)}
    assert "192.0.2.50" not in by_ip  # a non-response never creates a device
    assert by_ip["192.0.2.51"].observation_status == "responded_to_ping" and by_ip["192.0.2.51"].mac is None
    # In the neighbor cache but silent to ICMP: the cache observation is reported, not "offline".
    assert by_ip["192.0.2.20"].observation_status == "observed_in_neighbor_cache"
    assert by_ip["192.0.2.20"].last_icmp.result == "did_not_respond"

    later = NOW + timedelta(hours=1)
    empty = runner_with()
    empty.overrides[("arp", "-an")] = ""
    empty.overrides[("ndp", "-an")] = ""
    gone = snapshot_from(empty)
    store.observe_snapshot(gone)
    by_ip = {d.addresses[0].ip: d for d in store.devices(gone, later)}
    assert by_ip["192.0.2.51"].observation_status == "not_recently_observed"
    assert by_ip["192.0.2.20"].observation_status == "no_icmp_response"


def test_graph_evidence_and_structure(demo_snapshot):
    _, devices = devices_for(demo_snapshot)
    graph = build_graph(demo_snapshot, devices)
    nodes = {n.id: n for n in graph.nodes}
    assert nodes["host"].type == "host"
    assert all(e.evidence_kind and e.source_reference and e.explanation for e in graph.edges)

    gateway_edges = [e for e in graph.edges if e.source.startswith("if:") and e.target.startswith("gw:")]
    assert all(e.line_style == "solid" and e.evidence_kind == "system_route" for e in gateway_edges)
    assert any("not mean this gateway is the Wi-Fi access point" in e.explanation for e in gateway_edges)

    device_edges = [e for e in graph.edges if e.target.startswith("dev:")]
    assert device_edges and all(e.source.startswith("if:") for e in device_edges)  # never under the gateway
    assert {e.line_style for e in device_edges} == {"dashed"}
    assert not any(
        n.type == "device" and n.label.startswith("192.0.2.1 ") for n in graph.nodes
    )  # gateway not duplicated

    same_mac = [e for e in graph.edges if e.evidence_kind == "inferred"]
    assert len(same_mac) == 1 and same_mac[0].line_style == "dotted"

    assert not any(n.type == "access_point" for n in graph.nodes)  # BSSID withheld -> no AP node
    hidden = {n.id for n in graph.nodes if not n.default_visible}
    assert {"if:lo0", "if:awdl0", "if:en8"} <= hidden
    assert nodes["if:en7"].default_visible and "Default route (IPv4)" in nodes["if:en7"].badges


def test_access_point_only_with_known_bssid():
    runner = runner_with()
    runner.overrides[("ipconfig", "getsummary", "en7")] = (
        "<dictionary> {\n  BSSID : 2:0:5e:0:53:aa\n  InterfaceType : WiFi\n  LinkStatusActive : TRUE\n  SSID : DemoNet\n}\n"
    )
    snapshot = snapshot_from(runner)
    _, devices = devices_for(snapshot)
    graph = build_graph(snapshot, devices)
    (ap,) = [n for n in graph.nodes if n.type == "access_point"]
    assert ap.sublabel == "BSSID 02:00:5e:00:53:aa"
    edge = next(e for e in graph.edges if e.target == ap.id)
    assert edge.evidence_kind == "wifi_association" and edge.source == "if:en7"


def test_route_next_hop_device_gets_solid_edge():
    runner = runner_with()
    netstat6 = (runner.directory / "netstat_inet6.txt").read_text()
    runner.overrides[("netstat", "-rnW", "-f", "inet6")] = netstat6 + (
        "2001:db8:99::/48                                      fe80::20:1%en7                                        UGc                   en7       \n"
    )
    snapshot = snapshot_from(runner)
    _, devices = devices_for(snapshot)
    peer = next(d for d in devices if d.addresses[0].ip == "192.0.2.20")
    assert "route_next_hop" in peer.roles and peer.label == "Next hop for 2001:db8:99::/48"
    graph = build_graph(snapshot, devices)
    edge = next(e for e in graph.edges if e.target == f"dev:{peer.key}")
    assert edge.line_style == "solid" and edge.evidence_kind == "system_route" and edge.route_ids


def test_large_neighbor_tables_are_grouped():
    runner = runner_with()
    lines = [f"? (192.0.2.{i}) at 2:0:5e:20:0:{i:x} on en7 ifscope [ethernet]" for i in range(100, 160)]
    runner.overrides[("arp", "-an")] = "\n".join(lines) + "\n"
    snapshot = snapshot_from(runner)
    _, devices = devices_for(snapshot)
    graph = build_graph(snapshot, devices)
    device_nodes = [n for n in graph.nodes if n.type == "device" and n.interface_id == "en7"]
    assert len(device_nodes) == MAX_DEVICES_PER_INTERFACE
    (group,) = [n for n in graph.nodes if n.type == "device_group"]
    candidates = [d for d in devices if d.interface_id == "en7" and "default_gateway" not in d.roles]
    assert group.hidden_count == len(candidates) - MAX_DEVICES_PER_INTERFACE > 0


def test_incomplete_entries_after_a_scan_do_not_become_devices():
    runner = runner_with()
    unused = "\n".join(f"? (192.0.2.{i}) at (incomplete) on en7 ifscope [ethernet]" for i in range(100, 140))
    runner.overrides[("arp", "-an")] = (runner.directory / "arp.txt").read_text() + unused + "\n"
    snapshot = snapshot_from(runner)
    store = DeviceStore()
    store.record_probe_results(
        snapshot, "en7", [probe(f"192.0.2.{i}", "did_not_respond") for i in range(100, 140)], "job"
    )
    store.observe_snapshot(snapshot)
    ips = {a.ip for d in store.devices(snapshot, NOW) for a in d.addresses}
    assert not any(ip.startswith("192.0.2.1") and ip != "192.0.2.1" for ip in ips)


def test_stale_neighbors_from_a_previous_network_are_not_attributed():
    store = DeviceStore()
    store.observe_snapshot(snapshot_from(runner_with()))
    moved = runner_with()
    moved.overrides[("ifconfig", "-a", "-v")] = (
        (moved.directory / "ifconfig.txt")
        .read_text()
        .replace(
            "inet 192.0.2.10 netmask 0xffffff00 broadcast 192.0.2.255",
            "inet 203.0.113.10 netmask 0xffffff00 broadcast 203.0.113.255",
        )
    )
    snapshot = snapshot_from(moved)  # interfaces moved, neighbor caches still list the old network
    store.observe_snapshot(snapshot)
    current = [d for d in store.devices(snapshot, NOW) if d.in_current_network]
    assert not any(a.ip.startswith("192.0.2.") for d in current for a in d.addresses)
