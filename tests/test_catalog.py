from __future__ import annotations

from tradeline.catalog.models import Attribute, Enrichment, SupplierRow
from tradeline.catalog.pipeline import enrich_row, parse_supplier_csv, to_shopify_csv
from tradeline.catalog.store import run_job
from tradeline.catalog.validate import check, numbers
from tradeline.core.db import connect
from tradeline.core.llm import FakeLLM
from tradeline.core.scoring import values_match

from .conftest import bearer

ROW = SupplierRow(
    supplier_sku="BV-SS-050",
    title='BALL VLV 1/2" SS316 FNPT',
    description="Full port ball valve, 316 stainless body, female NPT, 1000 WOG, RPTFE seats, lever.",
)


def good(**overrides) -> Enrichment:
    data = dict(
        category="ball_valve",
        attributes=[
            Attribute(name="size", value="1/2 in", evidence='1/2"'),
            Attribute(name="body_material", value="316 stainless steel", evidence="316 stainless body"),
            Attribute(name="end_connection", value="FNPT", evidence="female NPT"),
            Attribute(name="pressure_rating", value="1000 psi WOG", evidence="1000 WOG"),
        ],
        title="1/2 in 316 Stainless Steel Full Port Ball Valve, FNPT",
        bullets=["316 stainless steel body", "Full port", "Rated 1000 WOG"],
        description="A full port ball valve with a 316 stainless body and female NPT ends.",
        ambiguities=[],
        confidence=0.95,
    )
    data.update(overrides)
    return Enrichment(**data)


def test_numbers_understands_fractions_and_thousands():
    assert numbers('1-1/2" x 3/8-16, 1,000 psi, 12.5 mm') == {1.5, 0.375, 16.0, 1000.0, 12.5}


def test_check_accepts_grounded_enrichment():
    assert check(ROW, good()) == []


def test_check_catches_invented_spec_and_fake_quote():
    bad = good(attributes=[
        Attribute(name="pressure_rating", value="1500 psi", evidence="1000 WOG"),
        Attribute(name="max_temperature", value="400 F", evidence="rated to 400F"),
    ], title="1/2 in Ball Valve rated 1500 psi")
    issues = check(ROW, bad)
    assert any("pressure_rating" in i and "numbers not in its evidence" in i for i in issues)
    assert any("max_temperature" in i and "not a quote" in i for i in issues)
    assert any(i.startswith("title states numbers") for i in issues)


def test_enrich_row_self_corrects_once_then_approves():
    replies = iter([good(attributes=[Attribute(name="size", value="3/4 in", evidence='1/2"')]), good()])
    llm = FakeLLM({"catalog.enrich": lambda *_: next(replies)})
    product = enrich_row(llm, ROW, review_confidence=0.8)
    assert product.status == "approved" and product.attempts == 2
    # the retry prompt carries the failed checks back to the model
    assert "failed these checks" in llm.calls[1][1]


def test_enrich_row_routes_to_review_with_reasons():
    llm = FakeLLM({"catalog.enrich": lambda *_: good(confidence=0.5, ambiguities=["304 or 316?"])})
    product = enrich_row(llm, ROW, review_confidence=0.8)
    assert product.status == "needs_review"
    assert any("confidence" in i for i in product.issues)
    assert any("304 or 316" in i for i in product.issues)


def test_refusal_goes_to_review_not_crash():
    product = enrich_row(FakeLLM({"catalog.enrich": lambda *_: None}), ROW)
    assert product.status == "needs_review" and product.enrichment is None


def test_parse_supplier_csv_maps_odd_headers():
    rows = parse_supplier_csv("Item No,Short_Desc,Long_Desc,Weight\nA-1,Valve,Brass valve,2 lb\n,skip,,\n")
    assert len(rows) == 1
    assert rows[0].supplier_sku == "A-1" and rows[0].extra == "weight: 2 lb"


def test_shopify_export_only_includes_approved():
    llm = FakeLLM({"catalog.enrich": lambda *_: good()})
    csv_text = to_shopify_csv([enrich_row(llm, ROW, review_confidence=0.8)])
    assert "BV-SS-050" in csv_text and "size:1/2 in" in csv_text


def test_values_match():
    assert values_match("1/2 in", "1/2 in")
    assert values_match("0.5 in NPT", ["1/2 in"])
    assert values_match("stainless steel 316", "316 stainless steel")
    assert not values_match("3/4 in", "1/2 in")


def test_api_job_flow_end_to_end(api, fake_redis):
    from tradeline.catalog.store import STREAM

    csv_body = "sku,title,description\nBV-SS-050,\"BALL VLV 1/2\"\" SS316 FNPT\",\"" + ROW.description + "\"\n"
    r = api.post("/catalog/jobs", files={"file": ("feed.csv", csv_body, "text/csv")},
                 headers=bearer("catalog:write"))
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]

    llm = FakeLLM({"catalog.enrich": lambda *_: good(confidence=0.5)})
    queue = api.app.state.queues[STREAM]
    assert queue.work_once("test", lambda payload: run_job(llm, payload), block_ms=10) == 1

    job = api.get(f"/catalog/jobs/{job_id}", headers=bearer("catalog:read")).json()
    assert job["status"] == "done" and job["by_status"] == {"needs_review": 1}

    queue_items = api.get("/catalog/review", headers=bearer("catalog:read")).json()
    pid = queue_items[0]["id"]
    assert api.post(f"/catalog/review/{pid}?decision=approve", headers=bearer("catalog:read")).status_code == 403
    assert api.post(f"/catalog/review/{pid}?decision=approve", headers=bearer("catalog:review")).status_code == 200
    assert api.post(f"/catalog/review/{pid}?decision=approve", headers=bearer("catalog:review")).status_code == 409

    export = api.get(f"/catalog/jobs/{job_id}/export/shopify.csv", headers=bearer("catalog:read"))
    assert "BV-SS-050" in export.text
    with connect() as conn:
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions == ["job.create", "review.approve"]


def test_api_requires_auth(api):
    assert api.get("/catalog/review").status_code == 401
    assert api.get("/catalog/review", headers={"Authorization": "Bearer nope"}).status_code == 401
