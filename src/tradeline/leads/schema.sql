CREATE TABLE IF NOT EXISTS leads (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    source       TEXT NOT NULL CHECK (source IN ('web_form', 'csv_import')),
    dedupe_key   TEXT NOT NULL UNIQUE,
    email_domain TEXT NOT NULL,
    lead         JSONB NOT NULL,
    status       TEXT NOT NULL DEFAULT 'queued'
                 CHECK (status IN ('queued', 'failed', 'ready', 'needs_review', 'disqualified')),
    tier         TEXT CHECK (tier IN ('A', 'B', 'C', 'D')),
    scoring      JSONB,
    enrichment   JSONB,
    reply        JSONB,
    issues       JSONB NOT NULL DEFAULT '[]'::jsonb,
    usage        JSONB NOT NULL DEFAULT '{}'::jsonb,
    attempts     INT NOT NULL DEFAULT 0,
    error        TEXT
);
CREATE INDEX IF NOT EXISTS leads_tier_status ON leads (tier, status, received_at DESC);
