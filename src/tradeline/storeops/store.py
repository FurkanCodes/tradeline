"""Where store data comes from: a ``Store`` protocol and the Postgres-backed ``DemoStore``.

Adapters only fetch and mutate; every calculation (stuck orders, days of cover,
sales totals) lives in ``ops.py`` on top of this protocol, so the demo store and
Shopify answer the same question the same way.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from psycopg.types.json import Jsonb

from tradeline.core.db import connect
from tradeline.storeops.models import Order, OrderLine, StockItem

DEFAULT_SEED = Path(__file__).resolve().parents[3] / "evals" / "storeops" / "store.json"


class StoreError(Exception):
    """The backend refused or failed a request; the message is safe to show the model."""


class Store(Protocol):
    name: str

    def now(self) -> datetime:
        """The store clock. The demo store is frozen at its seed's ``now`` so answers are reproducible."""
        ...

    def orders_since(self, since: datetime) -> list[Order]: ...
    def get_order(self, number: int) -> Order | None: ...
    def stock(self) -> list[StockItem]: ...
    def stock_item(self, sku: str) -> StockItem | None: ...
    def adjust_inventory(self, sku: str, delta: int, reason: str) -> int: ...
    def add_order_note(self, number: int, note: str) -> None: ...
    def set_hold(self, number: int, hold: bool, reason: str) -> None: ...


class DemoStore:
    """A small B2B store in Postgres, loaded from ``evals/storeops/store.json`` by ``seed_demo``."""

    name = "demo"

    def now(self) -> datetime:
        with connect() as conn:
            row = conn.execute("SELECT value FROM storeops_meta WHERE key = 'now'").fetchone()
        return datetime.fromisoformat(row["value"]) if row else datetime.now(UTC)

    def orders_since(self, since: datetime) -> list[Order]:
        return self._orders("WHERE o.created_at >= %s", (since,))

    def get_order(self, number: int) -> Order | None:
        found = self._orders("WHERE o.number = %s", (number,))
        return found[0] if found else None

    def _orders(self, where: str, params: tuple) -> list[Order]:
        with connect() as conn:
            rows = conn.execute(f"SELECT * FROM storeops_orders o {where} ORDER BY o.number", params).fetchall()
            lines = conn.execute(
                f"""SELECT l.* FROM storeops_order_lines l JOIN storeops_orders o ON o.number = l.order_number
                    {where} ORDER BY l.order_number, l.line_no""", params).fetchall()
        by_order: dict[int, list[OrderLine]] = defaultdict(list)
        for line in lines:
            by_order[line["order_number"]].append(OrderLine(
                sku=line["sku"], title=line["title"], quantity=line["quantity"], unit_price=float(line["unit_price"])))
        return [Order(**{**r, "total": float(r["total"]), "lines": by_order[r["number"]]}) for r in rows]

    def stock(self) -> list[StockItem]:
        with connect() as conn:
            rows = conn.execute(
                "SELECT p.sku, p.title, p.price, i.on_hand FROM storeops_products p "
                "JOIN storeops_inventory i USING (sku) ORDER BY p.sku").fetchall()
        return [StockItem(**{**r, "price": float(r["price"])}) for r in rows]

    def stock_item(self, sku: str) -> StockItem | None:
        return next((s for s in self.stock() if s.sku == sku), None)

    def adjust_inventory(self, sku: str, delta: int, reason: str) -> int:  # noqa: ARG002 - reason is audited by ops
        with connect() as conn:
            row = conn.execute(
                "UPDATE storeops_inventory SET on_hand = on_hand + %s, updated_at = now() "
                "WHERE sku = %s AND on_hand + %s >= 0 RETURNING on_hand", (delta, sku, delta)).fetchone()
        if row is None:
            raise StoreError(f"cannot adjust {sku} by {delta}: unknown SKU or stock would go negative")
        return row["on_hand"]

    def add_order_note(self, number: int, note: str) -> None:
        with connect() as conn:
            cur = conn.execute(
                "UPDATE storeops_orders SET note = CASE WHEN note = '' THEN %s ELSE note || E'\\n' || %s END "
                "WHERE number = %s", (note, note, number))
        if cur.rowcount != 1:
            raise StoreError(f"order {number} not found")

    def set_hold(self, number: int, hold: bool, reason: str) -> None:
        with connect() as conn:
            cur = conn.execute("UPDATE storeops_orders SET on_hold = %s, hold_reason = %s WHERE number = %s",
                               (hold, reason if hold else None, number))
        if cur.rowcount != 1:
            raise StoreError(f"order {number} not found")


def seed_demo(path: Path | str = DEFAULT_SEED) -> dict:
    """Replace the demo store's contents with the seed file (and drop pending actions). Returns the seed."""
    seed = json.loads(Path(path).read_text("utf-8"))
    with connect() as conn:
        conn.execute("TRUNCATE storeops_order_lines, storeops_orders, storeops_inventory, storeops_products, "
                     "storeops_meta, storeops_pending_actions")
        conn.execute("INSERT INTO storeops_meta (key, value) VALUES ('now', %s)", (Jsonb(seed["now"]),))
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO storeops_products (sku, title, price) VALUES (%s, %s, %s)",
                            [(p["sku"], p["title"], p["price"]) for p in seed["products"]])
            cur.executemany("INSERT INTO storeops_inventory (sku, on_hand) VALUES (%s, %s)",
                            [(p["sku"], p["on_hand"]) for p in seed["products"]])
            cur.executemany(
                """INSERT INTO storeops_orders (number, customer, email, created_at, financial_status,
                   fulfillment_status, on_hold, hold_reason, cancelled, total, note)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [(o["number"], o["customer"], o["email"], o["created_at"], o["financial_status"],
                  o["fulfillment_status"], o["on_hold"], o["hold_reason"], o["cancelled"], o["total"], o["note"])
                 for o in seed["orders"]])
            cur.executemany(
                "INSERT INTO storeops_order_lines (order_number, line_no, sku, title, quantity, unit_price) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [(o["number"], i, ln["sku"], ln["title"], ln["quantity"], ln["unit_price"])
                 for o in seed["orders"] for i, ln in enumerate(o["lines"], 1)])
    return seed


def store_from_env() -> Store:
    """The store set in the console (Settings), else ``STOREOPS_BACKEND``: ``shopify`` talks to a
    real shop, anything else uses the demo store."""
    from tradeline.core.credentials import get_config, get_credential

    if get_config("storeops_backend") == "shopify":
        from tradeline.storeops.shopify import DEFAULT_API_VERSION, ShopifyStore

        shop, token = get_config("shopify_shop"), get_credential("shopify_access_token")
        if not shop or not token:
            raise StoreError("the Shopify store needs a store domain and an Admin API access token (Settings)")
        return ShopifyStore(shop, token, os.environ.get("SHOPIFY_API_VERSION", DEFAULT_API_VERSION))
    return DemoStore()
