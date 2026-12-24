from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from db.d1_sync import CloudflareD1Sync
from db.repository import RadarRepository, utc_now_iso
from detector.ai_filter import GeminiSemanticFilter
from detector.arbitrage import (
    find_cross_store_arbitrage,
    update_baseline_and_detect_drops,
)
from detector.gold_arbitrage import find_gold_spot_arbitrage
from detector.math_filter import MathAnomalyDetector
from evidence.capture import capture_profeco_evidence
from notifier.telegram import TelegramNotifier
from scrapers.base import PoliteHttpClient, ScrapeAttempt
from scrapers.flights_rss import run_flights_monitor
from scrapers.mega_retailers import (
    scrape_costco_mx,
    scrape_homedepot_mx,
    scrape_ikea_mx,
    scrape_sears_mx,
    scrape_sodimac_mx,
)
from scrapers.mercadolibre_oauth import MercadoLibreOAuthScraper
from scrapers.shopify import scrape_shopify_store
from scrapers.sitemap_delta import scan_shopify_sitemap_deltas
from scrapers.travelpayouts_flights import TravelpayoutsFlightsMonitor
from scrapers.vtex import scrape_vtex_store
from scrapers.woocommerce import scrape_woocommerce_store

BASE_DIR = Path(__file__).resolve().parent


def load_config(config_path: Path = BASE_DIR / "config" / "stores.yaml") -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _scrape_single_store(
    store_cfg: dict[str, Any],
    global_cfg: dict[str, Any],
    probe_only: bool,
) -> list[ScrapeAttempt]:
    client = PoliteHttpClient(
        min_delay=float(global_cfg.get("min_delay_sec", 2.0)),
        max_delay=float(global_cfg.get("max_delay_sec", 4.0)),
        timeout=int(global_cfg.get("request_timeout_sec", 20)),
    )
    page_size = int(global_cfg.get("page_size", 40))
    try:
        plat = store_cfg["platform"]
        if plat == "shopify":
            attempts = scrape_shopify_store(client, store_cfg, page_size=page_size, probe_only=probe_only)
            # Sitemap <lastmod> Delta Scanner on Tier-1 Shopify stores catches freshly repriced SKUs on page 50+!
            if not probe_only and int(store_cfg.get("tier", 2)) == 1 and any(a.ok for a in attempts):
                try:
                    delta_items = scan_shopify_sitemap_deltas(client, store_cfg, window_minutes=45, max_delta_products=14)
                    if delta_items:
                        attempts.append(
                            ScrapeAttempt(
                                store=store_cfg["id"],
                                platform="shopify",
                                endpoint=f"{store_cfg['base_url'].rstrip('/')}/sitemap_products_1.xml",
                                http_status=200,
                                ok=True,
                                items=delta_items,
                                response_ms=0,
                            )
                        )
                except Exception:
                    pass
            return attempts
        if plat == "vtex":
            return scrape_vtex_store(client, store_cfg, page_size=page_size, probe_only=probe_only)
        if plat == "costco_occ":
            return scrape_costco_mx(client, store_cfg, page_size=page_size, probe_only=probe_only)
        if plat == "ikea_search":
            return scrape_ikea_mx(client, store_cfg, page_size=page_size, probe_only=probe_only)
        if plat == "sears_algolia":
            return scrape_sears_mx(client, store_cfg, page_size=page_size, probe_only=probe_only)
        if plat == "sodimac_next":
            return scrape_sodimac_mx(client, store_cfg, page_size=page_size, probe_only=probe_only)
        if plat == "homedepot_next":
            return scrape_homedepot_mx(client, store_cfg, page_size=page_size, probe_only=probe_only)
        if plat == "woocommerce":
            return scrape_woocommerce_store(client, store_cfg, page_size=page_size, probe_only=probe_only)
        return []
    finally:
        client.close()


