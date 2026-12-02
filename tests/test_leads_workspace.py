"""Leads for any company: the workspace rubric drives the prompts, and replies go out by email."""

from __future__ import annotations

import pytest
from psycopg.types.json import Jsonb

from tradeline.core import mail
from tradeline.core.db import connect
from tradeline.core.llm import FakeLLM
from tradeline.core.workspace import LEADS_EVAL, TEMPLATE, Workspace
from tradeline.core.workspace import Disqualifier as WsDisqualifier
from tradeline.leads import store
from tradeline.leads.enrich import FixtureProvider
from tradeline.leads.jobs import STREAM, handle
from tradeline.leads.models import Disqualifier, LeadIn
from tradeline.leads.pipeline import SCORE_SYSTEM, assess, resolve_disqualifiers, score_system

from .conftest import bearer
from .test_leads import LEAD, a_reply, a_score


def packaging_ws() -> Workspace:
    data = TEMPLATE.model_dump()
    data["profile"].update(company_name="Boxwell Packaging", what_we_sell="Corrugated boxes and pallet wrap.",
                           customers="Warehouses and 3PLs.", sales_signature="Dana, Boxwell sales",
                           reply_tone="warm and brief")
    data["leads"].update(
        who_we_serve="Warehouses, fulfillment centers and 3PLs that buy packaging by the pallet.",
        strong_signals="- volume: pallets per month.\n- sites: number of warehouses.",
        disqualifiers=[{"kind": "consumer_only", "description": "buying a few boxes for a house move."},
                       {"kind": "reseller_fishing", "description": "a broker shopping our prices."}])
    return Workspace.model_validate(data)


def recording(score=None, reply=None) -> tuple[FakeLLM, dict[str, str]]:
    systems: dict[str, str] = {}

    def responder(label, value):
        def fn(system, _content, _schema):
            systems[label] = system
            return value
        return fn

    llm = FakeLLM({"leads.score": responder("leads.score", score or a_score()),
                   "leads.reply": responder("leads.reply", reply or a_reply())})
    return llm, systems


def _assess(llm, ws=None):
    return assess(llm, LeadIn.model_validate(LEAD), FixtureProvider(), ws)


# --- the workspace reaches the prompts -------------------------------------------------------------

def test_default_prompts_are_the_template_rubric():
    llm, systems = recording()
    _assess(llm)
    assert systems["leads.score"] == SCORE_SYSTEM == score_system(TEMPLATE)
    assert TEMPLATE.lead_rubric() in SCORE_SYSTEM
    assert f"from {TEMPLATE.profile.company_name}" in systems["leads.reply"]


def test_custom_workspace_rubric_and_profile_reach_the_prompts():
    ws = packaging_ws()
    llm, systems = recording()
    a = _assess(llm, ws)
    assert a.reply is not None
    score_prompt, reply_prompt = systems["leads.score"], systems["leads.reply"]
    assert "Warehouses, fulfillment centers and 3PLs" in score_prompt
    assert "- reseller_fishing: a broker shopping our prices." in score_prompt
    assert "student_or_job_seeker" not in score_prompt and "eCommerce growth agency" not in score_prompt
    assert "from Boxwell Packaging" in reply_prompt and "Corrugated boxes and pallet wrap." in reply_prompt
    assert 'Sign off as "Dana, Boxwell sales, Boxwell Packaging"' in reply_prompt
    assert "warm and brief" in reply_prompt


def test_queue_handler_loads_the_workspace_once_per_job(db, fake_redis, monkeypatch):
    from tradeline.core.queue import Queue

    loads = []
    monkeypatch.setattr(store.workspace, "load", lambda: loads.append(1) or packaging_ws())
    queue = Queue(fake_redis, STREAM)
    lead_id = store.submit(queue, LeadIn.model_validate(LEAD), "web_form")["lead_id"]
    llm, systems = recording()
    handle(llm, {"lead_id": lead_id}, FixtureProvider())
    assert loads == [1]
    assert "reseller_fishing" in systems["leads.score"] and "Boxwell Packaging" in systems["leads.reply"]
    assert store.get_lead(lead_id)["status"] == "ready"


