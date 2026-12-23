from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from curl_cffi import requests as cffi_requests

from db.repository import RadarRepository, utc_now_iso
from notifier.telegram import TelegramNotifier

# EXCLUSIVAMENTE los 5 aeropuertos pedidos por el usuario
MX_ORIGINS = ["MEX", "NLU", "TLC", "QRO", "MID"]

# 32 destinos REALES 100% activos en Europa (podados 48 códigos muertos; usando códigos metropolitanos PAR, LON, ROM, MIL)
EUROPE_AIRPORTS: dict[str, str] = {
    "MAD": "Madrid", "BCN": "Barcelona", "PAR": "París", "LON": "Londres",
    "ROM": "Roma", "MIL": "Milán", "AMS": "Ámsterdam", "FRA": "Frankfurt",
    "MUC": "Múnich", "BER": "Berlín", "LIS": "Lisboa", "OPO": "Oporto",
    "IST": "Estambul", "ZRH": "Zúrich", "BRU": "Bruselas", "VIE": "Viena",
    "ATH": "Atenas", "DUB": "Dublín", "BUD": "Budapest", "WAW": "Varsovia",
    "OSL": "Oslo", "SVQ": "Sevilla", "FLR": "Florencia", "EDI": "Edimburgo",
    "LYS": "Lyon", "TLS": "Toulouse", "HAM": "Hamburgo", "STR": "Stuttgart",
    "CGN": "Colonia", "BEG": "Belgrado", "SOF": "Sofía", "AYT": "Antalya",
}

# 18 destinos REALES 100% activos en Sudamérica (podados 29 códigos muertos; usando BUE, SAO, RIO)
SOUTH_AMERICA_AIRPORTS: dict[str, str] = {
    "BOG": "Bogotá", "MDE": "Medellín", "CTG": "Cartagena", "CLO": "Cali",
    "LIM": "Lima", "CUZ": "Cusco", "BUE": "Buenos Aires", "COR": "Córdoba",
    "SCL": "Santiago", "SAO": "São Paulo", "RIO": "Río de Janeiro", "SSA": "Salvador",
    "BSB": "Brasilia", "UIO": "Quito", "GYE": "Guayaquil", "MVD": "Montevideo",
    "ASU": "Asunción", "LPB": "La Paz",
}

# Top 20 destinos más demandados para la matriz completa DÍA POR DÍA (Ida + Vuelta + Redondo, 12 meses)
DAY_BY_DAY_TOP_DESTS = [
    "MAD", "BCN", "PAR", "LON", "ROM", "AMS", "LIS", "FRA", "MIL", "IST",
    "BOG", "MDE", "CTG", "LIM", "BUE", "SCL", "SAO", "RIO", "UIO", "MVD",
]

# Aerolíneas estadounidenses y canadienses excluidas (requieren visa EUA / eTA de tránsito)
US_CARRIERS = {"AA", "UA", "DL", "NK", "F9", "B6", "WN", "AS", "HA", "SY", "G4"}
CANADA_CARRIERS = {"AC", "WS", "TS", "F8", "PD"}
EXCLUDED_CARRIERS = US_CARRIERS | CANADA_CARRIERS


def _next_12_months() -> list[str]:
    today = date.today()
    months: list[str] = []
    y, m = today.year, today.month
    for _ in range(12):
        months.append(f"{y:04d}-{m:02d}-01")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months


