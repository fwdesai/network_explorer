import { create } from "zustand";
import type { Slot } from "./lib/layout";
import type {
  ConnectionState,
  DiscoveryJob,
  FeatureStatus,
  Freshness,
  RouteLookupResult,
  Selection,
  StateBundle,
  View,
} from "./types";

export interface XY {
  x: number;
  y: number;
}

export interface Viewport {
  x: number;
  y: number;
  zoom: number;
}

export interface AppState {
  connection: ConnectionState;
  bundle: StateBundle | null;
  revision: number;
  freshness: Freshness | null;
  collection: FeatureStatus[];
  lastUpdateAt: number | null;
  discovery: DiscoveryJob | null;
  selection: Selection | null;
  autoSelected: boolean;
  view: View;
  showAllInterfaces: boolean;
  /** Positions the user dragged nodes to. UI state only; never sent to the backend. */
  draggedPositions: Record<string, XY>;
  /** Layout slots are remembered so refreshes never reshuffle the map (see lib/layout.ts). */
  layoutSlots: Record<string, Slot>;
  viewport: Viewport | null;
  routeLookup: RouteLookupResult | null;
  discoveryDialogOpen: boolean;

  setConnection: (state: ConnectionState) => void;
  applyState: (bundle: StateBundle) => void;
  applyFreshness: (revision: number, freshness: Freshness, collection: FeatureStatus[]) => void;
  applyDiscovery: (job: DiscoveryJob) => void;
  select: (selection: Selection | null) => void;
  setView: (view: View) => void;
  setShowAllInterfaces: (value: boolean) => void;
  setDraggedPosition: (id: string, position: XY) => void;
  setLayoutSlots: (slots: Record<string, Slot>) => void;
  resetLayout: () => void;
  setViewport: (viewport: Viewport) => void;
  setRouteLookup: (result: RouteLookupResult | null) => void;
  setDiscoveryDialogOpen: (open: boolean) => void;
}

function defaultSelection(bundle: StateBundle): Selection | null {
  const interfaces = bundle.snapshot.interfaces;
  const preferred =
    interfaces.find((i) => i.default_route_families.includes("ipv4")) ??
    interfaces.find((i) => i.default_route_families.length > 0) ??
    interfaces.find((i) => i.kind === "wifi") ??
    interfaces.find((i) => i.is_significant && i.kind !== "loopback");
  return preferred ? { kind: "interface", id: preferred.id } : { kind: "host" };
}

const VIEWS: View[] = ["overview", "devices", "routing", "subnet"];

/** The current view is mirrored in the URL hash (#devices) so it survives reloads and can be linked. */
export function viewFromHash(hash: string): View {
  const candidate = hash.replace(/^#\/?/, "") as View;
  return VIEWS.includes(candidate) ? candidate : "overview";
}

export const useStore = create<AppState>((set, get) => ({
  connection: "connecting",
  bundle: null,
  revision: 0,
  freshness: null,
  collection: [],
  lastUpdateAt: null,
  discovery: null,
  selection: null,
  autoSelected: false,
  view: typeof window === "undefined" ? "overview" : viewFromHash(window.location.hash),
  showAllInterfaces: false,
  draggedPositions: {},
  layoutSlots: {},
  viewport: null,
  routeLookup: null,
  discoveryDialogOpen: false,

  setConnection: (connection) => set({ connection }),

  applyState: (bundle) => {
    const current = get();
    if (current.bundle && bundle.revision < current.revision) return; // stale event after a reconnect
    const discovery = pickDiscovery(current.discovery, bundle.discovery);
    const selection = current.selection ?? (current.autoSelected ? null : defaultSelection(bundle));
    set({
      bundle,
      revision: bundle.revision,
      freshness: bundle.freshness,
      collection: bundle.snapshot.collection,
      lastUpdateAt: Date.now(),
      discovery,
      selection,
      autoSelected: true,
    });
  },

  applyFreshness: (revision, freshness, collection) => {
    // Only for the revision we hold; a newer revision is handled by refetching the full state.
    if (revision !== get().revision) return;
    set({ freshness, collection, lastUpdateAt: Date.now() });
  },

  applyDiscovery: (job) => set({ discovery: pickDiscovery(get().discovery, job) }),

  select: (selection) => set({ selection }),
  setView: (view) => set({ view }),
  setShowAllInterfaces: (showAllInterfaces) => set({ showAllInterfaces }),
  setDraggedPosition: (id, position) => set({ draggedPositions: { ...get().draggedPositions, [id]: position } }),
  setLayoutSlots: (layoutSlots) => set({ layoutSlots }),
  resetLayout: () => set({ draggedPositions: {}, layoutSlots: {} }),
  setViewport: (viewport) => set({ viewport }),
  setRouteLookup: (routeLookup) => set({ routeLookup }),
  setDiscoveryDialogOpen: (discoveryDialogOpen) => set({ discoveryDialogOpen }),
}));

/** Keep results from a final job event when a later progress-only event for the same job arrives. */
function pickDiscovery(current: DiscoveryJob | null, incoming: DiscoveryJob | null): DiscoveryJob | null {
  if (!incoming) return current;
  if (!current || current.id !== incoming.id) {
    if (current && current.created_at > incoming.created_at) return current;
    return incoming;
  }
  const order = { idle: 0, running: 1, completed: 2, cancelled: 2, failed: 2 } as const;
  if (order[incoming.state] < order[current.state]) return current;
  if (!incoming.results_included && current.results_included && incoming.state === current.state) return current;
  return incoming;
}