# --- disqualifier kinds come from the workspace -------------------------------------------------------

def test_disqualifier_kinds_are_matched_to_the_workspace_list():
    ws = packaging_ws()
    found = [Disqualifier(kind="Consumer Only", evidence="a"), Disqualifier(kind="reseller_fishin", evidence="b"),
             Disqualifier(kind="b2c_only", evidence="c")]
    kept, issues = resolve_disqualifiers(found, ws)
    assert [d.kind for d in kept] == ["consumer_only", "reseller_fishing"]
    assert len(issues) == 1 and "'b2c_only'" in issues[0]
    # the lead eval workspace knows b2c_only, so the eval labels keep working
    assert [d.kind for d in resolve_disqualifiers(found[2:], LEADS_EVAL)[0]] == ["b2c_only"]


def test_unknown_disqualifier_is_dropped_and_sent_to_review_not_forced_to_d():
    score = a_score(disqualifiers=[Disqualifier(kind="b2c_only", evidence="Budget is approved")])
    llm, _ = recording(score=score)
    a = _assess(llm, packaging_ws())
    assert a.tier == "A" and a.status == "needs_review" and a.score.disqualifiers == []
    assert any("unknown disqualifier 'b2c_only'" in i for i in a.issues)


def test_known_disqualifier_in_custom_workspace_forces_d():
    score = a_score(disqualifiers=[Disqualifier(kind="consumer-only", evidence="Budget is approved")])
    llm, _ = recording(score=score)
    a = _assess(llm, packaging_ws())
    assert (a.tier, a.status) == ("D", "disqualified")
    assert [d.kind for d in a.score.disqualifiers] == ["consumer_only"]


def test_workspace_disqualifier_model_is_the_one_we_validate_against():
    assert {d.kind for d in LEADS_EVAL.leads.disqualifiers} >= {"b2c_only", "spam", "vendor_pitch", "competitor",
                                                              "student_or_job_seeker"}
    assert WsDisqualifier(kind="Vendor Pitch", description="x").kind == "vendor_pitch"


# --- sending the reply by email -----------------------------------------------------------------------

class FakeSMTP:
    def __init__(self, outbox: list, fail: Exception | None = None) -> None:
        self.outbox, self.fail = outbox, fail

    def send_message(self, msg) -> None:
        if self.fail:
            raise self.fail
        self.outbox.append(msg)

    def quit(self) -> None:
        pass


@pytest.fixture
def smtp(monkeypatch):
    """Real ``mail.send`` (claim row, idempotency, audit), with the network replaced."""
    state: dict = {"outbox": [], "fail": None}
    settings = mail.SmtpSettings(host="smtp.test", port=587, user="sales@boxwell.test", password="x",  # noqa: S106
                                 sender="Boxwell Sales <sales@boxwell.test>")
    monkeypatch.setattr(mail, "smtp_settings", lambda: settings)

    def connect_smtp(_s):
        if isinstance(state["fail"], mail.MailError):
            raise state["fail"]
        return FakeSMTP(state["outbox"], state["fail"])

    monkeypatch.setattr(mail, "_smtp", connect_smtp)
    return state


def assessed_lead(api) -> str:
    queue = api.app.state.queues[STREAM]
    lead_id = store.submit(queue, LeadIn.model_validate(LEAD), "web_form")["lead_id"]
    llm, _ = recording()
    handle(llm, {"lead_id": lead_id}, FixtureProvider())
    return lead_id


