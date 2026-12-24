from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

from db.repository import RadarRepository
from detector.arbitrage import (
    build_market_floor_index,
    detect_fake_multiplier_stores,
    extract_model_signature,
    find_cross_store_arbitrage,
    load_price_baseline,
    max_plausible_price_mxn,
)
from detector.gold_arbitrage import (
    evaluate_item_gold_badge,
    fetch_live_gold_spot_mxn_per_gram,
    find_gold_spot_arbitrage,
)
from detector.math_filter import (
    MathAnomalyDetector,
    is_placeholder_price,
)
from detector.vtex_checkout import verify_vtex_checkout_batch

BASE_DIR = Path(__file__).resolve().parent
MAX_PER_STORE_GLITCHES = 10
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


def _is_beaten_elsewhere_in_market(
    store: str,
    title: str,
    ean: str | None,
    current_price: float,
    market_floors: dict[str, tuple[float, str]],
) -> bool:
    """
    Returns True if another store in our database sells this exact EAN or Brand+MPN
    at >=8% lower price than `current_price` (e.g. blocks a $13,000 'promo' washer when
    another store sells it for $10,000!).
    """
    ean_clean = (ean or "").strip()
    if ean_clean and len(ean_clean) >= 8:
        fl = market_floors.get(f"ean::{ean_clean}")
        if fl and fl[1] != store and fl[0] < current_price * 0.93:
            return True
    sig = extract_model_signature(title, store=store)
    if sig:
        fl = market_floors.get(sig)
        if fl and fl[1] != store and fl[0] < current_price * 0.92:
            return True
    return False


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

    # Live LBMA / COMEX Gold Spot Valuation + Anti-Smoke Store Audit + Live Market Floor Index
    gold_spot = fetch_live_gold_spot_mxn_per_gram()
    gold_hits, gold_spot = find_gold_spot_arbitrage(conn, spot_info=gold_spot, max_price_to_melt_ratio=1.18)
    fake_multiplier_stores = detect_fake_multiplier_stores(conn)
    market_floors = build_market_floor_index(conn)
    g24_spot = float(gold_spot.get("mxn_per_gram_24k") or 0.0) if gold_spot.get("ok") else 0.0

    deals: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    store_deal_counts: dict[str, int] = {}

    # =========================================================================
    # STRICT "MARKET TRUTH" GLITCHES TAB:
    # ZERO unverified single-store crossed-out `list_price` claims allowed!
    # Every row in `deals` MUST be proven by external physical/market reality:
    #   0) Solid Gold <= 1.18x LBMA pure gold melt value (watches/pearls excluded)
    #   1) Cross-Store Arbitrage beating the 2ND-CHEAPEST STORE in Mexico (EAN or Brand+MPN)
    #   2) Clean Audited Historical Drop vs our own verified baseline (within physical ceilings)
    #   3) Live VTEX OrderForm Checkout Hidden Cart Discount
    # =========================================================================

    # 0) Tier-0 Physical Solid-Gold Spot Arbitrage (intrinsic LBMA melt value vs retail price)
    for gh in gold_hits[:35]:
        if gh["store"] not in enabled_ids:
            continue
        key = (gh["store"], gh["title"][:44])
        if key in seen or store_deal_counts.get(gh["store"], 0) >= MAX_PER_STORE_GLITCHES:
            continue
        seen.add(key)
        store_deal_counts[gh["store"]] = store_deal_counts.get(gh["store"], 0) + 1
        gold_eval = evaluate_item_gold_badge(
            gh["title"],
            gh.get("specs_text"),
            float(gh["detected_price"]),
            g24_spot,
        )
        deals.append(
            {
                "store": gh["store"],
                "sku": gh["sku"],
                "category": gh["category"],
                "title": gh["title"],
                "tier": gh["tier"],
                "verified": True,
                "signal": gh["signal"],
                "proof": gh["reason"],
                "reasons": [gh["reason"]],
                "detected_price": float(gh["detected_price"]),
                "reference_price": float(gh["reference_price"]),
                "discount_pct": float(gh["discount_pct"]),
                "gold_eval": gold_eval,
                "url": gh["url"],
                "image_url": gh.get("image_url"),
                "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            }
        )

    # 1) Tier-1 Cross-Store Market Arbitrage (Beating the 2nd-cheapest store in Mexico!)
    for arb in find_cross_store_arbitrage(conn, min_discount_pct=27.0, min_price_mxn=450.0)[:85]:
        if arb["store"] not in enabled_ids:
            continue
        if det.is_excluded_accessory(arb["title"]):
            continue
        key = (arb["store"], arb["title"][:44])
        if key in seen:
            continue
        if store_deal_counts.get(arb["store"], 0) >= MAX_PER_STORE_GLITCHES + 4:
            continue
        seen.add(key)
        store_deal_counts[arb["store"]] = store_deal_counts.get(arb["store"], 0) + 1

        pct = float(arb["arbitrage_discount_pct"])
        if arb.get("is_ean_match"):
            sig_lbl = f"Arbitraje EAN (-{pct:.0f}% vs 2da)"
            tier = "error_humano" if pct >= 35.0 else "remate_fuerte"
        elif arb.get("is_mpn_match"):
            sig_lbl = f"Arbitraje Modelo (-{pct:.0f}% vs 2da)"
            tier = "error_humano" if pct >= 38.0 else "remate_fuerte"
        else:
            sig_lbl = f"Arbitraje Mercado (-{pct:.0f}% vs 2da)"
            tier = "error_humano" if pct >= 45.0 else "remate_fuerte"

        gold_eval = evaluate_item_gold_badge(
            arb["title"],
            arb.get("specs_text"),
            float(arb["current_price"]),
            g24_spot,
        )
        deals.append(
            {
                "store": arb["store"],
                "sku": arb["sku"],
                "category": arb["category"],
                "title": arb["title"],
                "tier": tier,
                "verified": True,
                "signal": sig_lbl,
                "proof": f"2da más barata: {arb['second_best_store']} (${float(arb['second_best_price']):,.0f})",
                "reasons": [arb["reason"]],
                "detected_price": float(arb["current_price"]),
                "reference_price": float(arb["second_best_price"]),
                "discount_pct": pct,
                "gold_eval": gold_eval,
                "url": arb["url"],
                "image_url": arb.get("image_url"),
                "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            }
        )

    # 2) Tier-2 Clean Audited Historical Price Drops & Silent Restocks vs ProGlitch Baseline
    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
    specs_col = "specs_text" if "specs_text" in cols else "NULL AS specs_text"
    ean_col = "ean" if "ean" in cols else "NULL AS ean"

    hist_rows = conn.execute(
        """
        SELECT a.store, a.sku, a.category, a.title, a.detected_price, a.reference_price,
               a.discount_pct, a.math_reasons, a.url, COALESCE(p.image_url, a.image_url) AS image_url,
               a.detected_at, p.current_price AS live_price, p.in_stock AS live_stock
        FROM anomalies a
        LEFT JOIN products p ON p.store = a.store AND p.sku = a.sku
        WHERE (a.math_reasons LIKE '%tipo:caida_historica%' OR a.math_reasons LIKE '%tipo:restock_glitch%')
        ORDER BY a.detected_at DESC, a.discount_pct DESC
        LIMIT 60
        """
    ).fetchall()
    for r in hist_rows:
        st = r["store"]
        if st not in enabled_ids:
            continue
        if r["live_stock"] is not None and not bool(r["live_stock"]):
            continue
        det_p = float(r["live_price"] or r["detected_price"] or 0)
        ref_p = float(r["reference_price"] or 0)
        if det_p <= 0 or ref_p <= det_p or is_placeholder_price(det_p) or is_placeholder_price(ref_p):
            continue
        # Enforce physical category price ceiling on reference_price!
        ceiling = max_plausible_price_mxn(r["title"], r["category"] or "")
        if ref_p > ceiling or det_p > ceiling:
            continue
        # Verify current baseline still agrees (rejects purged FX-shifted stores like sierrashop_apple!)
        b_entry = baseline.get(f"{st}::{r['sku']}")
        if b_entry and float(b_entry[0]) < ref_p * 0.7:
            continue
        if _is_beaten_elsewhere_in_market(st, r["title"], None, det_p, market_floors):
            continue

        disc = round(((ref_p - det_p) / ref_p) * 100.0, 1)
        if disc < 42.0:
            continue

        key = (st, r["title"][:44])
        if key in seen or store_deal_counts.get(st, 0) >= MAX_PER_STORE_GLITCHES:
            continue
        seen.add(key)
        store_deal_counts[st] = store_deal_counts.get(st, 0) + 1
        is_restock = "tipo:restock_glitch" in (r["math_reasons"] or "")
        gold_eval = evaluate_item_gold_badge(r["title"], None, det_p, g24_spot)
        deals.append(
            {
                "store": st,
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "tier": "error_humano",
                "verified": True,
                "signal": f"{'Re-stock' if is_restock else 'Caída Histórica'} (-{disc:.0f}%)",
                "proof": f"Histórico propio auditado: ${ref_p:,.0f}",
                "reasons": [r["math_reasons"] or ""],
                "detected_price": det_p,
                "reference_price": ref_p,
                "discount_pct": disc,
                "gold_eval": gold_eval,
                "url": r["url"],
                "image_url": r["image_url"],
                "updated_at": r["detected_at"],
            }
        )

    # 3) Live VTEX OrderForm Checkout Verification on top VTEX candidates (prunes 0-stock ghosts & catches hidden cart promos)
    vtex_checks = verify_vtex_checkout_batch(deals, platform_map, max_checks=24)
    verified_deals: list[dict[str, Any]] = []
    for d in deals:
        chk = vtex_checks.get((d["store"], str(d["sku"]).strip()))
        if chk is not None:
            if not chk["in_stock"]:
                continue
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
    deals = verified_deals[:140]

    cat_counts = [
        {"category": r["category"], "count": int(r["c"])}
        for r in conn.execute(
            "SELECT category, COUNT(*) AS c FROM products GROUP BY category ORDER BY c DESC"
        ).fetchall()
    ]

    # =========================================================================
    # PROMOCIONES TAB:
    # Store catalog discounts (>=25% off list_price), diversified across all 163 stores,
    # WITH THREE ANTI-DECEPTION FILTERS:
    #   1) Excludes stores running systematic fake list_price multiplier scripts (`fake_multiplier_stores`).
    #   2) Enforces `max_plausible_price_mxn` on `list_price` so fake $100k iPhone list prices never pass.
    #   3) Cross-checks `market_floors`: if another store sells the exact same EAN/MPN cheaper than
    #      this store's 'discounted' price, this fake promo is rejected!
    #   4) Binds live `gold_eval` to every solid-gold jewelry item (and rejects fake -80% gold markups >1.45x melt).
    # =========================================================================
    promo_rows = conn.execute(
        f"""
        SELECT store, sku, category, title, current_price, list_price,
               ROUND((list_price - current_price)/list_price*100.0, 1) AS disc,
               url, image_url, {ean_col}, {specs_col}, last_seen_at
        FROM products
        WHERE in_stock = 1
          AND list_price IS NOT NULL
          AND list_price > current_price
          AND list_price < 850000
          AND current_price < 850000
          AND ((list_price - current_price)/list_price*100.0) >= 25.0
          AND current_price >= 250
        ORDER BY disc DESC, (list_price - current_price) DESC
        LIMIT 2800
        """
    ).fetchall()

    promos: list[dict[str, Any]] = []
    seen_p: set[tuple[str, str]] = set()
    promo_store_counts: dict[str, int] = {}
    for r in promo_rows:
        st = r["store"]
        if st not in enabled_ids or st in fake_multiplier_stores:
            continue
        if promo_store_counts.get(st, 0) >= MAX_PER_STORE_PROMOS:
            continue
        cur_p = float(r["current_price"])
        lp_p = float(r["list_price"])
        if is_placeholder_price(cur_p) or is_placeholder_price(lp_p):
            continue
        ceiling = max_plausible_price_mxn(r["title"], r["category"] or "")
        if cur_p > ceiling or lp_p > ceiling:
            continue
        if det.is_excluded_accessory(r["title"]):
            continue
        if _is_beaten_elsewhere_in_market(st, r["title"], r["ean"], cur_p, market_floors):
            continue

        gold_eval = evaluate_item_gold_badge(r["title"], r["specs_text"], cur_p, g24_spot)
        # If solid gold jewelry claims a huge % discount off list_price while still charging >1.65x melt, skip inflated tag
        if gold_eval and float(r["disc"]) >= 55.0 and gold_eval["ratio"] > 1.65:
            continue

        k = (st, r["title"][:40])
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
                "detected_price": cur_p,
                "reference_price": lp_p,
                "discount_pct": float(r["disc"]),
                "gold_eval": gold_eval,
                "url": r["url"],
                "image_url": r["image_url"],
                "cart_url": _build_cart_url(platform_map.get(st, ""), r["url"], str(r["sku"])),
            }
        )
        if len(promos) >= 340:
            break

    # Also append best-value solid-gold pawn/jewelry items with live gold_eval badges (<=1.62x LBMA melt)
    # so users can inspect every fair-value gold piece with live gram weight & spot valuation!
    if g24_spot > 0:
        gold_fair_hits, _ = find_gold_spot_arbitrage(conn, spot_info=gold_spot, max_price_to_melt_ratio=1.62)
        gold_store_cap: dict[str, int] = {}
        for gh in gold_fair_hits:
            st = gh["store"]
            if st not in enabled_ids or gold_store_cap.get(st, 0) >= 14:
                continue
            k = (st, gh["title"][:40])
            if k in seen_p or (st, gh["title"][:44]) in seen:
                continue
            seen_p.add(k)
            gold_store_cap[st] = gold_store_cap.get(st, 0) + 1
            gold_eval = evaluate_item_gold_badge(gh["title"], gh.get("specs_text"), float(gh["detected_price"]), g24_spot)
            promos.append(
                {
                    "store": st,
                    "sku": gh["sku"],
                    "category": gh["category"],
                    "title": gh["title"],
                    "detected_price": float(gh["detected_price"]),
                    "reference_price": float(gh["reference_price"]),
                    "discount_pct": max(0.0, float(gh["discount_pct"])),
                    "gold_eval": gold_eval,
                    "url": gh["url"],
                    "image_url": gh.get("image_url"),
                    "cart_url": _build_cart_url(platform_map.get(st, ""), gh["url"], str(gh["sku"])),
                }
            )
            if len(promos) >= 360:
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
        f"{res['counts']['products']} SKUs, {len(res['deals'])} verified market-truth glitches, "
        f"{len(res['promos'])} audited promos{gs_txt} | Anti-Smoke flagged={res.get('anti_smoke_flagged_stores')}"
    )
    from scrapers.travelpayouts_flights import TravelpayoutsFlightsMonitor

    tp = TravelpayoutsFlightsMonitor()
    if tp.is_configured:
        cal = tp.export_day_by_day_calendar(BASE_DIR / "docs" / "flights_calendar.json")
        print(f"[ProGlitch] Exported docs/flights_calendar.json: {cal.get('total_day_entries', 0)} multi-layer fares")
