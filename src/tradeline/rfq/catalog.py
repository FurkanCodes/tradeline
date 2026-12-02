"""The sellable catalog: products, customers, and an in-memory search index.

Matching runs against an index built from ``rfq_products`` rather than SQL
fuzzy search: the test database has no pg_trgm, and a distributor's quoting
catalog (thousands of SKUs) fits comfortably in memory. The same index is
built from ``evals/rfq/catalog.json`` for evals, which therefore need no
database.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb
from rapidfuzz import fuzz, utils

from tradeline.core.db import connect
from tradeline.rfq.models import Customer

CATALOG_JSON = Path(__file__).resolve().parents[3] / "evals" / "rfq" / "catalog.json"


@dataclass(frozen=True)
class PriceBreak:
    min_qty: int  # selling units
    unit_price: Decimal


@dataclass(frozen=True)
class Product:
    sku: str
    mpn: str
    manufacturer: str
    aliases: tuple[str, ...]
    description: str
    uom: str
    pack_qty: int
    list_price: Decimal
    price_breaks: tuple[PriceBreak, ...]
    stock: int
    lead_time_days: int
    name: str = ""
    attributes: dict[str, str] = field(default_factory=dict, hash=False, compare=False)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Product:
        return cls(
            sku=d["sku"], mpn=d.get("mpn") or "", manufacturer=d.get("manufacturer") or "",
            aliases=tuple(d.get("aliases") or ()),
            description=d.get("description") or d.get("name") or "", uom=d.get("uom") or "ea",
            pack_qty=int(d.get("pack_qty") or 1),
            list_price=Decimal(str(d["list_price"])),
            price_breaks=tuple(sorted((PriceBreak(int(b["min_qty"]), Decimal(str(b["unit_price"])))
                                       for b in d.get("price_breaks") or ()), key=lambda b: b.min_qty)),
            stock=int(d.get("stock") or 0), lead_time_days=int(d.get("lead_time_days") or 0),
            name=d.get("name") or "", attributes={str(k): str(v) for k, v in (d.get("attributes") or {}).items()},
        )

    def card(self) -> dict[str, Any]:
        """What the matching agent may see: identity and specs, deliberately no prices."""
        sold_as = "each" if self.pack_qty == 1 else f"{self.uom} of {self.pack_qty}"
        card: dict[str, Any] = {"sku": self.sku}
        if self.name:
            card["name"] = self.name
        card |= {"manufacturer": self.manufacturer, "mpn": self.mpn, "cross_references": list(self.aliases),
                 "description": self.description, "sold_as": sold_as}
        if self.attributes:
            card["attributes"] = dict(self.attributes)
        return card


def norm_pn(text: str) -> str:
    """Part-number key: '6205-2RS', '6205 2rs' and '62052RS' are the same part."""
    return re.sub(r"[^A-Z0-9]", "", text.upper())


_STOP = {"x", "the", "of", "to", "and", "for", "with", "a", "an", "ea", "qty", "pcs", "pc", "need", "please"}


def _tokens(text: str) -> list[str]:
    text = re.sub(r"(?<=\d)\s*x\s*(?=\d)", " x ", text.lower())  # "M10x40" -> "m10 x 40"
    return [t for t in utils.default_process(text).split() if t not in _STOP]


def _coverage(query: list[str], doc: set[str]) -> float:
    """Share of the query's tokens the product mentions (0-100), tolerating typos in longer words.

    Coverage rather than whole-string similarity: a buyer's short query should
    score by how much of it a product satisfies, not by how long the
    product's description happens to be.
    """
    if not query:
        return 0.0
    hit = 0.0
    for t in query:
        if t in doc:
            hit += 1
        elif len(t) > 2:  # "bearring", "stainles"; short tokens like sizes must match exactly
            best = max((fuzz.ratio(t, d) for d in doc), default=0.0)
            hit += best / 100 if best >= 80 else 0
    return 100 * hit / len(query)


class CatalogIndex:
    def __init__(self, products: list[Product]) -> None:
        self.products = {p.sku: p for p in products}
        self._by_upper = {p.sku.upper(): p for p in products}
        self._keys: dict[str, set[str]] = {}
        self._docs: list[tuple[Product, set[str], set[str]]] = []
        for p in products:
            keys = {k for k in (norm_pn(x) for x in (p.sku, p.mpn, *p.aliases)) if k}
            for k in keys:
                self._keys.setdefault(k, set()).add(p.sku)
            doc = " ".join((p.sku, p.name, p.manufacturer, p.mpn, *p.aliases, p.description,
                            *p.attributes.values()))
            self._docs.append((p, set(_tokens(doc)), keys))

    def __len__(self) -> int:
        return len(self.products)

    def get(self, sku: str | None) -> Product | None:
        if not sku:
            return None
        return self.products.get(sku) or self._by_upper.get(sku.strip().upper())

    def exact(self, part_number: str | None) -> list[Product]:
        """Products whose SKU, MPN or a cross-reference normalizes to ``part_number``."""
        key = norm_pn(part_number or "")
        return [self.products[s] for s in sorted(self._keys.get(key, ()))] if key else []

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Search SKU, MPN, cross-references and description; best first, with a 0-100 score."""
        q = _tokens(query)
        qkey = norm_pn(query)
        looks_like_pn = len(query.split()) <= 2 and len(qkey) >= 4
        scored = []
        for p, doc, keys in self._docs:
            score = _coverage(q, doc)
            if looks_like_pn and any(qkey == k or (len(k) >= 4 and (qkey in k or k in qkey)) for k in keys):
                score = max(score, 100.0 if qkey in keys else 90.0)
            scored.append((score, p))
        scored.sort(key=lambda t: (-t[0], t[1].sku))
        return [{**p.card(), "score": round(s, 1)} for s, p in scored[:limit] if s > 0]


