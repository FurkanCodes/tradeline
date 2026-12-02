"""The web console's API: first-run setup, sign-in, CSRF, encrypted keys, roles, approvals."""

from __future__ import annotations

import pytest

from tradeline.core import accounts, credentials
from tradeline.core.db import connect
from tradeline.web import routes as console

CSRF = {"X-Tradeline-CSRF": "1"}
KEY = "sk-ant-api03-" + "A1b2C3d4" * 6
PASSWORD = "correct horse battery"  # noqa: S105 - test fixture


@pytest.fixture(autouse=True)
def _fresh_limiter():
    console.limiter.failures.clear()
    credentials.invalidate()
    yield
    credentials.invalidate()


def setup_admin(api, email="admin@example.com"):
    code = api.app.state.setup_code
    r = api.post("/api/auth/setup", json={"setup_code": code, "email": email, "name": "Ada", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r


def test_first_run_needs_the_setup_code(api):
    assert api.get("/api/auth/state").json() == {"needs_setup": True}
    bad = api.post("/api/auth/setup", json={"setup_code": "NOPE-NOPE-NOPE", "email": "a@example.com",
                                            "name": "A", "password": PASSWORD})
    assert bad.status_code == 403
    assert accounts.count_users() == 0
    setup_admin(api)
    assert api.get("/api/auth/me").json()["user"]["role"] == "admin"
    assert api.get("/api/auth/state").json() == {"needs_setup": False}
    again = api.post("/api/auth/setup", json={"setup_code": "x", "email": "b@example.com", "name": "B",
                                              "password": PASSWORD})
    assert again.status_code == 409


def test_session_cookie_is_httponly_and_strict(api):
    r = setup_admin(api)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_cookie_writes_need_the_csrf_header(api):
    setup_admin(api)
    url = "/api/settings/config/model"
    assert api.put(url, json={"value": "claude-sonnet-5-5"}).status_code == 403
    assert api.put(url, json={"value": "claude-sonnet-5-5"}, headers=CSRF).status_code == 200
    assert credentials.get_config("model") == "claude-sonnet-5-5"


def test_login_and_rate_limit(api):
    setup_admin(api)
    api.post("/api/auth/logout", headers=CSRF)
    api.cookies.clear()
    assert api.get("/api/auth/me").status_code == 401
    for _ in range(console.limiter.limit):
        assert api.post("/api/auth/login", json={"email": "admin@example.com", "password": "wrong"}).status_code == 401
    blocked = api.post("/api/auth/login", json={"email": "admin@example.com", "password": PASSWORD})
    assert blocked.status_code == 429
    console.limiter.failures.clear()
    ok = api.post("/api/auth/login", json={"email": "ADMIN@example.com", "password": PASSWORD})
    assert ok.status_code == 200
    assert api.get("/api/auth/me").status_code == 200


def test_api_key_is_encrypted_and_never_returned(api):
    setup_admin(api)
    r = api.put("/api/settings/credentials/anthropic_api_key", json={"value": KEY}, headers=CSRF)
    assert r.status_code == 200, r.text
    assert KEY not in r.text and r.json()["hint"].endswith(KEY[-4:])
    view = api.get("/api/settings").text
    assert KEY not in view
    with connect() as conn:
        stored = conn.execute("SELECT ciphertext FROM app_credentials").fetchone()["ciphertext"]
        audit = conn.execute("SELECT detail::text AS d FROM audit_log WHERE action = 'credential.set'").fetchone()["d"]
    assert KEY not in stored and KEY not in audit
    assert credentials.get_credential("anthropic_api_key") == KEY
    llm = credentials.make_llm()
    assert llm is not None and llm.client.api_key == KEY


def test_invalid_key_is_refused(api):
    setup_admin(api)
    r = api.put("/api/settings/credentials/anthropic_api_key", json={"value": "not-a-key"}, headers=CSRF)
    assert r.status_code == 422
    assert credentials.make_llm() is None


def test_console_key_wins_over_env(api, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-env-" + "x" * 20)
    assert credentials.describe_credential("anthropic_api_key")["source"] == "environment"
    credentials.set_credential("anthropic_api_key", KEY, "tester")
    assert credentials.get_credential("anthropic_api_key") == KEY
    credentials.delete_credential("anthropic_api_key", "tester")
    assert credentials.get_credential("anthropic_api_key").startswith("sk-ant-from-env-")


def test_members_cannot_change_keys_or_people(api):
    setup_admin(api)
    assert api.post("/api/users", json={"email": "m@example.com", "name": "Mo", "password": PASSWORD},
                    headers=CSRF).status_code == 201
    api.post("/api/auth/logout", headers=CSRF)
    api.cookies.clear()
    assert api.post("/api/auth/login", json={"email": "m@example.com", "password": PASSWORD}).status_code == 200
    assert api.put("/api/settings/credentials/anthropic_api_key", json={"value": KEY},
                   headers=CSRF).status_code == 403
    assert api.get("/api/users").status_code == 403
    assert api.get("/catalog/jobs").status_code == 200  # but every system works


def test_last_admin_and_self_cannot_be_removed(api):
    setup_admin(api)
    me = api.get("/api/auth/me").json()["user"]
    assert api.delete(f"/api/users/{me['id']}", headers=CSRF).status_code == 409
    other = accounts.create_user("b@example.com", "B", PASSWORD, "member", "t")
    assert api.delete(f"/api/users/{other['id']}", headers=CSRF).status_code == 200
    with pytest.raises(accounts.AccountError, match="last admin"):
        accounts.delete_user(me["id"], actor_id=-1, actor="t")


def test_password_change_ends_other_sessions(api):
    setup_admin(api)
    old_cookie = api.cookies.get("tl_session")
    r = api.post("/api/auth/password", json={"current": PASSWORD, "new": "another long password"}, headers=CSRF)
    assert r.status_code == 200
    assert api.get("/api/auth/me").status_code == 200  # this session got a fresh cookie
    api.cookies.clear()
    api.cookies.set("tl_session", old_cookie)
    assert api.get("/api/auth/me").status_code == 401


def test_overview_and_samples(api):
    setup_admin(api)
    o = api.get("/api/overview").json()
    assert o["ai_ready"] is False and o["counts"]["catalog_review"] == 0
    assert "supplier_sku" in api.get("/api/samples/catalog.csv").text.splitlines()[0]
    assert api.get("/api/samples/rfq").json()[0]["sender"]
    assert api.get("/api/samples/leads.csv").text.startswith("name,email")


def test_storeops_approve_and_reject_from_console(api):
    from tradeline.storeops.ops import StoreOps
    from tradeline.storeops.store import DemoStore, seed_demo

    seed_demo()
    setup_admin(api)
    ops = StoreOps(DemoStore(), actor="assistant")
    sku = DemoStore().stock()[0].sku
    before = DemoStore().stock_item(sku).on_hand
    first = ops.request("adjust_inventory", {"sku": sku, "delta": 3, "reason": "cycle count"})
    second = ops.request("add_order_note", {"number": 1001, "note": "call before delivery"})
    assert DemoStore().stock_item(sku).on_hand == before  # nothing changes on request

    pending = api.get("/storeops/pending").json()["pending"]
    assert {p["id"] for p in pending} == {first["action_id"], second["action_id"]}
    ok = api.post(f"/storeops/pending/{first['action_id']}/approve", headers=CSRF)
    assert ok.status_code == 200, ok.text
    assert DemoStore().stock_item(sku).on_hand == before + 3
    assert api.post(f"/storeops/pending/{first['action_id']}/approve", headers=CSRF).status_code == 409  # single use
    assert api.post(f"/storeops/pending/{second['action_id']}/reject", headers=CSRF).status_code == 200
    assert api.post(f"/storeops/pending/{second['action_id']}/approve", headers=CSRF).status_code == 409
    assert api.get("/storeops/snapshot").json()["sales"]["orders"] > 0


def test_ask_without_a_key_says_so(api):
    setup_admin(api)
    r = api.post("/storeops/ask", json={"question": "what is stuck?"}, headers=CSRF)
    assert r.status_code == 409 and "Anthropic API key" in r.json()["detail"]


def test_console_page_has_security_headers(api):
    r = api.get("/")
    assert r.status_code in (200, 503)  # 503 when the React console has not been built
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_console_assets_have_browser_mime_types():
    import mimetypes

    import tradeline.api.main  # noqa: F401  (registers the types)

    assert mimetypes.guess_type("app.js")[0] == "text/javascript"
    assert mimetypes.guess_type("app.css")[0] == "text/css"
