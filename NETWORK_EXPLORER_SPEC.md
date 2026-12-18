# Network Explorer — Implementation Specification

> **Audience:** Coding agent implementing the project in GitHub.
> **Repository:** `git@github.com:fwdesai/netowrk_explorer.git`
> **Product name:** Network Explorer
> **Platform:** macOS first; local backend + browser UI
> **Status:** Implementation-ready specification, December 2026

## 0. Instructions to the coding agent

Build the application described here **in the existing repository**. The repository spelling is intentionally preserved as supplied: `netowrk_explorer`, not `network_explorer`. Inspect the repository before changing files; preserve any useful existing contents. Do **not** assume the repository is empty, and do not require the original author's laptop, network, credentials, filesystem paths, MAC addresses, IP addresses, or SSID.

Prioritize an end-to-end **working, locally runnable macOS application** over speculative features. Implement the v1 acceptance criteria in section 16. When a macOS API is restricted, unavailable, or produces unexpected output, show an explicit *unavailable / permission required / unsupported* state; never fabricate live data. Keep the app useful when disconnected from Wi-Fi or when a VPN is active.

Implement in small, reviewable steps with tests. At the end, provide a concise summary of what runs, exact commands, tests executed, and any OS-specific limitations. Do not commit personal network information, raw observation logs, or secrets.

**Success looks like this:** A new user clones the public repo on a supported Mac, installs the documented prerequisites, runs one command, and opens a browser showing **their own current network state**—without editing source code or `.env` values.

## 1. Product goal and philosophy

Create a macOS network observability and learning dashboard that answers:

- Which network interfaces exist, which are active, and which one carries the default route?
- What are the currently assigned IPv4/IPv6 addresses, subnet prefixes, and MAC addresses?
- For the selected Wi-Fi interface, what is its **currently in-use MAC address**, which may be a private Wi-Fi address?
- Which routes exist, and which belong to a selected interface?
- What are the default gateway IP and, if resolvable, MAC address?
- Which hosts are visible in the local neighbor tables? Which devices respond when the user **explicitly** requests local discovery?
- Which route and next hop would macOS select for a user-supplied destination IP?

The main experience combines an interactive network graph, an interface inspector, a real routing table, and an observed-device inventory. The visual model must be **honest about uncertainty**: a discovered host is not proof of physical topology; the default gateway is not necessarily the Wi-Fi access point; the absence of an ICMP response is not proof a host is offline.

## 2. Target environment and portability

- **Required runtime:** macOS 15+ (Sequoia and newer); try to remain compatible with macOS 14 if possible, but don't let that delay v1. Test against at least one real macOS installation.
- **Architectural goal:** Collector interfaces should permit additional OS implementations later, but implement the macOS adapter only now.
- **Prerequisites:** Python 3.11+ and Node.js active LTS with npm, plus Git. Document installation via standard official downloads or Homebrew as optional guidance. **Do not make Homebrew mandatory.**
- **Privileges:** Run as the current user; no `sudo`, kernel extensions, packet-capture permissions, network extensions, router credentials, or special hardware required for core capabilities.
- **Storage and access:** Bind backend and dev frontend to loopback (`127.0.0.1`) by default. Never expose the service to the LAN without an explicit future feature with authentication.
- **Networking:** No cloud backend, accounts, analytics, telemetry, API keys, or internet connection required **after dependencies are installed**. Dependency installation naturally requires internet access on a fresh clone.
- **No hardcoded device values:** Discover Wi-Fi interface from macOS service-to-device mappings; never assume `en0`, one router, a `/24`, or `192.168.1.1`. Use neutral, reserved example addresses only in fixtures and documentation.
- **Non-Wi-Fi states:** Support wired-only, multiple interfaces, inactive Wi-Fi, VPN (`utun*`), IPv6-only, and no default route with graceful empty states.

## 3. Suggested stack

