"""Snapshot assembly: classification, default-route selection, gateways and honest gaps."""

from __future__ import annotations

from app.collectors import parsers
from app.snapshot import classify_interface
from conftest import WIRED_VPN, fixture_text, runner_with, snapshot_from

DEFAULT6_EN0 = """   route to: default
destination: default
       mask: default
    gateway: fe80::200:5eff:fe00:5301%en0
  interface: en0
      flags: <UP,GATEWAY,DONE,PRCLONING,GLOBAL>
"""


def by_id(items, key="id"):
    return {getattr(i, key): i for i in items}


def test_demo_interfaces_and_macs(demo_snapshot):
    interfaces = by_id(demo_snapshot.interfaces)
    wifi = interfaces["en7"]
    assert wifi.kind == "wifi" and wifi.display_name == "Wi-Fi" and wifi.hardware_port == "Wi-Fi"
    assert wifi.current_mac == "02:4e:58:00:00:07" and wifi.current_mac_status == "available"
    assert wifi.current_mac_locally_administered is True
    assert wifi.hardware_mac == "00:00:5e:00:53:07" and wifi.hardware_mac_status == "available"
    assert wifi.private_mac_mode == "unknown"  # never inferred from comparing MACs
    assert wifi.default_route_families == ["ipv4", "ipv6"]
    assert wifi.link_active is True and wifi.is_significant

    assert interfaces["en8"].kind == "ethernet" and interfaces["en8"].link_active is False
    assert not interfaces["en8"].is_significant
    tunnel = interfaces["utun3"]
    assert tunnel.kind == "tunnel" and tunnel.current_mac is None and tunnel.current_mac_status == "not_applicable"
    assert tunnel.is_significant  # has a routable address
    assert interfaces["lo0"].kind == "loopback" and not interfaces["lo0"].is_significant
    assert interfaces["awdl0"].kind == "virtual" and not interfaces["awdl0"].is_significant
    assert interfaces["bridge0"].display_name == "Thunderbolt Bridge"
    address = next(a for a in wifi.addresses if a.family == "ipv4")
    assert (address.network, address.scope_kind, address.broadcast) == ("192.0.2.0/24", "other", "192.0.2.255")


def test_demo_routes_and_selected_defaults(demo_snapshot):
    defaults = [r for r in demo_snapshot.routes if r.is_default]
    selected = [(r.family, r.interface_id) for r in defaults if r.is_selected_default]
    assert sorted(selected) == [("ipv4", "en7"), ("ipv6", "en7")]
    scoped = [r for r in defaults if r.is_scoped]
    assert {r.interface_id for r in scoped} == {"utun3"} and not any(r.is_selected_default for r in scoped)
    link_route = next(r for r in demo_snapshot.routes if r.destination == "192.0.2.0/24")
    assert link_route.gateway_kind == "link" and link_route.gateway_interface_id == "en7" and link_route.is_on_link
    loopback = next(r for r in demo_snapshot.routes if r.destination == "127.0.0.0/8")
    assert loopback.gateway_kind == "local" and loopback.is_loopback
    ll_entry = next(r for r in demo_snapshot.routes if r.destination == "192.0.2.20")
    assert ll_entry.is_link_layer_entry and ll_entry.has_expiry
    unresolved = next(r for r in demo_snapshot.routes if r.destination == "192.0.2.33")
    assert unresolved.is_link_layer_entry and unresolved.gateway_kind == "link"
    own = next(r for r in demo_snapshot.routes if r.destination == "2001:db8:10::10")
    assert own.interface_id == "lo0" and not own.is_link_layer_entry  # this Mac's own address
    assert len({r.id for r in demo_snapshot.routes}) == len(demo_snapshot.routes)


