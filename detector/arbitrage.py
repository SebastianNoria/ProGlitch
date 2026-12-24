from __future__ import annotations

import gzip
import json
import re
import sqlite3
import statistics
from pathlib import Path
from typing import Any

BASELINE_PATH = Path("data/price_baseline.json.gz")

# Brands + model patterns for reliable cross-store matching (avoids false matches on generic words)
BRAND_RE = re.compile(
    r"\b(apple|iphone|ipad|macbook|airpods|samsung|galaxy|xiaomi|redmi|poco|motorola|moto|"
    r"sony|lg|tcl|hisense|whirlpool|maytag|mabe|oster|koblenz|ninja|dyson|breville|smeg|"
    r"kitchenaid|gopro|dji|canon|nikon|fujifilm|instax|garmin|casio|g-shock|seiko|citizen|"
    r"bulova|tissot|fossil|invicta|swatch|fender|bose|jbl|marshall|sonos|ecoflow|ugreen|"
    r"nintendo|playstation|xbox|makita|dewalt|bosch|milwaukee|karcher|italika|vento|benotto)\b",
    re.IGNORECASE,
)

# Model tokens must contain at least one digit (e.g., 16pro, s24, wh1000xm5, hero13, m3, 75s551g)
MODEL_TOKEN_RE = re.compile(r"\b[a-z]{0,5}\d[a-z0-9\-]{1,12}\b", re.IGNORECASE)

ACCESSORY_NOISE_RE = re.compile(
    r"\b(funda|case|mica|cristal|templado|cable|cargador|adaptador|correa|extensible|"
    r"refacci[oó]n|repuesto|filtro|manguera|tapa|perilla|soporte|base|estuche|protector|"
    r"bater[ií]a|pila|aud[ií]fono\s+cable|bolsa|mochila|paquete\s+de\s+\d+)\b",
    re.IGNORECASE,
)


REFURB_RE = re.compile(
    r"\b(semi\s*nuevo|seminuevo|reacondicionado|refurbished|renovad[oa]|usado|grado\s*[abc]|open\s*box)\b",
    re.IGNORECASE,
)

APPLE_LINE_RE = re.compile(
    r"\b(iphone\s*(?:se|xr|xs|x|\d{1,2}(?:\s*(?:pro\s*max|pro|plus|mini|air|e))?)|"
    r"iphone\s+air|"
    r"ipad\s*(?:pro|air|mini|\d{1,2})|"
    r"macbook\s*(?:pro|air)\s*(?:m[1-5])?|"
    r"airpods\s*(?:pro|max|\d))\b",
    re.IGNORECASE,
)


def extract_model_signature(title: str) -> str | None:
    """
    Arbitrage v2: Produces a strict 'condition::brand::exact_model' fingerprint.
      - Separates NUEVO vs SEMINUEVO/REACONDICIONADO so refurbished never compares against new.
      - For Apple devices, requires the exact generation (e.g. 'iphone 16 pro' != 'iphone xr' != 'iphone air').
      - For other brands, requires brand + non-capacity model token (so '256gb' alone never matches two different models).
    """
    if not title or ACCESSORY_NOISE_RE.search(title):
        return None
    clean = re.sub(r"[^\w\s\-]", " ", title.lower())
    condition = "semi" if REFURB_RE.search(clean) else "new"

    # Strict Apple generation matching
    apple_m = APPLE_LINE_RE.search(clean)
    if apple_m:
        gen = re.sub(r"\s+", "-", apple_m.group(1).strip())
        cap_m = re.search(r"\b(64|128|256|512)\s*gb|\b(1|2)\s*tb\b", clean)
        cap = re.sub(r"\s+", "", cap_m.group(0)) if cap_m else "std"
        return f"{condition}::apple::{gen}::{cap}"

    brand_match = BRAND_RE.search(clean)
    if not brand_match:
        return None
    brand = brand_match.group(1).lower()
    if brand in ("iphone", "ipad", "macbook", "airpods"):
        return None  # Handled strictly above
    if brand == "galaxy":
        prefix = "samsung"
    elif brand in ("redmi", "poco"):
        prefix = "xiaomi"
    elif brand == "moto":
        prefix = "motorola"
    else:
        prefix = brand

    raw_tokens = MODEL_TOKEN_RE.findall(clean)
    # Exclude generic storage/voltage/year tokens so they never falsely equate unrelated models
    stop_tokens = {
        "110v", "120v", "127v", "220v", "60hz", "50hz", "1pz", "2pz", "3pz",
        "2023", "2024", "2025", "2026", "4k", "5g", "4g",
        "64gb", "128gb", "256gb", "512gb", "1tb", "2tb", "8gb", "16gb", "32gb",
        "64", "128", "256", "512",
    }
    tokens: list[str] = []
    for tok in raw_tokens:
        t = tok.replace("-", "").lower()
        if t in stop_tokens or len(t) < 3:
            continue
        if t not in tokens:
            tokens.append(t)
        if len(tokens) >= 2:
            break

    if not tokens:
        return None
    return f"{condition}::{prefix}::{'-'.join(sorted(tokens))}"