def read_catalog_file(path: Path = CATALOG_JSON) -> dict[str, Any]:
    return json.loads(path.read_text("utf-8"))


def index_from_file(path: Path = CATALOG_JSON) -> CatalogIndex:
    return CatalogIndex([Product.from_dict(d) for d in read_catalog_file(path)["products"]])


def customers_from_file(path: Path = CATALOG_JSON) -> dict[str, Customer]:
    return {c["domain"]: Customer.model_validate(c) for c in read_catalog_file(path)["customers"]}


def customer_for(sender: str, customers: dict[str, Customer]) -> Customer:
    """Known account by the buyer's address, else by email domain; anyone else is quoted at list price."""
    address = sender.strip().lower()
    domain = address.rsplit("@", 1)[-1]
    return (customers.get(address) or customers.get(domain)
            or Customer(domain=domain, name=domain, tier="unknown", discount_pct=Decimal("0")))


def seed_catalog(path: Path = CATALOG_JSON) -> int:
    """Upsert products and customers from a catalog JSON file; returns the product count."""
    data = read_catalog_file(path)
    with connect() as conn:
        for d in data["products"]:
            p = Product.from_dict(d)
            conn.execute(
                """INSERT INTO rfq_products (sku, mpn, manufacturer, aliases, description, uom, pack_qty,
                                             list_price, price_breaks, stock, lead_time_days)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (sku) DO UPDATE SET mpn = EXCLUDED.mpn, manufacturer = EXCLUDED.manufacturer,
                       aliases = EXCLUDED.aliases, description = EXCLUDED.description, uom = EXCLUDED.uom,
                       pack_qty = EXCLUDED.pack_qty, list_price = EXCLUDED.list_price,
                       price_breaks = EXCLUDED.price_breaks, stock = EXCLUDED.stock,
                       lead_time_days = EXCLUDED.lead_time_days""",
                (p.sku, p.mpn, p.manufacturer, list(p.aliases), p.description, p.uom, p.pack_qty, p.list_price,
                 Jsonb([{"min_qty": b.min_qty, "unit_price": str(b.unit_price)} for b in p.price_breaks]),
                 p.stock, p.lead_time_days),
            )
        for c in data.get("customers", []):
            conn.execute(
                """INSERT INTO rfq_customers (domain, name, tier, discount_pct) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (domain) DO UPDATE SET name = EXCLUDED.name, tier = EXCLUDED.tier,
                       discount_pct = EXCLUDED.discount_pct""",
                (c["domain"].lower(), c["name"], c["tier"], Decimal(str(c["discount_pct"]))),
            )
    return len(data["products"])


def load_index() -> CatalogIndex:
    """Build the index from the database (cheap at catalog scale; rebuilt per RFQ so prices are current)."""
    with connect() as conn:
        rows = conn.execute("SELECT * FROM rfq_products").fetchall()
    return CatalogIndex([Product.from_dict(r) for r in rows])


def find_customer(sender: str) -> Customer:
    """The account for a sender, with its contract prices: an exact address beats its domain."""
    address = sender.strip().lower()
    domain = address.rsplit("@", 1)[-1]
    with connect() as conn:
        row = conn.execute(
            """SELECT domain, name, tier, discount_pct FROM rfq_customers WHERE domain IN (%s, %s)
               ORDER BY (domain = %s) DESC LIMIT 1""", (address, domain, address)).fetchone()
        if row is None:
            return customer_for(sender, {})
        prices = conn.execute("SELECT sku, unit_price FROM rfq_contract_prices WHERE customer = %s",
                              (row["domain"],)).fetchall()
    return Customer.model_validate({**row, "contract_prices": {p["sku"]: p["unit_price"] for p in prices}})
