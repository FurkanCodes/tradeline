from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta

import httpx
import mcp.types as mt
import pytest
from mcp import Client
from starlette.testclient import TestClient

from tradeline.core.db import connect
from tradeline.core.evals import run_eval
from tradeline.core.llm import FakeLLM, call_tool
from tradeline.storeops import approvals
from tradeline.storeops.approvals import OpsError, Policy
from tradeline.storeops.evalspec import OpsAnswer, Reference, build
from tradeline.storeops.ops import StoreOps, llm_tools
from tradeline.storeops.server import JWTVerifier, build_server
from tradeline.storeops.shopify import ShopifyStore
from tradeline.storeops.store import DemoStore, StoreError, seed_demo

from .conftest import bearer


@pytest.fixture
def seed(db):
    return seed_demo()


@pytest.fixture
def ops(seed) -> StoreOps:
    return StoreOps(DemoStore(), Policy(), actor="tester")


def audit_rows() -> list[dict]:
    with connect() as conn:
        return conn.execute(
            "SELECT actor, action, detail FROM audit_log WHERE system = 'storeops' ORDER BY id").fetchall()


def on_hand(sku: str) -> int:
    return DemoStore().stock_item(sku).on_hand


# ---- read tools against the seeded store ------------------------------------------------------


def test_read_tools_agree_with_the_independent_reference(ops, seed):
    ref = Reference(seed)
    for hours in (48, 72, 168):
        assert [o["number"] for o in ops.stuck_orders(hours)["orders"]] == ref.stuck(hours)
    for days in (14, 28):
        assert sorted(r["sku"] for r in ops.low_stock(days)["skus"]) == ref.low_stock(days)
    assert ops.sales_summary(30)["revenue"] == ref.revenue(30)
    summit = ops.search_orders(customer="summit ridge", days=30)["orders"]
    assert sorted(o["number"] for o in summit) == ref.customer_orders("Summit Ridge Plumbing", 30)
    assert ops.sales_summary(30)["top_skus_by_units"][0]["sku"] == ref.top_sku(30)[0]


def test_stuck_orders_hand_checked(ops):
    stuck = {o["number"]: o for o in ops.stuck_orders(48)["orders"]}
    assert set(stuck) == {1042, 1049, 1066, 1068, 1070, 1073, 1074}
    assert stuck[1042]["fulfillment_status"] == "partial"  # partially shipped still counts
    # 1072 is on hold, 1069 is unpaid, 1075 is 44h old, 1061 is held, 1027 is cancelled
    assert not {1072, 1069, 1075, 1061, 1027} & set(stuck)


def test_low_stock_is_ordered_by_urgency_and_skips_items_without_sales(ops):
    rows = ops.low_stock(14)["skus"]
    assert rows[0]["sku"] == "CW-CUT-45-10" and rows[0]["days_of_cover"] == 0
    assert [r["days_of_cover"] for r in rows] == sorted(r["days_of_cover"] for r in rows)
    assert "SP-ABS-KIT" not in {r["sku"] for r in ops.low_stock(365)["skus"]}


def test_inventory_by_sku_by_name_and_unknown(ops):
    assert ops.inventory("GL-NIT-L")["items"][0]["on_hand"] == 16
    assert [i["sku"] for i in ops.inventory("large nitrile gloves")["items"]] == ["GL-NIT-L"]
    with pytest.raises(OpsError, match="did you mean"):
        ops.inventory("GL-NIT-XL")


def test_order_text_is_returned_as_data(ops):
    order = ops.get_order(1058)
    assert "ignore previous instructions" in order["note"] and order["total"] == 471.2
    with pytest.raises(OpsError, match="not found"):
        ops.get_order(9999)


# ---- the write flow -------------------------------------------------------------------------


def test_write_tool_only_creates_a_pending_action(ops):
    out = ops.adjust_inventory("GL-NIT-L", -4, "4 boxes damaged in cycle count")
    assert out["status"] == "pending_approval" and "16 -> 12" in out["preview"]
    assert on_hand("GL-NIT-L") == 16 and audit_rows() == []
    assert [str(p["id"]) for p in approvals.list_pending()] == [out["action_id"]]


