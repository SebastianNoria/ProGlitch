from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

from db.repository import RadarRepository
from detector.arbitrage import (
    detect_fake_multiplier_stores,
    find_cross_store_arbitrage,
    load_price_baseline,
)
from detector.gold_arbitrage import (
    fetch_live_gold_spot_mxn_per_gram,
    find_gold_spot_arbitrage,
    parse_gold_karat_and_grams,
)
from detector.math_filter import (
    MathAnomalyDetector,
    _detect_human_error_signatures,
    is_placeholder_price,
)
from detector.vtex_checkout import verify_vtex_checkout_batch

BASE_DIR = Path(__file__).resolve().parent
MAX_PER_STORE_GLITCHES = 8
MAX_PER_STORE_PROMOS = 12


def _build_cart_url(platform: str, url: str, sku: str) -> str | None:
    """Builds a 1-click Add-to-Cart URL for Shopify and VTEX to save 15-25s during live glitches."""
    if not url:
        return None
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    if not origin:
        return None
    if platform == "shopify":
        qs = parse_qs(parsed.query)
        vid = (qs.get("variant") or [None])[0]
        if vid and str(vid).isdigit():
            return f"{origin}/cart/{vid}:1"
    elif platform == "vtex" and sku and str(sku).isdigit():
        return f"{origin}/checkout/cart/add?sku={sku}&qty=1&seller=1&redirect=true&sc=1"
    return None


