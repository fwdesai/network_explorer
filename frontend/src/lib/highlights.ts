import type { RouteLookupResult, Selection, StateBundle } from "../types";

export interface Highlights {
  /** Interface whose routes are highlighted in the routing table. */
  focusInterfaceId: string | null;
  /** Routes directly related to the selection (selected route, gateway routes, lookup match). */
  routeIds: Set<string>;
  nodeIds: Set<string>;
  edgeIds: Set<string>;
}

export function deriveHighlights(
  bundle: StateBundle | null,
  selection: Selection | null,
  lookup: RouteLookupResult | null,
): Highlights {
  const result: Highlights = { focusInterfaceId: null, routeIds: new Set(), nodeIds: new Set(), edgeIds: new Set() };
  if (!bundle) return result;
  const { snapshot, graph, devices } = bundle;
  const edgesWithRoute = (routeId: string) => graph.edges.filter((e) => e.route_ids.includes(routeId));

  switch (selection?.kind) {
    case "interface":
      result.focusInterfaceId = selection.id;
      result.nodeIds.add(`if:${selection.id}`);
      break;
    case "gateway": {
      const gateway = snapshot.gateways.find((g) => g.id === selection.id);
      if (!gateway) break;
      result.focusInterfaceId = gateway.interface_id;
      gateway.route_ids.forEach((id) => result.routeIds.add(id));
      result.nodeIds.add(`gw:${gateway.id}`);
      graph.edges.filter((e) => e.target === `gw:${gateway.id}`).forEach((e) => result.edgeIds.add(e.id));
      break;
    }
    case "device": {
      const device = devices.find((d) => d.key === selection.key);
      if (!device) break;
      result.focusInterfaceId = device.interface_id;
      result.nodeIds.add(`dev:${device.key}`);
      graph.edges.filter((e) => e.target === `dev:${device.key}`).forEach((e) => result.edgeIds.add(e.id));
      const ips = new Set(device.addresses.map((a) => a.ip));
      snapshot.routes
        .filter((r) => r.interface_id === device.interface_id && ((r.gateway && ips.has(r.gateway)) || ips.has(r.destination)))
        .forEach((r) => result.routeIds.add(r.id));
      break;
    }
    case "route": {
      const route = snapshot.routes.find((r) => r.id === selection.id);
      if (!route) break;
      result.focusInterfaceId = route.interface_id;
      result.routeIds.add(route.id);
      if (route.interface_id) result.nodeIds.add(`if:${route.interface_id}`);
      for (const edge of edgesWithRoute(route.id)) {
        result.edgeIds.add(edge.id);
        result.nodeIds.add(edge.target);
      }
      break;
    }
    case "edge": {
      const edge = graph.edges.find((e) => e.id === selection.id);
      if (!edge) break;
      result.edgeIds.add(edge.id);
      result.nodeIds.add(edge.source);
      result.nodeIds.add(edge.target);
      edge.route_ids.forEach((id) => result.routeIds.add(id));
      if (edge.source.startsWith("if:")) result.focusInterfaceId = edge.source.slice(3);
      break;
    }
    case "access_point":
      result.focusInterfaceId = selection.interfaceId;
      result.nodeIds.add(`ap:${selection.interfaceId}`);
      break;
    case "group":
      result.focusInterfaceId = selection.interfaceId;
      result.nodeIds.add(`group:${selection.interfaceId}`);
      break;
    default:
      break;
  }

  if (lookup && lookup.status === "ok") {
    if (lookup.matched_route_id) {
      result.routeIds.add(lookup.matched_route_id);
      edgesWithRoute(lookup.matched_route_id).forEach((e) => {
        result.edgeIds.add(e.id);
        result.nodeIds.add(e.target);
      });
    }
    if (lookup.interface_id) result.nodeIds.add(`if:${lookup.interface_id}`);
    const nextHop = snapshot.gateways.find((g) => g.ip === lookup.gateway && g.interface_id === lookup.interface_id);
    if (nextHop) result.nodeIds.add(`gw:${nextHop.id}`);
  }
  return result;
}
