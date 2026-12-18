import type {
  DataStatus,
  DeviceInfo,
  EvidenceKind,
  GatewayInfo,
  IcmpResult,
  InterfaceInfo,
  ObservationStatus,
  RouteInfo,
} from "../types";

export const STATUS_LABEL: Record<DataStatus, string> = {
  available: "Available",
  unavailable: "Unavailable",
  permission_required: "Permission required",
  not_applicable: "Not applicable",
  error: "Error",
};

export const OBSERVATION_LABEL: Record<ObservationStatus, string> = {
  responded_to_ping: "Responded to ping",
  observed_in_neighbor_cache: "Observed in neighbor cache",
  no_icmp_response: "No ICMP response",
  not_recently_observed: "Not recently observed",
};

export const OBSERVATION_HELP: Record<ObservationStatus, string> = {
  responded_to_ping: "Replied to an ICMP echo during a discovery you started in the last 15 minutes.",
  observed_in_neighbor_cache:
    "Present in this Mac's ARP/NDP cache, so it was on the same link recently. Not proof it is online now.",
  no_icmp_response:
    "Did not reply to the last ICMP echo. Many devices ignore ping, so this does not mean the device is offline.",
  not_recently_observed: "Not in the current neighbor cache and no recent ping reply. Remembered from earlier.",
};

export const ICMP_LABEL: Record<IcmpResult, string> = {
  responded: "Responded",
  did_not_respond: "No response",
  error: "Probe error",
  not_attempted: "Not attempted",
};

export const EVIDENCE_LABEL: Record<EvidenceKind, string> = {
  system_interface: "Interface list (ifconfig)",
  system_route: "Routing table / kernel route lookup",
  wifi_association: "OS-reported Wi-Fi association",
  neighbor_cache: "ARP/NDP neighbor cache",
  icmp_response: "ICMP echo reply",
  inferred: "Inferred, not verified",
};

export const LINE_STYLE_LABEL = {
  solid: "System-verified relationship",
  dashed: "Observed on the same link (neighbor cache)",
  dotted: "Inferred or no longer verified",
} as const;

export const KIND_LABEL: Record<InterfaceInfo["kind"], string> = {
  wifi: "Wi-Fi",
  ethernet: "Ethernet",
  loopback: "Loopback",
  tunnel: "Tunnel / VPN",
  virtual: "Virtual",
  other: "Other",
};

const ROUTE_FLAGS: Record<string, string> = {
  U: "Up: route is usable",
  G: "Gateway: forwarded to a next-hop router",
  H: "Host: destination is a single address",
  S: "Static: added manually or by configuration",
  C: "Cloning: generates host routes on use",
  c: "Protocol cloning: generates host routes on use",
  L: "Link-layer: has a resolved link-layer (ARP/NDP) entry",
  W: "Was cloned: created from a cloning route",
  I: "Interface-scoped: only used for traffic bound to this interface",
  i: "Holds a reference to the interface",
  g: "Global: route to a global destination (policy hint)",
  m: "Multicast",
  b: "Broadcast",
  R: "Reject: destination unreachable",
  B: "Blackhole: packets are discarded",
  D: "Dynamic: created by a redirect",
  M: "Modified by a redirect",
  r: "Router: the host is a default router",
  X: "External resolution",
  Y: "Proxy",
  "1": "Protocol-specific flag 1",
  "2": "Protocol-specific flag 2",
  "3": "Protocol-specific flag 3",
};

export function describeFlag(flag: string): string {
  return ROUTE_FLAGS[flag] ?? "Unrecognized flag";
}

export function familyLabel(family: "ipv4" | "ipv6"): string {
  return family === "ipv4" ? "IPv4" : "IPv6";
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return "Never";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "Never";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString([], { dateStyle: "medium", timeStyle: "medium" });
}

export function relativeTime(value: string | null | undefined, now: number = Date.now()): string {
  if (!value) return "never";
  const then = new Date(value).getTime();
  if (Number.isNaN(then)) return value;
  const seconds = Math.max(0, Math.round((now - then) / 1000));
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours} h ago`;
  return `${Math.round(hours / 24)} d ago`;
}

export function gatewayLabel(route: RouteInfo, interfaces: InterfaceInfo[]): string {
  switch (route.gateway_kind) {
    case "link": {
      const target = route.gateway_interface_id ?? route.interface_id;
      return target ? `${route.gateway} (on-link via ${target})` : `${route.gateway} (on-link)`;
    }
    case "mac":
      return `${route.gateway} (link-layer address)`;
    case "local":
      return `${route.gateway} (this Mac)`;
    case "interface":
      return `${route.gateway} (interface)`;
    case "ip":
      return route.gateway_scope ? `${route.gateway}%${route.gateway_scope}` : (route.gateway ?? "");
    default: {
      void interfaces;
      return route.gateway ?? "";
    }
  }
}

export function gatewayKindExplanation(route: RouteInfo): string {
  switch (route.gateway_kind) {
    case "link":
      return "A link# gateway means the destination is reached directly on the interface; there is no next-hop router.";
    case "mac":
      return "A link-layer address gateway is a cloned ARP/NDP host entry: the neighbor's hardware address on this link.";
    case "local":
      return "The gateway is one of this Mac's own addresses (for example loopback routes).";
    case "interface":
      return "Traffic is handed straight to the named interface (common for VPN routes).";
    case "ip":
      return "Traffic is forwarded to this next-hop router address.";
    default:
      return "System-specific gateway token, shown as reported.";
  }
}

export function macStatusText(gateway: GatewayInfo): string {
  if (gateway.mac) return gateway.mac;
  switch (gateway.mac_status) {
    case "not_applicable":
      return "Not applicable";
    case "error":
      return "Unknown (neighbor cache unreadable)";
    default:
      return "Unresolved";
  }
}

export function primaryAddress(iface: InterfaceInfo, family: "ipv4" | "ipv6" = "ipv4"): string | null {
  const address = iface.addresses.find((a) => a.family === family && a.scope_kind !== "link" && a.scope_kind !== "multicast");
  if (!address) return null;
  return address.prefix_length === null ? address.ip : `${address.ip}/${address.prefix_length}`;
}

export function deviceTitle(device: DeviceInfo): string {
  return device.addresses[0]?.ip ?? device.mac ?? "Unknown device";
}

export function compareIp(a: string, b: string): number {
  const parse = (ip: string): [number, number[]] => {
    const clean = ip.split("%")[0].split("/")[0];
    if (clean.includes(".") && !clean.includes(":")) return [4, clean.split(".").map((p) => Number(p))];
    return [6, expandIpv6(clean)];
  };
  const [va, pa] = parse(a);
  const [vb, pb] = parse(b);
  if (va !== vb) return va - vb;
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (diff !== 0) return diff;
  }
  return 0;
}

function expandIpv6(ip: string): number[] {
  const [head, tail] = ip.split("::");
  const headParts = head ? head.split(":") : [];
  const tailParts = tail !== undefined && tail !== "" ? tail.split(":") : [];
  const missing = Math.max(0, 8 - headParts.length - tailParts.length);
  return [...headParts, ...Array(tail !== undefined ? missing : 0).fill("0"), ...tailParts].map((p) => parseInt(p || "0", 16));
}
