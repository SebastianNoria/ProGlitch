from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from scrapers.base import PoliteHttpClient, ScrapeAttempt, normalize_product, strip_html_compact

HIGH_VALUE_COLLECTION_RE = re.compile(
    r"(reloj|watch|joya|joyer|oro|cadena|anillo|diamante|brazalete|collar|"
    r"iphone|ipad|macbook|mac|airpods|apple|celular|smartphone|tablet|"
    r"laptop|comput|monitor|gaming|consola|pantalla|tv|"
    r"lavadora|secadora|refrigerador|estufa|parrilla|campana|horno|cafetera|electro|"
    r"moto|bici|camara|dron|ecoflow|audio|guitarra|bafle|herramienta|lente)",
    re.IGNORECASE,
)


def _discover_high_value_collections(
    client: PoliteHttpClient,
    base_url: str,
    max_collections: int = 4,
) -> list[dict[str, str]]:
    """
    Auto-discovers real high-value collections via Shopify's public /collections.json
    so we scan targeted high-ticket verticals instead of a single generic page.
    """
    status, data, _, err = client.get_json(f"{base_url}/collections.json", params={"limit": 50})
    if err or not isinstance(data, dict):
        return []
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for col in data.get("collections") or []:
        handle = str(col.get("handle") or "").strip()
        title = str(col.get("title") or "").strip()
        if not handle or handle in seen:
            continue
        if HIGH_VALUE_COLLECTION_RE.search(f"{handle} {title}"):
            seen.add(handle)
            found.append({"name": handle[:24], "handle": handle})
            if len(found) >= max_collections:
                break
    return found


FX_TO_MXN: dict[str, float] = {
    "MXN": 1.0,
    "USD": 19.6,
    "EUR": 21.2,
    "CAD": 14.0,
}


def _detect_shopify_currency(client: PoliteHttpClient, base_url: str) -> tuple[str, float]:
    """
    Checks /cart.js to get the store's true base currency.
    Prevents USD-based Shopify Markets stores (like sierrashop.com.mx) from being misread as MXN.
    """
    status, data, _, err = client.get_json(f"{base_url}/cart.js")
    if not err and status == 200 and isinstance(data, dict):
        cur = str(data.get("currency") or "MXN").upper().strip()
        if cur in FX_TO_MXN:
            return cur, FX_TO_MXN[cur]
    return "MXN", 1.0


def _parse_shopify_products(
    store_id: str,
    base_url: str,
    category: str,
    products: list[dict[str, Any]],
    fx_to_mxn: float = 1.0,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for prod in products:
        handle = prod.get("handle") or ""
        prod_title = prod.get("title") or ""
        prod_url = urljoin(base_url.rstrip("/") + "/", f"products/{handle}") if handle else base_url
        prod_body = strip_html_compact(prod.get("body_html") or "")
        tags_raw = prod.get("tags")
        tags_str = ", ".join(tags_raw) if isinstance(tags_raw, list) else str(tags_raw or "")
        specs_combined = " | ".join(x for x in (prod_body, tags_str[:420]) if x) or None
        images = prod.get("images") or []
        default_img = images[0].get("src") if images and isinstance(images[0], dict) else None
        variants = prod.get("variants") or []
        for var in variants:
            try:
                raw_price = float(var.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if raw_price <= 0:
                continue
            price = round(raw_price * fx_to_mxn, 2)
            raw_list = var.get("compare_at_price")
            try:
                list_price = (
                    round(float(raw_list) * fx_to_mxn, 2)
                    if raw_list not in (None, "", "0", "0.00")
                    else None
                )
            except (TypeError, ValueError):
                list_price = None
            if list_price is not None and list_price <= price:
                list_price = None

            var_title = (var.get("title") or "").strip()
            full_title = (
                f"{prod_title} - {var_title}"
                if var_title and var_title.lower() not in ("default title", "default")
                else prod_title
            )
            sku = str(var.get("sku") or var.get("id") or prod.get("id"))
            in_stock = bool(var.get("available", True))
            feat_img = var.get("featured_image")
            img_url = feat_img.get("src") if isinstance(feat_img, dict) and feat_img.get("src") else default_img

            var_specs = specs_combined
            w_unit = str(var.get("weight_unit") or "").lower()
            try:
                w_val = float(var.get("weight") or 0)
            except (TypeError, ValueError):
                w_val = 0.0
            if w_unit in ("g", "gr", "grams") and 0.6 <= w_val <= 180.0 and w_val not in (100.0,):
                var_specs = f"{specs_combined or ''} | Peso:{w_val}g".strip(" |")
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
                    ean=var.get("barcode"),
                    specs_text=var_specs,
                    raw_payload={"product_id": prod.get("id"), "handle": handle, "variant": var, "fx_to_mxn": fx_to_mxn},
                )
            )
    return normalized


