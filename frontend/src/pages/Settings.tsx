import { useState, type FormEvent, type ReactNode } from "react";
import { api } from "../api";
import type { ConfigItem, Credential, Me, User } from "../types";
import { Card, Empty, Loading, PageHead, Spinner, ago, useAction, useApi, useToast } from "../ui";
import { CompanySection, EmailSection, LeadsSection, ProductTypesSection } from "./Workspace";

const TABS = [
  { path: "", label: "Keys and people" },
  { path: "company", label: "Company" },
  { path: "products", label: "Product types" },
  { path: "leads", label: "Lead criteria" },
  { path: "email", label: "Email" },
];

type SettingsData = { credentials: Credential[]; config: ConfigItem[] };

const MODEL_NOTES: Record<string, string> = {
  "claude-opus-5-5": "Most accurate. Best for catalog and quotes.",
  "claude-sonnet-5-5": "About half the cost, slightly less accurate.",
  "claude-haiku-5-5": "Cheapest and fastest; fine for trying things out.",
};

export function SettingsPage({ me, route, onChange }: { me: Me; route: string[]; onChange: () => void }) {
  const isAdmin = me.scopes.includes("settings:write");
  const tab = TABS.some((t) => t.path === route[1]) ? route[1] : "";
  const head = (
    <>
      <PageHead title="Settings" sub="Tradeline works as your company: these settings are what every Claude prompt is built from." />
      <nav className="tabs" aria-label="Settings sections">
        {TABS.map((t) => (
          <a key={t.path} href={`#/settings${t.path ? "/" + t.path : ""}`} aria-current={tab === t.path ? "page" : undefined}>
            {t.label}
          </a>
        ))}
      </nav>
    </>
  );
  const section = {
    company: <CompanySection canEdit={isAdmin} onSaved={onChange} />,
    products: <ProductTypesSection canEdit={isAdmin} onSaved={onChange} />,
    leads: <LeadsSection canEdit={isAdmin} onSaved={onChange} />,
    email: <EmailSection canEdit={isAdmin} onSaved={onChange} />,
  }[tab];
  if (section) {
    return (
      <div className="stack">
        {head}
        {section}
      </div>
    );
  }
  return <KeysAndPeople me={me} head={head} isAdmin={isAdmin} onChange={onChange} />;
}

function KeysAndPeople({ me, head, isAdmin, onChange }: { me: Me; head: ReactNode; isAdmin: boolean; onChange: () => void }) {
  const settings = useApi<SettingsData>("/api/settings");
  const reload = () => {
    void settings.reload();
    onChange();
  };
  return (
    <div className="stack">
      {head}
      <p className="muted small-text">
        API keys and passwords are encrypted before they're stored and never shown again; only the last four characters
        are kept for reference.
      </p>
      <Loading error={settings.error} loading={settings.loading && !settings.data} />
      {settings.data && (
        <>
          {settings.data.credentials.filter((c) => !c.name.endsWith("_password")).map((c) => (
            <CredentialCard key={c.name} cred={c} canEdit={isAdmin} onSaved={reload} />
          ))}
          <ConfigCard items={settings.data.config} canEdit={isAdmin} onSaved={reload} />
        </>
      )}
      {me.scopes.includes("users:write") && <UsersCard me={me} />}
      {me.user.role !== "token" && <PasswordCard />}
    </div>
  );
}

