from __future__ import annotations

from typing import Any
from urllib.parse import quote, urljoin

from scrapers.base import PoliteHttpClient, ScrapeAttempt, normalize_product, strip_html_compact


def _parse_vtex_products(
    store_id: str,
    base_url: str,
    category: str,
    products: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for prod in products:
        prod_name = prod.get("productName") or prod.get("productTitle") or ""
        prod_desc = strip_html_compact(prod.get("description") or prod.get("metaTagDescription") or "")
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
            raw_ean = sku_obj.get("ean")
            if not raw_ean:
                refs = sku_obj.get("referenceId") or []
                if isinstance(refs, list) and refs and isinstance(refs[0], dict):
                    raw_ean = refs[0].get("Value")
            sku_id = str(sku_obj.get("itemId") or raw_ean or prod.get("productId") or "")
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
                    ean=raw_ean,
                    specs_text=prod_desc,
                    raw_payload={
                        "productId": prod.get("productId"),
                        "itemId": sku_id,
                        "ean": raw_ean,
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
    page: int = 1,
    price_range: tuple[int, int] | None = None,
) -> tuple[str, int | None, list[dict[str, Any]] | None, int, str | None]:
    sort_map = {
        "price_asc": "price:asc",
        "price_band_mid": "price:asc",
        "price_band_high": "price:asc",
        "price_band_pro": "price:asc",
        "discount_desc": "discount:desc",
        "newest": "release:desc",
    }
    endpoint = f"{base_url}/api/io/_v/api/intelligent-search/product_search/"
    params: dict[str, Any] = {
        "query": query,
        "count": page_size,
        "page": page,
        "sort": sort_map.get(sort_mode, "price:asc"),
        "hideUnavailableItems": "true",
    }
    if price_range:
        params["priceRange"] = f"{price_range[0]}:{price_range[1]}"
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
    page: int = 1,
    price_range: tuple[int, int] | None = None,
) -> tuple[str, int | None, list[dict[str, Any]] | None, int, str | None]:
    sort_map = {
        "price_asc": "OrderByPriceASC",
        "price_band_mid": "OrderByPriceASC",
        "price_band_high": "OrderByPriceASC",
        "price_band_pro": "OrderByPriceASC",
        "discount_desc": "OrderByBestDiscountDESC",
        "newest": "OrderByReleaseDateDESC",
    }
    endpoint = f"{base_url}/api/catalog_system/pub/products/search"
    offset = (page - 1) * page_size
    params: dict[str, Any] = {
        "ft": query,
        "O": sort_map.get(sort_mode, "OrderByPriceASC"),
        "_from": offset,
        "_to": offset + max(0, page_size - 1),
    }
    if price_range:
        params["fq"] = f"P:[{price_range[0]} TO {price_range[1]}]"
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
    Deep-slicing VTEX extractor (50 SKUs/req, VTEX native max):
      - price_asc: cheapest items overall
      - price_band_mid ($600-$9,000 MXN): skips cheap accessories/cables
      - price_band_high ($9,001-$18,000 MXN) & price_band_pro ($18,001-$45,000 MXN) when deep_home=True:
        captures full catalogs of 18kg-26kg washers, duplex refrigerators, stoves, salas, and 65"-85" TVs!
      - discount_desc (multi-page): highest store discounts
      - newest: newly uploaded SKUs with potential decimal/typo errors
    """
    store_id = store_cfg["id"]
    base_url = store_cfg["base_url"].rstrip("/")
    mode = store_cfg.get("vtex_mode", "auto")
    categories = store_cfg.get("categories") or [{"name": "general", "query": "electronica"}]
    page_size = min(max(page_size, 50), 50)
    deep_pages = 1 if probe_only else int(store_cfg.get("deep_pages") or 2)
    deep_home = bool(store_cfg.get("deep_home", False)) and not probe_only
    attempts: list[ScrapeAttempt] = []

    if probe_only:
        categories = categories[:1]

    resolved_mode: str | None = None if mode == "auto" else mode
    band_ranges: dict[str, tuple[int, int]] = {
        "price_band_mid": (600, 9000),
        "price_band_high": (9001, 18000),
        "price_band_pro": (18001, 45000),
    }

    for cat in categories:
        cat_name = cat["name"]
        query = cat["query"]
        if probe_only:
            sorts = ["price_asc"]
        elif deep_home:
            sorts = ["price_asc", "price_band_mid", "price_band_high", "price_band_pro", "discount_desc", "newest"]
        else:
            sorts = ["price_asc", "price_band_mid", "discount_desc", "newest"]

        for sort_mode in sorts:
            price_range = band_ranges.get(sort_mode)
            pages_for_sort = deep_pages if sort_mode in ("discount_desc", "price_band_mid", "price_band_high") else 1

            for page in range(1, pages_for_sort + 1):
                raw_products = None
                endpoint = ""
                status = None
                ms = 0
                err = None

                if resolved_mode in (None, "intelligent_search"):
                    endpoint, status, raw_products, ms, err = _fetch_intelligent_search(
                        client, base_url, query, sort_mode, page_size, page=page, price_range=price_range
                    )
                    if raw_products is not None and len(raw_products) > 0:
                        resolved_mode = "intelligent_search"
                    elif resolved_mode is None and page == 1 and status not in (403, 429):
                        ep2, st2, rp2, ms2, err2 = _fetch_legacy_catalog(
                            client, base_url, query, sort_mode, page_size, page=page, price_range=price_range
                        )
                        if rp2 is not None:
                            endpoint, status, raw_products, ms, err = ep2, st2, rp2, ms2, err2
                            resolved_mode = "legacy_catalog"
                else:
                    endpoint, status, raw_products, ms, err = _fetch_legacy_catalog(
                        client, base_url, query, sort_mode, page_size, page=page, price_range=price_range
                    )

                if raw_products is None:
                    # Don't fail the store if optional price_band_mid or page>1 isn't supported
                    if page > 1 or sort_mode == "price_band_mid":
                        break
                    attempts.append(
                        ScrapeAttempt(
                            store=store_id,
                            platform="vtex",
                            endpoint=f"{endpoint}?q={quote(query)}&sort={sort_mode}&p={page}",
                            http_status=status,
                            ok=False,
                            response_ms=ms,
                            error_message=err,
                        )
                    )
                    if status in (403, 429):
                        return attempts
                    break

                items = _parse_vtex_products(store_id, base_url, cat_name, raw_products)
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="vtex",
                        endpoint=f"{endpoint}?q={quote(query)}&sort={sort_mode}&p={page}",
                        http_status=status,
                        ok=True,
                        items=items,
                        response_ms=ms,
                        raw_sample=raw_products[0] if raw_products else None,
                    )
                )
                if len(raw_products) < page_size:
                    break
    return attempts
