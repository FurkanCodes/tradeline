"""The company workspace, setup checklist and email plumbing."""

from __future__ import annotations

import pytest

from tradeline.core import credentials, mail, workspace
from tradeline.core.db import connect

CSRF = {"X-Tradeline-CSRF": "1"}
PASSWORD = "correct horse battery"  # noqa: S105 - test fixture

PROFILE = {"company_name": "Northwind Packaging", "what_we_sell": "Corrugated boxes, mailers and pallet wrap.",
           "customers": "eCommerce brands and 3PL warehouses.", "sales_signature": "Northwind Sales",
           "currency": "EUR", "reply_tone": "brief and warm", "website": ""}
BOX = {"key": "shipping_box", "label": "Shipping Boxes", "attributes": [
    {"name": "Inner Dimensions", "description": "L x W x H, e.g. 12 x 10 x 8 in", "required": True},
    {"name": "flute", "description": "e.g. B flute, C flute, BC double wall", "required": False}]}


@pytest.fixture(autouse=True)
def _fresh():
    from tradeline.web import routes as console

    console.limiter.failures.clear()
    credentials.invalidate()
    yield
    credentials.invalidate()


def setup_admin(api):
    r = api.post("/api/auth/setup", json={"setup_code": api.app.state.setup_code, "email": "admin@example.com",
                                          "name": "Ada", "password": PASSWORD})
    assert r.status_code == 200, r.text


def test_unconfigured_workspace_is_the_template(db):
    assert not workspace.is_configured()
    assert workspace.load() == workspace.TEMPLATE


def test_company_first_then_blank_workspace(api):
    setup_admin(api)
    early = api.put("/api/workspace/product_types", json=[BOX], headers=CSRF)
    assert early.status_code == 422 and "company" in early.json()["detail"]

    r = api.put("/api/workspace/profile", json=PROFILE, headers=CSRF)
    assert r.status_code == 200, r.text
    ws = workspace.load()
    assert ws.profile.company_name == "Northwind Packaging"
    assert ws.product_types == []  # not the industrial template
    assert "Northwind" in ws.leads.who_we_serve and ws.reviewed == ["profile"]

    r = api.put("/api/workspace/product_types", json=[BOX], headers=CSRF)
    assert r.status_code == 200, r.text
    ws = workspace.load()
    assert ws.product_types[0].attributes[0].name == "inner_dimensions"
    assert "## shipping_box (Shipping Boxes)" in ws.taxonomy_prompt()
    assert "inner_dimensions [required]" in ws.taxonomy_prompt()
    assert ws.reviewed == ["product_types", "profile"]


def test_bad_workspace_input_is_explained(api):
    setup_admin(api)
    api.put("/api/workspace/profile", json=PROFILE, headers=CSRF)
    dup = api.put("/api/workspace/product_types", json=[BOX, BOX], headers=CSRF)
    assert dup.status_code == 422 and "same key" in dup.json()["detail"]
    bad = api.put("/api/workspace/profile", json={**PROFILE, "currency": "euro"}, headers=CSRF)
    assert bad.status_code == 422 and "currency" in bad.json()["detail"]
    assert api.put("/api/workspace/nope", json={}, headers=CSRF).status_code == 422


def test_members_cannot_change_the_workspace(api):
    setup_admin(api)
    r = api.post("/api/users", json={"email": "m@example.com", "name": "M", "password": "member password 1",
                                     "role": "member"}, headers=CSRF)
    assert r.status_code == 201, r.text
    api.cookies.clear()
    api.post("/api/auth/login", json={"email": "m@example.com", "password": "member password 1"})
    assert api.get("/api/workspace").status_code == 200
    assert api.put("/api/workspace/profile", json=PROFILE, headers=CSRF).status_code == 403


def test_setup_checklist_tracks_progress(api):
    setup_admin(api)
    s = api.get("/api/setup").json()
    assert s["done"] == 0 and s["total"] == 6
    api.put("/api/workspace/profile", json=PROFILE, headers=CSRF)
    api.put("/api/workspace/product_types", json=[BOX], headers=CSRF)
    done = {x["key"] for x in api.get("/api/setup").json()["steps"] if x["done"]}
    assert done == {"company", "product_types"}


