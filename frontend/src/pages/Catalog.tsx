import { useCallback, useMemo, useState } from "react";
import { api } from "../api";
import type { CatalogJob, Product } from "../types";
import {
  Card, Empty, FileDrop, Highlight, Loading, PageHead, Spinner, Status, ago, download, go, human, useAction,
  useApi, useToast, usd,
} from "../ui";

// Local types for the endpoints only this page uses.
type WorkspaceInfo = { workspace: { product_types: { key: string; label: string }[] } };
type JobProduct = Product & { shopify_product_id?: string | null };
type PublishItem = {
  product_id: number;
  supplier_sku: string;
  status: "published" | "already_published" | "failed";
  shopify_product_id?: string;
  admin_url?: string;
  error?: string;
  warning?: string;
};
type PublishResult = {
  shop: string;
  published: number;
  failed: number;
  already_published: number;
  remaining: number;
  results: PublishItem[];
};

/** Product type key -> the label the company gave it in Settings (falls back to the key). */
function useCategoryLabel(): (key: string | null | undefined) => string {
  const ws = useApi<WorkspaceInfo>("/api/workspace");
  const labels = useMemo(
    () => new Map((ws.data?.workspace.product_types ?? []).map((t) => [t.key, t.label] as const)),
    [ws.data],
  );
  return useCallback((key) => (key ? labels.get(key) ?? human(key) : "—"), [labels]);
}

export function CatalogPage({ route, onChange }: { route: string[]; onChange: () => void }) {
  if (route[1] === "job" && route[2]) return <JobView jobId={route[2]} onChange={onChange} />;
  return <CatalogHome onChange={onChange} />;
}

const busyJob = (jobs: CatalogJob[]) => jobs.some((j) => j.status === "queued" || j.status === "running");

