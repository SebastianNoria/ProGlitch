#!/usr/bin/env python3
"""
ProGlitch — Auto-Discoverer de tiendas mexicanas de alto valor (costo $0).
Prueba en vivo un directorio de tiendas contra VTEX, Shopify y WooCommerce Store API
sin evadir WAFs ni CAPTCHAs, reportando solo las que responden HTTP 200/206 limpio con JSON real.
"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from curl_cffi import requests as creq

CANDIDATES: list[dict[str, str]] = [
    # Tecnología, cómputo, gaming, drones, audio, fotografía
    {"id": "cyberpuerta", "base_url": "https://www.cyberpuerta.mx", "category": "tecnologia"},
    {"id": "ddtech", "base_url": "https://ddtech.mx", "category": "computo"},
    {"id": "digitalife", "base_url": "https://www.digitalife.com.mx", "category": "computo"},
    {"id": "intercompras", "base_url": "https://intercompras.com", "category": "computo"},
    {"id": "pcel", "base_url": "https://pcel.com", "category": "computo"},
    {"id": "highpro", "base_url": "https://www.highpro.com.mx", "category": "computo"},
    {"id": "xtremechiwas", "base_url": "https://xtremechiwas.com", "category": "gaming"},
    {"id": "zegucom", "base_url": "https://www.zegucom.com.mx", "category": "computo"},
    {"id": "steren", "base_url": "https://www.steren.com.mx", "category": "electronica"},
    {"id": "radioshack_mx", "base_url": "https://www.radioshack.com.mx", "category": "electronica"},
    {"id": "mixup_mx", "base_url": "https://www.mixup.com.mx", "category": "electronica"},
    {"id": "macstore", "base_url": "https://www.macstoreonline.com.mx", "category": "apple"},
    {"id": "xiaomi_mx", "base_url": "https://www.mi.com/mx", "category": "celulares"},
    {"id": "motorola_mx", "base_url": "https://www.motorola.com.mx", "category": "celulares"},
    {"id": "honor_mx", "base_url": "https://www.honor.com/mx", "category": "celulares"},
    {"id": "huawei_mx", "base_url": "https://consumer.huawei.com/mx", "category": "celulares"},
    {"id": "hisense_mx", "base_url": "https://hisense.com.mx", "category": "pantallas"},
    {"id": "tcl_mx", "base_url": "https://www.tcl.com/mx", "category": "pantallas"},
    {"id": "canon_mx", "base_url": "https://www.tiendacanon.com.mx", "category": "camaras"},
    {"id": "nikon_mx", "base_url": "https://www.nikon.com.mx", "category": "camaras"},
    {"id": "profoto_mx", "base_url": "https://profotomexico.com", "category": "camaras"},
    {"id": "fotomecanica", "base_url": "https://www.fotomecanica.mx", "category": "camaras"},
    {"id": "dji_mx", "base_url": "https://dji.mx", "category": "drones"},
    {"id": "helimex", "base_url": "https://helimex.mx", "category": "drones"},
    {"id": "audiofilia", "base_url": "https://audiofilia.com", "category": "audio"},
    {"id": "audiomundo", "base_url": "https://audiomundo.com.mx", "category": "audio"},
    {"id": "gonher", "base_url": "https://www.gonher.com", "category": "audio"},
    {"id": "veerkamp", "base_url": "https://veerkamp.com", "category": "audio"},
    {"id": "bose_mx", "base_url": "https://www.bose.mx", "category": "audio"},
    {"id": "jbl_mx", "base_url": "https://www.jbl.com.mx", "category": "audio"},
    {"id": "sonos_mx", "base_url": "https://www.sonos.com/es-mx", "category": "audio"},
    {"id": "marshall_mx", "base_url": "https://www.marshall.com/mx/es", "category": "audio"},
    # Línea blanca, electrodomésticos, cocina, café
    {"id": "mabe_mx", "base_url": "https://mabeglobal.com/es_MX", "category": "electrodomesticos"},
    {"id": "lg_mx", "base_url": "https://www.lg.com/mx", "category": "electrodomesticos"},
    {"id": "hisense_tienda", "base_url": "https://tienda.hisense.com.mx", "category": "electrodomesticos"},
    {"id": "teka_mx", "base_url": "https://www.teka.com/es-mx", "category": "electrodomesticos"},
    {"id": "kitchenaid_mx", "base_url": "https://www.kitchenaid.mx", "category": "electrodomesticos"},
    {"id": "smeg_mx", "base_url": "https://www.smeg.mx", "category": "electrodomesticos"},
    {"id": "ninja_mx", "base_url": "https://www.ninjakitchen.com.mx", "category": "electrodomesticos"},
    {"id": "shark_mx", "base_url": "https://www.sharkclean.com.mx", "category": "electrodomesticos"},
    {"id": "dyson_mx", "base_url": "https://www.dyson.com.mx", "category": "electrodomesticos"},
    {"id": "breville_mx", "base_url": "https://www.breville.com/mx/es", "category": "electrodomesticos"},
    {"id": "nespresso_mx", "base_url": "https://www.nespresso.com/mx/es", "category": "electrodomesticos"},
    {"id": "weber_mx", "base_url": "https://www.weber.com/MX/es", "category": "parrillas"},
    {"id": "tupperware_mx", "base_url": "https://www.tupperware.com.mx", "category": "hogar"},
    {"id": "vasconia", "base_url": "https://www.vasconia.com", "category": "hogar"},
    {"id": "tramontina_mx", "base_url": "https://www.tramontinastore.com.mx", "category": "hogar"},
    # Herramientas, ferretería, industrial, energía
    {"id": "truper_mx", "base_url": "https://www.truper.com", "category": "herramientas"},
    {"id": "ferrepat", "base_url": "https://www.ferrepat.com", "category": "herramientas"},
    {"id": "herramientasmx", "base_url": "https://herramientas.com.mx", "category": "herramientas"},
    {"id": "karcher_mx", "base_url": "https://www.tiendakarcher.mx", "category": "herramientas"},
    {"id": "makita_mx", "base_url": "https://makitastore.mx", "category": "herramientas"},
    {"id": "bosch_herramientas", "base_url": "https://www.bosch-herramientas.com.mx", "category": "herramientas"},
    {"id": "milwaukee_mx", "base_url": "https://milwaukeetool.com.mx", "category": "herramientas"},
    {"id": "fix_ferreterias", "base_url": "https://www.fixferreterias.com", "category": "herramientas"},
    # Motos, bicicletas, movilidad, deportes
    {"id": "italika_mx", "base_url": "https://www.italika.mx", "category": "motocicletas"},
    {"id": "vento_mx", "base_url": "https://www.vento.com", "category": "motocicletas"},
    {"id": "bajaj_mx", "base_url": "https://mexico.globalbajaj.com", "category": "motocicletas"},
    {"id": "motozone_mx", "base_url": "https://motozone.com.mx", "category": "motocicletas"},
    {"id": "motos_tvs", "base_url": "https://tvsmotor.com.mx", "category": "motocicletas"},
    {"id": "decathlon_mx", "base_url": "https://www.decathlon.com.mx", "category": "deportes"},
    {"id": "innovasport", "base_url": "https://www.innovasport.com", "category": "deportes"},
    {"id": "netshoes_mx", "base_url": "https://www.netshoes.com.mx", "category": "deportes"},
    {"id": "benotto", "base_url": "https://www.benotto.com", "category": "bicicletas"},
    {"id": "specialized_mx", "base_url": "https://www.specialized.com/mx/es", "category": "bicicletas"},
    {"id": "trek_mx", "base_url": "https://www.trekbikes.com/mx/es_MX", "category": "bicicletas"},
    {"id": "garmin_mx", "base_url": "https://www.garmin.com.mx", "category": "relojeria"},
    # Relojes, joyería, lujo, lentes, departamentales
    {"id": "casio_mx", "base_url": "https://www.casiotienda.mx", "category": "relojeria"},
    {"id": "swatch_mx", "base_url": "https://www.swatch.com/es-mx", "category": "relojeria"},
    {"id": "citizen_mx", "base_url": "https://www.citizenwatch.com.mx", "category": "relojeria"},
    {"id": "bulova_mx", "base_url": "https://www.bulova.com.mx", "category": "relojeria"},
    {"id": "invicta_mx", "base_url": "https://invicta.com.mx", "category": "relojeria"},
    {"id": "fossil_mx", "base_url": "https://www.fossil.com/es-mx", "category": "relojeria"},
    {"id": "cristaljoyas", "base_url": "https://www.cristaljoyas.com", "category": "joyeria"},
    {"id": "bizzarro", "base_url": "https://www.joyeriasbizzarro.com", "category": "joyeria"},
    {"id": "pandora_mx", "base_url": "https://www.pandoraoficial.com.mx", "category": "joyeria"},
    {"id": "tous_mx", "base_url": "https://www.tous.com/mx-es", "category": "joyeria"},
    {"id": "swarovski_mx", "base_url": "https://www.swarovski.com/es-MX", "category": "joyeria"},
    {"id": "sunglasshut_mx", "base_url": "https://www.sunglasshut.com/mx", "category": "lentes"},
    {"id": "hawkers_mx", "base_url": "https://www.hawkersco.com/mx", "category": "lentes"},
    {"id": "famsa_mx", "base_url": "https://www.famsa.com", "category": "electrodomesticos"},
    {"id": "mueblerias_dico", "base_url": "https://dico.com.mx", "category": "hogar"},
    {"id": "tamarindo_mx", "base_url": "https://tamarindo.com.mx", "category": "hogar"},
    {"id": "bedbath_mx", "base_url": "https://www.bedbathandbeyond.com.mx", "category": "hogar"},
    {"id": "office_depot_mx", "base_url": "https://www.officedepot.com.mx", "category": "tecnologia"},
    {"id": "office_max_mx", "base_url": "https://www.officemax.com.mx", "category": "tecnologia"},
    {"id": "lumen_mx", "base_url": "https://www.lumen.com.mx", "category": "tecnologia"},
    {"id": "sanborns_claro", "base_url": "https://www.claroshop.com", "category": "tecnologia"},
    {"id": "el_sotano", "base_url": "https://www.elsotano.com", "category": "hogar"},
    {"id": "gameplanet", "base_url": "https://gameplanet.com", "category": "gaming"},
    {"id": "claners", "base_url": "https://www.claners.com", "category": "gaming"},
]


def probe_candidate(cand: dict[str, str]) -> dict[str, Any] | None:
    base = cand["base_url"].rstrip("/")
    sess = creq.Session(impersonate="chrome124")
    headers = {"Accept": "application/json", "Accept-Language": "es-MX,es;q=0.9"}

    # 1. Shopify /products.json
    try:
        r = sess.get(f"{base}/products.json?limit=5", headers=headers, timeout=10)
        if r.status_code == 200 and "json" in r.headers.get("content-type", "").lower():
            data = r.json()
            prods = data.get("products") if isinstance(data, dict) else None
            if isinstance(prods, list) and len(prods) > 0:
                return {**cand, "platform": "shopify", "sample_count": len(prods)}
    except Exception:
        pass

    # 2. VTEX Intelligent Search
    try:
        r = sess.get(
            f"{base}/api/io/_v/api/intelligent-search/product_search/?count=5&page=1",
            headers=headers,
            timeout=10,
        )
        if r.status_code in (200, 206) and "json" in r.headers.get("content-type", "").lower():
            data = r.json()
            prods = data.get("products") if isinstance(data, dict) else None
            if isinstance(prods, list) and len(prods) > 0:
                return {**cand, "platform": "vtex", "vtex_mode": "intelligent_search", "sample_count": len(prods)}
    except Exception:
        pass

    # 3. VTEX Legacy Catalog
    try:
        r = sess.get(
            f"{base}/api/catalog_system/pub/products/search?_from=0&_to=4",
            headers=headers,
            timeout=10,
        )
        if r.status_code in (200, 206) and "json" in r.headers.get("content-type", "").lower():
            data = r.json()
            if isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict) and "items" in data[0]:
                return {**cand, "platform": "vtex", "vtex_mode": "legacy", "sample_count": len(data)}
    except Exception:
        pass

    # 4. WooCommerce Store API
    try:
        r = sess.get(
            f"{base}/wp-json/wc/store/v1/products?per_page=5",
            headers=headers,
            timeout=10,
        )
        if r.status_code == 200 and "json" in r.headers.get("content-type", "").lower():
            data = r.json()
            if isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict) and "prices" in data[0]:
                return {**cand, "platform": "woocommerce", "sample_count": len(data)}
    except Exception:
        pass

    return None


def main() -> int:
    found: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=14) as pool:
        futs = {pool.submit(probe_candidate, c): c for c in CANDIDATES}
        for fut in as_completed(futs):
            res = fut.result()
            if res:
                found.append(res)
                print(
                    f"[OK] {res['id']:20s} | {res['platform']:11s} | {res['category']:17s} | {res['base_url']}",
                    flush=True,
                )
    print(f"\nTotal live-verified new stores: {len(found)} / {len(CANDIDATES)}")
    if "--json" in sys.argv:
        print(json.dumps(found, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
