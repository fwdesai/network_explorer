import { ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";
import { KIND_LABEL, primaryAddress } from "../lib/format";
import { useHighlights } from "../hooks/useHighlights";
import { useStore } from "../store";
import type { InterfaceInfo } from "../types";
import { Badge, interfaceIcon } from "./ui";

function linkLabel(iface: InterfaceInfo): { text: string; tone: "good" | "neutral" | "warn" } {
  if (!iface.admin_up) return { text: "Down", tone: "neutral" };
  if (iface.link_active === true) return { text: "Active", tone: "good" };
  if (iface.link_active === false) return { text: "Inactive", tone: "neutral" };
  return { text: iface.running ? "Up" : "Up (not running)", tone: "neutral" };
}

function InterfaceCard({ iface, selected, focused }: { iface: InterfaceInfo; selected: boolean; focused: boolean }) {
  const select = useStore((s) => s.select);
  const Icon = interfaceIcon(iface.kind);
  const link = linkLabel(iface);
  const v4 = primaryAddress(iface, "ipv4");
  const v6 = primaryAddress(iface, "ipv6");
  return (
    <li>
      <button
        type="button"
        className={`interface-card${selected ? " selected" : ""}${focused ? " focused" : ""}`}
        aria-pressed={selected}
        aria-label={`${iface.display_name} ${iface.id}`}
        onClick={() => select({ kind: "interface", id: iface.id })}
      >
        <span className="interface-card-head">
          <Icon aria-hidden size={16} />
          <span className="interface-name">{iface.display_name}</span>
          <span className="interface-id mono">{iface.id}</span>
        </span>
        <span className="interface-card-meta">
          <Badge tone={link.tone}>{link.text}</Badge>
          <span className="muted">{KIND_LABEL[iface.kind]}</span>
          {iface.default_route_families.map((family) => (
            <Badge key={family} tone="accent" title="Kernel-selected default route uses this interface">
              Default {family === "ipv4" ? "IPv4" : "IPv6"}
            </Badge>
          ))}
        </span>
        <span className="interface-card-addr mono">{v4 ?? v6 ?? <span className="muted">No routable address</span>}</span>
        {iface.current_mac ? <span className="interface-card-mac mono muted">{iface.current_mac}</span> : null}
      </button>
    </li>
  );
}

export function InterfaceSidebar() {
  const interfaces = useStore((s) => s.bundle?.snapshot.interfaces ?? []);
  const selection = useStore((s) => s.selection);
  const [showOthers, setShowOthers] = useState(false);
  const { focusInterfaceId } = useHighlights();
  const selectedId = selection?.kind === "interface" ? selection.id : null;

  const ordered = [...interfaces].sort(
    (a, b) =>
      b.default_route_families.length - a.default_route_families.length ||
      Number(b.kind === "wifi") - Number(a.kind === "wifi") ||
      a.id.localeCompare(b.id, undefined, { numeric: true }),
  );
  const primary = ordered.filter((i) => i.is_significant);
  const others = ordered.filter((i) => !i.is_significant);

  return (
    <aside className="sidebar" aria-label="Interfaces">
      <h2 className="panel-title">Interfaces</h2>
      {interfaces.length === 0 ? (
        <p className="muted small">No interfaces have been read yet.</p>
      ) : (
        <ul className="interface-list">
          {primary.map((iface) => (
            <InterfaceCard
              key={iface.id}
              iface={iface}
              selected={selectedId === iface.id}
              focused={selectedId !== iface.id && focusInterfaceId === iface.id}
            />
          ))}
        </ul>
      )}
      {others.length > 0 ? (
        <>
          <button
            type="button"
            className="link-button disclosure"
            aria-expanded={showOthers}
            onClick={() => setShowOthers((v) => !v)}
          >
            {showOthers ? <ChevronDown aria-hidden size={14} /> : <ChevronRight aria-hidden size={14} />}
            {showOthers ? "Hide" : "Show"} {others.length} other interface{others.length === 1 ? "" : "s"}
          </button>
          {showOthers ? (
            <ul className="interface-list">
              {others.map((iface) => (
                <InterfaceCard
                  key={iface.id}
                  iface={iface}
                  selected={selectedId === iface.id}
                  focused={selectedId !== iface.id && focusInterfaceId === iface.id}
                />
              ))}
            </ul>
          ) : null}
        </>
      ) : null}
    </aside>
  );
}