def export_pages_json(
    db_path: str | Path = BASE_DIR / "data" / "radar.db",
    config_path: str | Path = BASE_DIR / "config" / "stores.yaml",
    out_path: str | Path = BASE_DIR / "docs" / "data.json",
) -> dict[str, Any]:
    cfg = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    det = MathAnomalyDetector(
        cfg["global"]["exclude_keywords"],
        cfg["global"]["high_value_categories"],
    )
    enabled_ids = {s["id"] for s in cfg.get("stores", []) if s.get("enabled", True)}
    platform_map = {s["id"]: s.get("platform", "") for s in cfg.get("stores", [])}

    repo = RadarRepository(db_path)
    conn = repo.conn

    counts = repo.get_summary_counts()
    baseline = load_price_baseline(BASE_DIR / "data" / "price_baseline.json.gz")
    counts["baseline_skus"] = len(baseline)

    health = [
        {
            "store": r["store"],
            "platform": r["platform"],
            "http_status": r["http_status"],
            "ok": bool(r["ok"]),
            "items": r["items_extracted"],
            "ms": r["response_ms"],
            "checked_at": r["checked_at"],
            "error": r["error_message"],
        }
        for r in repo.get_latest_store_health()
        if r["store"] in enabled_ids
    ]

    # Live LBMA / COMEX Gold Spot Valuation + Anti-Smoke Store Audit
    gold_spot = fetch_live_gold_spot_mxn_per_gram()
    gold_hits, gold_spot = find_gold_spot_arbitrage(conn, spot_info=gold_spot, max_price_to_melt_ratio=1.24)
    fake_multiplier_stores = detect_fake_multiplier_stores(conn)
    g24_spot = float(gold_spot.get("mxn_per_gram_24k") or 0.0) if gold_spot.get("ok") else 0.0

    deals: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    store_deal_counts: dict[str, int] = {}

    # 0) Tier-0 Physical Gold Spot Arbitrage (intrinsic melt value >= retail price)
    for gh in gold_hits[:20]:
        key = (gh["store"], gh["title"][:40])
        if key in seen:
            continue
        seen.add(key)
        store_deal_counts[gh["store"]] = store_deal_counts.get(gh["store"], 0) + 1
        deals.append(
            {
                "store": gh["store"],
                "sku": gh["sku"],
                "category": gh["category"],
                "title": gh["title"],
                "tier": gh["tier"],
                "verified": True,
                "signal": gh["signal"],
                "reasons": [gh["reason"]],
                "detected_price": float(gh["detected_price"]),
                "reference_price": float(gh["reference_price"]),
                "discount_pct": float(gh["discount_pct"]),
                "url": gh["url"],
                "image_url": gh.get("image_url"),
                "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            }
        )

    # 1) Tier-1 Cross-Store Arbitrage (Universal EAN/UPC Barcode + Strict Model Signature)
    for arb in find_cross_store_arbitrage(conn, min_discount_pct=45.0, min_price_mxn=500.0)[:40]:
        if det.is_excluded_accessory(arb["title"]):
            continue
        key = (arb["store"], arb["title"][:40])
        if key in seen:
            continue
        if store_deal_counts.get(arb["store"], 0) >= MAX_PER_STORE_GLITCHES + 4:
            continue
        seen.add(key)
        store_deal_counts[arb["store"]] = store_deal_counts.get(arb["store"], 0) + 1
        sig_lbl = (
            f"Arbitraje EAN (-{arb['arbitrage_discount_pct']:.0f}%)"
            if arb.get("is_ean_match")
            else f"Arbitraje Real (-{arb['arbitrage_discount_pct']:.0f}% vs mercado)"
        )
        deals.append(
            {
                "store": arb["store"],
                "sku": arb["sku"],
                "category": arb["category"],
                "title": arb["title"],
                "tier": "error_humano",
                "verified": True,
                "signal": sig_lbl,
                "reasons": [arb["reason"]],
                "detected_price": float(arb["current_price"]),
                "reference_price": float(arb["market_median"]),
                "discount_pct": float(arb["arbitrage_discount_pct"]),
                "url": arb["url"],
                "image_url": arb.get("image_url"),
                "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            }
        )

    # 2) Tier-2 Verified Historical Price Drops & Silent Restocks vs ProGlitch Baseline
    hist_rows = conn.execute(
        """
        SELECT store, sku, category, title, detected_price, reference_price,
               discount_pct, math_reasons, url, image_url, detected_at
        FROM anomalies
        WHERE math_reasons LIKE '%tipo:caida_historica%'
           OR math_reasons LIKE '%tipo:restock_glitch%'
           OR math_reasons LIKE '%tipo:oro_bajo_spot%'
        ORDER BY detected_at DESC, discount_pct DESC
        LIMIT 40
        """
    ).fetchall()
    for r in hist_rows:
        if r["store"] not in enabled_ids:
            continue
        det_p = float(r["detected_price"] or 0)
        ref_p = float(r["reference_price"] or det_p)
        if is_placeholder_price(det_p) or is_placeholder_price(ref_p):
            continue
        key = (r["store"], r["title"][:40])
        if key in seen or store_deal_counts.get(r["store"], 0) >= MAX_PER_STORE_GLITCHES + 2:
            continue
        seen.add(key)
        store_deal_counts[r["store"]] = store_deal_counts.get(r["store"], 0) + 1
        is_restock = "tipo:restock_glitch" in (r["math_reasons"] or "")
        disc = float(r["discount_pct"] or 0)
        deals.append(
            {
                "store": r["store"],
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "tier": "error_humano",
                "verified": True,
                "signal": f"{'Re-stock' if is_restock else 'Caída Verificada'} (-{disc:.0f}%)",
                "reasons": [r["math_reasons"] or ""],
                "detected_price": det_p,
                "reference_price": ref_p,
                "discount_pct": disc,
                "url": r["url"],
                "image_url": r["image_url"],
                "updated_at": r["detected_at"],
            }
        )

    # 3) Tier-3 Store List-Price Remates (>=50%) — Protected by Anti-Smoke & Per-Store Diversity Cap!
    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
    specs_col = "specs_text" if "specs_text" in cols else "NULL AS specs_text"
    rows = conn.execute(
        f"""
        SELECT store, sku, category, title, current_price, list_price,
               ROUND((list_price - current_price)/list_price*100.0, 1) AS disc,
               url, image_url, {specs_col}, last_seen_at
        FROM products
        WHERE in_stock = 1
          AND list_price IS NOT NULL
          AND list_price > current_price
          AND list_price < 850000
          AND current_price < 850000
          AND ((list_price - current_price)/list_price*100.0) >= 50.0
          AND current_price >= 700
        ORDER BY disc DESC, (list_price - current_price) DESC
        """
    ).fetchall()

    for r in rows:
        st = r["store"]
        if st not in enabled_ids:
            continue
        # Per-store diversity cap prevents any single store from monopolizing Glitches
        cap_for_store = 3 if st in fake_multiplier_stores else MAX_PER_STORE_GLITCHES
        if store_deal_counts.get(st, 0) >= cap_for_store:
            continue

        cur_p = float(r["current_price"])
        lp_p = float(r["list_price"])
        if is_placeholder_price(cur_p) or is_placeholder_price(lp_p):
            continue
        if det.is_excluded_accessory(r["title"]):
            continue

        # Anti-Smoke Gold Check: if item is gold jewelry with weight > 1.32x melt value, ignore fake -80% list_price!
        if g24_spot > 0:
            g_parsed = parse_gold_karat_and_grams(r["title"], r["specs_text"])
            if g_parsed:
                karat, net_g, _ = g_parsed
                melt_v = net_g * (karat / 24.0) * g24_spot
                if melt_v > 0 and (cur_p / melt_v) > 1.32:
                    continue

        key = (st, r["title"][:40])
        if key in seen:
            continue

        sigs = _detect_human_error_signatures(lp_p, cur_p) if st not in fake_multiplier_stores else []
        disc = float(r["disc"])
        if sigs:
            tier = "error_humano"
            label = f"Error Humano (-{disc:.0f}%)"
        elif disc >= 65.0 and st not in fake_multiplier_stores:
            tier = "remate_fuerte"
            label = f"Remate -{disc:.0f}%"
        else:
            tier = "oferta_50"
            label = f"Etiqueta -{disc:.0f}%" if st in fake_multiplier_stores else f"Oferta -{disc:.0f}%"

        seen.add(key)
        store_deal_counts[st] = store_deal_counts.get(st, 0) + 1
        deals.append(
            {
                "store": st,
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "tier": tier,
                "verified": bool(sigs),
                "signal": label,
                "reasons": sigs,
                "detected_price": cur_p,
                "reference_price": lp_p,
                "discount_pct": disc,
                "url": r["url"],
                "image_url": r["image_url"],
                "updated_at": r["last_seen_at"],
            }
        )
        if len(deals) >= 170:
            break

    # 4) Live VTEX OrderForm Checkout Verification on top VTEX candidates (prunes 0-stock ghosts & catches hidden cart promos)
    vtex_checks = verify_vtex_checkout_batch(deals, platform_map, max_checks=20)
    verified_deals: list[dict[str, Any]] = []
    for d in deals:
        chk = vtex_checks.get((d["store"], str(d["sku"]).strip()))
        if chk is not None:
            if not chk["in_stock"]:
                continue  # Ghost cached SKU with 0 real warehouse stock -> eliminate!
            d["verified"] = True
            if chk["hidden_promo"] and chk["cart_price"]:
                d["detected_price"] = chk["cart_price"]
                if d["reference_price"] > chk["cart_price"]:
                    d["discount_pct"] = round(
                        ((d["reference_price"] - chk["cart_price"]) / d["reference_price"]) * 100.0, 1
                    )
                d["signal"] = f"Carrito Oculto (-{d['discount_pct']:.0f}%)"
                d["tier"] = "error_humano"
        d["cart_url"] = _build_cart_url(platform_map.get(d["store"], ""), d.get("url", ""), str(d.get("sku", "")))
        verified_deals.append(d)
    deals = verified_deals[:160]

    cat_counts = [
        {"category": r["category"], "count": int(r["c"])}
        for r in conn.execute(
            "SELECT category, COUNT(*) AS c FROM products GROUP BY category ORDER BY c DESC"
        ).fetchall()
    ]

    # Full Promotions catalog (>=25% off, diversified across all stores)
    promo_rows = conn.execute(
        """
        SELECT store, sku, category, title, current_price, list_price,
               ROUND((list_price - current_price)/list_price*100.0, 1) AS disc,
               url, image_url, last_seen_at
        FROM products
        WHERE in_stock = 1
          AND list_price IS NOT NULL
          AND list_price > current_price
          AND list_price < 850000
          AND current_price < 850000
          AND ((list_price - current_price)/list_price*100.0) >= 25.0
          AND current_price >= 250
        ORDER BY (list_price - current_price) DESC, disc DESC
        LIMIT 1200
        """
    ).fetchall()
    promos: list[dict[str, Any]] = []
    seen_p: set[tuple[str, str]] = set()
    promo_store_counts: dict[str, int] = {}
    for r in promo_rows:
        st = r["store"]
        if st not in enabled_ids or promo_store_counts.get(st, 0) >= MAX_PER_STORE_PROMOS:
            continue
        if is_placeholder_price(float(r["current_price"])) or is_placeholder_price(float(r["list_price"])):
            continue
        if det.is_excluded_accessory(r["title"]):
            continue
        k = (st, r["title"][:38])
        if k in seen_p:
            continue
        seen_p.add(k)
        promo_store_counts[st] = promo_store_counts.get(st, 0) + 1
        promos.append(
            {
                "store": st,
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "detected_price": float(r["current_price"]),
                "reference_price": float(r["list_price"]),
                "discount_pct": float(r["disc"]),
                "url": r["url"],
                "image_url": r["image_url"],
                "cart_url": _build_cart_url(platform_map.get(st, ""), r["url"], str(r["sku"])),
            }
        )
        if len(promos) >= 260:
            break

    flights = [
        {
            "source": r["source"],
            "origin_airports": r["origin_airports"],
            "title": r["title"],
            "summary": r["summary"],
            "url": r["url"],
            "scraped_at": r["scraped_at"],
        }
        for r in repo.get_recent_flights(250)
    ]

    repo.close()

    payload = {
        "brand": "ProGlitch",
        "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "gold_spot": gold_spot if gold_spot.get("ok") else None,
        "anti_smoke_flagged_stores": sorted(fake_multiplier_stores),
        "counts": counts,
        "stores_total": len(health),
        "stores_ok": sum(1 for h in health if h["ok"]),
        "categories": cat_counts,
        "deals": deals,
        "promos": promos,
        "health": health,
        "flights": flights,
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


if __name__ == "__main__":
    res = export_pages_json()
    gs = res.get("gold_spot") or {}
    gs_txt = f" | Oro 14K=${gs.get('mxn_per_gram_14k')}/g" if gs else ""
    print(
        f"[ProGlitch] Exported docs/data.json: "
        f"{res['stores_ok']}/{res['stores_total']} stores, "
        f"{res['counts']['products']} SKUs, {len(res['deals'])} diversified glitches/deals, "
        f"{len(res['promos'])} promos{gs_txt} | Anti-Smoke flagged={res.get('anti_smoke_flagged_stores')}"
    )
    from scrapers.travelpayouts_flights import TravelpayoutsFlightsMonitor

    tp = TravelpayoutsFlightsMonitor()
    if tp.is_configured:
        cal = tp.export_day_by_day_calendar(BASE_DIR / "docs" / "flights_calendar.json")
        print(f"[ProGlitch] Exported docs/flights_calendar.json: {cal.get('total_day_entries', 0)} multi-layer fares")
