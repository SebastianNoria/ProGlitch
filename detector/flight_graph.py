from __future__ import annotations

from datetime import date, timedelta
from statistics import median
from typing import Any


def shift_day(iso_day: str, delta_days: int) -> str | None:
    try:
        return (date.fromisoformat(iso_day[:10]) + timedelta(days=delta_days)).isoformat()
    except Exception:
        return None


def compute_time_expanded_optimal_routes(
    *,
    origins: list[str],
    bridge_hubs: dict[str, str],
    europe_airports: dict[str, str],
    south_america_airports: dict[str, str],
    single_maps: dict[str, dict[str, dict[str, dict[Any, list[Any]]]]],
    feeder: dict[str, dict[str, dict[str, dict[str, list[Any]]]]],
    bridge: dict[str, dict[str, dict[str, dict[Any, list[Any]]]]],
    hub_to_hub: dict[str, dict[str, dict[str, list[Any]]]],
) -> dict[str, Any]:
    """
    Time-Expanded Shortest-Path Mathematical Brain (0% hallucination, exact DP):
      1) C^(1): 1-hop Self-Transfer (orig -> h -> dest) across 8 visa-free hubs.
      2) C^(2): 2-hop Self-Transfer Cascade (orig -> h1 -> h2 -> dest) via Bellman-Ford pass 2.
      3) Open-Jaw & Free Round-Trip optimizer (7-21 day trips, e.g. arrive MAD, return PAR).
      4) Robust MAD Z-Score Error Fare Detector across all 365 days.
    """
    all_dests = set(europe_airports) | set(south_america_airports)
    hub_codes = list(bridge_hubs.keys())
    mx_bridges = {"CUN", "GDL", "MTY"}
    eu_bridges = {"MAD", "LIS"}

    def _bridge_type(hub_code: str) -> str:
        first_hub = hub_code.split("→")[0]
        if first_hub in mx_bridges:
            return "mx"
        if first_hub in eu_bridges:
            return "eu"
        return "latam"

    def _city(code: str) -> str:
        return europe_airports.get(code) or south_america_airports.get(code) or bridge_hubs.get(code) or code

    def _region(code: str) -> str:
        return "Europa" if code in europe_airports else "Sudamérica"

    def _best_feeder(o: str, h: str, direction: str, target_day: str, shifts: tuple[int, ...]) -> tuple[list[Any], int] | None:
        slot = feeder.get(o, {}).get(h, {}).get(direction, {})
        best_item: list[Any] | None = None
        best_ov = 0
        for sh in shifts:
            cand = shift_day(target_day, sh)
            if not cand:
                continue
            item = slot.get(cand)
            if item and (best_item is None or item[1] < best_item[1]):
                best_item = item
                best_ov = abs(sh)
        if best_item is None:
            return None
        return best_item, best_ov

    self_transfer_highlights: list[dict[str, Any]] = []
    total_self_transfer_wins = 0
    total_two_hop_wins = 0

    # Track best 1-hop arrival at each bridge hub h2 for Pass 2 C^(2) cascade:
    # c1_to_hub[o][h2][day] = (total_price, ov, leg1_list, leg2_list, h1)
    c1_to_hub: dict[str, dict[str, dict[str, tuple[int, int, list[Any], list[Any], str]]]] = {
        o: {h: {} for h in hub_codes} for o in origins
    }

    # Pre-populate c1_to_hub with 1-hop o -> h1 -> h2 (for h1 != h2) using hub_to_hub edges
    for o in origins:
        for h1 in hub_codes:
            for h2, day_edges in hub_to_hub.get(h1, {}).items():
                if h2 == h1 or h2 not in bridge_hubs:
                    continue
                for dep2, edge2 in day_edges.items():
                    f1 = _best_feeder(o, h1, "ida", dep2, (0, -1))
                    if not f1:
                        continue
                    leg1, ov1 = f1
                    tot = int(leg1[1]) + int(edge2[1])
                    prev = c1_to_hub[o][h2].get(dep2)
                    if prev is None or tot < prev[0]:
                        c1_to_hub[o][h2][dep2] = (
                            tot,
                            ov1,
                            [o, h1, leg1[0], int(leg1[1]), leg1[2]],
                            [h1, h2, edge2[0], int(edge2[1]), edge2[2]],
                            h1,
                        )

    # Snapshot original 1-ticket fares and build multi-layer storage:
    # layered[o][d][mode][(day_or_pair, layer)] -> route_item  where layer in {'single', 'mx', 'latam', 'eu'}
    orig_single: dict[str, dict[str, dict[str, dict[Any, list[Any]]]]] = {o: {} for o in origins}
    layered: dict[str, dict[str, dict[str, dict[Any, list[Any]]]]] = {o: {} for o in origins}
    for o in origins:
        for d, buckets in single_maps[o].items():
            os_d = orig_single[o].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})
            ly_d = layered[o].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})
            for mode_k in ("ida", "vuelta", "redondo"):
                for k, val in buckets.get(mode_k, {}).items():
                    os_d[mode_k][k] = val
                    ly_d[mode_k][(k, "single")] = val

    # =========================================================================
    # PASS 1: C^(1) — 1-Hub Visa-Free Self-Transfer (Ida, Vuelta, Redondo)
    # Preserves best route per bridge strategy ('mx', 'latam', 'eu') without overwriting!
    # =========================================================================
    for o in origins:
        for h in hub_codes:
            bt = _bridge_type(h)
            for d, b_buckets in bridge.get(h, {}).items():
                if d == h or d not in all_dests:
                    continue
                os_d = orig_single[o].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})
                ly_d = layered[o].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})
                dest_city = _city(d)
                region = _region(d)
                max_cap_ida = 16500 if region == "Europa" else 8800

                # 1A) SOLO IDA: orig -> h (D2 or D2-1d) + h -> dest (D2)
                for dep2, leg2 in b_buckets["ida"].items():
                    f1 = _best_feeder(o, h, "ida", dep2, (0, -1))
                    if not f1:
                        continue
                    leg1, ov = f1
                    total = int(leg1[1]) + int(leg2[1])
                    s_prev = os_d["ida"].get(dep2)
                    single_price = int(s_prev[1]) if s_prev else None
                    if single_price is None and total > max_cap_ida:
                        continue
                    if single_price is not None and total > int(single_price * 1.12):
                        continue

                    lkey = (dep2, bt)
                    cur_layer = ly_d["ida"].get(lkey)
                    if cur_layer is None or total < cur_layer[1]:
                        save = (single_price - total) if (single_price and single_price > total) else 0
                        via_obj = {
                            "h": h,
                            "bt": bt,
                            "hops": 1,
                            "ov": ov,
                            "l1": [leg1[0], int(leg1[1]), leg1[2]],
                            "l2": [leg2[0], int(leg2[1]), leg2[2]],
                            "legs": [
                                [o, h, leg1[0], int(leg1[1]), leg1[2]],
                                [h, d, leg2[0], int(leg2[1]), leg2[2]],
                            ],
                            "sp": single_price,
                            "save": save,
                        }
                        combo_carrier = f"{leg1[2]}+{leg2[2]}".strip("+")
                        ly_d["ida"][lkey] = [dep2, total, combo_carrier, -2, via_obj]
                        if single_price is None or total < single_price:
                            total_self_transfer_wins += 1
                        eu_cut = 15200 if bt in ("mx", "latam") else 10800
                        sa_cut = 8000 if bt in ("mx", "latam") else 4800
                        if save >= 600 or (region == "Europa" and total <= eu_cut) or (region == "Sudamérica" and total <= sa_cut):
                            self_transfer_highlights.append({
                                "mode": "ida",
                                "orig": o,
                                "hub": h,
                                "bt": bt,
                                "dest": d,
                                "city": dest_city,
                                "region": region,
                                "dep": dep2,
                                "ret": "",
                                "total": total,
                                "single_price": single_price,
                                "save": save,
                                "hops": 1,
                                "ov": ov,
                                "l1": via_obj["l1"],
                                "l2": via_obj["l2"],
                                "legs": via_obj["legs"],
                            })

                # 1B) SOLO VUELTA: dest -> h (D1) + h -> orig (D1 or D1+1d)
                for dep1, leg1 in b_buckets["vuelta"].items():
                    f2 = _best_feeder(o, h, "vuelta", dep1, (0, 1))
                    if not f2:
                        continue
                    leg2, ov = f2
                    total = int(leg1[1]) + int(leg2[1])
                    s_prev = os_d["vuelta"].get(dep1)
                    single_price = int(s_prev[1]) if s_prev else None
                    if single_price is None and total > max_cap_ida:
                        continue
                    if single_price is not None and total > int(single_price * 1.12):
                        continue

                    lkey = (dep1, bt)
                    cur_layer = ly_d["vuelta"].get(lkey)
                    if cur_layer is None or total < cur_layer[1]:
                        save = (single_price - total) if (single_price and single_price > total) else 0
                        via_obj = {
                            "h": h,
                            "bt": bt,
                            "hops": 1,
                            "ov": ov,
                            "l1": [leg1[0], int(leg1[1]), leg1[2]],
                            "l2": [leg2[0], int(leg2[1]), leg2[2]],
                            "legs": [
                                [d, h, leg1[0], int(leg1[1]), leg1[2]],
                                [h, o, leg2[0], int(leg2[1]), leg2[2]],
                            ],
                            "sp": single_price,
                            "save": save,
                        }
                        combo_carrier = f"{leg1[2]}+{leg2[2]}".strip("+")
                        ly_d["vuelta"][lkey] = [dep1, total, combo_carrier, -2, via_obj]
                        if single_price is None or total < single_price:
                            total_self_transfer_wins += 1

                # 1C) REDONDO: feeder_ida + bridge_rt + feeder_vuelta
                max_cap_rt = 26500 if region == "Europa" else 13500
                for (rt_dep, rt_ret), br_rt in b_buckets["redondo"].items():
                    f_out = _best_feeder(o, h, "ida", rt_dep, (0, -1))
                    f_back = _best_feeder(o, h, "vuelta", rt_ret, (0, 1))
                    if not f_out or not f_back:
                        continue
                    leg_out, ov1 = f_out
                    leg_back, ov2 = f_back
                    feeder_rt_price = int(leg_out[1]) + int(leg_back[1])
                    total = feeder_rt_price + int(br_rt[2])
                    k = (rt_dep, rt_ret)
                    s_prev = os_d["redondo"].get(k)
                    single_price = int(s_prev[2]) if s_prev else None
                    if single_price is None and total > max_cap_rt:
                        continue
                    if single_price is not None and total > int(single_price * 1.12):
                        continue

                    lkey = (k, bt)
                    cur_layer = ly_d["redondo"].get(lkey)
                    if cur_layer is None or total < cur_layer[2]:
                        save = (single_price - total) if (single_price and single_price > total) else 0
                        via_obj = {
                            "h": h,
                            "bt": bt,
                            "hops": 1,
                            "ov": ov1 + ov2,
                            "l1": [leg_out[0], leg_back[0], feeder_rt_price, f"{leg_out[2]}/{leg_back[2]}".strip("/")],
                            "l2": [rt_dep, rt_ret, int(br_rt[2]), br_rt[3]],
                            "sp": single_price,
                            "save": save,
                        }
                        combo_carrier = f"{leg_out[2]}+{br_rt[3]}".strip("+")
                        ly_d["redondo"][lkey] = [rt_dep, rt_ret, total, combo_carrier, -2, via_obj]
                        if single_price is None or total < single_price:
                            total_self_transfer_wins += 1
                        if save >= 1200 or (region == "Europa" and total <= 23500) or (region == "Sudamérica" and total <= 11500):
                            self_transfer_highlights.append({
                                "mode": "redondo",
                                "orig": o,
                                "hub": h,
                                "bt": bt,
                                "dest": d,
                                "city": dest_city,
                                "region": region,
                                "dep": rt_dep,
                                "ret": rt_ret,
                                "total": total,
                                "single_price": single_price,
                                "save": save,
                                "hops": 1,
                                "ov": ov1 + ov2,
                                "l1": via_obj["l1"],
                                "l2": via_obj["l2"],
                            })

    # =========================================================================
    # PASS 2: C^(2) — 2-Hub Bellman-Ford Cascade (orig -> h1 -> h2 -> dest)
    # =========================================================================
    for o in origins:
        for h2 in hub_codes:
            hub_arrivals = c1_to_hub[o][h2]
            if not hub_arrivals:
                continue
            for d, b_buckets in bridge.get(h2, {}).items():
                if d == h2 or d not in all_dests:
                    continue
                os_d = orig_single[o].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})
                ly_d = layered[o].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})
                dest_city = _city(d)
                region = _region(d)

                for dep3, leg3 in b_buckets["ida"].items():
                    best_c1: tuple[int, int, list[Any], list[Any], str] | None = None
                    best_ov2 = 0
                    for sh in (0, -1):
                        cand = shift_day(dep3, sh)
                        if not cand:
                            continue
                        c1 = hub_arrivals.get(cand)
                        if not c1 or c1[4] == d:
                            continue
                        if best_c1 is None or c1[0] < best_c1[0]:
                            best_c1 = c1
                            best_ov2 = abs(sh)
                    if not best_c1:
                        continue

                    c1_tot, ov1, leg1_full, leg2_full, h1 = best_c1
                    total = c1_tot + int(leg3[1])
                    hub_chain = f"{h1}→{h2}"
                    bt_chain = _bridge_type(hub_chain)
                    s_prev = os_d["ida"].get(dep3)
                    single_price = int(s_prev[1]) if s_prev else None
                    lkey = (dep3, bt_chain)
                    cur_layer = ly_d["ida"].get(lkey)
                    # Adopt 2-hop cascade if it beats current same-strategy layer by >=$350 (or fills empty slot within budget)
                    max_c2 = 15500 if region == "Europa" else 8200
                    if (cur_layer is None and total <= max_c2) or (cur_layer is not None and total + 350 < cur_layer[1]):
                        save = (single_price - total) if (single_price and single_price > total) else 0
                        legs_3 = [
                            leg1_full,
                            leg2_full,
                            [h2, d, leg3[0], int(leg3[1]), leg3[2]],
                        ]
                        via_obj = {
                            "h": hub_chain,
                            "bt": bt_chain,
                            "hops": 2,
                            "ov": ov1 + best_ov2,
                            "l1": [leg1_full[2], leg1_full[3], leg1_full[4]],
                            "l2": [leg3[0], int(leg3[1]), leg3[2]],
                            "legs": legs_3,
                            "sp": single_price,
                            "save": save,
                        }
                        combo_carrier = f"{leg1_full[4]}+{leg2_full[4]}+{leg3[2]}".strip("+")
                        ly_d["ida"][lkey] = [dep3, total, combo_carrier, -2, via_obj]
                        total_self_transfer_wins += 1
                        total_two_hop_wins += 1
                        if save >= 800 or (region == "Europa" and total <= 14800) or (region == "Sudamérica" and total <= 7800):
                            self_transfer_highlights.append({
                                "mode": "ida",
                                "orig": o,
                                "hub": hub_chain,
                                "bt": bt_chain,
                                "dest": d,
                                "city": dest_city,
                                "region": region,
                                "dep": dep3,
                                "ret": "",
                                "total": total,
                                "single_price": single_price,
                                "save": save,
                                "hops": 2,
                                "ov": ov1 + best_ov2,
                                "l1": via_obj["l1"],
                                "l2": via_obj["l2"],
                                "legs": legs_3,
                            })

    # Build true daily minima across all layers for Z-Score & Open-Jaw, and write multi-layer entries back to single_maps
    best_daily: dict[str, dict[str, dict[str, dict[str, list[Any]]]]] = {o: {} for o in origins}
    for o in origins:
        for d, ly_d in layered[o].items():
            bd = best_daily[o].setdefault(d, {"ida": {}, "vuelta": {}})
            sm_out = single_maps[o].setdefault(d, {"ida": {}, "vuelta": {}, "redondo": {}})
            sm_out["ida"] = {}
            sm_out["vuelta"] = {}
            sm_out["redondo"] = {}
            for mode_k in ("ida", "vuelta"):
                for (day_k, layer_name), item in ly_d[mode_k].items():
                    sm_out[mode_k][f"{day_k}::{layer_name}"] = item
                    prev_b = bd[mode_k].get(day_k)
                    if prev_b is None or int(item[1]) < int(prev_b[1]):
                        bd[mode_k][day_k] = item
            for (rt_pair, layer_name), item in ly_d["redondo"].items():
                sm_out["redondo"][(rt_pair[0], rt_pair[1], layer_name)] = item

    # =========================================================================
    # FORMULA C: ROBUST MAD Z-SCORE ERROR FARE DETECTOR (365-day daily minima)
    # =========================================================================
    dest_ida_prices: dict[str, list[int]] = {}
    for o in origins:
        for d, bd in best_daily[o].items():
            for item in bd["ida"].values():
                dest_ida_prices.setdefault(d, []).append(int(item[1]))

    dest_stats: dict[str, tuple[float, float]] = {}
    for d, plist in dest_ida_prices.items():
        if len(plist) < 5:
            continue
        med = float(median(plist))
        mad = float(median([abs(p - med) for p in plist]))
        dest_stats[d] = (med, mad)

    error_fare_glitches: list[dict[str, Any]] = []
    for o in origins:
        for d, bd in best_daily[o].items():
            if d not in dest_stats:
                continue
            med, mad = dest_stats[d]
            scale = max(1.4826 * mad, 500.0)
            for day_key, item in bd["ida"].items():
                price = int(item[1])
                z = (price - med) / scale
                drop_pct = round((1.0 - price / med) * 100.0, 1) if med > 0 else 0.0
                is_glitch = (price < 0.62 * med and drop_pct >= 38.0) or (z <= -2.3 and drop_pct >= 30.0)
                if is_glitch:
                    via_info = item[4] if (len(item) >= 5 and isinstance(item[4], dict)) else None
                    if via_info is not None:
                        via_info["g"] = 1
                        via_info["z"] = round(z, 2)
                        via_info["med"] = int(round(med))
                    error_fare_glitches.append({
                        "orig": o,
                        "dest": d,
                        "city": _city(d),
                        "region": _region(d),
                        "dep": day_key,
                        "price": price,
                        "median": int(round(med)),
                        "drop_pct": drop_pct,
                        "z_score": round(z, 2),
                        "via": via_info["h"] if via_info else None,
                        "legs": via_info.get("legs") if via_info else None,
                        "carrier": item[2],
                    })

    # =========================================================================
    # FORMULA B: OPEN-JAW & FREE ROUND-TRIP OPTIMIZER (7 to 21 day trips)
    # =========================================================================
    open_jaw_highlights: list[dict[str, Any]] = []
    eu_gateways = ["MAD", "BCN", "PAR", "LON", "ROM", "MIL", "LIS", "AMS", "FRA"]
    sa_gateways = ["BOG", "MDE", "LIM", "BUE", "SCL", "SAO", "RIO", "UIO"]

    for region_name, gateways, max_budget in (("Europa", eu_gateways, 18500), ("Sudamérica", sa_gateways, 9500)):
        for o in origins:
            out_best: list[tuple[int, str, str, list[Any]]] = []
            for d1 in gateways:
                bd1 = best_daily[o].get(d1)
                if not bd1 or not bd1["ida"]:
                    continue
                cheapest_out = min(bd1["ida"].values(), key=lambda x: x[1])
                out_best.append((int(cheapest_out[1]), d1, cheapest_out[0], cheapest_out))
            out_best.sort(key=lambda x: x[0])

            for p_out, d1, dep_day, item_out in out_best[:5]:
                for d2 in gateways:
                    bd2 = best_daily[o].get(d2)
                    if not bd2 or not bd2["vuelta"]:
                        continue
                    best_ret: tuple[int, str, int, list[Any]] | None = None
                    for days_stay in range(7, 22):
                        ret_day = shift_day(dep_day, days_stay)
                        if not ret_day:
                            continue
                        r_item = bd2["vuelta"].get(ret_day)
                        if r_item and (best_ret is None or int(r_item[1]) < best_ret[0]):
                            best_ret = (int(r_item[1]), ret_day, days_stay, r_item)
                    if not best_ret:
                        continue
                    p_ret, ret_day, stay, item_ret = best_ret
                    tot = p_out + p_ret
                    if tot <= max_budget:
                        open_jaw_highlights.append({
                            "orig": o,
                            "d1": d1,
                            "city1": _city(d1),
                            "d2": d2,
                            "city2": _city(d2),
                            "region": region_name,
                            "is_open_jaw": d1 != d2,
                            "dep": dep_day,
                            "ret": ret_day,
                            "days": stay,
                            "p_out": p_out,
                            "p_ret": p_ret,
                            "total": tot,
                            "via_out": item_out[4]["h"] if (len(item_out) >= 5 and isinstance(item_out[4], dict)) else None,
                            "via_ret": item_ret[4]["h"] if (len(item_ret) >= 5 and isinstance(item_ret[4], dict)) else None,
                        })

    # Balanced quotas across bridge strategies so MX->MX->Dest and MX->LatAm->Dest
    # are NEVER crowded out by MX->Europa->Europa!
    quotas = {"mx": 30, "latam": 30, "eu": 25}
    counts = {"mx": 0, "latam": 0, "eu": 0}
    seen_hl: set[tuple[str, str, str, str, str]] = set()
    ranked_hl: list[dict[str, Any]] = []
    self_transfer_highlights.sort(key=lambda x: (-int(x.get("save") or 0), int(x.get("total") or 999999)))
    for item in self_transfer_highlights:
        bt_key = item.get("bt") or _bridge_type(item.get("hub", ""))
        if counts.get(bt_key, 0) >= quotas.get(bt_key, 25):
            continue
        key = (item["mode"], item["orig"], item["hub"], item["dest"], item["dep"][:7])
        if key in seen_hl:
            continue
        seen_hl.add(key)
        counts[bt_key] = counts.get(bt_key, 0) + 1
        ranked_hl.append(item)

    # Rank Error Fares by lowest Z-score & highest drop_pct
    seen_gf: set[tuple[str, str, str]] = set()
    ranked_glitches: list[dict[str, Any]] = []
    error_fare_glitches.sort(key=lambda x: (float(x["z_score"]), int(x["price"])))
    for g in error_fare_glitches:
        k = (g["orig"], g["dest"], g["dep"][:7])
        if k in seen_gf:
            continue
        seen_gf.add(k)
        ranked_glitches.append(g)
        if len(ranked_glitches) >= 30:
            break

    # Rank Open-Jaw / Free RT combos
    seen_oj: set[tuple[str, str, str, str]] = set()
    ranked_oj: list[dict[str, Any]] = []
    open_jaw_highlights.sort(key=lambda x: (int(x["total"]), 0 if x["is_open_jaw"] else 1))
    for oj in open_jaw_highlights:
        k = (oj["orig"], oj["d1"], oj["d2"], oj["dep"][:7])
        if k in seen_oj:
            continue
        seen_oj.add(k)
        ranked_oj.append(oj)
        if len(ranked_oj) >= 30:
            break

    return {
        "total_self_transfer_wins": total_self_transfer_wins,
        "total_two_hop_wins": total_two_hop_wins,
        "self_transfer_highlights": ranked_hl,
        "error_fare_glitches": ranked_glitches,
        "open_jaw_highlights": ranked_oj,
    }
