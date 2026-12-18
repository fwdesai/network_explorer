"""Snapshot service: change detection, freshness, stale/failing transitions and actions."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.collectors.fixture import DemoCollector, FixtureProber
from app.config import Settings
from app.discovery import FIXTURE_POLICY
from app.state import ApiProblem, FeatureTracker, NetworkStateService


def make_service(**settings_overrides):
    settings = Settings(mode="fixture", static_dir=None, **settings_overrides)
    collector = DemoCollector()
    service = NetworkStateService(settings, collector, FixtureProber(delay_seconds=0), FIXTURE_POLICY, poll_loop=False)
    return service, collector.runner


def drain(queue):
    events = []
    while not queue.empty():
        events.append(json.loads(queue.get_nowait()))
    return events


@pytest.mark.anyio
async def test_timestamp_only_updates_are_not_changes():
    service, _ = make_service()
    await service.start()
    assert service.revision == 1 and service.freshness.state == "live"
    queue = service.subscribe()
    changed = await service.collect(core=True, neighbors=True)
    assert changed is False and service.revision == 1
    (event,) = drain(queue)
    assert event["event_type"] == "freshness" and event["revision"] == 1 and event["schema_version"] == 1
    assert {"freshness", "collection"} <= set(event["payload"])


@pytest.mark.anyio
async def test_network_change_bumps_revision_and_broadcasts_state():
    service, runner = make_service()
    await service.start()
    queue = service.subscribe()
    netstat = (runner.directory / "netstat_inet.txt").read_text()
    runner.overrides[("netstat", "-rnW", "-f", "inet")] = (
        netstat + "203.0.113.128/25   198.51.100.1       UGSc                utun3       \n"
    )
    assert await service.collect(core=True) is True
    assert service.revision == 2
    (event,) = drain(queue)
    assert event["event_type"] == "state" and event["revision"] == 2
    assert any(r["destination"] == "203.0.113.128/25" for r in event["payload"]["snapshot"]["routes"])


@pytest.mark.anyio
async def test_failing_collection_keeps_last_good_data_and_is_not_live():
    service, runner = make_service()
    await service.start()
    routes_before = len(service.snapshot.routes)
    runner.failures[("netstat", "-rnW", "-f", "inet")] = "timeout"
    assert await service.collect(core=True) is True  # state transition counts as a change
    status = next(s for s in service.snapshot.collection if s.feature == "routes_ipv4")
    assert status.state == "failing" and status.error_kind == "timeout" and status.last_success_at is not None
    assert len(service.snapshot.routes) == routes_before  # last good data retained, marked failing
    assert service.freshness.state == "failing"
    del runner.failures[("netstat", "-rnW", "-f", "inet")]
    await service.collect(core=True)
    assert service.freshness.state == "live"


def test_stale_transition():
    from datetime import UTC, datetime, timedelta

    from app.collectors.base import FeatureResult

    tracker = FeatureTracker("routes_ipv4", interval=5)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert tracker.status(now, True).state == "pending"
    tracker.record(FeatureResult("routes_ipv4", ok=True), now)
    assert tracker.status(now + timedelta(seconds=5), True).state == "ok"
    assert tracker.status(now + timedelta(seconds=60), True).state == "stale"
    tracker.record(FeatureResult("routes_ipv4", ok=True, issue_count=2, message="2 lines skipped"), now)
    assert tracker.status(now, True).state == "partial"
    assert tracker.status(now, False).state == "unsupported"


@pytest.mark.anyio
async def test_refresh_cooldown():
    service, _ = make_service()
    await service.start()
    await service.refresh_now()
    with pytest.raises(ApiProblem) as info:
        await service.refresh_now()
    assert info.value.status_code == 429 and "Retry-After" in info.value.headers


@pytest.mark.anyio
async def test_route_lookup_validation_and_matching():
    service, _ = make_service()
    await service.start()
    for bad in ("example.com", "192.0.2.1 -inet6", "1.2.3.4/24", "fe80::1%bogus0", "192.0.2.1%en7", ""):
        with pytest.raises(ApiProblem) as info:
            await service.lookup_route(bad)
        assert info.value.status_code == 422 and info.value.code == "invalid_destination"

    on_link = await service.lookup_route("192.0.2.50")
    assert (on_link.status, on_link.interface_id, on_link.gateway, on_link.route_cidr) == (
        "ok",
        "en7",
        None,
        "192.0.2.0/24",
    )
    assert on_link.match_confidence == "exact" and on_link.source_address == "192.0.2.10"
    assert "No packet was sent" in on_link.note

    default = await service.lookup_route("8.8.8.8")
    selected = next(r for r in service.snapshot.routes if r.is_selected_default and r.family == "ipv4")
    assert default.gateway == "192.0.2.1" and default.matched_route_id == selected.id

    tunnel = await service.lookup_route("203.0.113.9")
    assert tunnel.interface_id == "utun3" and tunnel.gateway == "198.51.100.1" and tunnel.match_confidence == "exact"

    v6 = await service.lookup_route("2001:db8:99::1")
    assert v6.family == "ipv6" and v6.gateway == "fe80::5e:10ff:fe00:1" and v6.gateway_scope == "en7"

    scoped = await service.lookup_route("fe80::20:1%en7")
    assert scoped.destination == "fe80::20:1%en7" and scoped.interface_id == "en7"


@pytest.mark.anyio
async def test_resolve_gateway():
    service, _ = make_service()
    await service.start()
    tunnel = next(g for g in service.snapshot.gateways if g.interface_id == "utun3" and g.family == "ipv4")
    response = await service.resolve_gateway(tunnel.id)
    assert response.icmp_result == "not_attempted" and "no MAC" in response.message
    gateway = next(g for g in service.snapshot.gateways if g.ip == "192.0.2.1")
    response = await service.resolve_gateway(gateway.id)
    assert response.icmp_result == "responded" and response.gateway.mac == "02:00:5e:10:00:01"
    with pytest.raises(ApiProblem) as info:
        await service.resolve_gateway("gw-unknown")
    assert info.value.status_code == 404


@pytest.mark.anyio
async def test_unsupported_platform_reports_honestly():
    settings = Settings(mode="live", static_dir=None, platform="linux")
    collector = DemoCollector()
    collector.platform_supported = False
    service = NetworkStateService(settings, collector, FixtureProber(delay_seconds=0), FIXTURE_POLICY, poll_loop=False)
    await service.start()
    assert service.snapshot.interfaces == []
    assert service.snapshot.warnings[0].code == "unsupported_platform"
    assert service.freshness.state == "failing"
    assert all(s.state == "unsupported" for s in service.snapshot.collection)
    with pytest.raises(ApiProblem) as info:
        await service.refresh_now()
    assert info.value.status_code == 409


@pytest.mark.anyio
async def test_discovery_results_flow_into_devices():
    service, _ = make_service(discovery_rate_per_second=1000.0)
    await service.start()
    job = await service.discovery.start("en7", "192.0.2.0/27")
    task = service.discovery._jobs[job.id].task
    await task
    finished = service.discovery.get(job.id)
    assert finished.state == "completed" and finished.responded == 2  # 192.0.2.1 and 192.0.2.20 in the demo responders
    results = {r.ip: r for r in finished.results}
    assert results["192.0.2.20"].mac == "02:00:5e:10:00:20"
    peer = next(d for d in service.devices if any(a.ip == "192.0.2.20" for a in d.addresses))
    assert peer.observation_status == "responded_to_ping" and "icmp" in peer.sources


@pytest.mark.anyio
async def test_polling_slows_down_without_viewers_and_resumes_for_a_new_one(monkeypatch):
    import app.state as state_module

    service, _ = make_service()
    await service.start()
    assert service._interval(5.0) == 5.0
    service._last_viewer_at -= state_module.IDLE_AFTER_SECONDS + 1
    assert service._interval(5.0) == 5.0 * state_module.IDLE_FACTOR
    service._next_due["core"] = 10**9
    queue = service.subscribe()
    assert service._interval(5.0) == 5.0 and service._next_due["core"] < 10**9
    service.unsubscribe(queue)


@pytest.mark.anyio
async def test_unparseable_core_output_keeps_last_good_data_and_is_not_live():
    service, runner = make_service()
    await service.start()
    routes_before = len([r for r in service.snapshot.routes if r.family == "ipv4"])
    runner.overrides[("netstat", "-rnW", "-f", "inet")] = "Routing tables\n\nSomething else:\nnot a table\n"
    await service.collect(core=True)
    status = next(s for s in service.snapshot.collection if s.feature == "routes_ipv4")
    assert status.state == "failing" and status.error_kind == "parse_error"
    assert len([r for r in service.snapshot.routes if r.family == "ipv4"]) == routes_before
    assert service.freshness.state == "failing"


@pytest.mark.anyio
async def test_wifi_collection_does_not_block_core_polling():
    import asyncio
    import time

    service, _ = make_service()
    await service.start()
    original = service.collector.collect_wifi

    def slow_wifi(names):
        time.sleep(0.6)
        return original(names)

    service.collector.collect_wifi = slow_wifi
    service._start_wifi_collection()
    await asyncio.sleep(0.05)
    started = time.monotonic()
    await service.collect(core=True)
    assert time.monotonic() - started < 0.4
    await service._wifi_task
    assert next(s for s in service.snapshot.collection if s.feature == "wifi").state == "ok"


def test_slow_client_queue_drops_progress_before_state():
    import asyncio

    from app.state import _drop_one

    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=3)
    for message in (
        '{"event_type": "state", "n": 1}',
        '{"event_type": "discovery", "n": 2}',
        '{"event_type": "state", "n": 3}',
    ):
        queue.put_nowait(message)
    _drop_one(queue)
    remaining = [queue.get_nowait() for _ in range(queue.qsize())]
    assert remaining == ['{"event_type": "state", "n": 1}', '{"event_type": "state", "n": 3}']


@pytest.mark.anyio
async def test_scan_results_are_not_attributed_to_a_network_the_mac_moved_to():
    service, runner = make_service(discovery_rate_per_second=1000.0)
    service.prober.delay_seconds = 0.05
    await service.start()
    job = await service.discovery.start("en7", "192.0.2.0/24")
    await asyncio.sleep(0.2)
    ifconfig = (runner.directory / "ifconfig.txt").read_text()
    runner.overrides[("ifconfig", "-a", "-v")] = ifconfig.replace(
        "inet 192.0.2.10 netmask 0xffffff00 broadcast 192.0.2.255",
        "inet 203.0.113.10 netmask 0xffffff00 broadcast 203.0.113.255",
    )
    await service.collect(core=True)
    await service.discovery._jobs[job.id].task
    finished = service.discovery.get(job.id)
    assert finished.state == "cancelled" and finished.cancel_reason.startswith("Network changed")
    assert not any("icmp" in d.sources for d in service.devices if d.in_current_network)
