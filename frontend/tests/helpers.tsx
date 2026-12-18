import { render, screen } from "@testing-library/react";
import { vi } from "vitest";
import { App } from "../src/App";
import { useStore } from "../src/store";
import type { LiveEvent, StateBundle } from "../src/types";
import fixture from "./fixtures/state.json";

const initialStore = useStore.getState();

export function loadFixture(): StateBundle {
  return structuredClone(fixture) as unknown as StateBundle;
}

export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  url: string;
  readyState = 0;
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
    queueMicrotask(() => {
      this.readyState = 1;
      this.onopen?.(new Event("open"));
    });
  }

  send() {}

  close() {
    this.readyState = 3;
    this.onclose?.(new CloseEvent("close"));
  }

  emit(event: LiveEvent) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(event) }));
  }

  static latest(): FakeWebSocket {
    const socket = FakeWebSocket.instances.at(-1);
    if (!socket) throw new Error("no WebSocket opened");
    return socket;
  }
}

type Handler = (body: unknown) => { status?: number; body: unknown };
export type Routes = Record<string, Handler>;

export interface FetchCall {
  method: string;
  path: string;
  body: unknown;
}

export function installFetch(routes: Routes): FetchCall[] {
  const calls: FetchCall[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, path, body });
      const handler = routes[`${method} ${path}`];
      if (!handler) {
        return new Response(JSON.stringify({ error: { code: "not_found", message: `No mock for ${method} ${path}`, field: null } }), {
          status: 404,
        });
      }
      const result = handler(body);
      return new Response(JSON.stringify(result.body), {
        status: result.status ?? 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  return calls;
}

export function stateEvent(bundle: StateBundle): LiveEvent {
  return { event_type: "state", schema_version: 1, sent_at: "2026-01-01T12:00:05Z", revision: bundle.revision, payload: bundle };
}

export async function renderApp(bundle: StateBundle = loadFixture(), routes: Routes = {}) {
  useStore.setState(initialStore, true);
  FakeWebSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeWebSocket);
  const calls = installFetch({ "GET /api/state": () => ({ body: bundle }), ...routes });
  const result = render(<App />);
  await screen.findByRole("button", { name: /Wi-Fi en7/ });
  return { ...result, calls };
}