def test_sample_setup_loads_template_and_catalog(api):
    setup_admin(api)
    r = api.post("/api/setup/sample-data", headers=CSRF)
    assert r.status_code == 200, r.text
    assert r.json()["products"] > 0
    ws = workspace.load()
    assert ws.profile == workspace.TEMPLATE.profile and set(ws.reviewed) == set(workspace.PARTS)
    done = {x["key"] for x in api.get("/api/setup").json()["steps"] if x["done"]}
    assert {"company", "product_types", "catalog", "leads"} <= done
    assert api.post("/api/setup/sample-data", headers=CSRF).status_code == 200  # loading twice is fine


def test_email_test_without_settings_says_what_is_missing(api):
    setup_admin(api)
    r = api.post("/api/settings/email/test/smtp", headers=CSRF)
    assert r.json() == {"ok": False, "message": "Add the SMTP server and password first."}
    assert api.post("/api/settings/email/test/pop3", headers=CSRF).status_code == 404


class _FakeSMTP:
    sent: list = []

    def send_message(self, msg):
        self.sent.append(msg)

    def quit(self):
        pass


def _smtp_ready(monkeypatch):
    credentials.set_config("smtp_host", "smtp.example.com", "t")
    credentials.set_config("smtp_user", "sales@northwind.example", "t")
    credentials.set_config("smtp_from", "Northwind Sales <sales@northwind.example>", "t")
    credentials.set_credential("smtp_password", "app-password", "t")
    _FakeSMTP.sent = []
    monkeypatch.setattr(mail, "_smtp", lambda s: _FakeSMTP())


def test_send_is_once_per_ref_and_audited(db, monkeypatch):
    _smtp_ready(monkeypatch)
    out = mail.send(system="rfq", ref="q1", to="Buyer <buyer@acme.example>", subject="Re: RFQ", body="Hi",
                    actor="ada", in_reply_to="<abc@acme.example>")
    assert out["to"] == "buyer@acme.example"
    msg = _FakeSMTP.sent[0]
    assert msg["In-Reply-To"] == "<abc@acme.example>" and msg["From"].startswith("Northwind Sales")
    with pytest.raises(mail.MailError, match="already"):
        mail.send(system="rfq", ref="q1", to="buyer@acme.example", subject="Re: RFQ", body="Hi", actor="ada")
    assert len(_FakeSMTP.sent) == 1
    assert mail.already_sent("rfq", "q1")["to_addr"] == "buyer@acme.example"
    with connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM audit_log WHERE action = 'email.sent'").fetchone()["n"] == 1


def test_failed_send_can_be_retried(db, monkeypatch):
    _smtp_ready(monkeypatch)

    def refuse(s):
        raise mail.MailError("the mail server rejected the SMTP username or password")

    monkeypatch.setattr(mail, "_smtp", refuse)
    with pytest.raises(mail.MailError, match="rejected"):
        mail.send(system="leads", ref="l1", to="x@y.example", subject="Hello", body="b", actor="ada")
    assert mail.already_sent("leads", "l1") is None
    monkeypatch.setattr(mail, "_smtp", lambda s: _FakeSMTP())
    mail.send(system="leads", ref="l1", to="x@y.example", subject="Hello", body="b", actor="ada")
    assert mail.already_sent("leads", "l1")


@pytest.mark.parametrize("to", ["not-an-address", "a@b.example\nBcc: evil@x.example"])
def test_send_refuses_bad_recipients(db, monkeypatch, to):
    _smtp_ready(monkeypatch)
    with pytest.raises(mail.MailError, match="recipient"):
        mail.send(system="rfq", ref="bad", to=to, subject="s", body="b", actor="ada")


def test_parse_inbound_email_with_attachment():
    raw = (b"From: Buyer <buyer@acme.example>\r\nSubject: RFQ 42\r\nMessage-ID: <m1@acme.example>\r\n"
           b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=XX\r\n\r\n"
           b"--XX\r\nContent-Type: text/html\r\n\r\n<p>Need 20 x <b>6205-2RS</b></p><script>x()</script>\r\n"
           b"--XX\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=po.pdf\r\n"
           b"Content-Transfer-Encoding: base64\r\n\r\nJVBERi0xLjQ=\r\n--XX--\r\n")
    m = mail.parse("7", raw)
    assert m.sender == "buyer@acme.example" and m.message_id == "<m1@acme.example>"
    assert "6205-2RS" in m.body and "x()" not in m.body
    assert m.attachments[0]["filename"] == "po.pdf" and m.attachments[0]["media_type"] == "application/pdf"
