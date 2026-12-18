import { Network, Radar, RefreshCw } from "lucide-react";
import { useState } from "react";
import { api, errorMessage } from "../api/client";
import { useNow } from "../hooks/useLiveState";
import { relativeTime } from "../lib/format";
import { useStore } from "../store";
import type { View } from "../types";

const TABS: { id: View; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "devices", label: "Devices" },
  { id: "routing", label: "Routing" },
  { id: "subnet", label: "Subnet View" },
];

export function Toolbar() {
  const view = useStore((s) => s.view);
  const setView = useStore((s) => s.setView);
  const isDemo = useStore((s) => s.bundle?.snapshot.is_demo ?? false);
  const openDiscovery = useStore((s) => s.setDiscoveryDialogOpen);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshMessage, setRefreshMessage] = useState<string | null>(null);

  const refresh = async () => {
    setRefreshing(true);
    setRefreshMessage(null);
    try {
      await api.refresh();
    } catch (error) {
      setRefreshMessage(errorMessage(error));
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <header className="toolbar">
      <div className="brand">
        <Network aria-hidden size={20} />
        <h1>Network Explorer</h1>
        {isDemo ? (
          <span className="demo-badge" role="note">
            DEMO DATA — NOT YOUR NETWORK
          </span>
        ) : null}
      </div>
      <nav className="tabs" aria-label="Views">
        {TABS.map((tab) => (
          <button
            key={tab.id}
            type="button"
            className={view === tab.id ? "tab active" : "tab"}
            aria-current={view === tab.id ? "page" : undefined}
            onClick={() => setView(tab.id)}
          >
            {tab.label}
          </button>
        ))}
      </nav>
      <div className="toolbar-actions">
        <FreshnessIndicator />
        <button type="button" className="button" onClick={refresh} disabled={refreshing} title="Collect interfaces, routes and neighbors now">
          <RefreshCw aria-hidden size={15} className={refreshing ? "spin" : undefined} />
          {refreshing ? "Refreshing…" : "Refresh now"}
        </button>
        <button type="button" className="button primary" onClick={() => openDiscovery(true)}>
          <Radar aria-hidden size={15} />
          Discover local devices
        </button>
        {refreshMessage ? (
          <span className="toolbar-message" role="status">
            {refreshMessage}
          </span>
        ) : null}
      </div>
    </header>
  );
}

export function FreshnessIndicator() {
  const now = useNow();
  const connection = useStore((s) => s.connection);
  const freshness = useStore((s) => s.freshness);
  const collection = useStore((s) => s.collection);
  const lastSuccess = freshness?.last_success_at ?? null;
  const interval = collection.find((c) => c.feature === "routes_ipv4")?.interval_seconds ?? 5;
  const ageSeconds = lastSuccess ? (now - new Date(lastSuccess).getTime()) / 1000 : Infinity;

  let state: "live" | "stale" | "failing" | "offline" | "starting" = "starting";
  let label = "Connecting…";
  if (connection !== "open" && freshness) {
    state = "offline";
    label = "Disconnected — reconnecting";
  } else if (freshness?.state === "failing") {
    state = "failing";
    label = "Collection failing";
  } else if (freshness?.state === "stale" || (freshness?.state === "live" && ageSeconds > interval * 3 + 5)) {
    state = "stale";
    label = "Stale";
  } else if (freshness?.state === "live") {
    state = "live";
    label = "Live";
  } else if (freshness?.state === "starting") {
    label = "Starting…";
  }
  const updated = lastSuccess ? `updated ${relativeTime(lastSuccess, now)}` : "no successful update yet";
  return (
    <span className={`freshness freshness-${state}`} role="status" aria-live="polite" title={freshness?.message ?? undefined}>
      <span className="dot" aria-hidden />
      <strong>{label}</strong>
      <span className="muted">· {updated}</span>
    </span>
  );
}
