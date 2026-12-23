from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from curl_cffi import requests as cffi_requests

from db.repository import RadarRepository, utc_now_iso
from detector.flight_graph import compute_time_expanded_optimal_routes
from notifier.telegram import TelegramNotifier

# EXCLUSIVAMENTE los 5 aeropuertos pedidos por el usuario
MX_ORIGINS = ["MEX", "NLU", "TLC", "QRO", "MID"]

# 12 Hubs puente 100% SIN VISA EUA agrupados por estrategia:
#   MX -> MX -> Destino:     CUN, GDL, MTY
#   MX -> LatAm -> Destino:  PTY, BOG, SJO, PUJ, HAV, LIM, SAO
#   MX -> Europa -> Europa:  MAD, LIS
BRIDGE_HUBS: dict[str, str] = {
    "CUN": "Cancún",
    "GDL": "Guadalajara",
    "MTY": "Monterrey",
    "PTY": "Panamá",
    "BOG": "Bogotá",
    "SJO": "San José",
    "PUJ": "Punta Cana",
    "HAV": "La Habana",
    "LIM": "Lima",
    "SAO": "São Paulo",
    "MAD": "Madrid",
    "LIS": "Lisboa",
}

# Destinos prioritarios desde cada hub puente para barrido mensual profundo
BRIDGE_LONGHAUL_TOP: dict[str, list[str]] = {
    "CUN": ["MAD", "PAR", "LON", "FRA", "LIS", "MIL", "ROM", "AMS", "BCN", "IST", "ZRH", "BRU", "BOG", "PTY", "LIM", "BUE"],
    "GDL": ["MAD", "BCN", "PAR", "LON", "BOG", "PTY", "LIM"],
    "MTY": ["MAD", "BCN", "PAR", "AMS", "BOG", "PTY", "LIM"],
    "PTY": ["MAD", "PAR", "AMS", "IST", "BUE", "SCL", "SAO", "RIO", "LIM", "MVD", "UIO", "BOG"],
    "BOG": ["MAD", "BCN", "PAR", "LON", "LIM", "BUE", "SCL", "SAO", "RIO", "MVD", "UIO", "CUZ"],
    "SJO": ["MAD", "PAR", "AMS", "ZRH", "FRA", "BOG", "LIM", "PTY"],
    "PUJ": ["MAD", "PAR", "LON", "FRA", "LIS", "MIL", "ZRH", "BRU", "BOG", "LIM"],
    "HAV": ["MAD", "PAR", "FRA", "MIL", "IST", "BOG", "LIM"],
    "LIM": ["MAD", "PAR", "AMS", "BUE", "SCL", "SAO", "RIO", "MVD", "CUZ"],
    "SAO": ["LIS", "MAD", "PAR", "ROM", "MIL", "BUE", "SCL", "MVD", "RIO"],
    "MAD": ["PAR", "LON", "ROM", "MIL", "AMS", "BER", "VIE", "ATH", "BUD", "DUB", "LIS"],
    "LIS": ["PAR", "LON", "ROM", "MIL", "AMS", "BER", "MAD"],
}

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
        for all 50 active Europe & South America destinations from MEX, NLU, TLC, QRO, MID,
        with:
          - Real stop counts (`number_of_changes`) on every single-ticket fare.
          - Full Visa-Free Self-Transfer Engine (2 separate tickets) via CUN, BOG, PTY, MAD, LIS.
        """
        if not self.is_configured:
            return {}

        headers = {"X-Access-Token": self.token, "Accept": "application/json"}
        months = _next_12_months()[:6]
        all_dests = set(EUROPE_AIRPORTS) | set(SOUTH_AMERICA_AIRPORTS)

        def _shift_day(iso_day: str, delta_days: int) -> str | None:
            try:
                dt = date.fromisoformat(iso_day[:10]) + timedelta(days=delta_days)
                return dt.isoformat()
            except Exception:
                return None

        def _parse_stops(row: dict[str, Any]) -> int:
            raw = row.get("number_of_changes")
            if raw is None:
                return -1
            try:
                return int(raw)
            except Exception:
                return -1

        # Single-ticket calendar:
        #   ida/vuelta: [dep, price, carrier, stops]
        #   redondo:    [dep, ret, price, carrier, stops]
        calendar: dict[str, dict[str, dict[str, list[Any]]]] = {o: {} for o in MX_ORIGINS}

        # Feeder legs (orig <-> hub): feeder[orig][hub] = {"ida": {day: [dep, price, carrier]}, "vuelta": {day: [dep, price, carrier]}}
        feeder: dict[str, dict[str, dict[str, dict[str, list[Any]]]]] = {
            o: {h: {"ida": {}, "vuelta": {}} for h in BRIDGE_HUBS} for o in MX_ORIGINS
        }
        # Bridge long-haul legs (hub <-> dest): bridge[hub][dest] = {"ida": {day: ...}, "vuelta": {day: ...}, "redondo": {(dep,ret): ...}}
        bridge: dict[str, dict[str, dict[str, dict[Any, list[Any]]]]] = {h: {} for h in BRIDGE_HUBS}
        # Hub-to-hub edges for C^(2) 2-hop Bellman-Ford cascade (e.g. CUN -> MAD -> ROM)
        hub_to_hub: dict[str, dict[str, dict[str, list[Any]]]] = {h: {} for h in BRIDGE_HUBS}

        def _ensure(o: str, d: str) -> dict[str, list[Any]]:
            return calendar[o].setdefault(d, {"ida": [], "vuelta": [], "redondo": []})

        def _ensure_bridge(h: str, d: str) -> dict[str, dict[Any, list[Any]]]:
            return bridge[h].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})

        def _put_feeder(o: str, h: str, direction: str, dep: str, price: int, carrier: str) -> None:
            if not dep or price <= 0:
                return
            slot = feeder[o][h][direction]
            prev = slot.get(dep)
            if prev is None or price < prev[1]:
                slot[dep] = [dep, price, carrier]

        def _put_bridge(h: str, d: str, bucket: str, key: Any, item: list[Any], price_idx: int) -> None:
            if not key or item[price_idx] <= 0:
                return
            slot = _ensure_bridge(h, d)[bucket]
            prev = slot.get(key)
            if prev is None or item[price_idx] < prev[price_idx]:
                slot[key] = item

        def _put_hub_edge(h1: str, h2: str, dep: str, price: int, carrier: str) -> None:
            if not dep or price <= 0 or h1 == h2 or h1 not in BRIDGE_HUBS or h2 not in BRIDGE_HUBS:
                return
            slot = hub_to_hub[h1].setdefault(h2, {})
            prev = slot.get(dep)
            if prev is None or price < prev[1]:
                slot[dep] = [dep, price, carrier]

        def _fetch_latest_origin(orig: str, is_bridge: bool = False) -> None:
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
                        carrier = str(row.get("gate") or row.get("airline") or "")
                        if carrier.upper() in EXCLUDED_CARRIERS:
                            continue
                        price = int(round(float(row.get("value") or 0)))
                        if price <= 0:
                            continue
                        dep = str(row.get("depart_date") or "")[:10]
                        ret = str(row.get("return_date") or "")[:10]
                        stops = _parse_stops(row)
                        if not dep:
                            continue
                        if not is_bridge:
                            if dest in BRIDGE_HUBS and bucket_name == "ida":
                                _put_feeder(orig, dest, "ida", dep, price, carrier)
                            if dest in all_dests:
                                slot = _ensure(orig, dest)
                                if bucket_name == "ida":
                                    slot["ida"].append([dep, price, carrier, stops])
                                else:
                                    slot["redondo"].append([dep, ret, price, carrier, stops])
                        else:
                            if dest in BRIDGE_HUBS and dest != orig and bucket_name == "ida":
                                _put_hub_edge(orig, dest, dep, price, carrier)
                            if dest in all_dests and dest != orig:
                                if bucket_name == "ida":
                                    _put_bridge(orig, dest, "ida", dep, [dep, price, carrier, stops], 1)
                                elif ret:
                                    _put_bridge(orig, dest, "redondo", (dep, ret), [dep, ret, price, carrier, stops], 2)
            except Exception:
                pass
            finally:
                sess.close()

        def _fetch_matrix_job(
            orig: str, dest: str, month_str: str, direction: str, kind: str = "direct"
        ) -> list[tuple[str, str, str, str, list[Any]]]:
            """
            kind: 'direct' | 'feeder' | 'bridge'
            Returns tuples of (kind, orig, dest, direction, item)
            """
            sess = cffi_requests.Session(impersonate="chrome124")
            out: list[tuple[str, str, str, str, list[Any]]] = []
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
                    stops = _parse_stops(row)
                    if not dep:
                        continue
                    if direction == "redondo":
                        if ret:
                            out.append((kind, orig, dest, "redondo", [dep, ret, price, carrier, stops]))
                    else:
                        out.append((kind, orig, dest, direction, [dep, price, carrier, stops]))
            except Exception:
                pass
            finally:
                sess.close()
            return out

        # Step 1: Broad 365-day sweep for all 5 MX origins + all 5 visa-free bridge hubs
        with ThreadPoolExecutor(max_workers=10) as pool:
            futs_latest = [pool.submit(_fetch_latest_origin, o, False) for o in MX_ORIGINS] + [
                pool.submit(_fetch_latest_origin, h, True) for h in BRIDGE_HUBS
            ]
            for f in as_completed(futs_latest):
                f.result()

        # Step 2: Deep month-matrix jobs (Direct + Feeders + Bridge Long-Haul)
        jobs: list[tuple[str, str, str, str, str]] = []
        # 2A) Direct / single-ticket top 20 from MEX + key routes from NLU/QRO
        for dest in DAY_BY_DAY_TOP_DESTS:
            for m in months:
                jobs.append(("MEX", dest, m, "ida", "direct"))
                jobs.append(("MEX", dest, m, "vuelta", "direct"))
                jobs.append(("MEX", dest, m, "redondo", "direct"))
        for dest in ("MAD", "BCN", "PAR", "BOG", "MDE", "LIM"):
            for m in months[:4]:
                jobs.append(("NLU", dest, m, "ida", "direct"))
                jobs.append(("NLU", dest, m, "vuelta", "direct"))
                jobs.append(("QRO", dest, m, "ida", "direct"))

        # 2B) Feeder legs: ALL 5 Mi Hub origins <-> MX hubs (CUN, GDL, MTY) + LatAm/Caribe hubs (PTY, BOG, SJO, PUJ, HAV)
        for o in MX_ORIGINS:
            for h in ("CUN", "GDL", "MTY", "PTY", "BOG", "SJO"):
                for m in months:
                    jobs.append((o, h, m, "ida", "feeder"))
                    jobs.append((o, h, m, "vuelta", "feeder"))
            for h in ("PUJ", "HAV"):
                for m in months[:4]:
                    jobs.append((o, h, m, "ida", "feeder"))
                    jobs.append((o, h, m, "vuelta", "feeder"))

        # 2C) Bridge long-haul legs: all 8 visa-free hubs <-> top destinations (next 5 months)
        for h, dest_list in BRIDGE_LONGHAUL_TOP.items():
            for d in dest_list:
                if d == h:
                    continue
                for m in months[:5]:
                    jobs.append((h, d, m, "ida", "bridge"))
                    jobs.append((h, d, m, "vuelta", "bridge"))
                    if h == "CUN":
                        jobs.append((h, d, m, "redondo", "bridge"))

        with ThreadPoolExecutor(max_workers=20) as pool:
            futs = [pool.submit(_fetch_matrix_job, *j) for j in jobs]
            for fut in as_completed(futs):
                for kind, o, d, b, item in fut.result():
                    if kind == "direct":
                        _ensure(o, d)[b].append(item)
                        # Reuse MAD / LIS / LIM / SAO direct fares as feeder legs!
                        if d in BRIDGE_HUBS and b in ("ida", "vuelta"):
                            _put_feeder(o, d, b, item[0], item[1], item[2])
                    elif kind == "feeder":
                        if b in ("ida", "vuelta"):
                            _put_feeder(o, d, b, item[0], item[1], item[2])
                            if d in all_dests:
                                _ensure(o, d)[b].append(item)
                    elif kind == "bridge":
                        if b == "ida" and d in BRIDGE_HUBS:
                            _put_hub_edge(o, d, item[0], item[1], item[2])
                        if b == "redondo":
                            _put_bridge(o, d, "redondo", (item[0], item[1]), item, 2)
                        else:
                            _put_bridge(o, d, b, item[0], item, 1)

        # Step 3: Deduplicate single-ticket fares per day first
        single_maps: dict[str, dict[str, dict[str, dict[Any, list[Any]]]]] = {o: {} for o in MX_ORIGINS}
        for o in MX_ORIGINS:
            for d, buckets in calendar[o].items():
                sm = single_maps[o].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})
                for b in ("ida", "vuelta"):
                    for item in buckets[b]:
                        day_key = item[0]
                        if day_key and (day_key not in sm[b] or item[1] < sm[b][day_key][1]):
                            sm[b][day_key] = item
                for item in buckets["redondo"]:
                    k = (item[0], item[1])
                    if item[0] and item[1] and (k not in sm["redondo"] or item[2] < sm["redondo"][k][2]):
                        sm["redondo"][k] = item

        # Step 4: FULL MATHEMATICAL BRAIN (C^(1) + C^(2) Bellman-Ford + Open-Jaw + MAD Z-Score)
        brain = compute_time_expanded_optimal_routes(
            origins=MX_ORIGINS,
            bridge_hubs=BRIDGE_HUBS,
            europe_airports=EUROPE_AIRPORTS,
            south_america_airports=SOUTH_AMERICA_AIRPORTS,
            single_maps=single_maps,
            feeder=feeder,
            bridge=bridge,
            hub_to_hub=hub_to_hub,
        )

        # Finalize sorted calendar structure
        final_calendar: dict[str, dict[str, dict[str, list[Any]]]] = {o: {} for o in MX_ORIGINS}
        total_day_entries = 0
        for o in MX_ORIGINS:
            for d, sm in single_maps[o].items():
                ida_list = sorted(sm["ida"].values(), key=lambda x: x[0])
                vue_list = sorted(sm["vuelta"].values(), key=lambda x: x[0])
                red_list = sorted(sm["redondo"].values(), key=lambda x: x[0])
                if ida_list or vue_list or red_list:
                    final_calendar[o][d] = {
                        "ida": ida_list,
                        "vuelta": vue_list,
                        "redondo": red_list,
                    }
                    total_day_entries += len(ida_list) + len(vue_list) + len(red_list)

        destinations_meta = [
            {"code": k, "city": v, "region": "Europa"} for k, v in EUROPE_AIRPORTS.items()
        ] + [
            {"code": k, "city": v, "region": "Sudamérica"} for k, v in SOUTH_AMERICA_AIRPORTS.items()
        ]

        payload = {
            "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "origins": MX_ORIGINS,
            "bridge_hubs": BRIDGE_HUBS,
            "destinations": destinations_meta,
            "total_day_entries": total_day_entries,
            "total_self_transfer_wins": brain["total_self_transfer_wins"],
            "total_two_hop_wins": brain["total_two_hop_wins"],
            "self_transfer_highlights": brain["self_transfer_highlights"],
            "error_fare_glitches": brain["error_fare_glitches"],
            "open_jaw_highlights": brain["open_jaw_highlights"],
            "calendar": final_calendar,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return payload
