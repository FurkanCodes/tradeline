"""Catalog on a company's own workspace: custom product types, type suggestions, Shopify publishing."""

from __future__ import annotations

import json

import httpx
import pytest

from tradeline.catalog import publish
from tradeline.catalog.models import Attribute, EnrichedProduct, Enrichment, SupplierRow
from tradeline.catalog.pipeline import SYSTEM_PROMPT, enrich_row, system_prompt, to_shopify_csv
from tradeline.catalog.store import create_job, run_job, save_product
from tradeline.catalog.suggest import SuggestedAttribute, SuggestedType, Suggestions
from tradeline.catalog.taxonomy import TAXONOMY
from tradeline.catalog.validate import check, missing_required
from tradeline.core import credentials, workspace
from tradeline.core.db import connect
from tradeline.core.llm import FakeLLM, text_of
from tradeline.core.workspace import TEMPLATE, ProductType, Profile, Workspace
from tradeline.core.workspace import Attribute as WsAttribute

from .conftest import bearer

PACKAGING = TEMPLATE.model_copy(update={
    "profile": Profile(company_name="BoxCo Packaging", what_we_sell="Corrugated boxes and stretch film.",
                       customers="Warehouses and 3PLs."),
    "product_types": [
        ProductType(key="corrugated_box", label="Corrugated Boxes", attributes=[
            WsAttribute(name="dimensions", description="L x W x H, e.g. 12 x 10 x 8 in", required=True),
            WsAttribute(name="wall_type", description="single wall, double wall", required=True),
            WsAttribute(name="edge_crush_test", description="ECT rating, e.g. 32 ECT"),
        ]),
    ],
})

BOX = SupplierRow(supplier_sku="BX-12108", title="RSC box 12 x 10 x 8 in single wall",
                  description="Regular slotted carton, 32 ECT, kraft.", extra="price: 1,240.50\nbrand: Acme Corr")


def box_enrichment(**overrides) -> Enrichment:
    data = dict(
        category="corrugated_box",
        attributes=[Attribute(name="dimensions", value="12 x 10 x 8 in", evidence="12 x 10 x 8 in"),
                    Attribute(name="wall_type", value="single wall", evidence="single wall"),
                    Attribute(name="edge_crush_test", value="32 ECT", evidence="32 ECT")],
        title="12 x 10 x 8 in Single Wall Corrugated Box, 32 ECT",
        bullets=["Single wall", "32 ECT", "Kraft"],
        description="A regular slotted carton in kraft, single wall, 32 ECT.",
        ambiguities=[], confidence=0.95)
    data.update(overrides)
    return Enrichment(**data)


# ---- custom product types flow into the prompt and the checks ----------------------------------

def test_system_prompt_comes_from_the_workspace():
    prompt = system_prompt(PACKAGING)
    assert "BoxCo Packaging" in prompt and "## corrugated_box (Corrugated Boxes)" in prompt
    assert "dimensions [required]" in prompt
    assert "ball_valve" not in prompt and "industrial" not in prompt.split("The company:")[0]
    # stable per workspace (so it caches); the template prompt is the default
    assert system_prompt(PACKAGING) == prompt
    assert system_prompt() == SYSTEM_PROMPT and "ball_valve" in SYSTEM_PROMPT


def test_taxonomy_alias_mirrors_template():
    assert set(TAXONOMY) == {t.key for t in TEMPLATE.product_types}
    assert "size" in TAXONOMY["ball_valve"].required()


def test_validation_uses_workspace_types():
    assert check(BOX, box_enrichment(), PACKAGING) == []
    # the template has no corrugated_box, so the default workspace rejects it
    assert check(BOX, box_enrichment()) == ["category 'corrugated_box' is not in the taxonomy"]
    bad = box_enrichment(attributes=[Attribute(name="size", value="12 in", evidence="12 x 10 x 8 in")])
    assert any("'size' is not defined for corrugated_box" in i for i in check(BOX, bad, PACKAGING))
    assert missing_required(bad, PACKAGING) == ["dimensions", "wall_type"]
    assert missing_required(box_enrichment(category="unknown"), PACKAGING) == []


def test_enrich_row_with_custom_workspace():
    seen: list[str] = []

    def reply(system, _content, _schema):
        seen.append(system)
        return box_enrichment()

    product = enrich_row(FakeLLM({"catalog.enrich": reply}), BOX, ws=PACKAGING, review_confidence=0.8)
    assert product.status == "approved", product.issues
    assert "corrugated_box" in seen[0]
    gaps = enrich_row(FakeLLM({"catalog.enrich": lambda *_: box_enrichment(attributes=[])}), BOX,
                      ws=PACKAGING, review_confidence=0.8)
    assert gaps.status == "needs_review" and "missing required: dimensions, wall_type" in gaps.issues


