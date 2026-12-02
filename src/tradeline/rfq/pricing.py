"""Deterministic pricing: units, packs, quantity breaks, discounts, stock.

The model never computes money. It reports what the customer asked for ("2",
"box"); this module turns that into pieces, selling units and a price using
only catalog data, with ``Decimal`` and explicit rounding. The net unit price
is rounded to the cent *before* multiplying by quantity, so the unit price and
line total printed on the quote always reconcile exactly.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from tradeline.rfq.catalog import CatalogIndex, Product

CENT = Decimal("0.01")
EACH_UNITS = {"ea", "each", "pc", "pcs", "piece", "pieces", "unit", "units", "qty", "nos", "no", "x"}
PACK_UNITS = {"box", "boxes", "bx", "pack", "packs", "pk", "pkg", "pkgs", "bag", "bags", "case", "cases",
              "cs", "carton", "cartons", "ctn"}
DOZEN_UNITS = {"dz", "doz", "dozen", "dozens"}


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def to_each(quantity: float | None, uom: str | None, pack_size: int | None,
            product: Product | None) -> tuple[int | None, tuple[str, str] | None]:
    """Convert the customer's quantity to pieces.

    Returns ``(pieces or None, (flag code, reason) or None)``. A pack unit
    ("2 boxes") is resolved with the size the customer states, else the size
    we sell; when neither exists ("2 boxes" of a bearing sold each) the
    quantity is unknowable and a person has to ask.
    """
    if quantity is None or quantity <= 0:
        return None, ("qty_ambiguous", "no usable quantity stated")
    try:
        qty = Decimal(str(quantity))
    except InvalidOperation:
        return None, ("qty_ambiguous", f"quantity {quantity!r} is not a number")
    unit = (uom or "ea").strip().lower().rstrip(".")
    issue: tuple[str, str] | None = None
    if unit in EACH_UNITS:
        per = 1
    elif unit in DOZEN_UNITS:
        per = 12
    elif unit in PACK_UNITS:
        sold_in_packs = product is not None and product.pack_qty > 1
        if pack_size:
            per = pack_size
            if sold_in_packs and pack_size != product.pack_qty:
                issue = ("uom_ambiguous", f"customer's {unit} is {pack_size} pcs; we sell a {product.uom} "
                                          f"of {product.pack_qty}")
        elif sold_in_packs:
            per = product.pack_qty
        else:
            return None, ("uom_ambiguous", f"'{quantity:g} {unit}' but this item is sold each and no {unit} "
                                           "size was given")
    else:
        return None, ("uom_ambiguous", f"unknown unit '{uom}'")
    pieces = qty * per
    if pieces != pieces.to_integral_value():
        return None, ("qty_ambiguous", f"{quantity:g} {unit} is not a whole number of pieces")
    return int(pieces), issue


def unit_price_for(product: Product, units: int) -> Decimal:
    """List price per selling unit after the best quantity break the order qualifies for."""
    price = product.list_price
    for b in product.price_breaks:  # sorted by min_qty
        if units >= b.min_qty:
            price = b.unit_price
    return price


@dataclass(frozen=True)
class Priced:
    units: int
    list_unit_price: Decimal
    unit_price: Decimal
    line_total: Decimal
    availability: str
    short_by: int  # selling units not in stock


def price_line(product: Product, quantity_each: int, discount_pct: Decimal,
               contract_price: Decimal | None = None) -> Priced:
    """Price one line. A customer's contract price for the SKU replaces breaks and discount."""
    units = math.ceil(quantity_each / product.pack_qty)  # never sell part of a box
    list_unit = unit_price_for(product, units)
    if contract_price is not None:
        net_unit = money(Decimal(contract_price))
        list_unit = max(list_unit, net_unit)  # a contract above list is shown at contract, never a negative discount
    else:
        net_unit = money(list_unit * (Decimal(100) - Decimal(discount_pct)) / Decimal(100))
    short = max(units - product.stock, 0)
    if short == 0:
        availability = "in stock"
    elif product.stock > 0:
        availability = f"{product.stock} in stock, balance ships in {product.lead_time_days} days"
    else:
        availability = f"ships in {product.lead_time_days} days"
    return Priced(units, list_unit, net_unit, money(net_unit * units), availability, short)


def quote_totals(line_items: list[tuple[Decimal, int, Decimal]]) -> tuple[Decimal, Decimal, Decimal]:
    """``(list_unit_price, units, line_total)`` per line -> (subtotal at list, discount, total)."""
    subtotal = money(sum((lu * n for lu, n, _ in line_items), Decimal(0)))
    total = money(sum((t for _, _, t in line_items), Decimal(0)))
    return subtotal, subtotal - total, total


def price_skus(index: CatalogIndex, discount_pct: Decimal, items: list[tuple[str, int]]) -> Decimal:
    """Total for ``(sku, pieces)`` pairs: how evals compute the expected total from gold lines."""
    totals = []
    for sku, each in items:
        p = price_line(index.get(sku), each, discount_pct)
        totals.append((p.list_unit_price, p.units, p.line_total))
    return quote_totals(totals)[2]