function CatalogHome({ onChange }: { onChange: () => void }) {
  const jobs = useApi<CatalogJob[]>("/catalog/jobs", { pollMs: 2500, shouldPoll: busyJob });
  const review = useApi<Product[]>("/catalog/review?limit=50", {
    pollMs: 4000, shouldPoll: () => !!jobs.data && busyJob(jobs.data),
  });
  const { busy, run } = useAction();
  const categoryLabel = useCategoryLabel();

  const upload = async (file: Blob, name: string) => {
    const form = new FormData();
    form.append("file", file, name);
    const res = await run("upload", () => api<{ rows: number }>("/catalog/jobs", { form }));
    if (res) {
      void jobs.reload();
      onChange();
    }
  };
  const sample = async () => {
    const csv = await run("sample", () => api<string>("/api/samples/catalog.csv"));
    if (csv) await upload(new Blob([csv], { type: "text/csv" }), "sample-supplier-feed.csv");
  };
  const decided = () => {
    void review.reload();
    void jobs.reload();
    onChange();
  };

  return (
    <div className="stack">
      <PageHead
        title="Catalog enrichment"
        sub="Upload a supplier feed. Claude classifies each row, pulls out specs with a quote from the supplier text as proof, and writes the product copy. Rows it can't fully verify come to you."
      />
      <div className="split">
        <Card title="New feed" sub="CSV with a SKU column. Title, description and any spec columns help.">
          <FileDrop accept=".csv,text/csv" label="Choose CSV" disabled={!!busy} onFile={(f) => upload(f, f.name)} />
          <div className="row" style={{ marginTop: 12 }}>
            <span className="muted small-text">No feed handy?</span>
            <button className="small" onClick={sample} disabled={!!busy}>
              {busy === "sample" && <Spinner />} Run the 10-row sample feed
            </button>
          </div>
        </Card>
        <Card title="Feeds" flush>
          <Loading error={jobs.error} loading={jobs.loading && !jobs.data} />
          {jobs.data?.length === 0 && <Empty title="No feeds yet">Upload one, or try the sample.</Empty>}
          {!!jobs.data?.length && (
            <table>
              <thead>
                <tr><th>File</th><th>Progress</th><th className="num">Approved</th><th className="num">Review</th></tr>
              </thead>
              <tbody>
                {jobs.data.slice(0, 8).map((j) => (
                  <tr key={j.id} className="click" onClick={() => go(`catalog/job/${j.id}`)}>
                    <td>
                      <a href={`#/catalog/job/${j.id}`}>{j.source_name}</a>
                      <div className="muted small-text">{ago(j.created_at)}</div>
                    </td>
                    <td>
                      {j.status === "done" || j.status === "failed" ? (
                        <Status value={j.status} />
                      ) : (
                        <div className="row" style={{ flexWrap: "nowrap" }}>
                          <div className="progress" aria-label={`${j.rows_done} of ${j.rows_total} rows`}>
                            <span style={{ width: `${(100 * j.rows_done) / Math.max(1, j.rows_total)}%` }} />
                          </div>
                          <span className="small-text muted">{j.rows_done}/{j.rows_total}</span>
                        </div>
                      )}
                    </td>
                    <td className="num">{j.by_status.approved ?? 0}</td>
                    <td className="num">{j.by_status.needs_review ?? 0}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      </div>

      <h2 style={{ marginTop: 8 }}>
        Waiting for review {review.data && review.data.length > 0 && <span className="muted">({review.data.length})</span>}
      </h2>
      <Loading error={review.error} loading={review.loading && !review.data} />
      {review.data?.length === 0 && (
        <Card><Empty title="Nothing to review">Products Claude couldn't fully verify will show up here.</Empty></Card>
      )}
      {review.data?.map((p) => <ReviewCard key={p.id} product={p} categoryLabel={categoryLabel} onDecided={decided} />)}
    </div>
  );
}

function sourceText(src: Record<string, unknown>): { title: string; rest: [string, string][] } {
  const entries = Object.entries(src).filter(([k, v]) => k !== "extra" && v !== null && v !== "" && k !== "supplier_sku");
  const extra = (src.extra && typeof src.extra === "object" ? Object.entries(src.extra as object) : []) as [string, unknown][];
  const title = String(src.title ?? "");
  const rest = [...entries.filter(([k]) => k !== "title"), ...extra].map(([k, v]) => [k, String(v)] as [string, string]);
  return { title, rest };
}

function ReviewCard({ product, categoryLabel, onDecided }: {
  product: Product;
  categoryLabel: (key: string | null | undefined) => string;
  onDecided?: () => void;
}) {
  const { busy, run } = useAction();
  const e = product.enrichment;
  const quotes = e?.attributes.map((a) => a.evidence) ?? [];
  const src = sourceText(product.source);
  const decide = async (decision: "approve" | "reject") => {
    const done = decision === "approve" ? "Approved" : "Rejected";
    if (await run(decision, () => api(`/catalog/review/${product.id}?decision=${decision}`, { method: "POST" }), `${done} ${product.supplier_sku}`)) {
      onDecided?.();
    }
  };
  return (
    <section className="card">
      <div className="hd">
        <code>{product.supplier_sku}</code>
        {e?.category ? <span className="pill">{categoryLabel(e.category)}</span> : <span className="pill bad">No category</span>}
        {e && <span className="muted small-text">confidence {Math.round(e.confidence * 100)}%</span>}
        <span className="spacer" />
        {product.status && <Status value={product.status} />}
      </div>
      <div className="review">
        <div>
          <div className="label">Supplier data</div>
          <p style={{ fontWeight: 600, marginBottom: 6 }}><Highlight text={src.title} quotes={quotes} /></p>
          {src.rest.map(([k, v]) => (
            <p key={k} className="source" style={{ marginBottom: 6 }}>
              <span className="muted">{human(k)}: </span>
              <Highlight text={v} quotes={quotes} />
            </p>
          ))}
          {product.issues.length > 0 && (
            <div className="reasons" style={{ marginTop: 12 }}>
              <h3 style={{ marginBottom: 4 }}>Why it needs a person</h3>
              <ul className="issues">
                {product.issues.map((i) => <li key={i}>{i}</li>)}
                {e?.ambiguities.map((a) => <li key={a}>{a}</li>)}
              </ul>
            </div>
          )}
        </div>
        <div>
          <div className="label">Claude's product page</div>
          {e ? (
            <>
              <p style={{ fontWeight: 600 }}>{e.title}</p>
              <ul style={{ margin: "6px 0 10px", paddingLeft: 18 }}>
                {e.bullets.map((b) => <li key={b}>{b}</li>)}
              </ul>
              {e.attributes.length > 0 && (
                <table className="attrs">
                  <thead><tr><th>Spec</th><th>Value</th><th>Supplier's words</th></tr></thead>
                  <tbody>
                    {e.attributes.map((a) => (
                      <tr key={a.name}>
                        <td>{human(a.name)}</td>
                        <td>{a.value}</td>
                        <td className="ev">“{a.evidence}”</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </>
          ) : (
            <p className="muted">Claude didn't return a product for this row.</p>
          )}
        </div>
      </div>
      {product.status === "needs_review" || product.status === undefined ? (
        <div className="actions">
          <button className="danger" disabled={!!busy} onClick={() => decide("reject")}>
            {busy === "reject" && <Spinner />} Reject
          </button>
          <button className="approve" disabled={!!busy || !e} onClick={() => decide("approve")}>
            {busy === "approve" && <Spinner />} Approve
          </button>
        </div>
      ) : null}
    </section>
  );
}

function JobView({ jobId, onChange }: { jobId: string; onChange: () => void }) {
  const job = useApi<CatalogJob>(`/catalog/jobs/${jobId}`, {
    pollMs: 2500, shouldPoll: (j) => j.status === "queued" || j.status === "running",
  });
  const products = useApi<JobProduct[]>(`/catalog/products?job_id=${jobId}`, {
    pollMs: 2500, shouldPoll: () => !job.data || job.data.status === "queued" || job.data.status === "running",
  });
  const [filter, setFilter] = useState<"all" | "needs_review" | "approved" | "rejected">("all");
  const [open, setOpen] = useState<number | null>(null);
  const { busy, run } = useAction();
  const toast = useToast();
  const categoryLabel = useCategoryLabel();
  const [published, setPublished] = useState<PublishResult | null>(null);
  const exportCsv = async () => {
    const csv = await run("export", () => api<string>(`/catalog/jobs/${jobId}/export/shopify.csv`));
    if (csv !== undefined) download(`${job.data?.source_name.replace(/\.csv$/i, "") ?? "catalog"}-shopify.csv`, csv);
  };
  const toPublish = (products.data ?? []).filter((p) => p.status === "approved" && !p.shopify_product_id).length;
  const publishShopify = async () => {
    const res = await run("publish", () =>
      api<PublishResult>(`/catalog/jobs/${jobId}/publish/shopify`, { method: "POST" }));
    if (!res) return;
    setPublished(res);
    const parts = [`${res.published} created as drafts in ${res.shop}`];
    if (res.failed) parts.push(`${res.failed} failed`);
    if (res.remaining) parts.push(`${res.remaining} left: publish again to continue`);
    toast(parts.join(", "), res.failed > 0);
    void products.reload();
  };
  const list = (products.data ?? []).filter((p) => filter === "all" || p.status === filter);
  const counts = job.data?.by_status ?? {};
  return (
    <div className="stack">
      <PageHead
        title={job.data?.source_name ?? "Feed"}
        sub={<a href="#/catalog">← All feeds</a>}
        right={
          <div className="row">
            <button onClick={exportCsv} disabled={!!busy || !counts.approved}>
              {busy === "export" && <Spinner />} Export approved for Shopify
            </button>
            <button className="primary" onClick={publishShopify} disabled={!!busy || toPublish === 0}
                    title={toPublish === 0 ? "No approved products waiting to be published" : undefined}>
              {busy === "publish" && <Spinner />} Publish approved to Shopify{toPublish > 0 ? ` (${toPublish})` : ""}
            </button>
          </div>
        }
      />
      <Loading error={job.error} loading={job.loading && !job.data} />
      {job.data && (
        <div className="grid-4">
          <div className="card stat"><div className="n">{job.data.rows_done}/{job.data.rows_total}</div><div className="l">Rows processed</div></div>
          <div className="card stat"><div className="n">{counts.approved ?? 0}</div><div className="l">Approved</div></div>
          <div className="card stat"><div className="n">{counts.needs_review ?? 0}</div><div className="l">Needs review</div></div>
          <div className="card stat"><div className="n">{usd(job.data.usage?.cost_usd)}</div><div className="l">Claude cost</div></div>
        </div>
      )}
      {job.data?.error && <div className="banner" role="alert">This feed failed: {job.data.error}</div>}
      {published && published.results.some((r) => r.status === "failed" || r.warning) && (
        <Card title="Shopify publish problems" sub="Fix the cause and publish again: products already created are skipped."
              right={<button className="small" onClick={() => setPublished(null)}>Dismiss</button>}>
          <ul className="issues">
            {published.results.filter((r) => r.status === "failed" || r.warning).map((r) => (
              <li key={r.product_id}><code>{r.supplier_sku}</code>: {r.error ?? r.warning}</li>
            ))}
          </ul>
        </Card>
      )}
      <div className="row" role="tablist">
        {(["all", "needs_review", "approved", "rejected"] as const).map((f) => (
          <button key={f} role="tab" aria-selected={filter === f} className={`small${filter === f ? " primary" : ""}`}
                  onClick={() => setFilter(f)}>
            {f === "all" ? "All" : human(f)}
          </button>
        ))}
      </div>
      <Card flush>
        {list.length === 0 ? (
          <Empty title={products.data?.length ? "None in this filter" : "Waiting for the first rows…"} />
        ) : (
          <table>
            <thead><tr><th>SKU</th><th>Title</th><th>Category</th><th>Status</th><th>Shopify</th></tr></thead>
            <tbody>
              {list.map((p) => (
                <tr key={p.id} className="click" onClick={() => setOpen(open === p.id ? null : p.id)}>
                  <td><code>{p.supplier_sku}</code></td>
                  <td>{p.enrichment?.title ?? <span className="muted">—</span>}</td>
                  <td>{categoryLabel(p.enrichment?.category)}</td>
                  <td><Status value={p.status} /></td>
                  <td>{p.shopify_product_id ? <span className="pill">On Shopify</span> : <span className="muted">—</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      {open !== null && products.data?.find((p) => p.id === open) && (
        <ReviewCard
          product={products.data.find((p) => p.id === open)!}
          categoryLabel={categoryLabel}
          onDecided={() => {
            void products.reload();
            void job.reload();
            onChange();
          }}
        />
      )}
    </div>
  );
}
