-- Shared tables: an audit log every system writes to.
CREATE TABLE IF NOT EXISTS audit_log (
    id          BIGSERIAL PRIMARY KEY,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    system      TEXT NOT NULL,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS audit_log_system_at ON audit_log (system, at DESC);

-- People who sign in to the web console. Passwords are scrypt hashes; bumping
-- session_version signs out every session of that user.
CREATE TABLE IF NOT EXISTS users (
    id              BIGSERIAL PRIMARY KEY,
    email           TEXT NOT NULL UNIQUE CHECK (email = lower(email)),
    name            TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    session_version INT NOT NULL DEFAULT 1,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at   TIMESTAMPTZ
);

-- API keys added in the console, encrypted (see core/secrets.py). Only a short hint
-- such as "sk-ant-…3f9a" is ever shown again.
CREATE TABLE IF NOT EXISTS app_credentials (
    name       TEXT PRIMARY KEY,
    ciphertext TEXT NOT NULL,
    hint       TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Non-secret settings changed in the console (model, store backend, shop domain).
CREATE TABLE IF NOT EXISTS app_config (
    key        TEXT PRIMARY KEY,
    value      JSONB NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Every email Tradeline sends: one row per (system, ref), so a quote or reply goes out once.
CREATE TABLE IF NOT EXISTS sent_emails (
    id         BIGSERIAL PRIMARY KEY,
    at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    system     TEXT NOT NULL,
    ref        TEXT NOT NULL,
    to_addr    TEXT NOT NULL,
    subject    TEXT NOT NULL,
    body       TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sent_by    TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed')),
    error      TEXT,
    UNIQUE (system, ref)
);
