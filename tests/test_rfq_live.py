"""RFQ-to-quote with a real company's data: workspace prompts, CSV price lists and customers,
sending the approved reply by email, and reading RFQs from an inbox. No test calls Claude or a
mail server (FakeLLM, fake SMTP, mocked IMAP)."""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from email.message import EmailMessage

import pytest

from tradeline.core import mail, workspace
from tradeline.core.db import connect
from tradeline.core.llm import FakeLLM, call_tool, text_of
from tradeline.core.workspace import TEMPLATE, Workspace
from tradeline.rfq import extract, imports, inbox, match, review
from tradeline.rfq.catalog import find_customer, load_index, seed_catalog
from tradeline.rfq.match import catalog_tools
from tradeline.rfq.models import Extraction, ReplyDraft, RequestedLine, RFQInput
from tradeline.rfq.pipeline import process_rfq
from tradeline.rfq.pricing import price_line
from tradeline.rfq.store import STREAM, handle

from .conftest import bearer

D = Decimal

PRODUCTS_CSV = b"""Item No;Product Name;Description;Unit Price;UOM;Pack Size;On Hand;Color;Finish
CUP-12-W;Paper cup 12oz;12 oz double wall paper cup, white;"45,00";case;500;40;white;matte
LID-12-B;Lid 12oz;Sip lid for 12 oz cups, black;19.90;case;1000;0;black;
;No sku;missing;1.00;ea;;;;
BAD-1;Bad price;broken;abc;ea;;;;
CUP-12-W;Duplicate;dup;1.00;ea;;;;
NODESC;;;5.00;ea;;;;
"""

CUSTOMERS_CSV = b"""Email or Domain,Company,Price Tier,Discount %,SKU,Contract Price
cafe-chain.com,Cafe Chain Ltd,gold,10,,
buyer@cafe-chain.com,Cafe Chain HQ buying,contract,5,CUP-12-W,39.50
buyer@cafe-chain.com,,,,LID-12-B,17.00
not an email,Nobody,,,,
smallshop.com,Small Shop,,150,,
"""


def ws_for(**profile) -> Workspace:
    return TEMPLATE.model_copy(update={"profile": TEMPLATE.profile.model_copy(update=profile)})


PACKAGING = ws_for(company_name="CupCo", what_we_sell="Disposable cups, lids and food packaging.",
                   customers="Cafes, restaurants and caterers.", sales_signature="The CupCo team",
                   currency="EUR", reply_tone="warm and brief")


def euro_reply(_system, content, _schema) -> ReplyDraft:
    text = text_of(content)
    quote = json.loads(text[text.index("<quote>") + 7:text.index("</quote>")])
    rows = [f"- {ln['quantity']} {ln['unit']} {ln['sku']}: €{ln['unit_price']} = €{ln['line_total']}"
            for ln in quote["lines"] if ln["status"] != "not_quoted"]
    return ReplyDraft(subject="Your quote", body="\n".join(rows) + f"\nTotal €{quote['total']}\nThe CupCo team")


def usd_reply(system, content, schema) -> ReplyDraft:
    r = euro_reply(system, content, schema)
    return ReplyDraft(subject=r.subject, body=r.body.replace("€", "$"))


def line(raw: str, qty: float, uom: str = "ea", pn: str | None = None) -> RequestedLine:
    return RequestedLine(line_ref="1", raw_text=raw, part_number=pn, manufacturer=None, description=raw,
                         quantity=qty, uom=uom, pack_size=None, ambiguity=None)


def fake_llm(ext: Extraction, reply=euro_reply) -> FakeLLM:
    return FakeLLM({"rfq.extract": lambda *_: ext, "rfq.reply": reply})


def upload(api, path: str, data: bytes, scope: str = "rfq:write"):
    return api.post(path, files={"file": ("x.csv", data, "text/csv")}, headers=bearer(scope))


# ---- workspace prompts -------------------------------------------------------------------------


