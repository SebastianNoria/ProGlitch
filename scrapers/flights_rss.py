from __future__ import annotations

import re
from typing import Any

import feedparser
from curl_cffi import requests as cffi_requests

from db.repository import RadarRepository, utc_now_iso
from detector.ai_filter import GeminiSemanticFilter
from notifier.telegram import TelegramNotifier

DEFAULT_FLIGHT_FEEDS = [
    ("fly4free", "https://www.fly4free.com/flights/flight-deals/feed/"),
    ("travel_dealz", "https://travel-dealz.com/feed/"),
    ("theflightdeal", "https://www.theflightdeal.com/feed/"),
    ("secret_flying", "https://www.secretflying.com/feed/"),
]

# Estrictamente SALIENDO de AICM (MEX), AIFA (NLU) o Toluca (TLC) hacia cualquier parte del mundo
MX_AIRPORT_PATTERNS = {
    "MEX (AICM)": re.compile(r"\bMEX\b|(?i:\b(?:AICM|CDMX|Mexico City|Ciudad de M[eé]xico)\b)"),
    "NLU (AIFA)": re.compile(r"\bNLU\b|(?i:\b(?:AIFA|Felipe [AÁ]ngeles|Santa Luc[ií]a)\b)"),
    "TLC (Toluca)": re.compile(r"\bTLC\b|(?i:\bToluca\b)"),
}

DEPARTURE_FROM_VALLEY_RE = re.compile(
    r"(?i:(?:from|desde|ex[- ]|departing)\s+(?:Mexico City|Ciudad de M[eé]xico|CDMX|MEX|NLU|AIFA|TLC|Toluca))|"
    r"(?:MEX|NLU|TLC)\s*(?:to|a|-|–|—|→)\s*[A-Z]",
)

ERROR_OR_PREMIUM_RE = re.compile(
    r"\b(error fare|mistake fare|business class|first class|cheap|fare cut|roundtrip)\b",
    re.IGNORECASE,
)


def detect_mx_airports(text: str) -> list[str]:
    if not DEPARTURE_FROM_VALLEY_RE.search(text):
        return []
    return [code for code, pat in MX_AIRPORT_PATTERNS.items() if pat.search(text)]


def run_flights_monitor(
    repo: RadarRepository,
    ai_filter: GeminiSemanticFilter | None = None,
    notifier: TelegramNotifier | None = None,
    feeds: list[tuple[str, str]] = DEFAULT_FLIGHT_FEEDS,
) -> list[dict[str, Any]]:
    """
    Phase 3 Error Fares monitor: reads live RSS/Atom feeds from Secret Flying & FlyerTalk,
    filters MX-relevant deals, optionally evaluates with Gemini AI and alerts Telegram.
    """
    saved: list[dict[str, Any]] = []
    session = cffi_requests.Session(impersonate="chrome")
    try:
        for source, feed_url in feeds:
            try:
                resp = session.get(
                    feed_url,
                    timeout=20,
                    headers={"Accept": "application/rss+xml, application/xml, text/xml, */*"},
                )
                if resp.status_code >= 400:
                    print(f"  [FLIGHTS WARN] {source}: HTTP {resp.status_code}")
                    continue
                parsed = feedparser.parse(resp.text)
            except Exception as exc:
                print(f"  [FLIGHTS WARN] {source}: {exc}")
                continue

            entries = parsed.entries or []
            print(f"  [FLIGHTS] {source}: {len(entries)} entradas leídas en vivo")

            for entry in entries[:40]:
                guid = str(entry.get("id") or entry.get("link") or entry.get("title") or "").strip()
                if not guid or repo.flight_deal_exists(guid):
                    continue

                title = str(entry.get("title") or "").strip()
                summary = re.sub(r"<[^>]+>", " ", str(entry.get("summary") or ""))
                summary = " ".join(summary.split())[:800]
                link = str(entry.get("link") or feed_url).strip()
                published = str(entry.get("published") or entry.get("updated") or "")

                combined = f"{title} {summary}"
                airports = detect_mx_airports(combined)
                is_mx_or_major_error = bool(airports) or (
                    source == "secret_flying" and bool(ERROR_OR_PREMIUM_RE.search(combined)) and "mexico" in combined.lower()
                )
                if not is_mx_or_major_error:
                    continue

                ai_is_deal = None
                ai_conf = None
                ai_reason = None
                notified_at = None

                if ai_filter and ai_filter.is_configured:
                    ev = ai_filter.evaluate_flight_deal(title, summary, link)
                    if ev.evaluated:
                        ai_is_deal = 1 if ev.is_relevant_deal else 0
                        ai_conf = ev.confidence
                        ai_reason = ev.reason
                        if ev.is_relevant_deal and ev.confidence >= 75 and notifier and notifier.is_configured:
                            ok, _ = notifier.send_flight_alert(
                                {
                                    "source": source,
                                    "title": title,
                                    "url": link,
                                    "origin_airports": ", ".join(airports),
                                },
                                ai_confidence=ev.confidence,
                                ai_reason=ev.reason,
                            )
                            if ok:
                                notified_at = utc_now_iso()

                deal_record = {
                    "source": source,
                    "guid": guid,
                    "title": title,
                    "summary": summary,
                    "url": link,
                    "origin_airports": ", ".join(airports),
                    "published_at": published,
                    "ai_is_deal": ai_is_deal,
                    "ai_confidence": ai_conf,
                    "ai_reason": ai_reason,
                    "notified_at": notified_at,
                    "scraped_at": utc_now_iso(),
                }
                repo.insert_flight_deal(deal_record)
                saved.append(deal_record)
    finally:
        session.close()
    return saved
