import type { GraphNode } from "../types";
import type { XY } from "../store";

/**
 * Deterministic, stable layout. Graph coordinates are UI state, not network facts:
 *
 * - host on the left, interfaces in a column, gateways / access points in a row to the
 *   right of their interface, observed devices in a grid below that grows to the right;
 * - every interface gets a fixed-height band, so a band never grows into its neighbor;
 * - a node keeps its position once placed (cached in the store), so refreshes and new
 *   devices never reshuffle the map; only newly seen nodes get fresh slots.
 */
export const LAYOUT = {
  hostX: 0,
  interfaceX: 300,
  upstreamX: 620,
  upstreamWidth: 250,
  devicesX: 300,
  devicesOffsetY: 150,
  columnWidth: 225,
  rowHeight: 84,
  rowsPerColumn: 5,
  bandGap: 110,
};

/** Rows reserved for an interface's device grid, decided once when the interface is first placed. */
function rowsFor(deviceCount: number): number {
  return Math.min(LAYOUT.rowsPerColumn, Math.max(1, Math.ceil(deviceCount / 4)));
}

const bandHeight = (rows: number) => LAYOUT.devicesOffsetY + rows * LAYOUT.rowHeight;

function interfaceRank(node: GraphNode): [number, number, string] {
  const hasDefault = node.badges.some((b) => b.startsWith("Default route")) ? 0 : 1;
  const wifi = node.badges.includes("Wi-Fi") ? 0 : 1;
  return [hasDefault, wifi, node.interface_id ?? node.id];
}

function compareRank(a: [number, number, string], b: [number, number, string]): number {
  return a[0] - b[0] || a[1] - b[1] || a[2].localeCompare(b[2]);
}

const key = (xy: XY) => `${Math.round(xy.x)}:${Math.round(xy.y)}`;

export function computeLayout(
  nodes: GraphNode[],
  cache: Record<string, XY>,
): { positions: Record<string, XY>; added: Record<string, XY> } {
  const positions: Record<string, XY> = {};
  const added: Record<string, XY> = {};
  const occupied = new Set<string>();
  const place = (id: string, xy: XY) => {
    positions[id] = xy;
    if (!id.startsWith("band:")) occupied.add(key(xy));
    if (!cache[id]) added[id] = xy;
  };
  for (const node of nodes) {
    if (cache[node.id]) place(node.id, cache[node.id]);
    if (node.type === "interface" && cache[`band:${node.id}`]) place(`band:${node.id}`, cache[`band:${node.id}`]);
  }

  const interfaces = nodes
    .filter((n) => n.type === "interface")
    .sort((a, b) => compareRank(interfaceRank(a), interfaceRank(b)));
  // Each interface band remembers how many device rows it reserved ("band:<node id>" entries,
  // x = rows). Bands of hidden interfaces stay reserved, so showing them again never overlaps.
  const rowsOf = (interfaceNodeId: string) => (positions[`band:${interfaceNodeId}`] ?? cache[`band:${interfaceNodeId}`])?.x;
  const nextBandTop = () => {
    let bottom: number | null = null;
    for (const [id, xy] of Object.entries({ ...cache, ...positions })) {
      if (!id.startsWith("if:")) continue;
      bottom = Math.max(bottom ?? -Infinity, xy.y + bandHeight(rowsOf(id) ?? LAYOUT.rowsPerColumn) + LAYOUT.bandGap);
    }
    return bottom ?? 0;
  };

  const placeChildren = (interfaceId: string | null, baseY: number, rows: number) => {
    for (const node of nodes) {
      if (positions[node.id] || node.type === "interface" || node.type === "host" || node.interface_id !== interfaceId) {
        continue;
      }
      let xy: XY;
      if (node.type === "gateway" || node.type === "access_point") {
        let k = 0;
        do {
          xy = { x: LAYOUT.upstreamX + k * LAYOUT.upstreamWidth, y: baseY };
          k += 1;
        } while (occupied.has(key(xy)));
      } else {
        let slot = 0;
        do {
          const column = Math.floor(slot / rows);
          const row = slot % rows;
          xy = {
            x: LAYOUT.devicesX + column * LAYOUT.columnWidth,
            y: baseY + LAYOUT.devicesOffsetY + row * LAYOUT.rowHeight,
          };
          slot += 1;
        } while (occupied.has(key(xy)));
      }
      place(node.id, xy);
    }
  };

  for (const iface of interfaces) {
    if (!positions[iface.id]) {
      const devices = nodes.filter((n) => (n.type === "device" || n.type === "device_group") && n.interface_id === iface.interface_id);
      const top = nextBandTop();
      place(`band:${iface.id}`, { x: rowsOf(iface.id) ?? rowsFor(devices.length), y: 0 });
      place(iface.id, { x: LAYOUT.interfaceX, y: top });
    }
    placeChildren(iface.interface_id, positions[iface.id].y, rowsOf(iface.id) ?? LAYOUT.rowsPerColumn);
  }

  const host = nodes.find((n) => n.type === "host");
  if (host && !positions[host.id]) {
    const first = interfaces[0] ? positions[interfaces[0].id] : undefined;
    place(host.id, { x: LAYOUT.hostX, y: first?.y ?? 0 });
  }

  // Nodes whose interface is not shown (rare) go in a grid below everything else.
  const orphanTop = nextBandTop();
  let orphanSlot = 0;
  for (const node of nodes) {
    if (positions[node.id]) continue;
    let xy: XY;
    do {
      xy = {
        x: LAYOUT.devicesX + (orphanSlot % 4) * LAYOUT.columnWidth,
        y: orphanTop + Math.floor(orphanSlot / 4) * LAYOUT.rowHeight,
      };
      orphanSlot += 1;
    } while (occupied.has(key(xy)));
    place(node.id, xy);
  }
  return { positions, added };
}