| Layer | Technology | Why |
| --- | --- | --- |
| Web UI | React + TypeScript + Vite | Fast local iteration, maintainability |
| Interactive graph | `@xyflow/react` (React Flow) | Custom nodes/edges, pan/zoom, selection |
| Styling | Tailwind CSS or a small consistent CSS system | Clean, responsive developer-tool aesthetic |
| Icons | Lucide React | Interface, router, computer, device icons |
| Backend | Python 3.11+ + FastAPI + Pydantic | OS command orchestration, validated models, API |
| Live transport | WebSocket with automatic reconnect | Push snapshots/change notices without page reload |
| State | React hooks or a small store such as Zustand | Central normalized snapshot and selection state |
| Tests | pytest (backend); Vitest + React Testing Library (frontend) | Parsing, data-model, and UI regression coverage |
| Persistence | None required for v1 | Keep first run simple, private, and reliable |

Use current stable versions compatible with the supported toolchain and **commit dependency lockfiles** (`package-lock.json` and an appropriate pinned Python dependency setup). Avoid unnecessary third-party network-scanning dependencies. Native macOS CLI inspection is sufficient for the first iteration.

## 4. Repository structure (suggested)

```text
netowrk_explorer/
├── README.md
├── NETWORK_EXPLORER_SPEC.md       # This specification, checked into the repo
├── .gitignore
├── .python-version               # Optional; not required by launch scripts
├── backend/
│   ├── pyproject.toml
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py               # FastAPI app, WebSocket, static serving
│   │   ├── api.py                # REST routes
│   │   ├── models.py             # Pydantic models, schema/version
│   │   ├── state.py              # Polling, snapshot cache, diffing
│   │   ├── graph.py              # Evidence-driven graph projection
│   │   ├── discovery.py          # Opt-in bounded discovery
│   │   └── collectors/
│   │       ├── base.py           # Collector protocol/interface
│   │       ├── macos.py          # macOS command invocation
│   │       ├── parsers.py        # Pure text-to-model parsers
│   │       └── fixture.py        # Deterministic demo data
│   └── tests/
│       ├── fixtures/            # Sanitized macOS command output
│       └── test_*.py
├── frontend/
│   ├── package.json
│   ├── package-lock.json
│   ├── index.html
│   ├── src/
│   │   ├── App.tsx
│   │   ├── api/                  # Typed REST/WebSocket client
│   │   ├── components/          # Graph, panels, inspector, tables
│   │   ├── types/               # API-facing TypeScript types
│   │   └── ...
│   └── tests/
└── scripts/
    ├── dev.sh                   # Bootstrap and start development servers
    ├── start.sh                 # Bootstrap, build, and serve one local app
    └── doctor.sh                # Read-only prerequisite/OS checks
```

Structure may change if justified, but maintain clean boundaries between subprocess collection, parsing, snapshot state, API, and presentation.

## 5. macOS collection requirements

**Preferred implementation:** use allowlisted system commands launched with `subprocess.run([...], shell=False, timeout=...)` and strict argument construction. Never construct shell commands from arbitrary UI input. Use explicit absolute executable paths or trusted resolution and predictable locale (`LC_ALL=C` when helpful). Keep all subprocess stdout/stderr and return codes distinguishable in the diagnostics model. Do not log complete sensitive output by default.

| Feature | Potential macOS source | Rules / caveats |
| --- | --- | --- |
| Available interfaces and their state | `ifconfig -a` | Capture loopback, Ethernet, Wi-Fi, tunnels, and virtual interfaces; classify conservatively. |
| Hardware port ↔ interface mapping | `networksetup -listallhardwareports` | Determine Wi-Fi device name dynamically, not `en0` by assumption. |
| Current MAC address | `ifconfig <interface>` | Use the current `ether` address where available; may be a private MAC on Wi-Fi. |
| Hardware MAC (optional) | Hardware-port data from `networksetup` | Distinguish from current MAC; `null` if unavailable. |
| IPv4/IPv6 addresses and netmasks | `ifconfig -a` | Normalize netmask to prefix; retain IPv6 zone/scope where relevant. |
| IPv4 route table | `netstat -rn -f inet` | Preserve gateway, flags, destination, interface, route family. |
| IPv6 route table | `netstat -rn -f inet6` | Support scoped, link-local, and default entries. |
| Route for a destination | `route -n get <validated IP>` | Let kernel lookup determine actual selection; support IPv6 using an appropriate family flag. |
| Default gateway | IPv4/IPv6 route table and destination lookup | Multiple/scoped default routes may exist. Show selected default route(s) and interface. |
| IPv4 neighbor cache | `arp -an` | MAC may be missing/incomplete; cache entries are not evidence of current online status. |
| IPv6 neighbor cache | `ndp -an` | Include interface/scope when exposed. |
| Wi-Fi association metadata (optional) | CoreWLAN via isolated native helper, if practical | SSID/BSSID/channel/RSSI may be privacy-restricted. Missing data must not block core functionality. |

