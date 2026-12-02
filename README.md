# Tradeline

Four Claude-powered systems that take over manual operations work at a B2B seller: a
distributor, manufacturer or wholesaler of any kind. Each one has a measured eval.

Nothing is hard-wired to one industry. In the console you describe your company, define your
product types and the specs that matter (or let Claude propose them from a sample of your
feed), import your own price list and customer accounts, and say what a good lead looks like.
Every prompt is built from that. Approved quotes and lead replies go out from your own mailbox
over SMTP, RFQs can be read straight from an IMAP folder, and approved products publish to
your Shopify store as drafts. A sample industrial-distributor setup (the one the eval sets were
labeled against) can be loaded with one click to try it first.

| System | Manual work it replaces | Shape |
| :--- | :--- | :--- |
| [Catalog enrichment](src/tradeline/catalog) | Turning messy supplier feeds into publishable product pages with filterable specs | Batch pipeline on a queue, with a human review queue |
| [RFQ to quote](src/tradeline/rfq) | Reading quote-request emails, finding each part, pricing it, writing the reply | Multi-step workflow with a tool-using matching agent |
| [Store-ops MCP server](src/tradeline/storeops) | Answering "what's stuck, what's running out" and making routine store changes | MCP server for Claude Code / Desktop / any MCP client |
| [Lead enrichment](src/tradeline/leads) | Researching inbound leads, scoring fit and drafting the first reply | Signed webhook → Redis Streams → worker |

## The design rule: the model reads, code decides

Claude is very good at reading messy human text. Prices, stock, specs and money are not
left to it:

- **Every fact is grounded.** Each extracted spec, lead signal and quote line has to quote
  its source. Python checks the quote is really in the source and that each number in the
  value appears in that quote. Specs, signals and lines that fail are rejected or routed to a human.
- **Money is deterministic.** Pack conversion, price breaks, tier discounts and totals are
  computed with `Decimal`. The model never computes a price, and a drafted reply is rejected if it
  states an amount that isn't on the computed quote.
- **Writes need a human.** The MCP server's write tools ask the person through the client to
  approve the exact change, using MCP elicitation. If the client can't do that, the change
  waits until someone approves it with a signed, single-use token. Read-only mode and
  per-call limits sit underneath.
- **Inbound text is untrusted.** Emails, supplier rows, form posts and fetched web pages
  are wrapped in tags as data. Each eval set includes prompt-injection cases.
- **Uncertainty goes to a person, not to production.** Low confidence, missing
  required data, ambiguity, refusals and failed checks all land in a review queue with
  the reasons attached.

## Architecture

```
FastAPI (JWT + scopes) ──► Postgres (psycopg3, plain parameterized SQL, audit_log)
        │
        └─► Redis Streams queue (idempotent enqueue, retries, dead letters, crash reclaim)
                    │
                 workers ──► core.llm ──► Claude (structured outputs, tool use,
                                          prompt caching, server-side fallbacks, cost metering)
MCP server (stdio / streamable HTTP with bearer auth) ──► same store logic
```

`src/tradeline/core/` holds the shared pieces: a narrow `LLM` interface
(`structured()` for typed output, `agent()` for a tool-use loop) with a `FakeLLM` for
tests, plus the eval harness, the queue, JWT auth and the database layer.

## Evals

Each system ships a hand-labeled eval set in `evals/<system>/cases.json`. The data is
synthetic and written for this project; no client data is used. Every eval includes hard
cases: missing or conflicting specs, competitor cross-references, parts we don't carry,
pack units, disqualified leads, and prompt injections.

```bash
tradeline eval catalog
tradeline eval rfq
tradeline eval leads
tradeline eval storeops --embedded-db
```

Reports are written to `evals/results/<system>-latest.md`, with the full per-case JSON
alongside, and include cost per case. Results: see [RESULTS.md](RESULTS.md).

## Run it

```bash
docker compose up --build        # then open http://localhost:8000
docker compose logs api          # shows the one-time setup code for the first admin account
```

No `.env` is needed. Secrets (session signing, encryption key) are generated on first start
and kept in a Docker volume. You add your Anthropic API key in the console under
**Settings**. The stack is Postgres, Redis, the API with the web console on :8000, two workers,
and the store-ops MCP server on :8001.

**Without Docker** (Python 3.12 via `uv`, Node 20+):

```bash
cd frontend && npm install && npm run build && cd ..
uv sync
uv run tradeline dev             # embedded Postgres + in-memory queue + worker, one process
```

To work on the UI with hot reload, run `uv run tradeline dev --no-browser`, then `npm run dev`
in `frontend/` and open http://localhost:5173.

To add the store-ops server to Claude Code:

```bash
claude mcp add tradeline-storeops -- uv run --directory /path/to/tradeline tradeline mcp
```

## The console

A React + TypeScript app (Vite) in `frontend/`, served by FastAPI:

- **Overview**: a setup checklist until your company is set up, then what's waiting for a
  person across all four systems, spend, and recent activity.
- **Catalog**: upload a supplier CSV, watch it process, and review flagged products side by side.
  The supplier text has the evidence for each extracted spec highlighted. Export approved
  products as a Shopify CSV, or publish them straight to your store as drafts.
- **Quotes**: paste an RFQ email to get the matched lines, deterministic pricing, the flags to
  check and a draft reply, then approve it and send it from your mailbox. With IMAP on, RFQs
  arriving in a folder become quotes on their own.
- **Price list**: import your products and prices (CSV from your ERP or a spreadsheet) and your
  customer accounts with tier discounts or contract prices. Quotes are priced from these.
- **Leads**: import a CSV and see each lead's tier, the quoted signals behind it, and the
  draft first reply, which you can edit and send.
- **Store ops**: live store numbers, an assistant that answers from the store's tools, and an
  approval queue for every change it proposes.
- **Settings**: company profile, product types, lead criteria, email (SMTP/IMAP with presets
  for Google Workspace, Microsoft 365, Zoho and Fastmail), API keys (encrypted at rest with Fernet, never returned, checked with Anthropic
  before saving), model choice, Shopify connection, and people (admin or member roles).

Sign-in uses an HttpOnly, SameSite=Strict session cookie, plus a CSRF header on every write.
Failed sign-ins are rate limited, and changing a password ends the user's other sessions.
Integrations can still use bearer tokens (`tradeline token`). The first admin account needs a
setup code printed in the server log, so a freshly exposed server can't be claimed by a
stranger.

## Tests

```bash
uv run pytest      # 111 tests; real Postgres (embedded locally, a service container in CI), no API key needed
uv run ruff check src tests
```

The tests replace Claude with `FakeLLM` so they're free and deterministic. They cover the
code around the model: validation, routing, pricing, queue retries, auth, webhook
signatures, SSRF protection, write approvals, and the console's sign-in, CSRF and key encryption.

## Stack

Python 3.12 · Anthropic SDK (Claude Opus 5.5) · FastAPI · PostgreSQL · Redis Streams ·
MCP Python SDK · Pydantic · rapidfuzz · httpx · Docker · GitHub Actions
