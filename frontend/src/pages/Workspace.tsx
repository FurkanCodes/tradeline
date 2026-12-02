// The company's own setup: who they are, what they sell, how they judge leads, and their email.
// Every Claude prompt in Tradeline is built from this, so it is what makes the tool theirs.
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api } from "../api";
import type { ConfigItem, Credential } from "../types";
import { Card, Loading, Spinner, go, useAction, useApi, useToast } from "../ui";

// ---- types -----------------------------------------------------------------------------

export type Profile = {
  company_name: string;
  what_we_sell: string;
  customers: string;
  sales_signature: string;
  currency: string;
  reply_tone: string;
  website: string;
};
export type Attribute = { name: string; description: string; required: boolean };
export type ProductType = { key: string; label: string; attributes: Attribute[] };
export type Disqualifier = { kind: string; description: string };
export type LeadCriteria = {
  who_we_serve: string;
  strong_signals: string;
  tier_a: string;
  tier_b: string;
  tier_c: string;
  disqualifiers: Disqualifier[];
};
export type Workspace = { profile: Profile; product_types: ProductType[]; leads: LeadCriteria; reviewed: string[] };
type WorkspaceData = {
  workspace: Workspace;
  configured: boolean;
  template: Workspace;
  common_disqualifiers: Disqualifier[];
};
export type SetupStep = { key: string; label: string; to: string; done: boolean; optional?: boolean; detail?: string };
export type SetupData = { steps: SetupStep[]; done: number; total: number };

const slug = (s: string) =>
  s.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").replace(/^(\d)/, "t_$1").slice(0, 48);

function useWorkspace() {
  return useApi<WorkspaceData>("/api/workspace");
}

function NeedsCompany() {
  return (
    <Card title="Describe your company first">
      <p className="muted">
        Product types and lead criteria build on your company profile.{" "}
        <button className="link" onClick={() => go("settings/company")}>Go to Company</button>
      </p>
    </Card>
  );
}

// ---- company ---------------------------------------------------------------------------

const EMPTY_PROFILE: Profile = {
  company_name: "", what_we_sell: "", customers: "", sales_signature: "Sales team", currency: "USD",
  reply_tone: "friendly and professional", website: "",
};