def test_prompts_are_built_from_the_workspace():
    assert extract.SYSTEM_PROMPT == extract.system_prompt(TEMPLATE)
    assert match.SYSTEM_PROMPT == match.system_prompt(TEMPLATE)
    assert review.REPLY_PROMPT == review.reply_prompt(TEMPLATE)
    assert "Tradeline Supply" in extract.SYSTEM_PROMPT and '"Inside Sales"' in review.REPLY_PROMPT
    assert "$ sign" in review.REPLY_PROMPT and "in USD" in review.REPLY_PROMPT

    for prompt in (extract.system_prompt(PACKAGING), match.system_prompt(PACKAGING)):
        assert "CupCo" in prompt and "Disposable cups" in prompt and "industrial" not in prompt
    reply = review.reply_prompt(PACKAGING)
    assert '"The CupCo team"' in reply and "€ sign" in reply and "in EUR" in reply and "warm and brief" in reply
    assert "Inside Sales" not in reply and "$" not in reply
    assert "as CHF 1,234.50" in review.reply_prompt(ws_for(currency="CHF"))


def test_pipeline_uses_the_workspace_for_every_call_and_the_currency(db):
    upload_products_direct()
    ext = Extraction(lines=[line("2 cases CUP-12-W", 2, "case", pn="CUP-12-W")], questions=[], special_requests=[],
                     requested_date=None)
    seen: dict[str, str] = {}

    def capture(label, responder):
        def inner(system, content, schema):
            seen[label] = system
            return responder(system, content, schema)
        return inner

    llm = FakeLLM({"rfq.extract": capture("extract", lambda *_: ext), "rfq.reply": capture("reply", euro_reply)})
    rfq = RFQInput(sender="a@cafe.com", subject="cups", body="2 cases CUP-12-W")
    quote = process_rfq(llm, rfq, load_index(), find_customer("a@cafe.com"), ws=PACKAGING)
    assert quote.currency == "EUR" and quote.total == D("90.00") and quote.status == "draft", quote.flags
    assert "CupCo" in seen["extract"] and "The CupCo team" in seen["reply"]


def test_reply_check_reads_the_workspace_currency():
    from tradeline.rfq.models import Customer, Quote

    q = Quote(status="draft", customer=Customer(domain="x.com", name="x", tier="t"), lines=[], flags=[],
              subtotal=D("90.00"), discount=D("0.00"), total=D("90.00"), currency="EUR")
    assert review.verify_reply(ReplyDraft(subject="s", body="Total €90.00 (EUR)"), q) == []
    assert review.verify_reply(ReplyDraft(subject="s", body="Total 90.00 EUR, for 40 pcs"), q) == []
    bad = [f.message for f in review.verify_reply(ReplyDraft(subject="s", body="Total €90.00, or $80 cash"), q)]
    assert any("80.00" in m for m in bad)  # a dollar amount is still caught on a euro quote
    gbp = q.model_copy(update={"currency": "GBP"})
    assert review.verify_reply(ReplyDraft(subject="s", body="Total £90.00"), gbp) == []
    assert review.verify_reply(ReplyDraft(subject="s", body="Total £85.00"), gbp)


def test_queue_handler_loads_the_workspace(api):
    upload_products_direct()
    workspace.save(PACKAGING, "admin")
    r = api.post("/rfq", json={"sender": "a@cafe.com", "body": "2 cases CUP-12-W"}, headers=bearer("rfq:write"))
    ext = Extraction(lines=[line("2 cases CUP-12-W", 2, "case", pn="CUP-12-W")], questions=[], special_requests=[],
                     requested_date=None)
    llm = fake_llm(ext)
    assert api.app.state.queues[STREAM].work_once("t", lambda p: handle(llm, p), block_ms=10) == 1
    got = api.get(f"/rfq/{r.json()['rfq_id']}", headers=bearer("rfq:read")).json()
    assert got["quote"]["currency"] == "EUR" and got["quote"]["status"] == "draft"


