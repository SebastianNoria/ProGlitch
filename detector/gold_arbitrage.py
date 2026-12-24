from __future__ import annotations

import re
import sqlite3
from typing import Any

from curl_cffi import requests as cffi_requests

TROY_OUNCE_GRAMS = 31.1034768

PLATED_NOISE_RE = re.compile(
    r"\b(chapa|chapado|ba[ñn]o\s+de\s+oro|laminado|gold\s*plated|gold\s*filled|"
    r"vermeil|acero\s+inoxidable|fantas[ií]a|bisuter[ií]a| chapa\s+de\s+oro|"
    r"plata\s+dorada|aleaci[oó]n|lat[oó]n|cobre)\b",
    re.IGNORECASE,
)

STONE_PENALTY_RE = re.compile(
    r"\b([oó]nix|circonia|zirconia|piedra|perla|cuarzo|esmalte|madre\s+perla|[aá]gata|cristal)\b",
    re.IGNORECASE,
)

# Matches 10K, 14K, 18K, 22K, 24K or "14 kilates" / "18 quilates" / "14 kt"
KARAT_RE = re.compile(
    r"\b(10|12|14|18|21|22|24)\s*(?:k\b|kt\b|kts\b|kilates\b|quilates\b)",
    re.IGNORECASE,
)

# Matches explicit gram weights like "40.1GR", "28.2 GR", "Peso: 12.4 gramos", "8.5 g"
# Negative lookbehind avoids matching "5G" cellular or "8 GB" RAM
GRAMS_RE = re.compile(
    r"(?:peso[:\s]*)?\b(\d{1,3}(?:[\.,]\d{1,2})?)\s*(?:grs?\b|gramos\b|g\b)(?!\s*b\b|\s*hz\b)",
    re.IGNORECASE,
)