export function CompanySection({ canEdit, onSaved }: { canEdit: boolean; onSaved: () => void }) {
  const ws = useWorkspace();
  const [form, setForm] = useState<Profile | null>(null);
  const { busy, run } = useAction();
  const toast = useToast();

  useEffect(() => {
    if (ws.data && form === null) setForm(ws.data.configured ? ws.data.workspace.profile : EMPTY_PROFILE);
  }, [ws.data, form]);

  if (!ws.data || !form) return <Loading error={ws.error} loading={ws.loading} />;
  const set = (k: keyof Profile) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });

  const save = async (e: FormEvent) => {
    e.preventDefault();
    const first = !ws.data?.configured;
    if (await run("save", () => api("/api/workspace/profile", { method: "PUT", json: form }), "Company saved")) {
      await ws.reload();
      onSaved();
      if (first) toast("Next: define the product types you sell.");
    }
  };
  const loadSample = async () => {
    if (!window.confirm("Replace your company, product types and lead criteria with the sample industrial distributor, and load its 64-product catalog and demo store?")) return;
    if (await run("sample", () => api("/api/setup/sample-data", { method: "POST" }), "Sample setup loaded")) {
      setForm(null);
      await ws.reload();
      onSaved();
    }
  };

  return (
    <div className="stack">
      <Card
        title="Your company"
        sub="Claude writes every product page, quote reply and lead reply as this company, and judges fit against what you sell."
        right={ws.data.configured ? <span className="pill ok">Set up</span> : <span className="pill warn">Not set up</span>}
      >
        <form onSubmit={save}>
          <div className="split">
            <Field label="Company name" id="cn">
              <input id="cn" type="text" required maxLength={120} value={form.company_name}
                     placeholder="e.g. Northwind Packaging" disabled={!canEdit} onChange={set("company_name")} />
            </Field>
            <Field label="Website" id="web" hint="Optional.">
              <input id="web" type="text" maxLength={300} value={form.website} placeholder="https://…"
                     disabled={!canEdit} onChange={set("website")} />
            </Field>
          </div>
          <Field label="What you sell" id="sell" hint="One or two sentences: your products and who buys them.">
            <textarea id="sell" className="prose" required minLength={3} maxLength={600} value={form.what_we_sell}
                      placeholder="e.g. Corrugated boxes, mailers and pallet wrap, sold by the case or pallet." disabled={!canEdit} onChange={set("what_we_sell")} />
          </Field>
          <Field label="Your customers" id="cust" hint="Who buys from you: industries, roles, company sizes.">
            <textarea id="cust" className="prose" required minLength={3} maxLength={600} value={form.customers}
                      placeholder="e.g. eCommerce brands, 3PL warehouses and manufacturers that ship goods." disabled={!canEdit} onChange={set("customers")} />
          </Field>
          <div className="grid-3">
            <Field label="Sign replies as" id="sig" hint='e.g. "Inside Sales" or "Dana, Key Accounts"'>
              <input id="sig" type="text" maxLength={120} value={form.sales_signature} disabled={!canEdit}
                     onChange={set("sales_signature")} />
            </Field>
            <Field label="Currency" id="cur" hint="Three-letter code: USD, EUR, GBP, TRY…">
              <input id="cur" type="text" required pattern="[A-Z]{3}" maxLength={3} value={form.currency}
                     disabled={!canEdit}
                     onChange={(e) => setForm({ ...form, currency: e.target.value.toUpperCase() })} />
            </Field>
            <Field label="Tone of replies" id="tone">
              <input id="tone" type="text" maxLength={200} value={form.reply_tone} disabled={!canEdit}
                     onChange={set("reply_tone")} />
            </Field>
          </div>
          {canEdit && (
            <div className="row">
              <button className="primary" disabled={!!busy}>{busy === "save" && <Spinner />} Save company</button>
            </div>
          )}
        </form>
      </Card>
      {canEdit && (
        <Card title="Just trying Tradeline?" sub="Load a complete sample setup instead of your own data.">
          <div className="row">
            <p className="muted" style={{ flex: 1, minWidth: 260 }}>
              An industrial distributor (valves, fittings, bearings, fasteners, motors) with a 64-product price
              list, customer tiers and a demo store. This replaces your company setup.
            </p>
            <button onClick={loadSample} disabled={!!busy}>{busy === "sample" && <Spinner />} Load sample setup</button>
          </div>
        </Card>
      )}
    </div>
  );
}

function Field(props: { label: string; id: string; hint?: string; children: ReactNode }) {
  return (
    <div className="field">
      <label htmlFor={props.id}>{props.label}</label>
      {props.children}
      {props.hint && <p className="hint">{props.hint}</p>}
    </div>
  );
}

// ---- product types -----------------------------------------------------------------------

