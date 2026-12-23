from __future__ import annotations

import re
from typing import Any

import feedparser
from curl_cffi import requests as cffi_requests

from db.repository import RadarRepository, utc_now_iso
from detector.ai_filter import GeminiSemanticFilter
from notifier.telegram import TelegramNotifier

DEFAULT_FLIGHT_FEEDS = [
    ("vuelax_mx", "https://vuelax.com/feed/"),
    ("promodescuentos_viajes", "https://www.promodescuentos.com/rss/grupo/viajes"),
    ("fly4free", "https://www.fly4free.com/flights/flight-deals/feed/"),
    ("travel_dealz", "https://travel-dealz.com/feed/"),
    ("theflightdeal", "https://www.theflightdeal.com/feed/"),
]

# Salidas desde AICM (MEX), AIFA (NLU), Toluca (TLC), Querétaro (QRO) y Mérida (MID)
MX_AIRPORT_PATTERNS = {
    "MEX (AICM)": re.compile(r"\bMEX\b|(?i:\b(?:AICM|CDMX|Ciudad de M[eé]xico|Mexico City)\b)"),
    "NLU (AIFA)": re.compile(r"\bNLU\b|(?i:\b(?:AIFA|Felipe [AÁ]ngeles|Santa Luc[ií]a)\b)"),
    "TLC (Toluca)": re.compile(r"\bTLC\b|(?i:\bToluca\b)"),
    "QRO (Querétaro)": re.compile(r"\bQRO\b|(?i:\bQuer[eé]taro\b)"),
    "MID (Mérida)": re.compile(r"\bMID\b|(?i:\bM[eé]rida\b)"),
}

DEPARTURE_FROM_MX_RE = re.compile(
    r"(?i:(?:from|desde|saliendo de|ex[- ]|departing|vuelos a|vuelo a|barato a)\s+(?:Mexico City|Ciudad de M[eé]xico|CDMX|MEX|NLU|AIFA|TLC|Toluca|QRO|Quer[eé]taro|M[eé]rida|M[eé]xico))|"
    r"(?:MEX|NLU|TLC|QRO|MID)\s*(?:to|a|-|–|—|→|/)\s*[A-Z]|"
    r"(?i:\b(?:CDMX|AICM|AIFA|Toluca|Quer[eé]taro|M[eé]rida)\b)"
)

# Cualquier aeropuerto o país de Europa
EUROPE_DEST_RE = re.compile(
    r"(?i:\b(?:Europe|Europa|Espa[ñn]a|Spain|Madrid|Barcelona|M[aá]laga|Sevilla|Valencia|Bilbao|Palma|"
    r"Francia|France|Par[ií]s|Lyon|Niza|Marsella|Reino Unido|UK|Londres|London|Manchester|Edimburgo|Edinburgh|"
    r"Italia|Italy|Roma|Rome|Mil[aá]n|Venecia|Venice|Florencia|N[aá]poles|Bolonia|"
    r"Alemania|Germany|Frankfurt|M[uú]nich|Munich|Berl[ií]n|Berlin|Hamburgo|D[uü]sseldorf|"
    r"Pa[ií]ses Bajos|Holanda|[ÁA]msterdam|Amsterdam|B[eé]lgica|Bruselas|Brussels|"
    r"Portugal|Lisboa|Lisbon|Oporto|Porto|Suiza|Zurich|Z[uú]rich|Ginebra|Geneva|"
    r"Austria|Viena|Vienna|Grecia|Greece|Atenas|Athens|Santorini|Mykonos|"
    r"Irlanda|Ireland|Dubl[ií]n|Dublin|Rep[uú]blica Checa|Praga|Prague|Polonia|Varsovia|Warsaw|Cracovia|"
    r"Hungr[ií]a|Budapest|Croacia|Zagreb|Dubrovnik|Split|Turqu[ií]a|Turkey|Estambul|Istanbul|"
    r"Suecia|Estocolmo|Stockholm|Noruega|Oslo|Dinamarca|Copenhague|Copenhagen|Finlandia|Helsinki|Islandia|Reikiavik|Reykjavik)\b)|"
    r"\b(?:MAD|BCN|AGP|SVQ|VLC|BIO|PMI|CDG|ORY|NCE|LYS|LHR|LGW|MAN|EDI|FCO|MXP|VCE|NAP|BLQ|"
    r"FRA|MUC|BER|HAM|DUS|AMS|BRU|LIS|OPO|ZRH|GVA|VIE|ATH|DUB|PRG|WAW|KRK|BUD|ZAG|DBV|IST|ARN|OSL|CPH|HEL|KEF)\b"
)

# Cualquier aeropuerto o país de Sudamérica
SOUTH_AMERICA_DEST_RE = re.compile(
    r"(?i:\b(?:South America|Sudam[eé]rica|Suram[eé]rica|Colombia|Bogot[aá]|Medell[ií]n|Cartagena|Cali|Barranquilla|Santa Marta|San Andr[eé]s|"
    r"Per[uú]|Lima|Cusco|Cuzco|Arequipa|Argentina|Buenos Aires|Mendoza|Bariloche|C[oó]rdoba|Ushuaia|Iguaz[uú]|"
    r"Chile|Santiago|Patagonia|Atacama|Brasil|Brazil|S[aã]o Paulo|R[ií]o de Janeiro|Rio de Janeiro|Florian[oó]polis|Salvador|Recife|Fortaleza|Brasilia|"
    r"Ecuador|Quito|Guayaquil|Gal[aá]pagos|Uruguay|Montevideo|Punta del Este|Paraguay|Asunci[oó]n|Bolivia|La Paz|Santa Cruz|Uyuni)\b)|"
    r"\b(?:BOG|MDE|CTG|CLO|BAQ|SMR|ADZ|LIM|CUZ|AQP|EZE|AEP|MDZ|BRC|COR|USH|IGR|SCL|GRU|CGH|GIG|SDU|FLN|SSA|REC|FOR|BSB|UIO|GYE|GPS|MVD|ASU|LPB|VVI)\b"
)

ERROR_OR_PREMIUM_RE = re.compile(
    r"\b(error fare|mistake fare|business class|first class|tarifa error|precio error|vuelo barato|roundtrip|redondo)\b",
    re.IGNORECASE,
)


def detect_mx_airports(text: str) -> list[str]:
    if not DEPARTURE_FROM_MX_RE.search(text):
        return []
    origins = [code for code, pat in MX_AIRPORT_PATTERNS.items() if pat.search(text)]
    if not origins:
        return []
    regions: list[str] = []
    if EUROPE_DEST_RE.search(text):
        regions.append("→ Europa")
    if SOUTH_AMERICA_DEST_RE.search(text):
        regions.append("→ Sudamérica")
    return origins + regions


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