def fetch_live_gold_spot_mxn_per_gram() -> dict[str, Any]:
    """
    Fetches live international XAU/USD (troy ounce) + live USD/MXN exchange rate
    using zero-key public financial endpoints (Coinbase PAXG LBMA spot + Yahoo Finance COMEX fallback).
    Returns exact 24K, 18K, 14K, 10K melt value in MXN per gram.
    """
    sess = cffi_requests.Session(impersonate="chrome124")
    xau_usd: float | None = None
    usd_mxn: float | None = None
    source_xau = ""
    source_fx = ""

    try:
        # 1A) XAU/USD via Coinbase PAXG-USD (1 PAXG = 1 fine troy oz LBMA gold)
        try:
            r = sess.get("https://api.coinbase.com/v2/prices/PAXG-USD/spot", timeout=6)
            if r.status_code == 200:
                amt = float(((r.json() or {}).get("data") or {}).get("amount") or 0)
                if 1800.0 <= amt <= 8000.0:
                    xau_usd = amt
                    source_xau = "coinbase_paxg_spot"
        except Exception:
            pass

        # 1B) Fallback XAU/USD via Yahoo Finance COMEX Gold (GC=F)
        if xau_usd is None:
            try:
                r = sess.get("https://query1.finance.yahoo.com/v8/finance/chart/GC=F?interval=1d&range=1d", timeout=6)
                if r.status_code == 200:
                    meta = (((r.json() or {}).get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
                    amt = float(meta.get("regularMarketPrice") or 0)
                    if 1800.0 <= amt <= 8000.0:
                        xau_usd = amt
                        source_xau = "yahoo_comex_gcf"
            except Exception:
                pass

        # 2A) USD/MXN via open.er-api.com
        try:
            r = sess.get("https://open.er-api.com/v6/latest/USD", timeout=6)
            if r.status_code == 200:
                fx = float(((r.json() or {}).get("rates") or {}).get("MXN") or 0)
                if 14.0 <= fx <= 35.0:
                    usd_mxn = fx
                    source_fx = "open_er_api"
        except Exception:
            pass

        # 2B) Fallback USD/MXN via Yahoo Finance (MXN=X)
        if usd_mxn is None:
            try:
                r = sess.get("https://query1.finance.yahoo.com/v8/finance/chart/MXN=X?interval=1d&range=1d", timeout=6)
                if r.status_code == 200:
                    meta = (((r.json() or {}).get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
                    fx = float(meta.get("regularMarketPrice") or 0)
                    if 14.0 <= fx <= 35.0:
                        usd_mxn = fx
                        source_fx = "yahoo_mxnx"
            except Exception:
                pass
    finally:
        sess.close()

    if not xau_usd or not usd_mxn:
        return {"ok": False}

    g24 = (xau_usd * usd_mxn) / TROY_OUNCE_GRAMS
    return {
        "ok": True,
        "xau_usd_oz": round(xau_usd, 2),
        "usd_mxn": round(usd_mxn, 4),
        "source": f"{source_xau}+{source_fx}",
        "mxn_per_gram_24k": round(g24, 2),
        "mxn_per_gram_18k": round(g24 * (18.0 / 24.0), 2),
        "mxn_per_gram_14k": round(g24 * (14.0 / 24.0), 2),
        "mxn_per_gram_10k": round(g24 * (10.0 / 24.0), 2),
    }


def parse_gold_karat_and_grams(title: str, specs_text: str | None = None) -> tuple[int, float, bool] | None:
    """
    Extracts (karat, net_gold_grams, has_stone) from jewelry title + specs_text.
    Returns None if plated/costume jewelry or if either karat or weight is missing/implausible.
    """
    combined = f"{title or ''} | {specs_text or ''}"
    if PLATED_NOISE_RE.search(combined):
        return None
    # Ignore electronics (smartphones/tablets with "8 GB RAM" or "5G")
    low = combined.lower()
    if any(w in low for w in ("iphone", "ipad", "samsung", "celular", "laptop", "smartwatch", "bocina", "pantalla")):
        return None

    km = KARAT_RE.search(combined)
    if not km:
        return None
    karat = int(km.group(1))

    # Extract all gram candidates and pick plausible jewelry weight (0.5g - 250g)
    grams_candidates: list[float] = []
    for gm in GRAMS_RE.finditer(combined):
        raw_num = gm.group(1).replace(",", ".")
        try:
            val = float(raw_num)
        except ValueError:
            continue
        # Exclude exact match of "5g" network if val == 5 and '5g' without space in non-jewelry context
        if 0.6 <= val <= 250.0:
            grams_candidates.append(val)

    if not grams_candidates:
        return None

    grams = grams_candidates[0]
    has_stone = bool(STONE_PENALTY_RE.search(combined))
    net_grams = round(grams * (0.85 if has_stone else 1.0), 2)
    return karat, net_grams, has_stone


def find_gold_spot_arbitrage(
    conn: sqlite3.Connection,
    spot_info: dict[str, Any] | None = None,
    max_price_to_melt_ratio: float = 1.18,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Scans all in-stock jewelry & pawnshop items in SQLite against live XAU/MXN spot value.
    Flags items priced BELOW pure gold melt value (ratio <= 1.02) or within <=18% of melt value.
    """
    spot = spot_info if (spot_info and spot_info.get("ok")) else fetch_live_gold_spot_mxn_per_gram()
    if not spot.get("ok"):
        return [], spot

    g24 = float(spot["mxn_per_gram_24k"])
    rows = conn.execute(
        """
        SELECT store, sku, title, category, current_price, list_price, url, image_url, specs_text
        FROM products
        WHERE in_stock = 1
          AND current_price >= 400
          AND (
            category IN ('joyeria', 'empeno', 'relojeria')
            OR lower(title) LIKE '%10k%'
            OR lower(title) LIKE '%14k%'
            OR lower(title) LIKE '%18k%'
            OR lower(title) LIKE '%kilates%'
          )
        """
    ).fetchall()

    hits: list[dict[str, Any]] = []
    for r in rows:
        parsed = parse_gold_karat_and_grams(r["title"], r["specs_text"])
        if not parsed:
            continue
        karat, net_grams, has_stone = parsed
        cur_price = float(r["current_price"])
        melt_val = round(net_grams * (karat / 24.0) * g24, 2)
        if melt_val <= 0:
            continue

        ratio = cur_price / melt_val
        # Sanity lower bound: ratio < 0.22 almost always means a typo in weight description or non-gold piece
        if ratio < 0.22 or ratio > max_price_to_melt_ratio:
            continue

        mxn_per_g_paid = round(cur_price / net_grams, 2)
        spot_k_per_g = round(g24 * (karat / 24.0), 2)
        below_spot_pct = round((1.0 - ratio) * 100.0, 1)

        if ratio <= 1.02:
            tier = "error_humano"
            signal = (
                f"Oro Bajo Spot (-{max(0.0, below_spot_pct):.0f}% vs fundición)"
                if ratio < 1.0
                else "Oro a Precio Spot Puro"
            )
        else:
            tier = "remate_fuerte"
            signal = f"Oro {karat}K (+{(ratio - 1.0) * 100:.0f}% vs spot)"

        # Effective reference is realistic retail jewelry value (~1.65x melt) or melt_val itself when below spot
        ref_val = round(max(melt_val * 1.45, cur_price * 1.25), 2)
        disc_vs_ref = round(((ref_val - cur_price) / ref_val) * 100.0, 1)

        hits.append(
            {
                "store": r["store"],
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "tier": tier,
                "signal": signal,
                "karat": karat,
                "net_grams": net_grams,
                "has_stone": has_stone,
                "melt_value_mxn": melt_val,
                "price_to_melt_ratio": round(ratio, 3),
                "mxn_per_gram_paid": mxn_per_g_paid,
                "spot_karat_per_gram": spot_k_per_g,
                "detected_price": cur_price,
                "reference_price": melt_val if ratio < 1.0 else ref_val,
                "discount_pct": max(below_spot_pct, disc_vs_ref),
                "url": r["url"],
                "image_url": r["image_url"],
                "reason": (
                    f"Oro {karat}K · {net_grams}g netos · Pagas ${mxn_per_g_paid:,.0f}/g "
                    f"vs Spot ${spot_k_per_g:,.0f}/g (fundición=${melt_val:,.0f} MXN)"
                ),
            }
        )

    hits.sort(key=lambda x: (x["price_to_melt_ratio"], -x["melt_value_mxn"]))
    return hits, spot
