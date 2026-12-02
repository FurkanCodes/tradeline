"""Deterministic checks on the model's enrichment.

The model is good at reading messy supplier text; it is not allowed to be the
last word on facts a buyer will order against. Every attribute must quote its
evidence from the source, every number in a value must appear in that quote,
and the marketing copy may not introduce numbers the supplier never stated.
"""

from __future__ import annotations

import re
from fractions import Fraction

from tradeline.catalog.models import Enrichment, SupplierRow
from tradeline.core.workspace import TEMPLATE, ProductType, Workspace

_NUM = re.compile(r"(?<![\w.])(\d+-\d+/\d+|\d+/\d+|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")


def numbers(text: str) -> set[float]:
    """Every number in ``text`` as a float: 1/2 -> 0.5, 1-1/4 -> 1.25, 1,000 -> 1000."""
    out: set[float] = set()
    for tok in _NUM.findall(text):
        try:
            if "-" in tok:
                whole, frac = tok.split("-", 1)
                out.add(float(int(whole) + Fraction(frac)))
            elif "/" in tok:
                out.add(float(Fraction(tok)))
            else:
                out.add(float(tok.replace(",", "")))
        except (ValueError, ZeroDivisionError):
            continue
    return out


def squash(text: str) -> str:
    """Lowercase, unify quotes and dashes, collapse whitespace: for substring checks."""
    text = text.lower()
    text = text.translate(str.maketrans({"″": '"', "”": '"', "“": '"', "’": "'",
                                         "–": "-", "—": "-", " ": " "}))
    return re.sub(r"\s+", " ", text).strip()


def _num_in(n: float, pool: set[float]) -> bool:
    return any(abs(n - p) <= 1e-6 * max(1.0, abs(p)) for p in pool)


def product_type(ws: Workspace | None, key: str) -> ProductType | None:
    """The workspace's product type with this key, or None (unknown, 'other', a typo...)."""
    return next((t for t in (ws or TEMPLATE).product_types if t.key == key), None)


def check(row: SupplierRow, e: Enrichment, ws: Workspace | None = None) -> list[str]:
    """Return a list of problems; empty means the enrichment is consistent with the source."""
    issues: list[str] = []
    source = row.source_text()
    source_sq = squash(source)
    source_nums = numbers(source)

    category = product_type(ws, e.category)
    if category is None:
        issues.append(f"category '{e.category}' is not in the taxonomy")
        return issues

    names = {a.name for a in category.attributes}
    seen: set[str] = set()
    for attr in e.attributes:
        if attr.name not in names:
            issues.append(f"attribute '{attr.name}' is not defined for {e.category}")
            continue
        if attr.name in seen:
            issues.append(f"attribute '{attr.name}' appears twice")
        seen.add(attr.name)
        if not attr.evidence.strip() or squash(attr.evidence) not in source_sq:
            issues.append(f"{attr.name}: evidence is not a quote from the source")
            continue
        missing = [n for n in numbers(attr.value) if not _num_in(n, numbers(attr.evidence))]
        if missing:
            issues.append(f"{attr.name}: value '{attr.value}' has numbers not in its evidence")

    for field_name, text in (("title", e.title), ("description", e.description),
                             *(("bullet", b) for b in e.bullets)):
        invented = sorted(n for n in numbers(text) if not _num_in(n, source_nums))
        if invented:
            shown = ", ".join(f"{n:g}" for n in invented)
            issues.append(f"{field_name} states numbers the supplier never gave: {shown}")

    if len(e.title) > 120:
        issues.append(f"title is {len(e.title)} characters (max 120)")
    if not 3 <= len(e.bullets) <= 5:
        issues.append(f"{len(e.bullets)} bullets (expected 3 to 5)")
    return issues


def missing_required(e: Enrichment, ws: Workspace | None = None) -> list[str]:
    category = product_type(ws, e.category)
    if category is None:
        return []
    have = {a.name for a in e.attributes}
    return sorted({a.name for a in category.attributes if a.required} - have)