function CredentialCard({ cred, canEdit, onSaved }: { cred: Credential; canEdit: boolean; onSaved: () => void }) {
  const [value, setValue] = useState("");
  const [test, setTest] = useState<{ ok: boolean; message: string } | null>(null);
  const { busy, run } = useAction();
  const isAnthropic = cred.name === "anthropic_api_key";
  const path = `/api/settings/credentials/${cred.name}`;

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (isAnthropic) {
      const result = await run("test", () => api<{ ok: boolean; message: string }>(`${path}/test`, { json: { value } }));
      if (!result) return;
      setTest(result);
      if (!result.ok) return;
    }
    const ok = await run("save", () => api(path, { method: "PUT", json: { value } }), `${cred.label} saved`);
    if (ok) {
      setValue("");
      onSaved();
    }
  };
  const remove = async () => {
    if (!window.confirm(`Remove the ${cred.label.toLowerCase()}?`)) return;
    if (await run("remove", () => api(path, { method: "DELETE" }), `${cred.label} removed`)) onSaved();
  };
  const testCurrent = async () => {
    const result = await run("test", () => api<{ ok: boolean; message: string }>(`${path}/test`, { json: {} }));
    if (result) setTest(result);
  };

  return (
    <Card
      title={cred.label}
      sub={cred.help}
      right={
        cred.configured ? (
          <span className="pill ok">{cred.source === "console" ? "Set" : "Set in environment"}</span>
        ) : (
          <span className="pill warn">Not set</span>
        )
      }
    >
      {cred.configured && (
        <div className="row" style={{ marginBottom: 14 }}>
          <code>{cred.hint}</code>
          <span className="muted small-text">
            {cred.source === "console"
              ? `Added by ${cred.updated_by} ${ago(cred.updated_at)}`
              : `From the ${cred.env} environment variable. A key saved here replaces it.`}
          </span>
          <span className="spacer" />
          {isAnthropic && (
            <button className="small" onClick={testCurrent} disabled={!!busy}>
              {busy === "test" && !value && <Spinner />} Test
            </button>
          )}
          {canEdit && cred.source === "console" && (
            <button className="small danger" onClick={remove} disabled={!!busy}>Remove</button>
          )}
        </div>
      )}
      {canEdit ? (
        <form onSubmit={save} className="row" style={{ alignItems: "flex-start" }}>
          <div style={{ flex: 1, minWidth: 240 }}>
            <label htmlFor={cred.name} className="sr-only">{cred.label}</label>
            <input
              id={cred.name}
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder={cred.configured ? "Paste a new key to replace it" : isAnthropic ? "sk-ant-…" : "shpat_…"}
              value={value}
              onChange={(e) => {
                setValue(e.target.value);
                setTest(null);
              }}
            />
            {isAnthropic && (
              <p className="hint">
                Create one at console.anthropic.com → API keys. It's checked with Anthropic before it's saved (this
                costs nothing).
              </p>
            )}
          </div>
          <button className="primary" disabled={!value.trim() || !!busy}>
            {(busy === "save" || (busy === "test" && value)) && <Spinner />}
            {isAnthropic ? "Check and save" : "Save"}
          </button>
        </form>
      ) : (
        <p className="muted">Only an admin can change API keys.</p>
      )}
      {test && (
        <p className={`small-text ${test.ok ? "ok-text" : "error"}`} role="status" style={{ marginTop: 10 }}>
          {test.ok ? "✓ " : ""}
          {test.message}
        </p>
      )}
    </Card>
  );
}

