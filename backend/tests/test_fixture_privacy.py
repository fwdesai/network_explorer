"""Committed fixtures and demo data must not contain personal network information.

IPv4 literals must come from documentation or neutral test ranges and MAC literals must be
synthetic (locally administered, the RFC 7042 documentation block, or broadcast/multicast).
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import pytest

from app.collectors.parsers import netmask_to_prefix, normalize_mac

ROOT = Path(__file__).resolve().parents[2]
SCANNED = [
    ROOT / "backend" / "tests" / "fixtures",
    ROOT / "backend" / "app" / "demo_data",
    ROOT / "frontend" / "tests" / "fixtures",
]
ALLOWED_V4 = [
    ipaddress.IPv4Network(n)
    for n in (
        "192.0.2.0/24",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "10.20.0.0/16",  # neutral RFC 1918 test range
        "10.8.0.0/16",
        "172.16.0.0/16",
        "127.0.0.0/8",
        "0.0.0.0/32",
        "169.254.0.0/16",
        "224.0.0.0/4",
        "255.255.255.255/32",
    )
]
IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![\d.])")
MAC_RE = re.compile(r"(?<![0-9A-Fa-f:])((?:[0-9A-Fa-f]{1,2}:){5}[0-9A-Fa-f]{1,2})(?![0-9A-Fa-f:])")


def fixture_files():
    for directory in SCANNED:
        if directory.is_dir():
            yield from (p for p in directory.rglob("*") if p.is_file())


@pytest.mark.parametrize("path", list(fixture_files()), ids=lambda p: str(p.relative_to(ROOT)))
def test_fixture_addresses_are_synthetic(path):
    text = path.read_text(errors="replace")
    for literal in IPV4_RE.findall(text):
        try:
            address = ipaddress.IPv4Address(literal)
        except ValueError:
            continue  # deliberately malformed test input
        if literal.startswith("255.") and netmask_to_prefix(literal) is not None:
            continue  # a netmask, not a host address
        assert any(address in net for net in ALLOWED_V4), (
            f"{literal} in {path.name} is not a documentation/test address"
        )
    for literal in MAC_RE.findall(text):
        mac = normalize_mac(literal)
        if mac is None or mac == "00:00:00:00:00:00":
            continue
        first = int(mac[:2], 16)
        synthetic = (
            bool(first & 0x02) or mac.startswith("00:00:5e:00:53:") or bool(first & 0x01) or mac == "ff:ff:ff:ff:ff:ff"
        )
        assert synthetic, f"{mac} in {path.name} looks like a real hardware address"
