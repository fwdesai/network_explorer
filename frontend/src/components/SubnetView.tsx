import { useMemo, useState } from "react";
import { useStore } from "../store";
import type { Selection, StateBundle } from "../types";
import { EmptyState } from "./ui";

type CellState = "self" | "gateway" | "responded" | "observed" | "unknown" | "reserved";

const CELL_GLYPH: Record<CellState, string> = { self: "S", gateway: "G", responded: "R", observed: "O", unknown: "", reserved: "–" };
const CELL_LABEL: Record<CellState, string> = {
  self: "This Mac",
  gateway: "Default gateway",
  responded: "Responded to ping",
  observed: "Observed in neighbor cache",
  unknown: "Unknown (not observed)",
  reserved: "Network or broadcast address",
};

const toInt = (ip: string) => ip.split(".").reduce((acc, part) => acc * 256 + Number(part), 0);
const toIp = (value: number) => [24, 16, 8, 0].map((shift) => Math.floor(value / 2 ** shift) % 256).join(".");

interface SubnetChoice {
  key: string;
  interfaceId: string;
  network: number;
  prefix: number;
}

function subnetChoices(bundle: StateBundle): SubnetChoice[] {
  const choices: SubnetChoice[] = [];
  for (const iface of bundle.snapshot.interfaces) {
    if (iface.kind === "loopback") continue;
    for (const address of iface.addresses) {
      if (address.family !== "ipv4" || !address.network || address.prefix_length === null || address.prefix_length < 8) continue;
      const [base, prefix] = address.network.split("/");
      const key = `${iface.id}|${address.network}`;
      if (!choices.some((c) => c.key === key)) choices.push({ key, interfaceId: iface.id, network: toInt(base), prefix: Number(prefix) });
    }
  }
  return choices;
}

