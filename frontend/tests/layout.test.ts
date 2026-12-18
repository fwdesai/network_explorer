import { describe, expect, it } from "vitest";
import { computeLayout } from "../src/lib/layout";
import type { GraphNode } from "../src/types";
import { loadFixture } from "./helpers";

function visible(nodes: GraphNode[]) {
  return nodes.filter((n) => n.default_visible);
}

describe("graph layout", () => {
  it("is deterministic and keeps cached positions when new devices appear", () => {
    const nodes = visible(loadFixture().graph.nodes);
    const first = computeLayout(nodes, {});
    expect(computeLayout(nodes, {}).positions).toEqual(first.positions);
    const nodePositions = nodes.map((n) => first.positions[n.id]);
    const unique = new Set(nodePositions.map((p) => `${p.x}:${p.y}`));
    expect(unique.size).toBe(nodes.length); // every node placed, no two share a slot

    const newcomer: GraphNode = {
      ...nodes.find((n) => n.type === "device")!,
      id: "dev:en7|192.0.2.0/24|ip:192.0.2.200",
      entity_id: "en7|192.0.2.0/24|ip:192.0.2.200",
      label: "192.0.2.200",
    };
    const second = computeLayout([...nodes, newcomer], first.positions);
    for (const node of nodes) expect(second.positions[node.id]).toEqual(first.positions[node.id]);
    expect(Object.keys(second.added)).toEqual([newcomer.id]);
  });

  it("places neighbors under their own interface, never under the gateway", () => {
    const nodes = visible(loadFixture().graph.nodes);
    const { positions } = computeLayout(nodes, {});
    const iface = positions["if:en7"];
    for (const node of nodes.filter((n) => n.type === "device" && n.interface_id === "en7")) {
      expect(positions[node.id].y).toBeGreaterThan(iface.y);
    }
  });
});
