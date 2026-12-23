from __future__ import annotations

from typing import Any
from urllib.parse import quote, urljoin

from scrapers.base import PoliteHttpClient, ScrapeAttempt, normalize_product


def scrape_costco_mx(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 40,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Scrapes Page 1 of Costco México public OCC REST API across high-value categories
    (Apple, Pantallas, Línea Blanca, Joyería/Relojes, Laptops, Electrodomésticos).
    """
    store_id = store_cfg["id"]
    base_url = store_cfg["base_url"].rstrip("/")
    categories = store_cfg.get("categories") or [{"name": "pantallas", "query": "pantalla"}]
    if probe_only:
        categories = categories[:1]

    attempts: list[ScrapeAttempt] = []
    endpoint = f"{base_url}/rest/v2/mexico/products/search"

    for cat in categories:
        cat_name = cat["name"]
        query = cat["query"]
        sorts = ["price-asc"] if probe_only else ["price-asc", "relevance"]
        for sort_mode in sorts:
            params = {
                "query": query,
                "pageSize": min(page_size, 48),
                "fields": "BASIC",
                "sort": sort_mode,
            }
            status, data, ms, err = client.get_json(endpoint, params=params)
            if err or not isinstance(data, dict) or "products" not in data:
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="costco_occ",
                        endpoint=f"{endpoint}?query={quote(query)}&sort={sort_mode}",
                        http_status=status,
                        ok=False,
                        response_ms=ms,
                        error_message=err or "Missing 'products' in Costco OCC JSON",
                    )
                )
                if status in (403, 429):
                    return attempts
                continue

            items: list[dict[str, Any]] = []
            for p in data.get("products") or []:
                price_obj = p.get("price") or {}
                try:
                    price = float(price_obj.get("value") or 0)
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue
                base_price_obj = p.get("basePrice") or p.get("discountPrice") or {}
                list_price = None
                try:
                    lp = float(base_price_obj.get("value") or 0)
                    if lp > price:
                        list_price = lp
                except (TypeError, ValueError):
                    pass

                stock_obj = p.get("stock") or {}
                stock_status = str(stock_obj.get("stockLevelStatus") or "").lower()
                in_stock = bool(p.get("purchasable", True)) and stock_status != "outofstock"
                rel_url = str(p.get("url") or "")
                full_url = urljoin(base_url + "/", rel_url.lstrip("/")) if rel_url else base_url

                items.append(
                    normalize_product(
                        store=store_id,
                        sku=str(p.get("code") or ""),
                        title=str(p.get("name") or p.get("englishName") or ""),
                        category=cat_name,
                        current_price=price,
                        list_price=list_price,
                        currency=str(price_obj.get("currencyIso") or "MXN"),
                        in_stock=in_stock,
                        url=full_url,
                        image_url=None,
                        raw_payload=p,
                    )
                )

            attempts.append(
                ScrapeAttempt(
                    store=store_id,
                    platform="costco_occ",
                    endpoint=f"{endpoint}?query={quote(query)}&sort={sort_mode}",
                    http_status=status,
                    ok=True,
                    items=items,
                    response_ms=ms,
                )
            )
    return attempts


def scrape_ikea_mx(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 40,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Scrapes Page 1 of IKEA México public search JSON API across furniture, appliances, and home.
    """
    store_id = store_cfg["id"]
    categories = store_cfg.get("categories") or [{"name": "hogar", "query": "sofa"}]
    if probe_only:
        categories = categories[:1]

    attempts: list[ScrapeAttempt] = []
    endpoint = "https://sik.search.blue.cdtapps.com/mx/es/search-result-page"

    for cat in categories:
        cat_name = cat["name"]
        query = cat["query"]
        sorts = ["PRICE_LOW_TO_HIGH"] if probe_only else ["PRICE_LOW_TO_HIGH", "NEWEST"]
        for sort_mode in sorts:
            params = {
                "q": query,
                "size": min(page_size, 48),
                "c": "sr",
                "sort": sort_mode,
            }
            status, data, ms, err = client.get_json(endpoint, params=params)
            if err or not isinstance(data, dict):
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="ikea_search",
                        endpoint=f"{endpoint}?q={quote(query)}&sort={sort_mode}",
                        http_status=status,
                        ok=False,
                        response_ms=ms,
                        error_message=err or "Invalid IKEA JSON",
                    )
                )
                continue

            raw_items = (
                data.get("searchResultPage", {})
                .get("products", {})
                .get("main", {})
                .get("items", [])
            )
            items: list[dict[str, Any]] = []
            for entry in raw_items:
                p = entry.get("product") or {}
                sp = p.get("salesPrice") or {}
                try:
                    price = float(sp.get("numeral") or 0)
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue
                prev = sp.get("previous") or {}
                list_price = None
                try:
                    lp = float(prev.get("numeral") or 0)
                    if lp > price:
                        list_price = lp
                except (TypeError, ValueError):
                    pass

                name = f"{p.get('name', '')} {p.get('typeName', '')}".strip()
                items.append(
                    normalize_product(
                        store=store_id,
                        sku=str(p.get("id") or p.get("itemNoGlobal") or ""),
                        title=name,
                        category=cat_name,
                        current_price=price,
                        list_price=list_price,
                        currency=str(sp.get("currencyCode") or "MXN"),
                        in_stock=bool(p.get("onlineSellable", True)),
                        url=str(p.get("pipUrl") or "https://www.ikea.com/mx/es/"),
                        image_url=p.get("mainImageUrl"),
                        raw_payload=p,
                    )
                )

            attempts.append(
                ScrapeAttempt(
                    store=store_id,
                    platform="ikea_search",
                    endpoint=f"{endpoint}?q={quote(query)}&sort={sort_mode}",
                    http_status=status,
                    ok=True,
                    items=items,
                    response_ms=ms,
                )
            )
    return attempts