def process_phase2_pipeline(
    anomalies: list[dict[str, Any]],
    repo: RadarRepository,
    ai_filter: GeminiSemanticFilter,
    notifier: TelegramNotifier,
) -> None:
    if not anomalies:
        return
    print(f"\n[Fase 2] Evaluando {len(anomalies)} candidato(s) con IA / Reglas Deterministas / Telegram / Escudo Profeco...")
    for anomaly in anomalies:
        ev = ai_filter.evaluate_product_anomaly(anomaly)
        reasons_txt = str(anomaly.get("math_reasons") or "")
        is_verified_deterministic = any(
            t in reasons_txt
            for t in (
                "tipo:oro_bajo_spot",
                "Arbitraje EAN Exacto",
                "tipo:caida_historica",
                "error_humano:decimal_",
                "error_humano:digito_inicial_faltante",
            )
        )
        if ev.evaluated:
            is_real = ev.is_real_glitch
            conf = ev.confidence
            est_price = ev.estimated_market_price_mxn
            reason = ev.reason
        elif is_verified_deterministic or int(anomaly.get("math_score") or 0) >= 88:
            # $0 Autonomous Mode: dispatch high-certainty mathematical glitches even when GEMINI_API_KEY is unset!
            is_real = True
            conf = min(96, max(82, int(anomaly.get("math_score") or 85)))
            est_price = float(anomaly.get("reference_price") or anomaly.get("detected_price") or 0)
            reason = f"Verificación matemática determinista: {reasons_txt[:140]}"
        else:
            continue

        evidence_dir_str = None
        evidence_hash = None
        screenshot_path = None

        if is_real and conf >= 88:
            try:
                pkg = capture_profeco_evidence(
                    anomaly,
                    raw_payload=anomaly.get("raw_payload"),
                    evidence_root=BASE_DIR / "evidence",
                )
                evidence_dir_str = str(pkg.evidence_dir.relative_to(BASE_DIR))
                evidence_hash = pkg.sha256_hash
                screenshot_path = pkg.screenshot_path
                print(
                    f"  [PROFECO] Evidencia guardada en {evidence_dir_str} "
                    f"SHA-256={evidence_hash[:16]}..."
                )
            except Exception as exc:
                print(f"  [PROFECO SKIP] #{anomaly.get('id')}: {exc}")

        notified_at = None
        if is_real and conf >= 78:
            sent, msg = notifier.send_glitch_alert(
                anomaly,
                is_real_glitch=is_real,
                ai_confidence=conf,
                ai_estimated_price=est_price,
                ai_reason=reason,
                screenshot_path=screenshot_path,
                evidence_hash=evidence_hash,
            )
            if sent:
                notified_at = utc_now_iso()
            print(f"  [TELEGRAM] #{anomaly['id']}: {msg}")

        repo.update_anomaly_ai_and_evidence(
            anomaly["id"],
            ai_is_glitch=is_real,
            ai_confidence=conf,
            ai_estimated_market_price=est_price,
            ai_reason=reason,
            notified_at=notified_at,
            evidence_dir=evidence_dir_str,
            evidence_hash=evidence_hash,
        )


