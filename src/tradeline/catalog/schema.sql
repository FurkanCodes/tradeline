CREATE TABLE IF NOT EXISTS catalog_jobs (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by  TEXT NOT NULL,
    source_name TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
    rows_total  INT NOT NULL DEFAULT 0,
    rows_done   INT NOT NULL DEFAULT 0,
    usage       JSONB NOT NULL DEFAULT '{}'::jsonb,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS catalog_products (
    id           BIGSERIAL PRIMARY KEY,
    job_id       UUID NOT NULL REFERENCES catalog_jobs (id) ON DELETE CASCADE,
    supplier_sku TEXT NOT NULL,
    source       JSONB NOT NULL,
    enrichment   JSONB,
    status       TEXT NOT NULL CHECK (status IN ('approved', 'needs_review', 'rejected')),
    issues       JSONB NOT NULL DEFAULT '[]'::jsonb,
    attempts     INT NOT NULL DEFAULT 1,
    reviewed_by  TEXT,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, supplier_sku)
);
CREATE INDEX IF NOT EXISTS catalog_products_review ON catalog_products (status, updated_at) WHERE status = 'needs_review';

-- Shopify publishing: the product created for an approved row, so publishing again skips it.
ALTER TABLE catalog_products ADD COLUMN IF NOT EXISTS shopify_shop TEXT;
ALTER TABLE catalog_products ADD COLUMN IF NOT EXISTS shopify_product_id TEXT;
ALTER TABLE catalog_products ADD COLUMN IF NOT EXISTS shopify_published_at TIMESTAMPTZ;
