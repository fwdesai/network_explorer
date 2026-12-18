"""Deterministic demo/fixture mode.

``NETWORK_EXPLORER_MODE=fixture`` runs the real macOS parsing pipeline against sanitized,
version-controlled command output in ``app/demo_data``. Nothing is executed and no packets
are sent: the runner returns canned text and the prober simulates replies. All addresses
come from documentation ranges (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24,
2001:db8::/32) and MACs are synthetic, so demo data can never be mistaken for a real LAN.
"""

from __future__ import annotations

import hashlib
import ipaddress
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from app.collectors.macos import MacOSCollector
from app.collectors.parsers import PingOutcome
from app.collectors.runner import CommandResult, CommandStatus
from app.models import HostInfo

DEMO_DATA_DIR = Path(__file__).resolve().parent.parent / "demo_data"

# Command (name + args) -> file name inside the fixture directory.
COMMAND_FILES: dict[tuple[str, ...], str] = {
    ("ifconfig", "-a", "-v"): "ifconfig.txt",
    ("ifconfig", "-a"): "ifconfig.txt",
    ("networksetup", "-listallhardwareports"): "hardware_ports.txt",
    ("netstat", "-rnW", "-f", "inet"): "netstat_inet.txt",
    ("netstat", "-rnW", "-f", "inet6"): "netstat_inet6.txt",
    ("route", "-n", "get", "default"): "route_get_default.txt",
    ("route", "-n", "get", "-inet6", "default"): "route_get_default6.txt",
    ("arp", "-an"): "arp.txt",
    ("arp", "-anl"): "arp_l.txt",
    ("ndp", "-an"): "ndp.txt",
    ("system_profiler", "SPAirPortDataType", "-json"): "system_profiler_airport.json",
}

DEMO_NETWORKS = (
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
)


class FileFixtureRunner:
    """CommandRunner that serves canned output from a directory instead of running anything.

    ``failures`` simulates classified failures (e.g. ``{("arp", "-an"): "timeout"}``) and
    ``dynamic`` can synthesize output for argument-dependent commands such as route lookups.
    """

    def __init__(
        self,
        directory: Path,
        *,
        failures: dict[tuple[str, ...], CommandStatus] | None = None,
        overrides: dict[tuple[str, ...], str] | None = None,
        dynamic: Callable[[str, list[str]], str | None] | None = None,
    ):
        self.directory = directory
        self.failures = failures or {}
        self.overrides = overrides or {}
        self.dynamic = dynamic
        self.calls: list[tuple[str, ...]] = []

    def run(self, name: str, args: list[str], timeout: float) -> CommandResult:
        key = (name, *args)
        self.calls.append(key)
        started = datetime.now(UTC)
        if key in self.failures:
            status = self.failures[key]
            return CommandResult(
                name, list(args), status, 1 if status == "nonzero_exit" else None, "", "", 0.0, started
            )
        text = self.overrides.get(key)
        if text is None:
            if name == "ipconfig" and len(args) == 2 and args[0] == "getsummary":
                text = self._read(f"ipconfig_summary_{args[1]}.txt")
            elif name == "scutil":
                text = self._read("computer_name.txt")
            elif key in COMMAND_FILES:
                text = self._read(COMMAND_FILES[key])
            elif self.dynamic is not None:
                text = self.dynamic(name, list(args))
        if text is None:
            return CommandResult(name, list(args), "nonzero_exit", 1, "", "fixture: no output recorded", 0.0, started)
        return CommandResult(name, list(args), "ok", 0, text, "", 0.0, started)

    def _read(self, filename: str) -> str | None:
        path = self.directory / filename
        return path.read_text() if path.is_file() else None