def run_scrape(
    cfg: dict[str, Any],
    repo: RadarRepository,
    *,
    probe_only: bool = False,
    store_filter: list[str] | None = None,
    tier_filter: int | None = None,
    max_workers: int = 12,
) -> list[dict[str, Any]]:
    global_cfg = cfg.get("global", {})
    stores = [s for s in cfg.get("stores", []) if s.get("enabled", True)]
    if tier_filter is not None:
        stores = [s for s in stores if int(s.get("tier", 2)) == tier_filter]
    if store_filter:
        allowed = set(store_filter)
        stores = [s for s in stores if s["id"] in allowed]

    # Round-robin platform interleaving prevents burst traffic on Shopify's shared Anycast IP
    by_plat: dict[str, list[dict[str, Any]]] = {}
    for s in stores:
        by_plat.setdefault(s["platform"], []).append(s)
    interleaved: list[dict[str, Any]] = []
    while any(by_plat.values()):
        for p_key in list(by_plat.keys()):
            if by_plat[p_key]:
                interleaved.append(by_plat[p_key].pop(0))
    stores = interleaved

    detector = MathAnomalyDetector(
        exclude_keywords=global_cfg.get("exclude_keywords", []),
        high_value_categories=global_cfg.get("high_value_categories", []),
    )

    bootstrapped_map = {s["id"]: repo.is_store_bootstrapped(s["id"]) for s in stores}
    new_anomalies: list[dict[str, Any]] = []

    print(
        f"[Radar MX] Iniciando {'PROBE' if probe_only else 'SCRAPE REAL'} "
        f"sobre {len(stores)} tiendas (paralelismo={max_workers})..."
    )

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {
            pool.submit(_scrape_single_store, s, global_cfg, probe_only): s for s in stores
        }
        for fut in as_completed(future_map):
            store_cfg = future_map[fut]
            store_id = store_cfg["id"]
            try:
                attempts = fut.result()
            except Exception as exc:
                repo.record_store_health(
                    store=store_id,
                    platform=store_cfg["platform"],
                    endpoint=store_cfg["base_url"],
                    http_status=None,
                    ok=False,
                    items_extracted=0,
                    response_ms=0,
                    error_message=f"Unhandled exception: {exc}",
                )
                print(f"  [FAIL] {store_id}: {exc}")
                continue

            total_items = 0
            ok_count = 0
            seen_skus: set[str] = set()
            for att in attempts:
                repo.record_store_health(
                    store=att.store,
                    platform=att.platform,
                    endpoint=att.endpoint,
                    http_status=att.http_status,
                    ok=att.ok,
                    items_extracted=len(att.items),
                    response_ms=att.response_ms,
                    error_message=att.error_message,
                )
                if not att.ok:
                    continue
                ok_count += 1
                if probe_only:
                    total_items += len(att.items)
                    continue

                cat_p10_cache: dict[str, tuple[float | None, int]] = {}
                for item in att.items:
                    if item["sku"] in seen_skus:
                        continue
                    seen_skus.add(item["sku"])
                    hist_med, hist_n = repo.get_historical_median(item["store"], item["sku"])
                    cat = item["category"]
                    if cat not in cat_p10_cache:
                        cat_p10_cache[cat] = repo.get_category_p10(cat)
                    cat_p10, _ = cat_p10_cache[cat]
                    is_new = repo.upsert_product_and_history(item, commit=False)
                    total_items += 1

                    res = detector.evaluate(
                        item,
                        historical_median=hist_med,
                        history_samples=hist_n,
                        category_p10=cat_p10,
                        is_new_product=is_new,
                        store_bootstrapped=bootstrapped_map.get(store_id, False),
                    )
                    if res.is_candidate and not repo.was_anomaly_recently_recorded(
                        item["store"], item["sku"], item["current_price"], hours=24
                    ):
                        anomaly_record = {
                            "store": item["store"],
                            "sku": item["sku"],
                            "title": item["title"],
                            "category": item["category"],
                            "detected_price": item["current_price"],
                            "reference_price": res.reference_price,
                            "discount_pct": res.discount_pct,
                            "math_score": res.score,
                            "math_reasons": ", ".join(res.reasons),
                            "url": item["url"],
                            "image_url": item.get("image_url"),
                            "raw_payload": item.get("raw_payload"),
                        }
                        anomaly_id = repo.insert_anomaly(anomaly_record)
                        anomaly_record["id"] = anomaly_id
                        new_anomalies.append(anomaly_record)
                repo.conn.commit()

            status_tag = "OK" if ok_count > 0 else "ERR"
            last_err = next((a.error_message for a in attempts if not a.ok), "")
            last_code = attempts[-1].http_status if attempts else None
            print(
                f"  [{status_tag}] {store_id:28s} ({store_cfg['platform']:11s}) "
                f"HTTP={str(last_code):4s} items={total_items:4d} {last_err[:80]}"
            )

    if not probe_only:
        hist_drops, restocks, baseline_n = update_baseline_and_detect_drops(
            repo.conn, path=BASE_DIR / "data" / "price_baseline.json.gz"
        )
        arb_hits = find_cross_store_arbitrage(repo.conn)
        gold_hits, gold_spot = find_gold_spot_arbitrage(repo.conn, max_price_to_melt_ratio=1.18)
        spot_14k = gold_spot.get("mxn_per_gram_14k", "N/D") if gold_spot.get("ok") else "N/D"
        print(
            f"\n[ProGlitch Insider] Histórico={baseline_n} SKUs | "
            f"Caídas={len(hist_drops)} | Re-stocks={len(restocks)} | "
            f"Arbitraje EAN/Modelo={len(arb_hits)} | Oro Spot (14K=${spot_14k}/g)={len(gold_hits)}"
        )

        def _register_insider(hit: dict[str, Any], tag: str, ref_price: float, disc_pct: float, score: int) -> None:
            cur_p = float(hit.get("current_price") or hit.get("detected_price") or 0)
            if cur_p <= 0 or repo.was_anomaly_recently_recorded(hit["store"], hit["sku"], cur_p, hours=24):
                return
            rec = {
                "store": hit["store"],
                "sku": hit["sku"],
                "title": hit["title"],
                "category": hit["category"],
                "detected_price": cur_p,
                "reference_price": ref_price,
                "discount_pct": disc_pct,
                "math_score": score,
                "math_reasons": f"{tag}, {hit['reason']}",
                "url": hit["url"],
                "image_url": hit.get("image_url"),
                "raw_payload": {"insider_tag": tag, "detail": hit.get("reason")},
            }
            rec["id"] = repo.insert_anomaly(rec)
            new_anomalies.append(rec)

        for gh in gold_hits[:20]:
            if gh["price_to_melt_ratio"] <= 1.05:
                _register_insider(gh, "tipo:oro_bajo_spot", gh["reference_price"], gh["discount_pct"], 95)
        for h in hist_drops[:40]:
            _register_insider(h, "tipo:caida_historica", h["historical_median"], h["historical_drop_pct"], 92)
        for r in restocks[:30]:
            _register_insider(r, "tipo:restock_glitch", r["historical_median"], r["restock_drop_pct"], 85)
        for a in arb_hits[:40]:
            tag_a = "Arbitraje EAN Exacto" if a.get("is_ean_match") else "tipo:arbitraje_real"
            ref_a = float(a.get("second_best_price") or a.get("market_median") or 0)
            _register_insider(a, tag_a, ref_a, a["arbitrage_discount_pct"], 91 if a.get("is_ean_match") else 88)

    return new_anomalies


