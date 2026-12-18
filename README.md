# Network Explorer

A local macOS dashboard that shows **your Mac's own network state**: interfaces and their addresses, the real routing tables, the default gateway, the devices in this Mac's neighbor caches, and (when you ask for it) a bounded ping discovery of your local subnet. A small Python backend reads standard macOS commands, and a browser UI on `127.0.0.1` displays the results.

![Network Explorer showing demo data](docs/screenshot-demo.png)

*The screenshot uses the built-in demo data (documentation addresses), not a real network.*

## What it shows, and what it cannot tell you

| Shows (from macOS) | Does **not** claim |
| --- | --- |
| Every interface, found at runtime (the Wi-Fi interface comes from macOS's hardware-port list, never an assumed `en0`) | That an inactive or unknown interface is "broken" |
| Current MAC address, labeled "Current MAC (may be private)", and the hardware MAC when macOS reports one | Whether Private Wi-Fi Address is set to Off, Fixed or Rotating. Comparing two MACs cannot tell, so the mode is shown as **Unknown** |
| IPv4/IPv6 addresses, prefixes and derived subnets | |
| Full IPv4 and IPv6 routing tables, with the **kernel-selected** default route marked separately from interface-scoped defaults | That a route proves a destination is reachable |
| Default gateway IP, interface, and MAC **only when an ARP/NDP entry exists** (otherwise `Unresolved`, or `Not applicable` for tunnels) | That the gateway is your Wi-Fi access point. The gateway MAC, the access point's BSSID and your interface MAC can all differ |
| SSID, BSSID, channel and signal, when macOS allows it | Anything macOS withheld. These fields show *Permission required* |
| Neighbors from the ARP/NDP caches, kept apart from ping results | That a cached neighbor is online now, or that a host that ignored ping is offline |
| Which route macOS would pick for an IP you enter | A traceroute or a reachability test: the lookup sends no packets |

Lines in the network map state their evidence:

- **Solid** means system-verified (the interface list, the routing table, or an OS-reported Wi-Fi association).
- **Dashed** means seen on the same link through the ARP/NDP cache. It is not a physical cable or a Wi-Fi association.
- **Dotted** means inferred (for example, two gateways with the same MAC, or an ICMP-only reply) or no longer verified.

Map positions only help readability. They are not topology.

## Requirements

- **macOS 15 (Sequoia) or newer.** It was developed and tested on macOS 15.0.1 on Apple Silicon. macOS 14 will probably work but is not a tested target.
- **Python 3.11+**: use the [python.org macOS installer](https://www.python.org/downloads/macos/). The system `/usr/bin/python3` is too old.
- **Node.js 22.12+ with npm**: use the current LTS from [nodejs.org](https://nodejs.org/en/download). Running the frontend tests needs Node 22.22.2+ or 24.15+.
- **Git**.

Homebrew is optional (`brew install python node git`). Nothing needs `sudo`, extra permissions, kernel extensions, or router credentials.

An internet connection is needed only for the first dependency install. After that, the app runs fully offline.

## Quick start

```bash
git clone git@github.com:fwdesai/network_explorer.git
cd network_explorer
./scripts/start.sh
```

Without GitHub SSH keys, clone over HTTPS:

```bash
git clone https://github.com/fwdesai/network_explorer.git
cd network_explorer
./scripts/start.sh
```


On the first run, `start.sh` does the following:

1. Checks for macOS, Python 3.11+ and Node.js.
2. Creates a repo-local `.venv` and installs the pinned Python packages. Nothing is installed globally.
3. Runs `npm ci` from the committed lockfile.
4. Builds the web UI.
5. Starts one server on <http://127.0.0.1:8765/> and opens it in your browser.

Later runs skip the steps that are already done. Press **Ctrl+C** to stop.

If anything fails, run `./scripts/doctor.sh` for a read-only check of prerequisites, the macOS commands, the port and the build state.

### Options (environment variables, all optional; no `.env` file needed)

| Variable | Default | Purpose |
| --- | --- | --- |
| `NETWORK_EXPLORER_PORT` | `8765` | Backend port (always bound to `127.0.0.1`) |
| `NETWORK_EXPLORER_MODE` | `live` | `fixture` serves deterministic demo data and never probes the network |
| `NETWORK_EXPLORER_POLL_SECONDS` | `5` | Interface/route refresh interval |
| `NETWORK_EXPLORER_NEIGHBOR_POLL_SECONDS` | `10` | ARP/NDP refresh interval |
| `NETWORK_EXPLORER_WIFI_POLL_SECONDS` | `60` | Wi-Fi metadata refresh interval (`system_profiler` is slow) |
| `NETWORK_EXPLORER_NO_BROWSER` | unset | `1` stops `start.sh` from opening a browser |
| `NETWORK_EXPLORER_PYTHON` | auto | Path to a specific Python 3.11+ interpreter |
| `NETWORK_EXPLORER_DEBUG` | unset | `1` keeps raw command output **in memory** for `/api/diagnostics?include_raw=true` (see Privacy) |

## Using it

- **Overview:** interface cards on the left, the network map in the middle, an inspector on the right, and the routing table at the bottom. Selecting an interface highlights every routing-table row that uses it. Selecting a route, gateway or device highlights the matching map elements. The map, your selection, your zoom and any nodes you dragged survive refreshes.
- **Devices:** the neighbor-cache inventory. Status is one of *Responded to ping*, *Observed in neighbor cache*, *No ICMP response* or *Not recently observed*.
- **Routing:** the route inspector (enter an IP to see the interface, next hop and matching row macOS would use) plus the full table with search and filters.
- **Subnet View:** an address grid for a local IPv4 subnet, shown one /24 at a time. Cells show self, gateway, responded, observed or unknown.
- **Discover local devices:** opt-in only. Choose an interface and range, check the address count, then press **Start discovery**.
  - The server allows only RFC 1918 private IPv4 ranges on a **Wi-Fi or Ethernet** interface. VPN, tunnel, overlay (for example ZeroTier `feth`), bridge and unrecognized adapters are excluded.
  - The range must be directly connected and on-link in the routing table, up to 256 addresses. Larger subnets must be split into a /24 or smaller.
  - It sends one ICMP echo per address, at most 20 per second and 8 at a time, runs one job at a time, and lets you cancel.
  - Interface and route data must be current. It is re-collected right before probing and every few seconds during the job. If this Mac's address or MAC, the gateway's address or MAC, or the SSID changes, the scan stops and its results are not attributed to the new network, even if it reuses the same subnet.
  - Nothing scans automatically, including when you join a new network. Only scan networks you are authorized to inspect.
- **Resolve gateway:** when the gateway MAC is `Unresolved`, this sends one ping to the gateway and re-reads the neighbor cache.

## Demo mode

```bash
NETWORK_EXPLORER_MODE=fixture ./scripts/start.sh
```

Demo mode runs the real parsing pipeline on sanitized command output in `backend/app/demo_data/`. All addresses are documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`, `2001:db8::/32`) and all MACs are synthetic. The UI shows a **DEMO DATA — NOT YOUR NETWORK** badge, and discovery is simulated: no packets are sent. Demo mode also works on Linux for UI development.

## Development

```bash
./scripts/dev.sh        # FastAPI with auto-reload on :8765 + Vite hot reload on http://127.0.0.1:5173
```

Vite proxies `/api` (including the WebSocket) to the backend. Ctrl+C stops both processes.

Project layout:

```text
backend/app/
  collectors/runner.py    allowlisted subprocess execution (absolute paths, shell=False, timeouts, C locale)
  collectors/parsers.py   pure text parsers for ifconfig, networksetup, netstat, route, arp, ndp, ipconfig, system_profiler, ping
  collectors/macos.py     macOS collector + ping prober; collectors/base.py is the OS-neutral protocol
  collectors/fixture.py   demo-mode runner and simulated prober
  snapshot.py             parsed output -> canonical NetworkSnapshot (models.py is the source of truth)
  state.py                polling, freshness, change detection, WebSocket fan-out, route lookup
  graph.py / devices.py   evidence-driven graph and device inventory
  discovery.py            validation and bounded execution of opt-in scans
  api.py / main.py / security.py   REST + WebSocket API, loopback/origin guards, static UI
frontend/src/             React + TypeScript + React Flow UI (types/api.gen.ts is generated)
scripts/                  start.sh, dev.sh, doctor.sh, gen-types.sh
```

The TypeScript API types are generated from the Pydantic models. After changing `backend/app/models.py` or the demo data, run `./scripts/gen-types.sh`. A backend test fails if the generated files are stale.

### Tests and checks

```bash
# backend (from the repo root, after start.sh or dev.sh has created .venv)
.venv/bin/python -m pip install -r backend/requirements-dev.txt   # dev.sh does this for you
cd backend
../.venv/bin/python -m pytest                 # all tests; macOS-only tests skip elsewhere
../.venv/bin/python -m pytest tests/test_parsers.py -k netstat   # a subset
../.venv/bin/python -m pytest -m macos        # read-only checks against this Mac's real commands
../.venv/bin/ruff check . && ../.venv/bin/ruff format --check .

# frontend
cd frontend
npm run typecheck
npm test
npm run build
```

The macOS integration tests run the real collectors and check that this OS release's output parses with no skipped lines. They make no assumptions about interface names or addresses, and they send one ping, to `127.0.0.1` only. CI runs the parser, fixture and API tests on Linux and macOS, plus the frontend type-check, tests and build.

## Privacy and security

- The server binds to `127.0.0.1` only. A Host-header check blocks DNS rebinding, and state-changing requests and WebSocket connections from other origins are rejected. The Vite dev-server origin (port 5173) is trusted, and CORS enabled, only when running `./scripts/dev.sh`.
- Everything stays in memory. Nothing is written to disk and nothing is persisted between runs.
- There is no telemetry, no analytics, no accounts, no cloud backend, and no external lookups (no vendor/OUI or geolocation services). FastAPI depends on the `opentelemetry-api` package, but no SDK or exporter is installed, so it does nothing. The bundled API docs page is disabled because it would load assets from a CDN. The OpenAPI schema is still available at `/api/openapi.json`.
- Logs contain collector status changes only. They never include MAC addresses, SSIDs, routing tables or snapshots. Raw command output is held in memory only with `NETWORK_EXPLORER_DEBUG=1`.
- Commands run from a fixed allowlist with absolute paths and argument lists, never through a shell. User input (route lookups, scan ranges) is validated with Python's `ipaddress` module before use.
- Committed fixtures contain only documentation or neutral test addresses and synthetic MACs. A test enforces this.

## Permissions and limitations

- **SSID/BSSID:** read from `ipconfig getsummary` and `system_profiler SPAirPortDataType`. Recent macOS releases redact some of this, BSSID in particular, unless Location Services authorizes the app asking. Network Explorer does not request that permission and does not work around it, so these fields may show *Permission required*. An access-point node appears on the map only when the BSSID is known. A CoreWLAN helper is a possible future enhancement.
- **Private Wi-Fi address mode:** always reported as *Unknown*.
- **Gateway MAC:** available only from the ARP/NDP caches. Gateways reached through tunnels have none (*Not applicable*).
- **Discovery** is IPv4 ICMP only. Many devices ignore ping, and some networks isolate clients, so replies may arrive without a visible MAC. No port scanning, name resolution, mDNS or vendor lookups (planned as future work).
- **Hostnames** are not resolved in v1, and device types are never guessed.
- **Refresh:** polling every 5 s (interfaces/routes), 10 s (neighbors) and 60 s (Wi-Fi). With no browser connected for 30 s, polling slows to a third of that rate; it speeds back up when a page connects. The UI shows when each source last succeeded and stops saying "Live" when collection is stale or failing.
- macOS command formats change between releases. Unexpected output becomes a partial snapshot plus warnings, never invented data.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `No Python 3.11+ interpreter found` | Install Python from python.org, or point `NETWORK_EXPLORER_PYTHON` at an existing one |
| A dialog asks to install command line developer tools | It came from the system `python3` or `git` stub. Install Python from python.org (the scripts avoid triggering this stub themselves) |
| `Port 8765 is already in use` | Network Explorer is probably already running at <http://127.0.0.1:8765/>. Otherwise use `NETWORK_EXPLORER_PORT=8766 ./scripts/start.sh` |
| `npm ci` or `pip install` fails | The first run needs internet access to download dependencies. Retry on a working connection |
| SSID/BSSID show *Permission required* | Expected on recent macOS. See Permissions above |
| The UI says *Disconnected* | The backend stopped. Restart `./scripts/start.sh`; the UI reconnects automatically |
| Something looks wrong | Run `./scripts/doctor.sh`, then check the Host inspector (click the Mac node), which lists each collector's status and errors |

## API

All endpoints are under `/api` and return structured errors as `{"error": {"code", "message", "field"}}`:

`GET /health` · `GET /state` · `GET /snapshot` · `GET /graph` · `GET /devices` · `POST /refresh` · `POST /route-lookup` · `POST /gateways/resolve` · `GET /discovery/eligible-subnets` · `POST /discovery/jobs` · `GET /discovery/jobs/{id}` · `POST /discovery/jobs/{id}/cancel` · `GET /diagnostics` · `WS /events`

`/events` sends a full `state` event on connect and whenever data changes, `freshness` events when nothing changed, and `discovery` progress events. Each event carries `event_type`, `schema_version`, `sent_at` and a monotonic `revision`.

