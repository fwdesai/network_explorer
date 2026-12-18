# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Network Explorer is a macOS network observability dashboard: a Python/FastAPI backend reads allowlisted macOS commands and serves a React + React Flow UI on `127.0.0.1`. `NETWORK_EXPLORER_SPEC.md` holds the product requirements: §16 is the definition of done, §18 lists what is out of scope. The GitHub repository is `fwdesai/network_explorer`.

## Commands

```bash
./scripts/start.sh                              # bootstrap .venv + npm ci + build, serve UI+API on 127.0.0.1:8765
NETWORK_EXPLORER_MODE=fixture ./scripts/start.sh  # demo data, never runs network commands (works on Linux too)
./scripts/dev.sh                                # backend auto-reload (:8765) + Vite HMR (:5173, proxies /api + WS)
./scripts/doctor.sh                             # read-only prerequisite / OS / port checks
./scripts/gen-types.sh                          # regenerate frontend/src/types/api.gen.ts + frontend/tests/fixtures/state.json

cd backend && ../.venv/bin/python -m pytest                          # all backend tests (needs requirements-dev.txt)
cd backend && ../.venv/bin/python -m pytest tests/test_parsers.py -k ndp   # single file / filter
cd backend && ../.venv/bin/python -m pytest -m macos                 # read-only tests against this Mac's real commands
.venv/bin/ruff check backend scripts && .venv/bin/ruff format --check backend scripts   # config in ruff.toml

cd frontend && npm run typecheck && npm test && npm run build      # TypeScript 7 (tsc), Vitest + RTL, Vite 8
cd frontend && npx vitest run tests/layout.test.ts                 # single frontend test file
```

Python dependencies are exact pins in `backend/requirements.txt` and `backend/requirements-dev.txt` (regenerate with `pip freeze` in a clean venv). Frontend pins are in `package.json` and `package-lock.json`. The scripts must keep working on macOS bash 3.2, must never install anything globally, and must not invoke `/usr/bin/python3` or `/usr/bin/git` when the Command Line Tools are missing, because that opens an installer dialog (see `scripts/lib.sh`).

## Architecture

Data flows one way:

**runner → parsers → snapshot → state → api → UI**

- **`collectors/runner.py`**: the only place subprocesses run. It uses an allowlist of absolute paths, `shell=False`, timeouts and `LC_ALL=C`. Failures are classified as `missing_command`, `nonzero_exit`, `timeout` or `permission_denied`.
- **`collectors/parsers.py`**: pure text → dataclasses plus `ParseIssue`s. Every parser change needs a sanitized fixture in `backend/tests/fixtures/macos/`. Known macOS quirks:
  - MACs drop leading zeros.
  - netstat prints BSD shorthand destinations (`192.0.2`, `127`, `fe80::%en0/64`).
  - `route get` exits 0 even when it reports "not in table".
- **`collectors/macos.py`**: `MacOSCollector` produces `CoreCollection`, `NeighborCollection` and `WifiCollection`, each with per-feature `FeatureResult`. `MacOSProber` sends one ping bound to the interface.
- **`collectors/fixture.py`**: demo mode is the *same* `MacOSCollector` running over `FileFixtureRunner` with canned output in `backend/app/demo_data/`, plus a simulated `FixtureProber`. Tests use `FileFixtureRunner` overrides and failures to build scenarios (see `tests/conftest.py`: `runner_with`, `snapshot_from`, `WIRED_VPN`).
- **`snapshot.py`**: builds the canonical `NetworkSnapshot` from `models.py`, which is the API source of truth.
  - Interface classification: Wi-Fi comes from `networksetup` hardware ports, falling back to `ifconfig -v` `type: Wi-Fi` on `en*`.
  - Kernel-selected default route: from `route -n get default`.
  - Gateway MAC: taken only from ARP/NDP or the routing table's link-layer entries.
- **`state.py`**: `NetworkStateService` runs the poll loop. Interface, route and neighbor collections run in threads under `_collect_lock`. Wi-Fi metadata (the slow `system_profiler`) has its own task and lock. A failed core feature keeps its last good data but is marked failing or stale, and a failed kernel default-route lookup falls back to the routing table per family.
  - A content fingerprint that ignores timestamps decides whether the revision bumps. A changed fingerprint broadcasts a WS `state` event; otherwise a `freshness` event is sent.
  - The service also hosts route lookup and gateway resolve.
- **`devices.py`, `graph.py`, `discovery.py`**:
  - `devices.py`: inventory keyed by interface + network context + MAC (or IP).
  - `graph.py`: every edge carries `evidence_kind`, `line_style` and `source_reference`.
  - `discovery.py`: validation plus a bounded job runner.
- **`api.py`, `security.py`, `main.py`**: routes under `/api`, Host/Origin/content-type guards, structured `{"error": {...}}` responses, and SPA static serving from `frontend/dist`.
- **Frontend** (`frontend/src`):
  - `store.ts` (zustand) holds the latest `StateBundle`, the selection, and UI-only layout state (`layoutSlots`, `draggedPositions`, `viewport`).
  - `lib/layout.ts` works in two steps. `assignSlots` gives each node a stable slot (interface band, gateway row, device-grid cell), cached in the store so refreshes never reorder the map. `placeNodes` turns slots into coordinates from each box's real size. `NetworkMap`'s `NodeMeasurer` renders off-screen copies of the boxes and measures them before paint, so tall boxes (long IPv6 labels, wrapped badges) push their neighbors away instead of overlapping them. Anything that changes a box's size belongs in `NodeBox`, which both the map and the measurer render.
  - `lib/highlights.ts` derives routing-table and graph highlights from the selection.
  - `hooks/useLiveState.ts` handles the initial `GET /api/state` plus the WebSocket with reconnect.

After editing `backend/app/models.py` or `demo_data/`, run `./scripts/gen-types.sh`. `backend/tests/test_contract.py` fails when the generated files are stale.

## Rules that are easy to violate

- **Never fabricate data.** Missing values get an explicit `DataStatus`: `unavailable`, `permission_required`, `not_applicable` or `error`.
  - Never substitute an all-zero MAC or a synthetic gateway.
  - `private_mac_mode` stays `"unknown"`.
  - BSSID, interface MAC and gateway MAC are distinct facts.
  - A missing ping reply is not "offline".
- **Never hardcode network values.** No `en0`, no `/24`, no `192.168.1.1` in production code. Fixtures use documentation ranges, neutral RFC 1918 test ranges (`10.20.x`, `172.16.x`) and synthetic MACs. `tests/test_fixture_privacy.py` enforces this, so never commit real command output.
- **Discovery safety is enforced server-side.** The target must be RFC 1918, at most 256 addresses, and inside a currently assigned on-link subnet. Interface kinds are an allow-list: Wi-Fi and Ethernet only, so tunnels, overlay VPNs such as `feth`, bridges and unknown adapters are out. Interface and route data must be fresh (`require_current_data`). Only one job runs at a time, limited to concurrency 8 and about 20 probes/s. Data is re-collected before the first probe and every few seconds during the run, and a `NetworkIdentity` change (own IP or MAC, gateway IP or MAC, SSID) cancels the job and stops its results from being attributed. Fixture mode uses `FIXTURE_POLICY` (documentation ranges) with the simulated prober.
- **Privacy:** bind loopback only, no telemetry or CDN or external lookups (the FastAPI docs UI is disabled for that reason). Log feature status changes only, never MACs, SSIDs, routes or command arguments.
- **React Flow is v13.** `onNodesChange` receives a changeset, so use `changes.applyTo(nodes)`. Do not enable `elevateEdgesOnSelect`: it draws neighbor edges over nodes.
