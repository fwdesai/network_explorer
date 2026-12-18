import { Search } from "lucide-react";
import { useMemo, useState } from "react";
import { useHighlights } from "../hooks/useHighlights";
import { describeFlag, familyLabel, gatewayLabel } from "../lib/format";
import { useStore } from "../store";
import type { RouteInfo } from "../types";
import { Badge } from "./ui";

type FamilyFilter = "all" | "ipv4" | "ipv6";

function routeNotes(route: RouteInfo) {
  const notes: { text: string; tone: "accent" | "neutral" | "info" }[] = [];
  if (route.is_selected_default) notes.push({ text: "Default (kernel-selected)", tone: "accent" });
  else if (route.is_default) notes.push({ text: route.is_scoped ? "Scoped default" : "Default", tone: "neutral" });
  if (route.is_link_layer_entry) {
    const kind = route.family === "ipv4" ? "ARP entry" : "NDP entry";
    notes.push({ text: route.gateway_kind === "link" ? `${kind} (unresolved)` : kind, tone: "neutral" });
  }
  else if (route.is_on_link && !route.is_host) notes.push({ text: "On-link", tone: "info" });
  if (route.is_multicast) notes.push({ text: "Multicast", tone: "neutral" });
  return notes;
}

export function RoutingTable({ compact = false }: { compact?: boolean }) {
  const bundle = useStore((s) => s.bundle);
  const selection = useStore((s) => s.selection);
  const select = useStore((s) => s.select);
  const highlights = useHighlights();
  const [query, setQuery] = useState("");
  const [family, setFamily] = useState<FamilyFilter>("all");
  const [onlyFocused, setOnlyFocused] = useState(false);
  const [hideLinkLayer, setHideLinkLayer] = useState(false);
  const routes = useMemo(() => bundle?.snapshot.routes ?? [], [bundle]);
  const interfaces = bundle?.snapshot.interfaces ?? [];
  const focus = highlights.focusInterfaceId;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return routes.filter((r) => {
      if (family !== "all" && r.family !== family) return false;
      if (onlyFocused && focus && r.interface_id !== focus) return false;
      if (hideLinkLayer && r.is_link_layer_entry) return false;
      if (!q) return true;
      return [r.destination_raw, r.destination, r.gateway_raw ?? "", r.interface_id ?? "", r.flags.join("")]
        .join(" ")
        .toLowerCase()
        .includes(q);
    });
  }, [routes, query, family, onlyFocused, hideLinkLayer, focus]);

  const selectedRouteId = selection?.kind === "route" ? selection.id : null;

  return (
    <section className={`routing${compact ? " compact" : ""}`} aria-label="Routing table">
      <div className="table-toolbar">
        <h2 className="panel-title">Routing table</h2>
        <label className="search">
          <Search aria-hidden size={14} />
          <span className="visually-hidden">Search routes</span>
          <input type="search" placeholder="Search destination, gateway, interface, flags" value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
        <div className="segmented" role="group" aria-label="Address family">
          {(["all", "ipv4", "ipv6"] as const).map((f) => (
            <button key={f} type="button" aria-pressed={family === f} className={family === f ? "active" : ""} onClick={() => setFamily(f)}>
              {f === "all" ? "All" : familyLabel(f)}
            </button>
          ))}
        </div>
        <label className="checkbox">
          <input type="checkbox" checked={onlyFocused} disabled={!focus} onChange={(e) => setOnlyFocused(e.target.checked)} />
          Only {focus ?? "selected interface"}
        </label>
        <label className="checkbox">
          <input type="checkbox" checked={hideLinkLayer} onChange={(e) => setHideLinkLayer(e.target.checked)} />
          Hide ARP/NDP entries
        </label>
        <span className="muted small" aria-live="polite">
          {filtered.length} of {routes.length} routes{focus ? ` · rows using ${focus} highlighted` : ""}
        </span>
      </div>
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th scope="col">Family</th>
              <th scope="col">Destination</th>
              <th scope="col">Gateway</th>
              <th scope="col">Flags</th>
              <th scope="col">Interface</th>
              <th scope="col">Notes</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((route) => {
              const highlighted = focus !== null && route.interface_id === focus;
              const related = highlights.routeIds.has(route.id);
              const classes = [
                highlighted ? "row-highlight" : "",
                related ? "row-related" : "",
                route.is_selected_default ? "row-default" : "",
                selectedRouteId === route.id ? "row-selected" : "",
              ].join(" ");
              return (
                <tr
                  key={route.id}
                  className={classes}
                  data-route-id={route.id}
                  data-highlighted={highlighted ? "true" : "false"}
                  aria-selected={selectedRouteId === route.id}
                  tabIndex={0}
                  onClick={() => select({ kind: "route", id: route.id })}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      select({ kind: "route", id: route.id });
                    }
                  }}
                >
                  <td>{familyLabel(route.family)}</td>
                  <td className="mono">
                    {route.destination_raw === "default" ? "default" : route.destination}
                    {route.destination_scope ? `%${route.destination_scope}` : ""}
                  </td>
                  <td className="mono">{gatewayLabel(route, interfaces)}</td>
                  <td className="mono" title={route.flags.map((f) => `${f}: ${describeFlag(f)}`).join("\n")}>
                    {route.flags.join("")}
                  </td>
                  <td className="mono">{route.interface_id}</td>
                  <td>
                    {routeNotes(route).map((n) => (
                      <Badge key={n.text} tone={n.tone}>
                        {n.text}
                      </Badge>
                    ))}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {filtered.length === 0 ? <p className="muted small table-empty">No routes match the current filters.</p> : null}
      </div>
    </section>
  );
}
