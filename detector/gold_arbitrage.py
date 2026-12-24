from __future__ import annotations

import re
import sqlite3
from typing import Any

from curl_cffi import requests as cffi_requests

TROY_OUNCE_GRAMS = 31.1034768

# 1) Plated, filled, costume, mixed-silver, or non-gold materials -> NEVER solid gold
NON_SOLID_GOLD_RE = re.compile(
    r"\b(chapa|chapado|ba[ñn]o\s+de\s+oro|laminado|gold\s*plated|gold\s*filled|"
    r"vermeil|acero|inoxidable|titanio|fantas[ií]a|bisuter[ií]a|plata\s+dorada|"
    r"plata\s*925|\.925|925\b|plata\s+y\s+oro|oro\s+y\s+plata|"
    r"aleaci[oó]n|lat[oó]n|cobre|bronce|piel|cuero|caucho|silic[oó]n|cord[oó]n|textil|hilo)\b",
    re.IGNORECASE,
)

# 2) Watches & horology -> total weight includes steel movement, crystal, and bracelet (NOT solid gold weight!)
WATCH_EXCLUSION_RE = re.compile(
    r"(\breloj(?:es)?\b|\bwatch(?:es)?\b|\bcron[oó]grafo\b|\bcuarzo\b|\bautom[aá]tico\b|"
    r"\bco[\-\s]?axial\b|\bdatejust\b|\bseamaster\b|\bspeedmaster\b|\bsubmariner\b|\bbig\s+bang\b|"
    r"\brolex\b|\bomega\b|\bhublot\b|\bmido\b|\btissot\b|\btag\s*heuer\b|\bbreitling\b|"
    r"\blongines\b|\brado\b|\boris\b|\bcorum\b|\bpanerai\b|\biwc\b|\btudor\b|\bseiko\b|"
    r"\bcitizen\b|\bbulova\b|\binvicta\b|\bcasio\b|\b\d{2}\s*mm\b)",
    re.IGNORECASE,
)

# 3) Heavy beads, pearls, opaque stones -> item weight is dominated by non-gold stone/pearl mass
HEAVY_STONE_EXCLUSION_RE = re.compile(
    r"\b(perlas?|madre\s*perla|[oó]nix|cuarzo|[aá]gata|turquesa|coral|jade|"
    r"lapisl[aá]zuli|malaquita|ojo\s+de\s+tigre|aguamarina|piedras?\b|esmalte|murano|cristal|cuentas)\b",
    re.IGNORECASE,
)

# Small faceted precious gems (diamonds, rubies, sapphires, emeralds, small zirconias): deduct 10% weight conservatively
SMALL_GEM_RE = re.compile(
    r"\b(diamantes?|rub[ií](?:es)?|zafiros?|esmeraldas?|circonias?|zirconias?|brillantes?)\b",
    re.IGNORECASE,
)

KARAT_RE = re.compile(
    r"\b(10|12|14|18|21|22|24)\s*(?:k\b|kt\b|kts\b|kilates\b|quilates\b)",
    re.IGNORECASE,
)

GRAMS_RE = re.compile(
    r"(?:peso[:\s]*)?\b(\d{1,3}(?:[\.,]\d{1,2})?)\s*(?:grs?\b|gramos\b|g\b)(?!\s*b\b|\s*hz\b)",
    re.IGNORECASE,
)

# Tienda Dondé pattern: "ORO 14K 2.1 (NUEVO)" -> bare decimal gram weight immediately after 10K/14K/18K
KARAT_BARE_GRAMS_RE = re.compile(
    r"\b(?:10|12|14|18|21|22|24)\s*k\s+(\d{1,2}[\.,]\d{1,2})\b(?!\s*(?:cm|mm|pulg|in))",
    re.IGNORECASE,
)