def run_dry_run_alert(
    cfg: dict[str, Any],
    repo: RadarRepository,
    ai_filter: GeminiSemanticFilter,
    notifier: TelegramNotifier,
) -> int:
    """
    Phase 2 verification command: picks a REAL high-ticket product already saved in SQLite,
    simulates ONLY a 10x price drop IN MEMORY (without modifying SQLite), and verifies:
      1) Math filter
      2) Gemini AI semantic filter (if GEMINI_API_KEY is set)
      3) Escudo Profeco Playwright full-page screenshot + SHA-256 package
      4) Telegram alert formatting & dispatch (if TELEGRAM_BOT_TOKEN & CHAT_ID are set)
    """
    samples = repo.get_sample_products(20)
    if not samples:
        print("[DRY-RUN] No hay productos reales en SQLite. Ejecuta primero: python main.py --run")
        return 1

    # Pick a high-ticket product with a clean URL
    real_prod = next((p for p in samples if p["current_price"] >= 5000), samples[0])
    original_price = float(real_prod["current_price"])
    simulated_drop_price = round(original_price / 10.0, 2)

    print("\n=== DRY-RUN ALERT (Producto REAL de SQLite, caída 10x solo en memoria) ===")
    print(f"  Tienda   : {real_prod['store']}")
    print(f"  SKU      : {real_prod['sku']}")
    print(f"  Título   : {real_prod['title']}")
    print(f"  Precio BD: ${original_price:,.2f} MXN -> Simulado en memoria: ${simulated_drop_price:,.2f} MXN")
    print(f"  URL real : {real_prod['url']}")

    global_cfg = cfg.get("global", {})
    detector = MathAnomalyDetector(
        exclude_keywords=global_cfg.get("exclude_keywords", []),
        high_value_categories=global_cfg.get("high_value_categories", []),
    )
    in_memory_item = dict(real_prod)
    in_memory_item["current_price"] = simulated_drop_price
    in_memory_item["list_price"] = original_price

    math_res = detector.evaluate(
        in_memory_item,
        historical_median=original_price,
        history_samples=5,
        category_p10=original_price * 0.5,
        is_new_product=False,
        store_bootstrapped=True,
    )
    print(f"\n[1/4] Filtro Matemático: candidate={math_res.is_candidate} score={math_res.score} reasons={math_res.reasons}")

    anomaly = {
        "store": real_prod["store"],
        "sku": real_prod["sku"],
        "title": real_prod["title"],
        "category": real_prod["category"],
        "detected_price": simulated_drop_price,
        "reference_price": original_price,
        "discount_pct": math_res.discount_pct or 90.0,
        "math_score": math_res.score,
        "math_reasons": ", ".join(math_res.reasons),
        "url": real_prod["url"],
        "raw_payload": {"dry_run": True, "db_record": real_prod},
    }

    ai_ev = ai_filter.evaluate_product_anomaly(anomaly)
    if ai_ev.evaluated:
        print(
            f"[2/4] Filtro IA Gemini: is_real_glitch={ai_ev.is_real_glitch} "
            f"confidence={ai_ev.confidence} est=${ai_ev.estimated_market_price_mxn:,.2f} "
            f"reason='{ai_ev.reason}'"
        )
        eff_is_glitch = ai_ev.is_real_glitch
        eff_conf = ai_ev.confidence
        eff_est = ai_ev.estimated_market_price_mxn
        eff_reason = ai_ev.reason
    else:
        print(f"[2/4] Filtro IA Gemini: OMITIDO ({ai_ev.error}) -> continuando prueba de Escudo Profeco + Telegram preview")
        eff_is_glitch = True
        eff_conf = 90
        eff_est = original_price
        eff_reason = "Dry-run sin GEMINI_API_KEY: caída 10x verificada matemáticamente sobre producto real."

    print("[3/4] Escudo Profeco: Capturando JSON crudo + screenshot real con Playwright...")
    pkg = capture_profeco_evidence(
        anomaly,
        raw_payload=anomaly["raw_payload"],
        evidence_root=BASE_DIR / "evidence",
    )
    print(f"      Carpeta   : {pkg.evidence_dir}")
    print(f"      Screenshot: {pkg.screenshot_path} (error={pkg.screenshot_error})")
    print(f"      SHA-256   : {pkg.sha256_hash}")

    sent, tg_msg = notifier.send_glitch_alert(
        anomaly,
        is_real_glitch=eff_is_glitch,
        ai_confidence=eff_conf,
        ai_estimated_price=eff_est,
        ai_reason=eff_reason,
        screenshot_path=pkg.screenshot_path,
        evidence_hash=pkg.sha256_hash,
        dry_run=True,
    )
    print(f"[4/4] Telegram: sent={sent} | {tg_msg}")
    preview = notifier.format_glitch_message(
        anomaly,
        ai_confidence=eff_conf,
        ai_estimated_price=eff_est,
        ai_reason=eff_reason,
        evidence_hash=pkg.sha256_hash,
        dry_run=True,
    )
    print("\n--- PREVIEW MENSAJE TELEGRAM ---")
    print(preview)
    print("--------------------------------")
    print("[DRY-RUN] Base de datos SQLite intacta (0 registros contaminados).")
    return 0


