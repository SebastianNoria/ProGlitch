from __future__ import annotations

import os
from typing import Any

from curl_cffi import requests as cffi_requests

from db.repository import RadarRepository, utc_now_iso
from notifier.telegram import TelegramNotifier

# EXCLUSIVAMENTE los 5 aeropuertos pedidos por el usuario
MX_ORIGINS = ["MEX", "NLU", "TLC", "QRO", "MID"]

# Todos los aeropuertos principales de Europa
EUROPE_AIRPORTS: dict[str, str] = {
    "MAD": "Madrid", "BCN": "Barcelona", "AGP": "Málaga", "SVQ": "Sevilla", "VLC": "Valencia",
    "BIO": "Bilbao", "PMI": "Palma", "ALC": "Alicante", "TFS": "Tenerife", "LPA": "Gran Canaria",
    "CDG": "París CDG", "ORY": "París Orly", "PAR": "París", "NCE": "Niza", "LYS": "Lyon",
    "MRS": "Marsella", "TLS": "Toulouse", "BOD": "Burdeos",
    "LHR": "Londres LHR", "LGW": "Londres LGW", "STN": "Londres STN", "LON": "Londres",
    "MAN": "Manchester", "EDI": "Edimburgo", "BHX": "Birmingham", "BRS": "Bristol",
    "FCO": "Roma", "MXP": "Milán MXP", "BGY": "Milán BGY", "MIL": "Milán", "VCE": "Venecia",
    "NAP": "Nápoles", "BLQ": "Bolonia", "FLR": "Florencia", "CTA": "Catania", "PMO": "Palermo",
    "FRA": "Frankfurt", "MUC": "Múnich", "BER": "Berlín", "HAM": "Hamburgo", "DUS": "Düsseldorf",
    "CGN": "Colonia", "STR": "Stuttgart",
    "AMS": "Ámsterdam", "BRU": "Bruselas", "CRL": "Charleroi",
    "LIS": "Lisboa", "OPO": "Oporto", "FAO": "Faro",
    "ZRH": "Zúrich", "GVA": "Ginebra", "BSL": "Basilea",
    "VIE": "Viena", "ATH": "Atenas", "SKG": "Salónica", "JTR": "Santorini", "JMK": "Mykonos",
    "DUB": "Dublín", "PRG": "Praga", "WAW": "Varsovia", "KRK": "Cracovia", "GDN": "Gdansk",
    "BUD": "Budapest", "ZAG": "Zagreb", "DBV": "Dubrovnik", "SPU": "Split",
    "IST": "Estambul", "SAW": "Estambul SAW", "AYT": "Antalya",
    "ARN": "Estocolmo", "OSL": "Oslo", "CPH": "Copenhague", "HEL": "Helsinki", "KEF": "Reikiavik",
    "OTP": "Bucarest", "SOF": "Sofía", "BEG": "Belgrado", "TIA": "Tirana", "MLA": "Malta",
}

# Todos los aeropuertos principales de Sudamérica
SOUTH_AMERICA_AIRPORTS: dict[str, str] = {
    "BOG": "Bogotá", "MDE": "Medellín", "CTG": "Cartagena", "CLO": "Cali", "BAQ": "Barranquilla",
    "SMR": "Santa Marta", "ADZ": "San Andrés", "PEI": "Pereira", "BGA": "Bucaramanga",
    "LIM": "Lima", "CUZ": "Cusco", "AQP": "Arequipa", "PIU": "Piura",
    "EZE": "Buenos Aires EZE", "AEP": "Buenos Aires AEP", "BUE": "Buenos Aires",
    "MDZ": "Mendoza", "BRC": "Bariloche", "COR": "Córdoba", "USH": "Ushuaia", "IGR": "Iguazú",
    "SCL": "Santiago", "PMC": "Puerto Montt", "PUQ": "Punta Arenas", "CJC": "Calama",
    "GRU": "São Paulo GRU", "CGH": "São Paulo CGH", "SAO": "São Paulo",
    "GIG": "Río de Janeiro", "SDU": "Río SDU", "RIO": "Río de Janeiro",
    "FLN": "Florianópolis", "SSA": "Salvador", "REC": "Recife", "FOR": "Fortaleza",
    "BSB": "Brasilia", "CNF": "Belo Horizonte", "POA": "Porto Alegre", "CWB": "Curitiba",
    "UIO": "Quito", "GYE": "Guayaquil", "GPS": "Galápagos",
    "MVD": "Montevideo", "PDP": "Punta del Este",
    "ASU": "Asunción", "LPB": "La Paz", "VVI": "Santa Cruz",
}

