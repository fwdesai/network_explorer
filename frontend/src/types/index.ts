export type * from "./api.gen";

import type { DiscoveryJob, FeatureStatus, Freshness, StateBundle } from "./api.gen";

/** WebSocket envelope (see backend EventEnvelope). */
export type LiveEvent =
  | { event_type: "state"; schema_version: 1; sent_at: string; revision: number; payload: StateBundle }
  | {
      event_type: "freshness";
      schema_version: 1;
      sent_at: string;
      revision: number;
      payload: { freshness: Freshness; collection: FeatureStatus[] };
    }
  | { event_type: "discovery"; schema_version: 1; sent_at: string; revision: number; payload: DiscoveryJob };

export type Selection =
  | { kind: "host" }
  | { kind: "interface"; id: string }
  | { kind: "gateway"; id: string }
  | { kind: "device"; key: string }
  | { kind: "route"; id: string }
  | { kind: "edge"; id: string }
  | { kind: "access_point"; interfaceId: string }
  | { kind: "group"; interfaceId: string };

export type View = "overview" | "devices" | "routing" | "subnet";

export type ConnectionState = "connecting" | "open" | "closed";