def test_demo_gateways(demo_snapshot):
    gateways = demo_snapshot.gateways
    v4 = next(g for g in gateways if g.ip == "192.0.2.1")
    assert (
        v4.is_selected_default
        and v4.mac == "02:00:5e:10:00:01"
        and v4.mac_status == "available"
        and v4.mac_source == "arp"
    )
    v6 = next(g for g in gateways if g.ip == "fe80::5e:10ff:fe00:1")
    assert v6.scope == "en7" and v6.mac_status == "available" and v6.mac_source == "ndp" and v6.is_router
    tunnel = next(g for g in gateways if g.ip == "198.51.100.1")
    assert tunnel.mac is None and tunnel.mac_status == "not_applicable" and not tunnel.is_selected_default
    assert gateways[0].is_selected_default  # selected defaults sort first


def test_demo_neighbors(demo_snapshot):
    neighbors = {(n.source, n.ip): n for n in demo_snapshot.neighbors}
    assert neighbors[("arp", "192.0.2.33")].state == "incomplete" and neighbors[("arp", "192.0.2.33")].mac is None
    assert neighbors[("arp", "192.0.2.21")].state == "expired" and neighbors[("arp", "192.0.2.21")].is_expired
    assert neighbors[("arp", "192.0.2.255")].is_broadcast
    assert neighbors[("arp", "224.0.0.251")].is_multicast and neighbors[("arp", "224.0.0.251")].state == "permanent"
    assert neighbors[("ndp", "2001:db8:10::10")].is_self
    assert neighbors[("ndp", "fe80::5e:10ff:fe00:1")].is_router
    assert neighbors[("ndp", "fe80::5e:10ff:fe00:1")].state == "reachable"


def test_demo_wifi_redacted_bssid(demo_snapshot):
    (wifi,) = demo_snapshot.wifi_associations
    assert wifi.interface_id == "en7" and wifi.status == "available" and wifi.associated
    assert wifi.ssid == "DemoNet" and wifi.ssid_status == "available"
    assert wifi.bssid is None and wifi.bssid_status == "permission_required"
    assert (wifi.channel, wifi.channel_band, wifi.rssi_dbm, wifi.noise_dbm) == (36, "5GHz", -58, -92)
    assert wifi.security == "WPA3 SAE"
    assert "Location Services" in (wifi.message or "")
    assert demo_snapshot.warnings == []


def test_wired_vpn_scenario(wired_snapshot):
    interfaces = by_id(wired_snapshot.interfaces)
    assert interfaces["en1"].kind == "wifi"  # Wi-Fi discovered from hardware ports, not assumed to be en0
    assert interfaces["en0"].kind == "ethernet" and interfaces["en0"].display_name == "Ethernet"
    assert interfaces["utun2"].default_route_families == ["ipv4"]
    assert interfaces["en0"].default_route_families == []

    selected = [r for r in wired_snapshot.routes if r.is_selected_default]
    assert [(r.family, r.interface_id, r.gateway_kind) for r in selected] == [("ipv4", "utun2", "link")]
    (scoped,) = [g for g in wired_snapshot.gateways if g.family == "ipv4"]
    assert scoped.ip == "10.20.30.1" and not scoped.is_selected_default and scoped.mac == "00:00:5e:00:53:01"

    (wifi,) = wired_snapshot.wifi_associations
    assert wifi.interface_id == "en1" and wifi.associated is False and wifi.status == "unavailable"
    assert wifi.ssid_status == "not_applicable"

    codes = {w.code for w in wired_snapshot.warnings}
    assert {"routes_ipv4_parse_issues", "neighbors_ipv4_parse_issues", "neighbors_ipv6_parse_issues"} <= codes
    assert "interfaces_parse_issues" in codes
    assert "no_default_route_ipv6" in codes  # kernel said "not in table"


def test_ipv6_only_without_ipv4_default():
    overrides = dict(WIRED_VPN)
    overrides[("netstat", "-rnW", "-f", "inet")] = "netstat_inet_no_default.txt"
    overrides[("route", "-n", "get", "default")] = "route_get_not_in_table.txt"
    runner = runner_with(overrides)
    runner.overrides[("route", "-n", "get", "-inet6", "default")] = DEFAULT6_EN0
    snapshot = snapshot_from(runner)
    assert not any(r.is_selected_default for r in snapshot.routes if r.family == "ipv4")
    assert any(w.code == "no_default_route_ipv4" and w.severity == "warning" for w in snapshot.warnings)
    selected6 = [g for g in snapshot.gateways if g.is_selected_default]
    assert [(g.ip, g.scope, g.mac_status) for g in selected6] == [("fe80::200:5eff:fe00:5301", "en0", "available")]


