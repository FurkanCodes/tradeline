"""Load a company's own price list and customer accounts from CSV exports.

Any ERP, accounting package or spreadsheet can export CSV, so that is the import format. Column
names vary between systems ("Item No", "SKU", "Product Code"), so headers are normalized and
matched against a list of common names; columns we don't recognize are kept on the product as
attributes, which the matching agent sees. Bad rows are skipped with a reason instead of failing
the whole file, so a 5,000-row export with three broken lines still loads.

Imports upsert: the SKU (products) or email/domain (customers) is the key, so exporting again and
re-importing updates prices and stock in place.
"""

from __future__ import annotations

import csv
import io
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from psycopg.types.json import Jsonb

from tradeline.core.db import connect

# normalized header -> field. Headers are lowercased with runs of non-alphanumerics turned into "_".
PRODUCT_COLUMNS: dict[str, str] = {}
for _field, _names in {
    "sku": ["sku", "item", "item_no", "item_number", "item_code", "product_code", "product_id", "code", "article",
            "article_number", "part_no", "our_part_number"],
    "name": ["name", "product_name", "item_name", "title", "product"],
    "description": ["description", "desc", "long_description", "item_description", "product_description", "details"],
    "list_price": ["unit_price", "list_price", "price", "list", "sell_price", "selling_price", "unit_cost_price",
                   "price_each", "base_price", "msrp"],
    "uom": ["uom", "unit", "unit_of_measure", "sales_unit", "selling_unit"],
    "pack_qty": ["pack_qty", "pack_size", "pack", "qty_per_pack", "pieces_per_unit", "units_per_pack", "case_qty"],
    "stock": ["stock", "qty", "quantity", "on_hand", "qty_on_hand", "quantity_on_hand", "inventory", "available",
              "qty_available", "stock_qty"],
    "lead_time_days": ["lead_time_days", "lead_time", "lead_days", "leadtime"],
    "mpn": ["mpn", "manufacturer_part_number", "mfr_part_number", "mfr_part_no", "mfg_part_number", "part_number"],
    "manufacturer": ["manufacturer", "brand", "mfr", "mfg", "make", "vendor", "maker"],
    "aliases": ["aliases", "cross_references", "cross_reference", "alternate_part_numbers", "other_part_numbers",
                "xref"],
    "price_breaks": ["price_breaks", "quantity_breaks", "volume_pricing", "tier_pricing"],
}.items():
    for _n in _names:
        PRODUCT_COLUMNS[_n] = _field

CUSTOMER_COLUMNS: dict[str, str] = {}
for _field, _names in {
    "key": ["email", "domain", "email_or_domain", "customer_email", "email_domain", "buyer_email", "contact_email",
            "website"],
    "name": ["company", "company_name", "name", "customer_name", "account", "account_name"],
    "tier": ["tier", "price_tier", "price_level", "price_group", "pricing_tier", "level", "group"],
    "discount_pct": ["discount", "discount_pct", "discount_percent", "discount_percentage", "disc", "disc_pct"],
    "sku": ["sku", "item", "item_no", "item_number", "item_code", "product_code"],
    "contract_price": ["contract_price", "net_price", "special_price", "customer_price", "agreed_price", "price"],
}.items():
    for _n in _names:
        CUSTOMER_COLUMNS[_n] = _field

PRODUCTS_TEMPLATE = (
    "sku,name,description,unit_price,uom,pack_qty,stock,lead_time_days,manufacturer,mpn,cross_references,"
    "price_breaks,color,material\n"
    "WID-100-BLK,Widget 100,\"Widget 100, black, 40 mm\",12.50,ea,1,240,5,Acme,W100-B,W100B;W-100-BK,"
    "25:11.75;100:10.90,black,ABS\n"
    "BOX-SCR-M4,M4 screws (box of 100),\"M4 x 12 pan head screw, zinc\",8.40,box,100,35,3,,,,,,steel\n"
)
CUSTOMERS_TEMPLATE = (
    "email_or_domain,company,tier,discount_pct,sku,contract_price\n"
    "acme-mfg.com,Acme Manufacturing,gold,12,,\n"
    "buyer@bigplant.com,Big Plant Inc,contract,5,WID-100-BLK,9.95\n"
    "buyer@bigplant.com,Big Plant Inc,contract,5,BOX-SCR-M4,7.20\n"
)