# ---- products and customers from CSV -----------------------------------------------------------


def upload_products_direct() -> None:
    products, _ = imports.parse_products(PRODUCTS_CSV)
    imports.upsert_products(products)


def test_parse_numbers_and_headers():
    assert imports.parse_decimal("$1,234.50") == D("1234.50")
    assert imports.parse_decimal("1.234,50") == D("1234.50")
    assert imports.parse_decimal("12,5") == D("12.5")
    assert imports.parse_decimal("12 %") == D("12")
    with pytest.raises(ValueError):
        imports.parse_decimal("n/a")
    assert imports.norm_header(" Discount % ") == "discount_pct"
    with pytest.raises(imports.CSVError, match="SKU"):
        imports.parse_products(b"name,price\nx,1\n")
    with pytest.raises(imports.CSVError, match="empty"):
        imports.parse_products(b"  ")


def test_product_import_upserts_and_reports_skipped_rows(api):
    r = upload(api, "/rfq/products/import", PRODUCTS_CSV)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["inserted"], out["updated"]) == (2, 0)
    reasons = {s["row"]: s["reason"] for s in out["skipped"]}
    assert set(reasons) == {4, 5, 6, 7}
    assert "no SKU" in reasons[4] and "not a number" in reasons[5] and "already on row 2" in reasons[6]
    assert "name or description" in reasons[7]

    index = load_index()
    cup = index.get("CUP-12-W")
    assert (cup.list_price, cup.uom, cup.pack_qty, cup.stock) == (D("45.00"), "case", 500, 40)
    assert cup.name == "Paper cup 12oz" and cup.attributes == {"Color": "white", "Finish": "matte"}
    assert index.get("LID-12-B").attributes == {"Color": "black"}
    # the matcher sees the name and attributes, and finds products by them
    text, _ = call_tool(catalog_tools(index), "search_catalog", {"query": "black sip lid"})
    hits = json.loads(text)
    assert hits[0]["sku"] == "LID-12-B" and hits[0]["attributes"] == {"Color": "black"}
    assert "list_price" not in text

    updated = PRODUCTS_CSV.replace(b'"45,00"', b"47.25")
    out = upload(api, "/rfq/products/import", updated).json()
    assert (out["inserted"], out["updated"]) == (0, 2)
    assert load_index().get("CUP-12-W").list_price == D("47.25")

    listed = api.get("/rfq/products?q=lid", headers=bearer("rfq:read")).json()
    assert listed["total"] == 1 and listed["items"][0]["sku"] == "LID-12-B"
    assert api.get("/rfq/products", headers=bearer("rfq:read")).json()["total"] == 2

    assert upload(api, "/rfq/products/import", PRODUCTS_CSV, scope="rfq:read").status_code == 403
    assert api.delete("/rfq/products", headers=bearer("rfq:read")).status_code == 403
    assert api.delete("/rfq/products", headers=bearer("rfq:write")).json() == {"deleted": 2}
    assert len(load_index()) == 0
    bad = upload(api, "/rfq/products/import", b"title,cost\nx,1\n")
    assert bad.status_code == 422 and "SKU" in bad.json()["detail"]


def test_templates_import_cleanly(api):
    for kind in ("products", "customers"):
        r = api.get(f"/rfq/{kind}/template.csv", headers=bearer("rfq:read"))
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
        assert upload(api, f"/rfq/{kind}/import", r.content).json()["skipped"] == []
    assert len(load_index()) == 2
    assert find_customer("buyer@bigplant.com").contract_prices == {"WID-100-BLK": D("9.95"), "BOX-SCR-M4": D("7.20")}