def test_shopify_csv_uses_type_label():
    product = EnrichedProduct(supplier_sku="BX-12108", status="approved", enrichment=box_enrichment(),
                              issues=[], attempts=1)
    assert ",Corrugated Boxes," in to_shopify_csv([product], PACKAGING)


def test_queue_job_loads_the_saved_workspace(db):
    workspace.save(PACKAGING, "tester")
    job_id = create_job("tester", "boxes.csv", [BOX])
    systems: list[str] = []

    def reply(system, _content, _schema):
        systems.append(system)
        return box_enrichment()

    run_job(FakeLLM({"catalog.enrich": reply}), {"job_id": str(job_id), "rows": [BOX.model_dump()]})
    assert systems and all("BoxCo Packaging" in s for s in systems)
    with connect() as conn:
        assert conn.execute("SELECT status FROM catalog_products").fetchone()["status"] == "approved"


# ---- suggest product types ------------------------------------------------------------------------

FEED = "sku,title,description\n" + "".join(
    f"BX-{i},RSC box {i}x10x8 single wall,32 ECT kraft carton\n" for i in range(60))


def _attrs(*names: str) -> list[SuggestedAttribute]:
    return [SuggestedAttribute(name=n, description=f"{n} e.g. x", required=i == 0) for i, n in enumerate(names)]


