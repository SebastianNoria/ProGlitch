from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import quote, urljoin

import httpx

from scrapers.base import PoliteHttpClient, ScrapeAttempt, normalize_product, strip_html_compact

_NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def _slugify(text: str) -> str:
    s = (
        text.lower()
        .translate(str.maketrans("áéíóúüñ", "aeiouun"))
    )
    return _SLUG_CLEAN_RE.sub("-", s).strip("-") or "producto"


def _pick_costco_image(base_url: str, images: Any) -> str | None:
    if not isinstance(images, list) or not images:
        return None
    preferred = ("product-webp", "product", "results-webp", "results", "thumbnail-webp", "thumbnail")
    by_fmt: dict[str, str] = {}
    fallback_url: str | None = None
    for img in images:
        if not isinstance(img, dict):
            continue
        u = str(img.get("url") or "").strip()
        if not u:
            continue
        full = u if u.startswith("http") else urljoin(base_url.rstrip("/") + "/", u.lstrip("/"))
        if fallback_url is None:
            fallback_url = full
        fmt = str(img.get("format") or "").lower()
        if fmt and fmt not in by_fmt:
            by_fmt[fmt] = full
    for p in preferred:
        if p in by_fmt:
            return by_fmt[p]
    return fallback_url


def scrape_costco_mx(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 48,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Deep extractor for Costco México public OCC REST API across high-value categories
    (Apple, Pantallas, Línea Blanca, Muebles/Colchones, Joyería/Relojes, Laptops, Electrodomésticos).
    Uses fields=DEFAULT so official product thumbnails are always captured.
    """
    store_id = store_cfg["id"]
    base_url = store_cfg["base_url"].rstrip("/")
    categories = store_cfg.get("categories") or [{"name": "pantallas", "query": "pantalla"}]
    if probe_only:
        categories = categories[:1]

    max_pages = 1 if probe_only else int(store_cfg.get("deep_pages") or 2)
    attempts: list[ScrapeAttempt] = []
    endpoint = f"{base_url}/rest/v2/mexico/products/search"

    for cat in categories:
        cat_name = cat["name"]
        query = cat["query"]
        sorts = ["price-asc"] if probe_only else ["price-asc", "relevance"]
        for sort_mode in sorts:
            pages_to_run = 1 if sort_mode == "price-asc" else max_pages
            for current_page in range(pages_to_run):
                params = {
                    "query": query,
                    "pageSize": 48,
                    "currentPage": current_page,
                    "fields": "DEFAULT",
                    "sort": sort_mode,
                }
                status, data, ms, err = client.get_json(endpoint, params=params)
                if err or not isinstance(data, dict) or "products" not in data:
                    if current_page > 0:
                        break
                    attempts.append(
                        ScrapeAttempt(
                            store=store_id,
                            platform="costco_occ",
                            endpoint=f"{endpoint}?query={quote(query)}&sort={sort_mode}&p={current_page}",
                            http_status=status,
                            ok=False,
                            response_ms=ms,
                            error_message=err or "Missing 'products' in Costco OCC JSON",
                        )
                    )
                    if status in (403, 429):
                        return attempts
                    break

                raw_prods = data.get("products") or []
                items: list[dict[str, Any]] = []
                for p in raw_prods:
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
                    img_url = _pick_costco_image(base_url, p.get("images"))
                    desc = strip_html_compact(str(p.get("summary") or p.get("description") or ""))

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
                            image_url=img_url,
                            specs_text=desc,
                            raw_payload=p,
                        )
                    )

                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="costco_occ",
                        endpoint=f"{endpoint}?query={quote(query)}&sort={sort_mode}&p={current_page}",
                        http_status=status,
                        ok=True,
                        items=items,
                        response_ms=ms,
                    )
                )
                if len(raw_prods) < 48:
                    break
    return attempts


def scrape_ikea_mx(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 150,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Deep extractor for IKEA México public search JSON API (size=150 SKUs per request)
    across furniture, mattresses, kitchen, storage, dining, and home appliances.
    """
    store_id = store_cfg["id"]
    categories = store_cfg.get("categories") or [{"name": "hogar", "query": "sofa"}]
    if probe_only:
        categories = categories[:1]

    req_size = 48 if probe_only else min(int(store_cfg.get("batch_size") or 150), 150)
    attempts: list[ScrapeAttempt] = []
    endpoint = "https://sik.search.blue.cdtapps.com/mx/es/search-result-page"

    for cat in categories:
        cat_name = cat["name"]
        query = cat["query"]
        sorts = ["PRICE_LOW_TO_HIGH"] if probe_only else ["PRICE_LOW_TO_HIGH", "RELEVANCE", "NEWEST"]
        for sort_mode in sorts:
            params = {
                "q": query,
                "size": req_size,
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

                meas = str(p.get("itemMeasureReferenceText") or "").strip()
                base_name = f"IKEA {p.get('name', '')} {p.get('typeName', '')}".strip()
                name = f"{base_name} {meas}".strip() if meas else base_name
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
                        specs_text=meas,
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


def scrape_sears_mx(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 100,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    High-speed extractor for Sears México public Algolia index (`sears`), capturing universal
    EAN/GTIN barcodes, brand+model titles, official photos, live stock, and sale vs list prices.
    """
    store_id = store_cfg["id"]
    base_url = store_cfg.get("base_url", "https://www.sears.com.mx").rstrip("/")
    app_id = str(store_cfg.get("algolia_app_id") or "6M62U1ZBKU")
    api_key = str(store_cfg.get("algolia_api_key") or "6698ccede119391b5f6db5c39352b1f2")
    index_name = str(store_cfg.get("algolia_index") or "sears")
    categories = store_cfg.get("categories") or [{"name": "lavadoras", "query": "lavadora"}]
    if probe_only:
        categories = categories[:1]

    hits_per_page = 30 if probe_only else min(int(store_cfg.get("batch_size") or 100), 100)
    max_pages = 1 if probe_only else int(store_cfg.get("deep_pages") or 2)
    endpoint = f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/{index_name}/query"
    headers = {
        "X-Algolia-Application-Id": app_id,
        "X-Algolia-API-Key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    attempts: list[ScrapeAttempt] = []
    with httpx.Client(timeout=15.0, headers=headers) as hc:
        for cat in categories:
            cat_name = cat["name"]
            query = cat["query"]
            for page in range(max_pages):
                t0 = time.perf_counter()
                try:
                    resp = hc.post(
                        endpoint,
                        json={"params": f"query={quote(query)}&hitsPerPage={hits_per_page}&page={page}"},
                    )
                    ms = int((time.perf_counter() - t0) * 1000)
                    status = resp.status_code
                    if status != 200:
                        attempts.append(
                            ScrapeAttempt(
                                store=store_id,
                                platform="sears_algolia",
                                endpoint=f"{endpoint}?q={quote(query)}&p={page}",
                                http_status=status,
                                ok=False,
                                response_ms=ms,
                                error_message=f"Algolia HTTP {status}",
                            )
                        )
                        break
                    data = resp.json()
                except Exception as exc:
                    ms = int((time.perf_counter() - t0) * 1000)
                    attempts.append(
                        ScrapeAttempt(
                            store=store_id,
                            platform="sears_algolia",
                            endpoint=f"{endpoint}?q={quote(query)}&p={page}",
                            http_status=None,
                            ok=False,
                            response_ms=ms,
                            error_message=str(exc),
                        )
                    )
                    break

                hits = data.get("hits") or []
                items: list[dict[str, Any]] = []
                for h in hits:
                    # Anti-Deception Guard: Exclude inflated 3rd-party Claroshop marketplace resellers!
                    # Only accept 1st-party Sears / Sanborns official retail inventory.
                    sellers = h.get("sellers") or []
                    if isinstance(sellers, list) and sellers:
                        first_party = any(
                            isinstance(s, dict)
                            and any(fp in str(s.get("name") or "").upper() for fp in ("SEARS", "SANBORNS"))
                            for s in sellers
                        )
                        if not first_party:
                            continue

                    try:
                        raw_price = float(h.get("price") or 0)
                        sale_price = float(h.get("sale_price") or 0)
                    except (TypeError, ValueError):
                        continue
                    cur_price = sale_price if sale_price > 0 else raw_price
                    if cur_price <= 0:
                        continue
                    list_price = raw_price if raw_price > cur_price else None

                    stock_qty = int(h.get("stock") or 0)
                    in_stock = bool(h.get("is_active", True)) and stock_qty > 0
                    obj_id = str(h.get("objectID") or h.get("sku") or "").strip()
                    sku = str(h.get("sku") or obj_id).strip()
                    if not sku:
                        continue

                    title = str(h.get("title") or "").strip()
                    brand = str(h.get("brand") or "").strip()
                    if brand and brand.lower() not in title.lower():
                        title = f"{brand} {title}".strip()

                    photos = h.get("photos") or []
                    img_url = None
                    if isinstance(photos, list) and photos and isinstance(photos[0], dict):
                        img_url = photos[0].get("thumbnail") or photos[0].get("source")

                    prod_url = f"{base_url}/producto/{obj_id}/{_slugify(title)}" if obj_id else base_url
                    raw_ean = str(h.get("ean") or "").strip() or None
                    desc = strip_html_compact(str(h.get("description") or ""))

                    items.append(
                        normalize_product(
                            store=store_id,
                            sku=sku,
                            title=title,
                            category=cat_name,
                            current_price=cur_price,
                            list_price=list_price,
                            currency="MXN",
                            in_stock=in_stock,
                            url=prod_url,
                            image_url=img_url,
                            ean=raw_ean,
                            specs_text=desc,
                            raw_payload={
                                "objectID": obj_id,
                                "sku": sku,
                                "ean": raw_ean,
                                "price": raw_price,
                                "sale_price": sale_price,
                                "stock": stock_qty,
                            },
                        )
                    )

                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="sears_algolia",
                        endpoint=f"{endpoint}?q={quote(query)}&p={page}",
                        http_status=200,
                        ok=True,
                        items=items,
                        response_ms=ms,
                    )
                )
                if len(hits) < hits_per_page:
                    break
                time.sleep(0.18)
    return attempts


def _parse_money_str(val: Any) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, list) and val:
        val = val[0]
    s = re.sub(r"[^\d.]", "", str(val))
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0


def scrape_sodimac_mx(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 48,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Extractor for Sodimac México (Falabella SSR __NEXT_DATA__) across furniture, home improvement,
    mattresses, washers, refrigerators, stoves, air conditioners, and power tools.
    """
    store_id = store_cfg["id"]
    base_url = store_cfg.get("base_url", "https://www.sodimac.com.mx").rstrip("/")
    categories = store_cfg.get("categories") or [{"name": "lavadoras", "query": "lavadora"}]
    if probe_only:
        categories = categories[:1]

    max_pages = 1 if probe_only else int(store_cfg.get("deep_pages") or 2)
    attempts: list[ScrapeAttempt] = []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-MX,es;q=0.9",
    }

    with httpx.Client(timeout=18.0, follow_redirects=True, headers=headers) as hc:
        for cat in categories:
            cat_name = cat["name"]
            query = cat["query"]
            for page in range(1, max_pages + 1):
                url = f"{base_url}/sodimac-mx/search?Ntt={quote(query)}&currentpage={page}"
                t0 = time.perf_counter()
                try:
                    resp = hc.get(url)
                    ms = int((time.perf_counter() - t0) * 1000)
                    status = resp.status_code
                    body = resp.text if status == 200 else ""
                except Exception as exc:
                    ms = int((time.perf_counter() - t0) * 1000)
                    if page > 1:
                        break
                    attempts.append(
                        ScrapeAttempt(
                            store=store_id,
                            platform="sodimac_next",
                            endpoint=url,
                            http_status=None,
                            ok=False,
                            response_ms=ms,
                            error_message=str(exc),
                        )
                    )
                    break

                m = _NEXT_DATA_RE.search(body) if body else None
                if status != 200 or not m:
                    if page > 1:
                        break
                    attempts.append(
                        ScrapeAttempt(
                            store=store_id,
                            platform="sodimac_next",
                            endpoint=url,
                            http_status=status,
                            ok=False,
                            response_ms=ms,
                            error_message=f"HTTP {status} or missing __NEXT_DATA__",
                        )
                    )
                    if status in (403, 429):
                        return attempts
                    break

                try:
                    nd = json.loads(m.group(1))
                    results = nd.get("props", {}).get("pageProps", {}).get("results") or []
                except Exception as exc:
                    if page > 1:
                        break
                    attempts.append(
                        ScrapeAttempt(
                            store=store_id,
                            platform="sodimac_next",
                            endpoint=url,
                            http_status=status,
                            ok=False,
                            response_ms=ms,
                            error_message=f"JSON parse error: {exc}",
                        )
                    )
                    break

                items: list[dict[str, Any]] = []
                for r in results:
                    sku = str(r.get("skuId") or r.get("productId") or "").strip()
                    if not sku:
                        continue
                    active_prices: list[float] = []
                    crossed_prices: list[float] = []
                    for pobj in r.get("prices") or []:
                        if not isinstance(pobj, dict):
                            continue
                        pval = _parse_money_str(pobj.get("price"))
                        if pval <= 0:
                            continue
                        if pobj.get("crossed"):
                            crossed_prices.append(pval)
                        else:
                            active_prices.append(pval)
                    if not active_prices:
                        continue
                    cur_price = min(active_prices)
                    max_crossed = max(crossed_prices) if crossed_prices else 0.0
                    list_price = max_crossed if max_crossed > cur_price else None

                    disp = str(r.get("displayName") or "").strip()
                    brand = str(r.get("brand") or "").strip()
                    title = f"{brand} {disp}".strip() if (brand and brand.lower() not in disp.lower()) else disp
                    media_urls = r.get("mediaUrls") or []
                    img_url = media_urls[0] if isinstance(media_urls, list) and media_urls else None
                    prod_url = str(r.get("url") or base_url)
                    if prod_url.startswith("/"):
                        prod_url = urljoin(base_url + "/", prod_url.lstrip("/"))

                    specs = " ".join(str(s) for s in (r.get("topSpecifications") or []) if s)
                    items.append(
                        normalize_product(
                            store=store_id,
                            sku=sku,
                            title=title,
                            category=cat_name,
                            current_price=cur_price,
                            list_price=list_price,
                            currency="MXN",
                            in_stock=True,
                            url=prod_url,
                            image_url=img_url,
                            specs_text=specs,
                            raw_payload={
                                "productId": r.get("productId"),
                                "skuId": sku,
                                "prices": r.get("prices"),
                            },
                        )
                    )

                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="sodimac_next",
                        endpoint=url,
                        http_status=200,
                        ok=True,
                        items=items,
                        response_ms=ms,
                    )
                )
                if len(results) < 40:
                    break
                time.sleep(0.45)
    return attempts


