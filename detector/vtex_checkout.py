from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urlparse

from curl_cffi import requests as cffi_requests


def verify_vtex_checkout_batch(
    candidates: list[dict[str, Any]],
    platform_map: dict[str, str],
    max_checks: int = 24,
) -> dict[tuple[str, str], dict[str, Any]]:
    """
    Simulates real VTEX checkout cart (`/api/checkout/pub/orderForms/simulation`) without login:
      1) Eliminates ghost/cached SKUs whose real warehouse inventory is 0 (`cannotBeDelivered` / `withoutStock`).
      2) Uncovers hidden automatic cart discounts (`sellingPrice < price`) that don't show on catalog pages.
    Returns map {(store, sku): {"in_stock": bool, "cart_price": float | None, "hidden_promo": bool}}.
    """
    vtex_targets: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for c in candidates:
        st = c.get("store", "")
        sku = str(c.get("sku") or "").strip()
        if platform_map.get(st) != "vtex" or not sku.isdigit():
            continue
        key = (st, sku)
        if key in seen:
            continue
        seen.add(key)
        vtex_targets.append(c)
        if len(vtex_targets) >= max_checks:
            break

    if not vtex_targets:
        return {}

    def _probe_one(item: dict[str, Any]) -> tuple[tuple[str, str], dict[str, Any]] | None:
        st = item["store"]
        sku = str(item["sku"]).strip()
        url = item.get("url") or ""
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return None
        endpoint = f"{parsed.scheme}://{parsed.netloc}/api/checkout/pub/orderForms/simulation"
        sess = cffi_requests.Session(impersonate="chrome124")
        try:
            resp = sess.post(
                endpoint,
                json={"items": [{"id": sku, "quantity": 1, "seller": "1"}]},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                timeout=6,
            )
            if resp.status_code != 200:
                return None
            data = resp.json() or {}
            items_out = data.get("items") or []
            if not items_out or not isinstance(items_out[0], dict):
                return (st, sku), {"in_stock": False, "cart_price": None, "hidden_promo": False}
            it0 = items_out[0]
            avail = str(it0.get("availability") or "").lower()
            qty = int(it0.get("quantity") or 0)
            in_stock = (avail == "available") and qty > 0
            # VTEX OrderForm prices are in integer cents (e.g. 199900 = $1,999.00)
            selling_cents = it0.get("sellingPrice") or it0.get("price")
            cart_price = round(float(selling_cents) / 100.0, 2) if selling_cents else None
            cat_price = float(item.get("detected_price") or item.get("current_price") or 0)
            hidden_promo = bool(in_stock and cart_price and cat_price > 0 and cart_price < cat_price * 0.98)
            return (st, sku), {
                "in_stock": in_stock,
                "cart_price": cart_price,
                "hidden_promo": hidden_promo,
            }
        except Exception:
            return None
        finally:
            sess.close()

    results: dict[tuple[str, str], dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_probe_one, c) for c in vtex_targets]
        for fut in as_completed(futs):
            res = fut.result()
            if res:
                results[res[0]] = res[1]
    return results
