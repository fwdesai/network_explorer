import { Loader2, Play, Radar, Square, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../api/client";
import { useStore } from "../store";
import type { DiscoveryJob, EligibleSubnetsResponse } from "../types";
import { Badge, Note } from "./ui";

function isActive(job: DiscoveryJob | null): boolean {
  return job !== null && (job.state === "idle" || job.state === "running");
}

export function DiscoveryDialog() {
  const open = useStore((s) => s.discoveryDialogOpen);
  const setOpen = useStore((s) => s.setDiscoveryDialogOpen);
  const job = useStore((s) => s.discovery);
  const applyDiscovery = useStore((s) => s.applyDiscovery);
  const setView = useStore((s) => s.setView);
  const isDemo = useStore((s) => s.bundle?.snapshot.is_demo ?? false);
  const [eligible, setEligible] = useState<EligibleSubnetsResponse | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [subnetKey, setSubnetKey] = useState<string | null>(null);
  const [target, setTarget] = useState<string | null>(null);
  const [custom, setCustom] = useState("");
  const [starting, setStarting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const active = isActive(job);

  useEffect(() => {
    if (!open) return;
    headingRef.current?.focus();
    setLoadError(null);
    setActionError(null);
    api
      .eligibleSubnets()
      .then((response) => {
        setEligible(response);
        const first = response.subnets[0];
        if (first) {
          setSubnetKey((current) => current ?? `${first.interface_id}|${first.network}`);
          setTarget((current) => current ?? first.targets[0]?.cidr ?? null);
        }
      })
      .catch((error) => setLoadError(errorMessage(error)));
  }, [open]);

  // Progress normally arrives over the WebSocket; polling keeps it accurate if that drops.
  useEffect(() => {
    if (!open || !job || !isActive(job)) return;
    const timer = setInterval(() => {
      api.discoveryJob(job.id).then(applyDiscovery).catch(() => undefined);
    }, 1500);
    return () => clearInterval(timer);
  }, [open, job, applyDiscovery]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, setOpen]);

  if (!open) return null;

  const subnet = eligible?.subnets.find((s) => `${s.interface_id}|${s.network}` === subnetKey) ?? eligible?.subnets[0];
  const option = subnet?.targets.find((t) => t.cidr === target);
  const chosenCidr = custom.trim() || option?.cidr || "";

  const start = async () => {
    if (!subnet || !chosenCidr) return;
    setStarting(true);
    setActionError(null);
    try {
      applyDiscovery(await api.startDiscovery(subnet.interface_id, chosenCidr));
    } catch (error) {
      setActionError(errorMessage(error));
    } finally {
      setStarting(false);
    }
  };

  const cancel = async () => {
    if (!job) return;
    setActionError(null);
    try {
      applyDiscovery(await api.cancelDiscovery(job.id));
    } catch (error) {
      setActionError(errorMessage(error));
    }
  };

  const progress = job && job.total ? Math.round((job.completed / job.total) * 100) : 0;

  return (
    <div className="dialog-backdrop" role="presentation" onMouseDown={(e) => e.target === e.currentTarget && setOpen(false)}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="discovery-title">
        <header className="dialog-header">
          <Radar aria-hidden size={18} />
          <h2 id="discovery-title" ref={headingRef} tabIndex={-1}>
            Discover local devices
          </h2>
          {isDemo || job?.is_simulated ? <Badge tone="demo">Simulated — no packets are sent</Badge> : null}
          <button type="button" className="icon-button" aria-label="Close" onClick={() => setOpen(false)}>
            <X size={16} aria-hidden />
          </button>
        </header>
        <div className="dialog-body">
          <p>
            Sends <strong>one ICMP echo (ping)</strong> to each address in a range you choose, at most{" "}
            {job?.limits.rate_per_second ?? 20} per second and {job?.limits.concurrency ?? 8} at a time. Only private
            (RFC 1918), directly connected IPv4 subnets of up to {eligible?.max_addresses ?? 256} addresses are allowed, and the
            server re-checks this before and during the scan. Use it only on networks you are authorized to inspect.
          </p>

          {!active ? (
            <>
              {loadError ? <p className="form-error" role="alert">{loadError}</p> : null}
              {!eligible && !loadError ? (
                <p className="muted">
                  <Loader2 size={14} className="spin" aria-hidden /> Checking which subnets are eligible…
                </p>
              ) : null}
              {eligible && eligible.subnets.length === 0 ? (
                <Note tone="warn">
                  No eligible subnet. Discovery needs an active, non-tunnel interface with a private IPv4 address and an on-link
                  route.
                </Note>
              ) : null}
              {eligible && eligible.subnets.length > 0 && subnet ? (
                <fieldset className="discovery-form">
                  <legend>Target range</legend>
                  {eligible.subnets.length > 1 ? (
                    <label className="block">
                      Interface and subnet
                      <select
                        value={`${subnet.interface_id}|${subnet.network}`}
                        onChange={(e) => {
                          const next = eligible.subnets.find((s) => `${s.interface_id}|${s.network}` === e.target.value);
                          setSubnetKey(e.target.value);
                          setTarget(next?.targets[0]?.cidr ?? null);
                        }}
                      >
                        {eligible.subnets.map((s) => (
                          <option key={`${s.interface_id}|${s.network}`} value={`${s.interface_id}|${s.network}`}>
                            {s.interface_display_name} ({s.interface_id}) — {s.network}
                          </option>
                        ))}
                      </select>
                    </label>
                  ) : (
                    <p className="small">
                      {subnet.interface_display_name} (<span className="mono">{subnet.interface_id}</span>) — connected subnet{" "}
                      <span className="mono">{subnet.network}</span> ({subnet.address_count} addresses)
                    </p>
                  )}
                  {!subnet.within_limit ? (
                    <p className="small muted">This subnet is larger than {eligible.max_addresses} addresses, so choose one section:</p>
                  ) : null}
                  <div className="radio-list">
                    {subnet.targets.map((t) => (
                      <label key={t.cidr} className="radio">
                        <input type="radio" name="discovery-target" checked={!custom && target === t.cidr} onChange={() => { setTarget(t.cidr); setCustom(""); }} />
                        <span className="mono">{t.label}</span> <span className="muted small">— {t.probe_count} addresses to probe</span>
                      </label>
                    ))}
                  </div>
                  <label className="block small">
                    Or enter a smaller range inside {subnet.network} (CIDR)
                    <input className="mono" value={custom} placeholder="e.g. a /26 or /28" onChange={(e) => setCustom(e.target.value)} />
                  </label>
                  <p className="summary">
                    Range <span className="mono">{chosenCidr || "—"}</span>
                    {!custom && option ? ` — about ${option.probe_count} addresses will be probed.` : " — validated by the server."}
                  </p>
                </fieldset>
              ) : null}
              {eligible?.ineligible.length ? (
                <details className="small">
                  <summary>Why some interfaces are not listed</summary>
                  <ul>
                    {eligible.ineligible.map((n) => (
                      <li key={`${n.interface_id}-${n.reason}`}>
                        <span className="mono">{n.interface_id}</span>: {n.reason}
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </>
          ) : null}

          {job ? (
            <div className="job-status" aria-live="polite">
              <div className="job-line">
                <strong>
                  {job.state === "running" || job.state === "idle"
                    ? "Scanning"
                    : job.state === "completed"
                      ? "Completed"
                      : job.state === "cancelled"
                        ? "Cancelled"
                        : "Failed"}
                </strong>{" "}
                <span className="mono">{job.cidr}</span> on <span className="mono">{job.interface_id}</span>
              </div>
              <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={job.total} aria-valuenow={job.completed} aria-label="Discovery progress">
                <div className="progress-bar" style={{ width: `${progress}%` }} />
              </div>
              <div className="job-counts small">
                {job.completed} of {job.total} probed · <strong>{job.responded}</strong> responded · {job.did_not_respond} no response
                {job.errors ? ` · ${job.errors} errors` : ""}
                {job.not_attempted && !active ? ` · ${job.not_attempted} not attempted` : ""}
              </div>
              {job.cancel_reason ? <p className="small muted">{job.cancel_reason}</p> : null}
              {job.error_summary.length ? (
                <details className="small">
                  <summary>Probe errors</summary>
                  <ul>
                    {job.error_summary.map((e) => (
                      <li key={e}>{e}</li>
                    ))}
                  </ul>
                </details>
              ) : null}
              {!active ? (
                <p className="small muted">"No response" is not a claim that a host is offline; many devices ignore ping.</p>
              ) : null}
            </div>
          ) : null}
          {actionError ? (
            <p className="form-error" role="alert">
              {actionError}
            </p>
          ) : null}
        </div>
        <footer className="dialog-footer">
          {active ? (
            <button type="button" className="button danger" onClick={cancel}>
              <Square aria-hidden size={14} /> Cancel scan
            </button>
          ) : (
            <>
              {job && job.state !== "failed" ? (
                <button type="button" className="button" onClick={() => { setView("devices"); setOpen(false); }}>
                  View devices
                </button>
              ) : null}
              <button type="button" className="button primary" disabled={!chosenCidr || !subnet || starting} onClick={start}>
                {starting ? <Loader2 aria-hidden size={14} className="spin" /> : <Play aria-hidden size={14} />}
                Start discovery
              </button>
            </>
          )}
        </footer>
      </div>
    </div>
  );
}
