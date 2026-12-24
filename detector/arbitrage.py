from __future__ import annotations

import gzip
import json
import re
import sqlite3
import statistics
from pathlib import Path
from typing import Any

from detector.math_filter import is_placeholder_price

BASELINE_PATH = Path("data/price_baseline.json.gz")

# Brands + model patterns for reliable cross-store matching across electronics, white goods, tools & home
BRAND_RE = re.compile(
    r"\b(apple|iphone|ipad|macbook|airpods|samsung|galaxy|xiaomi|redmi|poco|motorola|moto|"
    r"sony|lg|tcl|hisense|whirlpool|maytag|mabe|daewoo|winia|acros|frigidaire|electrolux|"
    r"mirage|carrier|york|rheem|calorex|teka|oster|koblenz|ninja|dyson|breville|smeg|"
    r"kitchenaid|t-fal|tfal|philips|panasonic|sharp|sansui|jvc|roku|"
    r"gopro|dji|canon|nikon|fujifilm|instax|garmin|casio|g-shock|seiko|citizen|"
    r"bulova|tissot|fossil|invicta|swatch|mido|orient|fender|bose|jbl|marshall|sonos|"
    r"ecoflow|ugreen|anker|huawei|honor|oppo|realme|asus|acer|lenovo|hp|dell|msi|"
    r"nintendo|playstation|xbox|makita|dewalt|bosch|milwaukee|karcher|truper|"
    r"italika|vento|benotto|sealy|restonic|spring\s*air|luuna|emma)\b",
    re.IGNORECASE,
)

# Model tokens must contain at least one digit (e.g., lma79114vbak0, 7mmvw5035pw, wf20t6000aw, 75s551g)
MODEL_TOKEN_RE = re.compile(r"\b[a-z]{0,6}\d[a-z0-9\-]{1,16}\b", re.IGNORECASE)

# Measurement / capacity / pack tokens that must NEVER act as model identifiers
MEASUREMENT_TOKEN_RE = re.compile(
    r"^(?:\d+(?:x\d+)?(?:kg|kgs|g|gr|mg|ml|l|lt|lts|cm|mm|m|mts|in|pulg|pulgadas|pies|ft|"
    r"btu|btus|ton|tons|w|kw|v|volt|volts|hz|mah|ah|cc|hp|pz|pzs|piezas|pza|gb|tb|mb|"
    r"k|p|fps|mp|ch|vel|niveles|ciclos|programas|puertas|quemadores|personas|plazas)|"
    r"202[0-7]|1080p|720p|2160p|4k|8k|5g|4g|3g|wifi\d?|bt\d?)$",
    re.IGNORECASE,
)

ACCESSORY_NOISE_RE = re.compile(
    r"\b(funda|case|mica|cristal|templado|cable|cargador|adaptador|correa|extensible|"
    r"refacci[oó]n|repuesto|filtro|manguera|tapa|perilla|soporte|base|estuche|protector|"
    r"bater[ií]a|power\s*bank|magsafe|pila|control\s+remoto|eliminador|arn[eé]s|forro|cubierta|"
    r"bolsa\s+para|mochila\s+para|paquete\s+de\s+\d+|kit\s+de\s+instalaci[oó]n|\bpara\s+iphone\b|\bpara\s+ipad\b)\b",
    re.IGNORECASE,
)

REFURB_RE = re.compile(
    r"\b(semi\s*nuevo|seminuevo|reacondicionado|refurbished|renovad[oa]|usado|grado\s*[abc]|open\s*box|outlet|pre[\-\s]?owned|exhibici[oó]n)\b",
    re.IGNORECASE,
)

# Pawnshops and refurbished-electronics specialists default to "semi" condition unless explicitly "(NUEVO)"
REFURB_DEFAULT_STORES = {
    "tiendadonde",
    "montepiedad",
    "prestamo_express_relojeria",
    "prestamo_express_joyeria",
    "clevercel",
    "proambi_apple",
    "tucelmx_apple",
    "rematech_apple",
    "smartbamboo_refurb",
}

APPLE_LINE_RE = re.compile(
    r"\b(iphone\s*(?:se|xr|xs|x|\d{1,2}(?:\s*(?:pro\s*max|pro|plus|mini|air|e))?)|"
    r"iphone\s+air|"
    r"ipad\s*(?:pro|air|mini)\s*(?:m[1-5]|\d{1,2})?|"
    r"ipad\s+\d{1,2}|"
    r"macbook\s*(?:pro|air)\s*(?:m[1-5]|intel|core)?|"
    r"airpods\s*(?:pro\s*\d?|max|\d))\b",
    re.IGNORECASE,
)


