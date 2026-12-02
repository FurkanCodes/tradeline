-- RFQ-to-quote. Prices are NUMERIC (never float); price_breaks is [{min_qty, unit_price}]
-- in selling units. A product is sold in `uom` units of `pack_qty` pieces ("box" of 100).
CREATE TABLE IF NOT EXISTS rfq_products (
    sku            TEXT PRIMARY KEY,
    mpn            TEXT NOT NULL,
    manufacturer   TEXT NOT NULL,
    aliases        TEXT[] NOT NULL DEFAULT '{}',
    description    TEXT NOT NULL,
    uom            TEXT NOT NULL DEFAULT 'ea',
    pack_qty       INT NOT NULL DEFAULT 1 CHECK (pack_qty >= 1),
    list_price     NUMERIC(12, 2) NOT NULL CHECK (list_price >= 0),
    price_breaks   JSONB NOT NULL DEFAULT '[]'::jsonb,
    stock          INT NOT NULL DEFAULT 0,
    lead_time_days INT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS rfq_customers (
    domain       TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    tier         TEXT NOT NULL,
    discount_pct NUMERIC(5, 2) NOT NULL DEFAULT 0 CHECK (discount_pct >= 0 AND discount_pct < 100)
);

CREATE TABLE IF NOT EXISTS rfq_requests (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by  TEXT NOT NULL,
    message_id  TEXT UNIQUE,
    sender      TEXT NOT NULL,
    subject     TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL,
    attachments JSONB NOT NULL DEFAULT '[]'::jsonb,
    status      TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processing', 'done', 'failed')),
    error       TEXT
);

CREATE TABLE IF NOT EXISTS rfq_quotes (
    id          BIGSERIAL PRIMARY KEY,
    request_id  UUID NOT NULL UNIQUE REFERENCES rfq_requests (id) ON DELETE CASCADE,
    status      TEXT NOT NULL CHECK (status IN ('draft', 'needs_review', 'approved')),
    customer    JSONB NOT NULL,
    lines       JSONB NOT NULL DEFAULT '[]'::jsonb,
    flags       JSONB NOT NULL DEFAULT '[]'::jsonb,
    extraction  JSONB,
    reply       JSONB,
    subtotal    NUMERIC(12, 2) NOT NULL,
    discount    NUMERIC(12, 2) NOT NULL,
    total       NUMERIC(12, 2) NOT NULL,
    currency    TEXT NOT NULL DEFAULT 'USD',
    usage       JSONB NOT NULL DEFAULT '{}'::jsonb,
    approved_by TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS rfq_quotes_review ON rfq_quotes (status, created_at) WHERE status = 'needs_review';

-- Imported catalogs (CSV): a display name, any extra columns as attributes, and when the row last changed.
ALTER TABLE rfq_products ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT '';
ALTER TABLE rfq_products ADD COLUMN IF NOT EXISTS attributes JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE rfq_products ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

-- rfq_customers.domain is the account key: an email domain ("acme.com") or one buyer's address
-- ("buyer@acme.com"); an address wins over its domain.
ALTER TABLE rfq_customers ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

-- Contract (net) prices per customer and SKU, per selling unit. They replace quantity breaks and
-- the customer's discount for that SKU.
CREATE TABLE IF NOT EXISTS rfq_contract_prices (
    customer   TEXT NOT NULL REFERENCES rfq_customers (domain) ON DELETE CASCADE,
    sku        TEXT NOT NULL,
    unit_price NUMERIC(12, 2) NOT NULL CHECK (unit_price >= 0),
    PRIMARY KEY (customer, sku)
);
