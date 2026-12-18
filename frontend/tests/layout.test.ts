import { describe, expect, it } from "vitest";
import { assignSlots, DEFAULT_SIZE, LAYOUT, placeNodes, type Size, type Slot } from "../src/lib/layout";
import type { XY } from "../src/store";
import type { GraphNode } from "../src/types";
import { loadFixture } from "./helpers";

function visible(nodes: GraphNode[]) {
  return nodes.filter((n) => n.default_visible);
}

function device(i: number, interfaceId = "en7"): GraphNode {
  const base = loadFixture().graph.nodes.find((n) => n.type === "device")!;
  const ip = `192.0.2.${100 + i}`;
  return { ...base, id: `dev:${interfaceId}|192.0.2.0/24|ip:${ip}`, entity_id: `${interfaceId}|192.0.2.0/24|ip:${ip}`, interface_id: interfaceId, label: ip };
}

function layout(nodes: GraphNode[], sizes: Record<string, Size> = {}, cache: Record<string, Slot> = {}) {
  const slots = assignSlots(nodes, cache);
  return { slots, positions: placeNodes(nodes, slots, sizes) };
}

/** Pairs of boxes that overlap or are less than `gap` pixels apart on both axes. */
function crowded(nodes: GraphNode[], positions: Record<string, XY>, sizes: Record<string, Size>, gap: number): string[] {
  const boxes = nodes.map((n) => ({ id: n.id, ...positions[n.id], ...(sizes[n.id] ?? DEFAULT_SIZE) }));
  const pairs: string[] = [];
  for (let i = 0; i < boxes.length; i++) {
    for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i];
      const b = boxes[j];
      const apart =
        a.x + a.width + gap <= b.x || b.x + b.width + gap <= a.x || a.y + a.height + gap <= b.y || b.y + b.height + gap <= a.y;
      if (!apart) pairs.push(`${a.id} / ${b.id}`);
    }
  }
  return pairs;
}

const gridIndex = (slots: Record<string, Slot>, index: number, band = "if:en7") =>
  Object.keys(slots).find((id) => {
    const slot = slots[id];
    return slot.lane === "grid" && slot.band === band && slot.index === index;
  })!;