function ConfigCard({ items, canEdit, onSaved }: { items: ConfigItem[]; canEdit: boolean; onSaved: () => void }) {
  const { busy, run } = useAction();
  const byKey = Object.fromEntries(items.map((i) => [i.key, i]));
  const [shop, setShop] = useState(byKey.shopify_shop?.value ?? "");
  const save = async (key: string, value: string) => {
    if (await run(key, () => api(`/api/settings/config/${key}`, { method: "PUT", json: { value } }), "Saved")) onSaved();
  };
  const model = byKey.model;
  const backend = byKey.storeops_backend;
  return (
    <Card title="Claude and store">
      <div className="split">
        <div className="field">
          <label htmlFor="model">{model.label}</label>
          <select id="model" value={model.value} disabled={!canEdit || !!busy}
                  onChange={(e) => save("model", e.target.value)}>
            {model.choices.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
          <p className="hint">{MODEL_NOTES[model.value] ?? ""}</p>
        </div>
        <div className="field">
          <label htmlFor="backend">{backend.label}</label>
          <select id="backend" value={backend.value} disabled={!canEdit || !!busy}
                  onChange={(e) => save("storeops_backend", e.target.value)}>
            <option value="demo">Demo store (sample data)</option>
            <option value="shopify">My Shopify store</option>
          </select>
          <p className="hint">Shopify needs the store domain below and an Admin API access token above.</p>
        </div>
      </div>
      <form
        className="row"
        style={{ alignItems: "flex-end" }}
        onSubmit={(e) => {
          e.preventDefault();
          void save("shopify_shop", shop);
        }}
      >
        <div style={{ flex: 1, minWidth: 240 }}>
          <label htmlFor="shop">Shopify store domain</label>
          <input id="shop" type="text" placeholder="your-store.myshopify.com" value={shop} disabled={!canEdit}
                 onChange={(e) => setShop(e.target.value)} />
        </div>
        {canEdit && <button disabled={!!busy || shop === (byKey.shopify_shop?.value ?? "")}>Save domain</button>}
      </form>
    </Card>
  );
}

function UsersCard({ me }: { me: Me }) {
  const users = useApi<User[]>("/api/users");
  const { busy, run } = useAction();
  const [form, setForm] = useState({ name: "", email: "", password: "", role: "member" });
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  const add = async (e: FormEvent) => {
    e.preventDefault();
    if (await run("add", () => api("/api/users", { json: form }), `Added ${form.email}`)) {
      setForm({ name: "", email: "", password: "", role: "member" });
      void users.reload();
    }
  };
  const remove = async (u: User) => {
    if (!window.confirm(`Remove ${u.email}? They will be signed out.`)) return;
    if (await run(`rm${u.id}`, () => api(`/api/users/${u.id}`, { method: "DELETE" }), `Removed ${u.email}`)) {
      void users.reload();
    }
  };
  return (
    <Card title="People" sub="Members use every system. Admins can also change API keys, settings and people." flush>
      <Loading error={users.error} loading={users.loading && !users.data} />
      {users.data && (
        <table>
          <thead>
            <tr><th>Name</th><th>Email</th><th>Role</th><th>Last sign-in</th><th /></tr>
          </thead>
          <tbody>
            {users.data.map((u) => (
              <tr key={u.id}>
                <td>{u.name}</td>
                <td>{u.email}</td>
                <td><span className={`pill ${u.role === "admin" ? "info" : ""}`}>{u.role}</span></td>
                <td className="muted">{ago(u.last_login_at) || "Never"}</td>
                <td className="num">
                  {u.id !== me.user.id && (
                    <button className="small danger" disabled={!!busy} onClick={() => remove(u)}>Remove</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form onSubmit={add} className="pad" style={{ borderTop: "1px solid var(--line)" }}>
        <h3 style={{ marginBottom: 10 }}>Add a person</h3>
        <div className="grid-4">
          <input aria-label="Name" type="text" placeholder="Name" required value={form.name} onChange={set("name")} />
          <input aria-label="Email" type="email" placeholder="Email" required value={form.email} onChange={set("email")} />
          <input aria-label="Temporary password" type="password" placeholder="Temporary password (10+ chars)"
                 required minLength={10} autoComplete="new-password" value={form.password} onChange={set("password")} />
          <div className="row" style={{ flexWrap: "nowrap" }}>
            <select aria-label="Role" value={form.role} onChange={set("role")}>
              <option value="member">Member</option>
              <option value="admin">Admin</option>
            </select>
            <button className="primary" disabled={!!busy}>{busy === "add" && <Spinner />} Add</button>
          </div>
        </div>
      </form>
      {users.data?.length === 0 && <Empty title="No people yet" />}
    </Card>
  );
}

function PasswordCard() {
  const toast = useToast();
  const { busy, run } = useAction();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (await run("pw", () => api("/api/auth/password", { json: { current, new: next } }))) {
      toast("Password changed. Other sessions were signed out.");
      setCurrent("");
      setNext("");
    }
  };
  return (
    <Card title="Your password">
      <form onSubmit={submit} className="row" style={{ alignItems: "flex-end" }}>
        <div style={{ flex: 1, minWidth: 200 }}>
          <label htmlFor="cur">Current password</label>
          <input id="cur" type="password" autoComplete="current-password" required value={current}
                 onChange={(e) => setCurrent(e.target.value)} />
        </div>
        <div style={{ flex: 1, minWidth: 200 }}>
          <label htmlFor="new">New password</label>
          <input id="new" type="password" autoComplete="new-password" minLength={10} required value={next}
                 onChange={(e) => setNext(e.target.value)} />
        </div>
        <button disabled={!!busy}>{busy === "pw" && <Spinner />} Change password</button>
      </form>
    </Card>
  );
}