**Important distinctions:**

1. `current_mac` means the address assigned to the interface *now*. `hardware_mac` is a separately reported permanent address, if available. Comparing them does **not** determine whether the Wi-Fi privacy mode is `Off`, `Fixed`, or `Rotating`; report `private_mac_mode: "unknown"` unless a supported, reliable API explicitly confirms it.
2. Wi-Fi access-point **BSSID** (radio identity), the Wi-Fi interface's **MAC**, and the gateway's **MAC** may be three different values. Never equate them automatically.
3. The default gateway's MAC is only known when a usable L2 neighbor association exists for its reachable next hop. If no ARP/NDP association exists, display `Unresolved` and offer a user-initiated **Resolve gateway** reachability check, rather than inventing an address.
4. A gateway can be reachable via a tunnel or other non-Ethernet interface with no meaningful visible MAC; in that case show `Not applicable` rather than an error.
5. SSID/BSSID may require macOS Location Services authorization. CoreWLAN can be an enhancement after core functionality works. Treat restricted metadata as optional, with clear UX and documentation. Do not scrape private system preference files to bypass privacy authorization.
6. A route's gateway can be an IP, a link-layer marker (for example `link#`), a local/loopback value, or another system-specific token. Preserve its meaning; do not render every route as one router device.
7. Some commands expose implementation-specific or version-dependent layouts. Put real command-output examples (sanitized) in parser fixtures and test edge cases. Preserve raw output **in memory only for explicit diagnostics**, never in the normal API if not needed.

### Polling and freshness

- On startup, read interface mapping + a full snapshot.
- Refresh interfaces, addresses, route table, and neighbor cache on an adaptive interval (initial default 5 seconds for interfaces/routes, 10 seconds for neighbors); allow a manual **Refresh now**.
- Avoid overlapping collectors, excessive subprocess creation, and blinking graph layouts on every refresh. Update changed values without destroying user selection, zoom, or manually arranged nodes.
- Mark each snapshot with capture time and each field with a known/unavailable status if appropriate. Do not call data "live" if its collection is stale or failing.
- Optional native event-driven refresh can follow later; polling is enough for v1.

## 6. Canonical data model

Pydantic on the backend should be the source of truth. Create matching TypeScript types, preferably generated from OpenAPI or validated against a shared JSON-schema contract. The example below communicates structure, **not exact field names that must never change**:

```ts
type DataStatus = "available" | "unavailable" | "permission_required" | "not_applicable" | "error";
type InterfaceKind = "wifi" | "ethernet" | "loopback" | "tunnel" | "virtual" | "other";
type EvidenceKind = "system_route" | "wifi_association" | "neighbor_cache" | "icmp_response" | "inferred";

type NetworkSnapshot = {
  schema_version: 1;
  captured_at: string;       // ISO 8601 with timezone
  host: { display_name: string }; // Local display only, not a unique global identifier
  interfaces: InterfaceInfo[];
  routes: RouteInfo[];
  gateways: GatewayInfo[];
  neighbors: NeighborInfo[];
  wifi_associations: WifiAssociation[];
  warnings: DataWarning[];
};

type InterfaceInfo = {
  id: string;                 // Dynamic OS interface, e.g. en0, never hardcode
  kind: InterfaceKind;
  display_name: string;
  admin_up: boolean;
  link_active: boolean | null;
  current_mac: string | null;
  hardware_mac: string | null;
  private_mac_mode: "off" | "fixed" | "rotating" | "unknown";
  addresses: Array<{ family: "ipv4" | "ipv6"; ip: string; prefix_length: number; scope?: string }>;
};

type RouteInfo = {
  id: string;
  family: "ipv4" | "ipv6";
  destination: string;        // Default or normalized CIDR/address
  gateway: string | null;
  interface_id: string | null;
  flags: string[];
  is_default: boolean;
  is_on_link: boolean;
};

type GatewayInfo = {
  ip: string;
  family: "ipv4" | "ipv6";
  interface_id: string | null;
  mac: string | null;
  mac_status: DataStatus;
  route_id: string | null;
};

type NeighborInfo = {
  ip: string;
  family: "ipv4" | "ipv6";
  interface_id: string | null;
  mac: string | null;
  source: "arp" | "ndp";
  state: string | null;
  observed_at: string;        // Time OUR collector saw the entry, not proof of last traffic
};

type WifiAssociation = {
  interface_id: string;
  ssid: string | null;
  bssid: string | null;
  channel: number | null;
  rssi_dbm: number | null;
  status: DataStatus;
};

type DataWarning = {
  code: string;
  message: string;
  feature: string;
};
```

