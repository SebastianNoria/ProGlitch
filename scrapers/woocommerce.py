from __future__ import annotations

from html import unescape
from typing import Any

from scrapers.base import PoliteHttpClient, ScrapeAttempt, normalize_product


def _parse_wc_price(raw_val: Any, minor_unit: int = 2) -> float:
    if raw_val in (None, "", "0"):
        return 0.0
    try:
        val = float(raw_val)
    except (TypeError, ValueError):
        return 0.0
    if minor_unit > 0:
        return round(val / (10**minor_unit), 2)
    return round(val, 2)


def _parse_woocommerce_products(
    store_id: str,
    category: str,
    products: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for prod in products:
        prices = prod.get("prices") or {}
        minor_unit = int(prices.get("currency_minor_unit", 2) or 2)
        currency = str(prices.get("currency_code") or "MXN").upper()
        if currency not in ("MXN", ""):
            continue

        current_price = _parse_wc_price(prices.get("price"), minor_unit)
        if current_price <= 0:
            current_price = _parse_wc_price(prices.get("sale_price"), minor_unit)
        if current_price <= 0:
            continue

        regular_price = _parse_wc_price(prices.get("regular_price"), minor_unit)
        list_price = regular_price if regular_price > current_price else None

        sku = str(prod.get("sku") or prod.get("id") or "")
        if not sku:
            continue
        title = unescape(str(prod.get("name") or "")).strip()
        url = str(prod.get("permalink") or "")
        images = prod.get("images") or []
        img_url = images[0].get("src") if images and isinstance(images[0], dict) else None
        in_stock = bool(prod.get("is_in_stock", True))

        normalized.append(
            normalize_product(
                store=store_id,
                sku=sku,
                title=title,
                category=category,
                current_price=current_price,
                list_price=list_price,
                currency="MXN",
                in_stock=in_stock,
                url=url,
                image_url=img_url,
                raw_payload={
                    "id": prod.get("id"),
                    "sku": sku,
                    "prices": prices,
                    "is_in_stock": in_stock,
                },
            )
        )
    return normalized


def scrape_woocommerce_store(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 100,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Scrapes WooCommerce public Store API (/wp-json/wc/store/v1/products).
    Uses on_sale=true + orderby=price/date and deep pagination (up to 3 pages)
    plus price-band slicing to skip cheap accessories.
    """
    store_id = store_cfg["id"]
    base_url = store_cfg["base_url"].rstrip("/")
    category = store_cfg.get("category") or "general"
    max_pages = 1 if probe_only else int(store_cfg.get("max_pages") or 2)
    per_page = 20 if probe_only else min(max(page_size, 50), 100)
    endpoint = f"{base_url}/wp-json/wc/store/v1/products"

    query_plans: list[dict[str, Any]] = [
        {"per_page": per_page, "orderby": "price", "order": "asc", "on_sale": "true"},
        {"per_page": per_page, "orderby": "date", "order": "desc"},
    ]
    if not probe_only:
        # Band anti-accesorios: productos entre $500 y $15,000 MXN en oferta o ordenados por precio
        query_plans.append(
            {
                "per_page": per_page,
                "orderby": "price",
                "order": "asc",
                "min_price": 50000,   # $500 MXN in minor units (centavos)
                "max_price": 1500000, # $15,000 MXN
            }
        )

    attempts: list[ScrapeAttempt] = []
    for plan in query_plans:
        pages_to_run = 1 if probe_only else max_pages
        for page in range(1, pages_to_run + 1):
            params = {**plan, "page": page}
            status, data, ms, err = client.get_json(endpoint, params=params)
            if err or not isinstance(data, list):
                # Some WooCommerce stores reject min_price or on_sale; don't fail whole store if page>1
                if page == 1 and plan == query_plans[0]:
                    attempts.append(
                        ScrapeAttempt(
                            store=store_id,
                            platform="woocommerce",
                            endpoint=f"{endpoint}?page={page}",
                            http_status=status,
                            ok=False,
                            response_ms=ms,
                            error_message=err or "Invalid WooCommerce Store API response",
                        )
                    )
                    if status in (403, 429):
                        return attempts
                break

            items = _parse_woocommerce_products(store_id, category, data)
            attempts.append(
                ScrapeAttempt(
                    store=store_id,
                    platform="woocommerce",
                    endpoint=f"{endpoint}?orderby={plan.get('orderby')}&page={page}",
                    http_status=status,
                    ok=True,
                    items=items,
                    response_ms=ms,
                    raw_sample=data[0] if data else None,
                )
            )
            if len(data) < per_page:
                break
    return attempts