def max_plausible_price_mxn(title: str, category: str = "") -> float:
    """
    Physical Market-Truth Sanity Ceiling (MXN):
    Prevents currency-multiplied baselines (e.g. USD * 19.6 on already-MXN prices -> $107,673 iPhone)
    or absurd fake crossed-out list prices from ever passing as real historical/reference prices.
    """
    t = (title or "").lower()
    is_semi = bool(REFURB_RE.search(t))
    if "airpods" in t:
        return 16500.0
    if "iphone" in t:
        return 34500.0 if is_semi else 52000.0
    if "apple watch" in t:
        return 22000.0 if is_semi else 30000.0
    if "ipad" in t:
        return 42000.0 if is_semi else 65000.0
    if "macbook" in t:
        return 78000.0 if is_semi else 125000.0
    if category in ("lavadoras", "parrillas") and "combo" not in t and "centro de lavado" not in t:
        return 65000.0
    return 450000.0


def is_strong_mpn(tok: str) -> bool:
    """True when token looks like an exact manufacturer part/model number (e.g. lma79114vbak0, 75s551g, wf20t6000aw)."""
    has_alpha = any(c.isalpha() for c in tok)
    digit_count = sum(1 for c in tok if c.isdigit())
    return len(tok) >= 6 and has_alpha and digit_count >= 2


def extract_model_signature(title: str, store: str = "", specs_text: str = "") -> str | None:
    """
    Arbitrage v3: Produces a strict 'condition::brand::exact_model' fingerprint.
      - Separates NUEVO vs SEMINUEVO/REACONDICIONADO/OUTLET/PAWNSHOP so used/refurb never compares against sealed new.
      - For Apple devices, requires exact generation + chip/number + storage capacity.
      - Strips capacity/measurement noise ('19kg', '20kg', '75pulgadas', '127v') so identical MPNs across
        Sears, Home Depot, Chedraui, Elektra, Costco, Sodimac, and Whirlpool match 1:1.
    """
    if not title or ACCESSORY_NOISE_RE.search(title):
        return None
    clean = re.sub(r"[^\w\s\-]", " ", title.lower())
    clean = re.sub(
        r"\b(\d{1,5})\s+(kg|kgs|g|gr|ml|lt|lts|cm|mm|pulgadas|pulg|pies|btu|btus|w|kw|v|hz|gb|tb|mah|cc|pz|pzs)\b",
        r"\1\2",
        clean,
    )
    explicit_new = "(nuevo)" in title.lower() or "sellado" in title.lower()
    is_semi = bool(REFURB_RE.search(clean)) or bool(REFURB_RE.search(specs_text or "")) or (store in REFURB_DEFAULT_STORES and not explicit_new)
    condition = "semi" if is_semi else "new"

    # Strict Apple generation + chip + storage matching
    apple_m = APPLE_LINE_RE.search(clean)
    if apple_m:
        gen = re.sub(r"\s+", "-", apple_m.group(1).strip())
        # Distinguish chip generation on iPad / MacBook (e.g. M1 vs M3 vs M5 vs Intel) so Intel never matches M5!
        chip_m = re.search(r"\b(m[1-5](?:\s*(?:pro|max))?|intel|core\s*i[3579]|a\d{4})\b", clean)
        chip = re.sub(r"\s+", "", chip_m.group(1)) if chip_m and chip_m.group(1) not in gen else ""
        cap_m = re.search(r"\b(64|128|256|512)gb\b|\b(1|2)tb\b", clean)
        cap = cap_m.group(0) if cap_m else "std"
        chip_part = f"::{chip}" if chip else ""
        return f"{condition}::apple::{gen}{chip_part}::{cap}"

    brand_match = BRAND_RE.search(clean)
    if not brand_match:
        return None
    brand = re.sub(r"\s+", "", brand_match.group(1).lower())
    if brand in ("iphone", "ipad", "macbook", "airpods"):
        return None
    brand_aliases = {
        "galaxy": "samsung",
        "redmi": "xiaomi",
        "poco": "xiaomi",
        "moto": "motorola",
        "tfal": "t-fal",
        "g-shock": "casio",
    }
    prefix = brand_aliases.get(brand, brand)

    raw_tokens = MODEL_TOKEN_RE.findall(clean)
    stop_tokens = {
        "110v", "120v", "127v", "220v", "60hz", "50hz", "1pz", "2pz", "3pz",
        "2022", "2023", "2024", "2025", "2026", "4k", "8k", "5g", "4g",
        "64gb", "128gb", "256gb", "512gb", "1tb", "2tb", "8gb", "16gb", "32gb",
        "64", "128", "256", "512", "360", "100",
    }

    strong_mpns: list[str] = []
    tokens: list[str] = []
    for tok in raw_tokens:
        t = tok.replace("-", "").lower()
        if t in stop_tokens or len(t) < 3 or t == prefix:
            continue
        if MEASUREMENT_TOKEN_RE.match(t) or t.isdigit():
            continue
        if is_strong_mpn(t):
            # Canonicalize trailing country suffix like 'ffxzx' -> keep first 10-12 core MPN chars if very long, or exact
            if t not in strong_mpns:
                strong_mpns.append(t)
        if t not in tokens:
            tokens.append(t)

    # If an explicit manufacturer MPN was found (e.g. lma79114vbak0, 7mmvw5035pw, wf20t6000aw, 75s551g), use it directly!
    if strong_mpns:
        return f"{condition}::{prefix}::mpn::{strong_mpns[0]}"

    if len(tokens) < 2:
        return None
    return f"{condition}::{prefix}::{'-'.join(sorted(tokens[:2]))}"