Additional derived models:

- **DiscoveredDevice:** app-local stable key (prefer MAC + interface/network context when known, otherwise IP + interface/network context), IP(s), MAC (optional), hostname (optional), identification label, identification confidence, evidence sources, `first_observed_at`, `last_observed_at`, and latest *observed* ICMP result. Avoid accidentally merging devices from different Wi-Fi networks with reused IPs or randomized MACs.
- **GraphNode / GraphEdge:** typed nodes/edges derived from a snapshot and observation history. Every edge must include `evidence_kind`, `source_reference`, and explanatory UI text. **Graph layout coordinates are UI state, not network facts.**
- **RouteLookupResult:** destination, chosen source interface/address if reported, matched next hop, route details, timestamp, and error/unavailable state. This is a diagnostic kernel lookup; not traceroute and not an Internet connectivity guarantee.
- **DiscoveryJob:** ID, selected interface, validated CIDR, state (`idle/running/completed/cancelled/failed`), progress counters, started/finished timestamps, results, and error summaries.

Keep the canonical model **separate** from styling and graph visualization. Never silently convert an unavailable MAC into `00:00:00:00:00:00` or an absent gateway into a synthetic one.

## 7. Visual information architecture

Desktop layout should have three primary regions plus a routing table:

1. **Left sidebar — Interfaces.** Dynamically generated cards for Wi-Fi, Ethernet, tunnels, and others; status, IP summary, optional current MAC. Highlight the selected interface and an indication of the interface currently used for the selected default route.
2. **Center — Interactive network map.** React Flow with zoom/pan/fit-view, stable node positions, clickable nodes/edges, compact labels, and simple information grouping. Start with host, interfaces, resolved gateway(s), optional access-point node(s), and observed neighbors.
3. **Right inspector — Selected entity.** Specific fields, evidence, last observed time, errors, and actions based on whether user selected host/interface/gateway/device/route.
4. **Lower pane — Actual routing table.** Searchable/filterable IPv4+IPv6 routes with destination, gateway, flags, interface, family, and optional source. Highlight **every row using the selected interface**; distinguish the actual default route. Clicking a row should highlight corresponding graph elements.

Top toolbar: `Overview`, `Devices`, `Routing`, optional `Subnet View` (may initially be a tab with simple address grid), manual refresh, last-updated timestamp, and a clearly labeled **Discover local devices** button.

### Display priorities

For the **selected Wi-Fi interface**, prominently show:

- Current interface name and connection/link status.
- IPv4/IPv6 address(es) and prefix length; derived local IPv4 subnet(s), if any.
- **Current MAC address**, labeled "Current MAC (may be private)".
- Hardware MAC if reliably available, labeled separately.
- SSID/BSSID only when OS access permits it; otherwise show an unobtrusive permission/unavailable message.
- Routes using this interface and its gateway(s), when applicable.

For the **default gateway**, show IP, address family, interface, MAC or resolution status, and related route. The graph should not imply the gateway is the access point unless there is supporting evidence.

### Graph relationships and legend

- **Solid line — System-verified relationship**, e.g. interface used by a specific route/next hop; annotate precisely what is verified.
- **Dashed line — Observed same-link neighbor**, based on ARP/NDP; **not** a physical wire, Wi-Fi association, or necessarily a path through a router.
- **Dotted line — Inferred / unverified association**, such as a suggested device grouping or possible access-point identity.
- Add an always-accessible legend. Avoid using color alone to express meaning.
- Make gateway, access-point, and neighbor nodes distinct types. Never automatically attach all neighbors *under* the gateway as if its physical children.

