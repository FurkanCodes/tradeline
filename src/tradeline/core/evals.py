"""A small eval harness shared by every system.

An eval is a list of cases, a function that runs the system on one case, and a
function that scores the output against the case's expected answer. The
harness runs the cases in parallel, sums the metrics, records cost and latency
from the model calls, and writes a JSON report plus a Markdown summary.

    python -m tradeline.evals catalog            # run with Claude
    python -m tradeline.evals catalog --limit 5  # first five cases only
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tradeline.core.llm import LLM

RESULTS_DIR = Path(__file__).resolve().parents[3] / "evals" / "results"


@dataclass
class CaseResult:
    case_id: str
    metrics: dict[str, float]
    passed: bool
    notes: list[str] = field(default_factory=list)
    output: Any = None
    error: str | None = None
    seconds: float = 0.0


@dataclass
class EvalSpec:
    name: str
    cases: list[dict[str, Any]]
    run: Callable[[LLM, dict[str, Any]], Any]
    score: Callable[[dict[str, Any], Any], CaseResult]
    # How to combine per-case metrics: "mean" of each metric by default.
    # A metric listed here is instead micro-averaged as sum(num)/sum(den),
    # e.g. {"attr_precision": ("tp", "pred")}.
    ratios: dict[str, tuple[str, str]] = field(default_factory=dict)


def run_eval(spec: EvalSpec, llm: LLM, *, limit: int | None = None, workers: int = 4,
             write: bool = True) -> dict[str, Any]:
    cases = spec.cases[:limit] if limit else spec.cases
    started = time.perf_counter()

    def one(case: dict[str, Any]) -> CaseResult:
        t0 = time.perf_counter()
        try:
            output = spec.run(llm, case)
            result = spec.score(case, output)
        except Exception as exc:  # noqa: BLE001 - an eval must report, not crash
            result = CaseResult(case["id"], {}, False, error=f"{type(exc).__name__}: {exc}")
        result.seconds = time.perf_counter() - t0
        return result

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, cases))

    metrics = aggregate(results, spec.ratios)
    report = {
        "eval": spec.name,
        "model": getattr(llm, "model", "fake"),
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "cases": len(results),
        "passed": sum(r.passed for r in results),
        "errors": sum(r.error is not None for r in results),
        "metrics": metrics,
        "usage": llm.meter.total.as_dict(),
        "cost_per_case_usd": round(llm.meter.total.cost_usd / max(len(results), 1), 4),
        "wall_seconds": round(time.perf_counter() - started, 1),
        "results": [
            {"id": r.case_id, "passed": r.passed, "metrics": r.metrics, "notes": r.notes,
             "error": r.error, "seconds": round(r.seconds, 2), "output": _jsonable(r.output)}
            for r in results
        ],
    }
    if write:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        (RESULTS_DIR / f"{spec.name}-{stamp}.json").write_text(json.dumps(report, indent=2), "utf-8")
        (RESULTS_DIR / f"{spec.name}-latest.md").write_text(summary_markdown(report), "utf-8")
    return report


def aggregate(results: list[CaseResult], ratios: dict[str, tuple[str, str]]) -> dict[str, float]:
    scored = [r for r in results if r.error is None]
    out: dict[str, float] = {}
    keys = sorted({k for r in scored for k in r.metrics})
    for key in keys:
        vals = [r.metrics[key] for r in scored if key in r.metrics]
        out[key] = round(sum(vals) / len(vals), 4) if vals else 0.0
    for name, (num, den) in ratios.items():
        n = sum(r.metrics.get(num, 0) for r in scored)
        d = sum(r.metrics.get(den, 0) for r in scored)
        out[name] = round(n / d, 4) if d else 0.0
    out["pass_rate"] = round(sum(r.passed for r in results) / len(results), 4) if results else 0.0
    return out


def summary_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Eval: {report['eval']}",
        "",
        f"Model `{report['model']}` · {report['cases']} cases · run {report['run_at']}",
        "",
        "| Metric | Value |",
        "| :--- | ---: |",
    ]
    lines += [f"| {k} | {v} |" for k, v in report["metrics"].items()]
    u = report["usage"]
    lines += [
        "",
        f"Cost: ${u['cost_usd']} total, ${report['cost_per_case_usd']} per case · "
        f"{u['calls']} model calls · {report['wall_seconds']} s wall time",
        "",
    ]
    failed = [r for r in report["results"] if not r["passed"]]
    if failed:
        lines += ["## Failed cases", ""]
        for r in failed:
            why = r["error"] or "; ".join(r["notes"]) or "below threshold"
            lines.append(f"- `{r['id']}`: {why}")
    return "\n".join(lines) + "\n"


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    return value
