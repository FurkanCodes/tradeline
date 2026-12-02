import { useCallback, useEffect, useState } from "react";
import { api, errorText } from "./api";
import { AuthScreen } from "./pages/Auth";
import { CatalogPage } from "./pages/Catalog";
import { LeadsPage } from "./pages/Leads";
import { OverviewPage } from "./pages/Overview";
import { ProductsPage } from "./pages/Products";
import { QuotesPage } from "./pages/Quotes";
import { SettingsPage } from "./pages/Settings";
import { StoreOpsPage } from "./pages/StoreOps";
import type { Me, Overview } from "./types";
import { Spinner, go, useApi, useRoute } from "./ui";

const NAV: { path: string; label: string; count?: (c: Record<string, number>) => number }[] = [
  { path: "overview", label: "Overview" },
  { path: "catalog", label: "Catalog", count: (c) => c.catalog_review },
  { path: "quotes", label: "Quotes", count: (c) => c.rfq_review },
  { path: "products", label: "Price list" },
  { path: "leads", label: "Leads", count: (c) => c.leads_review },
  { path: "storeops", label: "Store ops", count: (c) => c.storeops_pending },
  { path: "settings", label: "Settings" },
];

export function App() {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const [bootError, setBootError] = useState<string | null>(null);

  const refreshMe = useCallback(async () => {
    try {
      setMe(await api<Me>("/api/auth/me"));
    } catch (e) {
      if ((e as { status?: number }).status === 401) setMe(null);
      else setBootError(errorText(e));
    }
  }, []);

  useEffect(() => {
    void refreshMe();
    const out = () => setMe(null);
    window.addEventListener("tl:signed-out", out);
    return () => window.removeEventListener("tl:signed-out", out);
  }, [refreshMe]);

  if (bootError) return <div className="boot" role="alert">Can't reach the Tradeline server: {bootError}</div>;
  if (me === undefined) return <div className="boot"><Spinner /> Loading…</div>;
  if (me === null) return <AuthScreen onSignedIn={refreshMe} />;
  return <Shell me={me} onSignOut={() => setMe(null)} />;
}

function Shell({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  const route = useRoute();
  const overview = useApi<Overview>("/api/overview", { pollMs: 10000 });
  const counts = overview.data?.counts ?? {};
  const page = route[0];

  useEffect(() => {
    const t = NAV.find((n) => n.path === page)?.label;
    document.title = t ? `${t} · Tradeline` : "Tradeline";
  }, [page]);

  const signOut = async () => {
    await api("/api/auth/logout", { method: "POST" }).catch(() => {});
    onSignOut();
  };

  const body = (() => {
    switch (page) {
      case "catalog": return <CatalogPage route={route} onChange={overview.reload} />;
      case "quotes": return <QuotesPage route={route} onChange={overview.reload} />;
      case "products": return <ProductsPage />;
      case "leads": return <LeadsPage route={route} />;
      case "storeops": return <StoreOpsPage me={me} onChange={overview.reload} />;
      case "settings": return <SettingsPage me={me} route={route} onChange={overview.reload} />;
      default: return <OverviewPage data={overview.data} error={overview.error} tick={overview.data} />;
    }
  })();

  return (
    <div className="shell">
      <nav className="side" aria-label="Main">
        <a className="brand" href="#/overview" style={{ color: "inherit", textDecoration: "none" }}>
          <img src="/static/favicon.svg" alt="" /> Tradeline
        </a>
        <div className="nav">
          {NAV.map((n) => {
            const c = n.count?.(counts) ?? 0;
            return (
              <a key={n.path} href={`#/${n.path}`} aria-current={page === n.path ? "page" : undefined}>
                {n.label}
                {c > 0 && <span className="count" aria-label={`${c} waiting`}>{c}</span>}
              </a>
            );
          })}
        </div>
        <div className="grow" />
        <div className="who">
          <strong>{me.user.name}</strong>
          {me.user.email}
          <div style={{ marginTop: 8 }}>
            <button className="link" onClick={signOut}>Sign out</button>
          </div>
        </div>
      </nav>
      <main className="main">
        {overview.data && !overview.data.ai_ready && page !== "settings" && (
          <div className="banner" role="note">
            <span>
              <strong>Add your Anthropic API key to start.</strong> Jobs you submit wait in the queue until a key
              is set.
            </span>
            <span className="spacer" />
            <button className="primary" onClick={() => go("settings")}>Add key</button>
          </div>
        )}
        {body}
      </main>
    </div>
  );
}