from detector.math_filter import is_placeholder_price


def detect_fake_multiplier_stores(
    conn: sqlite3.Connection,
    min_discounted_skus: int = 20,
    uniformity_threshold: float = 0.65,
) -> set[str]:
    """
    Anti-Smoke Detector: Identifies stores running systematic fake `list_price` inflation scripts
    (e.g. multiplying `current_price * 5.0` across hundreds of SKUs to display a fake `-80%` badge).
    If >=65% of a store's discounted SKUs share virtually the exact same discount integer percentage
    (within +/-1%), its `list_price` claims are flagged as artificial marketing markup.
    """
    rows = conn.execute(
        """
        SELECT store, ROUND((list_price - current_price) / list_price * 100.0, 0) AS disc_bucket, COUNT(*) AS c
        FROM products
        WHERE in_stock = 1
          AND current_price > 0
          AND list_price IS NOT NULL
          AND list_price > current_price
          AND list_price < 850000
        GROUP BY store, disc_bucket
        """
    ).fetchall()

    by_store: dict[str, dict[int, int]] = {}
    for r in rows:
        st = r["store"]
        b = int(r["disc_bucket"] or 0)
        by_store.setdefault(st, {})[b] = int(r["c"])

    flagged: set[str] = set()
    for st, buckets in by_store.items():
        tot = sum(buckets.values())
        if tot < min_discounted_skus:
            continue
        # Check max concentration within any 3-point percentage window (b-1, b, b+1) and >=50% claimed discount
        best_cluster = 0
        for center, cnt in buckets.items():
            if center < 50:
                continue
            cluster = buckets.get(center - 1, 0) + cnt + buckets.get(center + 1, 0)
            if cluster > best_cluster:
                best_cluster = cluster
        if (best_cluster / tot) >= uniformity_threshold:
            flagged.add(st)
    return flagged