**Suggested default graph composition:** Mac → interface → verified default-route next hop; local neighbor devices grouped around the relevant interface using dashed observed-neighbor edges. Optional Wi-Fi access point node may attach to the Wi-Fi interface using an association edge *only when BSSID is known*.

### Device inventory and subnet view

- List discovered/observed IPs with MAC, hostname when obtained, source (ARP/NDP/ICMP), reachability result, and last observation.
- Distinguish `Responded to ping`, `Observed in neighbor cache`, `No ICMP response`, and `Not recently observed`; do not collapse these to a single online/offline flag.
- Subnet view for one selected local IPv4 subnet: compact address occupancy visualization; don't render a giant `/16` grid by default. Show `unknown`, `observed`, `responded`, and `self` states.
- Keep UI readable on typical laptop screen sizes. Responsive layout can stack inspector and table on narrow widths.
- Add basic accessibility (keyboard focus/selection, contrast, tooltips, labeled actions).

## 8. Network discovery — opt-in and bounded

The app is for inspection of **the user's own authorized local network**, not arbitrary remote scanning. Passive collection is on by default; active discovery is **off by default**.

### Phase A: Passive device observations (required v1)

- Read IPv4 ARP and IPv6 NDP neighbor caches.
- Associate entries with the interface that supplied them, where available.
- Display device rows without claiming live connectivity.
- Compute conservative device identity: IP and MAC are facts when known; a friendly name/type is optional, with evidence and uncertainty.

### Phase B: Bounded active IPv4 discovery (required v1, behind explicit user action)

- Show eligible **directly connected private IPv4 subnets** for a chosen interface, computed from actual interface addresses + routing state.
- Require user to choose the interface/subnet and click **Start discovery**. Display target range and approximate count before starting. Do not run active discovery automatically on load or network changes.
- The backend **must validate** that the requested CIDR is a subset of a currently assigned, on-link **RFC1918 private IPv4 subnet** on the selected interface. Reject public, off-link, loopback, multicast, and arbitrary remote targets. Reject network ranges over 256 addresses; for larger connected networks, require the user to choose an explicitly bounded subsection (at most a `/24`) and validate containment. Do not use VPN or tunnel interfaces by default for discovery.
- Use single ICMP echo probes or similarly modest reachability checks, with bounded concurrency (default 8), a global rate cap (for example ≤20 probes/second), per-target timeout, one scan job at a time, and cancellation. No raw socket privilege escalation, stealth probes, port sweeps, login attempts, or service vulnerability testing.
- Refresh the neighbor cache after the scan to associate MAC addresses when available. A response may not yield a visible MAC (e.g. isolation, proxying); handle that correctly.
- Preserve `responded` / `did_not_respond` / `error` / `not_attempted` results. A nonresponse is not a claim of offline status.
- Show progress, result count, and a `Cancel scan` action. New networks should not inherit permission or silently trigger scanning.
- If ICMP tool behavior varies by macOS version, isolate it behind a probe abstraction and test argument parsing.

### Beyond v1 (do not block shipping)

- mDNS/Bonjour service-based identification; reverse DNS with explicit short timeout; conservative MAC OUI hints with locally bundled source if license permits.
- Optional integration with the **user's own router** for authenticated DHCP/client tables.
- Persistent per-network snapshots, change history, and replay.
- Traffic/packet inspection is a separate, permission-intensive project and is explicitly out of scope.

## 9. Route inspector

Provide an input for a **single destination IP** (IPv4 initially; IPv6 if the system collector supports it robustly). Validate syntactically using Python `ipaddress`; never interpolate input into a shell. Call macOS `route -n get ...` with arguments appropriate to the address family and parse the route selected by the OS.

Display:

- Destination IP and time of lookup.
- Chosen outgoing interface, gateway/next hop if present, and routing information returned by the kernel.
- The corresponding routing-table row **if it can be matched confidently**; if not, show selected-route output without fabricating an exact row match.
- Highlight the outgoing interface and next-hop graph node when they exist.

This is an **OS routing decision**, not an actual traceroute or proof that the destination is accessible. A route lookup does **not** send a packet to the destination; it should work for any valid address and is independent from the subnet-discovery safety constraints.

