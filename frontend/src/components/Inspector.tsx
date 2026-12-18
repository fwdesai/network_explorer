import { Crosshair, Loader2 } from "lucide-react";
import { useState, type ReactNode } from "react";
import { api, errorMessage } from "../api/client";
import { useNow } from "../hooks/useLiveState";
import {
  describeFlag,
  EVIDENCE_LABEL,
  familyLabel,
  formatDateTime,
  gatewayKindExplanation,
  gatewayLabel,
  ICMP_LABEL,
  KIND_LABEL,
  LINE_STYLE_LABEL,
  macStatusText,
  OBSERVATION_HELP,
  OBSERVATION_LABEL,
  relativeTime,
} from "../lib/format";
import { useStore } from "../store";
import type {
  DeviceInfo,
  GatewayInfo,
  GatewayResolveResponse,
  GraphEdge,
  InterfaceInfo,
  RouteInfo,
  StateBundle,
  WifiAssociation,
} from "../types";
import { Badge, EmptyState, Field, Note, Section, StatusValue, interfaceIcon } from "./ui";

export function Inspector() {
  const bundle = useStore((s) => s.bundle);
  const selection = useStore((s) => s.selection);
  if (!bundle) return <aside className="inspector" aria-label="Inspector" />;

  let content: ReactNode;
  const missing = (what: string) => (
    <EmptyState title={`This ${what} is not in the latest snapshot`}>
      It may have disappeared since you selected it. Data is never filled in from older snapshots.
    </EmptyState>
  );
  switch (selection?.kind) {
    case "interface": {
      const iface = bundle.snapshot.interfaces.find((i) => i.id === selection.id);
      content = iface ? <InterfaceInspector iface={iface} bundle={bundle} /> : missing("interface");
      break;
    }
    case "gateway": {
      const gateway = bundle.snapshot.gateways.find((g) => g.id === selection.id);
      content = gateway ? <GatewayInspector gateway={gateway} bundle={bundle} /> : missing("gateway");
      break;
    }
    case "device": {
      const device = bundle.devices.find((d) => d.key === selection.key);
      content = device ? <DeviceInspector device={device} bundle={bundle} /> : missing("device");
      break;
    }
    case "route": {
      const route = bundle.snapshot.routes.find((r) => r.id === selection.id);
      content = route ? <RouteDetail route={route} bundle={bundle} /> : missing("route");
      break;
    }
    case "edge": {
      const edge = bundle.graph.edges.find((e) => e.id === selection.id);
      content = edge ? <EdgeInspector edge={edge} bundle={bundle} /> : missing("relationship");
      break;
    }
    case "access_point": {
      const association = bundle.snapshot.wifi_associations.find((w) => w.interface_id === selection.interfaceId);
      content = association ? <AccessPointInspector association={association} /> : missing("access point");
      break;
    }
    case "group":
      content = <GroupInspector interfaceId={selection.interfaceId} bundle={bundle} />;
      break;
    case "host":
      content = <HostInspector bundle={bundle} />;
      break;
    default:
      content = <EmptyState title="Nothing selected">Select an interface, gateway, device, route or map relationship.</EmptyState>;
  }
  return (
    <aside className="inspector" aria-label="Inspector">
      <h2 className="panel-title">Inspector</h2>
      <div className="inspector-body">{content}</div>
    </aside>
  );
}

function Header({ title, subtitle, icon }: { title: string; subtitle?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="inspector-header">
      {icon}
      <div>
        <h3 className="inspector-title">{title}</h3>
        {subtitle ? <div className="inspector-subtitle">{subtitle}</div> : null}
      </div>
    </div>
  );
}

function RouteLinks({ routes }: { routes: RouteInfo[] }) {
  const select = useStore((s) => s.select);
  if (!routes.length) return <span className="muted">None</span>;
  return (
    <ul className="link-list">
      {routes.map((route) => (
        <li key={route.id}>
          <button type="button" className="link-button mono" onClick={() => select({ kind: "route", id: route.id })}>
            {route.destination_raw}
          </button>{" "}
          <span className="muted small">
            via {route.gateway_raw} ({route.interface_id})
          </span>
        </li>
      ))}
    </ul>
  );
}

// --- interface ------------------------------------------------------------------------------

