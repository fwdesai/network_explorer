import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { LAYOUT } from "../src/lib/layout";
import { useStore } from "../src/store";
import type { DiscoveryJob, RouteLookupResult } from "../src/types";
import { FakeWebSocket, installFetch, loadFixture, renderApp, stateEvent } from "./helpers";
import type { StateBundle } from "../src/types";

function installFetchState(bundle: StateBundle) {
  installFetch({ "GET /api/state": () => ({ body: bundle }) });
}

function routeRows(interfaceId: string) {
  const table = screen.getByRole("table");
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .filter((row) => row.querySelectorAll("td")[4]?.textContent === interfaceId);
}

function makeJob(overrides: Partial<DiscoveryJob> = {}): DiscoveryJob {
  return {
    id: "job123",
    interface_id: "en7",
    cidr: "192.0.2.0/24",
    state: "running",
    is_simulated: true,
    created_at: "2026-01-01T12:00:00Z",
    started_at: "2026-01-01T12:00:00Z",
    finished_at: null,
    total: 253,
    completed: 0,
    responded: 0,
    did_not_respond: 0,
    errors: 0,
    not_attempted: 253,
    cancel_reason: null,
    error_summary: [],
    limits: { concurrency: 8, rate_per_second: 20, timeout_ms: 1000, max_addresses: 256 },
    results_included: false,
    results: [],
    ...overrides,
  };
}

const ELIGIBLE = {
  subnets: [
    {
      interface_id: "en7",
      interface_display_name: "Wi-Fi",
      network: "192.0.2.0/24",
      address_count: 256,
      self_ip: "192.0.2.10",
      within_limit: true,
      targets: [
        {
          cidr: "192.0.2.0/24",
          address_count: 256,
          probe_count: 253,
          contains_self: true,
          contains_gateway: true,
          label: "192.0.2.0/24 (contains this Mac and the default gateway)",
        },
      ],
    },
  ],
  ineligible: [{ interface_id: "utun3", reason: "VPN/tunnel interfaces are excluded by default." }],
  max_addresses: 256,
  is_demo: true,
};

