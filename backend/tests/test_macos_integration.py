"""Read-only checks against the real macOS commands on this machine.

These run only on macOS. They make no assumptions about interface names, addresses or the
local network; they verify that the parsers understand this OS release's actual output.
The only probe sent is a single ICMP echo to 127.0.0.1 (never leaves the machine).
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime

import pytest

from app.collectors import parsers
from app.collectors.macos import MacOSCollector, MacOSProber
from app.collectors.runner import SubprocessRunner
from app.snapshot import build_snapshot

pytestmark = [pytest.mark.macos, pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS")]


@pytest.fixture(scope="module")
def collector():
    return MacOSCollector(SubprocessRunner())


@pytest.fixture(scope="module")
def core(collector):
    return collector.collect_core()


def test_core_commands_parse_cleanly(core):
    for feature in ("interfaces", "hardware_ports", "routes_ipv4", "routes_ipv6", "default_route"):
        result = core.features[feature]
        assert result.ok, f"{feature}: {result.message}"
        assert result.issue_count == 0, f"{feature}: {result.message}"
    names = {i.name for i in core.interfaces}
    assert any(i.name.startswith("lo") and "LOOPBACK" in i.flags for i in core.interfaces)
    assert core.routes_v4 and core.routes_v6 is not None
    assert all(r.interface in names or r.interface.startswith("lo") for r in core.routes_v4)


def test_wifi_detection_matches_networksetup(core):
    runner = SubprocessRunner()
    listing = runner.run("networksetup", ["-listallhardwareports"], 10)
    expected = [
        line.split(":", 1)[1].strip()
        for block in listing.stdout.split("\n\n")
        if any(line.strip() in ("Hardware Port: Wi-Fi", "Hardware Port: AirPort") for line in block.splitlines())
        for line in block.splitlines()
        if line.startswith("Device:")
    ]
    assert parsers.wifi_interface_names(core.hardware_ports, core.interfaces) == expected


def test_neighbor_tables_parse_cleanly(collector):
    neighbors = collector.collect_neighbors()
    for feature in ("neighbors_ipv4", "neighbors_ipv6"):
        assert neighbors.features[feature].ok and neighbors.features[feature].issue_count == 0, neighbors.features[
            feature
        ]


def test_snapshot_invariants(collector, core):
    neighbors = collector.collect_neighbors()
    snapshot = build_snapshot(
        host=collector.host_info(),
        is_demo=False,
        captured_at=datetime.now(UTC),
        core=core,
        neighbors=neighbors,
        wifi=None,
        collection=[],
    )
    assert snapshot.interfaces and snapshot.routes
    assert sum(r.is_selected_default for r in snapshot.routes if r.family == "ipv4") <= 1
    for gateway in snapshot.gateways:
        if gateway.mac_status == "available":
            assert parsers.normalize_mac(gateway.mac) == gateway.mac and gateway.mac != "00:00:00:00:00:00"
        else:
            assert gateway.mac is None
    for iface in snapshot.interfaces:
        assert iface.current_mac != "00:00:00:00:00:00"
        assert iface.private_mac_mode == "unknown"


def test_route_lookup_loopback(collector):
    import ipaddress

    result = collector.lookup_route(ipaddress.ip_address("127.0.0.1"), None)
    assert result.status == "ok" and result.parsed.interface.startswith("lo")


def test_wifi_metadata_statuses(collector, core):
    names = parsers.wifi_interface_names(core.hardware_ports, core.interfaces)
    if not names:
        pytest.skip("no Wi-Fi hardware port on this Mac")
    wifi = collector.collect_wifi(names)
    assert wifi.features["wifi"].ok or wifi.features["wifi"].message
    for name, summary in wifi.summaries.items():
        assert name in names
        assert not (summary.ssid and summary.ssid_redacted)


def test_ping_argument_construction_on_loopback():
    outcome = MacOSProber(SubprocessRunner()).probe("127.0.0.1", "lo0", 1000)
    assert outcome.result == "responded", outcome.message
