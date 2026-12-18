from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.collectors.fixture import DEMO_DATA_DIR, FileFixtureRunner, demo_route_lookup  # noqa: E402
from app.collectors.macos import MacOSCollector  # noqa: E402
from app.snapshot import build_snapshot  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "macos"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def runner_with(overrides: dict[tuple[str, ...], str] | None = None, failures=None, base: Path = DEMO_DATA_DIR):
    """Fixture runner over the demo data with selected commands replaced by test fixtures."""
    resolved = {key: fixture_text(name) for key, name in (overrides or {}).items()}
    return FileFixtureRunner(base, overrides=resolved, failures=failures, dynamic=demo_route_lookup)


WIRED_VPN = {
    ("ifconfig", "-a", "-v"): "ifconfig_wired_legacy.txt",
    ("networksetup", "-listallhardwareports"): "hardware_ports_wired.txt",
    ("netstat", "-rnW", "-f", "inet"): "netstat_inet_vpn.txt",
    ("netstat", "-rnW", "-f", "inet6"): "netstat_inet6_ipv6only.txt",
    ("route", "-n", "get", "default"): "route_get_vpn.txt",
    ("route", "-n", "get", "-inet6", "default"): "route_get_not_in_table.txt",
    ("arp", "-an"): "arp_mixed.txt",
    ("arp", "-anl"): "arp_l_mixed.txt",
    ("ndp", "-an"): "ndp_mixed.txt",
    ("ipconfig", "getsummary", "en1"): "ipconfig_summary_inactive.txt",
}


def snapshot_from(runner, *, wifi: bool = True, is_demo: bool = False):
    collector = MacOSCollector(runner)
    core = collector.collect_core()
    neighbors = collector.collect_neighbors()
    from app.collectors import parsers

    wifi_collection = (
        collector.collect_wifi(parsers.wifi_interface_names(core.hardware_ports, core.interfaces)) if wifi else None
    )
    return build_snapshot(
        host=collector.host_info(),
        is_demo=is_demo,
        captured_at=datetime(2026, 1, 1, tzinfo=UTC),
        core=core,
        neighbors=neighbors,
        wifi=wifi_collection,
        collection=[],
    )


@pytest.fixture
def demo_snapshot():
    return snapshot_from(runner_with(), is_demo=True)


@pytest.fixture
def wired_snapshot():
    return snapshot_from(runner_with(WIRED_VPN))


@pytest.fixture
def anyio_backend():
    return "asyncio"