def test_customer_import_with_contract_prices(api):
    upload_products_direct()
    r = upload(api, "/rfq/customers/import", CUSTOMERS_CSV)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["inserted"], out["updated"], out["contract_prices"]) == (2, 0, 2)
    assert {s["row"] for s in out["skipped"]} == {5, 6}  # not an address; 150% discount

    hq = find_customer("Buyer@Cafe-Chain.com")  # the buyer's own address beats the domain
    assert (hq.name, hq.tier, hq.discount_pct) == ("Cafe Chain HQ buying", "contract", D("5.00"))
    assert hq.contract_prices == {"CUP-12-W": D("39.50"), "LID-12-B": D("17.00")}
    other = find_customer("someone@cafe-chain.com")
    assert (other.name, other.discount_pct, other.contract_prices) == ("Cafe Chain Ltd", D("10.00"), {})

    listed = api.get("/rfq/customers", headers=bearer("rfq:read")).json()
    assert listed["total"] == 2
    assert {c["key"]: c["contract_prices"] for c in listed["items"]} == {"cafe-chain.com": 0,
                                                                           "buyer@cafe-chain.com": 2}
    # re-import replaces that customer's contract prices and updates the account
    again = b"email,company,discount,sku,contract price\nbuyer@cafe-chain.com,HQ,7,CUP-12-W,38\n"
    assert upload(api, "/rfq/customers/import", again).json()["updated"] == 1
    assert find_customer("buyer@cafe-chain.com").contract_prices == {"CUP-12-W": D("38.00")}


def test_contract_price_replaces_breaks_and_discount(db):
    upload_products_direct()
    imports.upsert_customers(imports.parse_customers(CUSTOMERS_CSV)[0])
    cup = load_index().get("CUP-12-W")
    p = price_line(cup, 1000, D("5"), D("39.50"))
    assert (p.units, p.list_unit_price, p.unit_price, p.line_total) == (2, D("45.00"), D("39.50"), D("79.00"))
    assert price_line(cup, 500, D("0"), D("50")).list_unit_price == D("50.00")  # never a negative discount

    ext = Extraction(lines=[line("2 cases CUP-12-W", 2, "case", pn="CUP-12-W")], questions=[], special_requests=[],
                     requested_date=None)
    rfq = RFQInput(sender="buyer@cafe-chain.com", subject="cups", body="2 cases CUP-12-W")
    quote = process_rfq(fake_llm(ext), rfq, load_index(), find_customer(rfq.sender), ws=PACKAGING)
    assert (quote.subtotal, quote.discount, quote.total) == (D("90.00"), D("11.00"), D("79.00"))
    assert "contract_prices" not in quote.model_dump()["customer"]  # never stored on the quote


# ---- sending the approved reply ----------------------------------------------------------------


class FakeSMTP:
    sent: list[EmailMessage] = []

    def send_message(self, msg: EmailMessage) -> None:
        FakeSMTP.sent.append(msg)

    def quit(self) -> None:
        pass


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(mail, "smtp_settings", lambda: mail.SmtpSettings(
        host="smtp.test", port=587, user="sales@cupco.test", password="x", sender="CupCo <sales@cupco.test>"))  # noqa: S106
    monkeypatch.setattr(mail, "_smtp", lambda _s: FakeSMTP())
    return FakeSMTP


def quoted_rfq(api) -> str:
    seed_catalog()
    payload = {"sender": "maria@acme-mfg.com", "subject": "RFQ bearings", "body": "40 ea 6205-2RS",
               "message_id": "<rfq-1@acme-mfg.com>"}
    rfq_id = api.post("/rfq", json=payload, headers=bearer("rfq:write")).json()["rfq_id"]
    ext = Extraction(lines=[line("40 ea 6205-2RS", 40, pn="6205-2RS")], questions=[], special_requests=[],
                     requested_date=None)
    api.app.state.queues[STREAM].work_once("t", lambda p: handle(fake_llm(ext, usd_reply), p, TEMPLATE), block_ms=10)
    return rfq_id


