"""Helpers for comparing model output with hand-labeled answers in evals."""

from __future__ import annotations

from rapidfuzz import fuzz

from tradeline.catalog.validate import numbers, squash


def values_match(predicted: str, gold: str | list[str], *, text_threshold: int = 80) -> bool:
    """True if ``predicted`` states the same thing as any accepted gold value.

    Values with numbers must contain every gold number (1/2 == 0.5); words are
    compared order-insensitively, so "316 stainless steel" matches
    "stainless steel 316".
    """
    for g in [gold] if isinstance(gold, str) else gold:
        gold_nums = numbers(g)
        if gold_nums:
            pred_nums = numbers(predicted)
            if all(any(abs(n - p) <= 1e-6 * max(1.0, abs(n)) for p in pred_nums) for n in gold_nums):
                return True
            continue
        if fuzz.token_set_ratio(squash(predicted), squash(g)) >= text_threshold:
            return True
    return False