export function ProductTypesSection({ canEdit, onSaved }: { canEdit: boolean; onSaved: () => void }) {
  const ws = useWorkspace();
  const [types, setTypes] = useState<ProductType[] | null>(null);
  const [dirty, setDirty] = useState(false);
  const [suggested, setSuggested] = useState<ProductType[] | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const { busy, run } = useAction();
  const file = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (ws.data && types === null) setTypes(ws.data.workspace.product_types);
  }, [ws.data, types]);

  if (!ws.data || !types) return <Loading error={ws.error} loading={ws.loading} />;
  if (!ws.data.configured) return <NeedsCompany />;

  const update = (next: ProductType[]) => {
    setTypes(next);
    setDirty(true);
  };
  const setType = (i: number, t: ProductType) => update(types.map((x, j) => (j === i ? t : x)));
  const addType = () => {
    update([...types, { key: "", label: "", attributes: [{ name: "", description: "", required: true }] }]);
    setOpen(types.length);
  };
  const save = async () => {
    const clean = types.map((t) => ({
      ...t,
      key: t.key || slug(t.label),
      attributes: t.attributes.filter((a) => a.name.trim()).map((a) => ({ ...a, name: slug(a.name) })),
    }));
    const out = await run("save", () => api("/api/workspace/product_types", { method: "PUT", json: clean }),
      "Product types saved");
    if (out) {
      setTypes(clean);
      setDirty(false);
      onSaved();
    }
  };
  const suggest = async (f: File) => {
    const form = new FormData();
    form.append("file", f);
    const out = await run("suggest", () =>
      api<{ product_types: ProductType[] }>("/catalog/suggest-product-types", { form }));
    if (out) setSuggested(out.product_types);
  };
  const accept = (picked: ProductType[]) => {
    const byKey = new Map(types.map((t) => [t.key, t]));
    for (const t of picked) byKey.set(t.key, t);
    update([...byKey.values()]);
    setSuggested(null);
  };

  return (
    <div className="stack">
      <Card
        title="Product types"
        sub="The kinds of products you sell and the specs that matter for each. Claude fills these specs from your supplier feeds, and flags a product for review when a required spec is missing."
        right={
          canEdit && (
            <div className="row">
              <button className="small" disabled={!!busy} onClick={() => file.current?.click()}>
                {busy === "suggest" && <Spinner />} Suggest from a product feed
              </button>
              <input ref={file} type="file" accept=".csv,text/csv" hidden
                     onChange={(e) => {
                       const f = e.target.files?.[0];
                       if (f) void suggest(f);
                       e.target.value = "";
                     }} />
            </div>
          )
        }
        flush
      >
        {busy === "suggest" && (
          <p className="pad muted"><Spinner /> Claude is reading a sample of your feed and proposing product types…</p>
        )}
        {suggested && <Suggestions types={suggested} existing={types} onAccept={accept} onClose={() => setSuggested(null)} />}
        {types.length === 0 && !suggested && (
          <div className="empty">
            <strong>No product types yet</strong>
            Upload a sample of your product or supplier feed and Claude proposes them, or add them by hand.
          </div>
        )}
        <ul className="types">
          {types.map((t, i) => (
            <li key={i}>
              <div className="row type-head">
                <button className="link" onClick={() => setOpen(open === i ? null : i)} aria-expanded={open === i}>
                  {open === i ? "▾" : "▸"} {t.label || <em>New product type</em>}
                </button>
                <span className="muted small-text">
                  {t.attributes.length} specs, {t.attributes.filter((a) => a.required).length} required
                </span>
                <span className="spacer" />
                {canEdit && (
                  <button className="small danger" onClick={() => update(types.filter((_, j) => j !== i))}>Remove</button>
                )}
              </div>
              {open === i && <TypeEditor value={t} canEdit={canEdit} onChange={(v) => setType(i, v)} />}
            </li>
          ))}
        </ul>
        {canEdit && (
          <div className="actions">
            <button onClick={addType} disabled={!!busy}>Add a product type</button>
            <span className="spacer" />
            {dirty && <span className="muted small-text">Unsaved changes</span>}
            <button className="primary" onClick={save} disabled={!!busy || !dirty}>
              {busy === "save" && <Spinner />} Save product types
            </button>
          </div>
        )}
      </Card>
    </div>
  );
}

function Suggestions(props: {
  types: ProductType[];
  existing: ProductType[];
  onAccept: (t: ProductType[]) => void;
  onClose: () => void;
}) {
  const [picked, setPicked] = useState(() => new Set(props.types.map((t) => t.key)));
  const have = new Set(props.existing.map((t) => t.key));
  return (
    <div className="pad suggest">
      <h3>Claude suggests {props.types.length} product types</h3>
      <p className="hint" style={{ marginBottom: 10 }}>
        Pick the ones to add. You can edit them afterwards; nothing is saved until you press Save.
      </p>
      {props.types.map((t) => (
        <label key={t.key} className="check">
          <input type="checkbox" checked={picked.has(t.key)}
                 onChange={(e) => {
                   const next = new Set(picked);
                   if (e.target.checked) next.add(t.key);
                   else next.delete(t.key);
                   setPicked(next);
                 }} />
          <span>
            <strong>{t.label}</strong>{have.has(t.key) && <span className="pill warn">replaces yours</span>}
            <span className="muted small-text"> — {t.attributes.map((a) => a.name + (a.required ? "*" : "")).join(", ")}</span>
          </span>
        </label>
      ))}
      <div className="row" style={{ marginTop: 10 }}>
        <button className="primary" disabled={picked.size === 0}
                onClick={() => props.onAccept(props.types.filter((t) => picked.has(t.key)))}>
          Add {picked.size} to my product types
        </button>
        <button onClick={props.onClose}>Dismiss</button>
      </div>
    </div>
  );
}

