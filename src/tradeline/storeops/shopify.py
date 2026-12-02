"""``ShopifyStore``: the ``Store`` protocol over the Shopify Admin GraphQL API.

Honest status: this adapter is written against the documented Admin GraphQL shapes
(``orders``, ``productVariants``, ``inventoryAdjustQuantities``, ``orderUpdate``,
``fulfillmentOrderHold``/``fulfillmentOrderReleaseHold``) and is tested only with
``httpx.MockTransport`` and hand-recorded response shapes, never against a live shop.
Expect to adjust field names for your API version (``SHOPIFY_API_VERSION``) and to add
rate-limit backoff (Shopify's query cost throttling) before relying on it in production.

The access token needs ``read_orders``, ``write_orders``, ``read_products``,
``read_inventory``, ``write_inventory`` and ``write_merchant_managed_fulfillment_orders``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import httpx

from tradeline.storeops.models import Order, OrderLine, StockItem
from tradeline.storeops.store import StoreError

DEFAULT_API_VERSION = "2025-10"
PAGE = 100

_ORDER_FIELDS = """
  id name createdAt cancelledAt email note displayFinancialStatus displayFulfillmentStatus
  customer { displayName }
  totalPriceSet { shopMoney { amount } }
  lineItems(first: 100) { nodes { sku title quantity originalUnitPriceSet { shopMoney { amount } } } }
  fulfillmentOrders(first: 10) { nodes { id status fulfillmentHolds { reason reasonNotes } } }
