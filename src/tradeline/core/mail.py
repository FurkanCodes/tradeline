"""Real email: send approved replies over SMTP, read inbound requests over IMAP.

Works with any provider that speaks the standard protocols (Google Workspace and Microsoft 365
with an app password, Fastmail, Zoho, a company mail server...). Settings live in the console
(Settings → Email); passwords are encrypted like API keys.

Sending is idempotent per (system, ref): a quote or lead reply goes out once, and the row in
``sent_emails`` records who sent what, when, with which Message-ID.
"""

from __future__ import annotations

import email
import imaplib
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import make_msgid, parseaddr
from typing import Any

from psycopg.types.json import Jsonb

from tradeline.core.credentials import get_config, get_credential
from tradeline.core.db import connect

TIMEOUT = 30


class MailError(Exception):
    """Email is not set up, or the server refused (message is safe to show to the user)."""


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    user: str
    password: str
    sender: str  # From: address, e.g. "Acme Sales <sales@acme.com>"


@dataclass(frozen=True)
class ImapSettings:
    host: str
    port: int
    user: str
    password: str
    folder: str


@dataclass(frozen=True)
class InboundEmail:
    uid: str
    message_id: str | None
    sender: str
    subject: str
    body: str
    attachments: list[dict[str, str]]  # {filename, media_type, data_base64}


def smtp_settings() -> SmtpSettings | None:
    host, password = get_config("smtp_host"), get_credential("smtp_password")
    if not host or not password:
        return None
    user = get_config("smtp_user")
    return SmtpSettings(host=host, port=int(get_config("smtp_port") or 587), user=user, password=password,
                        sender=get_config("smtp_from") or user)


def imap_settings() -> ImapSettings | None:
    host, password = get_config("imap_host"), get_credential("imap_password")
    if not host or not password:
        return None
    return ImapSettings(host=host, port=int(get_config("imap_port") or 993), user=get_config("imap_user"),
                        password=password, folder=get_config("imap_folder") or "INBOX")


# ---- sending ---------------------------------------------------------------------------------------

def _smtp(s: SmtpSettings) -> smtplib.SMTP:
    ctx = ssl.create_default_context()
    try:
        if s.port == 465:
            conn: smtplib.SMTP = smtplib.SMTP_SSL(s.host, s.port, timeout=TIMEOUT, context=ctx)
        else:
            conn = smtplib.SMTP(s.host, s.port, timeout=TIMEOUT)
            conn.starttls(context=ctx)
        conn.login(s.user, s.password)
        return conn
    except smtplib.SMTPAuthenticationError:
        raise MailError("the mail server rejected the SMTP username or password") from None
    except (OSError, smtplib.SMTPException) as exc:
        raise MailError(f"could not connect to {s.host}:{s.port} ({type(exc).__name__}: {exc})") from None


def already_sent(system: str, ref: str) -> dict[str, Any] | None:
    with connect() as conn:
        return conn.execute("SELECT * FROM sent_emails WHERE system = %s AND ref = %s AND status = 'sent'",
                            (system, ref)).fetchone()


def send(*, system: str, ref: str, to: str, subject: str, body: str, actor: str,
         in_reply_to: str | None = None) -> dict[str, Any]:
    """Send one email for (system, ref), once. Raises MailError if not set up or refused."""
    s = smtp_settings()
    if s is None:
        raise MailError("email sending is not set up: add SMTP settings in Settings → Email")
    _, addr = parseaddr(to)
    if not addr or "@" not in addr or "\n" in to or "\r" in to:
        raise MailError(f"not a valid recipient address: {to!r}")
    if "\n" in subject or "\r" in subject:
        raise MailError("subject cannot contain line breaks")
    if already_sent(system, ref):
        raise MailError("this was already sent")

    msg = EmailMessage()
    msg["From"] = s.sender
    msg["To"] = addr
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=parseaddr(s.sender)[1].split("@")[-1] or None)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)

    with connect() as conn:  # claim first, so two clicks cannot send twice
        claimed = conn.execute(
            """INSERT INTO sent_emails (system, ref, to_addr, subject, body, message_id, sent_by, status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, 'sending')
               ON CONFLICT (system, ref) DO UPDATE SET status = 'sending', to_addr = EXCLUDED.to_addr,
                   subject = EXCLUDED.subject, body = EXCLUDED.body, message_id = EXCLUDED.message_id,
                   sent_by = EXCLUDED.sent_by, error = NULL, at = now()
               WHERE sent_emails.status = 'failed'
               RETURNING id""",
            (system, ref, addr, subject, body, msg["Message-ID"], actor)).fetchone()
    if claimed is None:
        raise MailError("this is already being sent or was sent")
    try:
        conn_smtp = _smtp(s)
        try:
            conn_smtp.send_message(msg)
        finally:
            conn_smtp.quit()
    except (MailError, smtplib.SMTPException, OSError) as exc:
        err = str(exc)
        with connect() as conn:
            conn.execute("UPDATE sent_emails SET status = 'failed', error = %s WHERE id = %s", (err, claimed["id"]))
        raise MailError(err if isinstance(exc, MailError) else f"sending failed: {exc}") from None
    with connect() as conn:
        conn.execute("UPDATE sent_emails SET status = 'sent' WHERE id = %s", (claimed["id"],))
        conn.execute("INSERT INTO audit_log (system, actor, action, detail) VALUES (%s, %s, 'email.sent', %s)",
                     (system, actor, Jsonb({"ref": ref, "to": addr, "subject": subject,
                                            "message_id": msg["Message-ID"]})))
    return {"to": addr, "subject": subject, "message_id": msg["Message-ID"]}


