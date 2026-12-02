import type { Overview } from "../types";
import { Card, Empty, PageHead, ago, go, human, usd } from "../ui";

export function OverviewPage({ data, error }: { data: Overview | null; error: string | null }) {
  if (error) return <div className="empty" role="alert">Couldn't load the overview: {error}</div>;
  if (!data) return null;
  const c = data.counts;
  const stats = [
    { n: c.catalog_review, l: "Products waiting for review", to: "catalog" },
    { n: c.rfq_review, l: "Quotes waiting for approval", to: "quotes" },
    { n: c.leads_hot, l: "Tier A leads ready to contact", to: "leads" },
    { n: c.storeops_pending, l: "Store changes waiting", to: "storeops" },
  ];
  const running = c.catalog_running + c.rfq_running + c.leads_running;
  const firstRun = !data.activity.some((a) => !/^(user|credential|config)\./.test(a.action));
  return (
    <div className="stack">
      <PageHead
        title="Overview"
        sub="Work Claude has prepared that needs a person, across the catalog, quotes, leads and the store."
      />
      <div className="grid-4">
        {stats.map((s) => (
          <a key={s.to} className="card stat" href={`#/${s.to}`}>
            <div className="n">{s.n}</div>
            <div className="l">{s.l}</div>
          </a>
        ))}
      </div>
      {firstRun && (
        <Card title="Get started">
          <ol className="steps">
            <li className={data.ai_ready ? "done" : ""}>
              Add your Anthropic API key in <a href="#/settings">Settings</a>.
            </li>
            <li>
              In <a href="#/catalog">Catalog</a>, run the sample supplier feed. Claude turns messy rows into product
              pages, and sends you the rows it can't verify.
            </li>
            <li>
              In <a href="#/quotes">Quotes</a>, send a sample RFQ email to get a priced quote and a draft reply.
            </li>
            <li>
              Ask the <a href="#/storeops">store-ops assistant</a> what's stuck or running low, then approve the
              changes it proposes.
            </li>
          </ol>
        </Card>
      )}
      <div className="split">
        <Card
          title="Claude"
          sub={data.ai_ready ? `Using ${data.model}` : "No API key yet"}
          right={<button className="small" onClick={() => go("settings")}>Settings</button>}
        >
          <dl className="kv">
            <dt>Status</dt>
            <dd>{data.ai_ready ? <span className="pill ok">Ready</span> : <span className="pill warn">Needs a key</span>}</dd>
            <dt>Jobs in progress</dt>
            <dd>{running}</dd>
            <dt>Spent so far</dt>
            <dd>{usd(data.spend_usd)}</dd>
          </dl>
        </Card>
        <Card title="Recent activity" flush>
          {data.activity.length === 0 ? (
            <Empty title="Nothing yet" />
          ) : (
            <ul className="activity">
              {data.activity.map((a, i) => (
                <li key={i}>
                  <time dateTime={a.at}>{ago(a.at)}</time>
                  <span>
                    <strong>{a.actor}</strong> · {human(a.action.replace(/\./g, " "))}{" "}
                    <span className="muted">({a.system})</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}
