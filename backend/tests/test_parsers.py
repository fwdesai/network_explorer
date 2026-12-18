"""Pure parser tests against sanitized macOS command output."""

from __future__ import annotations

import pytest

from app.collectors import parsers as p
from conftest import fixture_text

# --- helpers -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2:0:5e:10:0:1", "02:00:5e:10:00:01"),
        ("0:0:5e:0:53:1", "00:00:5e:00:53:01"),
        ("AA:BB:CC:DD:EE:FF", "aa:bb:cc:dd:ee:ff"),
        ("0.0.5e.0.53.10", "00:00:5e:00:53:10"),
        ("zz:zz:zz:zz:zz:zz", None),
        ("aa:bb:cc", None),
        ("(incomplete)", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_mac(raw, expected):
    assert p.normalize_mac(raw) == expected


def test_mac_bits():
    assert p.is_locally_administered("02:00:5e:00:53:01") is True
    assert p.is_locally_administered("00:00:5e:00:53:01") is False
    assert p.is_locally_administered(None) is None
    assert p.is_multicast_mac("01:00:5e:00:00:fb") is True


@pytest.mark.parametrize(
    ("mask", "prefix"),
    [
        ("0xffffff00", 24),
        ("0xfffffc00", 22),
        ("0xffffffff", 32),
        ("0x00000000", 0),
        ("255.255.255.0", 24),
        ("255.255.0.0", 16),
        ("24", 24),
        ("0xff00ff00", None),  # non-contiguous
        ("255.0.255.0", None),
        ("garbage", None),
        ("33", None),
    ],
)
def test_netmask_to_prefix(mask, prefix):
    assert p.netmask_to_prefix(mask) == prefix


def test_ipv6_mask_to_prefix():
    assert p.ipv6_mask_to_prefix("ffff:ffff:ffff:ffff::") == 64
    assert p.ipv6_mask_to_prefix("ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff") == 128
    assert p.ipv6_mask_to_prefix("ffff::ffff") is None
    assert p.ipv6_mask_to_prefix("nope") is None


def test_address_scope_kind():
    assert p.address_scope_kind("127.0.0.1") == "host"
    assert p.address_scope_kind("fe80::1") == "link"
    assert p.address_scope_kind("169.254.1.1") == "link"
    assert p.address_scope_kind("10.20.30.5") == "private"
    assert p.address_scope_kind("100.64.0.1") == "shared"
    assert p.address_scope_kind("fd00::1") == "unique_local"
    assert p.address_scope_kind("8.8.8.8") == "global"
    assert p.address_scope_kind("192.0.2.1") == "other"  # documentation range


# --- ifconfig ----------------------------------------------------------------------------


def test_ifconfig_legacy_multiple_interfaces():
    interfaces, issues = p.parse_ifconfig(fixture_text("ifconfig_wired_legacy.txt"))
    by_name = {i.name: i for i in interfaces}
    assert list(by_name) == ["lo0", "gif0", "stf0", "en0", "en1", "utun2", "ipsec0"]

    en0 = by_name["en0"]
    assert en0.mac == "00:00:5e:00:53:10"
    assert en0.status == "active"
    assert en0.media == "autoselect (1000baseT <full-duplex>)"
    ipv4 = [a for a in en0.addresses if a.family == "ipv4"]
    assert [(a.ip, a.prefix_length) for a in ipv4] == [("10.20.30.5", 24), ("10.20.30.6", 24)]  # dotted + hex masks
    ipv6 = [a for a in en0.addresses if a.family == "ipv6"]
    assert ipv6[0].ip == "fe80::200:5eff:fe00:5310" and ipv6[0].scope == "en0" and ipv6[0].scope_id == "0x4"
    assert "temporary" in ipv6[2].flags and "deprecated" in ipv6[2].flags

    assert by_name["en1"].status == "inactive"
    assert by_name["en1"].mac == "02:00:5e:00:53:11"  # leading zeros restored
    assert by_name["gif0"].mac is None and by_name["gif0"].addresses == []  # no MAC
    assert by_name["stf0"].flags == []

    utun = by_name["utun2"]
    assert utun.addresses[0].peer == "172.16.5.1"
    assert utun.addresses[0].prefix_length == 32
    assert "POINTOPOINT" in utun.flags

    ipsec = by_name["ipsec0"]
    assert ipsec.addresses[0].ip == "172.16.9.9"
    assert ipsec.addresses[1].prefix_length is None  # non-contiguous mask kept as unknown
    assert ipsec.addresses[1].raw_netmask == "0xff00ff00"

    reasons = [i.reason for i in issues]
    assert any("inet" in r for r in reasons)  # "inet not-an-address"
    assert any("header" in r for r in reasons)  # malformed header line


def test_ifconfig_verbose_type_index_and_ignored_lines():
    interfaces, issues = p.parse_ifconfig(fixture_text("ifconfig_verbose.txt"))
    assert issues == []
    by_name = {i.name: i for i in interfaces}
    en3 = by_name["en3"]
    assert en3.index == 12 and en3.os_type == "Wi-Fi" and en3.status == "active"
    assert [a.ip for a in en3.addresses] == ["fe80::400:5eff:fe00:5333", "192.0.2.44"]
    assert by_name["bridge0"].os_type is None  # bridge "member:" lines are not addresses
    assert by_name["en9"].mac == "00:00:00:00:00:00"
    assert p.is_zero_mac(by_name["en9"].mac)


def test_ifconfig_empty_input():
    assert p.parse_ifconfig("") == ([], [])


# --- networksetup ------------------------------------------------------------------------


def test_hardware_ports_wifi_not_en0():
    ports, issues = p.parse_hardware_ports(fixture_text("hardware_ports_wired.txt"))
    assert issues == []
    assert [(x.name, x.device) for x in ports] == [("Ethernet", "en0"), ("Bluetooth PAN", "en5"), ("Wi-Fi", "en1")]
    assert ports[1].mac is None  # "N/A"
    assert p.wifi_devices(ports) == ["en1"]  # VLAN section ignored


def test_hardware_ports_absent_wifi():
    ports, _ = p.parse_hardware_ports(fixture_text("hardware_ports_no_wifi.txt"))
    assert p.wifi_devices(ports) == []


def test_hardware_ports_airport_name_and_field_order():
    ports, issues = p.parse_hardware_ports(fixture_text("hardware_ports_airport_reordered.txt"))
    assert issues == []
    assert ports[0].device == "en1" and ports[0].mac == "00:00:5e:00:53:02"
    assert p.wifi_devices(ports) == ["en1"]


def test_hardware_ports_unexpected_preamble():
    _, issues = p.parse_hardware_ports("Something odd\nHardware Port: Wi-Fi\nDevice: en2\n")
    assert len(issues) == 1


# --- netstat -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "flags", "expected"),
    [
        ("default", "UGSc", ("0.0.0.0/0", 0)),
        ("127", "UCS", ("127.0.0.0/8", 8)),
        ("169.254", "UCS", ("169.254.0.0/16", 16)),
        ("10.20.30", "UCS", ("10.20.30.0/24", 24)),  # never wider than the printed octets
        ("192.0.2", "UCS", ("192.0.2.0/24", 24)),
        ("172.16.4/22", "UCS", ("172.16.4.0/22", 22)),
        ("198.51.100.128/25", "UCS", ("198.51.100.128/25", 25)),
        ("172.16/12", "UGSc", ("172.16.0.0/12", 12)),
        ("224.0.0/4", "UmCS", ("224.0.0.0/4", 4)),
        ("10.20.30.1", "UHLWIir", ("10.20.30.1", 32)),
        ("10.20.30.1/32", "UCS", ("10.20.30.1/32", 32)),
        ("10.8", "UH", ("10.8.0.0", 32)),
    ],
)
def test_ipv4_destination_shorthand(raw, flags, expected):
    assert p.normalize_ipv4_destination(raw, flags) == expected