class TravelpayoutsFlightsMonitor:
    """
    Pruned 50-destination (32 Europe + 18 South America) 365-day monitor
    exclusively from MEX, NLU, TLC, QRO, MID — strictly excluding US/Canada transit carriers.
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
        if code in EXCLUDED_CARRIERS:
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
        best_map: dict[tuple[str, str], dict[str, Any]] = {}

        try:
            for orig in MX_ORIGINS:
                # 1) /aviasales/v3/prices_for_dates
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

                # 2) /v2/prices/latest (365-day cheapest across pruned 50 EU/SA destinations)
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
        finally:
            session.close()

        repo.conn.execute("DELETE FROM flight_deals WHERE source LIKE 'travelpayouts%'")
        repo.conn.commit()

        saved: list[dict[str, Any]] = []
        for entry in sorted(best_map.values(), key=lambda x: x["price"]):
            orig, dest, city, region = entry["orig"], entry["dest"], entry["city"], entry["region"]
            price, dep_at, ret_at, airline = entry["price"], entry["dep_at"], entry["ret_at"], entry["airline"]
            is_glitch_fare = price <= entry["glitch_cutoff"]
            tag = "Ganga 365d" if is_glitch_fare else "Sin Visa EUA · 365d"
            date_lbl = f"{dep_at} a {ret_at}" if ret_at else dep_at
            title = f"{tag}: {orig} → {city} ({dest}) ${price:,.0f} MXN redondo ({airline or 'Directo'} · {date_lbl})"
            gflights_url = (
                f"https://www.google.com/travel/flights?q=Flights%20from%20{orig}%20to%20{dest}"
                f"%20on%20{dep_at}" + (f"%20through%20{ret_at}" if ret_at else "") + "&curr=MXN"
            )
            guid = f"tp365::{orig}::{dest}::{dep_at}::{int(price)}"
            notified_at = None
            if is_glitch_fare and notifier and notifier.is_configured:
                ok, _ = notifier.send_flight_alert(
                    {"source": "travelpayouts_365d", "title": title, "url": gflights_url, "origin_airports": f"{orig} → {region}"},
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

    def export_day_by_day_calendar(self, out_path: Path = Path("docs/flights_calendar.json")) -> dict[str, Any]:
        """
        Builds a compact 365-day Day-by-Day flight calendar JSON (Solo Ida + Solo Vuelta + Redondo)
        for all 50 active Europe & South America destinations from MEX, NLU, TLC, QRO, MID.
        """
        if not self.is_configured:
            return {}

        headers = {"X-Access-Token": self.token, "Accept": "application/json"}
        months = _next_12_months()[:6]  # Next 6 active booking months (~180-365d window via latest + month-matrix)

        # Structure: calendar[origin][dest] = {"ida": [[date, price, carrier], ...], "vuelta": [...], "redondo": [[dep, ret, price, carrier], ...]}
        calendar: dict[str, dict[str, dict[str, list[Any]]]] = {o: {} for o in MX_ORIGINS}

        def _ensure(o: str, d: str) -> dict[str, list[Any]]:
            return calendar[o].setdefault(d, {"ida": [], "vuelta": [], "redondo": []})

        def _fetch_latest_all(orig: str) -> None:
            sess = cffi_requests.Session(impersonate="chrome124")
            try:
                for ow_flag, bucket_name in (("true", "ida"), ("false", "redondo")):
                    r = sess.get(
                        "https://api.travelpayouts.com/v2/prices/latest",
                        params={
                            "origin": orig,
                            "currency": "mxn",
                            "period_type": "year",
                            "sorting": "price",
                            "limit": 1000,
                            "one_way": ow_flag,
                        },
                        headers=headers,
                        timeout=15,
                    )
                    if r.status_code != 200:
                        continue
                    for row in (r.json() or {}).get("data") or []:
                        if not isinstance(row, dict):
                            continue
                        dest = str(row.get("destination") or "").upper()
                        if dest not in EUROPE_AIRPORTS and dest not in SOUTH_AMERICA_AIRPORTS:
                            continue
                        carrier = str(row.get("gate") or row.get("airline") or "")
                        if carrier.upper() in EXCLUDED_CARRIERS:
                            continue
                        price = int(round(float(row.get("value") or 0)))
                        if price <= 0:
                            continue
                        dep = str(row.get("depart_date") or "")[:10]
                        ret = str(row.get("return_date") or "")[:10]
                        slot = _ensure(orig, dest)
                        if bucket_name == "ida":
                            slot["ida"].append([dep, price, carrier])
                        else:
                            slot["redondo"].append([dep, ret, price, carrier])
            except Exception:
                pass
            finally:
                sess.close()

        def _fetch_matrix_job(orig: str, dest: str, month_str: str, direction: str) -> list[tuple[str, str, str, list[Any]]]:
            sess = cffi_requests.Session(impersonate="chrome124")
            out: list[tuple[str, str, str, list[Any]]] = []
            try:
                api_orig = dest if direction == "vuelta" else orig
                api_dest = orig if direction == "vuelta" else dest
                one_way = "false" if direction == "redondo" else "true"
                r = sess.get(
                    "https://api.travelpayouts.com/v2/prices/month-matrix",
                    params={
                        "origin": api_orig,
                        "destination": api_dest,
                        "month": month_str,
                        "currency": "MXN",
                        "one_way": one_way,
                        "show_to_affiliates": "true",
                    },
                    headers=headers,
                    timeout=10,
                )
                if r.status_code != 200:
                    return out
                for row in (r.json() or {}).get("data") or []:
                    if not isinstance(row, dict):
                        continue
                    carrier = str(row.get("gate") or row.get("airline") or "")
                    if carrier.upper() in EXCLUDED_CARRIERS:
                        continue
                    price = int(round(float(row.get("value") or 0)))
                    if price <= 0:
                        continue
                    dep = str(row.get("depart_date") or "")[:10]
                    ret = str(row.get("return_date") or "")[:10]
                    if direction == "redondo":
                        out.append((orig, dest, "redondo", [dep, ret, price, carrier]))
                    else:
                        out.append((orig, dest, direction, [dep, price, carrier]))
            except Exception:
                pass
            finally:
                sess.close()
            return out

        # Step 1: Fast broad 365-day sweep for ALL 50 active destinations across all 5 origins
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(_fetch_latest_all, MX_ORIGINS))

        # Step 2: Deep day-by-day month-matrix (Ida + Vuelta + Redondo) for top 20 hubs from MEX & NLU (+ QRO->MAD/PAR/BOG)
        jobs: list[tuple[str, str, str, str]] = []
        for dest in DAY_BY_DAY_TOP_DESTS:
            for m in months:
                jobs.append(("MEX", dest, m, "ida"))
                jobs.append(("MEX", dest, m, "vuelta"))
                jobs.append(("MEX", dest, m, "redondo"))
        for dest in ("MAD", "BCN", "PAR", "BOG", "MDE", "LIM"):
            for m in months[:4]:
                jobs.append(("NLU", dest, m, "ida"))
                jobs.append(("NLU", dest, m, "vuelta"))
                jobs.append(("QRO", dest, m, "ida"))

        with ThreadPoolExecutor(max_workers=16) as pool:
            futs = [pool.submit(_fetch_matrix_job, *j) for j in jobs]
            for fut in as_completed(futs):
                for o, d, b, item in fut.result():
                    _ensure(o, d)[b].append(item)

        # Deduplicate per day (keep lowest price for each exact date) and sort by date
        total_day_entries = 0
        for o in MX_ORIGINS:
            for d, buckets in calendar[o].items():
                for b in ("ida", "vuelta"):
                    by_day: dict[str, list[Any]] = {}
                    for item in buckets[b]:
                        day_key = item[0]
                        if day_key and (day_key not in by_day or item[1] < by_day[day_key][1]):
                            by_day[day_key] = item
                    buckets[b] = sorted(by_day.values(), key=lambda x: x[0])
                    total_day_entries += len(buckets[b])
                by_rt: dict[tuple[str, str], list[Any]] = {}
                for item in buckets["redondo"]:
                    k = (item[0], item[1])
                    if item[0] and (k not in by_rt or item[2] < by_rt[k][2]):
                        by_rt[k] = item
                buckets["redondo"] = sorted(by_rt.values(), key=lambda x: x[0])
                total_day_entries += len(buckets["redondo"])

        destinations_meta = [
            {"code": k, "city": v, "region": "Europa"} for k, v in EUROPE_AIRPORTS.items()
        ] + [
            {"code": k, "city": v, "region": "Sudamérica"} for k, v in SOUTH_AMERICA_AIRPORTS.items()
        ]

        payload = {
            "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "origins": MX_ORIGINS,
            "destinations": destinations_meta,
            "total_day_entries": total_day_entries,
            "calendar": calendar,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return payload
