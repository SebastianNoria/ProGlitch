from __future__ import annotations

import os
from typing import Any

from curl_cffi import requests as cffi_requests

from db.repository import RadarRepository, utc_now_iso
from notifier.telegram import TelegramNotifier

MX_ORIGINS = ["MEX", "NLU", "TLC", "QRO", "MID"]

EUROPE_HUBS = [
    ("MAD", "Madrid"), ("BCN", "Barcelona"), ("CDG", "París"), ("LHR", "Londres"),
    ("FCO", "Roma"), ("AMS", "Ámsterdam"), ("FRA", "Frankfurt"), ("LIS", "Lisboa"),
    ("IST", "Estambul"), ("MXP", "Milán"), ("ATH", "Atenas"), ("DUB", "Dublín"),
]

SOUTH_AMERICA_HUBS = [
    ("BOG", "Bogotá"), ("MDE", "Medellín"), ("CTG", "Cartagena"), ("LIM", "Lima"),
    ("EZE", "Buenos Aires"), ("SCL", "Santiago"), ("GRU", "São Paulo"), ("GIG", "Río de Janeiro"),
    ("UIO", "Quito"), ("MVD", "Montevideo"),
]


class TravelpayoutsFlightsMonitor:
    """
    100% Free Production Flight Prices API (Travelpayouts / Aviasales Data API).
    Set TRAVELPAYOUTS_API_TOKEN in GitHub Secrets or .env to fetch real daily lowest fares
    from MEX, NLU, TLC, QRO, MID to Europe & South America in MXN.
    """

    def __init__(self) -> None:
        self.token = os.getenv("TRAVELPAYOUTS_API_TOKEN", "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.token)

    def run(
        self,
        repo: RadarRepository,
        notifier: TelegramNotifier | None = None,
        max_eu_mxn: float = 13500.0,
        max_sa_mxn: float = 8000.0,
    ) -> list[dict[str, Any]]:
        if not self.is_configured:
            return []

        session = cffi_requests.Session(impersonate="chrome124")
        saved: list[dict[str, Any]] = []
        headers = {"X-Access-Token": self.token, "Accept": "application/json"}

        targets = [(code, city, "Europa", max_eu_mxn) for code, city in EUROPE_HUBS] + [
            (code, city, "Sudamérica", max_sa_mxn) for code, city in SOUTH_AMERICA_HUBS
        ]

        try:
            for orig in MX_ORIGINS:
                # Single fast call per origin using /v1/prices/cheap (returns cheapest cached fares to all destinations)
                try:
                    r = session.get(
                        "https://api.travelpayouts.com/v1/prices/cheap",
                        params={"origin": orig, "currency": "MXN"},
                        headers=headers,
                        timeout=15,
                    )
                    if r.status_code != 200:
                        continue
                    payload = r.json()
                    data = payload.get("data") if isinstance(payload, dict) else None
                    if not isinstance(data, dict):
                        continue
                except Exception:
                    continue

                for dest_code, city, region, max_mxn in targets:
                    dest_offers = data.get(dest_code)
                    if not isinstance(dest_offers, dict):
                        continue
                    # Pick cheapest offer among stops (0, 1, 2)
                    best = None
                    for offer in dest_offers.values():
                        if not isinstance(offer, dict):
                            continue
                        price = float(offer.get("price") or 0)
                        if price > 0 and (best is None or price < float(best.get("price") or 1e12)):
                            best = offer
                    if not best:
                        continue
                    price = float(best["price"])
                    if price > max_mxn:
                        continue

                    dep_at = str(best.get("departure_at") or "")[:10]
                    ret_at = str(best.get("return_at") or "")[:10]
                    airline = str(best.get("airline") or "")
                    guid = f"tp::{orig}::{dest_code}::{dep_at}::{int(price)}"
                    if repo.flight_deal_exists(guid):
                        continue

                    is_glitch_fare = (region == "Europa" and price <= 9500) or (
                        region == "Sudamérica" and price <= 4800
                    )
                    tag = "🔥 ERROR FARE" if is_glitch_fare else "Tarifa Baja"
                    title = (
                        f"{tag}: {orig} → {city} ({dest_code}) ${price:,.0f} MXN redondo "
                        f"({airline} · {dep_at} a {ret_at})"
                    )
                    gflights_url = (
                        f"https://www.google.com/travel/flights?q=Flights%20from%20{orig}%20to%20{dest_code}"
                        f"%20on%20{dep_at}%20through%20{ret_at}&curr=MXN"
                    )

                    notified_at = None
                    if is_glitch_fare and notifier and notifier.is_configured:
                        ok, _ = notifier.send_flight_alert(
                            {
                                "source": "travelpayouts_live",
                                "title": title,
                                "url": gflights_url,
                                "origin_airports": f"{orig} → {region}",
                            },
                            ai_confidence=90,
                            ai_reason=f"Tarifa real en vivo por debajo de umbral de ganga para {region}.",
                        )
                        if ok:
                            notified_at = utc_now_iso()

                    rec = {
                        "source": "travelpayouts_live",
                        "guid": guid,
                        "title": title,
                        "summary": f"Aerolínea {airline} | Salida {dep_at} | Regreso {ret_at}",
                        "url": gflights_url,
                        "origin_airports": f"{orig} → {region}",
                        "published_at": utc_now_iso(),
                        "ai_is_deal": 1 if is_glitch_fare else 0,
                        "ai_confidence": 90 if is_glitch_fare else 70,
                        "ai_reason": f"Precio real en MXN detectado en Travelpayouts ({region})",
                        "notified_at": notified_at,
                        "scraped_at": utc_now_iso(),
                    }
                    repo.insert_flight_deal(rec)
                    saved.append(rec)
        finally:
            session.close()

        return saved
