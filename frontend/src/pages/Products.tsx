import { useEffect, useState } from "react";
import { api } from "../api";
import { Card, Empty, FileDrop, Loading, PageHead, Spinner, download, money, useAction, useApi } from "../ui";

// Local types for the price-list endpoints (/rfq/products, /rfq/customers).
type PriceBreak = { min_qty: number; unit_price: string };
type ProductRow = {
  sku: string;
  name: string;
  description: string;
  manufacturer: string;
  mpn: string;
  aliases: string[];
  uom: string;
  pack_qty: number;
  list_price: string;
  price_breaks: PriceBreak[];
  stock: number;
  lead_time_days: number;
  attributes: Record<string, string>;
  updated_at: string;
};
type CustomerRow = { key: string; name: string; tier: string; discount_pct: string; contract_prices: number };
type Page<T> = { total: number; items: T[] };
type Skipped = { row: number; reason: string };
type ImportResult = { inserted: number; updated: number; contract_prices?: number; skipped: Skipped[] };
type Workspace = { workspace: { profile: { currency: string } } };

const PAGE = 50;

/** Debounced copy of ``value``: search as you type without a request per keystroke. */
function useDebounced<T>(value: T, ms = 250): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return v;
}

function ImportReport({ result, what }: { result: ImportResult; what: string }) {
  return (
    <div className={`banner${result.skipped.length ? "" : " info"}`} role="status" style={{ marginTop: 12 }}>
      <div>
        <strong>
          {result.inserted} new, {result.updated} updated {what}
          {result.contract_prices !== undefined && `, ${result.contract_prices} contract prices`}
        </strong>
        {result.skipped.length > 0 && (
          <>
            {" "}· {result.skipped.length} row{result.skipped.length === 1 ? "" : "s"} skipped:
            <ul className="issues" style={{ marginTop: 6 }}>
              {result.skipped.slice(0, 20).map((s) => (
                <li key={s.row}>
                  <strong>Row {s.row}: </strong>
                  {s.reason}
                </li>
              ))}
              {result.skipped.length > 20 && <li>…and {result.skipped.length - 20} more</li>}
            </ul>
          </>
        )}
      </div>
    </div>
  );
}

