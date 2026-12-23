from __future__ import annotations

import os
from datetime import date
from typing import Any

from curl_cffi import requests as cffi_requests

from db.repository import RadarRepository, utc_now_iso
from notifier.telegram import TelegramNotifier

MX_ORIGINS = ["MEX", "NLU", "TLC", "QRO", "MID"]

# Full IATA map of European airports (any airport in Europe)
EUROPE_AIRPORTS: dict[str, str] = {
    "MAD": "Madrid", "BCN": "Barcelona", "AGP": "Málaga", "SVQ": "Sevilla", "VLC": "Valencia",
    "BIO": "Bilbao", "PMI": "Palma", "CDG": "París CDG", "ORY": "París Orly", "PAR": "París",
    "NCE": "Niza", "LYS": "Lyon", "MRS": "Marsella", "LHR": "Londres", "LGW": "Londres Gatwick",
    "LON": "Londres", "MAN": "Manchester", "EDI": "Edimburgo", "FCO": "Roma", "MXP": "Milán",
    "VCE": "Venecia", "NAP": "Nápoles", "BLQ": "Bolonia", "FRA": "Frankfurt", "MUC": "Múnich",
    "BER": "Berlín", "HAM": "Hamburgo", "DUS": "Düsseldorf", "AMS": "Ámsterdam", "BRU": "Bruselas",
    "LIS": "Lisboa", "OPO": "Oporto", "ZRH": "Zúrich", "GVA": "Ginebra", "VIE": "Viena",
    "ATH": "Atenas", "DUB": "Dublín", "PRG": "Praga", "WAW": "Varsovia", "KRK": "Cracovia",
    "BUD": "Budapest", "ZAG": "Zagreb", "IST": "Estambul", "SAW": "Estambul SAW",
    "ARN": "Estocolmo", "OSL": "Oslo", "CPH": "Copenhague", "HEL": "Helsinki", "KEF": "Reikiavik",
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

# High-ROI routes for 365-day full-year cheapest-day sweep (/v1/prices/monthly)
YEAR_SWEEP_ROUTES: list[tuple[str, str, str]] = [
    # Direct MX origins -> Europe top hubs
    ("MEX", "MAD", "Europa"), ("MEX", "CDG", "Europa"), ("MEX", "BCN", "Europa"), ("MEX", "AMS", "Europa"),
    ("QRO", "MAD", "Europa"), ("QRO", "CDG", "Europa"),
    ("MID", "MAD", "Europa"), ("MID", "CDG", "Europa"),
    ("NLU", "MAD", "Europa"),
    # Hacker Hub: Cancún (CUN) -> Europe (where Iberojet, World2Fly, French Bee, Corsair, TUI, Condor fly ultra-cheap!)
    ("CUN", "MAD", "Europa (vía CUN Low-Cost)"),
    ("CUN", "ORY", "Europa (vía CUN Low-Cost)"),
    ("CUN", "CDG", "Europa (vía CUN Low-Cost)"),
    ("CUN", "BCN", "Europa (vía CUN Low-Cost)"),
    ("CUN", "LGW", "Europa (vía CUN Low-Cost)"),
    ("CUN", "FRA", "Europa (vía CUN Low-Cost)"),
    ("CUN", "LIS", "Europa (vía CUN Low-Cost)"),
    # Direct MX origins -> South America top hubs
    ("MEX", "BOG", "Sudamérica"), ("MEX", "LIM", "Sudamérica"), ("MEX", "EZE", "Sudamérica"), ("MEX", "SCL", "Sudamérica"), ("MEX", "GRU", "Sudamérica"),
    ("NLU", "BOG", "Sudamérica"), ("NLU", "MDE", "Sudamérica"), ("NLU", "LIM", "Sudamérica"),
    ("QRO", "BOG", "Sudamérica"), ("QRO", "LIM", "Sudamérica"),
    ("MID", "BOG", "Sudamérica"), ("MID", "LIM", "Sudamérica"),
    ("CUN", "BOG", "Sudamérica (vía CUN)"), ("CUN", "LIM", "Sudamérica (vía CUN)"), ("CUN", "EZE", "Sudamérica (vía CUN)"),
]


class TravelpayoutsFlightsMonitor:
    """
    100% Free Production Flight Prices API (Travelpayouts / Aviasales Data API).
    Runs a 365-day sweep (/v1/prices/monthly) + /v1/prices/cheap + /v2/prices/latest
    across MEX, NLU, TLC, QRO, MID + CUN Hacker Hub (for ultra-low-cost European airlines).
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
        note: str = "",
    ) -> dict[str, Any] | None:
        guid = f"tp365::{orig}::{dest}::{dep_at}::{int(price)}"
        if repo.flight_deal_exists(guid):
            return None

        is_glitch_fare = price <= glitch_cutoff
        tag = "🔥 GANGA 365D" if is_glitch_fare else "Más Barato 365d"
        date_lbl = f"{dep_at} a {ret_at}" if ret_at else dep_at
        extra = f" · {note}" if note else ""
        title = f"{tag}: {orig} → {city} ({dest}) ${price:,.0f} MXN redondo ({airline or 'Low-Cost'} · {date_lbl}{extra})"
        gflights_url = (
            f"https://www.google.com/travel/flights?q=Flights%20from%20{orig}%20to%20{dest}"
            f"%20on%20{dep_at}" + (f"%20through%20{ret_at}" if ret_at else "") + "&curr=MXN"
        )

        notified_at = None
        if is_glitch_fare and notifier and notifier.is_configured:
            ok, _ = notifier.send_flight_alert(
                {
                    "source": "travelpayouts_365d",
                    "title": title,
                    "url": gflights_url,
                    "origin_airports": f"{orig} → {region}",
                },
                ai_confidence=90,
                ai_reason=f"Tarifa mínima anual detectada en barrido de 365 días ({region}).",
            )
            if ok:
                notified_at = utc_now_iso()

        rec = {
            "source": "travelpayouts_365d",
            "guid": guid,
            "title": title,
            "summary": f"${int(price)} MXN | {airline or 'N/D'} | {date_lbl}",
            "url": gflights_url,
            "origin_airports": f"{orig} → {region}",
            "published_at": utc_now_iso(),
            "ai_is_deal": 1 if is_glitch_fare else 0,
            "ai_confidence": 90 if is_glitch_fare else 75,
            "ai_reason": f"Precio mínimo anual real en MXN ({region})",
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
            # 1) 365-DAY FULL-YEAR SWEEP (/v1/prices/monthly) — finds the single cheapest month/day of the entire year!
            for orig, dest, region_lbl in YEAR_SWEEP_ROUTES:
                info = self._classify_dest(dest)
                if not info:
                    continue
                city, _, max_mxn, glitch_cut = info
                try:
                    r = session.get(
                        "https://api.travelpayouts.com/v1/prices/monthly",
                        params={"origin": orig, "destination": dest, "currency": "MXN"},
                        headers=headers,
                        timeout=12,
                    )
                    if r.status_code != 200:
                        continue
                    data = (r.json() or {}).get("data") or {}
                    if not isinstance(data, dict) or not data:
                        continue
                    # Pick the 2 cheapest months across the entire 365-day horizon
                    ranked = sorted(
                        [v for v in data.values() if isinstance(v, dict) and float(v.get("price") or 0) > 0],
                        key=lambda x: float(x["price"]),
                    )[:2]
                    for best in ranked:
                        price = float(best["price"])
                        if price > max_mxn:
                            continue
                        rec = self._save_fare(
                            repo,
                            notifier,
                            orig=orig,
                            dest=dest,
                            city=city,
                            region=region_lbl,
                            price=price,
                            glitch_cutoff=glitch_cut,
                            dep_at=str(best.get("departure_at") or "")[:10],
                            ret_at=str(best.get("return_at") or "")[:10],
                            airline=str(best.get("airline") or ""),
                            note="Mínimo 365 días",
                        )
                        if rec:
                            saved.append(rec)
                except Exception:
                    continue

            # 2) Broad scan across ALL 81 European & South American airports (/v2/prices/latest)
            for orig in MX_ORIGINS + ["CUN"]:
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
                        timeout=12,
                    )
                    if r2.status_code != 200:
                        continue
                    for row in (r2.json() or {}).get("data") or []:
                        if not isinstance(row, dict):
                            continue
                        dest_code = str(row.get("destination") or "").upper()
                        info = self._classify_dest(dest_code)
                        if not info:
                            continue
                        city, region, max_mxn, glitch_cut = info
                        region_lbl = f"{region} (vía CUN Low-Cost)" if orig == "CUN" else region
                        price = float(row.get("value") or 0)
                        if price <= 0 or price > max_mxn:
                            continue
                        rec = self._save_fare(
                            repo,
                            notifier,
                            orig=orig,
                            dest=dest_code,
                            city=city,
                            region=region_lbl,
                            price=price,
                            glitch_cutoff=glitch_cut,
                            dep_at=str(row.get("depart_date") or "")[:10],
                            ret_at=str(row.get("return_date") or "")[:10],
                            airline=str(row.get("gate") or ""),
                        )
                        if rec:
                            saved.append(rec)
                except Exception:
                    continue
        finally:
            session.close()

        return saved
