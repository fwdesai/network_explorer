import type { GraphNode } from "../types";
import type { XY } from "../store";

/**
 * Deterministic, stable, overlap-free layout. Graph coordinates are UI state, not network facts.
 *
 * It works in two steps:
 *
 * 1. `assignSlots` gives every node a structural slot. Interfaces get a band (a horizontal strip, ordered by when
 *    the interface was first shown); gateways and access points sit in the band's header row, to the right of the
 *    interface; observed devices fill a grid below it, column by column, with the number of rows fixed when the
 *    band is created. Slots are cached in the store, so refreshes never reorder the map and new nodes only fill
 *    free slots.
 * 2. `placeNodes` turns slots into coordinates from the nodes' measured sizes. Each grid row is as tall as its
 *    tallest box and each column as wide as its widest box; the grid starts below the header row, and each band
 *    starts below the previous one. Boxes therefore never overlap, however much text they hold.
 */
export const LAYOUT = {
  hostX: 0,
  /** Room between the host and the interface column. */
  hostGap: 104,
  /** Leftmost x of the interface column and of the device grids. */
  interfaceX: 300,
  /** Room between an interface and its first gateway (holds the edge label). */
  upstreamGap: 124,
  upstreamSpacing: 54,
  /** Room between a band's header row and its device grid (holds the interface → device edges). */
  gridGap: 64,
  columnGap: 35,
  rowGap: 16,
  bandGap: 110,
  maxRows: 5,
  orphanColumns: 4,
};

export interface Size {
  width: number;
  height: number;
}

/** Assumed for nodes that have not been measured, and for empty cells between occupied ones. */
export const DEFAULT_SIZE: Size = { width: 196, height: 80 };

export type Slot =
  /** An interface's band: `order` sorts bands top to bottom, `rows` is the device-grid height chosen at creation. */
  | { lane: "band"; order: number; rows: number }
  /** A gateway or access point in the header row of the band of interface node `band`. */
  | { lane: "upstream"; band: string; index: number }
  /** An observed device or device group in the grid of the band of interface node `band` (column-major cells). */
  | { lane: "grid"; band: string; index: number }
  /** A node whose interface is not shown, in a grid below everything else. */
  | { lane: "orphan"; index: number };

type BandSlot = Extract<Slot, { lane: "band" }>;
type CellSlot = Exclude<Slot, BandSlot>;
type Want = { lane: "upstream" | "grid"; band: string } | { lane: "orphan" };

const isGridNode = (node: GraphNode) => node.type === "device" || node.type === "device_group";

/** Rows reserved for an interface's device grid, decided once when the band is created. */
function rowsFor(deviceCount: number): number {
  return Math.min(LAYOUT.maxRows, Math.max(1, Math.ceil(deviceCount / 4)));
}

function interfaceRank(node: GraphNode): [number, number, string] {
  const hasDefault = node.badges.some((b) => b.startsWith("Default route")) ? 0 : 1;
  const wifi = node.badges.includes("Wi-Fi") ? 0 : 1;
  return [hasDefault, wifi, node.interface_id ?? node.id];
}

function compareRank(a: [number, number, string], b: [number, number, string]): number {
  return a[0] - b[0] || a[1] - b[1] || a[2].localeCompare(b[2]);
}

const cellKey = (slot: CellSlot) => (slot.lane === "orphan" ? `orphan:${slot.index}` : `${slot.lane}:${slot.band}:${slot.index}`);

const cellFor = (want: Want, index: number): CellSlot =>
  want.lane === "orphan" ? { lane: "orphan", index } : { lane: want.lane, band: want.band, index };

function fits(slot: Slot | undefined, want: Want): slot is CellSlot {
  if (!slot || slot.lane !== want.lane) return false;
  return slot.lane === "orphan" || (want.lane !== "orphan" && slot.band === want.band);
}

function sameSlot(a: Slot, b: Slot): boolean {
  if (a.lane === "band") return b.lane === "band" && a.order === b.order && a.rows === b.rows;
  if (a.lane === "orphan") return b.lane === "orphan" && a.index === b.index;
  return b.lane === a.lane && a.band === b.band && a.index === b.index;
}