def detect_fake_multiplier_stores(
    conn: sqlite3.Connection,
    min_discounted_skus: int = 20,
    uniformity_threshold: float = 0.65,
) -> set[str]:
    """
    Anti-Smoke Detector: Identifies stores running systematic fake `list_price` inflation scripts
    (e.g. multiplying `current_price * 5.0` across hundreds of SKUs to display a fake `-80%` badge).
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


def build_market_floor_index(conn: sqlite3.Connection, min_price_mxn: float = 300.0) -> dict[str, tuple[float, str]]:
    """
    Builds a live index of the CHEAPEST real selling price in Mexico for every EAN and Brand+MPN/Model:
      { identity_key: (lowest_price_mxn, cheapest_store_id) }
    Used to verify Promociones so we NEVER promote a $13,000 washer as a 'deal' when another store sells it at $10,000!
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
    ean_col = "ean" if "ean" in cols else "NULL AS ean"
    specs_col = "specs_text" if "specs_text" in cols else "NULL AS specs_text"
    rows = conn.execute(
        f"""
        SELECT store, title, category, current_price, {ean_col}, {specs_col}
        FROM products
        WHERE in_stock = 1 AND current_price >= ? AND current_price < 850000
        """,
        (min_price_mxn,),
    ).fetchall()

    floors: dict[str, tuple[float, str]] = {}
    for r in rows:
        cur = float(r["current_price"] or 0)
        if cur <= 0 or is_placeholder_price(cur):
            continue
        if cur > max_plausible_price_mxn(r["title"], r["category"] or ""):
            continue
        st = r["store"]
        ean_val = str(r["ean"] or "").strip()
        if ean_val and len(ean_val) >= 8:
            k = f"ean::{ean_val}"
            if k not in floors or cur < floors[k][0]:
                floors[k] = (cur, st)
        sig = extract_model_signature(r["title"], store=st, specs_text=str(r["specs_text"] or ""))
        if sig:
            if sig not in floors or cur < floors[sig][0]:
                floors[sig] = (cur, st)
    return floors


