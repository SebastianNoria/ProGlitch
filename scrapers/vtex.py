from __future__ import annotations

from typing import Any
from urllib.parse import quote, urljoin

from scrapers.base import PoliteHttpClient, ScrapeAttempt, normalize_product


def _parse_vtex_products(
    store_id: str,
    base_url: str,
    category: str,
    products: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for prod in products:
        prod_name = prod.get("productName") or prod.get("productTitle") or ""
        link = prod.get("link") or ""
        if link.startswith("/"):
            prod_url = urljoin(base_url.rstrip("/") + "/", link.lstrip("/"))
        elif link.startswith("http"):
            prod_url = link
        else:
            link_text = prod.get("linkText") or ""
            prod_url = f"{base_url.rstrip('/')}/{link_text}/p" if link_text else base_url

        items = prod.get("items") or []
        for sku_obj in items:
            sku_id = str(sku_obj.get("itemId") or sku_obj.get("ean") or prod.get("productId") or "")
            sku_name = sku_obj.get("nameComplete") or sku_obj.get("name") or prod_name
            images = sku_obj.get("images") or []
            img_url = images[0].get("imageUrl") if images and isinstance(images[0], dict) else None

            sellers = sku_obj.get("sellers") or []
            best_offer = None
            for seller in sellers:
                offer = seller.get("commertialOffer") or {}
                price = float(offer.get("Price") or 0)
                if price > 0:
                    if best_offer is None or price < float(best_offer.get("Price") or 1e12):
                        best_offer = offer

            if not best_offer:
                continue

            current_price = float(best_offer.get("Price") or 0)
            if current_price <= 0:
                continue
            list_price_val = float(best_offer.get("ListPrice") or 0)
            list_price = list_price_val if list_price_val > current_price else None
            avail_qty = best_offer.get("AvailableQuantity", 0)
            is_avail = best_offer.get("IsAvailable")
            in_stock = bool(is_avail) if is_avail is not None else (int(avail_qty or 0) > 0)

            normalized.append(
                normalize_product(
                    store=store_id,
                    sku=sku_id,
                    title=sku_name,
                    category=category,
                    current_price=current_price,
                    list_price=list_price,
                    currency="MXN",
                    in_stock=in_stock,
                    url=prod_url,
                    image_url=img_url,
                    raw_payload={
                        "productId": prod.get("productId"),
                        "itemId": sku_id,
                        "commertialOffer": {
                            "Price": current_price,
                            "ListPrice": list_price_val,
                            "AvailableQuantity": avail_qty,
                        },
                    },
                )
            )
    return normalized


def _fetch_intelligent_search(
    client: PoliteHttpClient,
    base_url: str,
    query: str,
    sort_mode: str,
    page_size: int,
) -> tuple[str, int | None, list[dict[str, Any]] | None, int, str | None]:
    sort_map = {
        "price_asc": "price:asc",
        "discount_desc": "discount:desc",
        "newest": "release:desc",
    }
    endpoint = f"{base_url}/api/io/_v/api/intelligent-search/product_search/"
    params = {
        "query": query,
        "count": page_size,
        "page": 1,
        "sort": sort_map[sort_mode],
        "hideUnavailableItems": "true",
    }
    status, data, ms, err = client.get_json(endpoint, params=params)
    if err or not isinstance(data, dict) or "products" not in data:
        return endpoint, status, None, ms, err or "No 'products' key in Intelligent Search JSON"
    return endpoint, status, data.get("products") or [], ms, None


def _fetch_legacy_catalog(
    client: PoliteHttpClient,
    base_url: str,
    query: str,
    sort_mode: str,
    page_size: int,
) -> tuple[str, int | None, list[dict[str, Any]] | None, int, str | None]:
    sort_map = {
        "price_asc": "OrderByPriceASC",
        "discount_desc": "OrderByBestDiscountDESC",
        "newest": "OrderByReleaseDateDESC",
    }
    endpoint = f"{base_url}/api/catalog_system/pub/products/search"
    params = {
        "ft": query,
        "O": sort_map[sort_mode],
        "_from": 0,
        "_to": max(0, page_size - 1),
    }
    status, data, ms, err = client.get_json(endpoint, params=params)
    if err or not isinstance(data, list):
        return endpoint, status, None, ms, err or "Expected JSON list from VTEX Catalog API"
    return endpoint, status, data, ms, None


def scrape_vtex_store(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 50,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Scrapes all configured high-value VTEX categories (up to 50 SKUs/request, VTEX's native max)
    ordered by price_asc, discount_desc, and newest.
    """
    store_id = store_cfg["id"]
    base_url = store_cfg["base_url"].rstrip("/")
    mode = store_cfg.get("vtex_mode", "auto")
    categories = store_cfg.get("categories") or [{"name": "general", "query": "electronica"}]
    page_size = min(max(page_size, 50), 50)
    attempts: list[ScrapeAttempt] = []

    if probe_only:
        categories = categories[:1]

    resolved_mode: str | None = None if mode == "auto" else mode

    for cat in categories:
        cat_name = cat["name"]
        query = cat["query"]
        sorts = ["price_asc"] if probe_only else ["price_asc", "discount_desc", "newest"]

        for sort_mode in sorts:
            raw_products = None
            endpoint = ""
            status = None
            ms = 0
            err = None

            if resolved_mode in (None, "intelligent_search"):
                endpoint, status, raw_products, ms, err = _fetch_intelligent_search(
                    client, base_url, query, sort_mode, page_size
                )
                if raw_products is not None and len(raw_products) > 0:
                    resolved_mode = "intelligent_search"
                elif resolved_mode is None and status not in (403, 429):
                    # Try legacy catalog API as fallback
                    ep2, st2, rp2, ms2, err2 = _fetch_legacy_catalog(
                        client, base_url, query, sort_mode, page_size
                    )
                    if rp2 is not None:
                        endpoint, status, raw_products, ms, err = ep2, st2, rp2, ms2, err2
                        resolved_mode = "legacy_catalog"
            else:
                endpoint, status, raw_products, ms, err = _fetch_legacy_catalog(
                    client, base_url, query, sort_mode, page_size
                )

            if raw_products is None:
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="vtex",
                        endpoint=f"{endpoint}?q={quote(query)}&sort={sort_mode}",
                        http_status=status,
                        ok=False,
                        response_ms=ms,
                        error_message=err,
                    )
                )
                if status in (403, 429):
                    return attempts
                continue

            items = _parse_vtex_products(store_id, base_url, cat_name, raw_products)
            attempts.append(
                ScrapeAttempt(
                    store=store_id,
                    platform="vtex",
                    endpoint=f"{endpoint}?q={quote(query)}&sort={sort_mode}",
                    http_status=status,
                    ok=True,
                    items=items,
                    response_ms=ms,
                    raw_sample=raw_products[0] if raw_products else None,
                )
            )
    return attempts