def test_ipv4_destination_rejects_garbage():
    for raw in ("300.1", "a.b", "10.0&0xffff00ff", "10.0.0.0/40"):
        with pytest.raises(ValueError):
            p.normalize_ipv4_destination(raw, "U")


def test_netstat_vpn_multiple_defaults_and_link_entries():
    routes, issues = p.parse_netstat_routes(fixture_text("netstat_inet_vpn.txt"), "ipv4")
    assert len(issues) == 1 and "unparseable" in issues[0].reason  # "garbage row"
    defaults = [r for r in routes if r.destination == "0.0.0.0/0"]
    assert [(d.gateway_kind, d.interface, "I" in d.flags) for d in defaults] == [
        ("link", "utun2", False),
        ("ip", "en0", True),
    ]
    link = next(r for r in routes if r.destination_raw == "10.20.30/24")
    assert (
        link.destination == "10.20.30.0/24"
        and link.gateway_kind == "link"
        and link.link_index == 4
        and link.expire_raw == "!"
    )
    arp_row = next(r for r in routes if r.destination_raw == "10.20.30.1")
    assert arp_row.gateway_kind == "mac" and arp_row.gateway == "00:00:5e:00:53:01" and arp_row.expire_raw == "1170"
    host_via = next(r for r in routes if r.destination_raw == "198.51.100.7")
    assert host_via.destination == "198.51.100.7" and host_via.gateway == "10.20.30.1"
    assert next(r for r in routes if r.destination_raw == "172.16/12").destination == "172.16.0.0/12"


