import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api, errorText } from "./api";

// ---- routing: hash based, so console paths never collide with API paths -------------

export function useRoute(): string[] {
  const read = () => (window.location.hash.replace(/^#\/?/, "") || "overview").split("/");
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}

export const go = (path: string) => {
  window.location.hash = `#/${path}`;
};

// ---- data loading ---------------------------------------------------------------------

/** Load ``path``; reload every ``pollMs`` while ``shouldPoll(data)`` says work is in flight. */
export function useApi<T>(path: string | null, opts: { pollMs?: number; shouldPoll?: (d: T) => boolean } = {}) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const optsRef = useRef(opts);
  optsRef.current = opts;

  const reload = useCallback(async () => {
    if (!path) return;
    try {
      setData(await api<T>(path));
      setError(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  }, [path]);

  useEffect(() => {
    setLoading(true);
    void reload();
  }, [reload]);

  useEffect(() => {
    const { pollMs, shouldPoll } = optsRef.current;
    if (!pollMs || data === null) return;
    if (shouldPoll && !shouldPoll(data)) return;
    const t = window.setTimeout(() => {
      if (document.visibilityState === "visible") void reload();
      else setData((d) => (d === null ? d : ({ ...(d as object) } as T))); // re-arm while hidden
    }, pollMs);
    return () => window.clearTimeout(t);
  }, [data, reload]);

  return { data, error, loading, reload, setData };
}

// ---- toasts ---------------------------------------------------------------------------

type Toast = { id: number; text: string; bad?: boolean };
const ToastCtx = createContext<(text: string, bad?: boolean) => void>(() => {});
export const useToast = () => useContext(ToastCtx);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((text: string, bad = false) => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, text, bad }]);
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), bad ? 7000 : 3500);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div id="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast${t.bad ? " bad" : ""}`}>
            {t.text}
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

/** Run an action with a busy flag; errors become a red toast. */
export function useAction() {
  const toast = useToast();
  const [busy, setBusy] = useState<string | null>(null);
  const run = useCallback(
    async <T,>(key: string, fn: () => Promise<T>, done?: string): Promise<T | undefined> => {
      setBusy(key);
      try {
        const out = await fn();
        if (done) toast(done);
        return out;
      } catch (e) {
        toast(errorText(e), true);
        return undefined;
      } finally {
        setBusy(null);
      }
    },
    [toast],
  );
  return { busy, run };
}

// ---- building blocks ------------------------------------------------------------------

export function Card(props: { title?: ReactNode; sub?: ReactNode; right?: ReactNode; flush?: boolean; children?: ReactNode }) {
  return (
    <section className="card">
      {(props.title || props.right) && (
        <div className="hd">
          <div>
            {props.title && <h2>{props.title}</h2>}
            {props.sub && <p>{props.sub}</p>}
          </div>
          <span className="spacer" />
          {props.right}
        </div>
      )}
      <div className={`bd${props.flush ? " flush" : ""}`}>{props.children}</div>
    </section>
  );
}

export function PageHead(props: { title: string; sub?: ReactNode; right?: ReactNode }) {
  return (
    <header className="page-head">
      <div>
        <h1>{props.title}</h1>
        {props.sub && <p>{props.sub}</p>}
      </div>
      {props.right}
    </header>
  );
}

export function Empty(props: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <strong>{props.title}</strong>
      {props.children}
    </div>
  );
}

export const Spinner = () => <span className="spin" aria-hidden="true" />;

export function Loading({ error, loading }: { error: string | null; loading: boolean }) {
  if (error) return <div className="empty" role="alert">Couldn't load this: {error}</div>;
  if (loading) return <div className="empty"><Spinner /> Loading…</div>;
  return null;
}

const TONES: Record<string, string> = {
  approved: "ok", done: "ok", ready: "ok", executed: "ok", draft: "info",
  needs_review: "warn", queued: "", running: "info", processing: "info", pending: "warn",
  failed: "bad", rejected: "bad", disqualified: "bad",
};
const LABELS: Record<string, string> = {
  needs_review: "Needs review", draft: "Ready to send", approved: "Approved", queued: "Queued",
  running: "Running", processing: "Processing", done: "Done", failed: "Failed", rejected: "Rejected",
  ready: "Ready", disqualified: "Disqualified", pending: "Waiting", executed: "Done",
};
export function Status({ value }: { value: string | null | undefined }) {
  if (!value) return null;
  const busy = ["queued", "running", "processing"].includes(value);
  return (
    <span className={`pill ${TONES[value] ?? ""}`}>
      {busy && <Spinner />}
      {LABELS[value] ?? value}
    </span>
  );
}

/** ``text`` with every evidence quote that appears in it highlighted. */
export function Highlight({ text, quotes }: { text: string; quotes: string[] }) {
  const lower = text.toLowerCase();
  const ranges: [number, number][] = [];
  for (const q of quotes) {
    const needle = q.trim().toLowerCase();
    if (needle.length < 2) continue;
    const at = lower.indexOf(needle);
    if (at >= 0) ranges.push([at, at + needle.length]);
  }
  ranges.sort((a, b) => a[0] - b[0]);
  const parts: ReactNode[] = [];
  let pos = 0;
  ranges.forEach(([s, e], i) => {
    if (e <= pos) return;
    const start = Math.max(s, pos);
    if (start > pos) parts.push(text.slice(pos, start));
    parts.push(<mark key={i}>{text.slice(start, e)}</mark>);
    pos = e;
  });
  parts.push(text.slice(pos));
  return <>{parts}</>;
}

// ---- formatting -------------------------------------------------------------------------

export const money = (v: string | number | null | undefined, currency = "USD") =>
  v === null || v === undefined || v === ""
    ? "—"
    : new Intl.NumberFormat(undefined, { style: "currency", currency }).format(Number(v));

export const usd = (v: number | undefined) =>
  v === undefined ? "—" : v < 0.01 && v > 0 ? "<$0.01" : `$${v.toFixed(v < 1 ? 3 : 2)}`;

export function ago(iso: string | null | undefined): string {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

export const human = (s: string) => s.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

/** Download text as a file (used for the Shopify export). */
export function download(name: string, text: string, type = "text/csv") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  a.click();
  URL.revokeObjectURL(url);
}

export function FileDrop(props: { accept: string; label: string; onFile: (f: File) => void; disabled?: boolean }) {
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  return (
    <div
      className={`file-drop${over ? " over" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        const f = e.dataTransfer.files[0];
        if (f && !props.disabled) props.onFile(f);
      }}
    >
      <p>Drop a CSV here, or</p>
      <div className="row" style={{ justifyContent: "center", marginTop: 8 }}>
        <button type="button" disabled={props.disabled} onClick={() => input.current?.click()}>
          {props.label}
        </button>
      </div>
      <input
        ref={input}
        type="file"
        accept={props.accept}
        hidden
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) props.onFile(f);
          e.target.value = "";
        }}
      />
    </div>
  );
}
