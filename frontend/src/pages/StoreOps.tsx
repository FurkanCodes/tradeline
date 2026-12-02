import { useState, type FormEvent } from "react";
import { api } from "../api";
import type { Me, PendingAction } from "../types";
import { Card, Empty, Loading, PageHead, Spinner, Status, ago, human, money, useAction, useApi, usd } from "../ui";

type Snapshot = {
  stuck: { count: number; orders: { number: number; customer: string; age_hours: number; total: number; fulfillment_status: string }[] };
  low_stock: { count: number; skus: { sku: string; title: string; on_hand: number; days_of_cover: number; stockout_date: string }[] };
  sales: { days: number; orders: number; revenue: number; average_order_value: number; units: number };
};
type Answer = { answer: string; order_ids: number[]; skus: string[]; pending: { action_id: string; action: string }[]; usage: { cost_usd?: number } };

const SUGGESTED = [
  "Which paid orders are stuck, and why might that be?",
  "What will run out in the next two weeks?",
  "How did sales do in the last 30 days?",
  "Put order #1042 on hold: the customer asked us to wait for their PO.",
];

export function StoreOpsPage({ me, onChange }: { me: Me; onChange: () => void }) {
  const snap = useApi<Snapshot>("/storeops/snapshot");
  const pending = useApi<{ pending: PendingAction[]; recent: PendingAction[] }>("/storeops/pending");
  const canApprove = me.scopes.includes("storeops:write");
  const refresh = () => {
    void pending.reload();
    void snap.reload();
    onChange();
  };

  return (
    <div className="stack">
      <PageHead
        title="Store ops"
        sub="Ask about orders and stock in plain English. Claude reads the store through tools. Any change it proposes waits here until a person approves it."
      />
      <Loading error={snap.error} loading={snap.loading && !snap.data} />
      {snap.data && (
        <div className="grid-4">
          <div className="card stat"><div className="n">{money(snap.data.sales.revenue)}</div><div className="l">Revenue, last {snap.data.sales.days} days</div></div>
          <div className="card stat"><div className="n">{snap.data.sales.orders}</div><div className="l">Orders</div></div>
          <div className="card stat"><div className="n">{snap.data.stuck.count}</div><div className="l">Paid orders stuck over 48 h</div></div>
          <div className="card stat"><div className="n">{snap.data.low_stock.count}</div><div className="l">SKUs out of stock within 14 days</div></div>
        </div>
      )}

      <Assistant onAsked={refresh} />

      <PendingList data={pending.data} error={pending.error} loading={pending.loading} canApprove={canApprove} onDecided={refresh} />

      {snap.data && (
        <div className="split">
          <Card title="Stuck orders" flush>
            {snap.data.stuck.orders.length === 0 ? <Empty title="Nothing stuck" /> : (
              <table>
                <thead><tr><th>Order</th><th>Customer</th><th className="num">Age</th><th className="num">Total</th></tr></thead>
                <tbody>
                  {snap.data.stuck.orders.map((o) => (
                    <tr key={o.number}>
                      <td>#{o.number}</td><td>{o.customer}</td>
                      <td className="num">{Math.round(o.age_hours / 24)} d</td><td className="num">{money(o.total)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Card>
          <Card title="Running low" flush>
            {snap.data.low_stock.skus.length === 0 ? <Empty title="Stock looks fine" /> : (
              <table>
                <thead><tr><th>SKU</th><th className="num">On hand</th><th className="num">Runs out</th></tr></thead>
                <tbody>
                  {snap.data.low_stock.skus.map((s) => (
                    <tr key={s.sku}>
                      <td><code>{s.sku}</code><div className="muted small-text">{s.title}</div></td>
                      <td className="num">{s.on_hand}</td>
                      <td className="num">{s.days_of_cover} d<div className="muted small-text">{s.stockout_date}</div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Card>
        </div>
      )}
    </div>
  );
}

function Assistant({ onAsked }: { onAsked: () => void }) {
  const [question, setQuestion] = useState("");
  const [history, setHistory] = useState<{ q: string; a: Answer }[]>([]);
  const { busy, run } = useAction();
  const ask = async (q: string) => {
    if (!q.trim()) return;
    const a = await run("ask", () => api<Answer>("/storeops/ask", { json: { question: q } }));
    if (a) {
      setHistory((h) => [{ q, a }, ...h].slice(0, 5));
      setQuestion("");
      if (a.pending.length) onAsked();
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void ask(question);
  };
  return (
    <Card title="Ask the assistant">
      <form onSubmit={submit} className="row" style={{ alignItems: "flex-start", flexWrap: "nowrap" }}>
        <label htmlFor="q" className="sr-only">Question</label>
        <input id="q" type="text" placeholder="Which orders are stuck?" value={question} maxLength={2000}
               onChange={(e) => setQuestion(e.target.value)} disabled={busy === "ask"} />
        <button className="primary" disabled={busy === "ask" || !question.trim()}>
          {busy === "ask" && <Spinner />} Ask
        </button>
      </form>
      <div className="chips" style={{ marginTop: 10 }}>
        {SUGGESTED.map((s) => (
          <button key={s} type="button" disabled={busy === "ask"} onClick={() => { setQuestion(s); void ask(s); }}>{s}</button>
        ))}
      </div>
      {busy === "ask" && <p className="muted" style={{ marginTop: 14 }}><Spinner /> Claude is checking the store…</p>}
      {history.map(({ q, a }, i) => (
        <div key={i} style={{ marginTop: 16, paddingTop: 14, borderTop: "1px solid var(--line)" }}>
          <p className="muted small-text" style={{ marginBottom: 4 }}>{q}</p>
          <p className="answer">{a.answer}</p>
          <p className="hint">
            {a.pending.length > 0 && <strong>{a.pending.length} change{a.pending.length > 1 ? "s" : ""} waiting for approval below. </strong>}
            Claude cost {usd(a.usage.cost_usd)}
          </p>
        </div>
      ))}
    </Card>
  );
}

function PendingList(props: {
  data: { pending: PendingAction[]; recent: PendingAction[] } | null;
  error: string | null;
  loading: boolean;
  canApprove: boolean;
  onDecided: () => void;
}) {
  const { busy, run } = useAction();
  const decide = async (a: PendingAction, decision: "approve" | "reject") => {
    const done = decision === "approve" ? "Change made" : "Change rejected";
    if (await run(`${decision}${a.id}`, () => api(`/storeops/pending/${a.id}/${decision}`, { method: "POST" }), done)) {
      props.onDecided();
    }
  };
  const pending = props.data?.pending ?? [];
  return (
    <Card title="Waiting for approval" sub="Nothing in the store changes until someone approves it here." flush>
      <Loading error={props.error} loading={props.loading && !props.data} />
      {props.data && pending.length === 0 && <Empty title="Nothing waiting" />}
      {pending.map((a) => (
        <div key={a.id} className="row" style={{ padding: "12px 16px", borderBottom: "1px solid var(--line)", flexWrap: "nowrap" }}>
          <div style={{ flex: 1 }}>
            <p><strong>{human(a.action)}</strong></p>
            <p>{a.preview}</p>
            <p className="muted small-text">Asked by {a.requested_by} {ago(a.created_at)}</p>
          </div>
          {props.canApprove ? (
            <>
              <button className="danger" disabled={!!busy} onClick={() => decide(a, "reject")}>Reject</button>
              <button className="approve" disabled={!!busy} onClick={() => decide(a, "approve")}>
                {busy === `approve${a.id}` && <Spinner />} Approve
              </button>
            </>
          ) : (
            <span className="muted small-text">You can't approve changes</span>
          )}
        </div>
      ))}
      {!!props.data?.recent.length && (
        <details style={{ padding: "10px 16px" }}>
          <summary className="muted small-text" style={{ cursor: "pointer" }}>Recent decisions</summary>
          <table style={{ marginTop: 8 }}>
            <tbody>
              {props.data.recent.map((a) => (
                <tr key={a.id}>
                  <td className="small-text">{a.preview}</td>
                  <td><Status value={a.status} /></td>
                  <td className="muted small-text">{a.decided_by} {ago(a.decided_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </Card>
  );
}
