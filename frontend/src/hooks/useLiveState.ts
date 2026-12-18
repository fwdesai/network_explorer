import { useEffect, useState } from "react";
import { api } from "../api/client";
import { connectEvents } from "../api/events";
import { useStore } from "../store";

/** Loads the initial state, then follows the backend's WebSocket event stream. */
export function useLiveState(): void {
  useEffect(() => {
    let cancelled = false;
    let retry: ReturnType<typeof setTimeout> | null = null;

    const load = async (attempt: number) => {
      try {
        const bundle = await api.state();
        if (!cancelled) useStore.getState().applyState(bundle);
      } catch {
        if (!cancelled) retry = setTimeout(() => void load(attempt + 1), Math.min(5000, 500 * 2 ** attempt));
      }
    };
    void load(0);

    // A revision newer than ours on a non-state event means a state event was missed (for
    // example dropped for a slow connection): refetch instead of showing old data as live.
    let resyncing = false;
    const resync = () => {
      if (resyncing) return;
      resyncing = true;
      api
        .state()
        .then((bundle) => {
          if (!cancelled) useStore.getState().applyState(bundle);
        })
        .catch(() => undefined)
        .finally(() => {
          resyncing = false;
        });
    };

    const disconnect = connectEvents({
      onStatus: (status) => useStore.getState().setConnection(status),
      onEvent: (event) => {
        const store = useStore.getState();
        if (event.event_type === "state") {
          store.applyState(event.payload);
          return;
        }
        if (store.bundle && event.revision > store.revision) resync();
        if (event.event_type === "freshness")
          store.applyFreshness(event.revision, event.payload.freshness, event.payload.collection);
        else if (event.event_type === "discovery") store.applyDiscovery(event.payload);
      },
    });
    return () => {
      cancelled = true;
      if (retry) clearTimeout(retry);
      disconnect();
    };
  }, []);
}

/** Re-renders periodically so relative times ("12s ago") stay current. */
export function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}