function InterfaceInspector({ iface, bundle }: { iface: InterfaceInfo; bundle: StateBundle }) {
  const setView = useStore((s) => s.setView);
  const select = useStore((s) => s.select);
  const Icon = interfaceIcon(iface.kind);
  const routes = bundle.snapshot.routes.filter((r) => r.interface_id === iface.id);
  const gateways = bundle.snapshot.gateways.filter((g) => g.interface_id === iface.id);
  const wifi = bundle.snapshot.wifi_associations.find((w) => w.interface_id === iface.id);
  const subnets = [...new Set(iface.addresses.filter((a) => a.family === "ipv4" && a.network).map((a) => a.network as string))];
  const link =
    iface.link_active === true ? "Active" : iface.link_active === false ? "Inactive" : "Not reported by ifconfig";

  return (
    <>
      <Header
        title={iface.display_name}
        subtitle={
          <>
            <span className="mono">{iface.id}</span> · {KIND_LABEL[iface.kind]}
            {iface.default_route_families.map((f) => (
              <Badge key={f} tone="accent">
                Default route ({familyLabel(f)})
              </Badge>
            ))}
          </>
        }
        icon={<Icon aria-hidden size={22} />}
      />
      <Section title="Status">
        <dl>
          <Field label="Link">{link}</Field>
          <Field label="Administratively">{iface.admin_up ? "Up" : "Down"}</Field>
          <Field label="MTU">{iface.mtu ?? "—"}</Field>
          {iface.media ? <Field label="Media">{iface.media}</Field> : null}
          {iface.hardware_port ? <Field label="Hardware port">{iface.hardware_port}</Field> : null}
        </dl>
      </Section>
      <Section title="Link-layer addresses">
        <dl>
          <Field label="Current MAC (may be private)">
            <StatusValue
              value={iface.current_mac}
              status={iface.current_mac_status}
              mono
              help={iface.current_mac_status === "not_applicable" ? "This interface has no link-layer address." : undefined}
            />
          </Field>
          {iface.current_mac && iface.current_mac_locally_administered ? (
            <Note>
              This address is locally administered — the format private (randomized) Wi-Fi addresses use. That alone does
              not reveal whether the privacy mode is Off, Fixed or Rotating.
            </Note>
          ) : null}
          <Field label="Hardware MAC">
            <StatusValue
              value={iface.hardware_mac}
              status={iface.hardware_mac_status}
              mono
              help={
                iface.hardware_mac_status === "unavailable"
                  ? "macOS did not report a permanent address for this interface."
                  : iface.hardware_mac_status === "error"
                    ? "The hardware port list could not be read."
                    : undefined
              }
            />
          </Field>
          <Field label="Private address mode">
            <span>
              Unknown <span className="muted small">(no reliable API; comparing addresses can't determine it)</span>
            </span>
          </Field>
        </dl>
      </Section>
      <Section title="IP addresses">
        {iface.addresses.length === 0 ? (
          <p className="muted small">No addresses assigned.</p>
        ) : (
          <ul className="address-list">
            {iface.addresses.map((a) => (
              <li key={`${a.ip}%${a.scope ?? ""}`}>
                <span className="mono">
                  {a.ip}
                  {a.prefix_length !== null ? `/${a.prefix_length}` : ""}
                  {a.scope ? `%${a.scope}` : ""}
                </span>{" "}
                <Badge>{familyLabel(a.family)}</Badge> <span className="muted small">{a.scope_kind.replace("_", " ")}</span>
                {a.peer ? <span className="muted small"> · peer {a.peer}</span> : null}
                {a.prefix_length === null ? <span className="muted small"> · netmask not interpretable</span> : null}
                {a.flags.length ? <span className="muted small"> · {a.flags.join(", ")}</span> : null}
              </li>
            ))}
          </ul>
        )}
        {subnets.length ? (
          <dl>
            <Field label="Local IPv4 subnet">
              <span className="mono">{subnets.join(", ")}</span>
            </Field>
          </dl>
        ) : null}
      </Section>
      {iface.kind === "wifi" ? <WifiSection association={wifi} /> : null}
      <Section
        title={`Routes (${routes.length})`}
        actions={
          <button type="button" className="link-button small" onClick={() => setView("routing")}>
            Open routing table
          </button>
        }
      >
        <p className="muted small">Rows using {iface.id} are highlighted in the routing table.</p>
      </Section>
      {gateways.length ? (
        <Section title="Gateways via this interface">
          <ul className="link-list">
            {gateways.map((g) => (
              <li key={g.id}>
                <button type="button" className="link-button mono" onClick={() => select({ kind: "gateway", id: g.id })}>
                  {g.ip}
                </button>{" "}
                <span className="muted small">{g.is_selected_default ? "kernel-selected default" : "interface-scoped default"}</span>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}
    </>
  );
}

function WifiSection({ association }: { association: WifiAssociation | undefined }) {
  if (!association) {
    return (
      <Section title="Wi-Fi association">
        <p className="muted small">Wi-Fi details have not been collected yet.</p>
      </Section>
    );
  }
  const channel =
    association.channel !== null
      ? `${association.channel}${association.channel_band ? ` (${association.channel_band}${association.channel_width ? `, ${association.channel_width}` : ""})` : ""}`
      : null;
  const signal =
    association.rssi_dbm !== null
      ? `${association.rssi_dbm} dBm${association.noise_dbm !== null ? ` (noise ${association.noise_dbm} dBm)` : ""}`
      : null;
  return (
    <Section title="Wi-Fi association">
      {association.associated === false ? (
        <p className="muted small">{association.message ?? "Not associated with a Wi-Fi network."}</p>
      ) : (
        <>
          <dl>
            <Field label="Network (SSID)">
              <StatusValue value={association.ssid} status={association.ssid_status} />
            </Field>
            <Field label="Access point (BSSID)">
              <StatusValue value={association.bssid} status={association.bssid_status} mono />
            </Field>
            <Field label="Channel">
              <StatusValue value={channel} status={channel ? "available" : association.signal_status} />
            </Field>
            <Field label="Signal">
              <StatusValue value={signal} status={association.signal_status} />
            </Field>
            {association.phy_mode ? <Field label="PHY mode">{association.phy_mode}</Field> : null}
            {association.security ? <Field label="Security">{association.security}</Field> : null}
            {association.tx_rate_mbps !== null ? <Field label="Transmit rate">{association.tx_rate_mbps} Mbit/s</Field> : null}
          </dl>
          {association.message ? <Note tone="warn">{association.message}</Note> : null}
          <p className="muted small">
            The BSSID identifies the access point radio. It can differ from this interface's MAC and from the gateway's MAC.
            Sources: {association.sources.join(", ") || "none"}.
          </p>
        </>
      )}
    </Section>
  );
}

// --- gateway --------------------------------------------------------------------------------

function GatewayInspector({ gateway, bundle }: { gateway: GatewayInfo; bundle: StateBundle }) {
  const [resolving, setResolving] = useState(false);
  const [result, setResult] = useState<GatewayResolveResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const routes = bundle.snapshot.routes.filter((r) => gateway.route_ids.includes(r.id));
  const resolve = async () => {
    setResolving(true);
    setError(null);
    try {
      setResult(await api.resolveGateway(gateway.id));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setResolving(false);
    }
  };
  const macValue = macStatusText(gateway);
  return (
    <>
      <Header
        title={gateway.ip + (gateway.scope ? `%${gateway.scope}` : "")}
        subtitle={`${gateway.is_selected_default ? "Kernel-selected" : "Interface-scoped"} ${familyLabel(gateway.family)} default gateway`}
      />
      <Section title="Next hop">
        <dl>
          <Field label="Address family">{familyLabel(gateway.family)}</Field>
          <Field label="Interface">
            <span className="mono">{gateway.interface_id ?? "Unknown"}</span>
          </Field>
          <Field label="Gateway MAC">
            {gateway.mac ? (
              <span className="mono">{gateway.mac}</span>
            ) : (
              <Badge tone={gateway.mac_status === "error" ? "bad" : gateway.mac_status === "not_applicable" ? "neutral" : "warn"}>
                {macValue}
              </Badge>
            )}
          </Field>
          {gateway.mac_source ? (
            <Field label="MAC source">
              {gateway.mac_source.toUpperCase()} cache{gateway.neighbor_state ? ` (${gateway.neighbor_state})` : ""}
            </Field>
          ) : null}
          {gateway.is_router !== null ? <Field label="NDP router flag">{gateway.is_router ? "Set" : "Not set"}</Field> : null}
        </dl>
        {gateway.mac_status === "not_applicable" ? (
          <Note>This gateway is reached through an interface without link-layer addresses (for example a tunnel), so it has no visible MAC.</Note>
        ) : null}
        {gateway.mac_status === "unavailable" ? (
          <div className="action-row">
            <p className="muted small">
              No ARP/NDP association exists for this next hop. You can send one ICMP echo to it and re-read the neighbor cache.
            </p>
            <button type="button" className="button" onClick={resolve} disabled={resolving}>
              {resolving ? <Loader2 aria-hidden size={14} className="spin" /> : <Crosshair aria-hidden size={14} />}
              Resolve gateway
            </button>
          </div>
        ) : null}
        {result ? (
          <Note>
            {ICMP_LABEL[result.icmp_result]}. {result.message}
          </Note>
        ) : null}
        {error ? <Note tone="warn">{error}</Note> : null}
      </Section>
      <Section title="Routes using this next hop">
        <RouteLinks routes={routes} />
      </Section>
      <Note>
        The default gateway is the next hop for traffic leaving the local network. It is not necessarily the Wi-Fi access
        point, and this view cannot verify the physical path.
      </Note>
    </>
  );
}

// --- device ---------------------------------------------------------------------------------

function DeviceInspector({ device, bundle }: { device: DeviceInfo; bundle: StateBundle }) {
  const now = useNow(5000);
  const routes = bundle.snapshot.routes.filter(
    (r) => r.interface_id === device.interface_id && r.gateway && device.addresses.some((a) => a.ip === r.gateway),
  );
  return (
    <>
      <Header
        title={device.addresses[0]?.ip ?? "Observed device"}
        subtitle={
          <>
            {device.label} <Badge tone={device.label_confidence === "high" ? "good" : "neutral"}>{device.label_confidence} confidence</Badge>
          </>
        }
      />
      <Section title="Observation">
        <dl>
          <Field label="Status">
            <Badge tone={device.observation_status === "responded_to_ping" || device.observation_status === "observed_in_neighbor_cache" ? "good" : "neutral"}>
              {OBSERVATION_LABEL[device.observation_status]}
            </Badge>
          </Field>
          <Field label="Last ICMP probe">
            {device.last_icmp ? `${ICMP_LABEL[device.last_icmp.result]} (${relativeTime(device.last_icmp.at, now)})` : "Never probed"}
          </Field>
          <Field label="First observed">{formatDateTime(device.first_observed_at)}</Field>
          <Field label="Last observed">
            {relativeTime(device.last_observed_at, now)} <span className="muted small">({formatDateTime(device.last_observed_at)})</span>
          </Field>
        </dl>
        <p className="muted small">{OBSERVATION_HELP[device.observation_status]}</p>
      </Section>
      <Section title="Identity">
        <dl>
          <Field label="MAC">
            {device.mac ? <span className="mono">{device.mac}</span> : <Badge tone="warn">Unknown — no link-layer address observed</Badge>}
          </Field>
          {device.mac_locally_administered ? <Note>Locally administered address (often a private/randomized MAC).</Note> : null}
          <Field label="Interface">
            <span className="mono">{device.interface_id}</span>
          </Field>
          <Field label="Network context">{device.network ?? "Unknown"}</Field>
          <Field label="Hostname">{device.hostname ?? <span className="muted">Not resolved (not attempted in v1)</span>}</Field>
          <Field label="Label basis">{device.label_basis}</Field>
          <Field label="Evidence">{device.evidence.map((e) => EVIDENCE_LABEL[e]).join("; ") || "None"}</Field>
        </dl>
      </Section>
      <Section title={`Addresses (${device.addresses.length})`}>
        <ul className="address-list">
          {device.addresses.map((a) => (
            <li key={a.ip}>
              <span className="mono">
                {a.ip}
                {a.scope ? `%${a.scope}` : ""}
              </span>{" "}
              <span className="muted small">
                {a.sources.map((s) => s.toUpperCase()).join(", ")}
                {a.neighbor_state ? ` · ${a.neighbor_state}` : ""}
                {a.in_neighbor_cache ? "" : " · not in current cache"}
              </span>
            </li>
          ))}
        </ul>
      </Section>
      {routes.length ? (
        <Section title="Next hop for routes">
          <RouteLinks routes={routes} />
        </Section>
      ) : null}
      {!device.in_current_network ? <Note tone="warn">Remembered from a previous network on this interface.</Note> : null}
    </>
  );
}

// --- route ----------------------------------------------------------------------------------

export function RouteDetail({ route, bundle }: { route: RouteInfo; bundle: StateBundle }) {
  const notes: string[] = [];
  if (route.is_selected_default) notes.push("This is the default route the kernel selects for unscoped traffic.");
  else if (route.is_default && route.is_scoped) notes.push("Interface-scoped default: used only for traffic bound to this interface.");
  if (route.is_link_layer_entry && route.gateway_kind === "link")
    notes.push("Unresolved ARP/NDP entry: macOS tried to reach this neighbor and has no link-layer address for it.");
  else if (route.is_link_layer_entry)
    notes.push("Cloned ARP/NDP host entry: records a neighbor's link-layer address; not a router.");
  if (route.is_on_link && !route.is_link_layer_entry) notes.push("On-link: destinations are reached directly on the interface.");
  return (
    <>
      <Header title={route.destination_raw} subtitle={`${familyLabel(route.family)} route via ${route.interface_id ?? "unknown interface"}`} />
      <Section title="Route">
        <dl>
          <Field label="Destination">
            <span className="mono">
              {route.destination}
              {route.destination_scope ? `%${route.destination_scope}` : ""}
            </span>
          </Field>
          <Field label="Gateway">
            <span className="mono">{gatewayLabel(route, bundle.snapshot.interfaces)}</span>
          </Field>
          <Field label="Interface">
            <span className="mono">{route.interface_id ?? "—"}</span>
          </Field>
        </dl>
        <p className="muted small">{gatewayKindExplanation(route)}</p>
        {notes.map((n) => (
          <Note key={n}>{n}</Note>
        ))}
      </Section>
      <Section title="Flags">
        <ul className="flag-list">
          {route.flags.map((flag, index) => (
            <li key={`${flag}-${index}`}>
              <code>{flag}</code> {describeFlag(flag)}
            </li>
          ))}
        </ul>
      </Section>
    </>
  );
}

// --- edge, access point, group, host ----------------------------------------------------------

function EdgeInspector({ edge, bundle }: { edge: GraphEdge; bundle: StateBundle }) {
  const routes = bundle.snapshot.routes.filter((r) => edge.route_ids.includes(r.id));
  return (
    <>
      <Header title="Relationship" subtitle={`${LINE_STYLE_LABEL[edge.line_style]} (${edge.line_style} line)`} />
      <Section title="Evidence">
        <dl>
          <Field label="Kind">{EVIDENCE_LABEL[edge.evidence_kind]}</Field>
          <Field label="Source">
            <code>{edge.source_reference}</code>
          </Field>
        </dl>
        <p>{edge.explanation}</p>
      </Section>
      {routes.length ? (
        <Section title="Routes">
          <RouteLinks routes={routes} />
        </Section>
      ) : null}
    </>
  );
}

function AccessPointInspector({ association }: { association: WifiAssociation }) {
  return (
    <>
      <Header title={association.ssid ?? "Wi-Fi access point"} subtitle={`Associated via ${association.interface_id}`} />
      <Section title="Association">
        <dl>
          <Field label="BSSID">
            <StatusValue value={association.bssid} status={association.bssid_status} mono />
          </Field>
          <Field label="SSID">
            <StatusValue value={association.ssid} status={association.ssid_status} />
          </Field>
        </dl>
        <Note>
          The access point is the radio this Mac is associated with. It is not necessarily the default gateway, even when both are
          one box at home.
        </Note>
      </Section>
    </>
  );
}

function GroupInspector({ interfaceId, bundle }: { interfaceId: string; bundle: StateBundle }) {
  const setView = useStore((s) => s.setView);
  const count = bundle.graph.nodes.find((n) => n.id === `group:${interfaceId}`)?.hidden_count ?? 0;
  return (
    <>
      <Header title={`${count} more devices`} subtitle={`Observed on ${interfaceId}`} />
      <p>To keep the map readable, only the most relevant neighbors are drawn individually.</p>
      <button type="button" className="button" onClick={() => setView("devices")}>
        Open device inventory
      </button>
    </>
  );
}

function HostInspector({ bundle }: { bundle: StateBundle }) {
  const now = useNow(5000);
  const collection = useStore((s) => s.collection);
  const { snapshot } = bundle;
  const defaults = snapshot.routes.filter((r) => r.is_selected_default);
  return (
    <>
      <Header title={snapshot.host.display_name} subtitle={`${snapshot.host.platform}${snapshot.host.os_version ? ` ${snapshot.host.os_version}` : ""}`} />
      <Section title="Default routes">
        <RouteLinks routes={defaults} />
      </Section>
      <Section title="Data collection">
        <ul className="feature-list">
          {collection.map((feature) => (
            <li key={feature.feature}>
              <Badge tone={feature.state === "ok" ? "good" : feature.state === "partial" || feature.state === "stale" ? "warn" : feature.state === "pending" ? "neutral" : "bad"}>
                {feature.state}
              </Badge>{" "}
              {feature.label}
              <span className="muted small"> · last success {relativeTime(feature.last_success_at, now)}</span>
              {feature.message ? <div className="muted small">{feature.message}</div> : null}
            </li>
          ))}
        </ul>
      </Section>
      {snapshot.warnings.length ? (
        <Section title="Notices">
          <ul className="warning-list">
            {snapshot.warnings.map((w) => (
              <li key={w.code}>
                <Badge tone={w.severity === "error" ? "bad" : w.severity === "warning" ? "warn" : "info"}>{w.severity}</Badge> {w.message}
              </li>
            ))}
          </ul>
        </Section>
      ) : null}
    </>
  );
}
