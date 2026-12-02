"""Persistence and the queue handler for RFQs.

The queue payload carries only the request id; the email and attachments live
in Postgres, so a retried or reclaimed job reads the same input and Redis never
holds customer documents. ``handle`` is idempotent: once a quote exists for a
request, a redelivered job does nothing (and never overwrites an approval).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from tradeline.core.db import connect
from tradeline.core.llm import LLM
from tradeline.rfq.catalog import find_customer, load_index
from tradeline.rfq.models import Quote, RFQInput
from tradeline.rfq.pipeline import process_rfq

STREAM = "rfq:inbound"


def _audit(conn, actor: str, action: str, detail: dict[str, Any]) -> None:
    conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES ('rfq', %s, %s, %s)",
                 (actor, action, Jsonb(detail)))


def create_request(created_by: str, rfq: RFQInput) -> tuple[UUID, bool]:
    """Store an inbound RFQ; returns (id, created). A known Message-ID returns the existing id."""
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO rfq_requests (created_by, message_id, sender, subject, body, attachments)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (message_id) DO NOTHING RETURNING id""",
            (created_by, rfq.message_id, rfq.sender, rfq.subject, rfq.body,
             Jsonb([a.model_dump() for a in rfq.attachments])),
        ).fetchone()
        if row is None:
            existing = conn.execute("SELECT id FROM rfq_requests WHERE message_id = %s", (rfq.message_id,)).fetchone()
            return existing["id"], False
        _audit(conn, created_by, "rfq.create", {"rfq_id": str(row["id"]), "sender": rfq.sender,
                                                "attachments": len(rfq.attachments)})
    return row["id"], True


def load_request(rfq_id: UUID | str) -> RFQInput | None:
    with connect() as conn:
        row = conn.execute("SELECT sender, subject, body, attachments, message_id FROM rfq_requests WHERE id = %s",
                           (str(rfq_id),)).fetchone()
    return RFQInput.model_validate(row) if row else None


def save_quote(rfq_id: UUID | str, quote: Quote) -> None:
    q = quote.model_dump(mode="json")
    with connect() as conn:
        conn.execute(
            """INSERT INTO rfq_quotes (request_id, status, customer, lines, flags, extraction, reply,
                                       subtotal, discount, total, currency, usage)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (request_id) DO NOTHING""",
            (str(rfq_id), quote.status, Jsonb(q["customer"]), Jsonb(q["lines"]), Jsonb(q["flags"]),
             Jsonb(q["extraction"]) if quote.extraction else None, Jsonb(q["reply"]) if quote.reply else None,
             quote.subtotal, quote.discount, quote.total, quote.currency, Jsonb(quote.usage)),
        )
        conn.execute("UPDATE rfq_requests SET status = 'done', error = NULL WHERE id = %s", (str(rfq_id),))


def handle(llm: LLM, payload: dict[str, Any]) -> None:
    """Queue handler: quote one RFQ. Safe to retry; failures are recorded and re-raised for the queue."""
    rfq_id = payload["rfq_id"]
    with connect() as conn:
        if conn.execute("SELECT 1 FROM rfq_quotes WHERE request_id = %s", (rfq_id,)).fetchone():
            return
        conn.execute("UPDATE rfq_requests SET status = 'processing' WHERE id = %s", (rfq_id,))
    rfq = load_request(rfq_id)
    if rfq is None:
        return  # deleted while queued
    try:
        quote = process_rfq(llm, rfq, load_index(), find_customer(rfq.sender))
    except Exception as exc:
        with connect() as conn:
            conn.execute("UPDATE rfq_requests SET status = 'failed', error = %s WHERE id = %s",
                         (f"{type(exc).__name__}: {exc}", rfq_id))
        raise
    save_quote(rfq_id, quote)


def get_rfq(rfq_id: UUID | str) -> dict[str, Any] | None:
    with connect() as conn:
        req = conn.execute(
            """SELECT id, received_at, created_by, sender, subject, body, status, error,
                      jsonb_path_query_array(attachments, '$[*].filename') AS attachments
               FROM rfq_requests WHERE id = %s""", (str(rfq_id),)).fetchone()
        if req is None:
            return None
        quote = conn.execute(
            """SELECT status, customer, lines, flags, reply, subtotal, discount, total, currency, usage,
                      approved_by, created_at, updated_at FROM rfq_quotes WHERE request_id = %s""",
            (str(rfq_id),)).fetchone()
    return {**req, "quote": quote}


def list_rfqs(limit: int = 50) -> list[dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            """SELECT r.id, r.received_at, r.sender, r.subject, r.status, r.error,
                      q.status AS quote_status, q.total, q.currency, q.customer->>'name' AS customer,
                      jsonb_array_length(coalesce(q.lines, '[]'::jsonb)) AS line_count,
                      jsonb_array_length(coalesce(q.flags, '[]'::jsonb)) AS flag_count
               FROM rfq_requests r LEFT JOIN rfq_quotes q ON q.request_id = r.id
               ORDER BY r.received_at DESC LIMIT %s""", (limit,)).fetchall()


def approve(rfq_id: UUID | str, reviewer: str) -> bool:
    """Mark a quote approved to send. False if there is no quote yet or it is already approved."""
    with connect() as conn:
        row = conn.execute(
            """UPDATE rfq_quotes SET status = 'approved', approved_by = %s, updated_at = now()
               WHERE request_id = %s AND status IN ('draft', 'needs_review') RETURNING id, total, flags""",
            (reviewer, str(rfq_id))).fetchone()
        if row is None:
            return False
        _audit(conn, reviewer, "quote.approve", {"rfq_id": str(rfq_id), "quote_id": row["id"],
                                                 "total": str(row["total"]),
                                                 "flags_overridden": [f["code"] for f in row["flags"]]})
    return True