def find_cross_store_arbitrage(
    conn: sqlite3.Connection,
    min_discount_pct: float = 28.0,
    min_price_mxn: float = 450.0,
) -> list[dict[str, Any]]:
    """
    Market-Truth Cross-Store Arbitrage ("Beat the 2nd-Cheapest Store" Rule):
      1) Groups identical products across distinct Mexican stores by exact `EAN/GTIN` or strict `Brand+MPN`.
      2) Sorts distinct store selling prices ascending: P_1 <= P_2 <= ... <= P_N.
      3) ONLY P_1 (the #1 cheapest store in Mexico) can qualify, and its reference price is P_2
         (the 2nd-cheapest store's actual selling price — NEVER an inflated crossed-out list_price!).
      4) Requires P_1 to beat P_2 by >=25% (exact EAN), >=28% (exact MPN / Apple gen+storage), or >=38% (2-token model).
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
    ean_col = "ean" if "ean" in cols else "NULL AS ean"
    specs_col = "specs_text" if "specs_text" in cols else "NULL AS specs_text"
    rows = conn.execute(
        f"""
        SELECT store, sku, title, category, current_price, list_price, in_stock, url, image_url, {ean_col}, {specs_col}
        FROM products
        WHERE in_stock = 1 AND current_price >= ? AND current_price < 850000
        """,
        (min_price_mxn,),
    ).fetchall()

    ean_buckets: dict[str, list[dict[str, Any]]] = {}
    sig_buckets: dict[str, list[dict[str, Any]]] = {}

    for r in rows:
        d = dict(r)
        cur = float(d["current_price"] or 0)
        if is_placeholder_price(cur):
            continue
        if cur > max_plausible_price_mxn(d["title"], d.get("category") or ""):
            continue
        ean_val = (d.get("ean") or "").strip()
        if ean_val and len(ean_val) >= 8 and ean_val.isdigit():
            ean_buckets.setdefault(f"ean::{ean_val}", []).append(d)
        sig = extract_model_signature(d["title"], store=d["store"], specs_text=str(d.get("specs_text") or ""))
        if sig:
            sig_buckets.setdefault(sig, []).append(d)

    arbitrage_hits: list[dict[str, Any]] = []
    seen_store_sku: set[tuple[str, str]] = set()

    def _evaluate_buckets(buckets: dict[str, list[dict[str, Any]]], is_ean: bool) -> None:
        for sig_key, items in buckets.items():
            by_store: dict[str, dict[str, Any]] = {}
            for it in items:
                st = it["store"]
                if st not in by_store or float(it["current_price"]) < float(by_store[st]["current_price"]):
                    by_store[st] = it
            if len(by_store) < 2:
                continue

            ordered = sorted(by_store.values(), key=lambda x: float(x["current_price"]))
            winner = ordered[0]
            second_best = ordered[1]

            p1 = float(winner["current_price"])
            p2 = float(second_best["current_price"])
            if p1 <= 0 or p2 <= p1 or is_placeholder_price(p2):
                continue
            if p2 > max_plausible_price_mxn(second_best["title"], second_best.get("category") or ""):
                continue

            # Confidence-tiered threshold vs the 2ND-CHEAPEST STORE (P_2)
            is_high_precision_sig = is_ean or ("::mpn::" in sig_key) or ("::apple::" in sig_key and not sig_key.endswith("::std"))
            req_pct = max(24.0, min_discount_pct - 3.0) if is_ean else (min_discount_pct if is_high_precision_sig else max(38.0, min_discount_pct + 10.0))

            drop_vs_second = round(((p2 - p1) / p2) * 100.0, 2)
            if drop_vs_second < req_pct or drop_vs_second > 94.0:
                continue

            sk_pair = (winner["store"], str(winner["sku"]))
            if sk_pair in seen_store_sku:
                continue
            seen_store_sku.add(sk_pair)

            all_prices = [float(x["current_price"]) for x in ordered]
            med_price = round(statistics.median(all_prices), 2)
            peers = [f"{p['store']} (${float(p['current_price']):,.0f})" for p in ordered[1:4]]
            tag = f"Arbitraje EAN ({sig_key.split('::')[1]})" if is_ean else "Arbitraje MPN Exacto" if "::mpn::" in sig_key else "Arbitraje Mercado"

            arbitrage_hits.append(
                {
                    **winner,
                    "is_ean_match": is_ean,
                    "is_mpn_match": "::mpn::" in sig_key or is_ean,
                    "model_signature": sig_key,
                    "second_best_price": round(p2, 2),
                    "second_best_store": second_best["store"],
                    "market_median": med_price,
                    "arbitrage_discount_pct": drop_vs_second,
                    "compared_stores": peers,
                    "reason": f"{tag}: -{drop_vs_second:.0f}% vs 2da tienda más barata ({', '.join(peers)})",
                }
            )

    _evaluate_buckets(ean_buckets, is_ean=True)
    _evaluate_buckets(sig_buckets, is_ean=False)

    arbitrage_hits.sort(
        key=lambda x: (1 if x.get("is_ean_match") else 0, 1 if x.get("is_mpn_match") else 0, x["arbitrage_discount_pct"]),
        reverse=True,
    )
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
    min_historical_drop_pct: float = 45.0,
    min_restock_drop_pct: float = 38.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """
    Compares current DB prices against persistent price_baseline.json.gz with TWO anti-hallucination guards:
      1) Physical Category Ceiling Guard (`max_plausible_price_mxn`): resets any baseline that exceeded physical reality
         (e.g., USD*19.6 multiplied baselines like $107,673 iPhones).
      2) Store-Wide FX Re-Normalization Guard: if >=4 SKUs in the same store drop by the exact same +/-1.5% ratio
         in one run, recognizes it as a store-wide currency switch (USD -> MXN), resets that store's baseline
         cleanly to MXN, and suppresses false glitch alerts!
    """
    baseline = load_price_baseline(path)
    rows = conn.execute(
        """
        SELECT store, sku, title, category, current_price, list_price, in_stock, url, image_url
        FROM products
        WHERE current_price > 0 AND current_price < 850000
        """
    ).fetchall()

    # Pass 1: Detect uniform store-wide FX re-normalizations (e.g. Shopify Markets switching USD->MXN)
    store_drop_buckets: dict[str, dict[int, int]] = {}
    for r in rows:
        cur = float(r["current_price"])
        if is_placeholder_price(cur):
            continue
        key = f"{r['store']}::{r['sku']}"
        prev = baseline.get(key)
        if not prev or len(prev) < 4:
            continue
        prev_median = float(prev[0])
        ceiling = max_plausible_price_mxn(r["title"], r["category"] or "")
        if prev_median > ceiling or cur > ceiling or prev_median <= 0:
            continue
        drop_pct = ((prev_median - cur) / prev_median) * 100.0
        if drop_pct >= 45.0:
            b = int(round(drop_pct))
            store_drop_buckets.setdefault(r["store"], {})[b] = store_drop_buckets.get(r["store"], {}).get(b, 0) + 1

    fx_shift_stores: set[str] = set()
    for st, buckets in store_drop_buckets.items():
        for center, cnt in buckets.items():
            cluster = buckets.get(center - 1, 0) + cnt + buckets.get(center + 1, 0)
            if cluster >= 4:
                fx_shift_stores.add(st)
                break

    historical_drops: list[dict[str, Any]] = []
    restock_glitches: list[dict[str, Any]] = []

    for r in rows:
        cur = float(r["current_price"])
        if is_placeholder_price(cur):
            continue
        ceiling = max_plausible_price_mxn(r["title"], r["category"] or "")
        if cur > ceiling:
            continue

        key = f"{r['store']}::{r['sku']}"
        in_stock = 1 if r["in_stock"] else 0
        prev = baseline.get(key)

        # Reset poisoned baselines (exceeding physical category ceiling or uniform store FX shift)
        if r["store"] in fx_shift_stores:
            baseline[key] = [round(cur, 2), round(cur, 2), in_stock, 1]
            continue

        if prev and len(prev) >= 4:
            prev_median, prev_last, prev_stock, seen = (
                float(prev[0]),
                float(prev[1]),
                int(prev[2]),
                int(prev[3]),
            )
            if is_placeholder_price(prev_median) or prev_median > ceiling:
                baseline[key] = [round(cur, 2), round(cur, 2), in_stock, 1]
                continue

            if prev_median > 0 and in_stock == 1:
                drop_pct = round(((prev_median - cur) / prev_median) * 100.0, 2)
                if drop_pct >= min_historical_drop_pct and drop_pct <= 95.0:
                    historical_drops.append(
                        {
                            **dict(r),
                            "historical_median": round(prev_median, 2),
                            "historical_drop_pct": drop_pct,
                            "reason": f"Caída histórica -{drop_pct:.0f}% vs precio propio auditado (${prev_median:,.0f})",
                        }
                    )
                elif prev_stock == 0 and drop_pct >= min_restock_drop_pct and drop_pct <= 95.0:
                    restock_glitches.append(
                        {
                            **dict(r),
                            "historical_median": round(prev_median, 2),
                            "restock_drop_pct": drop_pct,
                            "reason": f"Re-stock silencioso -{drop_pct:.0f}% vs histórico auditado (${prev_median:,.0f})",
                        }
                    )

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
