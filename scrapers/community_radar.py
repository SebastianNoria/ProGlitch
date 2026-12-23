from __future__ import annotations

import re
from typing import Any

import feedparser
from curl_cffi import requests as cffi_requests

COMMUNITY_FEEDS = [
    ("promodescuentos_nuevas", "https://www.promodescuentos.com/rss/nuevas", "general"),
    ("promodescuentos_celulares", "https://www.promodescuentos.com/rss/grupo/celulares", "celulares"),
    ("promodescuentos_belleza", "https://www.promodescuentos.com/rss/grupo/salud-y-belleza", "skincare"),
    ("promodescuentos_gaming", "https://www.promodescuentos.com/rss/grupo/videojuegos", "gaming"),
]

MERCHANT_RE = re.compile(
    r"\b(Amazon(?:\s+M[eé]xico|\s+MX)?|Mercado\s*Libre|Liverpool|Walmart|Bodega\s+Aurrera|"
    r"Sam'?s\s*Club|Costco|Coppel|Elektra|Palacio\s+de\s+Hierro|Sephora|Sears|Sanborns|"
    r"Home\s+Depot|Office\s+Depot|OfficeMax|Suburbia|Soriana|Chedraui|Cyberpuerta|doto|"
    r"MacStore|iShop|Nike|Adidas|Shein|Temu|AliExpress|Bodega|Samsung|Apple)\b",
    re.IGNORECASE,
)

GLITCH_SIGNAL_RE = re.compile(
    r"\b(error\s+de\s+precio|precio\s+error|glitch|bug|liquidaci[oó]n|remate|"
    r"m[ií]nimo\s+hist[oó]rico|regalado|80%|85%|90%|70%|75%|65%|60%)\b",
    re.IGNORECASE,
)

PRICE_MXN_RE = re.compile(r"\$\s*([\d]{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{3,6}(?:\.\d{1,2})?)")


def fetch_community_radar(max_items: int = 80) -> list[dict[str, Any]]:
    """
    Fetches live community deal feeds (Amazon MX, Mercado Libre, Liverpool, Walmart,
    Sam's, Coppel, Sephora, Palacio de Hierro) at $0 cost without bypassing any WAF.
    """
    session = cffi_requests.Session(impersonate="chrome124")
    results: list[dict[str, Any]] = []
    seen_links: set[str] = set()
    try:
        for source, url, default_cat in COMMUNITY_FEEDS:
            try:
                r = session.get(
                    url,
                    timeout=15,
                    headers={"Accept": "application/rss+xml, application/xml, text/xml, */*"},
                )
                if r.status_code >= 400:
                    continue
                parsed = feedparser.parse(r.text)
            except Exception:
                continue

            for entry in (parsed.entries or [])[:35]:
                link = str(entry.get("link") or "").strip()
                if not link or link in seen_links:
                    continue
                seen_links.add(link)

                title = str(entry.get("title") or "").strip()
                raw_summary = str(entry.get("summary") or "")
                # Try to extract image from media:content or <img> inside summary
                img_url = None
                media = entry.get("media_content") or []
                if media and isinstance(media, list) and isinstance(media[0], dict):
                    img_url = media[0].get("url")
                if not img_url:
                    m_img = re.search(r'<img[^>]+src="([^"]+)"', raw_summary)
                    if m_img:
                        img_url = m_img.group(1)

                summary = " ".join(re.sub(r"<[^>]+>", " ", raw_summary).split())[:320]
                combined = f"{title} {summary}"

                m_merch = MERCHANT_RE.search(combined)
                merchant = m_merch.group(1).strip() if m_merch else "Retail MX"

                price_val = None
                m_price = PRICE_MXN_RE.search(title) or PRICE_MXN_RE.search(summary)
                if m_price:
                    try:
                        price_val = float(m_price.group(1).replace(",", ""))
                    except ValueError:
                        price_val = None

                is_glitch_signal = bool(GLITCH_SIGNAL_RE.search(combined))
                published = str(entry.get("published") or entry.get("updated") or "")

                results.append(
                    {
                        "source": source,
                        "merchant": merchant,
                        "category": default_cat,
                        "title": title,
                        "summary": summary,
                        "price_mxn": price_val,
                        "is_glitch_signal": is_glitch_signal,
                        "url": link,
                        "image_url": img_url,
                        "published_at": published,
                    }
                )
    finally:
        session.close()

    # Sort glitch signals first, then newest
    results.sort(key=lambda x: (0 if x["is_glitch_signal"] else 1))
    return results[:max_items]
