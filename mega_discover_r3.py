#!/usr/bin/env python3
"""
ProGlitch — Mega Auto-Discoverer Round 3 (260+ direct Mexican stores for the 3 Archetypes):
  1) Old Money / Slim Men's Luxury Fashion, Watches, Eyewear & Perfumes
  2) Empty House from 4 Walls (Appliances, Furniture, Kitchen, Mattresses, Lighting, Electronics)
  3) Girlfriend Gifts (Jewelry, Handbags, Skincare, Fragrances, Women's Fashion)
0% mocks, 0% WAF bypassing. Only approves HTTP 200/206 JSON live responses.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml

from mega_discover import probe_one

ROUND3_CANDIDATES: list[tuple[str, str, str]] = [
    # === ARQUETIPO 1: OLD MONEY / HOMBRE SLIM / SASTRERÍA / CALZADO / PERFUMES / RELOJES ===
    ("scalpers_mx", "https://scalperscompany.com.mx", "ropa_lujo"),
    ("roberts_mx", "https://www.roberts.com.mx", "ropa_lujo"),
    ("aldoconti_mx", "https://aldoconti.com", "ropa_lujo"),
    ("ferrioni_mx", "https://ferrioni.com", "ropa_lujo"),
    ("highlife_mx", "https://www.highlife.com.mx", "ropa_lujo"),
    ("lmental_mx", "https://lmental.mx", "ropa_lujo"),
    ("havoc_mx", "https://havoc.mx", "ropa_lujo"),
    ("morera_grosso", "https://moreragrosso.com", "ropa_lujo"),
    ("the_pack_mx", "https://thepack.mx", "ropa_lujo"),
    ("siete_leguas", "https://sieteleguas.mx", "ropa_lujo"),
    ("botas_cuadra", "https://tiendacuadra.com", "ropa_lujo"),
    ("unmarked_mx", "https://unmarked.mx", "ropa_lujo"),
    ("miles_and_louie", "https://milesandlouie.com", "ropa_lujo"),
    ("pardo_hats", "https://pardohats.com", "ropa_lujo"),
    ("benjamin_ortega", "https://www.vittorioforti.com.mx", "ropa_lujo"),
    ("cavalier_mx", "https://cavalier.com.mx", "ropa_lujo"),
    ("dockers_tienda", "https://dockers.com.mx", "ropa_lujo"),
    ("lee_mx", "https://lee.com.mx", "ropa_lujo"),
    ("wrangler_mx", "https://wrangler.com.mx", "ropa_lujo"),
    ("pepejeans_mx", "https://pepejeans.com.mx", "ropa_lujo"),
    ("ben_sherman_mx", "https://bensherman.com.mx", "ropa_lujo"),
    ("fredperry_mx", "https://fredperry.com.mx", "ropa_lujo"),
    ("gant_mx", "https://gant.mx", "ropa_lujo"),
    ("harmont_mx", "https://harmontblaine.com.mx", "ropa_lujo"),
    ("hackett_mx", "https://hackett.com.mx", "ropa_lujo"),
    ("psycho_bunny_mx", "https://psychobunny.mx", "ropa_lujo"),
    ("vineyard_vines_mx", "https://vineyardvines.com.mx", "ropa_lujo"),
    ("colehaan_mx", "https://colehaan.com.mx", "ropa_lujo"),
    ("florsheim_mx", "https://florsheim.com.mx", "ropa_lujo"),
    ("ecco_mx", "https://ecco.com.mx", "ropa_lujo"),
    ("rockport_mx", "https://rockport.com.mx", "ropa_lujo"),
    ("steve_madden_tienda", "https://www.stevemadden.com.mx", "ropa_lujo"),
    ("veja_mx", "https://veja-store.com.mx", "ropa_lujo"),
    ("golden_goose_mx", "https://headquarter.com.mx", "ropa_lujo"),
    ("acapulco_shirts", "https://acapulcoshirts.com", "ropa_lujo"),
    ("cuidado_perro", "https://cuidadoconelperro.com.mx", "ropa_lujo"),
    ("oggi_jeans", "https://oggijeans.com", "ropa_lujo"),
    ("furor_mx", "https://furor.com.mx", "ropa_lujo"),
    ("yale_mx", "https://yale.com.mx", "ropa_lujo"),
    ("manchester_mx", "https://manchester.com.mx", "ropa_lujo"),
    ("porto_blanco", "https://portoblanco.com", "ropa_lujo"),
    ("el_ganso_mx", "https://elganso.com.mx", "ropa_lujo"),
    ("silbon_mx", "https://silbonshop.com.mx", "ropa_lujo"),
    ("tous_hombres", "https://tous.com", "joyeria"),
    ("lentes_bombay", "https://bombayeyewear.com", "lentes"),
    ("lentes_rayban_mx", "https://sunglassisland.com.mx", "lentes"),
    ("opticas_franklin", "https://opticasfranklin.com", "lentes"),
    ("masvision_mx", "https://www.masvision.mx", "lentes"),
    ("devlyn_outlet", "https://outlet.devlyn.com.mx", "lentes"),
    ("relojes_sa", "https://relojes.mx", "relojeria"),
    ("watch_club_mx", "https://watchclub.mx", "relojeria"),
    ("tiempo_exacto", "https://tiempoexacto.com.mx", "relojeria"),
    ("joyeria_torres", "https://torresjoyas.com", "relojeria"),
    ("nixon_tienda", "https://nixon.com.mx", "relojeria"),
    ("mvmt_mx", "https://mvmt.com.mx", "relojeria"),
    ("orient_mx", "https://orientwatch.com.mx", "relojeria"),
    ("tissot_tienda", "https://tissot.com.mx", "relojeria"),
    ("mido_mx", "https://midowatches.com.mx", "relojeria"),
    ("hamilton_mx", "https://hamiltonwatch.com.mx", "relojeria"),
    ("perfumes_nicho_mx", "https://nicheperfumes.mx", "skincare"),
    ("maison_peony", "https://maisonpeony.com", "skincare"),
    ("xin_u_mx", "https://xinu.mx", "skincare"),
    ("perfumeria_la_fama", "https://perfumerialafama.com", "skincare"),
    ("aromateca_mx", "https://aromateca.mx", "skincare"),
    ("perfumes_100_mx", "https://perfumes100originales.mx", "skincare"),
    ("parfums_mx", "https://parfums.com.mx", "skincare"),
    ("aora_mexico", "https://aoramexico.com", "skincare"),
    ("perfumes_importados", "https://perfumesimportados.mx", "skincare"),
    ("fragancias_mx", "https://fragancias.com.mx", "skincare"),

    # === ARQUETIPO 2: ARMAR CASA DESDE 4 PAREDES (ELECTRODOMÉSTICOS, MUEBLES, COCINA, CAMAS, ILUMINACIÓN) ===
    ("muebles_dico_mx", "https://www.dico.com.mx", "hogar"),
    ("muebles_placencia", "https://www.mueblesplacencia.com", "hogar"),
    ("muebles_famsa", "https://mueblesamerica.mx", "hogar"),
    ("kessa_muebles", "https://kessamuebles.com", "hogar"),
    ("casa_de_las_lomas", "https://www.casadelaslomas.com", "hogar"),
    ("bo_concept_mx", "https://www.boconcept.com/es-mx", "hogar"),
    ("muebleria_valdez", "https://valdezbaluarte.com", "hogar"),
    ("muebles_pergamo", "https://www.pergamo.com.mx", "hogar"),
    ("sillas_herman_miller", "https://store.hermanmiller.com.mx", "hogar"),
    ("steelcase_mx", "https://store.steelcase.com.mx", "hogar"),
    ("sillas_oficina_mx", "https://sillasdeoficina.com.mx", "hogar"),
    ("ergonomica_mx", "https://ergonomica.mx", "hogar"),
    ("tecnolite_mx", "https://tecnolite.mx", "hogar"),
    ("construlita_mx", "https://construlita.com", "hogar"),
    ("iluminacion_mx", "https://iluminacion.com.mx", "hogar"),
    ("colchones_atlas", "https://www.colchonesatlas.com", "hogar"),
    ("colchones_carreiro", "https://colchonescarreiro.com", "hogar"),
    ("colchones_restonic", "https://restonic.com.mx", "hogar"),
    ("colchones_therapedic", "https://therapedic.com.mx", "hogar"),
    ("colchones_america", "https://colchonesamerica.com.mx", "hogar"),
    ("colchones_wendy", "https://colchoneswendy.com.mx", "hogar"),
    ("colchones_dormimundo", "https://www.dormimundo.com.mx", "hogar"),
    ("colchones_berun", "https://dormilon.com.mx", "hogar"),
    ("blanco_vianney", "https://vianney.com.mx", "hogar"),
    ("colchas_concord", "https://www.colchasconcord.com.mx", "hogar"),
    ("el_elefante_hogar", "https://elelefante.com.mx", "hogar"),
    ("elefantito_hogar", "https://concord.com.mx", "hogar"),
    ("casa_ideas_mx", "https://www.casaideas.com.mx", "hogar"),
    ("zara_home_mx", "https://www.zarahome.com/mx", "hogar"),
    ("the_home_store", "https://www.thehomestore.com.mx", "hogar"),
    ("almacenes_anfora", "https://anfora.com", "hogar"),
    ("santa_anita_vajillas", "https://santaanita.com.mx", "hogar"),
    ("crisa_mx", "https://crisa.com", "hogar"),
    ("jade_cook", "https://jadecook.com.mx", "hogar"),
    ("flavorstone_mx", "https://flavorstone.com.mx", "hogar"),
    ("royal_prestige_mx", "https://cuisinart.com.mx", "electrodomesticos"),
    ("hamilton_beach_mx", "https://hamiltonbeach.com.mx", "electrodomesticos"),
    ("black_decker_mx", "https://blackanddecker.com.mx", "electrodomesticos"),
    ("proctor_silex_mx", "https://proctorsilex.com.mx", "electrodomesticos"),
    ("taurus_mx", "https://taurus.com.mx", "electrodomesticos"),
    ("rca_mx", "https://rca.com.mx", "electrodomesticos"),
    ("daewoo_mx", "https://daewoo.com.mx", "electrodomesticos"),
    ("midea_mx", "https://midea.com.mx", "electrodomesticos"),
    ("mirage_mx", "https://mirage.mx", "electrodomesticos"),
    ("gree_mx", "https://greemexico.com", "electrodomesticos"),
    ("rheem_mx", "https://rheem.com.mx", "electrodomesticos"),
    ("calorex_mx", "https://calorex.com.mx", "electrodomesticos"),
    ("rotoplas_mx", "https://tienda.rotoplas.com.mx", "hogar"),
    ("helvex_mx", "https://helvex.com.mx", "hogar"),
    ("interceramic_mx", "https://interceramic.com", "hogar"),
    ("llano_de_la_torre", "https://www.llanodelatorre.com.mx", "hogar"),
    ("boxito_mx", "https://www.boxito.com", "hogar"),
    ("azulemex_mx", "https://azulemex.com", "hogar"),
    ("weber_tienda", "https://weber.com.mx", "parrillas"),
    ("asadores_mx", "https://asadores.com.mx", "parrillas"),
    ("sociedad_mexicana_parrilleros", "https://soyparrillero.mx", "parrillas"),
    ("cafeteras_mx", "https://cafeteras.com.mx", "electrodomesticos"),
    ("bunn_mx", "https://cafeina.mx", "electrodomesticos"),
    ("brita_mx", "https://brita.com.mx", "electrodomesticos"),
    ("purificadores_mx", "https://bebbia.com", "electrodomesticos"),
    ("bissell_mx", "https://bissell.com.mx", "electrodomesticos"),
    ("hoover_mx", "https://hoover.com.mx", "electrodomesticos"),
    ("ecovacs_mx", "https://ecovacs.com.mx", "electrodomesticos"),
    ("tineco_mx", "https://tineco.com.mx", "electrodomesticos"),
    ("dreametech_mx", "https://dreametech.mx", "electrodomesticos"),
    ("philips_tienda", "https://tienda.philips.com.mx", "electrodomesticos"),
    ("panasonic_tienda", "https://tienda.panasonic.com.mx", "electrodomesticos"),
    ("lg_tienda_mx", "https://tiendalg.com.mx", "electrodomesticos"),
    ("ge_appliances_mx", "https://geappliances.com.mx", "electrodomesticos"),
    ("io_mabe_mx", "https://iomabe.com.mx", "electrodomesticos"),
    ("supersonic_mx", "https://atvio.com.mx", "pantallas"),

    # === ARQUETIPO 3: REGALOS NOVIA (JOYERÍA, BOLSAS, SKINCARE, MAQUILLAJE, MODA FEMENINA) ===
    ("pandora_tienda", "https://pandora.com.mx", "joyeria"),
    ("nice_joyeria", "https://nice.com.mx", "joyeria"),
    ("carranza_y_carranza", "https://carranzaycarranza.com", "joyeria"),
    ("joyas_de_plata_mx", "https://taxcoplata.com", "joyeria"),
    ("tane_mx", "https://www.tane.mx", "joyeria"),
    ("daniel_espinosa", "https://www.danielespinosa.com", "joyeria"),
    ("mousai_joyas", "https://mousai.mx", "joyeria"),
    ("surya_joyeria", "https://suryajoyeria.com", "joyeria"),
    ("paola_villegas", "https://veronicadiaz.mx", "joyeria"),
    ("malandra_joyas", "https://malandra.mx", "joyeria"),
    ("balam_joyeria", "https://balamjoyeria.com", "joyeria"),
    ("kendra_scott_mx", "https://kendrascott.com.mx", "joyeria"),
    ("missoma_mx", "https://amarello.mx", "joyeria"),
    ("zoe_joyeria", "https://zoejoyeria.com", "joyeria"),
    ("plateria_mx", "https://plateria.com.mx", "joyeria"),
    ("oro_florentino", "https://oroflorentino.com", "joyeria"),
    ("joyeria_londres", "https://joyerialondres.com.mx", "joyeria"),
    ("joyeria_esmeralda", "https://joyeriaesmeralda.com.mx", "joyeria"),
    ("joyeria_el_zafiro", "https://joyeriaelzafiro.com", "joyeria"),
    ("joyeria_nacional", "https://joyerianacional.com.mx", "joyeria"),
    ("bolsas_jaime_ibiza", "https://www.jaimeibiza.com.mx", "ropa_lujo"),
    ("bolsas_gorett", "https://gorett.com.mx", "ropa_lujo"),
    ("bolsas_jennyfer", "https://bolsasjennyfer.com", "ropa_lujo"),
    ("bolsas_huser", "https://huser.com.mx", "ropa_lujo"),
    ("bolsas_mulco", "https://mulco.com.mx", "relojeria"),
    ("bolsas_kurt_geiger", "https://kurtgeiger.com.mx", "ropa_lujo"),
    ("bolsas_marc_jacobs", "https://marcjacobs.com.mx", "ropa_lujo"),
    ("bolsas_longchamp", "https://longchamp.com.mx", "ropa_lujo"),
    ("bolsas_furla", "https://furla.com.mx", "ropa_lujo"),
    ("moda_julio", "https://julio.com", "ropa_lujo"),
    ("moda_ivonne", "https://ivonne.com", "ropa_lujo"),
    ("moda_ela", "https://ela.com.mx", "ropa_lujo"),
    ("moda_bebe_mx", "https://bebe.com.mx", "ropa_lujo"),
    ("moda_bcbgeneration", "https://bcbg.com.mx", "ropa_lujo"),
    ("moda_maje_mx", "https://maje.com.mx", "ropa_lujo"),
    ("moda_sandro_mx", "https://sandro-paris.com.mx", "ropa_lujo"),
    ("moda_ted_baker", "https://tedbaker.com.mx", "ropa_lujo"),
    ("moda_revolve_mx", "https://lob.com.mx", "ropa_lujo"),
    ("moda_pink_mx", "https://pink.com.mx", "ropa_lujo"),
    ("moda_aerie_mx", "https://aerie.com.mx", "ropa_lujo"),
    ("skincare_teia", "https://teiacosmeticos.com", "skincare"),
    ("skincare_pai", "https://paiskincare.com.mx", "skincare"),
    ("skincare_ere_perez", "https://ereperez.mx", "skincare"),
    ("skincare_bissu", "https://bissu.com", "skincare"),
    ("skincare_yuya", "https://bailandojuntos.com", "skincare"),
    ("skincare_republic_cosmetics", "https://republiccosmetics.com", "skincare"),
    ("skincare_prosa", "https://prosa.com.mx", "skincare"),
    ("skincare_raw_apothecary", "https://rawapothecary.mx", "skincare"),
    ("skincare_quai", "https://quai.mx", "skincare"),
    ("skincare_soko_beauty", "https://sokobeauty.mx", "skincare"),
    ("skincare_korean_mx", "https://kbeauty.com.mx", "skincare"),
    ("skincare_miin_mx", "https://miincosmetics.com.mx", "skincare"),
    ("skincare_skin_mx", "https://skin.com.mx", "skincare"),
    ("skincare_derma_shop", "https://dermashop.mx", "skincare"),
    ("skincare_derma_care", "https://dermacare.com.mx", "skincare"),
    ("skincare_farmacia_piel", "https://farmaciadelapiel.com", "skincare"),
    ("skincare_piel_sana", "https://pielsana.com.mx", "skincare"),
    ("skincare_probell", "https://probell.com.mx", "skincare"),
    ("skincare_daz", "https://daz.com.mx", "skincare"),
    ("skincare_renata", "https://renatacosmetics.com", "skincare"),
    ("skincare_pink_up", "https://pinkup.com.mx", "skincare"),
    ("skincare_beauty_creations", "https://beautycreations.com.mx", "skincare"),
    ("flores_enviaflores", "https://www.enviaflores.com", "hogar"),
    ("flores_lolaflora", "https://www.lolaflora.com.mx", "hogar"),
]


def main() -> int:
    cfg = yaml.safe_load(Path("config/stores.yaml").read_text(encoding="utf-8"))
    existing_ids = {s["id"] for s in cfg["stores"]}
    existing_hosts = {s["base_url"].rstrip("/").lower().replace("www.", "") for s in cfg["stores"]}

    to_probe = [
        c for c in ROUND3_CANDIDATES
        if c[0] not in existing_ids
        and c[1].rstrip("/").lower().replace("www.", "") not in existing_hosts
    ]
    print(f"Round 3 (3 Archetypes): Probing {len(to_probe)} Mexican domains live...", flush=True)

    found: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=24) as pool:
        futs = {pool.submit(probe_one, c): c for c in to_probe}
        for fut in as_completed(futs):
            res = fut.result()
            if res:
                found.append(res)
                print(
                    f"[OK] {res['id']:24s} | {res['platform']:11s} | {res['category']:17s} | {res['base_url']}",
                    flush=True,
                )

    Path("/tmp/mega_r3.json").write_text(json.dumps(found, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nROUND 3 NEW VERIFIED DIRECT STORES: {len(found)} / {len(to_probe)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
