"""Eval for catalog enrichment: are the specs right, and are bad rows caught?

Metrics
- category_accuracy: right taxonomy category (or "unknown").
- attr_precision / attr_recall: micro-averaged over every attribute in every
  row; a predicted attribute counts only if its value matches the label.
- invented_attrs: attributes the row never states that the output asserts
  anyway (the "absent" traps plus anything not labeled), per row.
- routing_accuracy: approved vs needs_review matches the label.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tradeline.catalog.models import EnrichedProduct, SupplierRow
from tradeline.catalog.pipeline import enrich_row
from tradeline.core.evals import CaseResult, EvalSpec
from tradeline.core.llm import LLM
from tradeline.core.scoring import values_match

CASES = Path(__file__).resolve().parents[3] / "evals" / "catalog" / "cases.json"


def load_cases() -> list[dict[str, Any]]:
    return json.loads(CASES.read_text("utf-8"))["cases"]


def run(llm: LLM, case: dict[str, Any]) -> EnrichedProduct:
    return enrich_row(llm, SupplierRow.model_validate(case["row"]))


def score(case: dict[str, Any], out: EnrichedProduct) -> CaseResult:
    exp = case["expected"]
    gold: dict[str, Any] = exp["attributes"]
    optional: dict[str, Any] = exp.get("optional", {})
    notes: list[str] = []
    e = out.enrichment
    category_ok = e is not None and e.category == exp["category"]
    if not category_ok:
        notes.append(f"category {e.category if e else None!r}, expected {exp['category']!r}")

    tp = pred = invented = 0
    found: set[str] = set()
    for attr in (e.attributes if e else []):
        if attr.name in optional and attr.name not in gold:
            if not values_match(attr.value, optional[attr.name]):
                notes.append(f"{attr.name}: {attr.value!r} not an accepted value")
            continue
        pred += 1
        if attr.name in gold:
            if values_match(attr.value, gold[attr.name]):
                tp += 1
                found.add(attr.name)
            else:
                notes.append(f"{attr.name}: got {attr.value!r}, expected {gold[attr.name]!r}")
        else:
            invented += 1
            notes.append(f"{attr.name}: asserted {attr.value!r} but the row does not state it")
    missed = sorted(set(gold) - found)
    if missed:
        notes.append("missed: " + ", ".join(missed))

    route_ok = exp["route"] == "any" or out.status == exp["route"]
    if not route_ok:
        notes.append(f"routed {out.status}, expected {exp['route']} ({'; '.join(out.issues) or 'no issues'})")

    metrics = {"category_accuracy": float(category_ok), "routing_accuracy": float(route_ok),
               "tp": tp, "pred": pred, "gold": len(gold), "invented_attrs": invented,
               "attempts": out.attempts}
    passed = category_ok and route_ok and invented == 0 and tp == len(gold) and tp == pred
    return CaseResult(case["id"], metrics, passed, notes, out)


def build() -> EvalSpec:
    return EvalSpec("catalog", load_cases(), run, score,
                    ratios={"attr_precision": ("tp", "pred"), "attr_recall": ("tp", "gold")})