export function SubnetView() {
  const bundle = useStore((s) => s.bundle);
  const select = useStore((s) => s.select);
  const discovery = useStore((s) => s.discovery);
  const choices = useMemo(() => (bundle ? subnetChoices(bundle) : []), [bundle]);
  const [choiceKey, setChoiceKey] = useState<string | null>(null);
  const [sectionStart, setSectionStart] = useState<number | null>(null);

  if (!bundle) return null;
  if (choices.length === 0) {
    return (
      <section className="subnet-view">
        <EmptyState title="No local IPv4 subnet">This Mac has no IPv4 address on a local network right now.</EmptyState>
      </section>
    );
  }
  const choice = choices.find((c) => c.key === choiceKey) ?? choices.find((c) => bundle.snapshot.interfaces.find((i) => i.id === c.interfaceId)?.default_route_families.includes("ipv4")) ?? choices[0];
  const iface = bundle.snapshot.interfaces.find((i) => i.id === choice.interfaceId);
  const selfIps = new Set(iface?.addresses.filter((a) => a.family === "ipv4").map((a) => a.ip) ?? []);
  const size = 2 ** (32 - choice.prefix);
  const broadcast = choice.network + size - 1;
  const sectionSize = Math.min(size, 256);
  const sections = Array.from({ length: Math.min(size / sectionSize, 64) }, (_, i) => choice.network + i * sectionSize);
  const selfInt = [...selfIps].map(toInt).find((ip) => ip >= choice.network && ip <= broadcast);
  const defaultSection = selfInt !== undefined ? choice.network + Math.floor((selfInt - choice.network) / sectionSize) * sectionSize : choice.network;
  const start = sectionStart !== null && sections.includes(sectionStart) ? sectionStart : defaultSection;

  const gateways = new Map(bundle.snapshot.gateways.filter((g) => g.family === "ipv4").map((g) => [g.ip, g.id]));
  const deviceByIp = new Map<string, { key: string; responded: boolean; observed: boolean }>();
  for (const device of bundle.devices) {
    if (device.interface_id !== choice.interfaceId || !device.in_current_network) continue;
    for (const address of device.addresses) {
      if (address.family !== "ipv4") continue;
      deviceByIp.set(address.ip, {
        key: device.key,
        responded: device.observation_status === "responded_to_ping" && device.last_icmp?.ip === address.ip,
        observed: address.in_neighbor_cache,
      });
    }
  }
  const respondedInJob = new Set(
    discovery?.interface_id === choice.interfaceId ? discovery.results.filter((r) => r.result === "responded").map((r) => r.ip) : [],
  );

  const cells = Array.from({ length: sectionSize }, (_, i) => {
    const value = start + i;
    const ip = toIp(value);
    let state: CellState = "unknown";
    if ((value === choice.network || value === broadcast) && choice.prefix <= 30) state = "reserved";
    else if (selfIps.has(ip)) state = "self";
    else if (gateways.has(ip)) state = "gateway";
    else if (deviceByIp.get(ip)?.responded || respondedInJob.has(ip)) state = "responded";
    else if (deviceByIp.get(ip)?.observed) state = "observed";
    return { ip, state };
  });
  const counts = cells.reduce<Record<CellState, number>>(
    (acc, cell) => ({ ...acc, [cell.state]: acc[cell.state] + 1 }),
    { self: 0, gateway: 0, responded: 0, observed: 0, unknown: 0, reserved: 0 },
  );

  const onCell = (ip: string, state: CellState) => {
    let selection: Selection | null = null;
    if (state === "self") selection = { kind: "interface", id: choice.interfaceId };
    else if (state === "gateway") selection = { kind: "gateway", id: gateways.get(ip) as string };
    else if (deviceByIp.has(ip)) selection = { kind: "device", key: deviceByIp.get(ip)!.key };
    if (selection) select(selection);
  };

  return (
    <section className="subnet-view" aria-label="Subnet view">
      <div className="table-toolbar">
        <h2 className="panel-title">Subnet view</h2>
        <label>
          <span className="small muted">Subnet </span>
          <select value={choice.key} onChange={(e) => { setChoiceKey(e.target.value); setSectionStart(null); }}>
            {choices.map((c) => (
              <option key={c.key} value={c.key}>
                {toIp(c.network)}/{c.prefix} on {c.interfaceId}
              </option>
            ))}
          </select>
        </label>
        {sections.length > 1 ? (
          <label>
            <span className="small muted">Section </span>
            <select value={start} onChange={(e) => setSectionStart(Number(e.target.value))}>
              {sections.map((s) => (
                <option key={s} value={s}>
                  {toIp(s)}/{32 - Math.log2(sectionSize)}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <span className="muted small">
          {counts.self + counts.gateway + counts.responded + counts.observed} of {sectionSize - counts.reserved} addresses observed
        </span>
      </div>
      <p className="muted small table-intro">
        Unknown means not observed, not "free" or "offline". Large subnets are shown one /24 section at a time.
      </p>
      <div className="subnet-grid" role="grid" aria-label={`Addresses ${toIp(start)} to ${toIp(start + sectionSize - 1)}`}>
        {cells.map((cell) => (
          <button
            key={cell.ip}
            type="button"
            className={`subnet-cell cell-${cell.state}`}
            title={`${cell.ip}: ${CELL_LABEL[cell.state]}`}
            aria-label={`${cell.ip}: ${CELL_LABEL[cell.state]}`}
            onClick={() => onCell(cell.ip, cell.state)}
          >
            <span className="cell-octet">{cell.ip.split(".")[3]}</span>
            <span className="cell-glyph" aria-hidden>
              {CELL_GLYPH[cell.state]}
            </span>
          </button>
        ))}
      </div>
      <ul className="subnet-legend">
        {(Object.keys(CELL_LABEL) as CellState[]).map((state) => (
          <li key={state}>
            <span className={`subnet-cell legend-cell cell-${state}`} aria-hidden>
              <span className="cell-glyph">{CELL_GLYPH[state]}</span>
            </span>
            {CELL_LABEL[state]} ({counts[state]})
          </li>
        ))}
      </ul>
    </section>
  );
}
