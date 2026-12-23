from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from db.repository import RadarRepository
from detector.math_filter import MathAnomalyDetector, _detect_human_error_signatures

BASE_DIR = Path(__file__).resolve().parent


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

    # Build real >=50% opportunities & human-error candidates from live SQLite
    rows = conn.execute(
        """
        SELECT store, sku, category, title, current_price, list_price,
               ROUND((list_price - current_price)/list_price*100.0, 1) AS disc,
               url, image_url, last_seen_at
        FROM products
        WHERE in_stock = 1
          AND list_price IS NOT NULL
          AND list_price > current_price
          AND ((list_price - current_price)/list_price*100.0) >= 50.0
          AND current_price >= 800
        ORDER BY disc DESC, (list_price - current_price) DESC
        """
    ).fetchall()

    deals: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for r in rows:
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
        if len(deals) >= 120:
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
        for r in repo.get_recent_flights(50)
    ]

    repo.close()

    payload = {
        "brand": "ProGlitch",
        "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "counts": counts,
        "stores_total": len(health),
        "stores_ok": sum(1 for h in health if h["ok"]),
        "categories": cat_counts,
        "deals": deals,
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
        f"{res['counts']['products']} SKUs, {len(res['deals'])} deals >=50%"
    )
