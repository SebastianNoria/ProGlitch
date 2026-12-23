from __future__ import annotations

import os
from typing import Any

from curl_cffi import requests as cffi_requests

from db.repository import RadarRepository, utc_now_iso
from notifier.telegram import TelegramNotifier

MX_ORIGINS = ["MEX", "NLU", "TLC", "QRO", "MID"]

# Full IATA map of European airports (any airport in Europe)
EUROPE_AIRPORTS: dict[str, str] = {
    "MAD": "Madrid", "BCN": "Barcelona", "AGP": "Málaga", "SVQ": "Sevilla", "VLC": "Valencia",
    "BIO": "Bilbao", "PMI": "Palma", "CDG": "París", "ORY": "París Orly", "NCE": "Niza",
    "LYS": "Lyon", "MRS": "Marsella", "LHR": "Londres", "LGW": "Londres Gatwick", "MAN": "Manchester",
    "EDI": "Edimburgo", "FCO": "Roma", "MXP": "Milán", "VCE": "Venecia", "NAP": "Nápoles",
    "BLQ": "Bolonia", "FRA": "Frankfurt", "MUC": "Múnich", "BER": "Berlín", "HAM": "Hamburgo",
    "DUS": "Düsseldorf", "AMS": "Ámsterdam", "BRU": "Bruselas", "LIS": "Lisboa", "OPO": "Oporto",
    "ZRH": "Zúrich", "GVA": "Ginebra", "VIE": "Viena", "ATH": "Atenas", "DUB": "Dublín",
    "PRG": "Praga", "WAW": "Varsovia", "KRK": "Cracovia", "BUD": "Budapest", "ZAG": "Zagreb",
    "IST": "Estambul", "SAW": "Estambul SAW", "ARN": "Estocolmo", "OSL": "Oslo",
    "CPH": "Copenhague", "HEL": "Helsinki", "KEF": "Reikiavik", "OTP": "Bucarest", "SOF": "Sofía",
}

# Full IATA map of South American airports (any airport in South America)
SOUTH_AMERICA_AIRPORTS: dict[str, str] = {
    "BOG": "Bogotá", "MDE": "Medellín", "CTG": "Cartagena", "CLO": "Cali", "BAQ": "Barranquilla",
    "SMR": "Santa Marta", "ADZ": "San Andrés", "LIM": "Lima", "CUZ": "Cusco", "AQP": "Arequipa",
    "EZE": "Buenos Aires", "AEP": "Buenos Aires AEP", "MDZ": "Mendoza", "BRC": "Bariloche",
    "COR": "Córdoba", "SCL": "Santiago", "GRU": "São Paulo", "CGH": "São Paulo CGH",
    "GIG": "Río de Janeiro", "SDU": "Río SDU", "FLN": "Florianópolis", "SSA": "Salvador",
    "REC": "Recife", "FOR": "Fortaleza", "BSB": "Brasilia", "UIO": "Quito", "GYE": "Guayaquil",
    "GPS": "Galápagos", "MVD": "Montevideo", "ASU": "Asunción", "LPB": "La Paz", "VVI": "Santa Cruz",
}


