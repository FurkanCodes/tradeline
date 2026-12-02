"""Publish a job's approved products to the company's Shopify store (Admin GraphQL).

Per product: ``productCreate`` (title, HTML description with a spec table, vendor, product type,
tags, one ``tradeline`` metafield per spec), then ``productVariantsBulkUpdate`` to put the SKU
(and a price, when the feed has one) on the default variant. Products are created as drafts by
default so someone can add images and check prices before they go live.

The Shopify product id is saved on the row right after ``productCreate`` succeeds, so publishing
the same job again skips it (per shop: changing the store domain publishes again to the new
store). A transaction-scoped advisory lock stops two people publishing one job at once.

Like ``storeops.shopify``, this is written against the documented Admin API shapes (2024-04+
``productCreate(product:)``) and tested with ``httpx.MockTransport``, not a live shop. The token
needs the ``write_products`` scope.
"""

from __future__ import annotations

import html
import re
import time
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from tradeline.catalog.models import Enrichment, SupplierRow
from tradeline.catalog.pipeline import category_label
from tradeline.core.credentials import get_config, get_credential
from tradeline.core.db import connect
from tradeline.core.workspace import Workspace
from tradeline.storeops.shopify import DEFAULT_API_VERSION, ShopifyStore
from tradeline.storeops.store import StoreError

MAX_PER_CALL = 250
METAFIELD_NAMESPACE = "tradeline"

PRODUCT_CREATE = """mutation ProductCreate($product: ProductCreateInput!) {
  productCreate(product: $product) {
    product { id handle variants(first: 1) { nodes { id } } }
    userErrors { field message }
  }
}"""
VARIANTS_UPDATE = """mutation VariantsUpdate($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants) {
    productVariants { id sku }
    userErrors { field message }
  }
}"""

# Tests swap in an httpx.MockTransport here.
_transport: httpx.BaseTransport | None = None


class NotConfigured(Exception):
    """Shopify store domain or access token missing."""


class PublishBusy(Exception):
    """Another publish of the same job is running."""


def shopify_client() -> tuple[ShopifyStore, str]:
    shop = (get_config("shopify_shop") or "").strip()
    token = get_credential("shopify_access_token")
    if not shop or not token:
        raise NotConfigured("Shopify is not connected. Add your store domain (your-store.myshopify.com) and an "
                            "Admin API access token with write_products in Settings.")
    client = httpx.Client(timeout=30, transport=_transport)
    return ShopifyStore(shop, token, DEFAULT_API_VERSION, client=client), shop


# ---- building the product ---------------------------------------------------------------------

_PRICE_KEYS = ("price", "list_price", "unit_price", "sell_price", "net_price", "msrp")
_VENDOR_KEYS = ("brand", "manufacturer", "vendor", "mfr", "make")
_PRICE = re.compile(r"\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?")


def _extra(row: SupplierRow) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in row.extra.splitlines():
        k, sep, v = line.partition(":")
        if sep and v.strip():
            out[k.strip().lower()] = v.strip()
    return out


def price_of(row: SupplierRow) -> str | None:
    """A price column from the feed, as Shopify's decimal string; None if the feed has none."""
    extra = _extra(row)
    for k in _PRICE_KEYS:
        if k in extra and (m := _PRICE.search(extra[k])):
            value = float(m.group(0).replace(",", ""))
            if value > 0:
                return f"{value:.2f}"
    return None


def vendor_of(row: SupplierRow, ws: Workspace) -> str:
    extra = _extra(row)
    return next((extra[k][:255] for k in _VENDOR_KEYS if extra.get(k)), ws.profile.company_name)


def product_input(row: SupplierRow, e: Enrichment, ws: Workspace, status: str) -> dict[str, Any]:
    esc = html.escape
    label = category_label(ws, e.category)
    body = f"<p>{esc(e.description)}</p>"
    if e.bullets:
        body += "<ul>" + "".join(f"<li>{esc(b)}</li>" for b in e.bullets) + "</ul>"
    if e.attributes:
        body += ("<table><tbody>" + "".join(
            f"<tr><th>{esc(a.name.replace('_', ' ').capitalize())}</th><td>{esc(a.value)}</td></tr>"
            for a in e.attributes) + "</tbody></table>")
    tags = [label] + [f"{a.name}:{a.value}"[:255] for a in e.attributes]
    return {
        "title": e.title[:255],
        "descriptionHtml": body,
        "vendor": vendor_of(row, ws),
        "productType": label[:255],
        "tags": tags,
        "status": status.upper(),
        "metafields": [{"namespace": METAFIELD_NAMESPACE, "key": a.name, "type": "single_line_text_field",
                        "value": a.value[:255]} for a in e.attributes],
    }


# ---- publishing ------------------------------------------------------------------------------------

