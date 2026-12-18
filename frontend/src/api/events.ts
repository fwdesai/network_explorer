import type { LiveEvent } from "../types";

export interface EventStreamHandlers {
  onEvent: (event: LiveEvent) => void;
  onStatus: (status: "connecting" | "open" | "closed") => void;
}

/**
 * Connects to /api/events and reconnects with capped exponential backoff. The server sends a
 * full state event on every (re)connect, so no updates are lost while disconnected.
 */
export function connectEvents(handlers: EventStreamHandlers): () => void {
  let socket: WebSocket | null = null;
  let attempt = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;

  const url = () => {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${window.location.host}/api/events`;
  };

  const schedule = () => {
    if (stopped) return;
    const delay = Math.min(10_000, 1000 * 2 ** attempt);
    attempt += 1;
    timer = setTimeout(open, delay);
  };

  const open = () => {
    if (stopped) return;
    handlers.onStatus("connecting");
    try {
      socket = new WebSocket(url());
    } catch {
      handlers.onStatus("closed");
      schedule();
      return;
    }
    socket.onopen = () => {
      attempt = 0;
      handlers.onStatus("open");
    };
    socket.onmessage = (message: MessageEvent) => {
      try {
        const event = JSON.parse(String(message.data)) as LiveEvent;
        if (event && typeof event.event_type === "string") handlers.onEvent(event);
      } catch {
        // Ignore malformed messages rather than tearing down the connection.
      }
    };
    socket.onclose = () => {
      handlers.onStatus("closed");
      socket = null;
      schedule();
    };
    socket.onerror = () => socket?.close();
  };

  open();
  return () => {
    stopped = true;
    if (timer) clearTimeout(timer);
    socket?.close();
  };
}
