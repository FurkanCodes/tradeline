"""Persistence, intake and the queue handler for leads.

Intake writes the lead row first (status ``queued``) and only then enqueues
``{"lead_id": ...}``: the stream carries an id, not personal data, and
``GET /leads/{id}`` works the moment the webhook answers.
"""

from __future__ import annotations

import csv
import io
import logging
import os
from functools import lru_cache
from typing import Any

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from tradeline.core import workspace
from tradeline.core.db import connect
from tradeline.core.llm import LLM
from tradeline.core.queue import Queue
from tradeline.core.workspace import Workspace
from tradeline.leads.enrich import FixtureProvider, Provider, WebProvider
from tradeline.leads.models import Assessment, LeadIn
from tradeline.leads.pipeline import assess

log = logging.getLogger(__name__)

STREAM = "leads:inbound"
RETRYABLE = ("queued", "failed")
MAX_IMPORT_ROWS = 1000


class _NoProvider:
    def fetch(self, domain: str) -> None:  # noqa: ARG002
        return None


class _WebWithSamples:
    """The web, except for the fictional ``.example`` sample companies, which come from the
    bundled fixture pages (``.example`` never resolves, so the web could not serve them)."""

    def __init__(self) -> None:
        self.web, self.samples = WebProvider(), FixtureProvider()

    def fetch(self, domain: str):
        return (self.samples if domain.endswith(".example") else self.web).fetch(domain)


@lru_cache
def default_provider() -> Provider:
    """``LEADS_ENRICHMENT``: ``web`` (default), ``fixture`` (offline demo) or ``off``."""
    mode = os.environ.get("LEADS_ENRICHMENT", "web")
    if mode == "fixture":
        return FixtureProvider()
    if mode == "off":
        return _NoProvider()
    return _WebWithSamples()


def submit(queue: Queue, lead: LeadIn, source: str) -> dict[str, Any]:
    """Store and enqueue one lead; a duplicate returns the existing lead instead."""
    key = lead.dedupe_key()
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO leads (source, dedupe_key, email_domain, lead) VALUES (%s, %s, %s, %s)
               ON CONFLICT (dedupe_key) DO NOTHING RETURNING id, status""",
            (source, key, lead.email_domain, Jsonb(lead.model_dump())),
        ).fetchone()
        created = row is not None
        if not created:
            row = conn.execute("SELECT id, status FROM leads WHERE dedupe_key = %s", (key,)).fetchone()
    lead_id = str(row["id"])
    if row["status"] == "queued":
        # Also on a duplicate: if the first request crashed between commit and enqueue, this
        # recovers it; if it did enqueue, the queue's idempotency key makes this a no-op.
        queue.enqueue({"lead_id": lead_id}, idempotency_key=key)
    return {"lead_id": lead_id, "duplicate": not created, "status": row["status"]}


def run_job(llm: LLM, payload: dict[str, Any], provider: Provider | None = None, ws: Workspace | None = None) -> None:
    """Queue handler: assess one lead. A redelivered or retried job for a finished lead is a no-op.

    The company's workspace (rubric, who we are) is loaded once per job, so a rubric edited in
    the console applies to the next lead without a restart.
    """
    lead_id = payload["lead_id"]
    with connect() as conn:
        row = conn.execute("SELECT lead, status FROM leads WHERE id = %s", (lead_id,)).fetchone()
    if row is None:
        log.warning("lead %s not found; dropping job", lead_id)
        return
    if row["status"] not in RETRYABLE:
        return
    try:
        result = assess(llm, LeadIn.model_validate(row["lead"]), provider or default_provider(),
                        ws or workspace.load())
    except Exception as exc:
        with connect() as conn:
            conn.execute("UPDATE leads SET status = 'failed', attempts = attempts + 1, error = %s, "
                         "updated_at = now() WHERE id = %s", (f"{type(exc).__name__}: {exc}"[:2000], lead_id))
        raise
    save(lead_id, result)


def save(lead_id: str, a: Assessment) -> bool:
    """Write the assessment once; the status guard makes a concurrent duplicate a no-op."""
    with connect() as conn:
        cur = conn.execute(
            """UPDATE leads SET status = %s, tier = %s, scoring = %s, enrichment = %s, reply = %s, issues = %s,
                      usage = %s, attempts = attempts + 1, error = NULL, updated_at = now()
               WHERE id = %s AND status IN ('queued', 'failed')""",
            (a.status, a.tier,
             Jsonb({"score": a.score.model_dump() if a.score else None, "model_tier": a.model_tier,
                    "ungrounded_signals": [s.model_dump() for s in a.ungrounded_signals]}),
             Jsonb(a.enrichment.model_dump()),
             Jsonb({**a.reply.model_dump(), "violations": a.reply_violations}) if a.reply else None,
             Jsonb(a.issues), Jsonb(a.usage), lead_id),
        )
        if cur.rowcount:
            conn.execute(
                "INSERT INTO audit_log (system, actor, action, detail) VALUES ('leads', 'worker', 'lead.assess', %s)",
                (Jsonb({"lead_id": lead_id, "tier": a.tier, "status": a.status, "issues": len(a.issues)}),),
            )
        return cur.rowcount == 1


def get_lead(lead_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        return conn.execute("SELECT * FROM leads WHERE id = %s", (lead_id,)).fetchone()


def list_leads(*, tier: str | None, status: str | None, limit: int) -> list[dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            """SELECT id, received_at, source, status, tier, email_domain, lead->>'company' AS company,
                      scoring->'score'->>'next_action' AS next_action
               FROM leads
               WHERE (%(tier)s::text IS NULL OR tier = %(tier)s) AND (%(status)s::text IS NULL OR status = %(status)s)
               ORDER BY received_at DESC LIMIT %(limit)s""",
            {"tier": tier, "status": status, "limit": limit},
        ).fetchall()


_COLUMNS = {
    "name": ("name", "full_name", "contact", "contact_name"),
    "email": ("email", "email_address", "e-mail", "work_email"),
    "company": ("company", "company_name", "account", "account_name", "organization"),
    "website": ("website", "url", "company_website", "domain"),
    "phone": ("phone", "phone_number", "mobile"),
    "message": ("message", "notes", "description", "comments", "inquiry", "lead_notes"),
}


def parse_leads_csv(data: bytes | str) -> tuple[list[LeadIn], list[dict[str, Any]]]:
    """Read a CRM export whatever its column names; returns (valid leads, rejected rows with reasons)."""
    text = data.decode("utf-8-sig", errors="replace") if isinstance(data, bytes) else data
    leads, rejected = [], []
    for n, raw in enumerate(csv.DictReader(io.StringIO(text)), start=2):  # row 1 is the header
        cols = {(k or "").strip().lower().replace(" ", "_"): (v or "").strip() for k, v in raw.items()}
        fields = {f: next((cols[a] for a in aliases if cols.get(a)), "") for f, aliases in _COLUMNS.items()}
        if not fields["name"]:
            fields["name"] = f"{cols.get('first_name', '')} {cols.get('last_name', '')}".strip()
        try:
            leads.append(LeadIn.model_validate(fields))
        except ValidationError as exc:
            rejected.append({"row": n, "errors": sorted({".".join(map(str, e["loc"])) for e in exc.errors()})})
        if len(leads) + len(rejected) >= MAX_IMPORT_ROWS:
            break
    return leads, rejected


def record_import(actor: str, filename: str, imported: int, duplicates: int, rejected: int) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log (system, actor, action, detail) VALUES ('leads', %s, 'leads.import', %s)",
            (actor, Jsonb({"file": filename, "imported": imported, "duplicates": duplicates, "rejected": rejected})),
        )