def test_netstat_legacy_refs_use_columns_and_section_selection():
    routes, issues = p.parse_netstat_routes(fixture_text("netstat_inet_legacy.txt"), "ipv4")
    assert issues == []
    assert [r.destination for r in routes] == [
        "0.0.0.0/0",
        "10.20.30.0/24",
        "10.20.30.1",
        "10.8.0.0/16",
        "127.0.0.0/8",
        "127.0.0.1",
    ]
    assert routes[2].interface == "en0" and routes[2].expire_raw == "1189"
    v6, _ = p.parse_netstat_routes(fixture_text("netstat_inet_legacy.txt"), "ipv6")
    assert [r.destination for r in v6] == ["::1"] and v6[0].interface == "lo0"


def test_netstat_ipv6_scopes_and_defaults():
    routes, issues = p.parse_netstat_routes(fixture_text("netstat_inet6_ipv6only.txt"), "ipv6")
    assert issues == []
    defaults = [r for r in routes if r.destination == "::/0"]
    assert len(defaults) == 3
    assert defaults[0].gateway == "fe80::200:5eff:fe00:5301" and defaults[0].gateway_scope == "en0"
    assert defaults[2].gateway == "fe80::" and defaults[2].gateway_scope == "utun2"
    scoped_net = next(r for r in routes if r.destination_raw == "fe80::%en0/64")
    assert scoped_net.destination == "fe80::/64" and scoped_net.destination_scope == "en0"
    host = next(r for r in routes if r.destination_raw == "fe80::1%lo0")
    assert host.destination == "fe80::1" and host.prefix_length == 128 and host.link_index == 1
    multicast = next(r for r in routes if r.destination_raw == "ff02::%en0/32")
    assert multicast.destination == "ff02::/32"


def test_netstat_missing_section_reports_issue():
    _, issues = p.parse_netstat_routes(fixture_text("netstat_inet_no_default.txt"), "ipv6")
    assert issues and "no Internet6" in issues[0].reason


def test_netstat_row_before_header():
    _, issues = p.parse_netstat_routes("Internet:\ndefault 10.0.0.1 UG en0\n", "ipv4")
    assert issues[0].reason == "route row before header"


def test_classify_gateway():
    assert p.classify_gateway("link#17") == ("link#17", "link", None, 17)
    assert p.classify_gateway("fe80::1%en0") == ("fe80::1", "ip", "en0", None)
    assert p.classify_gateway("0:0:5e:0:53:1") == ("00:00:5e:00:53:01", "mac", None, None)
    assert p.classify_gateway("utun3") == ("utun3", "interface", None, None)
    assert p.classify_gateway("???")[1] == "other"


# --- arp / ndp ---------------------------------------------------------------------------


def test_arp_complete_incomplete_permanent_published_malformed():
    entries, issues = p.parse_arp(fixture_text("arp_mixed.txt"))
    by_ip = {e.ip: e for e in entries}
    assert by_ip["10.20.30.1"].mac == "00:00:5e:00:53:01" and by_ip["10.20.30.1"].ifscope
    assert by_ip["10.20.30.2"].mac == "00:00:5e:00:53:02"  # named host still parsed
    assert by_ip["10.20.30.40"].incomplete and by_ip["10.20.30.40"].mac is None
    assert by_ip["10.20.30.41"].permanent
    assert by_ip["10.20.30.42"].published
    assert by_ip["224.0.0.251"].permanent and by_ip["224.0.0.251"].hw_type == "ethernet"
    assert len(issues) == 3  # invalid IP, invalid MAC, nonsense line


def test_arp_expiry():
    entries, issues = p.parse_arp_expiry(fixture_text("arp_l_mixed.txt"))
    by_ip = {e.ip: e for e in entries}
    assert by_ip["10.20.30.1"].has_timer and not by_ip["10.20.30.1"].expired
    assert by_ip["10.20.30.2"].expired
    assert not by_ip["10.20.30.41"].has_timer
    assert len(issues) == 1


def test_ndp_states_flags_and_malformed():
    entries, issues = p.parse_ndp(fixture_text("ndp_mixed.txt"))
    by_ip = {(e.ip, e.scope): e for e in entries}
    router = by_ip[("2001:db8:30::1", None)]
    assert router.state_letter == "S" and router.router and router.mac == "00:00:5e:00:53:01"
    own = by_ip[("2001:db8:30::5", None)]
    assert own.permanent and own.state_letter == "R"
    incomplete = by_ip[("2001:db8:30::77", None)]
    assert incomplete.incomplete and incomplete.expired and incomplete.probes == 3 and incomplete.state_letter == "I"
    linklocal = by_ip[("fe80::200:5eff:fe00:5301", "en0")]
    assert linklocal.router and linklocal.state_letter == "R"
    proxy = by_ip[("fe80::42", "en0")]
    assert proxy.proxy and proxy.expired
    assert len(issues) == 2  # bad address, bad MAC


