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

from tradeline.core import mail, workspace
from tradeline.core.db import connect
from tradeline.core.llm import LLM
from tradeline.core.queue import Queue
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


def submit(queue: Queue, created_by: str, rfq: RFQInput) -> tuple[UUID, bool]:
    """Store an RFQ and queue it for quoting (once): the one path for the API and the inbox."""
    rfq_id, created = create_request(created_by, rfq)
    if created:
        queue.enqueue({"rfq_id": str(rfq_id)}, idempotency_key=str(rfq_id))
    return rfq_id, created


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


def handle(llm: LLM, payload: dict[str, Any], ws: workspace.Workspace | None = None) -> None:
    """Queue handler: quote one RFQ. Safe to retry; failures are recorded and re-raised for the queue.

    The company's workspace (who we are, currency, signature, tone) is loaded once per job, so a
    profile edited in the console applies to the next quote without a restart."""
    rfq_id = payload["rfq_id"]
    with connect() as conn:
        if conn.execute("SELECT 1 FROM rfq_quotes WHERE request_id = %s", (rfq_id,)).fetchone():
            return
        conn.execute("UPDATE rfq_requests SET status = 'processing' WHERE id = %s", (rfq_id,))
    rfq = load_request(rfq_id)
    if rfq is None:
        return  # deleted while queued
    try:
        quote = process_rfq(llm, rfq, load_index(), find_customer(rfq.sender), ws=ws or workspace.load())
    except Exception as exc:
        with connect() as conn:
            conn.execute("UPDATE rfq_requests SET status = 'failed', error = %s WHERE id = %s",
                         (f"{type(exc).__name__}: {exc}", rfq_id))
        raise
    save_quote(rfq_id, quote)


def get_rfq(rfq_id: UUID | str) -> dict[str, Any] | None:
    with connect() as conn:
        req = conn.execute(
            """SELECT id, received_at, created_by, message_id, sender, subject, body, status, error,
                      jsonb_path_query_array(attachments, '$[*].filename') AS attachments
               FROM rfq_requests WHERE id = %s""", (str(rfq_id),)).fetchone()
        if req is None:
            return None
        quote = conn.execute(
            """SELECT status, customer, lines, flags, reply, subtotal, discount, total, currency, usage,
                      approved_by, created_at, updated_at FROM rfq_quotes WHERE request_id = %s""",
            (str(rfq_id),)).fetchone()
    return {**req, "quote": quote, "reply_subject": reply_subject(req["subject"], quote),
            "sent": sent_info(rfq_id)}


def reply_subject(original: str, quote: dict[str, Any] | None) -> str:
    """Subject for the reply: 'Re: <their subject>' keeps it in the customer's thread."""
    original = (original or "").strip()
    if original:
        return original if original.lower().startswith("re:") else f"Re: {original}"
    reply = (quote or {}).get("reply") or {}
    return reply.get("subject") or "Your quote"


def sent_info(rfq_id: UUID | str) -> dict[str, Any] | None:
    row = mail.already_sent("rfq", str(rfq_id))
    if row is None:
        return None
    return {k: row[k] for k in ("to_addr", "subject", "body", "message_id", "sent_by", "at")}


class SendRefused(Exception):
    """The quote cannot be sent (not approved, no reply). The message is safe to show."""


def send_quote(rfq_id: UUID | str, actor: str, *, subject: str | None = None, body: str | None = None) -> dict:
    """Email the approved quote's reply to the requester, threaded under their email.

    The reviewer may edit subject and body. Raises ``SendRefused`` or ``mail.MailError``."""
    with connect() as conn:
        row = conn.execute(
            """SELECT r.sender, r.subject AS original_subject, r.message_id, q.status, q.reply, q.total
               FROM rfq_requests r JOIN rfq_quotes q ON q.request_id = r.id WHERE r.id = %s""",
            (str(rfq_id),)).fetchone()
    if row is None:
        raise SendRefused("no quote for this request yet")
    if row["status"] != "approved":
        raise SendRefused("approve the quote before sending it")
    reply = row["reply"] or {}
    text = body if body is not None and body.strip() else reply.get("body")
    if not text:
        raise SendRefused("there is no reply to send: write one")
    subj = (subject or "").strip() or reply_subject(row["original_subject"], {"reply": reply})
    mail.send(system="rfq", ref=str(rfq_id), to=row["sender"], subject=subj, body=text, actor=actor,
              in_reply_to=row["message_id"])
    with connect() as conn:
        _audit(conn, actor, "quote.send", {"rfq_id": str(rfq_id), "to": row["sender"], "total": str(row["total"]),
                                           "edited": text != reply.get("body")})
    return sent_info(rfq_id) or {}


def list_rfqs(limit: int = 50) -> list[dict[str, Any]]:
    with connect() as conn:
        return conn.execute(
            """SELECT r.id, r.received_at, r.created_by, r.sender, r.subject, r.status, r.error,
                      q.status AS quote_status, q.total, q.currency, q.customer->>'name' AS customer,
                      jsonb_array_length(coalesce(q.lines, '[]'::jsonb)) AS line_count,
                      jsonb_array_length(coalesce(q.flags, '[]'::jsonb)) AS flag_count, s.at AS sent_at
               FROM rfq_requests r LEFT JOIN rfq_quotes q ON q.request_id = r.id
               LEFT JOIN sent_emails s ON s.system = 'rfq' AND s.ref = r.id::text AND s.status = 'sent'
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
