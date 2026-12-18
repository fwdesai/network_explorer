"""Discovery safety: server-side validation, bounded execution and cancellation."""

from __future__ import annotations

import asyncio
import ipaddress
import threading
import time

import pytest

from app.collectors.fixture import FixtureProber
from app.collectors.parsers import PingOutcome
from app.discovery import (
    FIXTURE_POLICY,
    LIVE_POLICY,
    DiscoveryError,
    DiscoveryManager,
    RateLimiter,
    eligible_subnets,
    validate_discovery_request,
)
from conftest import WIRED_VPN, runner_with, snapshot_from

# --- validation --------------------------------------------------------------------------


def test_accepts_on_link_rfc1918_subnet(wired_snapshot):
    target = validate_discovery_request(wired_snapshot, "en0", "10.20.30.0/24", LIVE_POLICY)
    assert target.parent == ipaddress.IPv4Network("10.20.30.0/24")
    assert len(target.targets) == 252  # minus network, broadcast and this host's two addresses
    assert "10.20.30.5" not in target.targets and "10.20.30.0" not in target.targets


def test_accepts_bounded_subsection(wired_snapshot):
    target = validate_discovery_request(wired_snapshot, "en0", "10.20.30.0/28", LIVE_POLICY)
    assert target.targets == [f"10.20.30.{i}" for i in range(1, 16) if i not in (5, 6)]


@pytest.mark.parametrize(
    ("interface", "cidr", "code"),
    [
        ("en0", "8.8.8.0/24", "not_private"),
        ("en0", "198.51.100.0/24", "not_private"),
        ("en0", "127.0.0.0/30", "not_private"),
        ("en0", "169.254.0.0/24", "not_private"),
        ("en0", "224.0.0.0/24", "not_private"),
        ("en0", "10.20.31.0/24", "not_assigned"),  # private but not on this link
        ("en0", "10.20.0.0/16", "too_large"),
        ("en0", "10.20.30.0/23", "too_large"),
        ("en0", "10.20.30.1/24", "invalid_cidr"),
        ("en0", "10.20.30.0/24; rm -rf /", "invalid_cidr"),
        ("en0", "not-a-network", "invalid_cidr"),
        ("en0", "fd00::/64", "ipv6_not_supported"),
        ("utun2", "172.16.5.0/30", "tunnel_excluded"),
        ("ipsec0", "172.16.9.0/24", "tunnel_excluded"),
        ("lo0", "10.20.30.0/24", "interface_ineligible"),
        ("en1", "10.20.30.0/24", "interface_down"),
        ("en42", "10.20.30.0/24", "unknown_interface"),
    ],
)
def test_rejects_out_of_scope_requests(wired_snapshot, interface, cidr, code):
    with pytest.raises(DiscoveryError) as info:
        validate_discovery_request(wired_snapshot, interface, cidr, LIVE_POLICY)
    assert info.value.code == code


def test_rejects_when_routing_table_lacks_on_link_route():
    runner = runner_with(WIRED_VPN)
    netstat = runner.overrides[("netstat", "-rnW", "-f", "inet")]
    runner.overrides[("netstat", "-rnW", "-f", "inet")] = "\n".join(
        line for line in netstat.splitlines() if not line.startswith("10.20.30/24")
    )
    with pytest.raises(DiscoveryError) as info:
        validate_discovery_request(snapshot_from(runner), "en0", "10.20.30.0/24", LIVE_POLICY)
    assert info.value.code == "not_on_link"


def test_rejects_when_network_is_no_longer_current():
    runner = runner_with(WIRED_VPN)
    runner.overrides[("ifconfig", "-a", "-v")] = runner.overrides[("ifconfig", "-a", "-v")].replace(
        "10.20.30.", "10.20.99."
    )
    with pytest.raises(DiscoveryError) as info:
        validate_discovery_request(snapshot_from(runner), "en0", "10.20.30.0/24", LIVE_POLICY)
    assert info.value.code == "not_assigned"


def test_rejects_without_snapshot():
    with pytest.raises(DiscoveryError) as info:
        validate_discovery_request(None, "en0", "10.20.30.0/24", LIVE_POLICY)
    assert info.value.status_code == 503


def test_documentation_ranges_only_eligible_in_fixture_mode(demo_snapshot):
    assert validate_discovery_request(demo_snapshot, "en7", "192.0.2.0/24", FIXTURE_POLICY).targets
    with pytest.raises(DiscoveryError) as info:
        validate_discovery_request(demo_snapshot, "en7", "192.0.2.0/24", LIVE_POLICY)
    assert info.value.code == "not_private"


