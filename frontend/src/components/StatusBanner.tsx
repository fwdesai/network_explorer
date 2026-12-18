import { TriangleAlert, WifiOff } from "lucide-react";
import { useState } from "react";
import { useStore } from "../store";

export function StatusBanner() {
  const connection = useStore((s) => s.connection);
  const bundle = useStore((s) => s.bundle);
  const [expanded, setExpanded] = useState(false);
  const warnings = (bundle?.snapshot.warnings ?? []).filter((w) => w.severity !== "info");

  return (
    <div className="banners">
      {connection === "closed" ? (
        <div className="banner banner-bad" role="alert">
          <WifiOff aria-hidden size={16} />
          {bundle
            ? "Disconnected from the local backend. Reconnecting… The data shown may be out of date."
            : "Cannot reach the Network Explorer backend. Is ./scripts/start.sh still running?"}
        </div>
      ) : null}
      {warnings.length ? (
        <div className={`banner ${warnings.some((w) => w.severity === "error") ? "banner-bad" : "banner-warn"}`} role="status">
          <TriangleAlert aria-hidden size={16} />
          <span>
            {warnings[0].message}
            {warnings.length > 1 ? (
              <>
                {" "}
                <button type="button" className="link-button" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>
                  {expanded ? "Show less" : `+${warnings.length - 1} more`}
                </button>
              </>
            ) : null}
          </span>
          {expanded ? (
            <ul className="banner-list">
              {warnings.slice(1).map((w) => (
                <li key={w.code}>{w.message}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