def scrape_shopify_store(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 250,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Max-efficiency Shopify extractor:
      - Auto-detects base currency via /cart.js and normalizes USD/EUR stores to MXN.
      - Uses limit=250 (Shopify's max per request: 6x more SKUs with zero extra requests).
      - Auto-discovers high-value collections via /collections.json when configured with 'all'.
    """
    store_id = store_cfg["id"]
    base_url = store_cfg["base_url"].rstrip("/")
    collections = list(store_cfg.get("collections") or [{"name": "general", "handle": "all"}])
    effective_limit = 20 if probe_only else min(max(page_size, 250), 250)
    explicit_cur = str(store_cfg.get("base_currency") or "").upper().strip()
    detected_cur, detected_fx = _detect_shopify_currency(client, base_url)
    # Trust live /cart.js in the active session first (handles Shopify Markets GeoIP switching USD <-> MXN)
    if detected_cur in FX_TO_MXN and detected_cur != "MXN":
        fx_to_mxn = detected_fx
    elif detected_cur == "MXN":
        fx_to_mxn = 1.0
    elif explicit_cur in FX_TO_MXN:
        fx_to_mxn = FX_TO_MXN[explicit_cur]
    else:
        fx_to_mxn = 1.0
    attempts: list[ScrapeAttempt] = []

    if not probe_only and len(collections) == 1 and collections[0].get("handle") == "all":
        discovered = _discover_high_value_collections(client, base_url, max_collections=4)
        if discovered:
            base_cat = collections[0]["name"]
            collections = [{"name": base_cat, "handle": d["handle"]} for d in discovered]

    if probe_only:
        collections = collections[:1]

    max_pages = 1 if probe_only else int(store_cfg.get("max_pages") or 3)

    for col in collections:
        cat_name = col["name"]
        handle = col["handle"]
        sorts = ["price-ascending"] if probe_only else ["price-ascending", "created-descending"]

        for sort_by in sorts:
            pages_to_scan = max_pages if sort_by == "price-ascending" else 1
            for page in range(1, pages_to_scan + 1):
                endpoint = (
                    f"{base_url}/products.json"
                    if handle == "all"
                    else f"{base_url}/collections/{handle}/products.json"
                )
                params = {"limit": effective_limit, "page": page, "sort_by": sort_by}
                status, data, ms, err = client.get_json(endpoint, params=params)

                if status == 404 and handle != "all" and page == 1:
                    endpoint = f"{base_url}/products.json"
                    status, data, ms, err = client.get_json(endpoint, params=params)

                if err or not isinstance(data, dict) or "products" not in data:
                    if page > 1:
                        break
                    attempts.append(
                        ScrapeAttempt(
                            store=store_id,
                            platform="shopify",
                            endpoint=f"{endpoint}?limit={effective_limit}&page={page}&sort_by={sort_by}",
                            http_status=status,
                            ok=False,
                            response_ms=ms,
                            error_message=err or "Missing 'products' key in Shopify JSON",
                        )
                    )
                    if status in (403, 429):
                        return attempts
                    break

                raw_products = data.get("products") or []
                if not raw_products:
                    break
                items = _parse_shopify_products(store_id, base_url, cat_name, raw_products, fx_to_mxn=fx_to_mxn)
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="shopify",
                        endpoint=f"{endpoint}?limit={effective_limit}&page={page}&sort_by={sort_by}",
                        http_status=status,
                        ok=True,
                        items=items,
                        response_ms=ms,
                        raw_sample=raw_products[0] if raw_products else None,
                    )
                )
                if len(raw_products) < effective_limit:
                    break
    return attempts