def test_unresolved_gateway_is_not_invented():
    runner = runner_with()
    runner.overrides[("arp", "-an")] = "? (192.0.2.20) at 2:0:5e:10:0:20 on en7 ifscope [ethernet]\n"
    runner.overrides[("netstat", "-rnW", "-f", "inet")] = (
        fixture_text("netstat_inet_legacy.txt").replace("10.20.30.1", "192.0.2.1").replace("en0", "en7")
    )
    runner.overrides[("netstat", "-rnW", "-f", "inet")] = runner.overrides[("netstat", "-rnW", "-f", "inet")].replace(
        "192.0.2.1         0:0:5e:0:53:1      UHLWIi         14       37     en7   1189\n", ""
    )
    snapshot = snapshot_from(runner)
    gateway = next(g for g in snapshot.gateways if g.ip == "192.0.2.1")
    assert gateway.mac is None and gateway.mac_status == "unavailable"


def test_incomplete_gateway_entry():
    runner = runner_with()
    runner.overrides[("arp", "-an")] = "? (192.0.2.1) at (incomplete) on en7 ifscope [ethernet]\n"
    netstat = (runner.directory / "netstat_inet.txt").read_text()
    runner.overrides[("netstat", "-rnW", "-f", "inet")] = "\n".join(
        line for line in netstat.splitlines() if not line.startswith("192.0.2.1          2:")
    )
    snapshot = snapshot_from(runner)
    gateway = next(g for g in snapshot.gateways if g.ip == "192.0.2.1")
    assert gateway.mac_status == "unavailable" and gateway.neighbor_state == "incomplete"


def test_arp_failure_falls_back_to_routing_table_link_layer_entry():
    snapshot = snapshot_from(runner_with(failures={("arp", "-an"): "timeout"}))
    gateway = next(g for g in snapshot.gateways if g.ip == "192.0.2.1")
    assert gateway.mac == "02:00:5e:10:00:01" and gateway.mac_status == "available"
    warning = next(w for w in snapshot.warnings if w.feature == "neighbors_ipv4")
    assert warning.code == "neighbors_ipv4_timeout"


def test_arp_failure_without_fallback_reports_error():
    runner = runner_with(failures={("arp", "-an"): "permission_denied"})
    netstat = (runner.directory / "netstat_inet.txt").read_text()
    runner.overrides[("netstat", "-rnW", "-f", "inet")] = "\n".join(
        line for line in netstat.splitlines() if not line.startswith("192.0.2.1          2:")
    )
    snapshot = snapshot_from(runner)
    gateway = next(g for g in snapshot.gateways if g.ip == "192.0.2.1")
    assert gateway.mac is None and gateway.mac_status == "error"


def test_networksetup_failure_marks_hardware_mac_error_and_uses_ifconfig_type_for_wifi():
    snapshot = snapshot_from(runner_with(failures={("networksetup", "-listallhardwareports"): "nonzero_exit"}))
    interfaces = by_id(snapshot.interfaces)
    assert interfaces["en7"].kind == "wifi"  # fallback: `type: Wi-Fi` on an en* interface
    assert interfaces["awdl0"].kind == "virtual"
    assert interfaces["en7"].hardware_mac is None and interfaces["en7"].hardware_mac_status == "error"
    assert interfaces["utun3"].hardware_mac_status == "not_applicable"
    assert any(w.code == "hardware_ports_nonzero_exit" and w.severity == "error" for w in snapshot.warnings)


def test_ifconfig_failure_gives_partial_snapshot():
    snapshot = snapshot_from(runner_with(failures={("ifconfig", "-a", "-v"): "timeout", ("ifconfig", "-a"): "timeout"}))
    assert snapshot.interfaces == []
    assert snapshot.routes  # other features still collected
    assert any(w.code == "interfaces_timeout" for w in snapshot.warnings)