def fetch_live_gold_spot_mxn_per_gram() -> dict[str, Any]:
    """
    Fetches live international XAU/USD (troy ounce) + live USD/MXN exchange rate
    using zero-key public financial endpoints (Coinbase PAXG LBMA spot + Yahoo Finance COMEX fallback).
    """
    sess = cffi_requests.Session(impersonate="chrome124")
    xau_usd: float | None = None
    usd_mxn: float | None = None
    source_xau = ""
    source_fx = ""

    try:
        try:
            r = sess.get("https://api.coinbase.com/v2/prices/PAXG-USD/spot", timeout=6)
            if r.status_code == 200:
                amt = float(((r.json() or {}).get("data") or {}).get("amount") or 0)
                if 1800.0 <= amt <= 8000.0:
                    xau_usd = amt
                    source_xau = "coinbase_paxg_spot"
        except Exception:
            pass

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

        try:
            r = sess.get("https://open.er-api.com/v6/latest/USD", timeout=6)
            if r.status_code == 200:
                fx = float(((r.json() or {}).get("rates") or {}).get("MXN") or 0)
                if 14.0 <= fx <= 35.0:
                    usd_mxn = fx
                    source_fx = "open_er_api"
        except Exception:
            pass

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
    Real Jeweler Rules:
    Extracts (karat, net_gold_grams, has_small_gem) ONLY for 100% solid-gold jewelry pieces
    (chains, bracelets, wedding bands, rings, pendants, coins).
    Strictly excludes watches, silver+gold mixed items, plated items, and pearl/onyx/bead pieces!
    """
    combined = f"{title or ''} | {specs_text or ''}"
    low = combined.lower()
    if any(w in low for w in ("iphone", "ipad", "samsung", "celular", "laptop", "smartwatch", "bocina", "pantalla")):
        return None
    if NON_SOLID_GOLD_RE.search(combined):
        return None
    if WATCH_EXCLUSION_RE.search(combined):
        return None
    if HEAVY_STONE_EXCLUSION_RE.search(combined):
        return None

    km = KARAT_RE.search(combined)
    if not km:
        return None
    karat = int(km.group(1))

    grams_candidates: list[float] = []
    for gm in GRAMS_RE.finditer(combined):
        raw_num = gm.group(1).replace(",", ".")
        try:
            val = float(raw_num)
        except ValueError:
            continue
        if 0.6 <= val <= 180.0:
            grams_candidates.append(val)

    if not grams_candidates:
        for bm in KARAT_BARE_GRAMS_RE.finditer(combined):
            raw_num = bm.group(1).replace(",", ".")
            try:
                val = float(raw_num)
            except ValueError:
                continue
            if 0.6 <= val <= 90.0:
                grams_candidates.append(val)

    if not grams_candidates:
        return None

    grams = grams_candidates[0]
    has_small_gem = bool(SMALL_GEM_RE.search(combined))
    net_grams = round(grams * (0.90 if has_small_gem else 1.0), 2)
    return karat, net_grams, has_small_gem


def evaluate_item_gold_badge(
    title: str,
    specs_text: str | None,
    current_price: float,
    g24_spot: float,
) -> dict[str, Any] | None:
    """
    Computes live gold melt valuation metadata to bind directly to ANY solid-gold product row in the UI.
    Returns None if item is not verifiable solid gold with weight, or if weight is a clear typo (<0.42x melt).
    """
    if g24_spot <= 0 or current_price <= 0:
        return None
    parsed = parse_gold_karat_and_grams(title, specs_text)
    if not parsed:
        return None
    karat, net_grams, has_gem = parsed
    melt_mxn = round(net_grams * (karat / 24.0) * g24_spot, 2)
    if melt_mxn <= 0:
        return None
    ratio = current_price / melt_mxn
    # Ratio < 0.42 on solid gold is virtually always a catalog weight typo or hollow/stone piece
    if ratio < 0.42 or ratio > 6.0:
        return None
    vs_spot_pct = round((ratio - 1.0) * 100.0, 1)
    paid_per_g = round(current_price / net_grams, 0)
    spot_k_per_g = round(g24_spot * (karat / 24.0), 0)
    sign = "+" if vs_spot_pct >= 0 else ""
    return {
        "karat": karat,
        "grams": net_grams,
        "melt_mxn": round(melt_mxn, 0),
        "melt_value_mxn": round(melt_mxn, 0),
        "ratio": round(ratio, 3),
        "vs_spot_pct": vs_spot_pct,
        "paid_per_g": paid_per_g,
        "spot_per_g": spot_k_per_g,
        "below_spot": ratio <= 1.0,
        "label": f"Oro {karat}K · {net_grams}g · Fundición ${melt_mxn:,.0f} ({sign}{vs_spot_pct:.0f}% vs spot)",
    }


def find_gold_spot_arbitrage(
    conn: sqlite3.Connection,
    spot_info: dict[str, Any] | None = None,
    max_price_to_melt_ratio: float = 1.15,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Scans all in-stock solid-gold jewelry & pawnshop items in SQLite against live XAU/MXN spot value.
    Only flags 100% solid-gold items (excluding watches, pearls, mixed silver) selling at <= 1.15x melt value.
    """
    spot = spot_info if (spot_info and spot_info.get("ok")) else fetch_live_gold_spot_mxn_per_gram()
    if not spot.get("ok"):
        return [], spot

    g24 = float(spot["mxn_per_gram_24k"])
    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
    specs_col = "specs_text" if "specs_text" in cols else "NULL AS specs_text"
    rows = conn.execute(
        f"""
        SELECT store, sku, title, category, current_price, list_price, url, image_url, {specs_col}
        FROM products
        WHERE in_stock = 1
          AND current_price >= 400
          AND category != 'relojeria'
          AND (
            category IN ('joyeria', 'empeno')
            OR lower(title) LIKE '%10k%'
            OR lower(title) LIKE '%14k%'
            OR lower(title) LIKE '%18k%'
            OR lower(title) LIKE '%kilates%'
          )
        """
    ).fetchall()

    hits: list[dict[str, Any]] = []
    for r in rows:
        cur_price = float(r["current_price"])
        badge = evaluate_item_gold_badge(r["title"], r["specs_text"], cur_price, g24)
        if not badge:
            continue
        ratio = badge["ratio"]
        if ratio > max_price_to_melt_ratio:
            continue

        melt_val = float(badge["melt_mxn"])
        below_spot_pct = round((1.0 - ratio) * 100.0, 1)

        if ratio <= 1.01:
            tier = "error_humano"
            signal = (
                f"Oro Bajo Spot (-{max(1.0, below_spot_pct):.0f}% vs fundición)"
                if ratio < 0.995
                else "Oro a Precio Spot Puro"
            )
        else:
            tier = "remate_fuerte"
            signal = f"Oro {badge['karat']}K (+{badge['vs_spot_pct']:.0f}% vs spot)"

        # Honest reference price: pure melt value if below spot, or conservative 1.35x solid-gold pawnshop market value
        ref_val = round(melt_val if ratio < 1.0 else melt_val * 1.35, 2)
        disc_vs_ref = round(((ref_val - cur_price) / ref_val) * 100.0, 1)

        hits.append(
            {
                "store": r["store"],
                "sku": r["sku"],
                "category": r["category"],
                "title": r["title"],
                "tier": tier,
                "signal": signal,
                "gold_eval": badge,
                "karat": badge["karat"],
                "net_grams": badge["grams"],
                "melt_value_mxn": melt_val,
                "price_to_melt_ratio": ratio,
                "detected_price": cur_price,
                "reference_price": ref_val,
                "discount_pct": max(below_spot_pct, disc_vs_ref),
                "url": r["url"],
                "image_url": r["image_url"],
                "reason": badge["label"],
            }
        )

    hits.sort(key=lambda x: (x["price_to_melt_ratio"], -x["melt_value_mxn"]))
    return hits, spot
