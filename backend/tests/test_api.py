"""HTTP/WebSocket contract, structured errors and local-only request guards."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.collectors.fixture import FixtureProber
from app.config import Settings
from app.main import create_app

BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}


@pytest.fixture
def client():
    settings = Settings(mode="fixture", static_dir=None, discovery_rate_per_second=1000.0)
    app = create_app(settings, prober=FixtureProber(delay_seconds=0.002), poll_loop=False)
    with TestClient(app, base_url=BASE) as test_client:
        yield test_client


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"} and body["error"]["code"] == code and body["error"]["message"]
    return body["error"]


def test_health(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["schema_version"] == 1 and body["mode"] == "fixture" and body["is_demo"]
    assert body["freshness"]["state"] == "live" and body["revision"] >= 1
    assert {f["feature"] for f in body["features"]} >= {"interfaces", "routes_ipv4", "neighbors_ipv4", "wifi"}


def test_snapshot_graph_devices_state(client):
    snapshot = client.get("/api/snapshot").json()
    assert snapshot["snapshot"]["schema_version"] == 1 and snapshot["snapshot"]["is_demo"]
    assert snapshot["snapshot"]["captured_at"].endswith("Z")
    assert client.get("/api/graph").json()["graph"]["nodes"]
    assert client.get("/api/devices").json()["devices"]
    state = client.get("/api/state").json()
    assert {"revision", "snapshot", "graph", "devices", "freshness", "discovery"} <= set(state)


def test_refresh_and_cooldown(client):
    assert client.post("/api/refresh", headers=ORIGIN).status_code == 200
    response = client.post("/api/refresh", headers=ORIGIN)
    assert_error(response, 429, "refresh_cooldown")
    assert int(response.headers["retry-after"]) >= 1


def test_route_lookup_contract(client):
    response = client.post("/api/route-lookup", json={"destination": "198.51.100.8"}, headers=ORIGIN)
    body = response.json()
    assert response.status_code == 200 and body["status"] == "ok" and body["interface_id"] == "utun3"
    assert "No packet was sent" in body["note"]
    assert_error(client.post("/api/route-lookup", json={"destination": "example.com"}), 422, "invalid_destination")
    assert_error(client.post("/api/route-lookup", json={}), 422, "invalid_request")
    assert_error(
        client.post("/api/route-lookup", json={"destination": "1.1.1.1", "flags": "-x"}), 422, "invalid_request"
    )
    assert_error(client.post("/api/route-lookup", json={"destination": "x" * 65}), 422, "invalid_request")


def test_gateway_resolve(client):
    gateways = client.get("/api/snapshot").json()["snapshot"]["gateways"]
    gateway = next(g for g in gateways if g["ip"] == "192.0.2.1")
    body = client.post("/api/gateways/resolve", json={"gateway_id": gateway["id"]}).json()
    assert body["icmp_result"] == "responded" and body["gateway"]["mac"] == "02:00:5e:10:00:01"
    assert_error(client.post("/api/gateways/resolve", json={"gateway_id": "nope"}), 404, "unknown_gateway")


def wait_for_job(client, job_id, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/discovery/jobs/{job_id}").json()
        if job["state"] not in ("idle", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError("discovery did not finish")


def test_discovery_start_status_and_results(client):
    eligible = client.get("/api/discovery/eligible-subnets").json()
    assert eligible["is_demo"] and eligible["max_addresses"] == 256
    (subnet,) = eligible["subnets"]
    assert subnet["interface_id"] == "en7" and subnet["targets"][0]["probe_count"] == 253

    response = client.post("/api/discovery/jobs", json={"interface_id": "en7", "cidr": "192.0.2.0/26"})
    assert response.status_code == 202
    job = response.json()
    assert job["is_simulated"] and job["limits"]["concurrency"] == 8 and job["total"] == 62
    done = wait_for_job(client, job["id"])
    assert done["state"] == "completed" and done["results_included"]
    assert done["responded"] + done["did_not_respond"] + done["errors"] == done["total"]
    assert {r["result"] for r in done["results"]} <= {"responded", "did_not_respond", "error"}


def test_discovery_rejections_and_conflicts(client):
    error = assert_error(
        client.post("/api/discovery/jobs", json={"interface_id": "en7", "cidr": "8.8.8.0/24"}), 400, "not_private"
    )
    assert error["field"] == "cidr"
    assert_error(
        client.post("/api/discovery/jobs", json={"interface_id": "utun3", "cidr": "198.51.100.0/24"}),
        400,
        "tunnel_excluded",
    )
    assert_error(
        client.post("/api/discovery/jobs", json={"interface_id": "en7; ls", "cidr": "192.0.2.0/24"}),
        422,
        "invalid_request",
    )
    first = client.post("/api/discovery/jobs", json={"interface_id": "en7", "cidr": "192.0.2.0/24"}).json()
    assert_error(
        client.post("/api/discovery/jobs", json={"interface_id": "en7", "cidr": "192.0.2.0/24"}), 409, "job_running"
    )
    cancelled = client.post(f"/api/discovery/jobs/{first['id']}/cancel").json()
    assert cancelled["state"] in ("cancelled", "completed")
    assert_error(client.get("/api/discovery/jobs/unknown"), 404, "unknown_job")


def test_websocket_sends_state_on_connect(client):
    with client.websocket_connect("/api/events", headers={"Host": "127.0.0.1:8765", **ORIGIN}) as ws:
        event = ws.receive_json()
        assert event["event_type"] == "state" and event["schema_version"] == 1
        assert event["revision"] >= 1 and event["sent_at"].endswith("Z")
        assert {"snapshot", "graph", "devices", "freshness"} <= set(event["payload"])
        client.post("/api/refresh", headers=ORIGIN)
        follow_up = ws.receive_json()
        assert follow_up["event_type"] in ("state", "freshness")


def test_websocket_rejects_foreign_origin(client):
    headers = {"Host": "127.0.0.1:8765", "Origin": "https://evil.example"}
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/api/events", headers=headers) as ws:
        ws.receive_json()
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/api/events", headers={"Host": "evil.example"}) as ws,
    ):
        ws.receive_json()


def test_host_header_guard(client):
    assert_error(client.get("/api/health", headers={"Host": "evil.example"}), 421, "invalid_host")
    assert client.get("/api/health", headers={"Host": "localhost:8765"}).status_code == 200


def test_cross_site_requests_rejected(client):
    assert_error(client.post("/api/refresh", headers={"Origin": "https://evil.example"}), 403, "forbidden_origin")
    assert_error(client.post("/api/refresh", headers={"Sec-Fetch-Site": "cross-site"}), 403, "forbidden_origin")
    response = client.post(
        "/api/route-lookup", content='{"destination": "192.0.2.1"}', headers={"Content-Type": "text/plain", **ORIGIN}
    )
    assert_error(response, 415, "unsupported_media_type")
    # Outside dev mode, another local app on Vite's default port is just another foreign origin.
    vite = {"Origin": "http://localhost:5173"}
    assert_error(
        client.post("/api/route-lookup", json={"destination": "192.0.2.1"}, headers=vite), 403, "forbidden_origin"
    )


def dev_client():
    settings = Settings(mode="fixture", static_dir=None, dev_mode=True)
    return TestClient(create_app(settings, poll_loop=False), base_url=BASE)


def test_vite_origin_and_cors_only_in_dev_mode(client):
    preflight = {"Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "GET"}
    assert "access-control-allow-origin" not in client.options("/api/health", headers=preflight).headers
    with dev_client() as dev:
        allowed = dev.options("/api/health", headers=preflight)
        assert allowed.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
        vite = {"Origin": "http://localhost:5173"}
        assert dev.post("/api/route-lookup", json={"destination": "192.0.2.1"}, headers=vite).status_code == 200
        denied = dev.get("/api/health", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in denied.headers


def test_unknown_routes_and_docs(client):
    assert_error(client.get("/api/nope"), 404, "not_found")
    assert client.get("/api/openapi.json").json()["info"]["title"] == "Network Explorer"
    assert client.get("/docs").status_code in (404, 200)  # no CDN-backed Swagger UI is mounted
    assert "swagger" not in client.get("/docs").text.lower()


def test_diagnostics_raw_requires_debug(client):
    assert client.get("/api/diagnostics").json()["debug_enabled"] is False
    assert_error(client.get("/api/diagnostics?include_raw=true"), 403, "debug_disabled")


def test_static_ui_serving(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>app</html>")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("nope")
    app = create_app(Settings(mode="fixture", static_dir=tmp_path), poll_loop=False)
    with TestClient(app, base_url=BASE) as c:
        assert c.get("/").text == "<html>app</html>"
        assert c.get("/devices").text == "<html>app</html>"  # SPA fallback
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert "nope" not in c.get("/../secret.txt").text
        assert_error(c.get("/%00"), 404, "not_found")  # invalid path bytes are a 404, not a server error
        assert_error(c.get("/api/missing"), 404, "not_found")


def test_missing_ui_page(client):
    assert "has not been built" in client.get("/").text