describe("Network Explorer UI", () => {
  it("renders fixture host, interfaces, gateway and neighbors with a demo badge", async () => {
    await renderApp();
    expect(screen.getByText("DEMO DATA — NOT YOUR NETWORK")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Tunnel utun3/ })).toBeInTheDocument();
    const map = screen.getByLabelText("Network map");
    expect(within(map).getByText("Demo Mac")).toBeInTheDocument();
    expect(within(map).getByText("192.0.2.1")).toBeInTheDocument();
    expect(within(map).getByText("192.0.2.20 +1")).toBeInTheDocument();
    expect(within(map).queryByText("192.0.2.33")).not.toBeInTheDocument(); // incomplete ARP entry is not a device
    expect(screen.getByRole("region", { name: "Map legend" })).toHaveTextContent("seen on the same link (ARP/NDP)");
  });

  it("spaces map nodes by their measured size, so a tall box pushes its neighbors away", async () => {
    // jsdom has no layout engine: make the measured copy of the IPv4 gateway 300px tall.
    const tall = "gw:gw-ipv4-192-0-2-1-en7";
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetHeight")!;
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
      configurable: true,
      get(this: HTMLElement) {
        return this.dataset.measureId === tall ? 300 : original.get!.call(this);
      },
    });
    try {
      await renderApp();
      const position = (id: string) => {
        const node = document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`);
        const match = /translate\(([-\d.]+)px(?:, ?([-\d.]+)px)?\)/.exec(node?.style.transform ?? ""); // jsdom drops a 0 y
        return match ? { x: Number(match[1]), y: Number(match[2] ?? 0) } : null;
      };
      await waitFor(() => expect(position(tall)).not.toBeNull());
      const gateway = position(tall)!;
      for (const id of ["dev:en7|192.0.2.0/24|mac:02:00:5e:10:00:20", "dev:en7|192.0.2.0/24|mac:02:00:5e:10:00:21"]) {
        expect(position(id)!.y).toBe(gateway.y + 300 + LAYOUT.gridGap);
      }
      expect(document.querySelector(".map-measure")).toHaveAttribute("aria-hidden", "true");
    } finally {
      Object.defineProperty(HTMLElement.prototype, "offsetHeight", original);
    }
  });

  it("highlights every routing-table row that uses the selected interface", async () => {
    await renderApp();
    fireEvent.click(screen.getByRole("button", { name: /Tunnel utun3/ }));
    expect(routeRows("utun3").length).toBeGreaterThan(0);
    routeRows("utun3").forEach((row) => expect(row).toHaveAttribute("data-highlighted", "true"));
    routeRows("en7").forEach((row) => expect(row).toHaveAttribute("data-highlighted", "false"));

    fireEvent.click(screen.getByRole("button", { name: /Wi-Fi en7/ }));
    routeRows("en7").forEach((row) => expect(row).toHaveAttribute("data-highlighted", "true"));
    routeRows("utun3").forEach((row) => expect(row).toHaveAttribute("data-highlighted", "false"));
    const defaultRow = routeRows("en7").find((row) => row.textContent?.includes("Default (kernel-selected)"));
    expect(defaultRow).toBeDefined();
  });

  it("keeps the selected route, inspector and layout when a new snapshot arrives", async () => {
    await renderApp();
    const row = screen.getAllByRole("row").find((r) => r.textContent?.includes("203.0.113.0/24"));
    expect(row).toBeDefined();
    fireEvent.click(row!);
    const inspector = screen.getByRole("complementary", { name: "Inspector" });
    expect(within(inspector).getByRole("heading", { name: "203.0.113" })).toBeInTheDocument();
    const layoutBefore = { ...useStore.getState().layoutSlots };

    const next = loadFixture();
    next.revision += 1;
    await act(async () => FakeWebSocket.latest().emit(stateEvent(next)));

    expect(useStore.getState().revision).toBe(next.revision);
    expect(within(inspector).getByRole("heading", { name: "203.0.113" })).toBeInTheDocument();
    expect(useStore.getState().layoutSlots).toEqual(layoutBefore);
    expect(row).toHaveAttribute("aria-selected", "true");
  });

  it("shows an unresolved gateway MAC explicitly and offers a reachability check", async () => {
    const bundle = loadFixture();
    const gateway = bundle.snapshot.gateways.find((g) => g.ip === "192.0.2.1")!;
    gateway.mac = null;
    gateway.mac_status = "unavailable";
    gateway.mac_source = null;
    const { calls } = await renderApp(bundle, {
      "POST /api/gateways/resolve": () => ({
        body: { gateway_id: gateway.id, icmp_result: "did_not_respond", rtt_ms: null, gateway, message: "No ICMP reply and no neighbor-cache association yet." },
      }),
    });
    act(() => useStore.getState().select({ kind: "gateway", id: gateway.id }));
    const inspector = screen.getByRole("complementary", { name: "Inspector" });
    expect(within(inspector).getByText("Unresolved")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("00:00:00:00:00:00");
    fireEvent.click(within(inspector).getByRole("button", { name: /Resolve gateway/ }));
    expect(await within(inspector).findByText(/No ICMP reply and no neighbor-cache association yet/)).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST" && c.path === "/api/gateways/resolve")).toBe(true);
  });

  it("explains permission-restricted Wi-Fi metadata instead of hiding it", async () => {
    await renderApp();
    const inspector = screen.getByRole("complementary", { name: "Inspector" });
    const bssidField = within(inspector).getByText("Access point (BSSID)").closest(".field") as HTMLElement;
    expect(within(bssidField).getByText("Permission required")).toBeInTheDocument();
    expect(inspector).toHaveTextContent("Location Services");
    expect(within(inspector).getByText("DemoNet")).toBeInTheDocument();
    expect(within(inspector).getByText("Current MAC (may be private)")).toBeInTheDocument();
  });

  it("only scans after explicit user action and reports progress, cancel and errors", async () => {
    let startStatus = 202;
    const { calls } = await renderApp(loadFixture(), {
      "GET /api/discovery/eligible-subnets": () => ({ body: ELIGIBLE }),
      "POST /api/discovery/jobs": () =>
        startStatus === 202
          ? { status: 202, body: makeJob() }
          : { status: 400, body: { error: { code: "not_private", message: "Only private RFC 1918 IPv4 ranges can be scanned.", field: "cidr" } } },
      "GET /api/discovery/jobs/job123": () => ({ body: makeJob({ completed: 40, did_not_respond: 38, responded: 2, not_attempted: 213 }) }),
      "POST /api/discovery/jobs/job123/cancel": () => ({
        body: makeJob({ state: "cancelled", completed: 120, responded: 3, did_not_respond: 117, not_attempted: 133, cancel_reason: "Cancelled by user.", results_included: true }),
      }),
    });
    expect(calls.some((c) => c.path.startsWith("/api/discovery/jobs"))).toBe(false);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("button", { name: /Discover local devices/ })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Discover local devices" });
    expect(await within(dialog).findByText(/253 addresses to probe/)).toBeInTheDocument();
    expect(within(dialog).getByText("Simulated — no packets are sent")).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    fireEvent.click(within(dialog).getByRole("button", { name: /Start discovery/ }));
    expect(await within(dialog).findByText(/0 of 253 probed/)).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST" && c.path === "/api/discovery/jobs")?.body).toEqual({
      interface_id: "en7",
      cidr: "192.0.2.0/24",
    });

    await act(async () =>
      FakeWebSocket.latest().emit({
        event_type: "discovery",
        schema_version: 1,
        sent_at: "2026-01-01T12:00:03Z",
        revision: 2,
        payload: makeJob({ completed: 100, responded: 4, did_not_respond: 96, not_attempted: 153 }),
      }),
    );
    expect(within(dialog).getByText(/100 of 253 probed/)).toBeInTheDocument();
    expect(within(dialog).getByRole("progressbar")).toHaveAttribute("aria-valuenow", "100");

    fireEvent.click(within(dialog).getByRole("button", { name: /Cancel scan/ }));
    expect(await within(dialog).findByText("Cancelled")).toBeInTheDocument();
    expect(within(dialog).getByText("Cancelled by user.")).toBeInTheDocument();
    expect(within(dialog).getByText(/not a claim that a host is offline/)).toBeInTheDocument();

    startStatus = 400;
    fireEvent.click(within(dialog).getByRole("button", { name: /Start discovery/ }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Only private RFC 1918 IPv4 ranges can be scanned.");
  });

  it("presents route lookups as kernel decisions, not reachability tests", async () => {
    const bundle = loadFixture();
    const selected = bundle.snapshot.routes.find((r) => r.is_selected_default && r.family === "ipv4")!;
    const result: RouteLookupResult = {
      destination: "198.51.100.8",
      family: "ipv4",
      looked_up_at: "2026-01-01T12:00:00Z",
      status: "ok",
      interface_id: "en7",
      gateway: "192.0.2.1",
      gateway_kind: "ip",
      gateway_scope: null,
      route_destination: "default",
      route_mask: "default",
      route_cidr: "0.0.0.0/0",
      flags: ["UP", "GATEWAY", "DONE"],
      source_address: "192.0.2.10",
      source_address_status: "available",
      mtu: 1500,
      matched_route_id: selected.id,
      match_confidence: "exact",
      match_explanation: "Matched the kernel-selected default route.",
      message: null,
      note: "This is the route macOS selects for this destination (a kernel routing-table lookup). No packet was sent, and it does not show whether the destination is reachable.",
    };
    const { calls } = await renderApp(bundle, { "POST /api/route-lookup": () => ({ body: result }) });
    fireEvent.click(screen.getByRole("button", { name: "Routing" }));
    fireEvent.change(screen.getByLabelText("Destination IP address"), { target: { value: "198.51.100.8" } });
    fireEvent.click(screen.getByRole("button", { name: /Look up route/ }));
    const panel = screen.getByRole("region", { name: "Route inspector" });
    expect(await within(panel).findByText("198.51.100.8 → en7 via 192.0.2.1")).toBeInTheDocument();
    expect(panel).toHaveTextContent("No packet was sent");
    expect(panel).toHaveTextContent("not a reachability test");
    expect(calls.find((c) => c.path === "/api/route-lookup")?.body).toEqual({ destination: "198.51.100.8" });
    await waitFor(() => {
      const row = document.querySelector(`tr[data-route-id="${selected.id}"]`);
      expect(row).toHaveClass("row-related");
    });
  });

  it("shows invalid route lookup errors from the backend", async () => {
    await renderApp(loadFixture(), {
      "POST /api/route-lookup": () => ({
        status: 422,
        body: { error: { code: "invalid_destination", message: "Enter a single IPv4 or IPv6 address.", field: "destination" } },
      }),
    });
    fireEvent.click(screen.getByRole("button", { name: "Routing" }));
    fireEvent.change(screen.getByLabelText("Destination IP address"), { target: { value: "example.com" } });
    fireEvent.click(screen.getByRole("button", { name: /Look up route/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter a single IPv4 or IPv6 address.");
  });

  it("warns when the live connection drops instead of implying data is live", async () => {
    await renderApp();
    await waitFor(() => expect(useStore.getState().connection).toBe("open"));
    await act(async () => FakeWebSocket.latest().close());
    expect(await screen.findByText(/Disconnected from the local backend/)).toBeInTheDocument();
    expect(screen.getByText("Disconnected — reconnecting")).toBeInTheDocument();
  });

  it("lists devices with distinct observation states", async () => {
    await renderApp();
    fireEvent.click(screen.getByRole("button", { name: "Devices" }));
    const table = screen.getByRole("table");
    expect(within(table).getAllByText("Observed in neighbor cache").length).toBeGreaterThan(0);
    expect(within(table).queryByText("192.0.2.33")).not.toBeInTheDocument();
    const unresolved = screen.getByText(/Unresolved neighbor-cache entries \(1\)/).closest("details") as HTMLElement;
    expect(unresolved).toHaveTextContent("192.0.2.33");
    expect(unresolved).toHaveTextContent("not evidence that a device exists");
  });

  it("refetches the full state when an event reveals a missed revision", async () => {
    const newer = loadFixture();
    newer.revision += 5;
    newer.snapshot.host.display_name = "Demo Mac (updated)";
    newer.graph.nodes.find((n) => n.id === "host")!.label = "Demo Mac (updated)";
    const { calls } = await renderApp(loadFixture(), {});
    await waitFor(() => expect(useStore.getState().connection).toBe("open"));
    const before = calls.filter((c) => c.path === "/api/state").length;
    installFetchState(newer);
    await act(async () =>
      FakeWebSocket.latest().emit({
        event_type: "freshness",
        schema_version: 1,
        sent_at: "2026-01-01T12:00:09Z",
        revision: newer.revision,
        payload: { freshness: newer.freshness, collection: newer.snapshot.collection },
      }),
    );
    await waitFor(() => expect(useStore.getState().revision).toBe(newer.revision));
    expect(before).toBeGreaterThan(0);
    expect(screen.getAllByText("Demo Mac (updated)").length).toBeGreaterThan(0);
  });
});