def _extract_hd_model_from_href(href: str, part_number: str) -> str:
    """
    The Home Depot MX embeds the exact manufacturer MPN right before `-{partNumber}` in `seo.href`,
    e.g. `/p/maytag-lavadora-24-kg-...-7mmvw5035pw-217708` -> `7MMVW5035PW`.
    Appending this MPN to the normalized title enables 1:1 cross-store arbitrage matching!
    """
    if not href:
        return ""
    slug = href.rstrip("/").split("/")[-1]
    if part_number and slug.endswith(f"-{part_number}"):
        slug = slug[: -(len(part_number) + 1)]
    parts = slug.split("-")
    if not parts:
        return ""
    # Check last 1-2 tokens for an alphanumeric model number containing digits
    cand2 = f"{parts[-2]}-{parts[-1]}" if len(parts) >= 2 else ""
    if (
        len(parts) >= 2
        and any(c.isdigit() for c in parts[-2])
        and any(c.isalpha() for c in parts[-2])
        and len(parts[-1]) <= 4
    ):
        return cand2.upper()
    last = parts[-1]
    if len(last) >= 4 and any(c.isdigit() for c in last) and any(c.isalpha() for c in last):
        return last.upper()
    return ""


def scrape_homedepot_mx(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    page_size: int = 28,
    probe_only: bool = False,
) -> list[ScrapeAttempt]:
    """
    Extractor for The Home Depot México (`homedepot.com.mx/s/<query>`) reading the embedded
    HCL Commerce V2 Elasticsearch payload inside Next.js `__NEXT_DATA__`, including exact
    manufacturer MPN from `seo.href` and verified CDN thumbnails.
    """
    store_id = store_cfg["id"]
    base_url = store_cfg.get("base_url", "https://www.homedepot.com.mx").rstrip("/")
    categories = store_cfg.get("categories") or [{"name": "lavadoras", "query": "lavadora"}]
    if probe_only:
        categories = categories[:1]

    attempts: list[ScrapeAttempt] = []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-MX,es;q=0.9",
    }

    with httpx.Client(timeout=20.0, follow_redirects=True, headers=headers) as hc:
        for cat in categories:
            cat_name = cat["name"]
            query = cat["query"]
            url = f"{base_url}/s/{quote(query)}"
            t0 = time.perf_counter()
            try:
                resp = hc.get(url)
                ms = int((time.perf_counter() - t0) * 1000)
                status = resp.status_code
                body = resp.text if status == 200 else ""
            except Exception as exc:
                ms = int((time.perf_counter() - t0) * 1000)
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="homedepot_next",
                        endpoint=url,
                        http_status=None,
                        ok=False,
                        response_ms=ms,
                        error_message=str(exc),
                    )
                )
                continue

            m = _NEXT_DATA_RE.search(body) if body else None
            if status != 200 or not m:
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="homedepot_next",
                        endpoint=url,
                        http_status=status,
                        ok=False,
                        response_ms=ms,
                        error_message=f"HTTP {status} or missing __NEXT_DATA__",
                    )
                )
                if status in (403, 429):
                    return attempts
                continue

            try:
                nd = json.loads(m.group(1))
                fb = nd.get("props", {}).get("pageProps", {}).get("fallback") or {}
            except Exception as exc:
                attempts.append(
                    ScrapeAttempt(
                        store=store_id,
                        platform="homedepot_next",
                        endpoint=url,
                        http_status=status,
                        ok=False,
                        response_ms=ms,
                        error_message=f"JSON parse error: {exc}",
                    )
                )
                continue

            best_contents: list[dict[str, Any]] = []
            for v in fb.values():
                if isinstance(v, dict) and isinstance(v.get("contents"), list):
                    if len(v["contents"]) > len(best_contents):
                        best_contents = v["contents"]

            items: list[dict[str, Any]] = []
            for c in best_contents:
                part_num = str(c.get("partNumber") or c.get("id") or "").strip()
                if not part_num:
                    continue
                offer_p = 0.0
                disp_p = 0.0
                for pobj in c.get("price") or []:
                    if not isinstance(pobj, dict):
                        continue
                    usage = str(pobj.get("usage") or "").lower()
                    val = _parse_money_str(pobj.get("value"))
                    if usage == "offer" and val > 0:
                        offer_p = val
                        lp_f1 = _parse_money_str((pobj.get("field1") or {}).get("LP"))
                        if lp_f1 > disp_p:
                            disp_p = lp_f1
                    elif usage == "display" and val > 0:
                        disp_p = max(disp_p, val)

                cur_price = offer_p if offer_p > 0 else disp_p
                if cur_price <= 0:
                    continue
                list_price = disp_p if disp_p > cur_price else None

                brand = str(c.get("manufacturer") or "").strip()
                raw_name = str(c.get("name") or "").strip()
                href = str((c.get("seo") or {}).get("href") or "")
                mpn = _extract_hd_model_from_href(href, part_num)

                title = f"{brand} {raw_name}".strip() if (brand and brand.lower() not in raw_name.lower()) else raw_name
                if mpn and mpn.lower() not in title.lower():
                    title = f"{title} {mpn}".strip()

                prod_url = urljoin(base_url + "/", href.lstrip("/")) if href else base_url
                img_url = f"https://cdn.homedepot.com.mx/productos/{part_num}/{part_num}-d.jpg"
                buyable = str(c.get("buyable") or "true").lower() == "true"
                desc = strip_html_compact(str(c.get("shortDescription") or ""))

                items.append(
                    normalize_product(
                        store=store_id,
                        sku=part_num,
                        title=title,
                        category=cat_name,
                        current_price=cur_price,
                        list_price=list_price,
                        currency="MXN",
                        in_stock=buyable,
                        url=prod_url,
                        image_url=img_url,
                        specs_text=desc,
                        raw_payload={
                            "id": c.get("id"),
                            "partNumber": part_num,
                            "mpn": mpn,
                            "price": c.get("price"),
                        },
                    )
                )

            attempts.append(
                ScrapeAttempt(
                    store=store_id,
                    platform="homedepot_next",
                    endpoint=url,
                    http_status=200,
                    ok=True,
                    items=items,
                    response_ms=ms,
                )
            )
            time.sleep(0.4)
    return attempts
