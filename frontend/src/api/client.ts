import type {
  ApiError,
  DiscoveryJob,
  EligibleSubnetsResponse,
  GatewayResolveResponse,
  RefreshResponse,
  RouteLookupResult,
  StateBundle,
} from "../types";

/** Error carrying the backend's structured { error: { code, message, field } } body. */
export class ApiRequestError extends Error {
  readonly status: number;
  readonly code: string;
  readonly field: string | null;

  constructor(status: number, code: string, message: string, field: string | null = null) {
    super(message);
    this.status = status;
    this.code = code;
    this.field = field;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: { Accept: "application/json", ...(init?.body ? { "Content-Type": "application/json" } : {}) },
    });
  } catch {
    throw new ApiRequestError(0, "network_error", "Could not reach the local Network Explorer backend.");
  }
  const text = await response.text();
  let body: unknown = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = null;
  }
  if (!response.ok) {
    const detail = (body as ApiError | null)?.error;
    throw new ApiRequestError(
      response.status,
      detail?.code ?? "http_error",
      detail?.message ?? `Request failed with status ${response.status}.`,
      detail?.field ?? null,
    );
  }
  return body as T;
}

function post<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
}

export const api = {
  state: () => request<StateBundle>("/api/state"),
  refresh: () => post<RefreshResponse>("/api/refresh"),
  routeLookup: (destination: string) => post<RouteLookupResult>("/api/route-lookup", { destination }),
  resolveGateway: (gatewayId: string) => post<GatewayResolveResponse>("/api/gateways/resolve", { gateway_id: gatewayId }),
  eligibleSubnets: () => request<EligibleSubnetsResponse>("/api/discovery/eligible-subnets"),
  startDiscovery: (interfaceId: string, cidr: string) =>
    post<DiscoveryJob>("/api/discovery/jobs", { interface_id: interfaceId, cidr }),
  discoveryJob: (id: string) => request<DiscoveryJob>(`/api/discovery/jobs/${encodeURIComponent(id)}`),
  cancelDiscovery: (id: string) => post<DiscoveryJob>(`/api/discovery/jobs/${encodeURIComponent(id)}/cancel`),
};

export function errorMessage(error: unknown): string {
  if (error instanceof ApiRequestError) return error.message;
  if (error instanceof Error) return error.message;
  return "Something went wrong.";
}
