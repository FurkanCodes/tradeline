import { useState } from "react";
import { api } from "../api";
import type { LeadDetail, LeadRow } from "../types";
import { Card, Empty, FileDrop, Highlight, Loading, PageHead, Spinner, Status, ago, go, human, useAction, useApi, useToast, usd } from "../ui";

// What GET /leads/{id} adds on top of the shared LeadDetail type.
type SentReply = { to: string; subject: string; body: string; at: string; sent_by: string; message_id: string };
type Lead = LeadDetail & { sent: SentReply | null };

const NEXT: Record<string, string> = {
  call_within_24h: "Call within 24 h",
  reply_and_qualify: "Reply and qualify",
  nurture: "Nurture",
  no_action: "No action",
};

export function LeadsPage({ route }: { route: string[] }) {
  if (route[1]) return <LeadView id={route[1]} />;
  return <LeadsHome />;
}

function LeadsHome() {
  const [tier, setTier] = useState<string>("");
  const leads = useApi<LeadRow[]>(`/leads?limit=200${tier ? `&tier=${tier}` : ""}`, {
    pollMs: 3000, shouldPoll: (rows) => rows.some((r) => r.status === "queued"),
  });
  const { busy, run } = useAction();
  const toast = useToast();

  const upload = async (file: Blob, name: string) => {
    const form = new FormData();
    form.append("file", file, name);
    const res = await run("upload", () => api<{ imported: number; duplicates: number; rejected: unknown[] }>("/leads/import", { form }));
    if (res) {
      toast(`Imported ${res.imported} leads` + (res.duplicates ? `, ${res.duplicates} already here` : "") +
            (res.rejected.length ? `, ${res.rejected.length} rows skipped` : ""));
      void leads.reload();
    }
  };
  const sample = async () => {
    const csv = await run("sample", () => api<string>("/api/samples/leads.csv"));
    if (csv) await upload(new Blob([csv], { type: "text/csv" }), "sample-leads.csv");
  };

  return (
    <div className="stack">
      <PageHead
        title="Lead enrichment"
        sub="Inbound leads from your website form or a CRM export. Claude reads the message and the company's website, scores fit A to D with quoted evidence, and drafts a first reply."
      />
      <div className="split">
        <Card title="Import leads" sub="CSV with name, email and message columns. Company and website help.">
          <FileDrop accept=".csv,text/csv" label="Choose CSV" disabled={!!busy} onFile={(f) => upload(f, f.name)} />
          <div className="row" style={{ marginTop: 12 }}>
            <span className="muted small-text">No export handy?</span>
            <button className="small" onClick={sample} disabled={!!busy}>
              {busy === "sample" && <Spinner />} Import 7 sample leads
            </button>
          </div>
        </Card>
        <Card title="Website form">
          <p className="muted">
            Point your form at <code>POST /leads</code>, signed with <code>LEADS_WEBHOOK_SECRET</code> (HMAC-SHA256,
            Stripe style). Leads arrive here within seconds.
          </p>
        </Card>
      </div>
      <Card
        title="Leads"
        flush
        right={
          <select aria-label="Filter by tier" value={tier} onChange={(e) => setTier(e.target.value)} style={{ width: "auto" }}>
            <option value="">All tiers</option>
            {["A", "B", "C", "D"].map((t) => <option key={t} value={t}>Tier {t}</option>)}
          </select>
        }
      >
        <Loading error={leads.error} loading={leads.loading && !leads.data} />
        {leads.data?.length === 0 && <Empty title="No leads yet">Import some, or try the sample.</Empty>}
        {!!leads.data?.length && (
          <table>
            <thead><tr><th>Tier</th><th>Company</th><th>Next step</th><th>Status</th><th>Received</th></tr></thead>
            <tbody>
              {leads.data.map((l) => (
                <tr key={l.id} className="click" onClick={() => go(`leads/${l.id}`)}>
                  <td>{l.tier ? <span className={`tier ${l.tier}`}>{l.tier}</span> : <span className="muted">—</span>}</td>
                  <td>
                    <a href={`#/leads/${l.id}`}>{l.company || l.email_domain}</a>
                    <div className="muted small-text">{l.email_domain}</div>
                  </td>
                  <td>{l.next_action ? NEXT[l.next_action] ?? human(l.next_action) : "—"}</td>
                  <td><Status value={l.status} /></td>
                  <td className="muted">{ago(l.received_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}

function LeadView({ id }: { id: string }) {
  const lead = useApi<Lead>(`/leads/${id}`, { pollMs: 2500, shouldPoll: (l) => l.status === "queued" });
  const l = lead.data;
  const s = l?.scoring?.score;
  const leadQuotes = s ? [...s.signals.filter((x) => x.source === "lead").map((x) => x.evidence), ...s.disqualifiers.map((d) => d.evidence)] : [];
  const pageQuotes = s ? s.signals.filter((x) => x.source === "company_page").map((x) => x.evidence) : [];
  return (
    <div className="stack">
      <PageHead
        title={l ? l.lead.company || l.lead.name : "Lead"}
        sub={<a href="#/leads">← All leads</a>}
        right={l?.tier && <span className={`tier ${l.tier}`} style={{ width: 36, height: 36, fontSize: 17 }}>{l.tier}</span>}
      />
      <Loading error={lead.error} loading={lead.loading && !l} />
      {l?.status === "queued" && <div className="banner info"><Spinner /> Claude is researching this lead.</div>}
      {l?.error && l.status === "failed" && <div className="banner" role="alert">Failed: {l.error}</div>}
      {l && (
        <div className="split">
          <div className="stack">
            <Card title={l.lead.name} sub={`${l.lead.email}${l.lead.phone ? ` · ${l.lead.phone}` : ""} · ${ago(l.received_at)}`}>
              <div className="email"><Highlight text={l.lead.message} quotes={leadQuotes} /></div>
            </Card>
            {l.enrichment && (
              <Card title="Company website" sub={l.enrichment.url ?? l.enrichment.domain ?? ""}>
                {l.enrichment.text ? (
                  <div className="source small-text" style={{ maxHeight: 260, overflow: "auto" }}>
                    <Highlight text={l.enrichment.text.slice(0, 4000)} quotes={pageQuotes} />
                  </div>
                ) : (
                  <p className="muted">{l.enrichment.skipped ? `Not read: ${l.enrichment.skipped}` : "No page found."}</p>
                )}
              </Card>
            )}
          </div>
          <div className="stack">
            {s && (
              <Card title={`Tier ${l.tier} · ${NEXT[s.next_action] ?? human(s.next_action)}`} sub={`Claude cost ${usd(l.usage?.cost_usd)}`}>
                <p style={{ marginBottom: 10 }}>{s.rationale}</p>
                {l.scoring?.model_tier && l.scoring.model_tier !== l.tier && (
                  <p className="hint" style={{ marginBottom: 10 }}>
                    Claude said tier {l.scoring.model_tier}; the scoring rules moved it to {l.tier}.
                  </p>
                )}
                <p className="muted small-text" style={{ marginBottom: 10 }}>{s.company_summary}</p>
                <table className="attrs">
                  <thead><tr><th>Signal</th><th>Evidence</th></tr></thead>
                  <tbody>
                    {s.signals.map((x, i) => (
                      <tr key={i}>
                        <td>{x.detail}<div className="muted small-text">{human(x.kind)}</div></td>
                        <td className="ev">“{x.evidence}” <span className="muted">({x.source === "lead" ? "message" : "website"})</span></td>
                      </tr>
                    ))}
                    {s.disqualifiers.map((d, i) => (
                      <tr key={`d${i}`}>
                        <td><span className="pill bad">{human(d.kind)}</span></td>
                        <td className="ev">“{d.evidence}”</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </Card>
            )}
            {(l.issues.length > 0 || (l.scoring?.ungrounded_signals.length ?? 0) > 0) && (
              <div className="reasons">
                <h3 style={{ marginBottom: 4 }}>Flagged</h3>
                <ul className="issues">
                  {l.issues.map((i) => <li key={i}>{i}</li>)}
                  {l.scoring?.ungrounded_signals.map((x, i) => (
                    <li key={`u${i}`}>Dropped a claim with no matching quote: “{x.detail}”</li>
                  ))}
                </ul>
              </div>
            )}
            {l.status !== "queued" && l.status !== "failed" && (
              <ReplyCard key={`${l.id}:${l.status}`} lead={l} onSent={() => void lead.reload()} />
            )}
          </div>
        </div>
      )}
    </div>
  );
}

/** The drafted reply, editable, sent once from the company mailbox (Settings → Email). */
function ReplyCard({ lead, onSent }: { lead: Lead; onSent: () => void }) {
  const [subject, setSubject] = useState(lead.reply?.subject ?? "");
  const [body, setBody] = useState(lead.reply?.body ?? "");
  const { busy, run } = useAction();
  const toast = useToast();
  const sent = lead.sent;

  const copy = async () => {
    const text = sent ? `Subject: ${sent.subject}

${sent.body}` : `Subject: ${subject}

${body}`;
    await navigator.clipboard.writeText(text);
    toast("Reply copied");
  };
  const send = async () => {
    if (!body.trim()) return;
    if (!window.confirm(`Send this reply to ${lead.lead.email} now? It goes out from your company mailbox and cannot be unsent.`)) return;
    const res = await run("send", () =>
      api<{ sent: SentReply }>(`/leads/${lead.id}/send-reply`, { json: { subject: subject.trim() || null, body } }),
    );
    if (res) {
      toast(`Reply sent to ${res.sent.to}`);
      onSent();
    }
  };

  if (sent) {
    return (
      <Card title="Reply sent" sub={`To ${sent.to} by ${sent.sent_by} · ${ago(sent.at)} (${new Date(sent.at).toLocaleString()})`}
            right={<button className="small" onClick={copy}>Copy</button>}>
        <p style={{ fontWeight: 600, marginBottom: 8 }}>{sent.subject}</p>
        <div className="reply">{sent.body}</div>
      </Card>
    );
  }
  if (!lead.reply && !lead.lead.email) return null;
  return (
    <Card
      title={lead.reply ? "Draft reply" : "Reply"}
      sub={lead.reply ? "Claude's draft. Edit it if you like, then send it or copy it into your own email." : "No draft for this lead. Write one if you want to answer."}
      right={<button className="small" onClick={copy} disabled={!body.trim()}>Copy</button>}
    >
      {(lead.reply?.violations.length ?? 0) > 0 && (
        <ul className="issues" style={{ marginBottom: 10 }}>
          {lead.reply?.violations.map((v) => <li key={v}>{v}</li>)}
        </ul>
      )}
      <div className="field">
        <label htmlFor="reply-subject">Subject</label>
        <input id="reply-subject" type="text" value={subject} maxLength={300} onChange={(e) => setSubject(e.target.value)} />
      </div>
      <div className="field">
        <label htmlFor="reply-body">Message to {lead.lead.email}</label>
        <textarea id="reply-body" className="prose" style={{ minHeight: 200 }} value={body} maxLength={20000}
                  onChange={(e) => setBody(e.target.value)} />
      </div>
      <div className="row">
        <button className="primary" onClick={send} disabled={!!busy || !body.trim()}>
          {busy === "send" && <Spinner />} Send reply
        </button>
        {lead.reply && (subject !== lead.reply.subject || body !== lead.reply.body) && (
          <button className="small" disabled={!!busy} onClick={() => { setSubject(lead.reply?.subject ?? ""); setBody(lead.reply?.body ?? ""); }}>
            Reset to draft
          </button>
        )}
      </div>
    </Card>
  );
}