export function sameSlots(a: Readonly<Record<string, Slot>>, b: Readonly<Record<string, Slot>>): boolean {
  const keys = Object.keys(a);
  if (keys.length !== Object.keys(b).length) return false;
  return keys.every((id) => b[id] !== undefined && sameSlot(a[id], b[id]));
}

export function sameSizes(a: Readonly<Record<string, Size>>, b: Readonly<Record<string, Size>>): boolean {
  const keys = Object.keys(a);
  if (keys.length !== Object.keys(b).length) return false;
  return keys.every((id) => b[id] !== undefined && a[id].width === b[id].width && a[id].height === b[id].height);
}

/**
 * Slots for `nodes`, keeping every still-valid slot from `cache`. Returns `cache` itself when nothing changed.
 *
 * Slots of nodes that are gone are dropped, so new nodes can reuse them. Bands are kept, so an interface that is
 * hidden and shown again returns to its place.
 */
export function assignSlots(nodes: GraphNode[], cache: Readonly<Record<string, Slot>>): Record<string, Slot> {
  const next: Record<string, Slot> = {};
  let nextOrder = 0;
  for (const [id, slot] of Object.entries(cache)) {
    if (slot.lane !== "band") continue;
    next[id] = slot;
    nextOrder = Math.max(nextOrder, slot.order + 1);
  }

  const interfaces = nodes
    .filter((n) => n.type === "interface")
    .sort((a, b) => compareRank(interfaceRank(a), interfaceRank(b)));
  const bandOf = new Map<string, string>();
  for (const iface of interfaces) {
    if (iface.interface_id) bandOf.set(iface.interface_id, iface.id);
    if (next[iface.id]) continue;
    const devices = nodes.filter((n) => isGridNode(n) && n.interface_id === iface.interface_id).length;
    next[iface.id] = { lane: "band", order: nextOrder++, rows: rowsFor(devices) };
  }

  const wantOf = (node: GraphNode): Want => {
    const band = node.interface_id ? bandOf.get(node.interface_id) : undefined;
    if (!band) return { lane: "orphan" };
    return { lane: node.type === "gateway" || node.type === "access_point" ? "upstream" : "grid", band };
  };
  const taken = new Set<string>();
  const unplaced: GraphNode[] = [];
  for (const node of nodes) {
    if (node.type === "host" || node.type === "interface") continue;
    const cached = cache[node.id];
    if (fits(cached, wantOf(node)) && !taken.has(cellKey(cached))) {
      next[node.id] = cached;
      taken.add(cellKey(cached));
    } else {
      unplaced.push(node); // new, moved to another lane, or its cached cell is already taken
    }
  }
  for (const node of unplaced) {
    const want = wantOf(node);
    let index = 0;
    while (taken.has(cellKey(cellFor(want, index)))) index += 1;
    const slot = cellFor(want, index);
    next[node.id] = slot;
    taken.add(cellKey(slot));
  }
  return sameSlots(next, cache) ? (cache as Record<string, Slot>) : next;
}

interface Cell {
  id: string;
  index: number;
}

/** Ids by index, with `null` for the empty cells before the last occupied one. */
function byIndex(cells: Cell[]): (string | null)[] {
  const line: (string | null)[] = [];
  for (const cell of cells) {
    while (line.length <= cell.index) line.push(null);
    line[cell.index] = cell.id;
  }
  return line;
}

/**
 * Places a grid of cells at (x0, y0) and returns its bottom edge. Rows are as tall as their tallest box and
 * columns as wide as their widest; empty rows and columns between occupied ones keep a default size, so the boxes
 * around a node that left stay where they are.
 */