"""
ORDERS_QUERY = f"""query Orders($first: Int!, $after: String, $query: String) {{
  orders(first: $first, after: $after, query: $query, sortKey: CREATED_AT) {{
    nodes {{ {_ORDER_FIELDS} }}
    pageInfo {{ hasNextPage endCursor }}
  }}
}}"""
VARIANTS_QUERY = """query Variants($first: Int!, $after: String, $query: String) {
  productVariants(first: $first, after: $after, query: $query) {
    nodes {
      sku price inventoryQuantity product { title }
      inventoryItem { id inventoryLevels(first: 1) { nodes { location { id } } } }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
ADJUST_MUTATION = """mutation Adjust($input: InventoryAdjustQuantitiesInput!) {
  inventoryAdjustQuantities(input: $input) {
    inventoryAdjustmentGroup { changes { name delta } }
    userErrors { field message }
  }
}"""
NOTE_MUTATION = """mutation Note($input: OrderInput!) {
  orderUpdate(input: $input) { order { id note } userErrors { field message } }
}"""
HOLD_MUTATION = """mutation Hold($id: ID!, $hold: FulfillmentOrderHoldInput!) {
  fulfillmentOrderHold(id: $id, fulfillmentHold: $hold) { fulfillmentOrder { id status } userErrors { field message } }
}"""
RELEASE_MUTATION = """mutation Release($id: ID!) {
  fulfillmentOrderReleaseHold(id: $id) { fulfillmentOrder { id status } userErrors { field message } }
}"""

_FINANCIAL = {"PAID": "paid", "PENDING": "pending", "AUTHORIZED": "pending", "REFUNDED": "refunded",
              "PARTIALLY_REFUNDED": "partially_refunded", "PARTIALLY_PAID": "pending"}
_FULFILLMENT = {"FULFILLED": "fulfilled", "PARTIALLY_FULFILLED": "partial", "UNFULFILLED": "unfulfilled",
                "ON_HOLD": "unfulfilled", "IN_PROGRESS": "unfulfilled", "SCHEDULED": "unfulfilled"}


class ShopifyStore:
    name = "shopify"

    def __init__(self, shop: str, access_token: str, api_version: str = DEFAULT_API_VERSION,
                 client: httpx.Client | None = None) -> None:
        self.url = f"https://{shop}/admin/api/{api_version}/graphql.json"
        self.client = client or httpx.Client(timeout=30)
        self.headers = {"X-Shopify-Access-Token": access_token, "Content-Type": "application/json"}

    @classmethod
    def from_env(cls) -> ShopifyStore:
        shop, token = os.environ.get("SHOPIFY_SHOP"), os.environ.get("SHOPIFY_ACCESS_TOKEN")
        if not shop or not token:
            raise RuntimeError("STOREOPS_BACKEND=shopify needs SHOPIFY_SHOP and SHOPIFY_ACCESS_TOKEN")
        return cls(shop, token, os.environ.get("SHOPIFY_API_VERSION", DEFAULT_API_VERSION))

    def _gql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        resp = self.client.post(self.url, json={"query": query, "variables": variables}, headers=self.headers)
        if resp.status_code != 200:
            raise StoreError(f"Shopify returned HTTP {resp.status_code}")
        body = resp.json()
        if body.get("errors"):
            raise StoreError("Shopify GraphQL error: " + "; ".join(e.get("message", "?") for e in body["errors"]))
        return body["data"]

    def _mutate(self, query: str, variables: dict[str, Any], root: str) -> dict[str, Any]:
        result = self._gql(query, variables)[root]
        if result.get("userErrors"):
            raise StoreError("Shopify refused: " + "; ".join(e["message"] for e in result["userErrors"]))
        return result

    def _pages(self, query: str, root: str, search: str | None) -> list[dict[str, Any]]:
        nodes, after = [], None
        while True:
            conn = self._gql(query, {"first": PAGE, "after": after, "query": search})[root]
            nodes += conn["nodes"]
            if not conn["pageInfo"]["hasNextPage"]:
                return nodes
            after = conn["pageInfo"]["endCursor"]

    # ---- reads ----------------------------------------------------------------------

    def now(self) -> datetime:
        return datetime.now(UTC)

    def orders_since(self, since: datetime) -> list[Order]:
        search = f"created_at:>='{since.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}'"
        return [_order(n) for n in self._pages(ORDERS_QUERY, "orders", search)]

    def get_order(self, number: int) -> Order | None:
        node = self._order_node(number)
        return _order(node) if node else None

    def _order_node(self, number: int) -> dict[str, Any] | None:
        nodes = self._gql(ORDERS_QUERY, {"first": 1, "after": None, "query": f"name:#{number}"})["orders"]["nodes"]
        return nodes[0] if nodes else None

    def stock(self) -> list[StockItem]:
        return [_stock(n) for n in self._pages(VARIANTS_QUERY, "productVariants", None) if n.get("sku")]

    def stock_item(self, sku: str) -> StockItem | None:
        node = self._variant(sku)
        return _stock(node) if node else None

    def _variant(self, sku: str) -> dict[str, Any] | None:
        nodes = self._gql(VARIANTS_QUERY, {"first": 5, "after": None, "query": f"sku:{sku}"})["productVariants"]
        return next((n for n in nodes["nodes"] if n.get("sku") == sku), None)  # search is fuzzy; match exactly

    # ---- writes ---------------------------------------------------------------------

    def adjust_inventory(self, sku: str, delta: int, reason: str) -> int:  # noqa: ARG002 - reason is audited by ops
        variant = self._variant(sku)
        if variant is None:
            raise StoreError(f"unknown SKU {sku}")
        levels = variant["inventoryItem"]["inventoryLevels"]["nodes"]
        if not levels:
            raise StoreError(f"{sku} is not stocked at any location")
        self._mutate(ADJUST_MUTATION, {"input": {
            "reason": "correction", "name": "available",
            "changes": [{"delta": delta, "inventoryItemId": variant["inventoryItem"]["id"],
                         "locationId": levels[0]["location"]["id"]}],
        }}, "inventoryAdjustQuantities")
        return int(variant["inventoryQuantity"]) + delta

    def add_order_note(self, number: int, note: str) -> None:
        node = self._order_node(number)
        if node is None:
            raise StoreError(f"order {number} not found")
        merged = f"{node['note']}\n{note}" if node.get("note") else note
        self._mutate(NOTE_MUTATION, {"input": {"id": node["id"], "note": merged}}, "orderUpdate")

    def set_hold(self, number: int, hold: bool, reason: str) -> None:
        node = self._order_node(number)
        if node is None:
            raise StoreError(f"order {number} not found")
        wanted = "OPEN" if hold else "ON_HOLD"
        targets = [fo["id"] for fo in node["fulfillmentOrders"]["nodes"] if fo["status"] == wanted]
        if not targets:
            raise StoreError(f"order {number} has no {wanted.lower()} fulfillment orders")
        for fo_id in targets:
            if hold:
                self._mutate(HOLD_MUTATION, {"id": fo_id, "hold": {"reason": "OTHER", "reasonNotes": reason}},
                             "fulfillmentOrderHold")
            else:
                self._mutate(RELEASE_MUTATION, {"id": fo_id}, "fulfillmentOrderReleaseHold")


def _money(node: dict[str, Any]) -> float:
    return float(node["shopMoney"]["amount"])


def _order(n: dict[str, Any]) -> Order:
    holds = [fo for fo in n["fulfillmentOrders"]["nodes"] if fo["status"] == "ON_HOLD"]
    notes = [h.get("reasonNotes") or h["reason"] for fo in holds for h in fo.get("fulfillmentHolds", [])]
    return Order(
        number=int(n["name"].lstrip("#")),
        customer=(n.get("customer") or {}).get("displayName") or "",
        email=n.get("email") or "",
        created_at=datetime.fromisoformat(n["createdAt"]),
        financial_status=_FINANCIAL.get(n["displayFinancialStatus"], n["displayFinancialStatus"].lower()),
        fulfillment_status=_FULFILLMENT.get(n["displayFulfillmentStatus"], n["displayFulfillmentStatus"].lower()),
        on_hold=bool(holds) or n["displayFulfillmentStatus"] == "ON_HOLD",
        hold_reason="; ".join(notes) or None,
        cancelled=n.get("cancelledAt") is not None,
        total=_money(n["totalPriceSet"]),
        note=n.get("note") or "",
        lines=[OrderLine(sku=li.get("sku") or "", title=li["title"], quantity=li["quantity"],
                         unit_price=_money(li["originalUnitPriceSet"])) for li in n["lineItems"]["nodes"]],
    )


def _stock(n: dict[str, Any]) -> StockItem:
    return StockItem(sku=n["sku"], title=n["product"]["title"], price=float(n["price"]),
                     on_hand=int(n["inventoryQuantity"] or 0))
