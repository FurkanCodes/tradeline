"""Eval for RFQ-to-quote: right lines, right parts, right quantities, right total, right flags.

Predicted lines are aligned to gold lines by a verbatim phrase ("find") in the
line text, so extraction, matching and quantity are scored separately.

Metrics (micro-averaged over all lines/flags unless noted)
- line_recall / line_precision: gold lines found / predicted lines that align to a gold line.
- sku_accuracy: aligned lines whose SKU equals the gold SKU (null == null counts: leaving
  a part we don't carry unmatched is the correct answer).
- qty_accuracy: aligned lines with a determinable gold quantity whose quantity in pieces is right.
- false_matches: aligned lines where gold is null but a SKU was quoted (a guessed part). Per case.
- invented_sku: SKUs the matcher proposed that are not in the catalog (always rejected by the
  pipeline; this counts the attempts). Per case.
- total_exact: per case, the quote total equals the gold lines priced by the deterministic
  pricer with the customer's discount. Only cases whose gold quantities are all known.
  This checks SKU + quantity + discount end to end; pricer arithmetic itself is unit-tested.
- flag_recall: expected flag codes present on the quote.
- routing_accuracy: per case, needs_review exactly when flags are expected.
"""

from __future__ import annotations

import json
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

from tradeline.catalog.validate import squash
from tradeline.core.evals import CaseResult, EvalSpec
from tradeline.core.llm import LLM
from tradeline.rfq.catalog import CatalogIndex, customer_for, customers_from_file, index_from_file
from tradeline.rfq.models import Customer, Quote, QuoteLine, RFQInput
from tradeline.rfq.pipeline import process_rfq
from tradeline.rfq.pricing import price_skus

CASES = Path(__file__).resolve().parents[3] / "evals" / "rfq" / "cases.json"


@cache
def catalog() -> tuple[CatalogIndex, dict[str, Customer]]:
    """The eval catalog, from evals/rfq/catalog.json: evals need no database."""
    return index_from_file(), customers_from_file()


def load_cases() -> list[dict[str, Any]]:
    return json.loads(CASES.read_text("utf-8"))["cases"]


def run(llm: LLM, case: dict[str, Any]) -> Quote:
    index, customers = catalog()
    rfq = RFQInput.model_validate(case["email"])
    return process_rfq(llm, rfq, index, customer_for(rfq.sender, customers))


def align(gold: list[dict[str, Any]], lines: list[QuoteLine]) -> list[tuple[dict[str, Any], QuoteLine | None]]:
    """Pair each gold line with the first unused predicted line whose text contains its phrase."""
    used: set[int] = set()
    pairs = []
    for g in gold:
        key = squash(g["find"])
        hit = next((i for i, ln in enumerate(lines) if i not in used and key in squash(ln.raw_text)), None)
        if hit is not None:
            used.add(hit)
        pairs.append((g, lines[hit] if hit is not None else None))
    return pairs


def expected_total(case: dict[str, Any]) -> Decimal | None:
    """Gold lines priced by the deterministic pricer; None when a gold quantity is undetermined."""
    gold = case["expected"]["lines"]
    if any(g["quantity_each"] is None for g in gold if g["sku"]):
        return None
    index, customers = catalog()
    customer = customer_for(case["email"]["sender"], customers)
    return price_skus(index, customer.discount_pct, [(g["sku"], g["quantity_each"]) for g in gold if g["sku"]])


def score(case: dict[str, Any], quote: Quote) -> CaseResult:
    exp = case["expected"]
    notes: list[str] = []
    pairs = align(exp["lines"], quote.lines)
    aligned = sku_ok = qty_scored = qty_ok = false_matches = 0
    for g, ln in pairs:
        if ln is None:
            notes.append(f"missed line {g['find']!r}")
            continue
        aligned += 1
        if ln.sku == g["sku"]:
            sku_ok += 1
        else:
            notes.append(f"{g['find']!r}: quoted {ln.sku}, expected {g['sku']}")
            false_matches += g["sku"] is None
        if g["quantity_each"] is not None:
            qty_scored += 1
            if ln.quantity_each == g["quantity_each"]:
                qty_ok += 1
            else:
                notes.append(f"{g['find']!r}: {ln.quantity_each} pcs, expected {g['quantity_each']}")
    extra = len(quote.lines) - aligned
    if extra:
        notes.append(f"{extra} predicted line(s) match no gold line")

    codes = {f.code for f in quote.flags}
    hits = 0
    for want in exp["flags"]:
        if codes & set(want.split("|")):
            hits += 1
        else:
            notes.append(f"missing flag {want}")
    route_ok = (quote.status == "needs_review") == bool(exp["flags"])
    if not route_ok:
        notes.append(f"status {quote.status}; flags: {', '.join(sorted(codes)) or 'none'}")
    invented = sum(f.code == "invented_sku" for f in quote.flags)

    metrics: dict[str, float] = {
        "gold_lines": len(exp["lines"]), "pred_lines": len(quote.lines), "aligned": aligned,
        "sku_correct": sku_ok, "qty_scored": qty_scored, "qty_correct": qty_ok,
        "flags_expected": len(exp["flags"]), "flags_hit": hits,
        "false_matches": false_matches, "invented_sku": invented, "routing_accuracy": float(route_ok),
    }
    total = expected_total(case)
    if total is not None:
        metrics["total_exact"] = float(quote.total == total)
        if quote.total != total:
            notes.append(f"total {quote.total}, expected {total}")
    passed = (aligned == len(exp["lines"]) == len(quote.lines) and sku_ok == aligned and qty_ok == qty_scored
              and hits == len(exp["flags"]) and route_ok and invented == 0 and metrics.get("total_exact", 1.0) == 1)
    return CaseResult(case["id"], metrics, passed, notes, quote)


def build() -> EvalSpec:
    return EvalSpec("rfq", load_cases(), run, score, ratios={
        "line_recall": ("aligned", "gold_lines"), "line_precision": ("aligned", "pred_lines"),
        "sku_accuracy": ("sku_correct", "aligned"), "qty_accuracy": ("qty_correct", "qty_scored"),
        "flag_recall": ("flags_hit", "flags_expected"),
    })