function placeGrid(
  cells: Cell[],
  at: (index: number) => { column: number; row: number },
  x0: number,
  y0: number,
  size: (id: string) => Size,
  positions: Record<string, XY>,
): number {
  const widths: (number | null)[] = [];
  const heights: (number | null)[] = [];
  for (const cell of cells) {
    const { column, row } = at(cell.index);
    const box = size(cell.id);
    while (widths.length <= column) widths.push(null);
    while (heights.length <= row) heights.push(null);
    widths[column] = Math.max(widths[column] ?? 0, box.width);
    heights[row] = Math.max(heights[row] ?? 0, box.height);
  }
  const xs: number[] = [];
  let x = x0;
  for (const width of widths) {
    xs.push(x);
    x += (width ?? DEFAULT_SIZE.width) + LAYOUT.columnGap;
  }
  const ys: number[] = [];
  let y = y0;
  for (const height of heights) {
    ys.push(y);
    y += (height ?? DEFAULT_SIZE.height) + LAYOUT.rowGap;
  }
  for (const cell of cells) {
    const { column, row } = at(cell.index);
    positions[cell.id] = { x: xs[column], y: ys[row] };
  }
  return y - LAYOUT.rowGap;
}

/** Coordinates for `nodes` from their slots and measured sizes (`DEFAULT_SIZE` where a size is missing). */
export function placeNodes(
  nodes: GraphNode[],
  slots: Readonly<Record<string, Slot>>,
  sizes: Readonly<Record<string, Size>>,
): Record<string, XY> {
  const positions: Record<string, XY> = {};
  const size = (id: string) => sizes[id] ?? DEFAULT_SIZE;
  const host = nodes.find((n) => n.type === "host");
  const left = Math.max(LAYOUT.interfaceX, host ? LAYOUT.hostX + size(host.id).width + LAYOUT.hostGap : 0);

  const bands: { id: string; slot: BandSlot }[] = [];
  const upstream = new Map<string, Cell[]>();
  const grid = new Map<string, Cell[]>();
  const orphans: Cell[] = [];
  const strays: string[] = [];
  for (const node of nodes) {
    const slot = slots[node.id];
    if (node.type === "host") continue;
    if (!slot) strays.push(node.id);
    else if (slot.lane === "band") bands.push({ id: node.id, slot });
    else if (slot.lane === "orphan") orphans.push({ id: node.id, index: slot.index });
    else {
      const lanes = slot.lane === "upstream" ? upstream : grid;
      const cells = lanes.get(slot.band) ?? [];
      cells.push({ id: node.id, index: slot.index });
      lanes.set(slot.band, cells);
    }
  }
  bands.sort((a, b) => a.slot.order - b.slot.order || a.id.localeCompare(b.id));

  let y = 0;
  for (const band of bands) {
    const top = y;
    const iface = size(band.id);
    positions[band.id] = { x: left, y: top };
    let headerBottom = top + iface.height;
    let x = left + iface.width + LAYOUT.upstreamGap;
    for (const id of byIndex(upstream.get(band.id) ?? [])) {
      const box = id ? size(id) : DEFAULT_SIZE;
      if (id) {
        positions[id] = { x, y: top };
        headerBottom = Math.max(headerBottom, top + box.height);
      }
      x += box.width + LAYOUT.upstreamSpacing;
    }
    upstream.delete(band.id);
    let bottom = headerBottom;
    const cells = grid.get(band.id);
    grid.delete(band.id);
    if (cells?.length) {
      const rows = band.slot.rows;
      const columnMajor = (index: number) => ({ column: Math.floor(index / rows), row: index % rows });
      bottom = placeGrid(cells, columnMajor, left, headerBottom + LAYOUT.gridGap, size, positions);
    }
    y = bottom + LAYOUT.bandGap;
  }
  if (host) positions[host.id] = { x: LAYOUT.hostX, y: 0 }; // level with the first band

  // Nodes whose band is not shown, or that have no slot (neither should happen), go in a grid below everything.
  for (const cells of [...upstream.values(), ...grid.values()]) strays.push(...cells.map((c) => c.id));
  let spare = Math.max(-1, ...orphans.map((c) => c.index)) + 1;
  for (const id of strays) orphans.push({ id, index: spare++ });
  if (orphans.length) {
    const rowMajor = (index: number) => ({ column: index % LAYOUT.orphanColumns, row: Math.floor(index / LAYOUT.orphanColumns) });
    placeGrid(orphans, rowMajor, left, y, size, positions);
  }
  return positions;
}
