# Tradeline

Four Claude-powered systems that take over manual operations work at B2B industrial
eCommerce companies (distributors and manufacturers of valves, bearings, fittings,
fasteners and motors). Each one has a measured eval.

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
cp .env.example .env          # add ANTHROPIC_API_KEY and secrets
docker compose up --build     # api :8000, mcp :8001, postgres, redis, 2 workers
```

Without Docker: `uv sync`, then `uv run tradeline serve`, `uv run tradeline worker`, or
`uv run tradeline mcp`. To add the store-ops server to Claude Code:

```bash
claude mcp add tradeline-storeops -- uv run --directory /path/to/tradeline tradeline mcp
```

## Tests

```bash
uv run pytest      # 96 tests; real Postgres (embedded locally, a service container in CI), no API key needed
uv run ruff check src tests
```

The tests replace Claude with `FakeLLM` so they're free and deterministic. They cover the
code around the model: validation, routing, pricing, queue retries, auth, webhook
signatures, SSRF protection and write approvals.

## Stack

Python 3.12 · Anthropic SDK (Claude Opus 5.5) · FastAPI · PostgreSQL · Redis Streams ·
MCP Python SDK · Pydantic · rapidfuzz · httpx · Docker · GitHub Actions