def test_eligible_subnets_wired(wired_snapshot):
    response = eligible_subnets(wired_snapshot, LIVE_POLICY, is_demo=False)
    (subnet,) = response.subnets
    assert (subnet.interface_id, subnet.network, subnet.within_limit) == ("en0", "10.20.30.0/24", True)
    (option,) = subnet.targets
    assert option.probe_count == 252 and option.contains_self
    assert {n.interface_id for n in response.ineligible} == {"ipsec0"}  # utun2 has only a /32 point-to-point address
    assert response.max_addresses == 256


def test_eligible_subnets_large_network_offers_bounded_sections():
    runner = runner_with(WIRED_VPN)
    runner.overrides[("ifconfig", "-a", "-v")] = runner.overrides[("ifconfig", "-a", "-v")].replace(
        "inet 10.20.30.5 netmask 255.255.255.0 broadcast 10.20.30.255",
        "inet 10.20.30.5 netmask 0xfffffc00 broadcast 10.20.31.255",
    )
    runner.overrides[("netstat", "-rnW", "-f", "inet")] += (
        "10.20.28/22        link#4             UCS                   en0      !\n"
    )
    snapshot = snapshot_from(runner)
    subnet = next(
        s for s in eligible_subnets(snapshot, LIVE_POLICY, is_demo=False).subnets if s.network == "10.20.28.0/22"
    )
    assert subnet.within_limit is False and subnet.address_count == 1024
    assert [t.cidr for t in subnet.targets][:2] == ["10.20.30.0/24", "10.20.28.0/24"]  # this Mac's /24 first
    assert all(t.address_count <= 256 for t in subnet.targets)
    with pytest.raises(DiscoveryError):
        validate_discovery_request(snapshot, "en0", "10.20.28.0/22", LIVE_POLICY)
    assert validate_discovery_request(snapshot, "en0", "10.20.31.0/24", LIVE_POLICY).targets[-1] == "10.20.31.254"


# --- execution ---------------------------------------------------------------------------


class Recorder:
    def __init__(self):
        self.updates = []
        self.finished = []

    async def on_update(self, job):
        self.updates.append(job)

    async def on_finished(self, job, target, unchanged):
        self.finished.append((job, target, unchanged))
        return {"10.20.30.1": "00:00:5e:00:53:01"} if unchanged else {}


def manager(snapshot, prober, recorder, **kwargs):
    state = {"snapshot": snapshot}
    m = DiscoveryManager(
        prober=prober,
        policy=kwargs.pop("policy", LIVE_POLICY),
        snapshot_provider=lambda: state["snapshot"],
        on_update=recorder.on_update,
        on_finished=recorder.on_finished,
        rate_per_second=kwargs.pop("rate_per_second", 1000.0),
        revalidate_seconds=kwargs.pop("revalidate_seconds", 0.05),
        **kwargs,
    )
    return m, state