## 10. Backend API contract (suggested)

All paths under `/api`. Use Pydantic response/request models and document via FastAPI OpenAPI. Provide clear non-200 status codes for invalid inputs and structured errors rather than stack traces.

| Method / path | Purpose |
| --- | --- |
| `GET /api/health` | Status, platform, version, collector status (no network secrets) |
| `GET /api/snapshot` | Latest normalized snapshot and freshness timestamp |
| `POST /api/refresh` | Request immediate refresh, subject to cooldown |
| `GET /api/graph` | Derived nodes/edges with evidence, or derive on frontend from snapshot |
| `POST /api/route-lookup` | Body `{ "destination": "198.51.100.8" }`; one validated IP |
| `GET /api/discovery/eligible-subnets` | List safe local IPv4 targets and address counts |
| `POST /api/discovery/jobs` | Start validated one-subnet scan `{ "interface_id": "...", "cidr": "..." }` |
| `GET /api/discovery/jobs/{id}` | Scan status/progress/results |
| `POST /api/discovery/jobs/{id}/cancel` | Cancel a job |
| `WS /api/events` | Snapshot updates, warnings, job progress, with reconnect support |

WebSocket event messages should have `event_type`, `schema_version`, `sent_at`, and a typed payload. Send an initial snapshot on connection or instruct client to fetch `/api/snapshot`. Include a monotonic revision/sequence number so a reconnect can refetch and avoid stale updates. Prefer one source of truth in the backend for current data.

Bind to `127.0.0.1` on the selected port. Restrict CORS to the known local dev origin; production can serve the built frontend from the same origin. For state-changing endpoints, verify local-origin/host expectations and avoid accepting arbitrary browser origins; loopback alone does **not** provide full protection against cross-site requests. Do not add broad `Access-Control-Allow-Origin: *`.

## 11. Configuration and privacy

- Zero mandatory `.env` file. Prefer well-documented optional environment variables, e.g. `NETWORK_EXPLORER_PORT`, `NETWORK_EXPLORER_POLL_SECONDS`, `NETWORK_EXPLORER_MODE=fixture`.
- Use a predictable non-privileged default backend port (e.g. `8765`), with an error message or documented override if occupied. Vite development port can be `5173`.
- Default storage is in memory only. Avoid collecting serial numbers, public IP geolocation, Wi-Fi credentials, packet payloads, device fingerprints, or other data unrelated to this scope.
- No external telemetry, external vendor-MAC lookup, or cloud requests; hostnames and local addresses remain local.
- Never log raw route tables, MAC addresses, SSIDs, or complete snapshots at normal log level. Use minimal diagnostic status codes and optional explicit debug mode with clear privacy warning.
- `.gitignore` must cover `.venv/`, `node_modules/`, `.env*` (except safe `.env.example` if desired), `dist/`, build outputs, logs, caches, local DBs, and captured snapshots.
- Do not require or request administrator privileges as a blanket workaround.

## 12. Deterministic fixture/demo mode

A mock collector is **required** so coding and CI can exercise the UI without privileged macOS APIs or a specific LAN.