describe("graph layout", () => {
  it("is deterministic and keeps slots and positions when new devices appear", () => {
    const nodes = visible(loadFixture().graph.nodes);
    const first = layout(nodes);
    expect(layout(nodes).positions).toEqual(first.positions);
    expect(crowded(nodes, first.positions, {}, LAYOUT.rowGap)).toEqual([]);

    const newcomer = device(1);
    const second = layout([...nodes, newcomer], {}, first.slots);
    for (const node of nodes) {
      expect(second.slots[node.id]).toEqual(first.slots[node.id]);
      expect(second.positions[node.id]).toEqual(first.positions[node.id]);
    }
    expect(second.slots[newcomer.id]).toEqual({ lane: "grid", band: "if:en7", index: 2 });
  });

  it("returns the cached slots unchanged when nothing changed", () => {
    const nodes = visible(loadFixture().graph.nodes);
    const slots = assignSlots(nodes, {});
    expect(assignSlots(nodes, slots)).toBe(slots);
  });

  it("places neighbors under their own interface, never under the gateway", () => {
    const nodes = visible(loadFixture().graph.nodes);
    const { positions } = layout(nodes);
    const iface = positions["if:en7"];
    for (const node of nodes.filter((n) => n.type === "device" && n.interface_id === "en7")) {
      expect(positions[node.id].y).toBeGreaterThan(iface.y);
    }
  });

  it("never lets boxes overlap, whatever their size", () => {
    const fixture = visible(loadFixture().graph.nodes);
    const extra = Array.from({ length: 41 }, (_, i) => device(i));
    const ap: GraphNode = { ...fixture.find((n) => n.type === "gateway")!, id: "ap:en7", type: "access_point", label: "DemoNet" };
    const group: GraphNode = { ...extra[0], id: "group:en7", type: "device_group", label: "+12 more" };
    const nodes = [...fixture, ap, ...extra, group];
    // Long IPv6 labels and wrapped badges make boxes taller (and a few wider) than the defaults.
    const sizes: Record<string, Size> = {};
    nodes.forEach((n, i) => {
      sizes[n.id] = { width: 190 + ((i * 13) % 70), height: 50 + ((i * 37) % 120) };
    });
    sizes["if:en7"] = { width: 196, height: 150 };
    sizes["gw:gw-ipv4-192-0-2-1-en7"] = { width: 196, height: 230 };
    const { slots, positions } = layout(nodes, sizes);
    expect(new Set(Object.values(slots).map((s) => JSON.stringify(s))).size).toBe(Object.keys(slots).length);
    expect(crowded(nodes, positions, sizes, LAYOUT.rowGap)).toEqual([]);
    // The device grid starts below the tallest box of the header row.
    const gridTop = Math.min(...extra.map((n) => positions[n.id].y));
    expect(gridTop).toBe(positions["if:en7"].y + 230 + LAYOUT.gridGap);
  });

  it("moves the boxes below a taller box, and the next band, down", () => {
    const nodes = [...visible(loadFixture().graph.nodes), ...Array.from({ length: 6 }, (_, i) => device(i))];
    const before = layout(nodes);
    const slots = before.slots;
    expect(slots["if:en7"]).toEqual({ lane: "band", order: 0, rows: 2 });
    const tall = gridIndex(slots, 0);
    const sizes = { [tall]: { width: 190, height: DEFAULT_SIZE.height + 120 } };
    const after = layout(nodes, sizes, slots);
    expect(after.slots).toBe(slots);
    expect(crowded(nodes, after.positions, sizes, LAYOUT.rowGap)).toEqual([]);
    for (const index of [0, 2, 4]) {
      expect(after.positions[gridIndex(slots, index)]).toEqual(before.positions[gridIndex(slots, index)]); // first row
    }
    for (const id of [gridIndex(slots, 1), gridIndex(slots, 3), "if:utun3", "gw:gw-ipv4-198-51-100-1-utun3"]) {
      expect(after.positions[id]).toEqual({ x: before.positions[id].x, y: before.positions[id].y + 120 });
    }
  });

  it("keeps the band of a hidden interface and frees the cells of nodes that left", () => {
    const nodes = visible(loadFixture().graph.nodes);
    const first = layout(nodes);
    const withoutTunnel = nodes.filter((n) => n.interface_id !== "utun3");
    const hidden = assignSlots(withoutTunnel, first.slots);
    expect(hidden["if:utun3"]).toEqual(first.slots["if:utun3"]);
    expect(hidden["gw:gw-ipv4-198-51-100-1-utun3"]).toBeUndefined();
    expect(assignSlots(nodes, hidden)).toEqual(first.slots);

    const leaving = gridIndex(first.slots, 0);
    const newcomer = device(7);
    const next = assignSlots([...nodes.filter((n) => n.id !== leaving), newcomer], first.slots);
    expect(next[leaving]).toBeUndefined();
    expect(next[newcomer.id]).toEqual(first.slots[leaving]);
  });

  it("moves a node whose cached cell is taken instead of stacking two nodes", () => {
    const nodes = visible(loadFixture().graph.nodes);
    const first = layout(nodes);
    const [a, b] = [gridIndex(first.slots, 0), gridIndex(first.slots, 1)];
    const { slots, positions } = layout(nodes, {}, { ...first.slots, [b]: first.slots[a] });
    expect(slots[a]).toEqual(first.slots[a]);
    expect(slots[b]).toEqual(first.slots[b]);
    expect(crowded(nodes, positions, {}, LAYOUT.rowGap)).toEqual([]);
  });
});
