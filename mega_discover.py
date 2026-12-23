#!/usr/bin/env python3
"""
ProGlitch — Mega Auto-Discoverer de 220+ marcas y tiendas directas en México.
Prueba en vivo contra Shopify, VTEX (Intelligent Search + Legacy) y WooCommerce Store API.
0% mocks, 0% bypass de WAF: solo aprueba tiendas que respondan HTTP 200/206 con JSON real.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml
from curl_cffi import requests as creq

MEGA_CANDIDATES: list[tuple[str, str, str]] = [
    # (id, base_url, category)
    # --- SKINCARE / PERFUMERÍA / BELLEZA ---
    ("bellisima_mx", "https://bellisima.mx", "skincare"),
    ("vorana_mx", "https://vorana.mx", "skincare"),
    ("momiji_mx", "https://momijibeauty.com", "skincare"),
    ("nuestro_secreto", "https://nuestrosecreto.com.mx", "skincare"),
    ("haut_boutique", "https://hautboutique.com", "skincare"),
    ("dermaexpress", "https://dermaexpress.com.mx", "skincare"),
    ("farmapiel", "https://farmapiel.com", "skincare"),
    ("blushbar_mx", "https://www.blush-bar.com.mx", "skincare"),
    ("thebodyshop_mx", "https://www.thebodyshop.mx", "skincare"),
    ("loccitane_mx", "https://mx.loccitane.com", "skincare"),
    ("lush_mx", "https://www.lush.mx", "skincare"),
    ("bathbody_mx", "https://www.bathandbodyworks.mx", "skincare"),
    ("perfumeseuropeos", "https://perfumeseuropeos.com.mx", "skincare"),
    ("amora_beauty", "https://amorabeauty.com.mx", "skincare"),
    ("ultramakeup", "https://ultramakeup.mx", "skincare"),
    ("koko_beauty", "https://kokobeauty.mx", "skincare"),
    ("farmacias_sanpablo", "https://www.farmaciasanpablo.com.mx", "skincare"),
    ("farmacias_guadalajara", "https://www.farmaciasguadalajara.com", "skincare"),
    ("farmacias_benavides", "https://www.benavides.com.mx", "skincare"),
    ("farmacias_ahorro", "https://www.fahorro.com", "skincare"),
    ("isdin_mx", "https://www.isdin.com/es-MX", "skincare"),
    ("kiehls_mx", "https://www.kiehls.com.mx", "skincare"),
    ("clinique_mx", "https://www.clinique.com.mx", "skincare"),
    ("mac_mx", "https://www.maccosmetics.com.mx", "skincare"),
    ("lancome_mx", "https://www.lancome.com.mx", "skincare"),
    ("yvesrocher_mx", "https://www.yvesrocher.com.mx", "skincare"),
    ("natura_mx", "https://www.natura.com.mx", "skincare"),
    ("perfumesclub_mx", "https://www.perfumesclub.mx", "skincare"),
    ("aroma_perfumes", "https://aromaperfumes.mx", "skincare"),
    ("perfumeriamx", "https://perfumeriamexico.com", "skincare"),

    # --- ROPA DE LUJO / MODA / SNEAKERS / DEPORTES ---
    ("nike_mx", "https://www.nike.com/mx", "ropa_lujo"),
    ("adidas_mx", "https://www.adidas.mx", "ropa_lujo"),
    ("puma_mx", "https://mx.puma.com", "ropa_lujo"),
    ("underarmour_mx", "https://www.underarmour.com.mx", "ropa_lujo"),
    ("newbalance_mx", "https://www.newbalancemexico.com", "ropa_lujo"),
    ("vans_mx", "https://www.vans.mx", "ropa_lujo"),
    ("converse_mx", "https://converse.com.mx", "ropa_lujo"),
    ("reebok_mx", "https://www.reebok.mx", "ropa_lujo"),
    ("asics_mx", "https://www.asics.com.mx", "ropa_lujo"),
    ("skechers_mx", "https://www.skechers.com.mx", "ropa_lujo"),
    ("salomon_mx", "https://www.salomon.com.mx", "ropa_lujo"),
    ("northface_mx", "https://www.thenorthface.com.mx", "ropa_lujo"),
    ("columbia_mx", "https://www.columbia.com.mx", "ropa_lujo"),
    ("lululemon_mx", "https://www.lululemon.com.mx", "ropa_lujo"),
    ("lacoste_mx", "https://www.lacoste.com/mx", "ropa_lujo"),
    ("calvinklein_mx", "https://mx.calvinklein.com", "ropa_lujo"),
    ("tommy_mx", "https://mx.tommy.com", "ropa_lujo"),
    ("levis_mx", "https://www.levi.com.mx", "ropa_lujo"),
    ("guess_mx", "https://www.guess.mx", "ropa_lujo"),
    ("coach_mx", "https://mx.coach.com", "ropa_lujo"),
    ("michaelkors_mx", "https://www.michaelkors.com.mx", "ropa_lujo"),
    ("stevemadden_mx", "https://stevemadden.com.mx", "ropa_lujo"),
    ("aldo_mx", "https://www.aldoshoes.com.mx", "ropa_lujo"),
    ("flexi_mx", "https://www.flexi.com.mx", "ropa_lujo"),
    ("panam_mx", "https://panam.com.mx", "ropa_lujo"),
    ("charly_mx", "https://www.charly.com", "ropa_lujo"),
    ("pirma_mx", "https://pirma.com.mx", "ropa_lujo"),
    ("scappino_mx", "https://www.scappino.com", "ropa_lujo"),
    ("mensfashion_mx", "https://www.mensfashion.com.mx", "ropa_lujo"),
    ("julio_mx", "https://www.julio.com", "ropa_lujo"),
    ("ivonne_mx", "https://www.ivonne.com", "ropa_lujo"),
    ("studiof_mx", "https://www.studiofmexico.com", "ropa_lujo"),
    ("cuidadoconelperro", "https://www.cuidadoconelperro.com.mx", "ropa_lujo"),
    ("shasa_mx", "https://www.shasa.com", "ropa_lujo"),
    ("lob_mx", "https://www.lob.com.mx", "ropa_lujo"),
    ("cya_mx", "https://www.cyamoda.com", "ropa_lujo"),
    ("jetstore_mx", "https://jetstore.com.mx", "ropa_lujo"),
    ("headquarter_mx", "https://headquarterstore.com", "ropa_lujo"),
    ("commonpeople_mx", "https://commonpeople.com.mx", "ropa_lujo"),
    ("stush_mx", "https://stush.mx", "ropa_lujo"),
    ("soul_mx", "https://soul.com.mx", "ropa_lujo"),
    ("99problems_mx", "https://99problems.com.mx", "ropa_lujo"),
    ("aliveshoes_mx", "https://aliveshoes.mx", "ropa_lujo"),
    ("lust_mx", "https://lustmexico.com", "ropa_lujo"),
    ("taf_mx", "https://www.taf.com.mx", "ropa_lujo"),
    ("innvictus_mx", "https://www.innvictus.com", "ropa_lujo"),
    ("innovasport_mx", "https://www.innovasport.com", "ropa_lujo"),
    ("dportenis_mx", "https://www.dportenis.mx", "ropa_lujo"),
    ("dpstreet_mx", "https://www.dpstreet.mx", "ropa_lujo"),
    ("timberland_mx", "https://www.timberland.com.mx", "ropa_lujo"),
    ("catfootwear_mx", "https://www.catfootwear.com.mx", "ropa_lujo"),
    ("drmartens_mx", "https://www.drmartens.com.mx", "ropa_lujo"),
    ("birkenstock_mx", "https://www.birkenstock.com.mx", "ropa_lujo"),
    ("crocs_mx", "https://www.crocs.com.mx", "ropa_lujo"),
    ("dockers_mx", "https://www.dockers.com.mx", "ropa_lujo"),
    ("americaneagle_mx", "https://www.ae.com/mx/es", "ropa_lujo"),
    ("gap_mx", "https://www.gapmexico.com", "ropa_lujo"),
    ("oldnavy_mx", "https://www.oldnavy.mx", "ropa_lujo"),
    ("bananarepublic_mx", "https://www.bananarepublic.mx", "ropa_lujo"),
    ("brooksbrothers_mx", "https://www.brooksbrothers.mx", "ropa_lujo"),
    ("diesel_mx", "https://mx.diesel.com", "ropa_lujo"),
    ("boss_mx", "https://www.hugoboss.com/mx", "ropa_lujo"),
    ("tous_mx", "https://www.tous.com/mx-es", "joyeria"),
    ("pandora_mx", "https://www.pandoraoficial.com.mx", "joyeria"),
    ("cristaljoyas_mx", "https://www.cristaljoyas.com", "joyeria"),
    ("bizzarro_mx", "https://www.joyeriasbizzarro.com", "joyeria"),
    ("berger_mx", "https://berger.com.mx", "relojeria"),
    ("emwa_mx", "https://emwa.com.mx", "relojeria"),
    ("elcronometro_mx", "https://elcronometro.mx", "relojeria"),
    ("casio_mx", "https://www.casiotienda.mx", "relojeria"),
    ("gshock_mx", "https://www.gshock.mx", "relojeria"),
    ("citizen_mx", "https://www.citizenwatch.com.mx", "relojeria"),
    ("bulova_mx", "https://www.bulova.com.mx", "relojeria"),
    ("seiko_mx", "https://seiko.com.mx", "relojeria"),
    ("invicta_mx", "https://invicta.com.mx", "relojeria"),
    ("timex_mx", "https://timex.com.mx", "relojeria"),
    ("nixon_mx", "https://mx.nixon.com", "relojeria"),
    ("garmin_mx", "https://www.garmin.com.mx", "relojeria"),
    ("suunto_mx", "https://suunto.com.mx", "relojeria"),
    ("benandfrank_mx", "https://www.benandfrank.com", "lentes"),
    ("opticaslux_mx", "https://www.lux.mx", "lentes"),
    ("solaris_mx", "https://www.solarismexico.com", "lentes"),
    ("hawkers_mx", "https://www.hawkersco.com/mx", "lentes"),
    ("lentesplus_mx", "https://www.lentesplus.com/mx", "lentes"),

    # --- TECNOLOGÍA / CELULARES / AUDIO / PROYECTORES / GAMING ---
    ("anker_mx", "https://anker.com.mx", "electronica"),
    ("belkin_mx", "https://belkin.com.mx", "electronica"),
    ("soundcore_mx", "https://soundcore.com.mx", "audifonos"),
    ("jbl_mx", "https://www.jbl.com.mx", "audifonos"),
    ("harman_mx", "https://www.harmankardon.com.mx", "audifonos"),
    ("bose_mx", "https://www.bose.mx", "audifonos"),
    ("sonos_mx", "https://sonos.mx", "audifonos"),
    ("marshall_mx", "https://marshall.com.mx", "audifonos"),
    ("sennheiser_mx", "https://sennheiser-hearing.com.mx", "audifonos"),
    ("skullcandy_mx", "https://www.skullcandy.mx", "audifonos"),
    ("shure_mx", "https://shure.com.mx", "audifonos"),
    ("audiotechnica_mx", "https://audio-technica.com.mx", "audifonos"),
    ("jabra_mx", "https://jabra.com.mx", "audifonos"),
    ("audiofilia_mx", "https://audiofilia.com", "audifonos"),
    ("gonher_mx", "https://www.gonher.com", "audio"),
    ("veerkamp_mx", "https://veerkamp.com", "audio"),
    ("guitargear_mx", "https://www.guitargear.com.mx", "audio"),
    ("falymusic_mx", "https://www.falymusic.com", "audio"),
    ("hermesmusic_mx", "https://www.hermesmusicclub.mx", "audio"),
    ("epson_mx", "https://epson.com.mx", "proyectores"),
    ("xgimi_mx", "https://xgimi.mx", "proyectores"),
    ("proyectores_mx", "https://proyectores.com.mx", "proyectores"),
    ("canon_mx", "https://www.tiendacanon.com.mx", "camaras"),
    ("nikon_mx", "https://www.nikon.com.mx", "camaras"),
    ("fujifilm_mx", "https://fujifilm.com.mx", "camaras"),
    ("fotomecanica_mx", "https://www.fotomecanica.mx", "camaras"),
    ("profoto_mx", "https://profotomexico.com", "camaras"),
    ("dji_mx", "https://dji.mx", "drones"),
    ("insta360_mx", "https://insta360.mx", "camaras"),
    ("helimex_mx", "https://helimex.mx", "drones"),
    ("xiaomi_store_mx", "https://mistore.mx", "celulares"),
    ("motorola_mx", "https://www.motorola.com.mx", "celulares"),
    ("oppo_mx", "https://oppostore.mx", "celulares"),
    ("realme_mx", "https://realmemexico.com", "celulares"),
    ("oneplus_mx", "https://oneplus.com.mx", "celulares"),
    ("nothing_mx", "https://mx.nothing.tech", "celulares"),
    ("macstore_mx", "https://www.macstoreonline.com.mx", "apple"),
    ("mixup_mx", "https://www.mixup.com.mx", "electronica"),
    ("steren_mx", "https://www.steren.com.mx", "electronica"),
    ("radioshack_mx", "https://www.radioshack.com.mx", "electronica"),
    ("cyberpuerta_mx", "https://www.cyberpuerta.mx", "computo"),
    ("ddtech_mx", "https://ddtech.mx", "computo"),
    ("digitalife_mx", "https://www.digitalife.com.mx", "computo"),
    ("pcel_mx", "https://pcel.com", "computo"),
    ("mipc_mx", "https://mipc.com.mx", "computo"),
    ("intercompras_mx", "https://intercompras.com", "computo"),
    ("highpro_mx", "https://www.highpro.com.mx", "computo"),
    ("zegucom_mx", "https://www.zegucom.com.mx", "computo"),
    ("supermex_mx", "https://www.supermexdigital.mx", "computo"),
    ("pcgamers_mx", "https://www.pcgamers.com.mx", "gaming"),
    ("gameplanet_mx", "https://gameplanet.com", "gaming"),
    ("claners_mx", "https://www.claners.com", "gaming"),
    ("logitech_mx", "https://www.logitechstore.com.mx", "gaming"),
    ("razer_mx", "https://razer.com.mx", "gaming"),
    ("hyperx_mx", "https://hyperx.com.mx", "gaming"),
    ("asus_mx", "https://eshop.asus.com/mx", "computo"),
    ("acer_mx", "https://store.acer.com/es-mx", "computo"),
    ("lenovo_mx", "https://www.lenovo.com/mx/es", "computo"),
    ("officedepot_mx", "https://www.officedepot.com.mx", "tecnologia"),
    ("lumen_mx", "https://www.lumen.com.mx", "tecnologia"),

    # --- ELECTRODOMÉSTICOS / LÍNEA BLANCA / COCINA / HOGAR ---
    ("mabe_mx", "https://tiendamabe.com.mx", "electrodomesticos"),
    ("kitchenaid_mx", "https://www.kitchenaid.mx", "electrodomesticos"),
    ("smeg_mx", "https://www.smeg.mx", "electrodomesticos"),
    ("ninja_mx", "https://www.ninjakitchen.com.mx", "electrodomesticos"),
    ("shark_mx", "https://www.sharkclean.com.mx", "electrodomesticos"),
    ("dyson_mx", "https://www.dyson.com.mx", "electrodomesticos"),
    ("breville_mx", "https://www.breville.com/mx/es", "electrodomesticos"),
    ("delonghi_mx", "https://www.delonghi.com/es-mx", "electrodomesticos"),
    ("irobot_mx", "https://irobot.mx", "electrodomesticos"),
    ("roborock_mx", "https://roborock.mx", "electrodomesticos"),
    ("hisense_tienda", "https://tienda.hisense.com.mx", "electrodomesticos"),
    ("teka_mx", "https://www.teka.com/es-mx", "electrodomesticos"),
    ("kitchencenter_mx", "https://www.kitchencenter.com.mx", "electrodomesticos"),
    ("dolcegusto_mx", "https://www.dolce-gusto.com.mx", "electrodomesticos"),
    ("nespresso_mx", "https://www.nespresso.com/mx/es", "electrodomesticos"),
    ("weber_mx", "https://www.weber.com/MX/es", "parrillas"),
    ("yeti_mx", "https://www.yeti.com.mx", "hogar"),
    ("stanley_mx", "https://www.stanley1913.mx", "hogar"),
    ("hydroflask_mx", "https://hydroflask.com.mx", "hogar"),
    ("tramontina_mx", "https://www.tramontinastore.com.mx", "hogar"),
    ("vasconia_mx", "https://www.vasconia.com", "hogar"),
    ("ekco_mx", "https://www.ekco.com.mx", "hogar"),
    ("cinsa_mx", "https://www.cinsa.com.mx", "hogar"),
    ("lecreuset_mx", "https://www.lecreuset.com.mx", "hogar"),
    ("luuna_mx", "https://luuna.mx", "hogar"),
    ("nooz_mx", "https://nooz.mx", "hogar"),
    ("emma_mx", "https://www.emma-colchon.com.mx", "hogar"),
    ("nezt_mx", "https://nezt.mx", "hogar"),
    ("springair_mx", "https://www.springair.com.mx", "hogar"),
    ("sealy_mx", "https://sealy.com.mx", "hogar"),
    ("vianney_mx", "https://www.vianney.com.mx", "hogar"),
    ("esquimal_mx", "https://esquimal.mx", "hogar"),
    ("dico_mx", "https://dico.com.mx", "hogar"),
    ("tamarindo_mx", "https://tamarindo.com.mx", "hogar"),
    ("tugow_mx", "https://www.tugow.com", "hogar"),
    ("mobica_mx", "https://mobica.com.mx", "hogar"),
    ("alameda_mx", "https://alameda.mx", "hogar"),
    ("kessa_mx", "https://www.kessamuebles.com", "hogar"),
    ("crateandbarrel_mx", "https://www.crateandbarrel.com.mx", "hogar"),
    ("westelm_mx", "https://www.westelm.com.mx", "hogar"),
    ("potterybarn_mx", "https://www.potterybarn.com.mx", "hogar"),
    ("williamssonoma_mx", "https://www.williams-sonoma.com.mx", "hogar"),
    ("waldos_mx", "https://www.waldos.com", "hogar"),
    ("famsa_mx", "https://www.famsa.com", "electrodomesticos"),
    ("elsotano_mx", "https://www.elsotano.com", "hogar"),
    ("gandhi_mx", "https://www.gandhi.com.mx", "hogar"),
    ("porrua_mx", "https://porrua.mx", "hogar"),

    # --- MOTOS / BICIS ELÉCTRICAS / HERRAMIENTAS / AUTO ---
    ("italika_mx", "https://www.italika.mx", "motocicletas"),
    ("vento_mx", "https://www.vento.com", "motocicletas"),
    ("veloci_mx", "https://veloci.com.mx", "motocicletas"),
    ("dinamo_mx", "https://dinamotos.mx", "motocicletas"),
    ("cfmoto_mx", "https://cfmotomx.com", "motocicletas"),
    ("motozone_mx", "https://motozone.com.mx", "motocicletas"),
    ("evobike_mx", "https://evobike.com.mx", "bicis_electricas"),
    ("kiwo_mx", "https://kiwo.mx", "bicis_electricas"),
    ("biciurbana_mx", "https://biciurbana.com.mx", "bicis_electricas"),
    ("ebikemexico", "https://ebikemexico.com", "bicis_electricas"),
    ("segway_mx", "https://segwaymexico.com", "bicis_electricas"),
    ("benotto_mx", "https://www.benotto.com", "bicicletas"),
    ("mercurio_mx", "https://www.bicicletasmercurio.com.mx", "bicicletas"),
    ("belfort_mx", "https://belfortbikes.com", "bicicletas"),
    ("specialized_mx", "https://www.specialized.com/mx/es", "bicicletas"),
    ("trek_mx", "https://www.trekbikes.com/mx/es_MX", "bicicletas"),
    ("giant_mx", "https://www.giant-bicycles.com/mx", "bicicletas"),
    ("decathlon_mx", "https://www.decathlon.com.mx", "deportes"),
    ("truper_mx", "https://www.truper.com", "herramientas"),
    ("ferrepat_mx", "https://www.ferrepat.com", "herramientas"),
    ("fixferreterias", "https://www.fixferreterias.com", "herramientas"),
    ("ferrekasa_mx", "https://www.ferrekasa.com.mx", "herramientas"),
    ("karcher_mx", "https://www.tiendakarcher.mx", "herramientas"),
    ("makita_mx", "https://makitastore.mx", "herramientas"),
    ("milwaukee_mx", "https://milwaukeetool.com.mx", "herramientas"),
    ("bosch_herramientas", "https://www.bosch-herramientas.com.mx", "herramientas"),
    ("herramientasmx", "https://herramientas.com.mx", "herramientas"),
    ("sodimac_mx", "https://www.sodimac.com.mx", "herramientas"),
    ("autozone_mx", "https://www.autozone.com.mx", "herramientas"),
]


def probe_one(item: tuple[str, str, str]) -> dict[str, Any] | None:
    sid, base_url, cat = item
    base = base_url.rstrip("/")
    sess = creq.Session(impersonate="chrome124")
    headers = {"Accept": "application/json", "Accept-Language": "es-MX,es;q=0.9"}

    # 1. Shopify
    try:
        r = sess.get(f"{base}/products.json?limit=5", headers=headers, timeout=7)
        if r.status_code == 200 and "json" in r.headers.get("content-type", "").lower():
            d = r.json()
            prods = d.get("products") if isinstance(d, dict) else None
            if isinstance(prods, list) and len(prods) > 0:
                return {"id": sid, "base_url": base, "category": cat, "platform": "shopify"}
    except Exception:
        pass

    # 2. VTEX Intelligent Search
    try:
        r = sess.get(
            f"{base}/api/io/_v/api/intelligent-search/product_search/?count=5&page=1",
            headers=headers,
            timeout=7,
        )
        if r.status_code in (200, 206) and "json" in r.headers.get("content-type", "").lower():
            d = r.json()
            prods = d.get("products") if isinstance(d, dict) else None
            if isinstance(prods, list) and len(prods) > 0:
                return {"id": sid, "base_url": base, "category": cat, "platform": "vtex", "vtex_mode": "intelligent_search"}
    except Exception:
        pass

    # 3. VTEX Legacy Catalog
    try:
        r = sess.get(
            f"{base}/api/catalog_system/pub/products/search?_from=0&_to=4",
            headers=headers,
            timeout=7,
        )
        if r.status_code in (200, 206) and "json" in r.headers.get("content-type", "").lower():
            d = r.json()
            if isinstance(d, list) and len(d) > 0 and isinstance(d[0], dict) and "items" in d[0]:
                return {"id": sid, "base_url": base, "category": cat, "platform": "vtex", "vtex_mode": "legacy"}
    except Exception:
        pass

    # 4. WooCommerce Store API
    try:
        r = sess.get(
            f"{base}/wp-json/wc/store/v1/products?per_page=5",
            headers=headers,
            timeout=7,
        )
        if r.status_code == 200 and "json" in r.headers.get("content-type", "").lower():
            d = r.json()
            if isinstance(d, list) and len(d) > 0 and isinstance(d[0], dict) and "prices" in d[0]:
                return {"id": sid, "base_url": base, "category": cat, "platform": "woocommerce"}
    except Exception:
        pass

    return None


def main() -> int:
    cfg = yaml.safe_load(Path("config/stores.yaml").read_text(encoding="utf-8"))
    existing_ids = {s["id"] for s in cfg["stores"]}
    existing_hosts = {s["base_url"].rstrip("/").lower().replace("www.", "") for s in cfg["stores"]}

    to_probe = [
        c for c in MEGA_CANDIDATES
        if c[0] not in existing_ids
        and c[1].rstrip("/").lower().replace("www.", "") not in existing_hosts
    ]
    print(f"Probing {len(to_probe)} unique Mexican brand & retail domains live...", flush=True)

    found: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=24) as pool:
        futs = {pool.submit(probe_one, c): c for c in to_probe}
        for fut in as_completed(futs):
            res = fut.result()
            if res:
                found.append(res)
                print(
                    f"[OK] {res['id']:22s} | {res['platform']:11s} | {res['category']:17s} | {res['base_url']}",
                    flush=True,
                )

    Path("/tmp/mega_discovered.json").write_text(json.dumps(found, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nTOTAL NEW VERIFIED DIRECT STORES: {len(found)} / {len(to_probe)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