- `NETWORK_EXPLORER_MODE=fixture` must return deterministic, credible fake data from version-controlled sanitized fixtures.
- Use **documentation-reserved IPv4 ranges** (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`) and synthetic locally administered MACs; clearly badge the UI `DEMO DATA — NOT YOUR NETWORK`.
- Include at least: Wi-Fi interface `enX` with a synthetic current MAC, one other interface, an IPv4 default route, an IPv6 route, a gateway with known MAC, two ARP neighbors, one unresolved neighbor, and a tunnel route. Use a **placeholder** interface name such as `en7` in fixtures; do not normalize production toward it.
- Fixture discovery must simulate progress/results **without emitting network probes**. Since documentation ranges are not RFC1918, the fixture backend must provide mock-only eligible subnet metadata rather than reuse the real active-scan validator unchanged.
- If running tests on Linux CI, test the parsers and fixture mode; real macOS collectors can be integration-tested on macOS runners or documented manual QA.

## 13. One-command local developer experience

**Document this exact primary quick start** (the agent should implement it, not merely write instructions):

```bash
git clone git@github.com:fwdesai/netowrk_explorer.git
cd netowrk_explorer
./scripts/start.sh
```

The command assumes Python 3.11+, Node.js LTS/npm, and Git are installed and that SSH access to the repository is configured. README must also offer HTTPS cloning for users without GitHub SSH setup:

```bash
git clone https://github.com/fwdesai/netowrk_explorer.git
cd netowrk_explorer
./scripts/start.sh
```

**Behavior of `scripts/start.sh`:**

1. Confirm platform is macOS and show actionable prerequisites if Python/Node are missing.
2. Create and reuse a repo-local Python virtual environment **without global installs**.
3. Install pinned Python dependencies if needed; run `npm ci` using committed lockfile if frontend dependencies are not present.
4. Build frontend if missing/stale, start FastAPI serving the built UI and API on loopback; print the exact browser URL. Opening the browser automatically is optional; launch must not fail if browser launch fails.
5. On Ctrl+C, cleanly stop spawned processes; avoid leaving orphaned listeners.
6. Be safe to run repeatedly and do not overwrite user modifications or `.env` files.

Provide `./scripts/dev.sh` for two-process hot-reload (FastAPI + Vite with proxied `/api`/WebSocket) and `./scripts/doctor.sh` for read-only diagnostics. Use strict shell error handling and commands that work under the default macOS shell environment; scripts should not depend on an interactive shell profile or external process managers.

**README must explain:** what the tool can/cannot infer, screenshots/GIFs using fixtures (optional), prerequisites, quick start, development, demo mode, tests, permissions, privacy, limitations, troubleshooting, and intended macOS versions. Do not claim the app can read SSID/BSSID or hardware MAC on every Mac.

## 14. Fault tolerance and security

- Handle malformed/unexpected command output by reporting a **partial snapshot** plus warnings, not by crashing the entire API.
- Bound every subprocess with timeouts. Distinguish missing command, nonzero exit, timeout, permission denial, and parse failure.
- Use async/background tasks (or an executor) for OS collection and scan jobs so FastAPI/WebSocket stays responsive. No overlapping collections or duplicate scans.
- Cancel active discovery when the interface disappears, moves to an ineligible network, or the user cancels.
- Revalidate discovery eligibility **on the backend immediately before probing and periodically while running**, protecting against network changes and stale UI selections.
- Restrict route-lookup inputs to valid IP literals; no hostnames or user-supplied arbitrary command flags in v1.
- Sanitize device names and command text rendered in React; no raw HTML insertion.
- Network graphs need controlled node counts and layout performance. Neighbor-table size can be large; group/filter when necessary.
- If interface/gateway data changes during a refresh, use a consistently timestamped snapshot and indicate partial/retry rather than invent atomic OS state.

## 15. Tests and quality gates

**Backend tests:**

- `ifconfig` parsing: multiple interfaces, no MAC, multiple IPv4/IPv6, scoped IPv6, alternate netmask representations, tunnel interfaces, inactive interfaces.
- `networksetup` hardware-port parser: different output ordering, absent Wi-Fi, multiple port entries.
- IPv4 and IPv6 `netstat` route table parser: default routes, link-local entries, `link#` entries, flags, scoped gateways, multiple defaults, varying spacing/headers.
- ARP/NDP parsers: complete, incomplete, permanent, expired, malformed entries.
- Route lookup parser: default next hop, on-link destination, VPN/interface route, unsupported output.
- Discovery validator: accept only a current on-link RFC1918 subset with address cap; reject public, remote, too-large, tunnel (by default), no-longer-current, malformed, and multi-scan requests.
- Diffing: network changes and stale state transitions; do not count mere timestamp updates as changes.
- API contract: `/health`, `/snapshot`, route lookup validation, scan start/status/cancel, structured errors, WebSocket event structure.

**Frontend tests:**

- Renders fixture host/interface/gateway/neighbor data and shows demo badge.
- Selecting a Wi-Fi interface highlights matching routing-table rows.
- Selecting a route/device updates inspector and graph focus without losing zoom/selection on refresh.
- Unresolved gateway MAC renders explicit `Unresolved` rather than a fake value.
- Permission-restricted SSID/BSSID renders an explanatory unavailable state.
- Scan button is opt-in; results/progress/cancel/error states display accurately.
- Route inspector distinguishes kernel lookup from actual reachability.

**Quality checks:** Python tests/linter, TypeScript type-check, frontend tests, and production build run cleanly. Provide runnable scripts or documented commands such as `python -m pytest`, `npm run test`, `npm run build`.

## 16. V1 acceptance criteria (definition of done)

These are deliverables, not stretch goals:

- [ ] `./scripts/start.sh` starts the app on a fresh supported Mac with the documented prerequisites, without editing code or using `sudo`.
- [ ] Backend binds to loopback only; the UI loads and displays the status of the real collector (not demo data by default).
- [ ] Interface list is **discovered dynamically**; does not assume the Wi-Fi interface is `en0`.
- [ ] Selecting a Wi-Fi interface shows its current MAC, IPv4/IPv6 configuration and, if known, hardware MAC and Wi-Fi association metadata. Missing information is clearly marked.
- [ ] Full IPv4/IPv6 routing tables are displayed, with rows highlighted for the selected interface and default route distinguished.
- [ ] Default gateway IP(s), interface(s), and MAC(s) when resolved are displayed accurately.
- [ ] Interactive graph shows the host, interfaces, verified gateway relationships, and observed neighbor entries, with an evidence legend and no misleading physical-topology claims.
- [ ] Read-only route inspector queries macOS for a user-entered IP and shows selected interface/next hop or a meaningful error.
- [ ] Passive ARP/NDP observations appear in a searchable device inventory and graph.
- [ ] User can explicitly start and cancel an **appropriately bounded local RFC1918 IPv4 ping discovery**; results are labeled accurately, and the backend rejects out-of-scope requests.
- [ ] App refreshes automatically and manually without destroying graph layout or selection; updates show when collection was last successful.
- [ ] `NETWORK_EXPLORER_MODE=fixture` runs without probing any real network and clearly labels mock data.
- [ ] Backend parser/API tests and frontend smoke/UI tests pass; test fixture data contains no personal network information.
- [ ] `README.md` includes SSH and HTTPS clone instructions, platform prerequisites, setup, tests, permissions, troubleshooting, and privacy behavior.

## 17. Implementation order

1. Scaffold repository, setup scripts, README skeleton, health endpoint, fixture backend, and a basic UI; prove `start.sh` works first.
2. Define canonical models and typed API contract; create parser fixtures and pure parser unit tests.
3. Implement macOS interface discovery, IP addresses, current/hardware MAC reporting, route table, default gateway, ARP/NDP; handle partial failures.
4. Implement snapshot service + live events, data freshness, manual refresh, and stable graph updates.
5. Build core interactive graph, interface inspector, table highlighting, gateway detail and neighbor inventory.
6. Implement safe route inspector.
7. Implement opt-in bounded subnet discovery with progress, cancellation, strict server-side validation, and tests.
8. Polish empty states, help text, optional Wi-Fi association metadata, docs, CI, and manual QA on macOS.

If time runs short, **finish and test steps 1–5 before expanding optional Wi-Fi metadata or future features**. Do not imply unfinished requirements are implemented. The goal is a usable application, not a screenshot-only prototype.

## 18. Out of scope for this implementation

No persistent timeline/database, packet capture, automatic remote scans, credentialed router login, port scanning, vulnerability identification, traceroute visualizations, external OUI API lookups, Internet geolocation, network configuration changes, or production deployment on a public host. These can be separate follow-on proposals once the first version is stable.

## 19. References for platform behavior

These are implementation guidance, not dependencies on network connectivity at runtime:

- Apple — private Wi-Fi addresses on macOS: https://support.apple.com/en-us/102509
- Apple Developer — CoreWLAN: https://developer.apple.com/documentation/CoreWLAN
- Apple Developer — local network privacy: https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy
- React Flow — getting started: https://reactflow.dev/learn

Always verify API behavior and command formats on the supported macOS versions. Prefer observed OS data over assumptions.

---

**Handoff instruction:** Implement v1 in `git@github.com:fwdesai/netowrk_explorer.git` from this spec. Build something a new Mac user can clone and run immediately after installing documented prerequisites. Keep all live network values discovered at runtime, mark uncertain information honestly, and make active discovery deliberate and local-only.
