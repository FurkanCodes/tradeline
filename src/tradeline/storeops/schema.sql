-- Demo store (the DemoStore adapter) plus the pending write actions every adapter shares.
CREATE TABLE IF NOT EXISTS storeops_meta (
    key   TEXT PRIMARY KEY,
    value JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS storeops_products (
    sku   TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    price NUMERIC(12, 2) NOT NULL
);

CREATE TABLE IF NOT EXISTS storeops_inventory (
    sku        TEXT PRIMARY KEY REFERENCES storeops_products (sku) ON DELETE CASCADE,
    on_hand    INT NOT NULL CHECK (on_hand >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS storeops_orders (
    number             INT PRIMARY KEY,
    customer           TEXT NOT NULL,
    email              TEXT NOT NULL DEFAULT '',
    created_at         TIMESTAMPTZ NOT NULL,
    financial_status   TEXT NOT NULL CHECK (financial_status IN ('paid', 'pending', 'refunded', 'partially_refunded')),
    fulfillment_status TEXT NOT NULL CHECK (fulfillment_status IN ('unfulfilled', 'partial', 'fulfilled')),
    on_hold            BOOLEAN NOT NULL DEFAULT false,
    hold_reason        TEXT,
    cancelled          BOOLEAN NOT NULL DEFAULT false,
    total              NUMERIC(12, 2) NOT NULL,
    note               TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS storeops_orders_created ON storeops_orders (created_at DESC);

CREATE TABLE IF NOT EXISTS storeops_order_lines (
    order_number INT NOT NULL REFERENCES storeops_orders (number) ON DELETE CASCADE,
    line_no      INT NOT NULL,
    sku          TEXT NOT NULL,
    title        TEXT NOT NULL,
    quantity     INT NOT NULL CHECK (quantity > 0),
    unit_price   NUMERIC(12, 2) NOT NULL,
    PRIMARY KEY (order_number, line_no)
);

-- A write the model asked for. It runs only after a human approves it (elicitation or a
-- signed confirmation token); the row makes each approval single-use.
CREATE TABLE IF NOT EXISTS storeops_pending_actions (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL,
    requested_by TEXT NOT NULL,
    action       TEXT NOT NULL,
    args         JSONB NOT NULL,
    preview      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'executing', 'executed', 'failed', 'rejected')),
    decided_by   TEXT,
    decided_at   TIMESTAMPTZ,
    result       JSONB
);
CREATE INDEX IF NOT EXISTS storeops_pending_open ON storeops_pending_actions (created_at DESC) WHERE status = 'pending';
-- Databases created before 'rejected' existed: widen the check in place.
ALTER TABLE storeops_pending_actions DROP CONSTRAINT IF EXISTS storeops_pending_actions_status_check;
ALTER TABLE storeops_pending_actions ADD CONSTRAINT storeops_pending_actions_status_check
    CHECK (status IN ('pending', 'executing', 'executed', 'failed', 'rejected'));