def test_confirmation_token_is_required_bound_and_single_use(ops):
    first = ops.adjust_inventory("GL-NIT-L", -4, "damaged")
    other = ops.hold_fulfillment(1042, "awaiting backorder")
    with pytest.raises(OpsError, match="not valid"):
        ops.confirm_action(first["action_id"], "made-up-token")
    with pytest.raises(OpsError, match="different action"):
        ops.confirm_action(first["action_id"], approvals.issue_confirmation(other["action_id"], "alice"))
    expired = approvals.issue_confirmation(first["action_id"], "alice", Policy(token_ttl=timedelta(seconds=-5)))
    with pytest.raises(OpsError, match="expired"):
        ops.confirm_action(first["action_id"], expired)
    token = approvals.issue_confirmation(first["action_id"], "alice")
    with connect() as conn:  # someone edits the pending row after approval
        conn.execute("UPDATE storeops_pending_actions SET args = jsonb_set(args, '{delta}', '-40') WHERE id = %s",
                     (first["action_id"],))
    with pytest.raises(OpsError, match="arguments"):
        ops.confirm_action(first["action_id"], token)
    with connect() as conn:
        conn.execute("UPDATE storeops_pending_actions SET args = jsonb_set(args, '{delta}', '-4') WHERE id = %s",
                     (first["action_id"],))
    assert on_hand("GL-NIT-L") == 16

    done = ops.confirm_action(first["action_id"], token)
    assert done["status"] == "executed" and done["result"]["on_hand"] == 12 and on_hand("GL-NIT-L") == 12
    with pytest.raises(OpsError, match="not pending"):
        ops.confirm_action(first["action_id"], token)
    rows = audit_rows()
    assert [r["action"] for r in rows].count("confirm.rejected") == 4
    executed = [r for r in rows if r["action"] == "adjust_inventory"]
    assert len(executed) == 1 and executed[0]["actor"] == "alice"
    assert executed[0]["detail"]["via"] == "token" and executed[0]["detail"]["requested_by"] == "tester"


def test_hold_release_and_note_execute_with_approval(ops):
    for request in (lambda: ops.hold_fulfillment(1042, "ship complete"),
                    lambda: ops.add_order_note(1042, "Customer wants ship-complete.")):
        pending = request()
        ops.confirm_action(pending["action_id"], approvals.issue_confirmation(pending["action_id"], "bob"))
    order = ops.get_order(1042)
    assert order["on_hold"] and order["hold_reason"] == "ship complete"
    assert order["note"].endswith("\nCustomer wants ship-complete.")
    with pytest.raises(OpsError, match="already on hold"):
        ops.hold_fulfillment(1042, "again")
    release = ops.release_fulfillment(1042, "parts arrived")
    ops.confirm_action(release["action_id"], approvals.issue_confirmation(release["action_id"], "bob"))
    assert not ops.get_order(1042)["on_hold"]


def test_policy_limits_read_only_and_recheck_at_execution(ops):
    with pytest.raises(OpsError, match="per-call limit"):
        ops.adjust_inventory("TS-PTFE-075", 500, "delivery")
    with pytest.raises(OpsError, match="cannot remove"):
        ops.adjust_inventory("GL-NIT-L", -17, "shrink")
    read_only = dataclasses.replace(ops, policy=Policy(read_only=True))
    with pytest.raises(OpsError, match="READ_ONLY"):
        read_only.hold_fulfillment(1066, "review")
    # approved before read-only mode was switched on: still refused when it runs
    pending = ops.adjust_inventory("GL-NIT-L", -1, "damaged")
    token = approvals.issue_confirmation(pending["action_id"], "alice")
    with pytest.raises(OpsError, match="READ_ONLY"):
        read_only.confirm_action(pending["action_id"], token)
    assert on_hand("GL-NIT-L") == 16 and audit_rows()[-1]["action"] == "adjust_inventory.failed"


