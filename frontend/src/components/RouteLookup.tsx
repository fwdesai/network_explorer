import { Loader2, Route } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api, errorMessage } from "../api/client";
import { familyLabel, formatTime } from "../lib/format";
import { useStore } from "../store";
import { Badge, Field, Note } from "./ui";

export function RouteLookup() {
  const result = useStore((s) => s.routeLookup);
  const setResult = useStore((s) => s.setRouteLookup);
  const select = useStore((s) => s.select);
  const [destination, setDestination] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!destination.trim()) return;
    setLoading(true);
    setError(null);
    try {
      setResult(await api.routeLookup(destination.trim()));
    } catch (e) {
      setResult(null);
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className="route-lookup" aria-label="Route inspector">
      <h2 className="panel-title">Route inspector</h2>
      <p className="muted small">
        Ask macOS which route it would choose for one IP address. This is a kernel routing-table lookup: no packet is sent.
      </p>
      <form className="lookup-form" onSubmit={submit}>
        <label htmlFor="route-destination" className="visually-hidden">
          Destination IP address
        </label>
        <input
          id="route-destination"
          className="mono"
          placeholder="e.g. 198.51.100.8 or 2001:db8::1"
          value={destination}
          onChange={(e) => setDestination(e.target.value)}
          autoComplete="off"
          spellCheck={false}
        />
        <button type="submit" className="button primary" disabled={loading || !destination.trim()}>
          {loading ? <Loader2 aria-hidden size={14} className="spin" /> : <Route aria-hidden size={14} />}
          Look up route
        </button>
      </form>
      {error ? (
        <p className="form-error" role="alert">
          {error}
        </p>
      ) : null}
      {result ? (
        <div className="lookup-result" aria-live="polite">
          <h3>
            {result.status === "ok"
              ? `${result.destination} → ${result.interface_id ?? "unknown interface"}${result.gateway ? ` via ${result.gateway}` : " (on-link)"}`
              : result.status === "no_route"
                ? `No route to ${result.destination}`
                : `Lookup ${result.status === "unsupported" ? "unsupported" : "failed"} for ${result.destination}`}
          </h3>
          <dl>
            <Field label="Looked up">{formatTime(result.looked_up_at)}</Field>
            <Field label="Family">{familyLabel(result.family)}</Field>
            {result.status === "ok" ? (
              <>
                <Field label="Outgoing interface">
                  {result.interface_id ? (
                    <button type="button" className="link-button mono" onClick={() => select({ kind: "interface", id: result.interface_id as string })}>
                      {result.interface_id}
                    </button>
                  ) : (
                    "—"
                  )}
                </Field>
                <Field label="Next hop">
                  {result.gateway ? (
                    <span className="mono">
                      {result.gateway}
                      {result.gateway_scope ? `%${result.gateway_scope}` : ""}
                    </span>
                  ) : (
                    <span>None — destination is on-link</span>
                  )}
                </Field>
                <Field label="Matched destination">
                  <span className="mono">{result.route_cidr ?? result.route_destination ?? "—"}</span>
                </Field>
                <Field label="Source address">
                  {result.source_address ? <span className="mono">{result.source_address}</span> : <Badge>Not reported</Badge>}
                </Field>
                <Field label="Kernel flags">
                  <span className="mono">{result.flags.join(", ") || "—"}</span>
                </Field>
                {result.mtu ? <Field label="MTU">{result.mtu}</Field> : null}
                <Field label="Routing-table row">
                  {result.matched_route_id ? (
                    <button type="button" className="link-button" onClick={() => select({ kind: "route", id: result.matched_route_id as string })}>
                      Show matched row
                    </button>
                  ) : (
                    <span className="muted">No confident match</span>
                  )}
                </Field>
              </>
            ) : null}
          </dl>
          <p className="muted small">{result.match_explanation}</p>
          {result.message ? <p className="muted small">{result.message}</p> : null}
          <Note>{result.note} It is an OS routing decision, not a traceroute and not a reachability test.</Note>
        </div>
      ) : null}
    </section>
  );
}