def test_wifi_profiler_failure_keeps_ipconfig_data():
    snapshot = snapshot_from(runner_with(failures={("system_profiler", "SPAirPortDataType", "-json"): "timeout"}))
    (wifi,) = snapshot.wifi_associations
    assert wifi.ssid == "DemoNet" and wifi.signal_status == "error" and wifi.rssi_dbm is None


def test_wifi_all_sources_failed():
    runner = runner_with(
        failures={
            ("system_profiler", "SPAirPortDataType", "-json"): "timeout",
            ("ipconfig", "getsummary", "en7"): "timeout",
        }
    )
    (wifi,) = snapshot_from(runner).wifi_associations
    assert wifi.status == "error" and wifi.ssid is None and wifi.bssid is None


def test_classify_interface_rules():
    def iface(name, flags=(), os_type=None):
        return parsers.ParsedInterface(name=name, flags=list(flags), os_type=os_type)

    assert classify_interface(iface("en4"), parsers.HardwarePort("Wi-Fi", "en4", None), {"en4"}) == ("wifi", "Wi-Fi")
    assert classify_interface(iface("utun7", ["UP", "POINTOPOINT"]), None, set())[0] == "tunnel"
    assert classify_interface(iface("ppp0", ["UP"]), None, set()) == ("tunnel", "PPP link")
    assert classify_interface(iface("llw0", os_type="Wi-Fi"), None, set())[0] == "virtual"
    assert classify_interface(iface("en5", os_type="USB Ethernet"), None, set()) == ("ethernet", "Ethernet")
    assert classify_interface(iface("XHC0"), None, set()) == ("other", "Interface")
    assert classify_interface(
        iface("en2", os_type="IP over Thunderbolt"), parsers.HardwarePort("Thunderbolt 1", "en2", None), set()
    ) == (
        "other",
        "Thunderbolt 1",
    )


def test_zero_mac_is_not_reported_as_an_address():
    runner = runner_with({("ifconfig", "-a", "-v"): "ifconfig_verbose.txt"})
    interfaces = by_id(snapshot_from(runner).interfaces)
    assert interfaces["en9"].current_mac is None and interfaces["en9"].current_mac_status == "unavailable"


def test_failure_kinds_are_reported_as_they_happened():
    snapshot = snapshot_from(runner_with(failures={("route", "-n", "get", "default"): "timeout"}))
    assert any(w.code == "default_route_timeout" for w in snapshot.warnings)
    wifi_missing = {
        ("system_profiler", "SPAirPortDataType", "-json"): "missing_command",
        ("ipconfig", "getsummary", "en7"): "missing_command",
    }
    assert any(w.code == "wifi_missing_command" for w in snapshot_from(runner_with(failures=wifi_missing)).warnings)


def test_unparseable_output_is_a_parse_failure_not_an_empty_table():
    runner = runner_with()
    runner.overrides[("netstat", "-rnW", "-f", "inet")] = "Routing tables\n\nSomething else:\nnot a table\n"
    runner.overrides[("arp", "-an")] = "this is not arp output\n"
    snapshot = snapshot_from(runner)
    codes = {w.code: w for w in snapshot.warnings}
    assert "routes_ipv4_parse_error" in codes and "neighbors_ipv4_parse_error" in codes
    assert not [r for r in snapshot.routes if r.family == "ipv4"]


def test_one_failed_default_lookup_does_not_borrow_the_other_family():
    runner = runner_with(failures={("route", "-n", "get", "-inet6", "default"): "timeout"})
    runner.overrides[("route", "-n", "get", "default")] = (
        "   route to: default\ndestination: default\n       mask: default\n    gateway: 198.51.100.1\n"
        "  interface: utun3\n      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL>\n"
    )
    snapshot = snapshot_from(runner)
    selected = {r.family: r.interface_id for r in snapshot.routes if r.is_selected_default}
    assert selected["ipv4"] == "utun3"  # the fresh kernel answer
    assert selected["ipv6"] == "en7"  # table fallback, flagged below
    assert any(w.code == "default_route_ipv6_derived" for w in snapshot.warnings)