# --- route get ---------------------------------------------------------------------------


def test_route_get_default_next_hop():
    parsed = p.parse_route_get(fixture_text("route_get_default.txt"))
    assert parsed.status == "ok"
    assert (parsed.destination, parsed.mask, parsed.gateway, parsed.interface) == (
        "default",
        "default",
        "10.20.30.1",
        "en0",
    )
    assert "GATEWAY" in parsed.flags and parsed.metrics["mtu"] == "1500"
    assert parsed.if_address is None


def test_route_get_on_link_host():
    parsed = p.parse_route_get(fixture_text("route_get_onlink.txt"))
    assert parsed.gateway is None and parsed.interface == "en0" and "HOST" in parsed.flags
    assert parsed.metrics["expire"] == "1181"


def test_route_get_vpn_interface_route():
    parsed = p.parse_route_get(fixture_text("route_get_vpn.txt"))
    assert parsed.interface == "utun2" and parsed.gateway is None and parsed.destination == "default"


def test_route_get_verbose_reports_source_address():
    parsed = p.parse_route_get(fixture_text("route_get_verbose.txt"))
    assert parsed.status == "ok" and parsed.if_address == "10.20.30.5"
    assert parsed.route_to == "203.0.113.9"


def test_route_get_ipv6_mask():
    parsed = p.parse_route_get(fixture_text("route_get_ipv6_onlink.txt"))
    assert parsed.destination == "2001:db8:30::" and p.ipv6_mask_to_prefix(parsed.mask) == 64


def test_route_get_not_in_table_and_unsupported_output():
    assert p.parse_route_get("", fixture_text("route_get_not_in_table.txt")).status == "not_in_table"
    garbage = p.parse_route_get(fixture_text("route_get_garbage.txt"))
    assert garbage.status == "error" and garbage.message


# --- Wi-Fi metadata ----------------------------------------------------------------------


def test_ipconfig_summary_ignores_nested_data():
    summary = p.parse_ipconfig_summary(fixture_text("ipconfig_summary_redacted_bssid.txt"))
    assert summary.ssid == "DemoNet Upstairs"  # nested DHCP packet text is ignored
    assert summary.bssid is None and summary.bssid_redacted
    assert summary.link_active is True and summary.security == "WPA2_PSK"


def test_ipconfig_summary_all_redacted():
    summary = p.parse_ipconfig_summary(fixture_text("ipconfig_summary_all_redacted.txt"))
    assert summary.ssid is None and summary.ssid_redacted and summary.bssid_redacted


def test_ipconfig_summary_bssid_values():
    assert p.parse_ipconfig_summary(fixture_text("ipconfig_summary_bssid_valid.txt")).bssid == "02:00:5e:00:53:aa"
    invalid = p.parse_ipconfig_summary(fixture_text("ipconfig_summary_bssid.txt"))
    assert invalid.bssid is None and not invalid.bssid_redacted


def test_system_profiler_connected_ignores_nearby_networks():
    result, issues = p.parse_system_profiler_airport(fixture_text("system_profiler_connected.json"))
    assert issues == []
    en3 = result["en3"]
    assert (en3.status, en3.ssid, en3.channel, en3.band, en3.width) == ("connected", "DemoNet", 149, "5GHz", "80MHz")
    assert (en3.rssi_dbm, en3.noise_dbm, en3.tx_rate_mbps) == (-61, -94, 864.0)
    assert en3.security == "WPA3 Transition"
    assert "NeighborNetwork" not in repr(result)


def test_system_profiler_redacted_and_off():
    redacted, _ = p.parse_system_profiler_airport(fixture_text("system_profiler_redacted.json"))
    assert redacted["en3"].ssid is None and redacted["en3"].ssid_redacted and redacted["en3"].channel == 6
    off, _ = p.parse_system_profiler_airport(fixture_text("system_profiler_off.json"))
    assert off["en3"].status == "off"


def test_system_profiler_invalid_json():
    result, issues = p.parse_system_profiler_airport("{not json")
    assert result == {} and issues


def test_humanize_security():
    assert p.humanize_security("WPA3_SAE") == "WPA3 SAE"
    assert p.humanize_security("spairport_security_mode_wpa2_personal") == "WPA2 Personal"
    assert p.humanize_security("") is None


# --- ping --------------------------------------------------------------------------------


def test_parse_ping():
    stdout = "1 packets transmitted, 1 packets received, 0.0% packet loss\nround-trip min/avg/max/stddev = 6.370/6.370/6.370/0.000 ms\n"
    assert p.parse_ping(stdout, 0).rtt_ms == pytest.approx(6.37)
    assert p.parse_ping("", 2).result == "did_not_respond"
    assert p.parse_ping("", 68).result == "error"