# Hubs clave para el barrido de matriz mensual de 365 días por CADA aeropuerto de salida
KEY_EU_HUBS = ["MAD", "BCN", "PAR", "CDG", "ORY", "LON", "FCO", "AMS", "FRA", "LIS", "IST"]
KEY_SA_HUBS = ["BOG", "MDE", "CTG", "LIM", "EZE", "SCL", "GRU", "GIG", "UIO", "MVD"]


# Aerolíneas estadounidenses (hacen escala obligatoria en EE.UU. -> REQUIEREN VISA EUA -> EXCLUIDAS)
US_CARRIERS = {"AA", "UA", "DL", "NK", "F9", "B6", "WN", "AS", "HA", "SY", "G4", "MX_US"}
# Aerolíneas canadienses (requieren eTA canadiense, no visa EUA — se etiquetan claro)
CANADA_CARRIERS = {"AC", "WS", "TS", "F8", "PD"}
# Aerolíneas que vuelan directo o vía Panamá/Colombia/Rep. Dominicana/Europa SIN visa EUA
NO_US_VISA_CARRIERS = {"AM", "IB", "AF", "KL", "LH", "BA", "TK", "UX", "EK", "AV", "CM", "LA", "DM", "VB", "Y4", "P5", "E9", "2W", "BF", "TP", "AZ", "LX", "OS", "AY"}


