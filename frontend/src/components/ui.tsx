import {
  Antenna,
  Cable,
  CircleDot,
  EthernetPort,
  Laptop,
  Layers,
  Network,
  RotateCcw,
  Router,
  Shield,
  Wifi,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";
import { STATUS_LABEL } from "../lib/format";
import type { DataStatus, InterfaceInfo } from "../types";

export function interfaceIcon(kind: InterfaceInfo["kind"]): LucideIcon {
  switch (kind) {
    case "wifi":
      return Wifi;
    case "ethernet":
      return EthernetPort;
    case "tunnel":
      return Shield;
    case "loopback":
      return RotateCcw;
    case "virtual":
      return Layers;
    default:
      return Cable;
  }
}

export const NODE_ICONS: Record<string, LucideIcon> = {
  host: Laptop,
  gateway: Router,
  access_point: Antenna,
  device: CircleDot,
  device_group: Layers,
  interface: Network,
};

export function Badge({ children, tone = "neutral", title }: { children: ReactNode; tone?: Tone; title?: string }) {
  return (
    <span className={`badge badge-${tone}`} title={title}>
      {children}
    </span>
  );
}

export type Tone = "neutral" | "good" | "warn" | "bad" | "info" | "accent" | "demo";

const STATUS_TONE: Record<DataStatus, Tone> = {
  available: "good",
  unavailable: "neutral",
  permission_required: "warn",
  not_applicable: "neutral",
  error: "bad",
};

/** Renders a value, or an explicit status when the value is missing. Never invents a value. */
export function StatusValue({
  value,
  status,
  missingLabel,
  help,
  mono = false,
}: {
  value: ReactNode | null | undefined;
  status: DataStatus;
  missingLabel?: string;
  help?: string;
  mono?: boolean;
}) {
  if (value !== null && value !== undefined && value !== "" && status === "available") {
    return <span className={mono ? "mono" : undefined}>{value}</span>;
  }
  return (
    <span className="status-value">
      <Badge tone={STATUS_TONE[status]} title={help}>
        {missingLabel ?? STATUS_LABEL[status]}
      </Badge>
      {help ? <span className="field-help">{help}</span> : null}
    </span>
  );
}

export function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <div className="field">
      <dt title={hint}>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export function Section({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="inspector-section">
      <header>
        <h3>{title}</h3>
        {actions}
      </header>
      {children}
    </section>
  );
}

export function Note({ children, tone = "info" }: { children: ReactNode; tone?: "info" | "warn" }) {
  return <p className={`note note-${tone}`}>{children}</p>;
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty-state" role="status">
      <strong>{title}</strong>
      {children ? <p>{children}</p> : null}
    </div>
  );
}