MAX_ROWS = 100_000
_EMAILISH = re.compile(r"^(?:[^@\s]+@)?[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")


class CSVError(ValueError):
    """The file cannot be read at all (message is safe to show)."""


def norm_header(h: str) -> str:
    h = h.strip().lstrip("﻿").lower().replace("%", " pct ").replace("#", " number ")
    return re.sub(r"[^a-z0-9]+", "_", h).strip("_")


def read_csv(data: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Decode (UTF-8, else Windows-1252), sniff the delimiter, return (raw headers, rows)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    if not text.strip():
        raise CSVError("the file is empty")
    try:
        dialect: Any = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    if not headers:
        raise CSVError("no header row found")
    rows = []
    for i, row in enumerate(reader):
        if i >= MAX_ROWS:
            raise CSVError(f"more than {MAX_ROWS:,} rows: split the file")
        rows.append({k: (v or "").strip() if isinstance(v, str) else "" for k, v in row.items() if k is not None})
    return headers, rows


def _columns(headers: list[str], known: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """(field -> raw header) for recognized columns (first wins), and the unrecognized raw headers."""
    mapped: dict[str, str] = {}
    extra: list[str] = []
    for h in headers:
        f = known.get(norm_header(h))
        if f and f not in mapped:
            mapped[f] = h
        else:
            extra.append(h)
    return mapped, extra


def parse_decimal(text: str) -> Decimal:
    """'$1,234.50', '1234.5', '1.234,50' (European) and '12 %' all parse; raises ValueError otherwise."""
    t = re.sub(r"[^\d.,\-]", "", text)
    if not t or t in "-.,":
        raise ValueError(f"{text!r} is not a number")
    if "," in t and "." in t:
        t = t.replace(",", "") if t.rfind(".") > t.rfind(",") else t.replace(".", "").replace(",", ".")
    elif "," in t:
        head, _, tail = t.rpartition(",")
        t = f"{head.replace(',', '')}.{tail}" if len(tail) != 3 else t.replace(",", "")
    try:
        return Decimal(t)
    except InvalidOperation:
        raise ValueError(f"{text!r} is not a number") from None


def _int(text: str, what: str, default: int, minimum: int = 0) -> int:
    if not text:
        return default
    value = parse_decimal(text)
    if value != value.to_integral_value() or value < minimum:
        raise ValueError(f"{what} {text!r} must be a whole number of at least {minimum}")
    return int(value)


def _price_breaks(text: str) -> list[dict[str, str]]:
    """'25:11.75; 100:10.90' -> [{min_qty: 25, unit_price: '11.75'}, ...] (selling units)."""
    out = []
    for part in re.split(r"[;|]", text):
        if not part.strip():
            continue
        qty, sep, price = part.partition(":") if ":" in part else part.partition("=")
        if not sep:
            raise ValueError(f"price break {part.strip()!r} should look like 25:11.75")
        p = parse_decimal(price)
        if p < 0:
            raise ValueError(f"price break {part.strip()!r} has a negative price")
        out.append({"min_qty": _int(qty.strip(), "break quantity", 1, 1),
                    "unit_price": str(p.quantize(Decimal("0.01")))})
    return sorted(out, key=lambda b: b["min_qty"])


# ---- products ------------------------------------------------------------------------------------

def parse_products(data: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rows -> (product dicts ready to upsert, skipped [{row, reason}]). Row numbers count the header as 1."""
    headers, rows = read_csv(data)
    cols, extra = _columns(headers, PRODUCT_COLUMNS)
    if "sku" not in cols:
        raise CSVError("no SKU column: name one 'sku' (or 'item number', 'product code')")
    if "list_price" not in cols:
        raise CSVError("no price column: name one 'unit price' (or 'list price', 'price')")
    products: dict[str, dict[str, Any]] = {}
    first_row: dict[str, int] = {}
    skipped: list[dict[str, Any]] = []
    for n, row in enumerate(rows, start=2):
        def get(f: str, r: dict[str, str] = row) -> str:
            return r.get(cols[f], "") if f in cols else ""

        if not any(row.values()):
            continue
        sku = get("sku")
        if not sku:
            skipped.append({"row": n, "reason": "no SKU"})
            continue
        if sku in first_row:
            skipped.append({"row": n, "reason": f"SKU {sku} already on row {first_row[sku]}"})
            continue
        try:
            if not get("list_price"):
                raise ValueError("no price")
            price = parse_decimal(get("list_price"))
            if price < 0:
                raise ValueError(f"negative price {get('list_price')!r}")
            name, description = get("name"), get("description")
            if not name and not description:
                raise ValueError("needs a name or description")
            product = {
                "sku": sku[:200], "name": name[:500], "description": (description or name)[:4000],
                "list_price": price.quantize(Decimal("0.01")), "uom": (get("uom") or "ea").lower()[:20],
                "pack_qty": _int(get("pack_qty"), "pack size", 1, 1), "stock": _int(get("stock"), "stock", 0),
                "lead_time_days": _int(get("lead_time_days"), "lead time", 0),
                "mpn": get("mpn")[:200], "manufacturer": get("manufacturer")[:200],
                "aliases": [a.strip() for a in re.split(r"[;|,]", get("aliases")) if a.strip()][:50],
                "price_breaks": _price_breaks(get("price_breaks")),
                "attributes": {h.strip(): row[h][:500] for h in extra if h.strip() and row.get(h)},
            }
        except ValueError as exc:
            skipped.append({"row": n, "reason": f"{sku}: {exc}"})
            continue
        first_row[sku] = n
        products[sku] = product
    return list(products.values()), skipped


def upsert_products(products: list[dict[str, Any]]) -> tuple[int, int]:
    """Insert or update by SKU; returns (inserted, updated)."""
    if not products:
        return 0, 0
    skus = [p["sku"] for p in products]
    with connect() as conn:
        existing = {r["sku"] for r in conn.execute("SELECT sku FROM rfq_products WHERE sku = ANY(%s)", (skus,))}
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO rfq_products (sku, name, mpn, manufacturer, aliases, description, uom, pack_qty,
                                             list_price, price_breaks, stock, lead_time_days, attributes)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (sku) DO UPDATE SET name = EXCLUDED.name, mpn = EXCLUDED.mpn,
                       manufacturer = EXCLUDED.manufacturer, aliases = EXCLUDED.aliases,
                       description = EXCLUDED.description, uom = EXCLUDED.uom, pack_qty = EXCLUDED.pack_qty,
                       list_price = EXCLUDED.list_price, price_breaks = EXCLUDED.price_breaks,
                       stock = EXCLUDED.stock, lead_time_days = EXCLUDED.lead_time_days,
                       attributes = EXCLUDED.attributes, updated_at = now()""",
                [(p["sku"], p["name"], p["mpn"], p["manufacturer"], p["aliases"], p["description"], p["uom"],
                  p["pack_qty"], p["list_price"], Jsonb(p["price_breaks"]), p["stock"], p["lead_time_days"],
                  Jsonb(p["attributes"])) for p in products])
    inserted = sum(s not in existing for s in skus)
    return inserted, len(skus) - inserted


def list_products(q: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    where, args = "", []
    if q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where = """WHERE sku ILIKE %s OR name ILIKE %s OR description ILIKE %s OR mpn ILIKE %s
                   OR manufacturer ILIKE %s OR array_to_string(aliases, ' ') ILIKE %s"""
        args = [like] * 6
    with connect() as conn:
        total = conn.execute(f"SELECT count(*) AS n FROM rfq_products {where}", args).fetchone()["n"]
        items = conn.execute(
            f"""SELECT sku, name, description, manufacturer, mpn, aliases, uom, pack_qty, list_price, price_breaks,
                       stock, lead_time_days, attributes, updated_at
                FROM rfq_products {where} ORDER BY sku LIMIT %s OFFSET %s""", [*args, limit, offset]).fetchall()
    return {"total": total, "items": items}


def clear_products() -> int:
    with connect() as conn:
        return conn.execute("DELETE FROM rfq_products").rowcount


# ---- customers -----------------------------------------------------------------------------------

def parse_customers(data: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rows -> (customers with their contract prices, skipped). A customer may span several rows
    (one per contract-priced SKU); account fields come from the first row that gives them."""
    headers, rows = read_csv(data)
    cols, _ = _columns(headers, CUSTOMER_COLUMNS)
    if "key" not in cols:
        # 'email_or_domain' and similar combined headers
        key_header = next((h for h in headers if "email" in norm_header(h) or "domain" in norm_header(h)), None)
        if key_header is None:
            raise CSVError("no customer email or domain column: name one 'email' or 'domain'")
        cols["key"] = key_header
    customers: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []
    for n, row in enumerate(rows, start=2):
        def get(f: str, r: dict[str, str] = row) -> str:
            return r.get(cols[f], "") if f in cols else ""

        if not any(row.values()):
            continue
        key = get("key").lower().removeprefix("mailto:").strip().lstrip("@")
        key = re.sub(r"^https?://(www\.)?", "", key).rstrip("/")  # a website column: https://www.acme.com/
        if not key or not _EMAILISH.match(key):
            skipped.append({"row": n, "reason": f"{key or '(blank)'} is not an email address or domain"})
            continue
        try:
            discount = None
            if get("discount_pct"):
                discount = parse_decimal(get("discount_pct"))
                if not Decimal(0) <= discount < 100:
                    raise ValueError(f"discount {get('discount_pct')!r} must be from 0 to under 100 percent")
            sku, price, contract = get("sku"), get("contract_price"), None
            if sku and price:
                contract = parse_decimal(price)
                if contract < 0:
                    raise ValueError(f"negative contract price {price!r}")
            elif sku or (price and "sku" in cols):
                raise ValueError("a contract price needs both a SKU and a price")
        except ValueError as exc:
            skipped.append({"row": n, "reason": f"{key}: {exc}"})
            continue
        c = customers.setdefault(key, {"key": key, "name": "", "tier": "", "discount_pct": None,
                                        "contract_prices": {}})
        c["name"] = c["name"] or get("name")[:200]
        c["tier"] = c["tier"] or get("tier")[:60]
        if c["discount_pct"] is None and discount is not None:
            c["discount_pct"] = discount.quantize(Decimal("0.01"))
        if contract is not None:
            c["contract_prices"][sku] = contract.quantize(Decimal("0.01"))
    for c in customers.values():
        c["name"] = c["name"] or c["key"]
        c["tier"] = c["tier"] or "standard"
        c["discount_pct"] = c["discount_pct"] if c["discount_pct"] is not None else Decimal("0.00")
    return list(customers.values()), skipped


def upsert_customers(customers: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Insert or update by email/domain, replacing each imported customer's contract prices.
    Returns (inserted, updated, contract prices stored)."""
    if not customers:
        return 0, 0, 0
    keys = [c["key"] for c in customers]
    with connect() as conn:
        existing = {r["domain"] for r in conn.execute("SELECT domain FROM rfq_customers WHERE domain = ANY(%s)",
                                                       (keys,))}
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO rfq_customers (domain, name, tier, discount_pct) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (domain) DO UPDATE SET name = EXCLUDED.name, tier = EXCLUDED.tier,
                       discount_pct = EXCLUDED.discount_pct, updated_at = now()""",
                [(c["key"], c["name"], c["tier"], c["discount_pct"]) for c in customers])
            priced = [c for c in customers if c["contract_prices"]]
            if priced:
                cur.execute("DELETE FROM rfq_contract_prices WHERE customer = ANY(%s)", ([c["key"] for c in priced],))
                cur.executemany("INSERT INTO rfq_contract_prices (customer, sku, unit_price) VALUES (%s, %s, %s)",
                                [(c["key"], sku, p) for c in priced for sku, p in c["contract_prices"].items()])
    inserted = sum(k not in existing for k in keys)
    return inserted, len(keys) - inserted, sum(len(c["contract_prices"]) for c in customers)


def list_customers(limit: int = 500) -> dict[str, Any]:
    with connect() as conn:
        total = conn.execute("SELECT count(*) AS n FROM rfq_customers").fetchone()["n"]
        items = conn.execute(
            """SELECT c.domain AS key, c.name, c.tier, c.discount_pct, count(p.sku) AS contract_prices
               FROM rfq_customers c LEFT JOIN rfq_contract_prices p ON p.customer = c.domain
               GROUP BY c.domain ORDER BY c.name, c.domain LIMIT %s""", (limit,)).fetchall()
    return {"total": total, "items": items}
