import { useState, type FormEvent } from "react";
import { api } from "../api";
import type { RfqDetail, RfqRow } from "../types";
import { Card, Empty, Loading, PageHead, Spinner, Status, ago, go, human, money, useAction, useApi, useToast, usd } from "../ui";

type Sample = { id: string; sender: string; subject: string; body: string };
// Fields this page reads that the shared types don't declare yet.
type Sent = { to_addr: string; subject: string; body: string; message_id: string; sent_by: string; at: string };
type Detail = RfqDetail & { sent: Sent | null; reply_subject: string; message_id: string | null; created_by: string };
type Row = RfqRow & { sent_at?: string | null; created_by?: string };

export function QuotesPage({ route, onChange }: { route: string[]; onChange: () => void }) {
  if (route[1]) return <QuoteView id={route[1]} onChange={onChange} />;
  return <QuotesHome onChange={onChange} />;
}

const inFlight = (rows: Row[]) => rows.some((r) => r.status === "queued" || r.status === "processing");

function QuotesHome({ onChange }: { onChange: () => void }) {
  const rows = useApi<Row[]>("/rfq", { pollMs: 2500, shouldPoll: inFlight });
  const samples = useApi<Sample[]>("/api/samples/rfq");
  const [form, setForm] = useState({ sender: "", subject: "", body: "" });
  const { busy, run } = useAction();
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const res = await run("send", () => api<{ rfq_id: string; duplicate: boolean }>("/rfq", { json: form }));
    if (res) {
      setForm({ sender: "", subject: "", body: "" });
      onChange();
      go(`quotes/${res.rfq_id}`);
    }
  };

  return (
    <div className="stack">
      <PageHead
        title="RFQ to quote"
        sub="Paste a request-for-quote email. Claude reads it and finds each part in the catalog. Prices, pack sizes and discounts are calculated in code, and you approve the quote and draft reply before anything is sent."
      />
      <div className="split">
        <Card
          title="New request"
          right={
            samples.data && (
              <select
                aria-label="Fill with a sample email"
                value=""
                style={{ width: "auto" }}
                onChange={(e) => {
                  const s = samples.data?.find((x) => x.id === e.target.value);
                  if (s) setForm({ sender: s.sender, subject: s.subject, body: s.body });
                }}
              >
                <option value="">Use a sample email…</option>
                {samples.data.map((s) => <option key={s.id} value={s.id}>{human(s.id)}</option>)}
              </select>
            )
          }
        >
          <form onSubmit={submit}>
            <div className="split" style={{ gap: 10 }}>
              <div className="field">
                <label htmlFor="from">From</label>
                <input id="from" type="email" required placeholder="buyer@customer.com" value={form.sender}
                       onChange={set("sender")} />
              </div>
              <div className="field">
                <label htmlFor="subj">Subject</label>
                <input id="subj" type="text" value={form.subject} onChange={set("subject")} />
              </div>
            </div>
            <div className="field">
              <label htmlFor="body">Email</label>
              <textarea id="body" required value={form.body} onChange={set("body")} placeholder="Please quote: 40 ea 6205-2RS…" />
            </div>
            <button className="primary" disabled={!!busy}>{busy === "send" && <Spinner />} Quote it</button>
          </form>
        </Card>
        <Card title="Requests" flush>
          <Loading error={rows.error} loading={rows.loading && !rows.data} />
          {rows.data?.length === 0 && <Empty title="No requests yet">Send one, or pick a sample email.</Empty>}
          {!!rows.data?.length && (
            <table>
              <thead><tr><th>From</th><th>Status</th><th className="num">Total</th></tr></thead>
              <tbody>
                {rows.data.map((r) => (
                  <tr key={r.id} className="click" onClick={() => go(`quotes/${r.id}`)}>
                    <td>
                      <a href={`#/quotes/${r.id}`}>{r.customer ?? r.sender}</a>
                      <div className="muted small-text">
                        {r.subject || "(no subject)"} · {r.created_by === "inbox" ? "by email · " : ""}{ago(r.received_at)}
                      </div>
                    </td>
                    <td>
                      {r.sent_at ? <span className="pill ok">Sent</span> : <Status value={r.quote_status ?? r.status} />}
                      {!!r.flag_count && r.quote_status !== "approved" && (
                        <div className="muted small-text">{r.flag_count} to check</div>
                      )}
                    </td>
                    <td className="num">{r.total ? money(r.total, r.currency ?? "USD") : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      </div>
    </div>
  );
}

function QuoteView({ id, onChange }: { id: string; onChange: () => void }) {
  const rfq = useApi<Detail>(`/rfq/${id}`, {
    pollMs: 2000, shouldPoll: (r) => r.status === "queued" || r.status === "processing",
  });
  const { busy, run } = useAction();
  const toast = useToast();
  const r = rfq.data;
  const q = r?.quote;
  const approve = async () => {
    if (await run("approve", () => api(`/rfq/${id}/approve`, { method: "POST" }), "Quote approved")) {
      void rfq.reload();
      onChange();
    }
  };
  const copyReply = async () => {
    if (!q?.reply) return;
    await navigator.clipboard.writeText(`Subject: ${q.reply.subject}\n\n${q.reply.body}`);
    toast("Reply copied");
  };
  return (
    <div className="stack">
      <PageHead
        title={q?.customer.name ?? r?.sender ?? "Quote"}
        sub={<a href="#/quotes">← All requests</a>}
        right={
          q && q.status !== "approved" ? (
            <button className="approve" onClick={approve} disabled={!!busy}>
              {busy === "approve" && <Spinner />} Approve quote
            </button>
          ) : q ? (
            <span className="pill ok">Approved by {q.approved_by}</span>
          ) : null
        }
      />
      <Loading error={rfq.error} loading={rfq.loading && !r} />
      {r && (r.status === "queued" || r.status === "processing") && (
        <div className="banner info"><Spinner /> Claude is reading the email and matching parts. This takes a few seconds per line.</div>
      )}
      {r?.status === "failed" && <div className="banner" role="alert">Quoting failed: {r.error}</div>}
      {r && (
        <div className="split" style={{ gridTemplateColumns: "minmax(0, 2fr) minmax(0, 3fr)" }}>
          <Card title="Email" sub={`${r.sender} · ${ago(r.received_at)}`}>
            <p style={{ fontWeight: 600, marginBottom: 8 }}>{r.subject || "(no subject)"}</p>
            <div className="email">{r.body}</div>
            {r.attachments.length > 0 && <p className="hint">Attachments: {r.attachments.join(", ")}</p>}
          </Card>
          <div className="stack">
            {q && (
              <>
                {q.flags.length > 0 && (
                  <div className="reasons">
                    <h3 style={{ marginBottom: 4 }}>Check before sending</h3>
                    <ul className="issues">
                      {q.flags.map((f, i) => (
                        <li key={i}>
                          {f.line_ref && <strong>Line {f.line_ref}: </strong>}
                          {f.message}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                <Card
                  title="Quote"
                  sub={`${q.customer.tier} customer · ${q.customer.discount_pct}% discount · Claude cost ${usd(q.usage?.cost_usd)}`}
                  flush
                >
                  <table>
                    <thead>
                      <tr><th>Requested</th><th>Matched</th><th className="num">Qty</th><th className="num">Unit</th><th className="num">Total</th></tr>
                    </thead>
                    <tbody>
                      {q.lines.map((l) => (
                        <tr key={l.line_ref}>
                          <td className="small-text">{l.raw_text}</td>
                          <td>
                            {l.sku ? (
                              <>
                                <code>{l.sku}</code>
                                <div className="muted small-text" title={l.match_reasoning}>
                                  {l.description}
                                  {l.match_method === "agent" && ` · ${Math.round(l.match_confidence * 100)}% sure`}
                                </div>
                              </>
                            ) : (
                              <span className="pill warn">Not matched</span>
                            )}
                          </td>
                          <td className="num">
                            {l.units ?? "—"} {l.sell_uom ?? ""}
                            {l.pack_qty && l.pack_qty > 1 ? <div className="muted small-text">of {l.pack_qty}</div> : null}
                          </td>
                          <td className="num">{money(l.unit_price, q.currency)}</td>
                          <td className="num">{money(l.line_total, q.currency)}</td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot>
                      <tr><td colSpan={4} className="num muted">Subtotal</td><td className="num">{money(q.subtotal, q.currency)}</td></tr>
                      <tr><td colSpan={4} className="num muted">Discount</td><td className="num">−{money(q.discount, q.currency)}</td></tr>
                      <tr><td colSpan={4} className="num"><strong>Total</strong></td><td className="num"><strong>{money(q.total, q.currency)}</strong></td></tr>
                    </tfoot>
                  </table>
                </Card>
                {q.status === "approved" && (
                  <SendCard rfq={r} onSent={() => { void rfq.reload(); onChange(); }} />
                )}
                {q.reply && (
                  <Card title="Draft reply" right={<button className="small" onClick={copyReply}>Copy</button>}>
                    <p style={{ fontWeight: 600, marginBottom: 8 }}>{q.reply.subject}</p>
                    <div className="reply">{q.reply.body}</div>
                    <p className="hint">Every price in this reply was checked against the computed quote.</p>
                  </Card>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

/** Email the approved reply to the requester: edit subject and body, confirm, send once. */
function SendCard({ rfq, onSent }: { rfq: Detail; onSent: () => void }) {
  const { busy, run } = useAction();
  const [edit, setEdit] = useState<{ subject: string; body: string } | null>(null);
  const sent = rfq.sent;
  if (sent) {
    return (
      <Card title="Sent to customer" right={<span className="pill ok">Sent {ago(sent.at)}</span>}>
        <p className="small-text">
          To <strong>{sent.to_addr}</strong> by {sent.sent_by} · {new Date(sent.at).toLocaleString()}
        </p>
        <p style={{ fontWeight: 600, margin: "8px 0" }}>{sent.subject}</p>
        <div className="reply">{sent.body}</div>
      </Card>
    );
  }
  const draft = edit ?? { subject: rfq.reply_subject, body: rfq.quote?.reply?.body ?? "" };
  const set = (k: "subject" | "body") => (e: { target: { value: string } }) => setEdit({ ...draft, [k]: e.target.value });
  const send = async (e: FormEvent) => {
    e.preventDefault();
    if (!window.confirm(`Send this quote to ${rfq.sender} now? It goes out from your company mailbox and cannot be unsent.`)) return;
    const res = await run("send", () => api(`/rfq/${rfq.id}/send`, { json: draft }), `Quote sent to ${rfq.sender}`);
    if (res) onSent();
  };
  return (
    <Card title="Send to customer" sub={`To ${rfq.sender}${rfq.message_id ? " · as a reply in their email thread" : ""}`}>
      <form onSubmit={send}>
        <div className="field">
          <label htmlFor="send-subj">Subject</label>
          <input id="send-subj" type="text" required maxLength={500} value={draft.subject} onChange={set("subject")} />
        </div>
        <div className="field">
          <label htmlFor="send-body">Message</label>
          <textarea id="send-body" className="prose" required rows={14} style={{ minHeight: 260 }} value={draft.body}
                    onChange={set("body")} />
          {edit && edit.body !== (rfq.quote?.reply?.body ?? "") && (
            <p className="hint">Edited: prices you type here are not re-checked against the quote.</p>
          )}
        </div>
        <div className="row">
          <button className="primary" disabled={!!busy || !draft.body.trim() || !draft.subject.trim()}>
            {busy === "send" && <Spinner />} Send to customer
          </button>
          {edit && <button type="button" onClick={() => setEdit(null)} disabled={!!busy}>Reset to draft</button>}
        </div>
        <p className="hint">Sending needs SMTP settings in Settings → Email. Each quote is sent once.</p>
      </form>
    </Card>
  );
}