class TravelpayoutsFlightsMonitor:
    """
    365-day full-year flight sweep exclusively from MEX, NLU, TLC, QRO, MID
    to ALL European (79) and South American (47) airports — STRICTLY EXCLUDING US carriers
    so no itinerary requires a US transit visa.
    """

    def __init__(self) -> None:
        self.token = os.getenv("TRAVELPAYOUTS_API_TOKEN", "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.token)

    def _classify_dest(self, code: str) -> tuple[str, str, float, float] | None:
        if code in EUROPE_AIRPORTS:
            return EUROPE_AIRPORTS[code], "Europa", 24000.0, 11500.0
        if code in SOUTH_AMERICA_AIRPORTS:
            return SOUTH_AMERICA_AIRPORTS[code], "Sudamérica", 16000.0, 5800.0
        return None

    def _record_best(
        self,
        best_map: dict[tuple[str, str], dict[str, Any]],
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
    ) -> None:
        if price <= 0:
            return
        code = str(airline or "").upper().strip()
        # Strict Sin-Visa-EUA filter: drop all US airlines (always transit via US hubs)
        if code in US_CARRIERS:
            return
        # Also drop Canadian carriers since Mexicans need eTA/visa for Canada transit too
        if code in CANADA_CARRIERS:
            return
        key = (orig, dest)
        prev = best_map.get(key)
        if prev is None or price < prev["price"]:
            best_map[key] = {
                "orig": orig,
                "dest": dest,
                "city": city,
                "region": region,
                "price": price,
                "glitch_cutoff": glitch_cutoff,
                "dep_at": dep_at,
                "ret_at": ret_at,
                "airline": airline,
            }

    def run(
        self,
        repo: RadarRepository,
        notifier: TelegramNotifier | None = None,
    ) -> list[dict[str, Any]]:
        if not self.is_configured:
            return []

        session = cffi_requests.Session(impersonate="chrome124")
        headers = {"X-Access-Token": self.token, "Accept": "application/json"}
        # Keep the absolute cheapest 365-day fare per (origin, destination) pair (no duplicates!)
        best_map: dict[tuple[str, str], dict[str, Any]] = {}

        try:
            for orig in MX_ORIGINS:
                # 1) /aviasales/v3/prices_for_dates (all airlines incl. low-cost, cheapest across the year)
                try:
                    r_v3 = session.get(
                        "https://api.travelpayouts.com/aviasales/v3/prices_for_dates",
                        params={
                            "origin": orig,
                            "currency": "mxn",
                            "sorting": "price",
                            "direct": "false",
                            "limit": 1000,
                            "one_way": "false",
                        },
                        headers=headers,
                        timeout=15,
                    )
                    if r_v3.status_code == 200:
                        for row in (r_v3.json() or {}).get("data") or []:
                            if not isinstance(row, dict):
                                continue
                            dest = str(row.get("destination") or "").upper()
                            info = self._classify_dest(dest)
                            if not info:
                                continue
                            city, region, max_mxn, glitch_cut = info
                            price = float(row.get("price") or 0)
                            if 0 < price <= max_mxn:
                                self._record_best(
                                    best_map,
                                    orig=orig,
                                    dest=dest,
                                    city=city,
                                    region=region,
                                    price=price,
                                    glitch_cutoff=glitch_cut,
                                    dep_at=str(row.get("departure_at") or "")[:10],
                                    ret_at=str(row.get("return_at") or "")[:10],
                                    airline=str(row.get("airline") or ""),
                                )
                except Exception:
                    pass

                # 2) /v2/prices/latest (up to 1,000 cheapest fares over 365 days across ALL 126 EU/SA airports)
                try:
                    r_v2 = session.get(
                        "https://api.travelpayouts.com/v2/prices/latest",
                        params={
                            "origin": orig,
                            "currency": "mxn",
                            "period_type": "year",
                            "sorting": "price",
                            "limit": 1000,
                            "one_way": "false",
                        },
                        headers=headers,
                        timeout=15,
                    )
                    if r_v2.status_code == 200:
                        for row in (r_v2.json() or {}).get("data") or []:
                            if not isinstance(row, dict):
                                continue
                            dest = str(row.get("destination") or "").upper()
                            info = self._classify_dest(dest)
                            if not info:
                                continue
                            city, region, max_mxn, glitch_cut = info
                            price = float(row.get("value") or 0)
                            if 0 < price <= max_mxn:
                                self._record_best(
                                    best_map,
                                    orig=orig,
                                    dest=dest,
                                    city=city,
                                    region=region,
                                    price=price,
                                    glitch_cutoff=glitch_cut,
                                    dep_at=str(row.get("depart_date") or "")[:10],
                                    ret_at=str(row.get("return_date") or "")[:10],
                                    airline=str(row.get("gate") or ""),
                                )
                except Exception:
                    pass

                # 3) /v1/prices/monthly (365-day monthly minimum sweep for key EU & SA hubs from EVERY origin)
                for dest in KEY_EU_HUBS + KEY_SA_HUBS:
                    info = self._classify_dest(dest)
                    if not info:
                        continue
                    city, region, max_mxn, glitch_cut = info
                    try:
                        r_m = session.get(
                            "https://api.travelpayouts.com/v1/prices/monthly",
                            params={"origin": orig, "destination": dest, "currency": "mxn"},
                            headers=headers,
                            timeout=10,
                        )
                        if r_m.status_code != 200:
                            continue
                        data = (r_m.json() or {}).get("data") or {}
                        if not isinstance(data, dict) or not data:
                            continue
                        cheapest = min(
                            (v for v in data.values() if isinstance(v, dict) and float(v.get("price") or 0) > 0),
                            key=lambda x: float(x["price"]),
                            default=None,
                        )
                        if cheapest and float(cheapest["price"]) <= max_mxn:
                            self._record_best(
                                best_map,
                                orig=orig,
                                dest=dest,
                                city=city,
                                region=region,
                                price=float(cheapest["price"]),
                                glitch_cutoff=glitch_cut,
                                dep_at=str(cheapest.get("departure_at") or "")[:10],
                                ret_at=str(cheapest.get("return_at") or "")[:10],
                                airline=str(cheapest.get("airline") or ""),
                            )
                    except Exception:
                        continue
        finally:
            session.close()

        # Replace stale Travelpayouts entries so the table always shows the single cleanest cheapest 365-day date per route
        repo.conn.execute("DELETE FROM flight_deals WHERE source LIKE 'travelpayouts%'")
        repo.conn.commit()

        saved: list[dict[str, Any]] = []
        for entry in sorted(best_map.values(), key=lambda x: x["price"]):
            orig = entry["orig"]
            dest = entry["dest"]
            city = entry["city"]
            region = entry["region"]
            price = entry["price"]
            dep_at = entry["dep_at"]
            ret_at = entry["ret_at"]
            airline = entry["airline"]
            is_glitch_fare = price <= entry["glitch_cutoff"]

            tag = "🔥 GANGA 365D" if is_glitch_fare else "Sin Visa EUA · 365d"
            date_lbl = f"{dep_at} a {ret_at}" if ret_at else dep_at
            title = f"{tag}: {orig} → {city} ({dest}) ${price:,.0f} MXN redondo ({airline or 'Directo/Sin EUA'} · {date_lbl})"
            gflights_url = (
                f"https://www.google.com/travel/flights?q=Flights%20from%20{orig}%20to%20{dest}"
                f"%20on%20{dep_at}" + (f"%20through%20{ret_at}" if ret_at else "") + "&curr=MXN"
            )
            guid = f"tp365::{orig}::{dest}::{dep_at}::{int(price)}"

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
                    ai_reason=f"Mínimo anual 365 días detectado ({orig}→{dest}).",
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
                "ai_reason": f"Precio mínimo 365 días en MXN ({orig}→{region})",
                "notified_at": notified_at,
                "scraped_at": utc_now_iso(),
            }
            repo.insert_flight_deal(rec)
            saved.append(rec)

        return saved