def test_send_approved_quote_by_email(api, smtp):
    rfq_id = quoted_rfq(api)
    url = f"/rfq/{rfq_id}/send"
    got = api.get(f"/rfq/{rfq_id}", headers=bearer("rfq:read")).json()
    assert got["sent"] is None and got["reply_subject"] == "Re: RFQ bearings"
    assert got["message_id"] == "<rfq-1@acme-mfg.com>"

    r = api.post(url, headers=bearer("rfq:review"))
    assert r.status_code == 409 and "approve" in r.json()["detail"]  # not approved yet
    assert api.post(f"/rfq/{rfq_id}/approve", headers=bearer("rfq:review", subject="rep1")).status_code == 200
    assert api.post(url, headers=bearer("rfq:read")).status_code == 403

    body = "Hi Maria,\n40 x 6205-2RS at €10.65 = €426.00. Total €426.00\nRep"
    r = api.post(url, json={"body": body}, headers=bearer("rfq:review", subject="rep1"))
    assert r.status_code == 200, r.text
    sent = r.json()["sent"]
    assert sent["to_addr"] == "maria@acme-mfg.com" and sent["subject"] == "Re: RFQ bearings"
    assert sent["sent_by"] == "rep1" and sent["body"] == body
    [msg] = smtp.sent
    assert msg["To"] == "maria@acme-mfg.com" and msg["In-Reply-To"] == "<rfq-1@acme-mfg.com>"
    assert msg["References"] == "<rfq-1@acme-mfg.com>" and msg.get_content().strip() == body

    again = api.post(url, headers=bearer("rfq:review"))
    assert again.status_code == 400 and "already" in again.json()["detail"]
    assert len(smtp.sent) == 1
    got = api.get(f"/rfq/{rfq_id}", headers=bearer("rfq:read")).json()
    assert got["sent"]["message_id"] == sent["message_id"]
    assert api.get("/rfq", headers=bearer("rfq:read")).json()[0]["sent_at"] is not None
    with connect() as conn:
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions[-2:] == ["email.sent", "quote.send"]


def test_send_uses_the_draft_and_reports_mail_errors(api, monkeypatch):
    rfq_id = quoted_rfq(api)
    api.post(f"/rfq/{rfq_id}/approve", headers=bearer("rfq:review"))
    monkeypatch.setattr(mail, "smtp_settings", lambda: None)
    r = api.post(f"/rfq/{rfq_id}/send", headers=bearer("rfq:review"))
    assert r.status_code == 400 and "SMTP" in r.json()["detail"]

    sent: list[EmailMessage] = []

    class Boom:
        def send_message(self, msg):
            sent.append(msg)

        def quit(self):
            pass

    monkeypatch.setattr(mail, "smtp_settings", lambda: mail.SmtpSettings("h", 587, "u", "p", "s@x.test"))
    monkeypatch.setattr(mail, "_smtp", lambda _s: Boom())
    r = api.post(f"/rfq/{rfq_id}/send", json={"subject": "Your bearings quote"}, headers=bearer("rfq:review"))
    assert r.status_code == 200, r.text
    assert sent[0]["Subject"] == "Your bearings quote" and "$426.00" in sent[0].get_content()  # the drafted body


# ---- the inbox ---------------------------------------------------------------------------------


def inbound(uid: str, message_id: str | None, sender: str = "Buyer <buyer@acme-mfg.com>", body: str = "40 ea 6205-2RS",
            attachments=()) -> mail.InboundEmail:
    return mail.InboundEmail(uid=uid, message_id=message_id, sender=sender, subject=f"RFQ {uid}", body=body,
                             attachments=list(attachments))


