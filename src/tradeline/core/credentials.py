"""API keys and settings that people manage in the web console.

A credential added in the console wins over the environment variable of the same
purpose, so a deployment can start with keys in ``.env`` and hand them over to the
console later. Values are encrypted at rest and never returned by the API: only a
hint (``sk-ant-…3f9a``) and where the value came from.

Workers read credentials through ``get_credential``, which caches for a few seconds,
so a key added or rotated in the console takes effect without a restart.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

from psycopg.types.json import Jsonb

from tradeline.core.db import connect
from tradeline.core.secrets import decrypt, encrypt
from tradeline.core.settings import get_settings


@dataclass(frozen=True)
class CredentialSpec:
    label: str
    env: str
    help: str
    pattern: str | None = None
    pattern_hint: str = ""


CREDENTIALS: dict[str, CredentialSpec] = {
    "anthropic_api_key": CredentialSpec(
        label="Anthropic API key", env="ANTHROPIC_API_KEY",
        help="Used by the catalog, RFQ, lead and store-ops assistants to call Claude.",
        pattern=r"sk-ant-[A-Za-z0-9_\-]{20,}", pattern_hint="Anthropic keys start with sk-ant-"),
    "shopify_access_token": CredentialSpec(
        label="Shopify Admin API access token", env="SHOPIFY_ACCESS_TOKEN",
        help="Lets store ops read orders and stock from your Shopify store instead of the demo store.",
        pattern=r"shp[a-z]{2}_[A-Za-z0-9]{16,}", pattern_hint="Shopify Admin API tokens start with shpat_"),
    "smtp_password": CredentialSpec(
        label="SMTP password", env="SMTP_PASSWORD",
        help="For sending approved quotes and replies. With Google or Microsoft 365, use an app password."),
    "imap_password": CredentialSpec(
        label="IMAP password", env="IMAP_PASSWORD",
        help="For reading quote requests from your inbox. With Google or Microsoft 365, use an app password."),
}


@dataclass(frozen=True)
class ConfigSpec:
    label: str
    env: str
    default: str
    choices: tuple[str, ...] = ()
    pattern: str | None = None


CONFIG: dict[str, ConfigSpec] = {
    "model": ConfigSpec("Claude model", "TRADELINE_MODEL", "claude-opus-5-5",
                        choices=("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")),
    "storeops_backend": ConfigSpec("Store for store ops", "STOREOPS_BACKEND", "demo", choices=("demo", "shopify")),
    "shopify_shop": ConfigSpec("Shopify store domain", "SHOPIFY_SHOP", "",
                               pattern=r"[a-z0-9][a-z0-9\-]*\.myshopify\.com"),
    "smtp_host": ConfigSpec("SMTP server", "SMTP_HOST", "", pattern=r"[A-Za-z0-9.\-]{3,253}"),
    "smtp_port": ConfigSpec("SMTP port", "SMTP_PORT", "587", choices=("587", "465", "25", "2525")),
    "smtp_user": ConfigSpec("SMTP username", "SMTP_USER", "", pattern=r"[^\s]{1,254}"),
    "smtp_from": ConfigSpec("Send as", "SMTP_FROM", "", pattern=r"[^\r\n]{3,254}"),
    "imap_host": ConfigSpec("IMAP server", "IMAP_HOST", "", pattern=r"[A-Za-z0-9.\-]{3,253}"),
    "imap_port": ConfigSpec("IMAP port", "IMAP_PORT", "993", choices=("993",)),
    "imap_user": ConfigSpec("IMAP username", "IMAP_USER", "", pattern=r"[^\s]{1,254}"),
    "imap_folder": ConfigSpec("Folder to read RFQs from", "IMAP_FOLDER", "INBOX", pattern=r"[^\r\n]{1,200}"),
    "rfq_inbox_enabled": ConfigSpec("Read RFQs from the inbox", "RFQ_INBOX_ENABLED", "off", choices=("off", "on")),
}

_TTL = 5.0
_cache: dict[str, tuple[float, Any]] = {}
_lock = threading.Lock()


class CredentialError(ValueError):
    """An invalid credential or setting (shown to the person as is)."""


def _cached(key: str, load):
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    value = load()
    with _lock:
        _cache[key] = (now, value)
    return value


def invalidate() -> None:
    with _lock:
        _cache.clear()


def hint(value: str) -> str:
    prefix = value.split("_")[0] + "_" if value.startswith("shp") else value[:7] if value.startswith("sk-ant-") else ""
    return f"{prefix}…{value[-4:]}"


def _spec(name: str) -> CredentialSpec:
    if name not in CREDENTIALS:
        raise CredentialError(f"unknown credential {name}")
    return CREDENTIALS[name]


def validate(name: str, value: str) -> str:
    spec = _spec(name)
    value = value.strip()
    if not value:
        raise CredentialError("value is empty")
    if len(value) > 500:
        raise CredentialError("value is too long")
    if spec.pattern and not re.fullmatch(spec.pattern, value):
        raise CredentialError(f"that doesn't look like a valid {spec.label.lower()}. {spec.pattern_hint}")
    return value


def set_credential(name: str, value: str, actor: str) -> dict[str, Any]:
    value = validate(name, value)
    with connect() as conn:
        conn.execute(
            """INSERT INTO app_credentials (name, ciphertext, hint, updated_by) VALUES (%s, %s, %s, %s)
               ON CONFLICT (name) DO UPDATE SET ciphertext = EXCLUDED.ciphertext, hint = EXCLUDED.hint,
                   updated_by = EXCLUDED.updated_by, updated_at = now()""",
            (name, encrypt(value), hint(value), actor))
        conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('core', %s, %s, %s)",
                     (actor, "credential.set", Jsonb({"name": name, "hint": hint(value)})))
    invalidate()
    return describe_credential(name)


def delete_credential(name: str, actor: str) -> bool:
    _spec(name)
    with connect() as conn:
        cur = conn.execute("DELETE FROM app_credentials WHERE name = %s", (name,))
        if cur.rowcount:
            conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('core', %s, %s, %s)",
                         (actor, "credential.delete", Jsonb({"name": name})))
    invalidate()
    return cur.rowcount == 1


def _stored(name: str) -> dict[str, Any] | None:
    with connect() as conn:
        return conn.execute("SELECT * FROM app_credentials WHERE name = %s", (name,)).fetchone()


def get_credential(name: str) -> str | None:
    """The console value if one was added, else the environment variable, else None."""
    spec = _spec(name)

    def load() -> str | None:
        row = _stored(name)
        if row is not None:
            return decrypt(row["ciphertext"])
        return os.environ.get(spec.env) or None

    return _cached(f"cred:{name}", load)


def describe_credential(name: str) -> dict[str, Any]:
    spec = _spec(name)
    row = _stored(name)
    base = {"name": name, "label": spec.label, "help": spec.help, "env": spec.env}
    if row is not None:
        return {**base, "configured": True, "source": "console", "hint": row["hint"],
                "updated_by": row["updated_by"], "updated_at": row["updated_at"]}
    env = os.environ.get(spec.env)
    if env:
        return {**base, "configured": True, "source": "environment", "hint": hint(env)}
    return {**base, "configured": False, "source": None, "hint": None}


def get_config(key: str) -> str:
    spec = CONFIG[key]

    def load() -> str:
        with connect() as conn:
            row = conn.execute("SELECT value FROM app_config WHERE key = %s", (key,)).fetchone()
        if row is not None:
            return row["value"]
        if key == "model":
            return get_settings().model
        return os.environ.get(spec.env, spec.default)

    return _cached(f"cfg:{key}", load)


def set_config(key: str, value: str, actor: str) -> None:
    if key not in CONFIG:
        raise CredentialError(f"unknown setting {key}")
    spec = CONFIG[key]
    value = value.strip()
    if spec.choices and value not in spec.choices:
        raise CredentialError(f"{spec.label} must be one of {', '.join(spec.choices)}")
    if spec.pattern and value and not re.fullmatch(spec.pattern, value):
        hint = "your-store.myshopify.com" if key == "shopify_shop" else "a valid value"
        raise CredentialError(f"{spec.label} should look like {hint}")
    with connect() as conn:
        conn.execute(
            """INSERT INTO app_config (key, value, updated_by) VALUES (%s, %s, %s)
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
                   updated_at = now()""", (key, Jsonb(value), actor))
        conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('core', %s, %s, %s)",
                     (actor, "config.set", Jsonb({"key": key, "value": value})))
    invalidate()


def describe_config() -> list[dict[str, Any]]:
    return [{"key": k, "label": s.label, "value": get_config(k), "choices": list(s.choices)} for k, s in CONFIG.items()]


def make_llm():
    """A Claude client using the current key and model, or None when no key is set."""
    from tradeline.core.llm import ClaudeLLM  # local import: llm imports settings, not this module

    key = get_credential("anthropic_api_key")
    if not key:
        return None
    import anthropic

    return ClaudeLLM(model=get_config("model"), client=anthropic.Anthropic(api_key=key, max_retries=4))


def test_anthropic_key(value: str | None = None) -> dict[str, Any]:
    """Check a key (the given one, or the current one) by looking up the configured model.

    This costs nothing: it reads model metadata and generates no tokens.
    """
    import anthropic

    key = validate("anthropic_api_key", value) if value else get_credential("anthropic_api_key")
    if not key:
        return {"ok": False, "message": "No Anthropic API key is set."}
    model = get_config("model")
    try:
        anthropic.Anthropic(api_key=key, max_retries=0, timeout=15).models.retrieve(model)
    except anthropic.AuthenticationError:
        return {"ok": False, "message": "Anthropic rejected this key. Check that it was copied in full and is active."}
    except anthropic.PermissionDeniedError:
        return {"ok": False, "message": f"This key works but has no access to {model}."}
    except anthropic.NotFoundError:
        return {"ok": False, "message": f"This key works but {model} is not available to it."}
    except anthropic.APIConnectionError:
        return {"ok": False, "message": "Could not reach the Anthropic API from the server. Check its network access."}
    except anthropic.APIStatusError as exc:
        return {"ok": False, "message": f"Anthropic returned HTTP {exc.status_code}. Try again in a minute."}
    return {"ok": True, "message": f"Key works. {model} is available."}