class TravelpayoutsFlightsMonitor:
    """
    100% Free Production Flight Prices API (Travelpayouts / Aviasales Data API).
    Uses BOTH /v1/prices/cheap AND /v2/prices/latest (last 48h real cheapest fares)
    across MEX, NLU, TLC, QRO, MID to ANY airport in Europe & South America in MXN.
    """

    def __init__(self) -> None:
        self.token = os.getenv("TRAVELPAYOUTS_API_TOKEN", "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.token)

    def _classify_dest(self, code: str) -> tuple[str, str, float, float] | None:
        if code in EUROPE_AIRPORTS:
            return EUROPE_AIRPORTS[code], "Europa", 16500.0, 10500.0
        if code in SOUTH_AMERICA_AIRPORTS:
            return SOUTH_AMERICA_AIRPORTS[code], "Sudamérica", 10500.0, 5200.0
        return None

    def _save_fare(
        self,
        repo: RadarRepository,
        notifier: TelegramNotifier | None,
        *,
        orig: str,
        dest: str,
        city: str,
        region: str,
        price: float,
        glitch_cutoff: float,
        dep_at: str,
        ret_at: str,
        airline: str,
        one_way: bool = False,
    ) -> dict[str, Any] | None:
        guid = f"tp::{orig}::{dest}::{dep_at}::{int(price)}::{'ow' if one_way else 'rt'}"
        if repo.flight_deal_exists(guid):
            return None

        is_glitch_fare = price <= (glitch_cutoff * (0.6 if one_way else 1.0))
        tag = "🔥 ERROR FARE" if is_glitch_fare else "Tarifa Baja"
        trip_lbl = "sencillo" if one_way else "redondo"
        date_lbl = dep_at if one_way or not ret_at else f"{dep_at} a {ret_at}"
        title = f"{tag}: {orig} → {city} ({dest}) ${price:,.0f} MXN {trip_lbl} ({airline or 'MX'} · {date_lbl})"
        gflights_url = (
            f"https://www.google.com/travel/flights?q=Flights%20from%20{orig}%20to%20{dest}"
            f"%20on%20{dep_at}" + (f"%20through%20{ret_at}" if ret_at and not one_way else "") + "&curr=MXN"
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
            "summary": f"Aerolínea {airline or 'N/D'} | {trip_lbl} | {date_lbl}",
            "url": gflights_url,
            "origin_airports": f"{orig} → {region}",
            "published_at": utc_now_iso(),
            "ai_is_deal": 1 if is_glitch_fare else 0,
            "ai_confidence": 90 if is_glitch_fare else 72,
            "ai_reason": f"Precio real en MXN detectado en Travelpayouts ({region})",
            "notified_at": notified_at,
            "scraped_at": utc_now_iso(),
        }
        repo.insert_flight_deal(rec)
        return rec

    def run(
        self,
        repo: RadarRepository,
        notifier: TelegramNotifier | None = None,
    ) -> list[dict[str, Any]]:
        if not self.is_configured:
            return []

        session = cffi_requests.Session(impersonate="chrome124")
        saved: list[dict[str, Any]] = []
        headers = {"X-Access-Token": self.token, "Accept": "application/json"}

        try:
            for orig in MX_ORIGINS:
                # 1) /v1/prices/cheap (roundtrip cheapest per destination)
                try:
                    r = session.get(
                        "https://api.travelpayouts.com/v1/prices/cheap",
                        params={"origin": orig, "currency": "MXN"},
                        headers=headers,
                        timeout=15,
                    )
                    if r.status_code == 200:
                        data = (r.json() or {}).get("data") or {}
                        if isinstance(data, dict):
                            for dest_code, dest_offers in data.items():
                                info = self._classify_dest(str(dest_code).upper())
                                if not info or not isinstance(dest_offers, dict):
                                    continue
                                city, region, max_mxn, glitch_cut = info
                                best = None
                                for offer in dest_offers.values():
                                    if isinstance(offer, dict) and float(offer.get("price") or 0) > 0:
                                        if best is None or float(offer["price"]) < float(best["price"]):
                                            best = offer
                                if not best or float(best["price"]) > max_mxn:
                                    continue
                                rec = self._save_fare(
                                    repo,
                                    notifier,
                                    orig=orig,
                                    dest=str(dest_code).upper(),
                                    city=city,
                                    region=region,
                                    price=float(best["price"]),
                                    glitch_cutoff=glitch_cut,
                                    dep_at=str(best.get("departure_at") or "")[:10],
                                    ret_at=str(best.get("return_at") or "")[:10],
                                    airline=str(best.get("airline") or ""),
                                    one_way=False,
                                )
                                if rec:
                                    saved.append(rec)
                except Exception:
                    pass

                # 2) /v2/prices/latest (last 48h cheapest fares to ANY airport in Europe / South America)
                try:
                    r2 = session.get(
                        "https://api.travelpayouts.com/v2/prices/latest",
                        params={
                            "origin": orig,
                            "currency": "MXN",
                            "period_type": "year",
                            "sorting": "price",
                            "limit": 100,
                            "one_way": "false",
                        },
                        headers=headers,
                        timeout=15,
                    )
                    if r2.status_code == 200:
                        rows = (r2.json() or {}).get("data") or []
                        for row in rows:
                            if not isinstance(row, dict):
                                continue
                            dest_code = str(row.get("destination") or "").upper()
                            info = self._classify_dest(dest_code)
                            if not info:
                                continue
                            city, region, max_mxn, glitch_cut = info
                            price = float(row.get("value") or 0)
                            if price <= 0 or price > max_mxn:
                                continue
                            rec = self._save_fare(
                                repo,
                                notifier,
                                orig=orig,
                                dest=dest_code,
                                city=city,
                                region=region,
                                price=price,
                                glitch_cutoff=glitch_cut,
                                dep_at=str(row.get("depart_date") or "")[:10],
                                ret_at=str(row.get("return_date") or "")[:10],
                                airline=str(row.get("gate") or ""),
                                one_way=False,
                            )
                            if rec:
                                saved.append(rec)
                except Exception:
                    pass
        finally:
            session.close()

        return saved
