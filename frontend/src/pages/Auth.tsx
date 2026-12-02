import { useEffect, useState, type FormEvent } from "react";
import { api, errorText } from "../api";
import { Spinner } from "../ui";

export function AuthScreen({ onSignedIn }: { onSignedIn: () => void }) {
  const [needsSetup, setNeedsSetup] = useState<boolean | null>(null);
  useEffect(() => {
    api<{ needs_setup: boolean }>("/api/auth/state")
      .then((s) => setNeedsSetup(s.needs_setup))
      .catch(() => setNeedsSetup(false));
  }, []);
  if (needsSetup === null) return <div className="boot"><Spinner /> Loading…</div>;
  return (
    <div className="auth">
      <section className="card">
        <div className="bd">
          <div className="brand" style={{ padding: "0 0 16px" }}>
            <img src="/static/favicon.svg" alt="" /> Tradeline
          </div>
          {needsSetup ? <Setup onDone={onSignedIn} /> : <Login onDone={onSignedIn} />}
        </div>
      </section>
    </div>
  );
}

function useSubmit(path: string, body: () => unknown, onDone: () => void) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api(path, { json: body() });
      onDone();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  return { error, busy, submit };
}

function Login({ onDone }: { onDone: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const { error, busy, submit } = useSubmit("/api/auth/login", () => ({ email, password }), onDone);
  return (
    <form onSubmit={submit}>
      <h1>Sign in</h1>
      <p className="lede">Use the account your Tradeline admin created for you.</p>
      <div className="field">
        <label htmlFor="email">Email</label>
        <input id="email" type="email" autoComplete="username" required value={email}
               onChange={(e) => setEmail(e.target.value)} autoFocus />
      </div>
      <div className="field">
        <label htmlFor="pw">Password</label>
        <input id="pw" type="password" autoComplete="current-password" required value={password}
               onChange={(e) => setPassword(e.target.value)} />
      </div>
      <button className="primary wide" disabled={busy}>{busy && <Spinner />} Sign in</button>
      <p className="error" role="alert">{error}</p>
    </form>
  );
}

function Setup({ onDone }: { onDone: () => void }) {
  const [form, setForm] = useState({ setup_code: "", name: "", email: "", password: "" });
  const { error, busy, submit } = useSubmit("/api/auth/setup", () => form, onDone);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  return (
    <form onSubmit={submit}>
      <h1>Create the admin account</h1>
      <p className="lede">
        This is the first run. Find the setup code in the server log: run <code>docker compose logs api</code>, or
        look in the terminal running <code>tradeline dev</code>.
      </p>
      <div className="field">
        <label htmlFor="code">Setup code</label>
        <input id="code" type="text" required autoComplete="one-time-code" placeholder="XXXX-XXXX-XXXX"
               value={form.setup_code} onChange={set("setup_code")} autoFocus />
      </div>
      <div className="field">
        <label htmlFor="name">Your name</label>
        <input id="name" type="text" required autoComplete="name" value={form.name} onChange={set("name")} />
      </div>
      <div className="field">
        <label htmlFor="email">Email</label>
        <input id="email" type="email" required autoComplete="username" value={form.email} onChange={set("email")} />
      </div>
      <div className="field">
        <label htmlFor="pw">Password</label>
        <input id="pw" type="password" required minLength={10} autoComplete="new-password" value={form.password}
               onChange={set("password")} />
        <p className="hint">At least 10 characters.</p>
      </div>
      <button className="primary wide" disabled={busy}>{busy && <Spinner />} Create account</button>
      <p className="error" role="alert">{error}</p>
    </form>
  );
}