def test_suggest_product_types(api, monkeypatch):
    contents: list[str] = []

    def reply(_system, content, _schema):
        contents.append(text_of(content))
        return Suggestions(product_types=[
            SuggestedType(key="Corrugated Box", label="Corrugated Boxes",
                          attributes=_attrs("dimensions", "Wall Type", "edge_crush_test", "bad name!", "dimensions")),
            SuggestedType(key="corrugated_box", label="Duplicate", attributes=_attrs("a1", "a2", "a3")),
            SuggestedType(key="9bad", label="Bad key", attributes=_attrs("a1", "a2", "a3")),
            SuggestedType(key="tape", label="Tape", attributes=_attrs("width", "length")),  # too few specs
        ])

    url = "/catalog/suggest-product-types"
    files = {"file": ("feed.csv", FEED, "text/csv")}
    monkeypatch.setattr(credentials, "make_llm", lambda: None)
    r = api.post(url, files=files, headers=bearer("settings:write"))
    assert r.status_code == 503 and "Anthropic API key" in r.json()["detail"]
    assert api.post(url, files=files, headers=bearer("catalog:write")).status_code == 403

    monkeypatch.setattr(credentials, "make_llm", lambda: FakeLLM({"catalog.suggest_types": reply}))
    r = api.post(url, files=files, headers=bearer("settings:write"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rows_sampled"] == 40
    assert body["product_types"] == [{
        "key": "corrugated_box", "label": "Corrugated Boxes",
        "attributes": [{"name": "dimensions", "description": "dimensions e.g. x", "required": True},
                       {"name": "wall_type", "description": "Wall Type e.g. x", "required": False},
                       {"name": "edge_crush_test", "description": "edge_crush_test e.g. x", "required": False}],
    }]
    # a spread-out sample of 40 rows, not the whole feed; nothing saved
    assert contents[0].count("<row ") == 40 and "BX-59" not in contents[0] and "BX-58" in contents[0]
    assert not workspace.is_configured()
    # the proposal is valid input for the Settings save
    Workspace.model_validate({**TEMPLATE.model_dump(), "product_types": body["product_types"]})

    monkeypatch.setattr(credentials, "make_llm", lambda: FakeLLM({"catalog.suggest_types": lambda *_: None}))
    assert api.post(url, files=files, headers=bearer("settings:write")).status_code == 422


# ---- publish to Shopify -------------------------------------------------------------------------------

@pytest.fixture
def shopify(monkeypatch):
    sent: list[dict] = []
    fail_skus: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Shopify-Access-Token"] == "shpat_testtoken1234567890"
        assert request.url.host == "boxco.myshopify.com"
        body = json.loads(request.content)
        sent.append(body)
        v = body["variables"]
        if "productCreate" in body["query"]:
            if v["product"]["title"] in fail_skus:
                return httpx.Response(200, json={"data": {"productCreate": {
                    "product": None, "userErrors": [{"field": ["title"], "message": "Title is bad"}]}}})
            n = sum("productCreate" in s["query"] for s in sent)
            return httpx.Response(200, json={"data": {"productCreate": {"product": {
                "id": f"gid://shopify/Product/{n}", "handle": f"p{n}",
                "variants": {"nodes": [{"id": f"gid://shopify/ProductVariant/{n}"}]}}, "userErrors": []}}})
        return httpx.Response(200, json={"data": {"productVariantsBulkUpdate": {
            "productVariants": [{"id": v["variants"][0]["id"], "sku": v["variants"][0]["inventoryItem"]["sku"]}],
            "userErrors": []}}})

    monkeypatch.setattr(publish, "_transport", httpx.MockTransport(handler))
    return sent, fail_skus


def _approved_job() -> str:
    other = SupplierRow(supplier_sku="BX-0002", title="RSC box 6x6x6 double wall", description="44 ECT")
    job_id = create_job("tester", "boxes.csv", [BOX, other])
    save_product(job_id, BOX, EnrichedProduct(supplier_sku=BOX.supplier_sku, status="approved",
                                              enrichment=box_enrichment(), issues=[], attempts=1))
    second = box_enrichment(title="6 x 6 x 6 in Double Wall Box", attributes=[], bullets=["a", "b", "c"])
    save_product(job_id, other, EnrichedProduct(supplier_sku="BX-0002", status="approved", enrichment=second,
                                                issues=[], attempts=1))
    review = SupplierRow(supplier_sku="BX-0003", title="?")
    save_product(job_id, review, EnrichedProduct(supplier_sku="BX-0003", status="needs_review", enrichment=None,
                                                 issues=["x"], attempts=1))
    return str(job_id)


def test_publish_requires_shopify_config(api, monkeypatch):
    monkeypatch.delenv("SHOPIFY_SHOP", raising=False)
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)
    credentials.invalidate()
    job_id = _approved_job()
    r = api.post(f"/catalog/jobs/{job_id}/publish/shopify", headers=bearer("catalog:review"))
    assert r.status_code == 400 and "Shopify is not connected" in r.json()["detail"]
    assert api.post(f"/catalog/jobs/{job_id}/publish/shopify", headers=bearer("catalog:read")).status_code == 403


def test_publish_is_idempotent(api, shopify, monkeypatch):
    sent, fail_skus = shopify
    monkeypatch.setenv("SHOPIFY_SHOP", "boxco.myshopify.com")
    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "shpat_testtoken1234567890")
    credentials.invalidate()
    workspace.save(PACKAGING, "tester")
    job_id = _approved_job()
    url = f"/catalog/jobs/{job_id}/publish/shopify"

    fail_skus.add("6 x 6 x 6 in Double Wall Box")
    r = api.post(url, headers=bearer("catalog:review"))
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["published"], out["failed"], out["already_published"]) == (1, 1, 0)
    ok = next(x for x in out["results"] if x["status"] == "published")
    assert ok["supplier_sku"] == "BX-12108" and ok["admin_url"] == "https://boxco.myshopify.com/admin/products/1"
    assert next(x for x in out["results"] if x["status"] == "failed")["error"].endswith("Title is bad")

    product = sent[0]["variables"]["product"]
    assert product["productType"] == "Corrugated Boxes" and product["status"] == "DRAFT"
    assert product["vendor"] == "Acme Corr"
    assert {"namespace": "tradeline", "key": "edge_crush_test", "type": "single_line_text_field",
            "value": "32 ECT"} in product["metafields"]
    assert "<th>Wall type</th><td>single wall</td>" in product["descriptionHtml"]
    variant = sent[1]["variables"]["variants"][0]
    assert variant == {"id": "gid://shopify/ProductVariant/1", "inventoryItem": {"sku": "BX-12108"},
                       "price": "1240.50"}

    # again: the published one is skipped, the failed one is retried
    fail_skus.clear()
    before = len(sent)
    out = api.post(url, headers=bearer("catalog:review")).json()
    assert (out["published"], out["failed"], out["already_published"]) == (1, 0, 1)
    assert sum("productCreate" in s["query"] for s in sent[before:]) == 1

    # and a third time does nothing at all
    before = len(sent)
    out = api.post(url, headers=bearer("catalog:review")).json()
    assert (out["published"], out["already_published"]) == (0, 2) and len(sent) == before

    with connect() as conn:
        audits = conn.execute(
            "SELECT actor, detail FROM audit_log WHERE action = 'shopify.publish' ORDER BY id").fetchall()
        ids = conn.execute("SELECT count(*) AS n FROM catalog_products WHERE shopify_product_id IS NOT NULL").fetchone()
    assert len(audits) == 2 and audits[0]["detail"]["published"] == 1 and ids["n"] == 2
    products = api.get(f"/catalog/products?job_id={job_id}", headers=bearer("catalog:read")).json()
    assert sum(p["shopify_product_id"] is not None for p in products) == 2
