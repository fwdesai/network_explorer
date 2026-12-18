"""macOS collector: runs allowlisted system commands and parses their output.

Every command goes through a ``CommandRunner`` so tests can substitute canned output, and
each feature reports success, partial parse, or a classified failure independently. One
failing command never prevents the others from being collected.
"""

from __future__ import annotations

import ipaddress
import platform
import socket
from datetime import UTC, datetime

from app.collectors import parsers
from app.collectors.base import (
    CoreCollection,
    FeatureResult,
    IPAddress,
    NeighborCollection,
    RouteLookupRaw,
    WifiCollection,
)
from app.collectors.runner import CommandResult, CommandRunner
from app.models import HostInfo

TIMEOUT_FAST = 5.0
TIMEOUT_PROFILER = 25.0


def _failure(feature: str, result: CommandResult) -> FeatureResult:
    return FeatureResult(feature=feature, ok=False, error_kind=result.status, message=result.describe())  # type: ignore[arg-type]


def _parsed(feature: str, issues: list[parsers.ParseIssue], command: str, records: int | None = None) -> FeatureResult:
    """Success (possibly partial) - unless nothing at all was understood, which is a parse failure.

    An empty but well-formed table (no lines, or only a header) has no issues and stays a success.
    """
    if issues and records == 0:
        return FeatureResult(
            feature=feature,
            ok=False,
            error_kind="parse_error",
            issue_count=len(issues),
            message=f"`{command}` output was not understood ({issues[0].reason}); the format may have changed.",
        )
    message = None
    if issues:
        message = f"{len(issues)} line(s) of `{command}` output could not be parsed and were skipped."
    return FeatureResult(feature=feature, ok=True, issue_count=len(issues), message=message)


