from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from scrapers.base import PoliteHttpClient
from scrapers.shopify import FX_TO_MXN, _detect_shopify_currency, _parse_shopify_products

URL_BLOCK_RE = re.compile(r"<url>(.*?)</url>", re.DOTALL | re.IGNORECASE)
LOC_RE = re.compile(r"<loc>\s*(https?://[^<\s]+)\s*</loc>", re.IGNORECASE)
LASTMOD_RE = re.compile(r"<lastmod>\s*([^<\s]+)\s*</lastmod>", re.IGNORECASE)


def _parse_iso_ts(raw: str) -> datetime | None:
    try:
        clean = raw.strip()
        if clean.endswith("Z"):
            clean = clean[:-1] + "+00:00"
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def scan_shopify_sitemap_deltas(
    client: PoliteHttpClient,
    store_cfg: dict[str, Any],
    *,
    window_minutes: int = 45,
    max_delta_products: int = 18,
) -> list[dict[str, Any]]:
    """
    Zero-cost Sitemap <lastmod> Delta Scanner:
    Reads /sitemap_products_1.xml (~0.4s) to detect ANY product across the ENTIRE store catalog
    (even page 80!) modified within the last `window_minutes`, then fetches /products/<handle>.json
    only for those freshly touched SKUs.
    """
    if store_cfg.get("platform") != "shopify":
        return []
    base_url = store_cfg["base_url"].rstrip("/")
    store_id = store_cfg["id"]
    default_cat = ((store_cfg.get("collections") or [{"name": "general"}])[0]).get("name", "general")

    status, xml_text, _, err = client.get_text(f"{base_url}/sitemap_products_1.xml")
    if err or status != 200 or not xml_text or "<urlset" not in xml_text[:600]:
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)
    recent_handles: list[tuple[datetime, str]] = []

    for block in URL_BLOCK_RE.findall(xml_text):
        lm_m = LASTMOD_RE.search(block)
        if not lm_m:
            continue
        dt = _parse_iso_ts(lm_m.group(1))
        if not dt or dt < cutoff:
            continue
        loc_m = LOC_RE.search(block)
        if not loc_m:
            continue
        path = urlparse(loc_m.group(1)).path
        if "/products/" not in path:
            continue
        handle = path.split("/products/")[-1].strip("/")
        if handle:
            recent_handles.append((dt, handle))

    if not recent_handles:
        return []

    recent_handles.sort(key=lambda x: x[0], reverse=True)
    selected_handles = [h for _, h in recent_handles[:max_delta_products]]

    explicit_cur = str(store_cfg.get("base_currency") or "").upper().strip()
    if explicit_cur in FX_TO_MXN:
        fx_to_mxn = FX_TO_MXN[explicit_cur]
    else:
        _, fx_to_mxn = _detect_shopify_currency(client, base_url)

    raw_products: list[dict[str, Any]] = []
    for handle in selected_handles:
        st, pdata, _, perr = client.get_json(f"{base_url}/products/{handle}.json")
        if not perr and st == 200 and isinstance(pdata, dict) and isinstance(pdata.get("product"), dict):
            raw_products.append(pdata["product"])

    if not raw_products:
        return []
    return _parse_shopify_products(store_id, base_url, default_cat, raw_products, fx_to_mxn=fx_to_mxn)
