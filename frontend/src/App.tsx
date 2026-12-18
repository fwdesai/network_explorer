import { Loader2 } from "lucide-react";
import { useEffect } from "react";
import { DevicesView } from "./components/DevicesView";
import { DiscoveryDialog } from "./components/DiscoveryDialog";
import { Inspector } from "./components/Inspector";
import { InterfaceSidebar } from "./components/InterfaceSidebar";
import { NetworkMap } from "./components/NetworkMap";
import { RouteLookup } from "./components/RouteLookup";
import { RoutingTable } from "./components/RoutingTable";
import { StatusBanner } from "./components/StatusBanner";
import { SubnetView } from "./components/SubnetView";
import { Toolbar } from "./components/Toolbar";
import { useLiveState } from "./hooks/useLiveState";
import { useStore, viewFromHash } from "./store";

export function App() {
  useLiveState();
  const hasData = useStore((s) => s.bundle !== null);
  const view = useStore((s) => s.view);
  const setView = useStore((s) => s.setView);

  useEffect(() => {
    const target = view === "overview" ? window.location.pathname : `#${view}`;
    if (viewFromHash(window.location.hash) !== view || (view === "overview" && window.location.hash)) {
      window.history.replaceState(null, "", target);
    }
  }, [view]);

  useEffect(() => {
    const onHash = () => setView(viewFromHash(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [setView]);

  return (
    <div className="app">
      <Toolbar />
      <StatusBanner />
      {hasData ? (
        <main className={`layout layout-${view}`}>
          {view === "overview" ? (
            <>
              <InterfaceSidebar />
              <div className="map-area">
                <NetworkMap />
              </div>
              <Inspector />
              <div className="bottom-pane">
                <RoutingTable compact />
              </div>
            </>
          ) : null}
          {view === "devices" ? (
            <>
              <DevicesView />
              <Inspector />
            </>
          ) : null}
          {view === "routing" ? (
            <>
              <div className="routing-main">
                <RouteLookup />
                <RoutingTable />
              </div>
              <Inspector />
            </>
          ) : null}
          {view === "subnet" ? (
            <>
              <SubnetView />
              <Inspector />
            </>
          ) : null}
        </main>
      ) : (
        <main className="loading" aria-busy="true">
          <Loader2 aria-hidden className="spin" size={22} />
          <p>Reading this Mac's network state…</p>
        </main>
      )}
      <DiscoveryDialog />
    </div>
  );
}