export function ProductsPage() {
  const ws = useApi<Workspace>("/api/workspace");
  const currency = ws.data?.workspace.profile.currency ?? "USD";
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const query = useDebounced(q);
  useEffect(() => setOffset(0), [query]);
  const products = useApi<Page<ProductRow>>(
    `/rfq/products?limit=${PAGE}&offset=${offset}${query.trim() ? `&q=${encodeURIComponent(query.trim())}` : ""}`,
  );
  const customers = useApi<Page<CustomerRow>>("/rfq/customers");
  const { busy, run } = useAction();
  const [productResult, setProductResult] = useState<ImportResult | null>(null);
  const [customerResult, setCustomerResult] = useState<ImportResult | null>(null);

  const importFile = async (kind: "products" | "customers", file: File) => {
    const form = new FormData();
    form.append("file", file, file.name);
    const res = await run(kind, () => api<ImportResult>(`/rfq/${kind}/import`, { form }));
    if (!res) return;
    if (kind === "products") {
      setProductResult(res);
      void products.reload();
    } else {
      setCustomerResult(res);
      void customers.reload();
    }
  };

  const template = async (kind: "products" | "customers") => {
    const csv = await run(`tpl-${kind}`, () => api<string>(`/rfq/${kind}/template.csv`));
    if (csv !== undefined) download(`${kind}-template.csv`, csv);
  };

  const clearAll = async () => {
    const n = products.data?.total ?? 0;
    if (!window.confirm(`Delete all ${n} products from the quoting catalog? Import a price list again to restore them.`)) return;
    const res = await run("clear", () => api<{ deleted: number }>("/rfq/products", { method: "DELETE" }), "Catalog cleared");
    if (res) {
      setProductResult(null);
      void products.reload();
    }
  };

  const total = products.data?.total ?? 0;
  return (
    <div className="stack">
      <PageHead
        title="Products & prices"
        sub="The catalog and price list quotes are built from. Import a CSV export from your ERP or spreadsheet; importing again updates prices and stock by SKU."
      />
      <div className="split">
        <Card
          title="Import price list"
          sub="Columns: SKU, name or description, unit price. Optional: unit, pack size, stock, lead time, brand, part number, price breaks. Other columns are kept as product attributes."
          right={<button className="small" onClick={() => template("products")} disabled={!!busy}>Template</button>}
        >
          <FileDrop accept=".csv,text/csv" label={busy === "products" ? "Importing…" : "Choose CSV"} disabled={!!busy}
                    onFile={(f) => importFile("products", f)} />
          {busy === "products" && <p className="hint"><Spinner /> Importing…</p>}
          {productResult && <ImportReport result={productResult} what="products" />}
        </Card>
        <Card
          title="Import customers"
          sub="Columns: email or domain, company, price tier, discount %. Add SKU and contract price columns (one row per SKU) for customer-specific prices."
          right={<button className="small" onClick={() => template("customers")} disabled={!!busy}>Template</button>}
        >
          <FileDrop accept=".csv,text/csv" label={busy === "customers" ? "Importing…" : "Choose CSV"} disabled={!!busy}
                    onFile={(f) => importFile("customers", f)} />
          {busy === "customers" && <p className="hint"><Spinner /> Importing…</p>}
          {customerResult && <ImportReport result={customerResult} what="customers" />}
        </Card>
      </div>

      <Card
        title="Products"
        sub={products.data ? `${total.toLocaleString()} ${query.trim() ? "matching" : "in the catalog"}` : undefined}
        right={
          <div className="row">
            <input type="text" aria-label="Search products" placeholder="Search SKU, name, brand…" value={q}
                   onChange={(e) => setQ(e.target.value)} style={{ width: 240 }} />
            {!query.trim() && total > 0 && (
              <button className="small danger" onClick={clearAll} disabled={!!busy}>
                {busy === "clear" && <Spinner />} Delete all
              </button>
            )}
          </div>
        }
        flush
      >
        <Loading error={products.error} loading={products.loading && !products.data} />
        {products.data?.items.length === 0 && (
          <Empty title={query.trim() ? "No products match" : "No products yet"}>
            {query.trim() ? "Try a part number or another word." : "Import your price list above to start quoting from it."}
          </Empty>
        )}
        {!!products.data?.items.length && (
          <table>
            <thead>
              <tr>
                <th>SKU</th><th>Product</th><th>Sold as</th><th className="num">Price</th><th className="num">Stock</th>
              </tr>
            </thead>
            <tbody>
              {products.data.items.map((p) => (
                <tr key={p.sku}>
                  <td><code>{p.sku}</code>{p.mpn && <div className="muted small-text">{p.manufacturer} {p.mpn}</div>}</td>
                  <td>
                    {p.name || p.description}
                    {p.name && p.description !== p.name && <div className="muted small-text">{p.description}</div>}
                    {Object.keys(p.attributes).length > 0 && (
                      <div className="muted small-text">
                        {Object.entries(p.attributes).map(([k, v]) => `${k}: ${v}`).join(" · ")}
                      </div>
                    )}
                  </td>
                  <td className="small-text">{p.pack_qty > 1 ? `${p.uom} of ${p.pack_qty}` : p.uom}</td>
                  <td className="num">
                    {money(p.list_price, currency)}
                    {p.price_breaks.length > 0 && (
                      <div className="muted small-text">
                        {p.price_breaks.map((b) => `${b.min_qty}+ ${money(b.unit_price, currency)}`).join(", ")}
                      </div>
                    )}
                  </td>
                  <td className="num">
                    {p.stock}
                    {p.lead_time_days > 0 && <div className="muted small-text">{p.lead_time_days} d lead</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {total > PAGE && (
          <div className="row" style={{ justifyContent: "flex-end", padding: "10px 14px" }}>
            <span className="muted small-text">
              {offset + 1}–{Math.min(offset + PAGE, total)} of {total.toLocaleString()}
            </span>
            <button className="small" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
              Previous
            </button>
            <button className="small" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>
              Next
            </button>
          </div>
        )}
      </Card>

      <Card
        title="Customers"
        sub={customers.data ? `${customers.data.total} accounts. Anyone else is quoted at list price.` : undefined}
        flush
      >
        <Loading error={customers.error} loading={customers.loading && !customers.data} />
        {customers.data?.items.length === 0 && (
          <Empty title="No customer accounts yet">Import customers to give known buyers their tier discount or contract prices.</Empty>
        )}
        {!!customers.data?.items.length && (
          <table>
            <thead>
              <tr><th>Email or domain</th><th>Company</th><th>Tier</th><th className="num">Discount</th><th className="num">Contract prices</th></tr>
            </thead>
            <tbody>
              {customers.data.items.map((c) => (
                <tr key={c.key}>
                  <td><code>{c.key}</code></td>
                  <td>{c.name}</td>
                  <td>{c.tier}</td>
                  <td className="num">{Number(c.discount_pct)}%</td>
                  <td className="num">{c.contract_prices || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}

export default ProductsPage;
