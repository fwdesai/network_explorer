import { Radar, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { useNow } from "../hooks/useLiveState";
import { compareIp, ICMP_LABEL, OBSERVATION_HELP, OBSERVATION_LABEL, relativeTime } from "../lib/format";
import { useStore } from "../store";
import type { DeviceInfo } from "../types";
import { Badge, EmptyState } from "./ui";

const STATUS_TONE = {
  responded_to_ping: "good",
  observed_in_neighbor_cache: "info",
  no_icmp_response: "neutral",
  not_recently_observed: "neutral",
} as const;

export function DevicesView() {
  const now = useNow(5000);
  const devices = useStore((s) => s.bundle?.devices ?? []);
  const neighbors = useStore((s) => s.bundle?.snapshot.neighbors ?? []);
  const selection = useStore((s) => s.selection);
  const select = useStore((s) => s.select);
  const discovery = useStore((s) => s.discovery);
  const openDiscovery = useStore((s) => s.setDiscoveryDialogOpen);
  const [query, setQuery] = useState("");
  const [currentOnly, setCurrentOnly] = useState(true);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return devices
      .filter((d) => (currentOnly ? d.in_current_network : true))
      .filter((d) => {
        if (!q) return true;
        const text = [d.mac ?? "", d.label, d.interface_id ?? "", ...d.addresses.map((a) => a.ip)].join(" ").toLowerCase();
        return text.includes(q);
      })
      .sort((a, b) => compareIp(a.addresses[0]?.ip ?? "", b.addresses[0]?.ip ?? ""));
  }, [devices, query, currentOnly]);

  const selectedKey = selection?.kind === "device" ? selection.key : null;
  const unresolved = neighbors
    .filter((n) => !n.mac && !n.is_self && !n.is_multicast && !n.is_broadcast)
    .sort((a, b) => compareIp(a.ip, b.ip));

  return (
    <section className="devices" aria-label="Device inventory">
      <div className="table-toolbar">
        <h2 className="panel-title">Observed devices</h2>
        <label className="search">
          <Search aria-hidden size={14} />
          <span className="visually-hidden">Search devices</span>
          <input type="search" placeholder="Search IP, MAC, interface" value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
        <label className="checkbox">
          <input type="checkbox" checked={currentOnly} onChange={(e) => setCurrentOnly(e.target.checked)} />
          Current network only
        </label>
        <span className="muted small">
          {filtered.length} of {devices.length} devices
        </span>
        <button type="button" className="button primary push-right" onClick={() => openDiscovery(true)}>
          <Radar aria-hidden size={15} /> Discover local devices
        </button>
      </div>
      <p className="muted small table-intro">
        Built from this Mac's ARP/NDP neighbor caches{discovery ? " and the discovery you started" : ""}. A cache entry means an
        address was on the same link recently; it is not proof the device is online. No reply to ping does not mean offline.
      </p>
      {filtered.length === 0 ? (
        <EmptyState title="No devices observed yet">
          Neighbor caches fill as this Mac talks to other devices. You can also run an opt-in discovery of a local subnet.
        </EmptyState>
      ) : (
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">Status</th>
                <th scope="col">Addresses</th>
                <th scope="col">MAC</th>
                <th scope="col">Interface</th>
                <th scope="col">Source</th>
                <th scope="col">Neighbor state</th>
                <th scope="col">Last ping</th>
                <th scope="col">Last observed</th>
                <th scope="col">Label</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((device) => (
                <DeviceRow key={device.key} device={device} now={now} selected={selectedKey === device.key} onSelect={() => select({ kind: "device", key: device.key })} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {unresolved.length ? (
        <details className="unresolved">
          <summary>
            Unresolved neighbor-cache entries ({unresolved.length})
          </summary>
          <p className="muted small">
            macOS tried to resolve these addresses and got no link-layer reply (pinging unused addresses creates many). They are
            not evidence that a device exists, so they are not listed as devices.
          </p>
          <ul className="unresolved-list mono small">
            {unresolved.map((n) => (
              <li key={n.id}>
                {n.ip}
                {n.scope ? `%${n.scope}` : ""} <span className="muted">· {n.source.toUpperCase()} · {n.interface_id} · {n.state}</span>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}

function DeviceRow({ device, now, selected, onSelect }: { device: DeviceInfo; now: number; selected: boolean; onSelect: () => void }) {
  const states = [...new Set(device.addresses.map((a) => a.neighbor_state).filter(Boolean))].join(", ");
  return (
    <tr
      className={selected ? "row-selected" : ""}
      aria-selected={selected}
      tabIndex={0}
      onClick={onSelect}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect();
        }
      }}
    >
      <td>
        <Badge tone={STATUS_TONE[device.observation_status]} title={OBSERVATION_HELP[device.observation_status]}>
          {OBSERVATION_LABEL[device.observation_status]}
        </Badge>
      </td>
      <td className="mono">
        {device.addresses.slice(0, 3).map((a) => (
          <div key={a.ip}>
            {a.ip}
            {a.scope ? `%${a.scope}` : ""}
          </div>
        ))}
        {device.addresses.length > 3 ? <div className="muted small">+{device.addresses.length - 3} more</div> : null}
      </td>
      <td className="mono">{device.mac ?? <span className="muted">Unknown</span>}</td>
      <td className="mono">{device.interface_id}</td>
      <td>{device.sources.map((s) => s.toUpperCase()).join(", ")}</td>
      <td>{states || <span className="muted">—</span>}</td>
      <td>{device.last_icmp ? ICMP_LABEL[device.last_icmp.result] : <span className="muted">Not probed</span>}</td>
      <td title={device.last_observed_at}>{relativeTime(device.last_observed_at, now)}</td>
      <td>
        {device.label}
        {device.roles.includes("default_gateway") ? (
          <>
            {" "}
            <Badge tone="accent">Gateway</Badge>
          </>
        ) : null}
      </td>
    </tr>
  );
}