def test_send_reply_happy_path_with_edits_then_idempotent(api, smtp):
    lead_id = assessed_lead(api)
    before = api.get(f"/leads/{lead_id}", headers=bearer("leads:read")).json()
    assert before["sent"] is None and before["reply"]["subject"] == "Your Magento 1 migration"

    url = f"/leads/{lead_id}/send-reply"
    assert api.post(url, json={}, headers=bearer("leads:read")).status_code == 403
    r = api.post(url, json={"body": "Hi Rachel, edited by a person.\n\nDana"},
                 headers=bearer("leads:write", subject="dana"))
    assert r.status_code == 200, r.text
    sent = r.json()["sent"]
    assert (sent["to"], sent["subject"], sent["sent_by"]) == (LEAD["email"], "Your Magento 1 migration", "dana")
    [msg] = smtp["outbox"]
    assert msg["To"] == LEAD["email"] and msg["Subject"] == "Your Magento 1 migration"
    assert msg.get_content().strip() == "Hi Rachel, edited by a person.\n\nDana"

    after = api.get(f"/leads/{lead_id}", headers=bearer("leads:read")).json()
    assert after["sent"]["at"] and after["sent"]["message_id"] == msg["Message-ID"]

    again = api.post(url, headers=bearer("leads:write"))
    assert again.status_code == 409 and "already sent" in again.json()["detail"]
    assert len(smtp["outbox"]) == 1
    with connect() as conn:
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions == ["lead.assess", "email.sent"]


def test_send_reply_defaults_to_the_draft_and_a_custom_subject(api, smtp):
    lead_id = assessed_lead(api)
    r = api.post(f"/leads/{lead_id}/send-reply", json={"subject": "Following up"}, headers=bearer("leads:write"))
    assert r.status_code == 200, r.text
    [msg] = smtp["outbox"]
    assert msg["Subject"] == "Following up" and "moving off Magento 1" in msg.get_content()


def test_send_reply_failure_is_400_and_can_be_retried(api, smtp):
    lead_id = assessed_lead(api)
    url = f"/leads/{lead_id}/send-reply"
    smtp["fail"] = mail.MailError("the mail server rejected the SMTP username or password")
    r = api.post(url, headers=bearer("leads:write"))
    assert r.status_code == 400 and r.json()["detail"] == "the mail server rejected the SMTP username or password"
    assert api.get(f"/leads/{lead_id}", headers=bearer("leads:read")).json()["sent"] is None

    smtp["fail"] = None
    assert api.post(url, headers=bearer("leads:write")).status_code == 200
    assert len(smtp["outbox"]) == 1


def test_send_reply_without_smtp_settings_is_400(api, monkeypatch):
    lead_id = assessed_lead(api)
    monkeypatch.setattr(mail, "smtp_settings", lambda: None)
    r = api.post(f"/leads/{lead_id}/send-reply", headers=bearer("leads:write"))
    assert r.status_code == 400 and "not set up" in r.json()["detail"]


def test_send_reply_conflicts(api, smtp):
    with connect() as conn:
        no_email = conn.execute(
            "INSERT INTO leads (source, dedupe_key, email_domain, lead, status) VALUES "
            "('csv_import', 'k1', 'x.example', %s, 'ready') RETURNING id",
            (Jsonb({"name": "X", "message": "hi"}),)).fetchone()["id"]
        no_draft = conn.execute(
            "INSERT INTO leads (source, dedupe_key, email_domain, lead, status) VALUES "
            "('csv_import', 'k2', 'x.example', %s, 'disqualified') RETURNING id",
            (Jsonb({"name": "X", "email": "x@x.example", "message": "hi"}),)).fetchone()["id"]
    w = bearer("leads:write")
    r = api.post(f"/leads/{no_email}/send-reply", json={"body": "Hello"}, headers=w)
    assert r.status_code == 409 and "no email" in r.json()["detail"]
    assert api.post(f"/leads/{no_draft}/send-reply", headers=w).status_code == 409
    r = api.post(f"/leads/{no_draft}/send-reply", json={"body": "Thanks, but not a fit."}, headers=w)
    assert r.status_code == 200
    assert smtp["outbox"][0]["Subject"] == f"Re: your inquiry to {TEMPLATE.profile.company_name}"
    assert api.post("/leads/00000000-0000-0000-0000-000000000000/send-reply", headers=w).status_code == 404
    assert smtp["outbox"][0]["To"] == "x@x.example" and len(smtp["outbox"]) == 1