class MacOSCollector:
    is_demo = False

    def __init__(self, runner: CommandRunner, *, platform_supported: bool = True):
        self.runner = runner
        self.platform_supported = platform_supported

    # -- host ---------------------------------------------------------------------------

    def host_info(self) -> HostInfo:
        name = None
        result = self.runner.run("scutil", ["--get", "ComputerName"], TIMEOUT_FAST)
        if result.ok and result.stdout.strip():
            name = result.stdout.strip().splitlines()[0][:80]
        version = platform.mac_ver()[0] or None
        return HostInfo(
            display_name=name or socket.gethostname().split(".")[0] or "This Mac",
            platform="macOS",
            os_version=version,
            architecture=platform.machine() or None,
        )

    # -- core: interfaces, hardware ports, routes, default route ---------------------------

    def collect_core(self) -> CoreCollection:
        core = CoreCollection(collected_at=datetime.now(UTC))

        result = self.runner.run("ifconfig", ["-a", "-v"], TIMEOUT_FAST)
        if not result.ok:  # very old releases may not accept -v together with -a
            fallback = self.runner.run("ifconfig", ["-a"], TIMEOUT_FAST)
            result = fallback if fallback.ok else result
        if result.ok:
            core.interfaces, issues = parsers.parse_ifconfig(result.stdout)
            if not core.interfaces:
                core.interfaces = None
                core.features["interfaces"] = FeatureResult(
                    "interfaces", ok=False, error_kind="parse_error", message="No interfaces could be parsed."
                )
            else:
                core.features["interfaces"] = _parsed("interfaces", issues, "ifconfig")
        else:
            core.features["interfaces"] = _failure("interfaces", result)

        result = self.runner.run("networksetup", ["-listallhardwareports"], TIMEOUT_FAST)
        if result.ok:
            ports, issues = parsers.parse_hardware_ports(result.stdout)
            core.features["hardware_ports"] = _parsed("hardware_ports", issues, "networksetup", len(ports))
            core.hardware_ports = ports if core.features["hardware_ports"].ok else None
        else:
            core.features["hardware_ports"] = _failure("hardware_ports", result)

        for family, flag, attr, feature in (
            ("ipv4", "inet", "routes_v4", "routes_ipv4"),
            ("ipv6", "inet6", "routes_v6", "routes_ipv6"),
        ):
            result = self.runner.run("netstat", ["-rnW", "-f", flag], TIMEOUT_FAST)
            if result.ok:
                routes, issues = parsers.parse_netstat_routes(result.stdout, family)  # type: ignore[arg-type]
                core.features[feature] = _parsed(feature, issues, "netstat", len(routes))
                setattr(core, attr, routes if core.features[feature].ok else None)
            else:
                core.features[feature] = _failure(feature, result)

        # Each family is looked up independently; a failed lookup leaves that family's answer
        # empty (the snapshot then falls back to the routing table and says so).
        failures: list[CommandResult] = []
        for args, attr in (
            (["-n", "get", "default"], "default_v4"),
            (["-n", "get", "-inet6", "default"], "default_v6"),
        ):
            result = self.runner.run("route", args, TIMEOUT_FAST)
            if result.ok or "not in table" in (result.stdout + result.stderr):
                setattr(core, attr, parsers.parse_route_get(result.stdout, result.stderr))
            else:
                failures.append(result)
        core.features["default_route"] = (
            FeatureResult("default_route", ok=True)
            if not failures
            else FeatureResult(
                "default_route",
                ok=False,
                error_kind=failures[0].status,  # type: ignore[arg-type]
                message="; ".join(f.describe() for f in failures),
            )
        )
        return core

    # -- neighbors -------------------------------------------------------------------------

    def collect_neighbors(self) -> NeighborCollection:
        collection = NeighborCollection(collected_at=datetime.now(UTC))
        result = self.runner.run("arp", ["-an"], TIMEOUT_FAST)
        if result.ok:
            arp, issues = parsers.parse_arp(result.stdout)
            collection.features["neighbors_ipv4"] = _parsed("neighbors_ipv4", issues, "arp -an", len(arp))
            collection.arp = arp if collection.features["neighbors_ipv4"].ok else None
            expiry = self.runner.run("arp", ["-anl"], TIMEOUT_FAST)
            if expiry.ok:
                collection.arp_expiry, _ = parsers.parse_arp_expiry(expiry.stdout)
        else:
            collection.features["neighbors_ipv4"] = _failure("neighbors_ipv4", result)

        result = self.runner.run("ndp", ["-an"], TIMEOUT_FAST)
        if result.ok:
            ndp, issues = parsers.parse_ndp(result.stdout)
            collection.features["neighbors_ipv6"] = _parsed("neighbors_ipv6", issues, "ndp -an", len(ndp))
            collection.ndp = ndp if collection.features["neighbors_ipv6"].ok else None
        else:
            collection.features["neighbors_ipv6"] = _failure("neighbors_ipv6", result)
        return collection

    # -- Wi-Fi association metadata (optional) -------------------------------------------

    def collect_wifi(self, interfaces: list[str]) -> WifiCollection:
        collection = WifiCollection(collected_at=datetime.now(UTC))
        if not interfaces:
            collection.features["wifi"] = FeatureResult("wifi", ok=True, message="No Wi-Fi hardware port reported.")
            return collection
        any_ok = False
        failures: list[CommandResult] = []
        for name in interfaces:
            if not parsers.INTERFACE_NAME_RE.match(name):
                continue
            result = self.runner.run("ipconfig", ["getsummary", name], TIMEOUT_FAST)
            if result.ok:
                collection.summaries[name] = parsers.parse_ipconfig_summary(result.stdout)
                any_ok = True
            else:
                collection.summary_errors[name] = result.describe()
                failures.append(result)

        result = self.runner.run("system_profiler", ["SPAirPortDataType", "-json"], TIMEOUT_PROFILER)
        if result.ok:
            collection.profiler, issues = parsers.parse_system_profiler_airport(result.stdout)
            if issues:
                collection.profiler_error = issues[0].reason
            any_ok = True
        else:
            collection.profiler_error = result.describe()
            failures.append(result)

        if any_ok:
            collection.features["wifi"] = FeatureResult("wifi", ok=True)
        else:
            collection.features["wifi"] = FeatureResult(
                "wifi",
                ok=False,
                error_kind=failures[0].status if failures else "parse_error",  # type: ignore[arg-type]
                message="; ".join([*collection.summary_errors.values(), collection.profiler_error or ""]).strip("; "),
            )
        return collection

    # -- route lookup ----------------------------------------------------------------------

    def lookup_route(self, address: IPAddress, zone: str | None) -> RouteLookupRaw:
        if not self.platform_supported:
            return RouteLookupRaw("unsupported", None, "Route lookup requires macOS.")
        target = str(address)
        if zone:
            target = f"{target}%{zone}"
        args = ["-n", "-v", "get"]
        if isinstance(address, ipaddress.IPv6Address):
            args.append("-inet6")
        args.append(target)
        result = self.runner.run("route", args, TIMEOUT_FAST)
        if not result.ok and "not in table" not in (result.stdout + result.stderr):
            return RouteLookupRaw("error", None, result.describe())
        parsed = parsers.parse_route_get(result.stdout, result.stderr)
        if parsed.status == "not_in_table":
            return RouteLookupRaw("no_route", parsed, parsed.message)
        if parsed.status == "error":
            return RouteLookupRaw("error", parsed, parsed.message)
        return RouteLookupRaw("ok", parsed)


class MacOSProber:
    """One ICMP echo per call via /sbin/ping (IPv4) or /sbin/ping6, bound to the interface."""

    is_simulated = False

    def __init__(self, runner: CommandRunner):
        self.runner = runner

    def probe(self, ip: str, interface_id: str, timeout_ms: int) -> parsers.PingOutcome:
        address = ipaddress.ip_address(ip.split("%", 1)[0])
        if not parsers.INTERFACE_NAME_RE.match(interface_id):
            return parsers.PingOutcome("error", None, "invalid interface name")
        wait_seconds = max(1, round(timeout_ms / 1000) + 1)
        if isinstance(address, ipaddress.IPv4Address):
            args = [
                "-n",
                "-q",
                "-c",
                "1",
                "-W",
                str(timeout_ms),
                "-t",
                str(wait_seconds),
                "-b",
                interface_id,
                str(address),
            ]
            result = self.runner.run("ping", args, wait_seconds + 2)
        else:
            target = f"{address}%{interface_id}" if address.is_link_local else str(address)
            args = ["-n", "-q", "-c", "1", "-B", interface_id, target]
            result = self.runner.run("ping6", args, wait_seconds + 1)
        if result.status == "timeout":
            return parsers.PingOutcome("did_not_respond", None, "no reply before timeout")
        if result.status in ("missing_command", "permission_denied", "error"):
            return parsers.PingOutcome("error", None, result.describe())
        return parsers.parse_ping(result.stdout, result.returncode if result.returncode is not None else -1)