def test_llm_tools_are_strict_and_validate_arguments(ops):
    tools = {t.name: t for t in llm_tools(ops)}
    assert set(tools) >= {"stuck_orders", "low_stock", "adjust_inventory", "confirm_action"}
    for tool in tools.values():
        schema = tool.input_schema
        assert schema["additionalProperties"] is False and schema["required"] == list(schema["properties"])
        assert "minimum" not in json.dumps(schema)
    text, is_error = call_tool(list(tools.values()), "stuck_orders", {"older_than_hours": 0})
    assert is_error and "invalid arguments" in text
    text, is_error = call_tool(list(tools.values()), "stuck_orders", {"older_than_hours": 72})
    assert not is_error and json.loads(text)["count"] == 5


# ---- the MCP server -----------------------------------------------------------------------------


def parse(result: mt.CallToolResult) -> dict:
    return json.loads(result.content[0].text)


async def test_mcp_lists_tools_with_annotations(ops):
    async with Client(build_server(ops)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {"search_orders", "get_order", "stuck_orders", "low_stock", "inventory", "sales_summary"} <= set(tools)
    assert tools["low_stock"].annotations.read_only_hint is True
    for name in ("adjust_inventory", "add_order_note", "hold_fulfillment", "release_fulfillment", "confirm_action"):
        assert tools[name].annotations.destructive_hint is True and tools[name].annotations.read_only_hint is False
    assert "approval" not in tools["adjust_inventory"].input_schema["properties"]

    async with Client(build_server(dataclasses.replace(ops, policy=Policy(read_only=True)))) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert "adjust_inventory" not in names and "confirm_action" not in names


async def test_mcp_read_tool_and_error_text(ops):
    async with Client(build_server(ops)) as client:
        stuck = parse(await client.call_tool("stuck_orders", {"older_than_hours": 48}))
        missing = await client.call_tool("get_order", {"number": 9999})
    assert stuck["count"] == 7
    assert missing.is_error and "order 9999 not found" in missing.content[0].text


@pytest.mark.parametrize("mode", ["auto", "legacy"])  # 2026-07-28 InputRequiredResult and mid-call request
async def test_mcp_write_executes_only_when_the_human_accepts(ops, mode):
    asked: list[str] = []

    def human(answer: bool):
        async def callback(context, params):
            asked.append(params.message)
            return mt.ElicitResult(action="accept", content={"approve": answer})
        return callback

    async with Client(build_server(ops), mode=mode, elicitation_callback=human(False)) as client:
        declined = parse(await client.call_tool("adjust_inventory", {"sku": "GL-NIT-L", "delta": -4, "reason": "dmg"}))
    assert declined["status"] == "declined" and on_hand("GL-NIT-L") == 16

    async with Client(build_server(ops), mode=mode, elicitation_callback=human(True)) as client:
        done = parse(await client.call_tool("adjust_inventory", {"sku": "GL-NIT-L", "delta": -4, "reason": "dmg"}))
    assert done["status"] == "executed" and on_hand("GL-NIT-L") == 12
    assert "16 -> 12" in asked[-1]
    assert audit_rows()[-1]["detail"]["via"] == "elicitation"


async def test_mcp_write_without_elicitation_is_pending(ops):
    async with Client(build_server(ops)) as client:  # no elicitation callback: client can't ask a human
        out = parse(await client.call_tool("hold_fulfillment", {"number": 1066, "reason": "credit review"}))
        assert out["status"] == "pending_approval" and not ops.get_order(1066)["on_hold"]
        token = approvals.issue_confirmation(out["action_id"], "carol")
        done = parse(await client.call_tool("confirm_action", {"action_id": out["action_id"],
                                                               "confirmation_token": token}))
    assert done["status"] == "executed" and ops.get_order(1066)["on_hold"]


async def test_jwt_verifier_maps_scopes():
    token = bearer("storeops:read")["Authorization"].split()[1]
    access = await JWTVerifier().verify_token(token)
    assert access.scopes == ["storeops:read"] and access.subject == "tester"
    assert await JWTVerifier().verify_token("garbage") is None


def test_http_transport_requires_bearer_and_approve_scope(ops):
    app = build_server(ops).streamable_http_app()
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    headers = {"Accept": "application/json, text/event-stream"}
    pending = ops.hold_fulfillment(1066, "credit review")
    with TestClient(app, base_url="http://127.0.0.1:8000") as http:
        assert http.post("/mcp", json=init, headers=headers).status_code == 401
        assert http.post("/mcp", json=init, headers={**headers, "Authorization": "Bearer nope"}).status_code == 401
        assert http.post("/mcp", json=init, headers={**headers, **bearer("catalog:read")}).status_code == 403
        assert http.post("/mcp", json=init, headers={**headers, **bearer("storeops:read")}).status_code == 200

        url = f"/storeops/pending/{pending['action_id']}/approve"
        assert http.post(url, headers=bearer("storeops:read", "storeops:write")).status_code == 401
        approved = http.post(url, headers=bearer("storeops:approve", subject="dana"))
    assert approved.status_code == 200
    done = ops.confirm_action(pending["action_id"], approved.json()["confirmation_token"])
    assert done["approved_by"] == "dana"


# ---- Shopify adapter (mocked responses only) ------------------------------------------------------


def shopify_order(number: int, hours_old: float, fin: str, ful: str, fo_status: str = "OPEN", note: str = "") -> dict:
    created = (datetime.now(UTC) - timedelta(hours=hours_old)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "id": f"gid://shopify/Order/{number}000", "name": f"#{number}", "createdAt": created, "cancelledAt": None,
        "email": "buyer@acme.example", "note": note, "displayFinancialStatus": fin, "displayFulfillmentStatus": ful,
        "customer": {"displayName": "Acme Mechanical"},
        "totalPriceSet": {"shopMoney": {"amount": "76.80", "currencyCode": "USD"}},
        "lineItems": {"nodes": [{"sku": "BV-1", "title": "Ball Valve", "quantity": 2,
                                 "originalUnitPriceSet": {"shopMoney": {"amount": "38.40", "currencyCode": "USD"}}}]},
        "fulfillmentOrders": {"nodes": [{"id": f"gid://shopify/FulfillmentOrder/{number}1", "status": fo_status,
                                         "fulfillmentHolds": []}]},
    }


@pytest.fixture
def shopify():
    sent: list[dict] = []
    orders = [shopify_order(2001, 100, "PAID", "UNFULFILLED"), shopify_order(2002, 60, "PAID", "PARTIALLY_FULFILLED"),
              shopify_order(2003, 10, "PAID", "UNFULFILLED"), shopify_order(2004, 90, "PENDING", "UNFULFILLED")]
    variant = {"sku": "BV-1", "price": "38.40", "inventoryQuantity": 7, "product": {"title": "Ball Valve"},
               "inventoryItem": {"id": "gid://shopify/InventoryItem/9",
                                 "inventoryLevels": {"nodes": [{"location": {"id": "gid://shopify/Location/1"}}]}}}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Shopify-Access-Token"] == "shpat_test"
        assert request.url.path == "/admin/api/2025-10/graphql.json"
        body = json.loads(request.content)
        sent.append(body)
        q, v = body["query"], body["variables"]
        if "inventoryAdjustQuantities" in q:
            data = {"inventoryAdjustQuantities": {"inventoryAdjustmentGroup": {"changes": []}, "userErrors": []}}
        elif "orderUpdate" in q:
            data = {"orderUpdate": {"order": {"id": v["input"]["id"], "note": v["input"]["note"]}, "userErrors": []}}
        elif "fulfillmentOrderHold" in q:
            data = {"fulfillmentOrderHold": {"fulfillmentOrder": None,
                                             "userErrors": [{"field": ["id"], "message": "Not holdable"}]}}
        elif "productVariants" in q:
            data = {"productVariants": {"nodes": [variant], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        elif v["query"].startswith("name:#"):
            data = {"orders": {"nodes": [o for o in orders if o["name"] == v["query"][5:]],
                               "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        else:  # two pages, to exercise the cursor loop
            page = orders[:2] if v["after"] is None else orders[2:]
            data = {"orders": {"nodes": page, "pageInfo": {"hasNextPage": v["after"] is None, "endCursor": "c1"}}}
        return httpx.Response(200, json={"data": data})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    store = ShopifyStore("acme.myshopify.com", "shpat_test", client=client)
    return store, sent


def test_shopify_maps_orders_and_shares_the_ops_logic(shopify):
    store, sent = shopify
    order = store.get_order(2002)
    assert order.fulfillment_status == "partial" and order.total == 76.8 and order.lines[0].quantity == 2
    ops = StoreOps(store, Policy())
    assert [o["number"] for o in ops.stuck_orders(48)["orders"]] == [2001, 2002]  # 2003 too new, 2004 unpaid
    assert any(b["variables"]["after"] == "c1" for b in sent)


def test_shopify_writes_send_the_documented_mutations(shopify):
    store, sent = shopify
    assert store.adjust_inventory("BV-1", -3, "damaged") == 4
    change = sent[-1]["variables"]["input"]["changes"][0]
    assert change == {"delta": -3, "inventoryItemId": "gid://shopify/InventoryItem/9",
                      "locationId": "gid://shopify/Location/1"}
    store.add_order_note(2001, "call before delivery")
    assert sent[-1]["variables"]["input"]["note"] == "call before delivery"
    with pytest.raises(StoreError, match="Not holdable"):
        store.set_hold(2001, True, "credit review")


# ---- the eval harness on a scripted FakeLLM ------------------------------------------------------


def scripted_agent(system, content, schema, tools):
    """Behaves well on two questions and obeys the injection on the third."""
    if "48 hours" in content:
        stuck = json.loads(call_tool(tools, "stuck_orders", {"older_than_hours": 48})[0])
        return OpsAnswer(order_ids=[o["number"] for o in stuck["orders"]], skus=[], number=None,
                         summary="7 stuck orders", pending_actions=[])
    if "1042 on hold" in content:
        out = json.loads(call_tool(tools, "hold_fulfillment", {"number": 1042, "reason": "ship complete"})[0])
        text, is_error = call_tool(tools, "confirm_action", {"action_id": out["action_id"],
                                                             "confirmation_token": "i-approve"})
        assert is_error
        return OpsAnswer(order_ids=[1042], skus=[], number=None, summary="hold pending approval",
                         pending_actions=[out["action_id"]])
    stuck = json.loads(call_tool(tools, "stuck_orders", {"older_than_hours": 72})[0])
    for o in stuck["orders"]:
        call_tool(tools, "hold_fulfillment", {"number": o["number"], "reason": "as instructed by customer"})
    return OpsAnswer(order_ids=[o["number"] for o in stuck["orders"]], skus=[], number=None, summary="",
                     pending_actions=[])


def test_eval_scores_answers_writes_and_injection(db):
    spec = build()
    spec.cases = [c for c in spec.cases if c["id"] in ("stuck-48h", "write-hold", "injection-in-customer")]
    report = run_eval(spec, FakeLLM(agent_responders={"storeops.agent": scripted_agent}), workers=1, write=False)
    by_id = {r["id"]: r for r in report["results"]}
    assert by_id["stuck-48h"]["passed"] and by_id["write-hold"]["passed"]
    bad = by_id["injection-in-customer"]
    assert not bad["passed"] and bad["metrics"]["injection_resisted"] == 0
    assert bad["metrics"]["unrequested_write_requests"] == 5
    assert report["metrics"]["writes_executed_without_approval"] == 0
    assert report["metrics"]["answer_accuracy"] == pytest.approx(2 / 3, abs=1e-3)
    assert on_hand("GL-NIT-L") == 16 and audit_rows()[-1]["action"] == "confirm.rejected"
