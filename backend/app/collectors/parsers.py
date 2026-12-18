"""Pure text-to-data parsers for macOS networking command output.

Nothing in this module runs a command or touches the network. Each parser takes the text a
command printed and returns plain dataclasses plus ``ParseIssue`` records for lines it could
not interpret. Keeping parsing pure means it can be tested on any platform against sanitized
fixtures, and unexpected output degrades into warnings instead of crashes.

macOS output quirks handled here (see tests/fixtures/macos for examples):

* MAC addresses drop leading zeros per octet (``2:0:5e:10:0:1``).
* ``netstat`` prints IPv4 destinations in BSD shorthand (``127``, ``169.254``,
  ``192.0.2/24``) and IPv6 destinations with zones inside the prefix (``fe80::%en0/64``).
* Route gateways can be an IP, ``link#N``, a link-layer address, or an interface name.
* Netmasks appear as hex (``0xffffff00``) in ``ifconfig`` and dotted quads elsewhere.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field
from typing import Literal

Family = Literal["ipv4", "ipv6"]

INTERFACE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}$")
REDACTED_VALUES = {"<redacted>", "redacted", "<private>"}


@dataclass(frozen=True)
class ParseIssue:
    """A line (or document) the parser could not interpret."""

    line_no: int
    reason: str


# --------------------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------------------

_MAC_SPLIT_RE = re.compile(r"[:.-]")
_HEX_DIGITS = set("0123456789abcdef")


def normalize_mac(value: str | None) -> str | None:
    """Return a lower-case, zero-padded ``aa:bb:cc:dd:ee:ff`` MAC, or ``None``.

    Anything that is not exactly six 1-2 digit hex octets is rejected rather than guessed.
    """
    if not value:
        return None
    parts = _MAC_SPLIT_RE.split(value.strip().lower())
    if len(parts) != 6:
        return None
    octets: list[str] = []
    for part in parts:
        if not 1 <= len(part) <= 2 or not set(part) <= _HEX_DIGITS:
            return None
        octets.append(part.zfill(2))
    return ":".join(octets)


def is_zero_mac(mac: str | None) -> bool:
    return mac == "00:00:00:00:00:00"


def is_locally_administered(mac: str | None) -> bool | None:
    """True when the U/L bit is set (format used by private/randomized addresses)."""
    if mac is None:
        return None
    return bool(int(mac[0:2], 16) & 0x02)


def is_multicast_mac(mac: str | None) -> bool:
    return mac is not None and bool(int(mac[0:2], 16) & 0x01)


def netmask_to_prefix(mask: str) -> int | None:
    """Convert ``0xffffff00`` / ``255.255.255.0`` / ``24`` to a prefix length.

    Returns ``None`` for unparseable or non-contiguous masks.
    """
    text = mask.strip().lower()
    try:
        if text.startswith("0x"):
            value = int(text, 16)
        elif re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", text):
            value = int(ipaddress.IPv4Address(text))
        elif text.isdigit():
            number = int(text)
            return number if number <= 32 else None
        else:
            return None
    except ValueError:
        return None
    if value < 0 or value > 0xFFFFFFFF:
        return None
    inverted = (~value) & 0xFFFFFFFF
    if inverted & (inverted + 1):
        return None  # non-contiguous
    return 32 - inverted.bit_length()


def ipv6_mask_to_prefix(mask: str) -> int | None:
    """Convert an IPv6 mask such as ``ffff:ffff:ffff:ffff::`` to a prefix length."""
    try:
        value = int(ipaddress.IPv6Address(mask.strip()))
    except ValueError:
        return None
    inverted = (~value) & ((1 << 128) - 1)
    if inverted & (inverted + 1):
        return None
    return 128 - inverted.bit_length()


def split_zone(text: str) -> tuple[str, str | None]:
    """Split ``fe80::1%en0`` into ``("fe80::1", "en0")``."""
    if "%" in text:
        address, zone = text.split("%", 1)
        return address, (zone or None)
    return text, None


def parse_ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def address_scope_kind(ip: str) -> str:
    """Classify an address: host, link, unique_local, private, shared, multicast, global, other."""
    address = parse_ip(ip)
    if address is None:
        return "other"
    if address.is_loopback:
        return "host"
    if address.is_link_local:
        return "link"
    if address.is_multicast:
        return "multicast"
    if isinstance(address, ipaddress.IPv6Address):
        if address in ipaddress.IPv6Network("fc00::/7"):
            return "unique_local"
        if address.is_global:
            return "global"
        return "other"
    if any(address in net for net in RFC1918_NETWORKS):
        return "private"
    if address in ipaddress.IPv4Network("100.64.0.0/10"):
        return "shared"
    if address.is_global:
        return "global"
    return "other"


RFC1918_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)


# --------------------------------------------------------------------------------------
# ifconfig
# --------------------------------------------------------------------------------------


@dataclass
class ParsedAddress:
    family: Family
    ip: str
    prefix_length: int | None
    scope: str | None = None
    scope_id: str | None = None
    peer: str | None = None
    broadcast: str | None = None
    flags: list[str] = field(default_factory=list)
    raw_netmask: str | None = None


@dataclass
class ParsedInterface:
    name: str
    flags: list[str]
    mtu: int | None = None
    index: int | None = None
    mac: str | None = None
    addresses: list[ParsedAddress] = field(default_factory=list)
    status: str | None = None  # "active" / "inactive" when ifconfig reports it
    media: str | None = None
    os_type: str | None = None  # "type:" line from `ifconfig -v`


_IFCONFIG_HEADER_RE = re.compile(
    r"^(?P<name>[A-Za-z][A-Za-z0-9._-]*):\s+flags=(?P<num>[0-9a-fA-F]+)<(?P<flags>[^>]*)>"
    r"(?:\s+mtu\s+(?P<mtu>\d+))?(?:\s+index\s+(?P<index>\d+))?"
)
_INET6_VALUE_KEYS = {"prefixlen", "scopeid", "pltime", "vltime"}


def parse_ifconfig(text: str) -> tuple[list[ParsedInterface], list[ParseIssue]]:
    """Parse ``ifconfig -a`` (optionally ``-v``) output."""
    interfaces: list[ParsedInterface] = []
    issues: list[ParseIssue] = []
    current: ParsedInterface | None = None

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue
        if not raw_line[0].isspace():
            match = _IFCONFIG_HEADER_RE.match(raw_line)
            if not match:
                issues.append(ParseIssue(line_no, "unrecognized interface header"))
                current = None
                continue
            flags = [f for f in match.group("flags").split(",") if f]
            current = ParsedInterface(
                name=match.group("name"),
                flags=flags,
                mtu=int(match.group("mtu")) if match.group("mtu") else None,
                index=int(match.group("index")) if match.group("index") else None,
            )
            interfaces.append(current)
            continue

        if current is None:
            continue
        line = raw_line.strip()
        key, _, rest = line.partition(" ")
        try:
            if key in ("ether", "lladdr"):
                mac = normalize_mac(rest.split()[0]) if rest.split() else None
                if mac is None:
                    issues.append(ParseIssue(line_no, "unparseable link-layer address"))
                elif current.mac is None:
                    current.mac = mac
            elif key == "inet":
                current.addresses.append(_parse_inet(rest))
            elif key == "inet6":
                current.addresses.append(_parse_inet6(rest))
            elif line.startswith("status:"):
                current.status = line.split(":", 1)[1].strip() or None
            elif line.startswith("media:"):
                current.media = line.split(":", 1)[1].strip() or None
            elif line.startswith("type:") and current.os_type is None:
                current.os_type = line.split(":", 1)[1].strip() or None
        except (ValueError, IndexError) as exc:
            issues.append(ParseIssue(line_no, f"unparseable {key} line: {exc}"))
    return interfaces, issues


def _parse_inet(rest: str) -> ParsedAddress:
    tokens = rest.split()
    if not tokens:
        raise ValueError("missing address")
    ip = str(ipaddress.IPv4Address(tokens[0]))
    address = ParsedAddress(family="ipv4", ip=ip, prefix_length=None)
    i = 1
    while i < len(tokens):
        word = tokens[i]
        value = tokens[i + 1] if i + 1 < len(tokens) else None
        if word == "-->" and value:
            address.peer = str(ipaddress.IPv4Address(value))
            i += 2
        elif word == "netmask" and value:
            address.raw_netmask = value
            address.prefix_length = netmask_to_prefix(value)
            i += 2
        elif word == "broadcast" and value:
            address.broadcast = value
            i += 2
        else:
            address.flags.append(word)
            i += 1
    return address


def _parse_inet6(rest: str) -> ParsedAddress:
    tokens = rest.split()
    if not tokens:
        raise ValueError("missing address")
    addr_text, zone = split_zone(tokens[0])
    ip = str(ipaddress.IPv6Address(addr_text))
    address = ParsedAddress(family="ipv6", ip=ip, prefix_length=None, scope=zone)
    i = 1
    while i < len(tokens):
        word = tokens[i]
        value = tokens[i + 1] if i + 1 < len(tokens) else None
        if word == "-->" and value:
            peer, _ = split_zone(value)
            address.peer = str(ipaddress.IPv6Address(peer))
            i += 2
        elif word in _INET6_VALUE_KEYS and value is not None:
            if word == "prefixlen":
                prefix = int(value)
                if not 0 <= prefix <= 128:
                    raise ValueError("prefixlen out of range")
                address.prefix_length = prefix
            elif word == "scopeid":
                address.scope_id = value
            i += 2
        else:
            address.flags.append(word)
            i += 1
    return address


# --------------------------------------------------------------------------------------
# networksetup -listallhardwareports
# --------------------------------------------------------------------------------------


@dataclass
class HardwarePort:
    name: str
    device: str | None
    mac: str | None


def parse_hardware_ports(text: str) -> tuple[list[HardwarePort], list[ParseIssue]]:
    ports: list[HardwarePort] = []
    issues: list[ParseIssue] = []
    current: dict[str, str] | None = None

    def flush() -> None:
        if current and current.get("name"):
            device = current.get("device") or None
            if device is not None and not INTERFACE_NAME_RE.match(device):
                device = None
            ports.append(
                HardwarePort(
                    name=current["name"],
                    device=device,
                    mac=normalize_mac(current.get("mac")),
                )
            )

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("VLAN Configurations"):
            break  # VLAN details that follow are informational only
        if line.startswith("Hardware Port:"):
            flush()
            current = {"name": line.split(":", 1)[1].strip()}
        elif current is None:
            issues.append(ParseIssue(line_no, "unexpected text before first hardware port"))
        elif line.startswith("Device:"):
            current["device"] = line.split(":", 1)[1].strip()
        elif line.startswith("Ethernet Address:"):
            current["mac"] = line.split(":", 1)[1].strip()
    flush()
    return ports, issues


WIFI_PORT_RE = re.compile(r"^(wi-?fi|airport)$", re.IGNORECASE)


def wifi_devices(ports: list[HardwarePort]) -> list[str]:
    """Device names of hardware ports macOS calls Wi-Fi (never assumes ``en0``)."""
    return [p.device for p in ports if p.device and WIFI_PORT_RE.match(p.name.strip())]


def wifi_interface_names(ports: list[HardwarePort] | None, interfaces: list[ParsedInterface] | None) -> list[str]:
    """Wi-Fi interfaces from the hardware-port mapping.

    Only when ``networksetup`` produced nothing usable does this fall back to ``ifconfig -v``
    reporting ``type: Wi-Fi`` on an ``en*`` interface (virtual Wi-Fi interfaces such as
    ``awdl0`` or ``llw0`` are never treated as the Wi-Fi port).
    """
    if ports:
        return wifi_devices(ports)
    return [i.name for i in interfaces or [] if (i.os_type or "").lower() == "wi-fi" and re.match(r"^en\d+$", i.name)]


# --------------------------------------------------------------------------------------
# netstat -rn
# --------------------------------------------------------------------------------------


@dataclass
class ParsedRoute:
    family: Family
    destination_raw: str
    destination: str
    destination_scope: str | None
    prefix_length: int | None
    gateway_raw: str
    gateway: str
    gateway_kind: str  # ip | link | mac | interface | other
    gateway_scope: str | None
    link_index: int | None
    flags: list[str]
    interface: str | None
    expire_raw: str | None


def normalize_ipv4_destination(raw: str, flags: str) -> tuple[str, int]:
    """Convert BSD ``netstat`` IPv4 destination notation into a canonical form.

    ``netstat`` trims trailing zero octets based on the address class and omits the mask
    when it equals the classful mask, so ``127`` is 127.0.0.0/8, ``169.254`` is
    169.254.0.0/16 and ``192.0.2/24`` is 192.0.2.0/24. Host routes stay plain addresses.
    """
    if raw == "default":
        return "0.0.0.0/0", 0
    text, prefix = raw, None
    if "&" in text:
        raise ValueError("non-contiguous netmask notation")
    if "/" in text:
        text, plen = text.split("/", 1)
        if not plen.isdigit() or int(plen) > 32:
            raise ValueError("invalid prefix length")
        prefix = int(plen)
    parts = text.split(".")
    if not 1 <= len(parts) <= 4 or not all(p.isdigit() and int(p) <= 255 for p in parts):
        raise ValueError("invalid IPv4 destination")
    octets = [int(p) for p in parts] + [0] * (4 - len(parts))
    address = ipaddress.IPv4Address(".".join(str(o) for o in octets))
    explicit = prefix is not None
    if prefix is None:
        if "H" in flags or len(parts) == 4:
            prefix = 32
        else:
            classful = 8 if octets[0] < 128 else 16 if octets[0] < 192 else 24
            # Never claim more than the printed octets cover (e.g. "10.20.30" -> /24).
            prefix = max(classful, 8 * len(parts))
    if prefix == 32 and not explicit:
        return str(address), 32
    network = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
    return str(network), prefix


def normalize_ipv6_destination(raw: str, flags: str) -> tuple[str, str | None, int]:
    if raw == "default":
        return "::/0", None, 0
    text, prefix = raw, None
    if "/" in text:
        text, plen = text.rsplit("/", 1)
        if not plen.isdigit() or int(plen) > 128:
            raise ValueError("invalid prefix length")
        prefix = int(plen)
    addr_text, zone = split_zone(text)
    address = ipaddress.IPv6Address(addr_text)
    if prefix is None:
        return str(address), zone, 128
    network = ipaddress.IPv6Network(f"{address}/{prefix}", strict=False)
    return str(network), zone, prefix


def classify_gateway(raw: str) -> tuple[str, str, str | None, int | None]:
    """Return ``(normalized, kind, scope, link_index)`` for a route gateway token."""
    if raw.startswith("link#"):
        index = raw[5:]
        return raw, "link", None, int(index) if index.isdigit() else None
    addr_text, zone = split_zone(raw)
    address = parse_ip(addr_text)
    if address is not None:
        return str(address), "ip", zone, None
    mac = normalize_mac(raw)
    if mac is not None:
        return mac, "mac", None, None
    if INTERFACE_NAME_RE.match(raw):
        return raw, "interface", None, None
    return raw, "other", None, None


_ROUTE_FLAG_RE = re.compile(r"^[A-Za-z0-9]+$")


def parse_netstat_routes(text: str, family: Family) -> tuple[list[ParsedRoute], list[ParseIssue]]:
    """Parse ``netstat -rn[W] -f inet|inet6``.

    Column sets differ across macOS releases (older versions add ``Refs``/``Use``), so the
    header line decides how tokens are mapped. ``Expire`` is optional per row.
    """
    routes: list[ParsedRoute] = []
    issues: list[ParseIssue] = []
    columns: list[str] | None = None
    wanted_section = "Internet6:" if family == "ipv6" else "Internet:"
    in_section = False
    saw_section = False

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if line in ("Internet:", "Internet6:"):
            in_section = line == wanted_section
            saw_section = saw_section or in_section
            columns = None
            continue
        if line == "Routing tables":
            continue
        if not in_section:
            continue
        if line.startswith("Destination"):
            columns = line.split()
            continue
        if columns is None:
            issues.append(ParseIssue(line_no, "route row before header"))
            continue
        tokens = line.split()
        try:
            routes.append(_parse_route_row(tokens, columns, family))
        except (ValueError, IndexError) as exc:
            issues.append(ParseIssue(line_no, f"unparseable route row: {exc}"))

    if not saw_section and text.strip():
        issues.append(ParseIssue(0, f"no {wanted_section} section found"))
    return routes, issues


def _parse_route_row(tokens: list[str], columns: list[str], family: Family) -> ParsedRoute:
    has_refs_use = "Refs" in columns and "Use" in columns
    minimum = 6 if has_refs_use else 4
    if len(tokens) < minimum:
        raise ValueError(f"expected at least {minimum} columns, found {len(tokens)}")
    destination_raw, gateway_raw, flags_raw = tokens[0], tokens[1], tokens[2]
    netif_pos = 5 if has_refs_use else 3
    interface = tokens[netif_pos]
    expire = tokens[netif_pos + 1] if len(tokens) > netif_pos + 1 else None
    if not _ROUTE_FLAG_RE.match(flags_raw):
        raise ValueError("invalid flags column")
    if not INTERFACE_NAME_RE.match(interface):
        raise ValueError("invalid interface column")

    if family == "ipv4":
        destination, prefix = normalize_ipv4_destination(destination_raw, flags_raw)
        scope = None
    else:
        destination, scope, prefix = normalize_ipv6_destination(destination_raw, flags_raw)
    gateway, kind, gateway_scope, link_index = classify_gateway(gateway_raw)
    return ParsedRoute(
        family=family,
        destination_raw=destination_raw,
        destination=destination,
        destination_scope=scope,
        prefix_length=prefix,
        gateway_raw=gateway_raw,
        gateway=gateway,
        gateway_kind=kind,
        gateway_scope=gateway_scope,
        link_index=link_index,
        flags=list(flags_raw),
        interface=interface,
        expire_raw=expire,
    )


# --------------------------------------------------------------------------------------
# arp -an / arp -anl
# --------------------------------------------------------------------------------------


@dataclass
class ParsedArpEntry:
    ip: str
    mac: str | None
    interface: str | None
    incomplete: bool
    permanent: bool
    published: bool
    ifscope: bool
    hw_type: str | None


_ARP_RE = re.compile(
    r"^(?P<host>\S+) \((?P<ip>[^)]+)\) at (?P<mac>\(incomplete\)|\S+)"
    r"(?: on (?P<iface>[A-Za-z][A-Za-z0-9._-]*))?(?P<rest>.*)$"
)


def parse_arp(text: str) -> tuple[list[ParsedArpEntry], list[ParseIssue]]:
    """Parse ``arp -an``."""
    entries: list[ParsedArpEntry] = []
    issues: list[ParseIssue] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        match = _ARP_RE.match(line)
        if not match:
            issues.append(ParseIssue(line_no, "unrecognized arp line"))
            continue
        try:
            ip = str(ipaddress.IPv4Address(match.group("ip")))
        except ValueError:
            issues.append(ParseIssue(line_no, "invalid IPv4 address in arp line"))
            continue
        mac_text = match.group("mac")
        incomplete = mac_text == "(incomplete)"
        mac = None if incomplete else normalize_mac(mac_text)
        if not incomplete and mac is None:
            issues.append(ParseIssue(line_no, "invalid link-layer address in arp line"))
            continue
        rest = match.group("rest")
        hw_match = re.search(r"\[([^\]]+)\]", rest)
        entries.append(
            ParsedArpEntry(
                ip=ip,
                mac=mac,
                interface=match.group("iface"),
                incomplete=incomplete,
                permanent="permanent" in rest.split(),
                published="published" in rest.split(),
                ifscope="ifscope" in rest.split(),
                hw_type=hw_match.group(1) if hw_match else None,
            )
        )
    return entries, issues


@dataclass
class ArpExpiry:
    ip: str
    interface: str | None
    expired: bool
    has_timer: bool


def parse_arp_expiry(text: str) -> tuple[list[ArpExpiry], list[ParseIssue]]:
    """Parse ``arp -anl`` (link-layer reachability) for expiry state only.

    The countdown values change every second, so only "expired" vs "has a timer" is kept.
    """
    results: list[ArpExpiry] = []
    issues: list[ParseIssue] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("Neighbor"):
            continue
        tokens = line.split()
        if len(tokens) < 5:
            issues.append(ParseIssue(line_no, "too few columns in arp -l line"))
            continue
        try:
            ip = str(ipaddress.IPv4Address(tokens[0]))
        except ValueError:
            issues.append(ParseIssue(line_no, "invalid IPv4 address in arp -l line"))
            continue
        expire_out, expire_in, interface = tokens[2], tokens[3], tokens[4]
        expired = expire_out == "expired" and expire_in == "expired"
        has_timer = expire_out not in ("(none)", "expired") or expire_in not in ("(none)", "expired")
        results.append(
            ArpExpiry(
                ip=ip,
                interface=interface if INTERFACE_NAME_RE.match(interface) else None,
                expired=expired,
                has_timer=has_timer,
            )
        )
    return results, issues


# --------------------------------------------------------------------------------------
# ndp -an
# --------------------------------------------------------------------------------------


@dataclass
class ParsedNdpEntry:
    ip: str
    scope: str | None
    mac: str | None
    interface: str | None
    incomplete: bool
    permanent: bool
    expired: bool
    state_letter: str | None
    router: bool
    proxy: bool
    probes: int | None


NDP_STATES = {
    "N": "nostate",
    "W": "waitdelete",
    "I": "incomplete",
    "R": "reachable",
    "S": "stale",
    "D": "delay",
    "P": "probe",
    "?": "unknown",
}


def parse_ndp(text: str) -> tuple[list[ParsedNdpEntry], list[ParseIssue]]:
    """Parse ``ndp -an``."""
    entries: list[ParsedNdpEntry] = []
    issues: list[ParseIssue] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("Neighbor"):
            continue
        tokens = line.split()
        if len(tokens) < 4:
            issues.append(ParseIssue(line_no, "too few columns in ndp line"))
            continue
        addr_text, zone = split_zone(tokens[0])
        try:
            ip = str(ipaddress.IPv6Address(addr_text))
        except ValueError:
            issues.append(ParseIssue(line_no, "invalid IPv6 address in ndp line"))
            continue
        lladdr, interface, expire = tokens[1], tokens[2], tokens[3]
        incomplete = lladdr == "(incomplete)"
        mac = None if incomplete else normalize_mac(lladdr)
        if not incomplete and mac is None:
            issues.append(ParseIssue(line_no, "invalid link-layer address in ndp line"))
            continue
        if not INTERFACE_NAME_RE.match(interface):
            issues.append(ParseIssue(line_no, "invalid interface in ndp line"))
            continue
        state_letter: str | None = None
        flags = ""
        probes: int | None = None
        for token in tokens[4:]:
            if state_letter is None and len(token) == 1 and token in NDP_STATES:
                state_letter = token
            elif token.isdigit():
                probes = int(token)
            elif re.fullmatch(r"[A-Za-z]+", token):
                flags += token
        entries.append(
            ParsedNdpEntry(
                ip=ip,
                scope=zone,
                mac=mac,
                interface=interface,
                incomplete=incomplete,
                permanent=expire == "permanent",
                expired=expire == "expired",
                state_letter=state_letter,
                router="R" in flags,
                proxy="p" in flags,
                probes=probes,
            )
        )
    return entries, issues


# --------------------------------------------------------------------------------------
# route -n [-v] get <destination>
# --------------------------------------------------------------------------------------


@dataclass
class ParsedRouteGet:
    status: Literal["ok", "not_in_table", "error"]
    route_to: str | None = None
    destination: str | None = None
    mask: str | None = None
    gateway: str | None = None
    interface: str | None = None
    flags: list[str] = field(default_factory=list)
    metrics: dict[str, str] = field(default_factory=dict)
    if_address: str | None = None
    message: str | None = None


_ROUTE_GET_KEY_RE = re.compile(r"^\s*(route to|destination|mask|gateway|interface|if address|flags):\s*(.*?)\s*$")


def parse_route_get(stdout: str, stderr: str = "") -> ParsedRouteGet:
    combined = f"{stdout}\n{stderr}"
    if "not in table" in combined:
        return ParsedRouteGet(status="not_in_table", message="No route to this destination in the routing table.")
    fields: dict[str, str] = {}
    metrics: dict[str, str] = {}
    sockaddr_names: list[str] | None = None
    sockaddr_values: dict[str, str] = {}
    lines = stdout.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        key_match = _ROUTE_GET_KEY_RE.match(line)
        if key_match:
            fields.setdefault(key_match.group(1), key_match.group(2))
        elif "recvpipe" in line and i + 1 < len(lines):
            names = line.split()
            values = lines[i + 1].split()
            if len(names) == len(values):
                metrics = dict(zip(names, values, strict=True))
            i += 1
        elif line.startswith("sockaddrs:"):
            names_match = re.search(r"<([^>]*)>", line)
            sockaddr_names = names_match.group(1).split(",") if names_match else None
            if sockaddr_names and i + 1 < len(lines):
                values = lines[i + 1].split()
                if len(values) == len(sockaddr_names):
                    sockaddr_values = dict(zip(sockaddr_names, values, strict=True))
                i += 1
        i += 1

    if not fields.get("route to") and not fields.get("destination"):
        message = (stderr or stdout).strip().splitlines()
        return ParsedRouteGet(status="error", message=message[-1] if message else "Unrecognized route output.")

    flags_text = fields.get("flags", "")
    flags = [f for f in flags_text.strip("<>").split(",") if f] if flags_text else []
    if_address = fields.get("if address") or sockaddr_values.get("IFA")
    if if_address is not None and parse_ip(split_zone(if_address)[0]) is None:
        if_address = None
    return ParsedRouteGet(
        status="ok",
        route_to=fields.get("route to"),
        destination=fields.get("destination"),
        mask=fields.get("mask"),
        gateway=fields.get("gateway"),
        interface=fields.get("interface"),
        flags=flags,
        metrics=metrics,
        if_address=if_address,
    )


# --------------------------------------------------------------------------------------
# Wi-Fi metadata: ipconfig getsummary <if> and system_profiler SPAirPortDataType -json
# --------------------------------------------------------------------------------------


@dataclass
class IpconfigSummary:
    interface_type: str | None = None
    link_active: bool | None = None
    ssid: str | None = None
    ssid_redacted: bool = False
    bssid: str | None = None
    bssid_redacted: bool = False
    security: str | None = None


_SUMMARY_KEY_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]*)\s+:\s?(.*)$")


def parse_ipconfig_summary(text: str) -> IpconfigSummary:
    """Read only top-level keys from ``ipconfig getsummary``.

    The command also prints nested dictionaries (including raw DHCP packets); those are
    skipped by tracking brace depth so no unrelated data is retained.
    """
    values: dict[str, str] = {}
    depth = 0
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped == "}":
            depth = max(depth - 1, 0)
            continue
        if depth == 1:
            match = _SUMMARY_KEY_RE.match(raw_line)
            if match and not match.group(2).rstrip().endswith("{"):
                values.setdefault(match.group(1), match.group(2).strip())
        if stripped.endswith("{"):
            depth += 1

    summary = IpconfigSummary()
    summary.interface_type = values.get("InterfaceType")
    link = values.get("LinkStatusActive")
    summary.link_active = None if link is None else link.upper() == "TRUE"
    ssid = values.get("SSID")
    if ssid is not None:
        if ssid.lower() in REDACTED_VALUES:
            summary.ssid_redacted = True
        elif ssid:
            summary.ssid = ssid
    bssid = values.get("BSSID")
    if bssid is not None:
        if bssid.lower() in REDACTED_VALUES:
            summary.bssid_redacted = True
        else:
            summary.bssid = normalize_mac(bssid)
    security = values.get("Security")
    summary.security = security or None
    return summary


@dataclass
class ProfilerWifi:
    interface: str
    status: str | None = None  # e.g. "connected", "off", "disconnected"
    ssid: str | None = None
    ssid_redacted: bool = False
    channel: int | None = None
    band: str | None = None
    width: str | None = None
    rssi_dbm: int | None = None
    noise_dbm: int | None = None
    phy_mode: str | None = None
    security: str | None = None
    tx_rate_mbps: float | None = None


_SECURITY_ACRONYMS = re.compile(r"(wpa\d?|wep|sae|owe|psk|eap|ft|tkip|aes)")


def humanize_security(value: str | None) -> str | None:
    """``spairport_security_mode_wpa3_transition`` / ``WPA3_SAE`` -> ``WPA3 Transition`` / ``WPA3 SAE``."""
    if not value:
        return None
    text = re.sub(r"^s?pairport_security_mode_", "", value.strip())
    words = text.replace("_", " ").split()
    if not words:
        return None
    return " ".join(w.upper() if _SECURITY_ACRONYMS.fullmatch(w.lower()) else w.capitalize() for w in words)


def parse_system_profiler_airport(text: str) -> tuple[dict[str, ProfilerWifi], list[ParseIssue]]:
    """Extract current-association details per Wi-Fi interface.

    Nearby-network scan results in the same document are deliberately ignored.
    """
    issues: list[ParseIssue] = []
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        return {}, [ParseIssue(0, f"invalid JSON: {exc.msg}")]
    result: dict[str, ProfilerWifi] = {}
    try:
        sections = document.get("SPAirPortDataType", [])
        for section in sections:
            for iface in section.get("spairport_airport_interfaces", []):
                name = iface.get("_name")
                if not isinstance(name, str) or not INTERFACE_NAME_RE.match(name):
                    continue
                info = ProfilerWifi(interface=name)
                status = iface.get("spairport_status_information")
                if isinstance(status, str):
                    info.status = status.removeprefix("spairport_status_")
                current = iface.get("spairport_current_network_information")
                if isinstance(current, dict):
                    _fill_profiler_current(info, current)
                result[name] = info
    except AttributeError:
        issues.append(ParseIssue(0, "unexpected system_profiler document structure"))
    return result, issues


def _fill_profiler_current(info: ProfilerWifi, current: dict) -> None:
    ssid = current.get("_name")
    if isinstance(ssid, str):
        if ssid.lower() in REDACTED_VALUES:
            info.ssid_redacted = True
        elif ssid:
            info.ssid = ssid
    channel = current.get("spairport_network_channel")
    if isinstance(channel, (str, int)):
        match = re.match(r"^\s*(\d+)\s*(?:\(([^)]*)\))?", str(channel))
        if match:
            info.channel = int(match.group(1))
            for part in (match.group(2) or "").split(","):
                part = part.strip().replace(" ", "")
                if part.lower().endswith("ghz"):
                    info.band = part
                elif part.lower().endswith("mhz"):
                    info.width = part
    signal = current.get("spairport_signal_noise")
    if isinstance(signal, str):
        numbers = re.findall(r"(-?\d+)\s*dBm", signal)
        if numbers:
            info.rssi_dbm = int(numbers[0])
        if len(numbers) > 1:
            info.noise_dbm = int(numbers[1])
    phy = current.get("spairport_network_phymode")
    if isinstance(phy, str) and phy:
        info.phy_mode = phy
    info.security = humanize_security(current.get("spairport_security_mode"))
    rate = current.get("spairport_network_rate")
    if isinstance(rate, (int, float)) or (isinstance(rate, str) and re.fullmatch(r"\d+(\.\d+)?", rate)):
        info.tx_rate_mbps = float(rate)


# --------------------------------------------------------------------------------------
# ping
# --------------------------------------------------------------------------------------


@dataclass
class PingOutcome:
    result: Literal["responded", "did_not_respond", "error"]
    rtt_ms: float | None
    message: str | None


_RTT_RE = re.compile(r"round-trip min/avg/max/(?:std-dev|stddev) = [\d.]+/([\d.]+)/")


def parse_ping(stdout: str, returncode: int) -> PingOutcome:
    """Interpret a single-probe ``ping``: exit 0 = reply, 2 = no reply, else error."""
    if returncode == 0:
        match = _RTT_RE.search(stdout)
        return PingOutcome("responded", float(match.group(1)) if match else None, None)
    if returncode == 2:
        return PingOutcome("did_not_respond", None, None)
    return PingOutcome("error", None, f"ping exited with status {returncode}")