def _gid_number(gid: str) -> str:
    return gid.rsplit("/", 1)[-1]


def _mutate(store: ShopifyStore, query: str, variables: dict[str, Any], root: str) -> dict[str, Any]:
    """One mutation, retried once after a pause if Shopify throttles the request."""
    try:
        return store._mutate(query, variables, root)
    except StoreError as exc:
        if "throttled" not in str(exc).lower() and "HTTP 429" not in str(exc):
            raise
    time.sleep(2)
    return store._mutate(query, variables, root)


def _fatal(exc: Exception) -> bool:
    """Errors that will fail every product the same way (bad token, wrong shop): stop the batch."""
    text = str(exc)
    return isinstance(exc, httpx.HTTPError) or any(f"HTTP {c}" in text for c in (401, 402, 403, 404, 423))


def publish_job(job_id: str, actor: str, *, status: str = "draft", limit: int = 100,
                ws: Workspace) -> dict[str, Any]:
    store, shop = shopify_client()
    limit = max(1, min(limit, MAX_PER_CALL))
    try:
        with connect() as lock:
            got = lock.execute("SELECT pg_try_advisory_xact_lock(hashtext('catalog.publish:' || %s)) AS ok",
                               (job_id,)).fetchone()
            if not got["ok"]:
                raise PublishBusy("A publish of this feed is already running. Try again in a minute.")
            return _publish_locked(store, shop, job_id, actor, status, limit, ws)
    finally:
        store.client.close()


def _publish_locked(store: ShopifyStore, shop: str, job_id: str, actor: str, status: str, limit: int,
                    ws: Workspace) -> dict[str, Any]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, supplier_sku, source, enrichment, shopify_shop, shopify_product_id
               FROM catalog_products WHERE job_id = %s AND status = 'approved' AND enrichment IS NOT NULL
               ORDER BY id""", (job_id,)).fetchall()
    already = [r for r in rows if r["shopify_product_id"] and r["shopify_shop"] == shop]
    todo = [r for r in rows if not (r["shopify_product_id"] and r["shopify_shop"] == shop)]
    batch, remaining = todo[:limit], max(0, len(todo) - limit)

    results: list[dict[str, Any]] = [
        {"product_id": r["id"], "supplier_sku": r["supplier_sku"], "status": "already_published",
         "shopify_product_id": r["shopify_product_id"],
         "admin_url": f"https://{shop}/admin/products/{_gid_number(r['shopify_product_id'])}"}
        for r in already]
    published = failed = 0
    aborted: str | None = None
    for r in batch:
        res: dict[str, Any] = {"product_id": r["id"], "supplier_sku": r["supplier_sku"]}
        results.append(res)
        if aborted:
            res.update(status="failed", error=f"not attempted: {aborted}")
            failed += 1
            continue
        row = SupplierRow.model_validate(r["source"])
        e = Enrichment.model_validate(r["enrichment"])
        try:
            created = _mutate(store, PRODUCT_CREATE, {"product": product_input(row, e, ws, status)},
                              "productCreate")
        except (StoreError, httpx.HTTPError) as exc:
            res.update(status="failed", error=str(exc) or type(exc).__name__)
            failed += 1
            if _fatal(exc):
                aborted = str(exc) or type(exc).__name__
            continue
        product = created["product"]
        with connect() as conn:
            conn.execute(
                """UPDATE catalog_products SET shopify_shop = %s, shopify_product_id = %s,
                       shopify_published_at = now() WHERE id = %s""", (shop, product["id"], r["id"]))
        published += 1
        res.update(status="published", shopify_product_id=product["id"],
                   admin_url=f"https://{shop}/admin/products/{_gid_number(product['id'])}")
        variants = product.get("variants", {}).get("nodes", [])
        if variants:
            variant: dict[str, Any] = {"id": variants[0]["id"], "inventoryItem": {"sku": row.supplier_sku}}
            if price := price_of(row):
                variant["price"] = price
            try:
                _mutate(store, VARIANTS_UPDATE, {"productId": product["id"], "variants": [variant]},
                        "productVariantsBulkUpdate")
            except (StoreError, httpx.HTTPError) as exc:
                res["warning"] = f"created, but the SKU/price was not set: {exc}"
        else:
            res["warning"] = "created, but Shopify returned no variant to set the SKU on"

    summary = {"job_id": job_id, "shop": shop, "status": status, "published": published, "failed": failed,
               "already_published": len(already), "remaining": remaining}
    if published or failed:
        with connect() as conn:
            conn.execute(
                "INSERT INTO audit_log (system, actor, action, detail) VALUES ('catalog', %s, 'shopify.publish', %s)",
                (actor, Jsonb({**summary, "product_ids": [x["product_id"] for x in results
                                                          if x["status"] == "published"]})))
    return {**summary, "results": results}