def print_report(repo: RadarRepository) -> None:
    counts = repo.get_summary_counts()
    print("\n=== RESUMEN SQLITE (data/radar.db) ===")
    print(json.dumps(counts, indent=2, ensure_ascii=False))

    print("\n=== STORE_HEALTH (Último estado por tienda) ===")
    for row in repo.get_latest_store_health():
        flag = "OK  " if row["ok"] else "FAIL"
        print(
            f"  [{flag}] {row['store']:28s} | {row['platform']:7s} | "
            f"HTTP={str(row['http_status']):4s} | items={row['items_extracted']:3d} | "
            f"{row['response_ms']:4d}ms | {(row['error_message'] or '')[:65]}"
        )

    print("\n=== MUESTRA DE PRODUCTOS REALES (Top 15 por precio) ===")
    for p in repo.get_sample_products(15):
        lp = f" (antes ${p['list_price']:,.2f})" if p["list_price"] else ""
        print(
            f"  [{p['store']:26s}] [{p['category']:12s}] "
            f"${p['current_price']:>10,.2f} {p['currency']}{lp} | {p['title'][:58]}"
        )

    anomalies = repo.get_recent_anomalies(10)
    print(f"\n=== ANOMALÍAS DETECTADAS ({len(anomalies)} recientes) ===")
    for a in anomalies:
        print(
            f"  #{a['id']} [{a['store']}] score={a['math_score']} "
            f"${a['detected_price']:,.2f} (ref={a['reference_price']}) "
            f"ai={a['ai_is_glitch']}/{a['ai_confidence']} | {a['title'][:52]} | {a['math_reasons']}"
        )

    flights = repo.get_recent_flights(10)
    print(f"\n=== VUELOS ERROR FARES MX ({len(flights)} recientes) ===")
    for f in flights:
        print(f"  [{f['source']:17s}] ({f['origin_airports']}) {f['title'][:75]}")