def demo_route_lookup(name: str, args: list[str]) -> str | None:
    """Synthesize `route -n -v get` output for the demo network."""
    if name != "route" or "get" not in args:
        return None
    target = args[-1]
    text, _, zone = target.partition("%")
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None

    def block(destination: str, mask: str | None, gateway: str | None, interface: str, flags: str, ifa: str) -> str:
        lines = [f"   route to: {target}", f"destination: {destination}"]
        if mask:
            lines.append(f"       mask: {mask}")
        if gateway:
            lines.append(f"    gateway: {gateway}")
        lines += [
            f"  interface: {interface}",
            f"      flags: <{flags}>",
            " recvpipe  sendpipe  ssthresh  rtt,msec    rttvar  hopcount      mtu     expire",
            "       0         0         0         0         0         0      1500         0 ",
            "",
            "locks:  inits: ",
            "sockaddrs: <DST,GATEWAY,NETMASK,IFP,IFA>",
            f" {destination} {gateway or interface} {mask or destination} {interface}:2.4e.58.0.0.7 {ifa}",
        ]
        return "\n".join(lines) + "\n"

    if isinstance(address, ipaddress.IPv4Address):
        if address.is_loopback:
            return block("127.0.0.1", None, None, "lo0", "UP,HOST,DONE,LOCAL", "127.0.0.1")
        if address in ipaddress.IPv4Network("192.0.2.0/24"):
            return block("192.0.2.0", "255.255.255.0", None, "en7", "UP,DONE,CLONING", "192.0.2.10")
        if address in ipaddress.IPv4Network("198.51.100.0/24"):
            return block("198.51.100.1", None, "198.51.100.10", "utun3", "UP,HOST,DONE", "198.51.100.10")
        if address in ipaddress.IPv4Network("203.0.113.0/24"):
            return block(
                "203.0.113.0",
                "255.255.255.0",
                "198.51.100.1",
                "utun3",
                "UP,GATEWAY,DONE,STATIC,PRCLONING",
                "198.51.100.10",
            )
        return block("default", "default", "192.0.2.1", "en7", "UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL", "192.0.2.10")
    if address.is_loopback:
        return block("::1", None, None, "lo0", "UP,HOST,DONE,LOCAL", "::1")
    if address.is_link_local:
        interface = zone or "en7"
        return block(
            f"fe80::%{interface}",
            "ffff:ffff:ffff:ffff::",
            None,
            interface,
            "UP,DONE,CLONING,IFSCOPE",
            "fe80::4e:58ff:fe00:7",
        )
    if address in ipaddress.IPv6Network("2001:db8:10::/64"):
        return block("2001:db8:10::", "ffff:ffff:ffff:ffff::", None, "en7", "UP,DONE,CLONING", "2001:db8:10::10")
    return block(
        "default", "default", "fe80::5e:10ff:fe00:1%en7", "en7", "UP,GATEWAY,DONE,PRCLONING,GLOBAL", "2001:db8:10::10"
    )


class DemoCollector(MacOSCollector):
    """The macOS collector wired to canned demo output."""

    is_demo = True

    def __init__(self, directory: Path = DEMO_DATA_DIR):
        super().__init__(FileFixtureRunner(directory, dynamic=demo_route_lookup), platform_supported=True)

    def host_info(self) -> HostInfo:
        return HostInfo(display_name="Demo Mac", platform="macOS (demo data)", os_version="15.0", architecture="arm64")


# Deterministic simulated replies for the demo subnet.
DEMO_RESPONDERS = {"192.0.2.1", "192.0.2.20", "192.0.2.42", "192.0.2.77", "192.0.2.150"}
DEMO_PROBE_ERRORS = {"192.0.2.99"}


class FixtureProber:
    """Simulates ICMP probes without emitting any network traffic."""

    is_simulated = True

    def __init__(self, delay_seconds: float = 0.03, responders: set[str] | None = None):
        self.delay_seconds = delay_seconds
        self.responders = DEMO_RESPONDERS if responders is None else responders
        self.probed: list[str] = []

    def probe(self, ip: str, interface_id: str, timeout_ms: int) -> PingOutcome:
        self.probed.append(ip)
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        if ip in DEMO_PROBE_ERRORS:
            return PingOutcome("error", None, "simulated probe error")
        if ip in self.responders:
            digest = hashlib.sha256(ip.encode()).digest()
            return PingOutcome("responded", round(1 + digest[0] / 32, 2), None)
        return PingOutcome("did_not_respond", None, None)
