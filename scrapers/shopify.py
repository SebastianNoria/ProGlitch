from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

from scrapers.base import PoliteHttpClient, ScrapeAttempt, normalize_product


def _parse_shopify_products(
    store_id: str,
    base_url: str,
    category: str,
    products: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for prod in products:
        handle = prod.get("handle") or ""
        prod_title = prod.get("title") or ""
        prod_url = urljoin(base_url.rstrip("/") + "/", f"products/{handle}") if handle else base_url
        images = prod.get("images") or []
        default_img = images[0].get("src") if images and isinstance(images[0], dict) else None
        variants = prod.get("variants") or []
        for var in variants:
            try:
                price = float(var.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            raw_list = var.get("compare_at_price")
            try:
                list_price = float(raw_list) if raw_list not in (None, "", "0", "0.00") else None
            except (TypeError, ValueError):
                list_price = None
            if list_price is not None and list_price <= price:
                list_price = None

            var_title = var.get("title") or ""
            full_title = (
                f"{prod_title} - {var_title}"
                if var_title and var_title.lower() != "default title"
                else prod_title
            )
            sku = str(var.get("sku") or var.get("id") or prod.get("id"))
            in_stock = bool(var.get("available", True))
            feat_img = var.get("featured_image")
            img_url = feat_img.get("src") if isinstance(feat_img, dict) and feat_img.get("src") else default_img
            var_url = f"{prod_url}?variant={var.get('id')}" if var.get("id") else prod_url

            normalized.append(
                normalize_product(
                    store=store_id,
                    sku=sku,
                    title=full_title,
                    category=category,
                    current_price=price,
                    list_price=list_price,
                    currency="MXN",
                    in_stock=in_stock,
                    url=var_url,
                    image_url=img_url,
                    raw_payload={"product_id": prod.get("id"), "handle": handle, "variant": var},
                )
            )
    return normalized


def scrape_shopify_store(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 40,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Scrapes Page 1 of configured Shopify collections (or /products.json fallback)
    using price-ascending and created-descending strategies.
    """
    store_id = store_cfg["id"]
    base_url = store_cfg["base_url"].rstrip("/")
    collections = store_cfg.get("collections") or [{"name": "general", "handle": "all"}]
    attempts: list[ScrapeAttempt] = []

    if probe_only:
        collections = collections[:1]

    for col in collections:
        cat_name = col["name"]
        handle = col["handle"]
        sorts = ["price-ascending"] if probe_only else ["price-ascending", "created-descending"]

        for sort_by in sorts:
            endpoint = (
                f"{base_url}/products.json"
                if handle == "all"
                else f"{base_url}/collections/{handle}/products.json"
            )
            params = {"limit": page_size, "page": 1, "sort_by": sort_by}
            status, data, ms, err = client.get_json(endpoint, params=params)

            # Fallback to /products.json if collection handle 404s
            if status == 404 and handle != "all":
                endpoint = f"{base_url}/products.json"
                status, data, ms, err = client.get_json(endpoint, params=params)

            if err or not isinstance(data, dict) or "products" not in data:
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="shopify",
                        endpoint=f"{endpoint}?sort_by={sort_by}",
                        http_status=status,
                        ok=False,
                        response_ms=ms,
                        error_message=err or "Missing 'products' key in Shopify JSON",
                    )
                )
                if status in (403, 429):
                    return attempts
                continue

            raw_products = data.get("products") or []
            items = _parse_shopify_products(store_id, base_url, cat_name, raw_products)
            attempts.append(
                ScrapeAttempt(
                    store=store_id,
                    platform="shopify",
                    endpoint=f"{endpoint}?sort_by={sort_by}",
                    http_status=status,
                    ok=True,
                    items=items,
                    response_ms=ms,
                    raw_sample=raw_products[0] if raw_products else None,
                )
            )
    return attempts