def main() -> int:
    load_dotenv(BASE_DIR / ".env")
    parser = argparse.ArgumentParser(description="Radar de Glitches MX (Fases 1, 2 y 3)")
    parser.add_argument("--probe", action="store_true", help="Audita en vivo las 20 tiendas")
    parser.add_argument("--run", action="store_true", help="Ejecuta extracción real Página 1 + detector + Fase 2")
    parser.add_argument("--flights", action="store_true", help="Ejecuta monitor RSS de Error Fares desde México")
    parser.add_argument("--dry-run-alert", action="store_true", help="Prueba flujo IA + Escudo Profeco + Telegram sin contaminar BD")
    parser.add_argument("--sync-d1", action="store_true", help="Sincroniza resultados a Cloudflare D1 vía REST API")
    parser.add_argument("--report", action="store_true", help="Muestra reporte real de SQLite")
    parser.add_argument("--stores", nargs="*", help="Filtrar por IDs de tienda")
    parser.add_argument("--tier", type=int, choices=[1, 2], help="Filtrar por Tier (1=top 18 tiendas rápidas, 2=resto)")
    parser.add_argument("--turbo-loop", type=int, default=0, help="Repite --run en bucle cada N segundos (ideal en tu Mac con --tier 1)")
    parser.add_argument("--db", default=str(BASE_DIR / "data" / "radar.db"), help="Ruta a SQLite")
    args = parser.parse_args()

    cfg = load_config()
    repo = RadarRepository(args.db)
    ai_filter = GeminiSemanticFilter()
    notifier = TelegramNotifier()
    try:
        if args.probe:
            run_scrape(cfg, repo, probe_only=True, store_filter=args.stores, tier_filter=args.tier)
        if args.run:
            while True:
                anomalies = run_scrape(
                    cfg,
                    repo,
                    probe_only=False,
                    store_filter=args.stores,
                    tier_filter=args.tier,
                )
                meli = MercadoLibreOAuthScraper()
                if meli.is_configured and not args.stores:
                    ml_items = meli.scrape()
                    for item in ml_items:
                        repo.upsert_product_and_history(item, commit=False)
                    repo.conn.commit()
                    if ml_items:
                        repo.record_store_health(
                            store="mercadolibre_mx",
                            platform="mercadolibre",
                            endpoint="https://api.mercadolibre.com/sites/MLM/search",
                            http_status=200,
                            ok=True,
                            items_extracted=len(ml_items),
                            response_ms=250,
                            error_message=None,
                        )
                        print(f"  [OK] mercadolibre_mx              (oauth      ) HTTP=200  items={len(ml_items):4d}")
                process_phase2_pipeline(anomalies, repo, ai_filter, notifier)
                if args.turbo_loop <= 0:
                    break
                print(f"\n[TURBO] Siguiente escaneo Tier {args.tier or 'ALL'} en {args.turbo_loop}s (Ctrl+C para detener)...")
                time.sleep(args.turbo_loop)
        if args.flights:
            print("\n[Fase 3] Consultando feeds RSS en vivo de Error Fares...")
            deals = run_flights_monitor(repo, ai_filter=ai_filter, notifier=notifier)
            print(f"[Fase 3] {len(deals)} vuelo(s) RSS relevantes para México guardados en SQLite.")
            tp = TravelpayoutsFlightsMonitor()
            if tp.is_configured:
                tp_deals = tp.run(repo, notifier=notifier)
                print(f"[Fase 3] Travelpayouts LIVE: {len(tp_deals)} tarifa(s) EU/SA guardadas en SQLite.")
        if args.dry_run_alert:
            return run_dry_run_alert(cfg, repo, ai_filter, notifier)
        if args.sync_d1:
            sync = CloudflareD1Sync()
            res = sync.sync_from_sqlite(repo)
            print(f"\n[Cloudflare D1] Resultado sync: {json.dumps(res, ensure_ascii=False)}")
        if args.report or not any([args.probe, args.run, args.flights, args.dry_run_alert, args.sync_d1]):
            print_report(repo)
    finally:
        repo.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