def find_cross_store_arbitrage(
    conn: sqlite3.Connection,
    min_discount_pct: float = 45.0,
    min_price_mxn: float = 400.0,
) -> list[dict[str, Any]]:
    """
    Compares identical products across DIFFERENT stores in data/radar.db using:
      1) Tier-0 Universal Barcode Identity (`ean::<GTIN/EAN/UPC>`) — 0.0% semantic ambiguity.
      2) Tier-1 Strict Brand+Model Fingerprint (`extract_model_signature`) when EAN is absent.
    Flags items priced >=45% below cross-store peer median even when list_price is absent.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
    ean_col = "ean" if "ean" in cols else "NULL AS ean"
    rows = conn.execute(
        f"""
        SELECT store, sku, title, category, current_price, list_price, in_stock, url, image_url, {ean_col}
        FROM products
        WHERE in_stock = 1 AND current_price >= ? AND current_price < 850000
        """,
        (min_price_mxn,),
    ).fetchall()

    ean_buckets: dict[str, list[dict[str, Any]]] = {}
    sig_buckets: dict[str, list[dict[str, Any]]] = {}

    for r in rows:
        d = dict(r)
        if is_placeholder_price(d["current_price"]):
            continue
        ean_val = (d.get("ean") or "").strip()
        if ean_val and len(ean_val) >= 8:
            ean_buckets.setdefault(f"ean::{ean_val}", []).append(d)
        sig = extract_model_signature(d["title"])
        if sig:
            sig_buckets.setdefault(sig, []).append(d)

    arbitrage_hits: list[dict[str, Any]] = []
    seen_store_sku: set[tuple[str, str]] = set()

    def _evaluate_buckets(buckets: dict[str, list[dict[str, Any]]], is_ean: bool) -> None:
        for sig_key, items in buckets.items():
            by_store: dict[str, dict[str, Any]] = {}
            for it in items:
                st = it["store"]
                if st not in by_store or it["current_price"] < by_store[st]["current_price"]:
                    by_store[st] = it
            if len(by_store) < 2:
                continue

            store_items = list(by_store.values())
            prices = [float(x["current_price"]) for x in store_items]
            ref_price = max(prices) if len(prices) == 2 else statistics.median(prices)
            if ref_price <= 0 or is_placeholder_price(ref_price):
                continue

            threshold = max(35.0, min_discount_pct - 7.0) if is_ean else min_discount_pct
            for it in store_items:
                sk_pair = (it["store"], str(it["sku"]))
                if sk_pair in seen_store_sku:
                    continue
                cur = float(it["current_price"])
                drop_pct = round(((ref_price - cur) / ref_price) * 100.0, 2)
                if drop_pct >= threshold and cur < ref_price and drop_pct <= 96.5:
                    seen_store_sku.add(sk_pair)
                    peers = [
                        f"{p['store']} (${p['current_price']:,.0f})"
                        for p in store_items
                        if p["store"] != it["store"]
                    ][:3]
                    tag = f"Arbitraje EAN Exacto ({sig_key.split('::')[1]})" if is_ean else "Arbitraje Real"
                    arbitrage_hits.append(
                        {
                            **it,
                            "is_ean_match": is_ean,
                            "model_signature": sig_key,
                            "market_median": round(ref_price, 2),
                            "arbitrage_discount_pct": drop_pct,
                            "compared_stores": peers,
                            "reason": f"{tag} -{drop_pct:.0f}% vs mercado ({', '.join(peers)})",
                        }
                    )

    # 1) Exact barcode matches take precedence
    _evaluate_buckets(ean_buckets, is_ean=True)
    # 2) Strict model-signature matches fill remaining
    _evaluate_buckets(sig_buckets, is_ean=False)

    arbitrage_hits.sort(key=lambda x: (1 if x.get("is_ean_match") else 0, x["arbitrage_discount_pct"]), reverse=True)
    return arbitrage_hits


def load_price_baseline(path: Path = BASELINE_PATH) -> dict[str, list[Any]]:
    """Loads compact persistent price history: { 'store::sku': [median_price, last_price, last_in_stock, seen_count] }."""
    if not path.exists():
        return {}
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
            if not isinstance(data, dict):
                return {}
            # Purge any legacy sentinel prices on load
            clean: dict[str, list[Any]] = {}
            for k, v in data.items():
                if isinstance(v, list) and len(v) >= 4 and not is_placeholder_price(float(v[0])):
                    clean[k] = v
            return clean
    except Exception:
        return {}


def update_baseline_and_detect_drops(
    conn: sqlite3.Connection,
    path: Path = BASELINE_PATH,
    min_historical_drop_pct: float = 50.0,
    min_restock_drop_pct: float = 40.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """
    Compares current DB prices against persistent price_baseline.json.gz to catch:
      1) historical_drops: price dropped >=50% vs our own saved median (no list_price needed!)
      2) restock_glitches: SKU went out_of_stock -> in_stock at >=40% below saved median/list_price
    Then updates and saves price_baseline.json.gz for future GitHub Actions runs ($0 persistence).
    """
    baseline = load_price_baseline(path)
    rows = conn.execute(
        """
        SELECT store, sku, title, category, current_price, list_price, in_stock, url, image_url
        FROM products
        WHERE current_price > 0 AND current_price < 850000
        """
    ).fetchall()

    historical_drops: list[dict[str, Any]] = []
    restock_glitches: list[dict[str, Any]] = []

    for r in rows:
        cur = float(r["current_price"])
        if is_placeholder_price(cur):
            continue
        key = f"{r['store']}::{r['sku']}"
        in_stock = 1 if r["in_stock"] else 0
        prev = baseline.get(key)

        if prev and len(prev) >= 4:
            prev_median, prev_last, prev_stock, seen = (
                float(prev[0]),
                float(prev[1]),
                int(prev[2]),
                int(prev[3]),
            )
            if is_placeholder_price(prev_median):
                baseline[key] = [round(cur, 2), round(cur, 2), in_stock, 1]
                continue

            if prev_median > 0 and in_stock == 1:
                drop_pct = round(((prev_median - cur) / prev_median) * 100.0, 2)
                if drop_pct >= min_historical_drop_pct:
                    historical_drops.append(
                        {
                            **dict(r),
                            "historical_median": round(prev_median, 2),
                            "historical_drop_pct": drop_pct,
                            "reason": f"Caída histórica -{drop_pct:.0f}% vs precio propio guardado (${prev_median:,.0f})",
                        }
                    )
                elif prev_stock == 0 and drop_pct >= min_restock_drop_pct:
                    restock_glitches.append(
                        {
                            **dict(r),
                            "historical_median": round(prev_median, 2),
                            "restock_drop_pct": drop_pct,
                            "reason": f"Re-stock silencioso -{drop_pct:.0f}% vs histórico (${prev_median:,.0f})",
                        }
                    )

            # Update rolling baseline (slow EMA when price doesn't crash, so a glitch doesn't poison baseline)
            if prev_median > 0 and cur >= prev_median * 0.6:
                new_median = round((prev_median * 0.8) + (cur * 0.2), 2)
            else:
                new_median = prev_median
            baseline[key] = [new_median, round(cur, 2), in_stock, min(seen + 1, 999)]
        else:
            baseline[key] = [round(cur, 2), round(cur, 2), in_stock, 1]

    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=6) as fh:
        json.dump(baseline, fh, separators=(",", ":"))

    historical_drops.sort(key=lambda x: x["historical_drop_pct"], reverse=True)
    restock_glitches.sort(key=lambda x: x["restock_drop_pct"], reverse=True)
    return historical_drops, restock_glitches, len(baseline)