async def wait_done(m, job_id, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = m.get(job_id)
        if job.state not in ("idle", "running"):
            return job
        await asyncio.sleep(0.02)
    raise AssertionError("job did not finish")


@pytest.mark.anyio
async def test_job_completes_with_accurate_labels(wired_snapshot):
    prober = FixtureProber(delay_seconds=0, responders={"10.20.30.1", "10.20.30.2"})
    recorder = Recorder()
    m, _ = manager(wired_snapshot, prober, recorder)
    started = await m.start("en0", "10.20.30.0/28")
    assert started.state in ("idle", "running") and started.total == 13 and started.results == []
    job = await wait_done(m, started.id)
    assert job.state == "completed" and job.is_simulated
    assert (job.responded, job.did_not_respond, job.errors, job.not_attempted) == (2, 11, 0, 0)
    results = {r.ip: r for r in job.results}
    assert results["10.20.30.1"].mac == "00:00:5e:00:53:01"  # associated after the neighbor refresh
    assert results["10.20.30.3"].result == "did_not_respond"  # never reported as "offline"
    assert set(prober.probed) <= set(str(ip) for ip in ipaddress.IPv4Network("10.20.30.0/28"))
    assert recorder.finished and recorder.updates[-1].results_included


@pytest.mark.anyio
async def test_only_one_job_at_a_time(wired_snapshot):
    m, _ = manager(wired_snapshot, FixtureProber(delay_seconds=0.05), Recorder(), concurrency=1)
    first = await m.start("en0", "10.20.30.0/28")
    with pytest.raises(DiscoveryError) as info:
        await m.start("en0", "10.20.30.0/28")
    assert info.value.code == "job_running" and info.value.status_code == 409
    await m.cancel(first.id)


@pytest.mark.anyio
async def test_cancel_marks_remaining_targets_not_attempted(wired_snapshot):
    m, _ = manager(wired_snapshot, FixtureProber(delay_seconds=0.05), Recorder(), concurrency=1)
    started = await m.start("en0", "10.20.30.0/24")
    await asyncio.sleep(0.12)
    job = await m.cancel(started.id)
    assert job.state == "cancelled" and job.cancel_reason == "Cancelled by user."
    assert job.not_attempted > 0 and job.completed < job.total
    with pytest.raises(DiscoveryError):
        await m.cancel("missing")


@pytest.mark.anyio
async def test_network_change_cancels_running_job(wired_snapshot):
    m, state = manager(wired_snapshot, FixtureProber(delay_seconds=0.05), Recorder(), concurrency=1)
    started = await m.start("en0", "10.20.30.0/24")
    await asyncio.sleep(0.1)
    changed = runner_with(WIRED_VPN)
    changed.overrides[("ifconfig", "-a", "-v")] = changed.overrides[("ifconfig", "-a", "-v")].replace(
        "10.20.30.", "10.20.99."
    )
    state["snapshot"] = snapshot_from(changed)
    job = await wait_done(m, started.id)
    assert job.state == "cancelled" and job.cancel_reason.startswith("Network changed:")


@pytest.mark.anyio
async def test_concurrency_bound_and_probe_errors_are_isolated(wired_snapshot):
    lock = threading.Lock()
    active = {"now": 0, "max": 0}

    class CountingProber:
        is_simulated = True

        def probe(self, ip, interface_id, timeout_ms):
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            time.sleep(0.01)
            with lock:
                active["now"] -= 1
            if ip.endswith(".9"):
                raise RuntimeError("boom")
            return PingOutcome("did_not_respond", None, None)

    m, _ = manager(wired_snapshot, CountingProber(), Recorder(), concurrency=3)
    started = await m.start("en0", "10.20.30.0/27")
    job = await wait_done(m, started.id)
    assert active["max"] <= 3
    assert job.state == "completed" and job.errors == 1 and job.error_summary


@pytest.mark.anyio
async def test_rate_limiter_caps_probe_rate():
    limiter = RateLimiter(50.0)
    start = time.monotonic()
    for _ in range(6):
        await limiter.acquire()
    assert time.monotonic() - start >= 0.095


# --- review fixes: interface allow-list, stale data, network identity ------------------------

FETH_IFCONFIG = """feth4021: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 2800 index 25
\tether 02:00:5e:00:53:f1
\tinet 10.20.40.5 netmask 0xffffff00 broadcast 10.20.40.255
\tstatus: active
"""


def test_overlay_and_virtual_interfaces_are_not_eligible():
    runner = runner_with(WIRED_VPN)
    runner.overrides[("ifconfig", "-a", "-v")] += FETH_IFCONFIG
    runner.overrides[("netstat", "-rnW", "-f", "inet")] += (
        "10.20.40/24        link#25            UCS              feth4021      !\n"
    )
    snapshot = snapshot_from(runner)
    feth = next(i for i in snapshot.interfaces if i.id == "feth4021")
    assert feth.kind == "virtual"
    with pytest.raises(DiscoveryError) as info:
        validate_discovery_request(snapshot, "feth4021", "10.20.40.0/24", LIVE_POLICY)
    assert info.value.code == "interface_ineligible" and "Wi-Fi and Ethernet" in info.value.message
    response = eligible_subnets(snapshot, LIVE_POLICY, is_demo=False)
    assert "feth4021" not in {s.interface_id for s in response.subnets}
    assert any(n.interface_id == "feth4021" for n in response.ineligible)


def test_stale_or_failing_collection_blocks_discovery(wired_snapshot):
    from app.models import FeatureStatus

    failing = FeatureStatus(
        feature="interfaces",
        label="Interfaces (ifconfig)",
        state="failing",
        last_attempt_at=None,
        last_success_at=None,
        interval_seconds=5,
        error_kind="timeout",
        message="timed out",
    )
    stale = wired_snapshot.model_copy(update={"collection": [failing]})
    with pytest.raises(DiscoveryError) as info:
        validate_discovery_request(stale, "en0", "10.20.30.0/24", LIVE_POLICY)
    assert info.value.code == "stale_data" and info.value.status_code == 503
    response = eligible_subnets(stale, LIVE_POLICY, is_demo=False)
    assert response.subnets == [] and response.ineligible[0].interface_id == "*"


def test_identity_change_rules(wired_snapshot):
    import ipaddress

    from app.discovery import NetworkIdentity, identity_change, network_identity

    identity = network_identity(wired_snapshot, "en0", ipaddress.IPv4Network("10.20.30.0/24"))
    assert identity.self_ips == ("10.20.30.5", "10.20.30.6") and identity.gateways == (
        ("10.20.30.1", "00:00:5e:00:53:01"),
    )
    same = NetworkIdentity(identity.self_ips, identity.interface_mac, (("10.20.30.1", None),), None)
    assert identity_change(identity, same) is None  # a value becoming unknown is not a change
    assert identity_change(identity, NetworkIdentity(("10.20.30.7",), identity.interface_mac, identity.gateways, None))
    moved_mac = NetworkIdentity(identity.self_ips, identity.interface_mac, (("10.20.30.1", "02:00:5e:00:53:99"),), None)
    assert "gateway's MAC" in identity_change(identity, moved_mac)
    assert "SSID" in identity_change(NetworkIdentity((), None, (), "Home"), NetworkIdentity((), None, (), "Cafe"))


def _moved_within_same_subnet():
    runner = runner_with(WIRED_VPN)
    runner.overrides[("ifconfig", "-a", "-v")] = runner.overrides[("ifconfig", "-a", "-v")].replace(
        "inet 10.20.30.5 netmask", "inet 10.20.30.7 netmask"
    )
    runner.overrides[("arp", "-an")] = runner.overrides[("arp", "-an")].replace("0:0:5e:0:53:1 on", "2:0:5e:0:53:99 on")
    return snapshot_from(runner)


@pytest.mark.anyio
async def test_network_switch_with_same_subnet_cancels_job(wired_snapshot):
    m, state = manager(wired_snapshot, FixtureProber(delay_seconds=0.05), Recorder(), concurrency=1)
    started = await m.start("en0", "10.20.30.0/24")
    await asyncio.sleep(0.1)
    state["snapshot"] = _moved_within_same_subnet()
    job = await wait_done(m, started.id)
    assert job.state == "cancelled"
    assert job.cancel_reason == "Network changed: this Mac's address on the subnet changed."


@pytest.mark.anyio
async def test_user_cancel_reason_is_kept(wired_snapshot):
    m, state = manager(wired_snapshot, FixtureProber(delay_seconds=0.05), Recorder(), concurrency=1)
    started = await m.start("en0", "10.20.30.0/24")
    await asyncio.sleep(0.05)
    state["snapshot"] = _moved_within_same_subnet()
    job = await m.cancel(started.id)
    await m.revalidate_active()
    assert job.cancel_reason == "Cancelled by user."


@pytest.mark.anyio
async def test_refreshes_network_state_before_first_probe_and_during_the_job(wired_snapshot):
    events: list[str] = []

    class OrderedProber(FixtureProber):
        def probe(self, ip, interface_id, timeout_ms):
            events.append("probe")
            return super().probe(ip, interface_id, timeout_ms)

    async def refresh():
        events.append("refresh")

    recorder = Recorder()
    m = DiscoveryManager(
        prober=OrderedProber(delay_seconds=0.02),
        policy=LIVE_POLICY,
        snapshot_provider=lambda: wired_snapshot,
        on_update=recorder.on_update,
        on_finished=recorder.on_finished,
        refresh=refresh,
        concurrency=1,
        rate_per_second=1000.0,
        revalidate_seconds=0.03,
        refresh_seconds=0.05,
    )
    started = await m.start("en0", "10.20.30.0/28")
    job = await wait_done(m, started.id)
    assert job.state == "completed"
    assert events[0] == "refresh" and events.count("refresh") >= 2
    assert recorder.finished[-1][2] is True  # same network: results may be attributed


@pytest.mark.anyio
async def test_results_flagged_unattributable_after_network_change(wired_snapshot):
    recorder = Recorder()
    m, state = manager(wired_snapshot, FixtureProber(delay_seconds=0.05), recorder, concurrency=1)
    started = await m.start("en0", "10.20.30.0/24")
    await asyncio.sleep(0.1)
    state["snapshot"] = _moved_within_same_subnet()
    job = await wait_done(m, started.id)
    assert job.state == "cancelled"
    assert recorder.finished[-1][2] is False
    assert all(r.mac is None for r in job.results)