def test_smtp() -> dict[str, Any]:
    s = smtp_settings()
    if s is None:
        return {"ok": False, "message": "Add the SMTP server and password first."}
    try:
        _smtp(s).quit()
    except MailError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "message": f"Signed in to {s.host} as {s.user}."}


# ---- receiving ---------------------------------------------------------------------------------------

def _imap(s: ImapSettings) -> imaplib.IMAP4_SSL:
    try:
        conn = imaplib.IMAP4_SSL(s.host, s.port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)
        conn.login(s.user, s.password)
        status, _ = conn.select(s.folder)
        if status != "OK":
            raise MailError(f"folder {s.folder!r} not found")
        return conn
    except imaplib.IMAP4.error as exc:
        raise MailError(f"the mail server refused: {exc}") from None
    except OSError as exc:
        raise MailError(f"could not connect to {s.host}:{s.port} ({type(exc).__name__})") from None


def _text_of(msg: email.message.EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        import re

        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<br\s*/?>|</p>|</div>|</tr>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
    return text.strip()


def parse(uid: str, raw: bytes, max_attachment_bytes: int = 5 * 1024 * 1024) -> InboundEmail:
    import base64

    msg = email.message_from_bytes(raw, policy=default_policy)
    attachments = []
    for part in msg.iter_attachments():
        data = part.get_payload(decode=True) or b""
        if not data or len(data) > max_attachment_bytes:
            continue
        attachments.append({"filename": part.get_filename() or "attachment",
                            "media_type": part.get_content_type(),
                            "data_base64": base64.b64encode(data).decode("ascii")})
    return InboundEmail(uid=uid, message_id=(msg["Message-ID"] or "").strip() or None,
                        sender=parseaddr(str(msg["From"] or ""))[1], subject=str(msg["Subject"] or ""),
                        body=_text_of(msg), attachments=attachments)


def fetch_unseen(limit: int = 20) -> list[InboundEmail]:
    """Unread messages in the configured folder, oldest first. Does not mark them read."""
    s = imap_settings()
    if s is None:
        return []
    conn = _imap(s)
    try:
        status, data = conn.uid("search", None, "UNSEEN")
        if status != "OK":
            raise MailError("the mail server could not search the folder")
        uids = data[0].split()[:limit]
        out = []
        for uid in uids:
            status, parts = conn.uid("fetch", uid, "(BODY.PEEK[])")
            if status == "OK" and parts and isinstance(parts[0], tuple):
                out.append(parse(uid.decode(), parts[0][1]))
        return out
    finally:
        try:
            conn.logout()
        except (imaplib.IMAP4.error, OSError):
            pass


def mark_seen(uids: list[str]) -> None:
    s = imap_settings()
    if s is None or not uids:
        return
    conn = _imap(s)
    try:
        conn.uid("store", ",".join(uids), "+FLAGS", "(\\Seen)")
    finally:
        try:
            conn.logout()
        except (imaplib.IMAP4.error, OSError):
            pass


def test_imap() -> dict[str, Any]:
    s = imap_settings()
    if s is None:
        return {"ok": False, "message": "Add the IMAP server and password first."}
    try:
        conn = _imap(s)
        status, data = conn.uid("search", None, "UNSEEN")
        conn.logout()
    except MailError as exc:
        return {"ok": False, "message": str(exc)}
    unread = len(data[0].split()) if status == "OK" else 0
    return {"ok": True, "message": f"Connected to {s.host}. {unread} unread in {s.folder}."}
