"""Read RFQs straight from a mailbox: every unread email becomes a request, quoted like one posted to the API.

The worker calls ``poll_once`` about once a minute when Settings → Email has an IMAP account and
"Read RFQs from the inbox" is on. Each email goes through ``store.submit``, the same path as
``POST /rfq``, so it is stored, de-duplicated by Message-ID and queued once. A message is
marked read only after it is stored; if storing fails it stays unread and is retried next poll.

Attachments the quoting model can read (PDF, images, text, CSV) are kept; others are dropped and
listed in the request body so a rep knows they were there.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
from email.utils import parseaddr
from typing import Any

from pydantic import ValidationError

from tradeline.core import mail
from tradeline.core.credentials import get_config
from tradeline.core.queue import Queue
from tradeline.core.settings import get_settings
from tradeline.rfq import store
from tradeline.rfq.extract import SUPPORTED_TYPES
from tradeline.rfq.models import Attachment, RFQInput

log = logging.getLogger(__name__)

CREATED_BY = "inbox"
MAX_ATTACHMENTS = 10
MAX_BODY = 100_000
MEDIA_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "application/x-pdf": "application/pdf",
                 "application/csv": "text/csv", "text/comma-separated-values": "text/csv"}
# Machine senders: replying to these would mail a robot (or loop with an auto-responder).
_ROBOTS = ("mailer-daemon@", "postmaster@", "noreply@", "no-reply@", "donotreply@", "do-not-reply@")


def enabled() -> bool:
    return get_config("rfq_inbox_enabled") == "on" and mail.imap_settings() is not None


def to_rfq(msg: mail.InboundEmail) -> RFQInput | None:
    """An inbound email as an RFQ, or None when it should be skipped (no usable sender, a robot)."""
    sender = parseaddr(msg.sender)[1].strip()
    if not sender or sender.lower().startswith(_ROBOTS):
        return None
    attachments: list[Attachment] = []
    dropped: list[str] = []
    size, limit = 0, get_settings().max_upload_bytes
    for a in msg.attachments:
        media = MEDIA_ALIASES.get(a["media_type"].lower(), a["media_type"].lower())
        try:
            n = len(base64.b64decode(a["data_base64"], validate=True))
        except (binascii.Error, ValueError):
            dropped.append(a["filename"])
            continue
        if media not in SUPPORTED_TYPES or len(attachments) >= MAX_ATTACHMENTS or size + n > limit:
            dropped.append(a["filename"])
            continue
        size += n
        attachments.append(Attachment(filename=a["filename"][:255], media_type=media, data_base64=a["data_base64"]))
    body = msg.body
    if dropped:
        body += f"\n\n[Attachments not read: {', '.join(dropped)}]"
    if not body.strip() and not attachments:
        return None
    # Message-ID is the de-duplication key; a message without one gets a stable stand-in.
    message_id = msg.message_id or "<sha256-{}@tradeline.inbox>".format(
        hashlib.sha256(f"{sender}\n{msg.subject}\n{msg.body}".encode()).hexdigest()[:40])
    try:
        return RFQInput(sender=sender, subject=msg.subject[:500], body=body[:MAX_BODY] or "(see attachments)",
                        attachments=attachments, message_id=message_id[:500])
    except ValidationError:
        return None


def poll_once(queue: Queue | None = None, *, limit: int = 20) -> dict[str, Any]:
    """Turn unread inbox mail into queued RFQs. Returns counts; does nothing unless the inbox is enabled."""
    if not enabled():
        return {"enabled": False, "created": 0, "duplicates": 0, "skipped": 0, "failed": 0}
    if queue is None:
        import redis

        queue = Queue(redis.Redis.from_url(get_settings().redis_url), store.STREAM)
    counts = {"enabled": True, "created": 0, "duplicates": 0, "skipped": 0, "failed": 0}
    own = mail.imap_settings()
    own_addr = parseaddr(own.user)[1].lower() if own else ""
    done: list[str] = []
    for msg in mail.fetch_unseen(limit):
        try:
            rfq = to_rfq(msg)
            if rfq is None or rfq.sender.lower() == own_addr:
                counts["skipped"] += 1
                log.info("inbox: skipped message %s from %r", msg.uid, msg.sender)
            else:
                _, created = store.submit(queue, CREATED_BY, rfq)
                counts["created" if created else "duplicates"] += 1
            done.append(msg.uid)
        except Exception:  # noqa: BLE001 - one bad message must not stop the rest; it stays unread
            counts["failed"] += 1
            log.exception("inbox: could not store message %s; will retry", msg.uid)
    if done:
        mail.mark_seen(done)
    if counts["created"]:
        log.info("inbox: %s new RFQ(s) queued", counts["created"])
    return counts