@pytest.fixture
def mailbox(monkeypatch):
    box = {"unseen": [], "seen": []}
    monkeypatch.setattr(inbox, "get_config", lambda key: "on" if key == "rfq_inbox_enabled" else "")
    monkeypatch.setattr(mail, "imap_settings", lambda: mail.ImapSettings("imap.test", 993, "rfq@cupco.test", "p",
                                                                         "INBOX"))
    monkeypatch.setattr(mail, "fetch_unseen", lambda limit: [m for m in box["unseen"] if m.uid not in box["seen"]])
    monkeypatch.setattr(mail, "mark_seen", lambda uids: box["seen"].extend(uids))
    return box


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def test_inbox_poll_creates_queued_rfqs_once(api, mailbox):
    queue = api.app.state.queues[STREAM]
    pdf = {"filename": "rfq.pdf", "media_type": "application/pdf", "data_base64": b64(b"%PDF-1.4")}
    jpg = {"filename": "photo.jpg", "media_type": "image/jpg", "data_base64": b64(b"\xff\xd8")}
    xlsx = {"filename": "list.xlsx", "media_type": "application/vnd.ms-excel", "data_base64": b64(b"PK")}
    mailbox["unseen"] = [
        inbound("1", "<a@acme>", attachments=[pdf, jpg, xlsx]),
        inbound("2", "<a@acme>"),  # the same email delivered twice
        inbound("3", None, body="Please quote 10 ea 6203-2RS"),
        inbound("4", "<b@x>", sender="MAILER-DAEMON@mail.test", body="Delivery failed"),
        inbound("5", "<c@x>", sender="rfq@cupco.test", body="our own mail"),
    ]
    counts = inbox.poll_once(queue)
    assert counts == {"enabled": True, "created": 2, "duplicates": 1, "skipped": 2, "failed": 0}
    assert sorted(mailbox["seen"]) == ["1", "2", "3", "4", "5"]

    with connect() as conn:
        rows = conn.execute("SELECT id, created_by, sender, message_id, attachments, body FROM rfq_requests "
                            "ORDER BY received_at").fetchall()
    assert [r["created_by"] for r in rows] == ["inbox", "inbox"]
    first = next(r for r in rows if r["message_id"] == "<a@acme>")
    assert first["sender"] == "buyer@acme-mfg.com"
    assert [(a["filename"], a["media_type"]) for a in first["attachments"]] == [
        ("rfq.pdf", "application/pdf"), ("photo.jpg", "image/jpeg")]
    assert "list.xlsx" in first["body"]  # the rep is told what could not be read
    assert all(r["message_id"] for r in rows)  # a missing Message-ID gets a stable stand-in

    jobs: list[dict] = []
    assert queue.work_once("t", jobs.append, block_ms=10) == 2
    assert {j["rfq_id"] for j in jobs} == {str(r["id"]) for r in rows}

    assert inbox.poll_once(queue)["created"] == 0  # nothing unread left
    mailbox["seen"].clear()  # the server lost our \Seen flags: still no duplicates
    counts = inbox.poll_once(queue)
    assert (counts["created"], counts["duplicates"]) == (0, 3)


def test_inbox_poll_is_off_until_enabled_and_keeps_failed_messages_unread(api, mailbox, monkeypatch):
    queue = api.app.state.queues[STREAM]
    mailbox["unseen"] = [inbound("1", "<a@acme>"), inbound("2", "<b@acme>")]
    monkeypatch.setattr(inbox, "get_config", lambda key: "off")
    assert inbox.poll_once(queue)["enabled"] is False and mailbox["seen"] == []
    monkeypatch.setattr(inbox, "get_config", lambda key: "on")
    monkeypatch.setattr(mail, "imap_settings", lambda: None)
    assert inbox.poll_once(queue)["enabled"] is False

    monkeypatch.setattr(mail, "imap_settings", lambda: mail.ImapSettings("h", 993, "u@x.test", "p", "INBOX"))
    real_submit = inbox.store.submit

    def flaky(q, who, rfq):
        if rfq.message_id == "<a@acme>":
            raise RuntimeError("database hiccup")
        return real_submit(q, who, rfq)

    monkeypatch.setattr(inbox.store, "submit", flaky)
    counts = inbox.poll_once(queue)
    assert (counts["created"], counts["failed"]) == (1, 1) and mailbox["seen"] == ["2"]
