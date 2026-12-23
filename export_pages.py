from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

from db.repository import RadarRepository
from detector.arbitrage import find_cross_store_arbitrage, load_price_baseline
from detector.math_filter import MathAnomalyDetector, _detect_human_error_signatures, is_placeholder_price

BASE_DIR = Path(__file__).resolve().parent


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
    ]

    deals: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    # 1) Insider signals first: Cross-store arbitrage (no list_price needed!)
    for arb in find_cross_store_arbitrage(conn, min_discount_pct=45.0, min_price_mxn=500.0)[:30]:
        if det.is_excluded_accessory(arb["title"]):
            continue
        key = (arb["store"], arb["title"][:40])
        if key in seen:
            continue
        seen.add(key)
        deals.append(
            {
                "store": arb["store"],
                "sku": arb["sku"],
                "category": arb["category"],
                "title": arb["title"],
                "tier": "error_humano",
                "signal": f"Arbitraje Real (-{arb['arbitrage_discount_pct']:.0f}% vs mercado)",
                "reasons": [arb["reason"]],
                "detected_price": float(arb["current_price"]),
                "reference_price": float(arb["market_median"]),
                "discount_pct": float(arb["arbitrage_discount_pct"]),
                "url": arb["url"],
                "image_url": arb.get("image_url"),
                "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            }
        )

    # 2) Historical drops & silent restocks recorded in anomalies
    hist_rows = conn.execute(
        """
        SELECT store, sku, category, title, detected_price, reference_price,
               discount_pct, math_reasons, url, image_url, detected_at
        FROM anomalies
        WHERE math_reasons LIKE '%tipo:caida_historica%'
           OR math_reasons LIKE '%tipo:restock_glitch%'
        ORDER BY detected_at DESC, discount_pct DESC
        LIMIT 30
        """
    ).fetchall()
    for r in hist_rows:
        det_p = float(r["detected_price"] or 0)
        ref_p = float(r["reference_price"] or det_p)
        if is_placeholder_price(det_p) or is_placeholder_price(ref_p):
            continue
        key = (r["store"], r["title"][:40])
        if key in seen:
            continue
        seen.add(key)
        is_restock = "tipo:restock_glitch" in (r["math_reasons"] or "")
        disc = float(r["discount_pct"] or 0)
        deals.append(
            {
                "store": r["store"],
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "tier": "error_humano",
                "signal": f"{'Re-stock' if is_restock else 'Caída Histórica'} (-{disc:.0f}%)",
                "reasons": [r["math_reasons"] or ""],
                "detected_price": det_p,
                "reference_price": ref_p,
                "discount_pct": disc,
                "url": r["url"],
                "image_url": r["image_url"],
                "updated_at": r["detected_at"],
            }
        )

    # 3) Real >=50% opportunities & human-error signature candidates from live SQLite
    rows = conn.execute(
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
          AND ((list_price - current_price)/list_price*100.0) >= 50.0
          AND current_price >= 800
        ORDER BY disc DESC, (list_price - current_price) DESC
        """
    ).fetchall()

    for r in rows:
        if is_placeholder_price(float(r["current_price"])) or is_placeholder_price(float(r["list_price"])):
            continue
        if det.is_excluded_accessory(r["title"]):
            continue
        key = (r["store"], r["title"][:40])
        if key in seen:
            continue
        seen.add(key)

        sigs = _detect_human_error_signatures(float(r["list_price"]), float(r["current_price"]))
        disc = float(r["disc"])
        if sigs:
            tier = "error_humano"
            label = f"Error Humano (-{disc:.0f}%)"
        elif disc >= 65.0:
            tier = "remate_fuerte"
            label = f"Remate -{disc:.0f}%"
        else:
            tier = "oferta_50"
            label = f"Oferta -{disc:.0f}%"

        deals.append(
            {
                "store": r["store"],
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "tier": tier,
                "signal": label,
                "reasons": sigs,
                "detected_price": float(r["current_price"]),
                "reference_price": float(r["list_price"]),
                "discount_pct": disc,
                "url": r["url"],
                "image_url": r["image_url"],
                "updated_at": r["last_seen_at"],
            }
        )
        if len(deals) >= 160:
            break

    # Category counts
    cat_counts = [
        {"category": r["category"], "count": int(r["c"])}
        for r in conn.execute(
            "SELECT category, COUNT(*) AS c FROM products GROUP BY category ORDER BY c DESC"
        ).fetchall()
    ]

    def top_cat(where_sql: str, limit: int = 12) -> list[dict[str, Any]]:
        q = f"""
            SELECT store, category, title, current_price, list_price, url
            FROM products
            WHERE in_stock = 1 AND {where_sql}
            ORDER BY current_price DESC
            LIMIT ?
        """
        return [dict(r) for r in conn.execute(q, (limit,)).fetchall()]

    catalog = {
        "apple": top_cat("(category='apple' OR lower(title) LIKE '%macbook%' OR lower(title) LIKE '%iphone%' OR lower(title) LIKE '%ipad%' OR lower(title) LIKE '%airpods%') AND current_price >= 2500"),
        "joyas": top_cat("category='joyeria' AND current_price >= 2000"),
        "relojes": top_cat("category='relojeria' AND current_price >= 2000"),
        "electro": top_cat("category IN ('lavadoras','refrigeradores','parrillas','electrodomesticos') AND current_price >= 2000"),
        "celulares": top_cat("category='celulares' AND current_price >= 2000"),
        "motos": top_cat("category='motocicletas' AND current_price >= 3000"),
    }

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

    platform_map = {s["id"]: s.get("platform", "") for s in cfg.get("stores", [])}
    for d in deals:
        d["cart_url"] = _build_cart_url(platform_map.get(d["store"], ""), d.get("url", ""), str(d.get("sku", "")))

    # Full Promotions catalog (>=25% off, in stock, across all 122 stores: fashion, perfumes, watches, phones, appliances)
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
        LIMIT 600
        """
    ).fetchall()
    promos: list[dict[str, Any]] = []
    seen_p: set[tuple[str, str]] = set()
    for r in promo_rows:
        if is_placeholder_price(float(r["current_price"])) or is_placeholder_price(float(r["list_price"])):
            continue
        if det.is_excluded_accessory(r["title"]):
            continue
        k = (r["store"], r["title"][:38])
        if k in seen_p:
            continue
        seen_p.add(k)
        promos.append(
            {
                "store": r["store"],
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "detected_price": float(r["current_price"]),
                "reference_price": float(r["list_price"]),
                "discount_pct": float(r["disc"]),
                "url": r["url"],
                "image_url": r["image_url"],
                "cart_url": _build_cart_url(platform_map.get(r["store"], ""), r["url"], str(r["sku"])),
            }
        )
        if len(promos) >= 240:
            break

    repo.close()

    payload = {
        "brand": "ProGlitch",
        "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "counts": counts,
        "stores_total": len(health),
        "stores_ok": sum(1 for h in health if h["ok"]),
        "categories": cat_counts,
        "deals": deals,
        "promos": promos,
        "catalog": catalog,
        "health": health,
        "flights": flights,
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


if __name__ == "__main__":
    res = export_pages_json()
    print(
        f"[ProGlitch] Exported docs/data.json: "
        f"{res['stores_ok']}/{res['stores_total']} stores, "
        f"{res['counts']['products']} SKUs, {len(res['deals'])} glitches/deals >=50%, "
        f"{len(res['promos'])} promos >=25%"
    )
    from scrapers.travelpayouts_flights import TravelpayoutsFlightsMonitor
    tp = TravelpayoutsFlightsMonitor()
    if tp.is_configured:
        cal = tp.export_day_by_day_calendar(BASE_DIR / "docs" / "flights_calendar.json")
        print(f"[ProGlitch] Exported docs/flights_calendar.json: {cal.get('total_day_entries', 0)} day-by-day fares")