function TypeEditor({ value, canEdit, onChange }: { value: ProductType; canEdit: boolean; onChange: (v: ProductType) => void }) {
  const setAttr = (i: number, a: Attribute) =>
    onChange({ ...value, attributes: value.attributes.map((x, j) => (j === i ? a : x)) });
  return (
    <div className="type-edit">
      <div className="split">
        <div className="field">
          <label>Name</label>
          <input type="text" value={value.label} disabled={!canEdit} placeholder="e.g. Ball Valves"
                 onChange={(e) => onChange({ ...value, label: e.target.value, key: value.key || "" })}
                 onBlur={() => !value.key && value.label && onChange({ ...value, key: slug(value.label) })} />
        </div>
        <div className="field">
          <label>Key</label>
          <input type="text" className="mono" value={value.key} disabled={!canEdit} placeholder="ball_valve"
                 onChange={(e) => onChange({ ...value, key: e.target.value })} />
          <p className="hint">Used in exports and the API. Lowercase letters, digits and _.</p>
        </div>
      </div>
      <table className="attrs">
        <thead>
          <tr><th style={{ width: "24%" }}>Spec</th><th>What it is, with examples</th><th>Required</th><th /></tr>
        </thead>
        <tbody>
          {value.attributes.map((a, i) => (
            <tr key={i}>
              <td>
                <input type="text" aria-label="Spec name" className="mono" value={a.name} disabled={!canEdit}
                       placeholder="thread_size" onChange={(e) => setAttr(i, { ...a, name: e.target.value })} />
              </td>
              <td>
                <input type="text" aria-label="Spec description" value={a.description} disabled={!canEdit}
                       placeholder="e.g. M10 x 1.5, 3/8-16 UNC"
                       onChange={(e) => setAttr(i, { ...a, description: e.target.value })} />
              </td>
              <td>
                <input type="checkbox" aria-label="Required" checked={a.required} disabled={!canEdit}
                       onChange={(e) => setAttr(i, { ...a, required: e.target.checked })} />
              </td>
              <td className="num">
                {canEdit && (
                  <button className="small danger" aria-label="Remove spec"
                          onClick={() => onChange({ ...value, attributes: value.attributes.filter((_, j) => j !== i) })}>
                    ✕
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {canEdit && (
        <button className="small" style={{ marginTop: 8 }}
                onClick={() => onChange({ ...value, attributes: [...value.attributes, { name: "", description: "", required: false }] })}>
          Add a spec
        </button>
      )}
    </div>
  );
}

// ---- lead criteria -------------------------------------------------------------------------

export function LeadsSection({ canEdit, onSaved }: { canEdit: boolean; onSaved: () => void }) {
  const ws = useWorkspace();
  const [form, setForm] = useState<LeadCriteria | null>(null);
  const { busy, run } = useAction();

  useEffect(() => {
    if (ws.data && form === null) setForm(ws.data.workspace.leads);
  }, [ws.data, form]);

  if (!ws.data || !form) return <Loading error={ws.error} loading={ws.loading} />;
  if (!ws.data.configured) return <NeedsCompany />;
  const set = (k: keyof LeadCriteria) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  const setDq = (i: number, d: Disqualifier) =>
    setForm({ ...form, disqualifiers: form.disqualifiers.map((x, j) => (j === i ? d : x)) });

  const save = async (e: FormEvent) => {
    e.preventDefault();
    const clean = {
      ...form,
      disqualifiers: form.disqualifiers.filter((d) => d.kind.trim()).map((d) => ({ ...d, kind: slug(d.kind) })),
    };
    if (await run("save", () => api("/api/workspace/leads", { method: "PUT", json: clean }), "Lead criteria saved")) {
      setForm(clean);
      await ws.reload();
      onSaved();
    }
  };

  return (
    <form onSubmit={save} className="stack">
      <Card
        title="What a good lead looks like"
        sub="Claude scores every inbound lead A to D against this, quoting the evidence it used, and drafts a reply."
        right={ws.data.workspace.reviewed.includes("leads") ? <span className="pill ok">Reviewed</span>
          : <span className="pill warn">Starter criteria</span>}
      >
        <Field label="Who you serve" id="serve" hint="The kind of company you want as a customer, and what you do for them.">
          <textarea id="serve" className="prose" required minLength={3} maxLength={2000} value={form.who_we_serve}
                    disabled={!canEdit} onChange={set("who_we_serve")} />
        </Field>
        <Field label="Signals of a strong fit" id="sig" hint='One per line, as "key: what to look for". Claude cites the text behind each signal it finds.'>
          <textarea id="sig" required minLength={3} maxLength={3000} value={form.strong_signals}
                    disabled={!canEdit} onChange={set("strong_signals")} />
        </Field>
        <div className="grid-3">
          {(["tier_a", "tier_b", "tier_c"] as const).map((k) => (
            <Field key={k} label={`Tier ${k.slice(-1).toUpperCase()}`} id={k}>
              <textarea id={k} className="prose" required minLength={3} maxLength={600} value={form[k]}
                        disabled={!canEdit} onChange={set(k)} />
            </Field>
          ))}
        </div>
        <p className="hint">Tier D is anything that is not a fit, or matches a disqualifier below.</p>
      </Card>
      <Card title="Disqualifiers" sub="Any one of these makes a lead tier D, but only when the sources clearly show it." flush>
        <table className="attrs">
          <thead><tr><th style={{ width: "26%" }}>Key</th><th>When it applies</th><th /></tr></thead>
          <tbody>
            {form.disqualifiers.map((d, i) => (
              <tr key={i}>
                <td>
                  <input type="text" aria-label="Disqualifier key" className="mono" value={d.kind}
                         disabled={!canEdit} placeholder="vendor_pitch"
                         onChange={(e) => setDq(i, { ...d, kind: e.target.value })} />
                </td>
                <td>
                  <input type="text" aria-label="When it applies" value={d.description} disabled={!canEdit}
                         maxLength={300} onChange={(e) => setDq(i, { ...d, description: e.target.value })} />
                </td>
                <td className="num">
                  {canEdit && (
                    <button type="button" className="small danger" aria-label="Remove disqualifier"
                            onClick={() => setForm({ ...form, disqualifiers: form.disqualifiers.filter((_, j) => j !== i) })}>
                      ✕
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {canEdit && (
          <div className="actions">
            <button type="button"
                    onClick={() => setForm({ ...form, disqualifiers: [...form.disqualifiers, { kind: "", description: "" }] })}>
              Add a disqualifier
            </button>
            <span className="spacer" />
            <button className="primary" disabled={!!busy}>{busy === "save" && <Spinner />} Save lead criteria</button>
          </div>
        )}
      </Card>
    </form>
  );
}

// ---- email -----------------------------------------------------------------------------------

type SettingsData = { credentials: Credential[]; config: ConfigItem[] };

const PRESETS: Record<string, { smtp: string; smtpPort: string; imap: string; note: string }> = {
  google: { smtp: "smtp.gmail.com", smtpPort: "587", imap: "imap.gmail.com",
            note: "Google Workspace / Gmail: turn on 2-step verification and create an app password." },
  microsoft: { smtp: "smtp.office365.com", smtpPort: "587", imap: "outlook.office365.com",
               note: "Microsoft 365: SMTP AUTH must be enabled for the mailbox; use an app password if MFA is on." },
  zoho: { smtp: "smtp.zoho.com", smtpPort: "465", imap: "imap.zoho.com", note: "Zoho Mail: use an app-specific password." },
  fastmail: { smtp: "smtp.fastmail.com", smtpPort: "465", imap: "imap.fastmail.com", note: "Fastmail: create an app password." },
};

export function EmailSection({ canEdit, onSaved }: { canEdit: boolean; onSaved: () => void }) {
  const settings = useApi<SettingsData>("/api/settings");
  if (!settings.data) return <Loading error={settings.error} loading={settings.loading} />;
  const cfg = Object.fromEntries(settings.data.config.map((c) => [c.key, c.value]));
  const creds = Object.fromEntries(settings.data.credentials.map((c) => [c.name, c]));
  const reload = () => {
    void settings.reload();
    onSaved();
  };
  return <EmailForm key={JSON.stringify(cfg)} cfg={cfg} creds={creds} canEdit={canEdit} onSaved={reload} />;
}

function EmailForm(props: {
  cfg: Record<string, string>;
  creds: Record<string, Credential>;
  canEdit: boolean;
  onSaved: () => void;
}) {
  const { cfg, creds, canEdit } = props;
  const [f, setF] = useState({
    smtp_host: cfg.smtp_host ?? "", smtp_port: cfg.smtp_port || "587", smtp_user: cfg.smtp_user ?? "",
    smtp_from: cfg.smtp_from ?? "", imap_host: cfg.imap_host ?? "", imap_user: cfg.imap_user ?? "",
    imap_folder: cfg.imap_folder || "INBOX",
  });
  const [smtpPw, setSmtpPw] = useState("");
  const [imapPw, setImapPw] = useState("");
  const [note, setNote] = useState("");
  const [result, setResult] = useState<Record<string, { ok: boolean; message: string }>>({});
  const { busy, run } = useAction();
  const inboxOn = cfg.rfq_inbox_enabled === "on";
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });

  const preset = (name: string) => {
    const p = PRESETS[name];
    if (!p) return;
    setF({ ...f, smtp_host: p.smtp, smtp_port: p.smtpPort, imap_host: p.imap,
           imap_user: f.imap_user || f.smtp_user });
    setNote(p.note);
  };

  const saveKeys = async (keys: (keyof typeof f)[], pwName: string, pw: string) => {
    for (const k of keys) {
      if (f[k] === (cfg[k] ?? "")) continue;
      await api(`/api/settings/config/${k}`, { method: "PUT", json: { value: f[k] } });
    }
    if (pw) await api(`/api/settings/credentials/${pwName}`, { method: "PUT", json: { value: pw } });
  };
  const save = async (kind: "smtp" | "imap", e: FormEvent) => {
    e.preventDefault();
    const keys: (keyof typeof f)[] = kind === "smtp"
      ? ["smtp_host", "smtp_port", "smtp_user", "smtp_from"]
      : ["imap_host", "imap_user", "imap_folder"];
    const ok = await run(kind, async () => {
      await saveKeys(keys, `${kind}_password`, kind === "smtp" ? smtpPw : imapPw);
      return api<{ ok: boolean; message: string }>(`/api/settings/email/test/${kind}`, { method: "POST" });
    });
    if (ok) {
      setResult({ ...result, [kind]: ok });
      if (kind === "smtp") setSmtpPw("");
      else setImapPw("");
      props.onSaved();
    }
  };
  const toggleInbox = async () => {
    if (await run("inbox", () => api("/api/settings/config/rfq_inbox_enabled",
      { method: "PUT", json: { value: inboxOn ? "off" : "on" } }), inboxOn ? "Inbox reading paused" : "Reading RFQs from the inbox")) {
      props.onSaved();
    }
  };
  const pwState = (name: string) =>
    creds[name]?.configured ? <span className="pill ok">Password set</span> : <span className="pill warn">No password</span>;

  return (
    <div className="stack">
      {canEdit && (
        <div className="row">
          <span className="muted small-text">Fill in for:</span>
          {Object.keys(PRESETS).map((p) => (
            <button key={p} className="small" onClick={() => preset(p)}>
              {{ google: "Google Workspace", microsoft: "Microsoft 365", zoho: "Zoho", fastmail: "Fastmail" }[p]}
            </button>
          ))}
          {note && <span className="hint" style={{ flexBasis: "100%" }}>{note}</span>}
        </div>
      )}
      <Card title="Sending (SMTP)" sub="Approved quotes and lead replies go out from this mailbox, once each, threaded on the customer's email."
            right={pwState("smtp_password")}>
        <form onSubmit={(e) => save("smtp", e)}>
          <div className="grid-3">
            <Field label="SMTP server" id="sh"><input id="sh" type="text" value={f.smtp_host} disabled={!canEdit}
                   placeholder="smtp.example.com" onChange={set("smtp_host")} /></Field>
            <Field label="Port" id="sp">
              <select id="sp" value={f.smtp_port} disabled={!canEdit} onChange={set("smtp_port")}>
                <option value="587">587 (STARTTLS)</option>
                <option value="465">465 (SSL)</option>
                <option value="2525">2525 (STARTTLS)</option>
                <option value="25">25 (STARTTLS)</option>
              </select>
            </Field>
            <Field label="Username" id="su"><input id="su" type="text" value={f.smtp_user} disabled={!canEdit}
                   placeholder="sales@yourcompany.com" autoComplete="off" onChange={set("smtp_user")} /></Field>
          </div>
          <div className="split">
            <Field label="Send as" id="sf" hint='Shown to customers, e.g. "Acme Sales <sales@acme.com>". Defaults to the username.'>
              <input id="sf" type="text" value={f.smtp_from} disabled={!canEdit} onChange={set("smtp_from")} />
            </Field>
            <Field label="Password" id="spw" hint={creds.smtp_password?.configured ? "Leave empty to keep the current one." : "Use an app password where your provider offers one."}>
              <input id="spw" type="password" autoComplete="new-password" value={smtpPw} disabled={!canEdit}
                     onChange={(e) => setSmtpPw(e.target.value)} />
            </Field>
          </div>
          {canEdit && <button className="primary" disabled={!!busy}>{busy === "smtp" && <Spinner />} Save and test</button>}
          <TestResult r={result.smtp} />
        </form>
      </Card>
      <Card title="Receiving RFQs (IMAP)" sub="Optional. Tradeline reads unread mail in one folder every minute, turns each request into a quote for review, and marks it read."
            right={pwState("imap_password")}>
        <form onSubmit={(e) => save("imap", e)}>
          <div className="grid-3">
            <Field label="IMAP server" id="ih"><input id="ih" type="text" value={f.imap_host} disabled={!canEdit}
                   placeholder="imap.example.com" onChange={set("imap_host")} /></Field>
            <Field label="Username" id="iu"><input id="iu" type="text" value={f.imap_user} disabled={!canEdit}
                   autoComplete="off" onChange={set("imap_user")} /></Field>
            <Field label="Folder" id="if" hint="Use a dedicated folder or alias (e.g. a rule that files quotes@ into RFQ).">
              <input id="if" type="text" value={f.imap_folder} disabled={!canEdit} onChange={set("imap_folder")} />
            </Field>
          </div>
          <Field label="Password" id="ipw" hint={creds.imap_password?.configured ? "Leave empty to keep the current one." : "Port 993 (SSL) is used."}>
            <input id="ipw" type="password" autoComplete="new-password" value={imapPw} disabled={!canEdit}
                   onChange={(e) => setImapPw(e.target.value)} />
          </Field>
          <div className="row">
            {canEdit && <button className="primary" disabled={!!busy}>{busy === "imap" && <Spinner />} Save and test</button>}
            <span className="spacer" />
            <span className={`pill ${inboxOn ? "ok" : ""}`}>{inboxOn ? "Reading the inbox" : "Not reading"}</span>
            {canEdit && (
              <button type="button" onClick={toggleInbox}
                      disabled={!!busy || (!inboxOn && !(creds.imap_password?.configured && cfg.imap_host))}>
                {busy === "inbox" && <Spinner />} {inboxOn ? "Stop reading" : "Start reading RFQs"}
              </button>
            )}
          </div>
          <TestResult r={result.imap} />
        </form>
      </Card>
    </div>
  );
}

function TestResult({ r }: { r?: { ok: boolean; message: string } }) {
  if (!r) return null;
  return (
    <p className={`small-text ${r.ok ? "ok-text" : "error"}`} role="status" style={{ marginTop: 10 }}>
      {r.ok ? "✓ " : ""}
      {r.message}
    </p>
  );
}

// ---- setup checklist (overview) ------------------------------------------------------------------

export function SetupChecklist({ setup }: { setup: SetupData }) {
  if (setup.done === setup.total) return null;
  return (
    <Card title="Set up Tradeline for your company" sub={`${setup.done} of ${setup.total} done`}
          right={<div className="progress" style={{ width: 120 }}><span style={{ width: `${(100 * setup.done) / setup.total}%` }} /></div>}
          flush>
      <ul className="checklist">
        {setup.steps.map((s) => (
          <li key={s.key} className={s.done ? "done" : ""}>
            <span className="tick" aria-hidden="true">{s.done ? "✓" : ""}</span>
            <a href={`#/${s.to}`}>{s.label}</a>
            {s.optional && <span className="muted small-text">optional</span>}
            <span className="spacer" />
            {s.detail && <span className="muted small-text">{s.detail}</span>}
          </li>
        ))}
      </ul>
    </Card>
  );
}
