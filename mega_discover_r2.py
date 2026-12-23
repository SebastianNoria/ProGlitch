#!/usr/bin/env python3
"""
ProGlitch — Mega Auto-Discoverer Round 2 (180+ brand-new direct Mexican stores).
Tests Shopify, VTEX (Intelligent Search + Legacy), and WooCommerce Store API live.
0% mocks, 0% WAF bypassing.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml

from mega_discover import probe_one

ROUND2_CANDIDATES: list[tuple[str, str, str]] = [
    # --- MODA / LUJO / CALZADO / ACCESORIOS MX ---
    ("karllagerfeld_mx", "https://www.karllagerfeld.mx", "ropa_lujo"),
    ("lacoste_tienda", "https://www.lacoste.com.mx", "ropa_lujo"),
    ("rapsodia_mx", "https://www.rapsodia.com.mx", "ropa_lujo"),
    ("bimba_mx", "https://www.bimbaylola.com/mx_es", "ropa_lujo"),
    ("purificacion_mx", "https://purificaciongarcia.com/mx", "ropa_lujo"),
    ("adolfo_dominguez_mx", "https://www.adolfodominguez.com/es-mx", "ropa_lujo"),
    ("mango_mx", "https://shop.mango.com/mx", "ropa_lujo"),
    ("benetton_mx", "https://mx.benetton.com", "ropa_lujo"),
    ("kipling_mx", "https://www.kiplingmexico.com", "ropa_lujo"),
    ("samsonite_mx", "https://www.samsonite.com.mx", "ropa_lujo"),
    ("tumi_mx", "https://mx.tumi.com", "ropa_lujo"),
    ("herschel_mx", "https://herschel.com.mx", "ropa_lujo"),
    ("fjallraven_mx", "https://fjallraven.mx", "ropa_lujo"),
    ("jansport_mx", "https://jansport.com.mx", "ropa_lujo"),
    ("eastpak_mx", "https://eastpak.com.mx", "ropa_lujo"),
    ("newera_mx", "https://www.newera.mx", "ropa_lujo"),
    ("goorin_mx", "https://goorinbros.mx", "ropa_lujo"),
    ("champion_mx", "https://www.championmexico.com.mx", "ropa_lujo"),
    ("fila_mx", "https://www.fila.com.mx", "ropa_lujo"),
    ("kappa_mx", "https://kappa.com.mx", "ropa_lujo"),
    ("umbro_mx", "https://umbro.com.mx", "ropa_lujo"),
    ("mizuno_mx", "https://mizuno.com.mx", "ropa_lujo"),
    ("hoka_mx", "https://hoka.com.mx", "ropa_lujo"),
    ("onrunning_mx", "https://on-running.com.mx", "ropa_lujo"),
    ("brooksrunning_mx", "https://brooksrunning.com.mx", "ropa_lujo"),
    ("saucony_mx", "https://www.saucony.com.mx", "ropa_lujo"),
    ("merrell_mx", "https://www.merrell.com.mx", "ropa_lujo"),
    ("keds_mx", "https://www.keds.com.mx", "ropa_lujo"),
    ("sperry_mx", "https://www.sperry.com.mx", "ropa_lujo"),
    ("hushpuppies_mx", "https://www.hushpuppies.com.mx", "ropa_lujo"),
    ("clarks_mx", "https://www.clarks.mx", "ropa_lujo"),
    ("geox_mx", "https://geox.com.mx", "ropa_lujo"),
    ("camper_mx", "https://www.camper.com/es_MX", "ropa_lujo"),
    ("quiksilver_mx", "https://www.quiksilver.com.mx", "ropa_lujo"),
    ("roxy_mx", "https://www.roxy.com.mx", "ropa_lujo"),
    ("billabong_mx", "https://www.billabong.com.mx", "ropa_lujo"),
    ("dcshoes_mx", "https://www.dcshoes.com.mx", "ropa_lujo"),
    ("rvca_mx", "https://www.rvca.com.mx", "ropa_lujo"),
    ("volcom_mx", "https://volcom.com.mx", "ropa_lujo"),
    ("hurley_mx", "https://hurley.com.mx", "ropa_lujo"),
    ("element_mx", "https://elementbrand.com.mx", "ropa_lujo"),
    ("aeropostale_mx", "https://www.aeropostale.com.mx", "ropa_lujo"),
    ("hollister_mx", "https://www.hollisterco.com", "ropa_lujo"),
    ("forever21_mx", "https://www.forever21.com.mx", "ropa_lujo"),
    ("express_mx", "https://www.expressmexico.com", "ropa_lujo"),
    ("nautica_mx", "https://www.nautica.com.mx", "ropa_lujo"),
    ("perryellis_mx", "https://www.perryellis.com.mx", "ropa_lujo"),
    ("originalpenguin_mx", "https://www.originalpenguin.com.mx", "ropa_lujo"),
    ("calzado_andrea", "https://mx.andrea.com", "ropa_lujo"),
    ("price_shoes", "https://www.priceshoes.com", "ropa_lujo"),
    ("capa_de_ozono", "https://www.capadeozono.com.mx", "ropa_lujo"),
    ("brantano_mx", "https://brantano.com.mx", "ropa_lujo"),
    ("micheldomit_mx", "https://micheldomit.com", "ropa_lujo"),
    ("cuadra_mx", "https://cuadra.com.mx", "ropa_lujo"),
    ("franco_cuadra", "https://tiendacuadra.com.mx", "ropa_lujo"),
    ("el_palacio_calzado", "https://www.zapatosflexi.com.mx", "ropa_lujo"),
    ("victoriassecret_mx", "https://www.victoriassecret.mx", "ropa_lujo"),
    ("oysho_mx", "https://www.oysho.com/mx", "ropa_lujo"),
    ("intimissimi_mx", "https://www.intimissimi.com/mx", "ropa_lujo"),
    ("calzedonia_mx", "https://www.calzedonia.com/mx", "ropa_lujo"),
    ("etam_mx", "https://www.etam.com.mx", "ropa_lujo"),
    ("women_secret_mx", "https://womensecret.com/mx/es", "ropa_lujo"),
    ("springfield_mx", "https://myspringfield.com/mx/es", "ropa_lujo"),
    ("cortefiel_mx", "https://cortefiel.com/mx/es", "ropa_lujo"),
    ("pedrodelhierro_mx", "https://pedrodelhierro.com/mx/es", "ropa_lujo"),
    ("cloe_mx", "https://www.cloe.com.mx", "ropa_lujo"),
    ("jaime_ibiza", "https://jaimeibiza.com.mx", "ropa_lujo"),
    ("westies_mx", "https://www.westies.com.mx", "ropa_lujo"),
    ("ninewest_mx", "https://www.ninewestmexico.com", "ropa_lujo"),

    # --- SKINCARE / BELLEZA / PERFUMERÍA / SALUD MX ---
    ("sephora_tienda", "https://sephora.mx", "skincare"),
    ("kylie_mx", "https://kyliecosmetics.com.mx", "skincare"),
    ("rarebeauty_mx", "https://rarebeauty.com.mx", "skincare"),
    ("benefit_mx", "https://www.benefitcosmetics.com/es-mx", "skincare"),
    ("bobbibrown_mx", "https://www.bobbibrown.com.mx", "skincare"),
    ("esteelauder_mx", "https://www.esteelauder.com.mx", "skincare"),
    ("origins_mx", "https://www.origins.com.mx", "skincare"),
    ("aveda_mx", "https://www.aveda.com.mx", "skincare"),
    ("jomalone_mx", "https://www.jomalone.com.mx", "skincare"),
    ("lamer_mx", "https://www.cremedelamer.com.mx", "skincare"),
    ("clarins_mx", "https://www.clarins.mx", "skincare"),
    ("sisley_mx", "https://www.sisley-paris.com/es-MX", "skincare"),
    ("caudalie_mx", "https://mx.caudalie.com", "skincare"),
    ("sesderma_mx", "https://www.sesderma.com.mx", "skincare"),
    ("cantabria_mx", "https://www.cantabrialabs.com.mx", "skincare"),
    ("skinceuticals_mx", "https://www.skinceuticals.com.mx", "skincare"),
    ("vichy_mx", "https://www.vichy.com.mx", "skincare"),
    ("laroche_mx", "https://www.laroche-posay.com.mx", "skincare"),
    ("cerave_mx", "https://www.cerave.com.mx", "skincare"),
    ("eucerin_mx", "https://www.eucerin.com.mx", "skincare"),
    ("bioderma_mx", "https://www.bioderma.mx", "skincare"),
    ("nuxe_mx", "https://mx.nuxe.com", "skincare"),
    ("dyson_beauty_mx", "https://www.revlon.com.mx", "skincare"),
    ("gnc_mx", "https://gnc.com.mx", "skincare"),
    ("farmalisto_mx", "https://www.farmalisto.com.mx", "skincare"),
    ("prixz_mx", "https://prixz.com", "skincare"),
    ("supernaturista", "https://supernaturista.com", "skincare"),
    ("herbalife_mx", "https://www.biutest.com", "skincare"),
    ("dior_mx", "https://shop-beauty.dior.com.mx", "skincare"),
    ("gucci_beauty", "https://www.fragrance.com.mx", "skincare"),
    ("perfumesoriginales", "https://perfumesoriginales.com.mx", "skincare"),
    ("bellaroma_mx", "https://bellaroma.mx", "skincare"),
    ("amora_perfumes", "https://amora.com.mx", "skincare"),
    ("perfumex_mx", "https://perfumex.com.mx", "skincare"),
    ("thefragrance_mx", "https://thefragrance.mx", "skincare"),

    # --- TECNOLOGÍA / AUDIO / GAMING / FOTO / REDES ---
    ("kingston_mx", "https://www.kingston.com/es", "computo"),
    ("corsair_mx", "https://www.corsair.com/lm/es", "gaming"),
    ("redragon_mx", "https://redragon.es", "gaming"),
    ("vorago_mx", "https://www.vorago.mx", "computo"),
    ("acteck_mx", "https://acteck.com", "computo"),
    ("ghia_mx", "https://www.ghia.com.mx", "computo"),
    ("lanix_mx", "https://lanix.com", "celulares"),
    ("stf_mx", "https://stf.tech", "audifonos"),
    ("billboard_mx", "https://billboard.com.mx", "audifonos"),
    ("misik_mx", "https://misik.com.mx", "audifonos"),
    ("selectsound_mx", "https://selectsound.com.mx", "audifonos"),
    ("kaiser_mx", "https://kaiser.shop", "audio"),
    ("mitzu_mx", "https://www.mitzu.com", "audio"),
    ("master_mx", "https://www.master.com.mx", "electronica"),
    ("lloyd_smart", "https://lloydssmart.com", "electronica"),
    ("steren_tienda", "https://tienda.steren.com.mx", "electronica"),
    ("radioshack_tienda", "https://tienda.radioshack.com.mx", "electronica"),
    ("mac_center_mx", "https://maccenter.com.mx", "apple"),
    ("shop_tcl_mx", "https://tienda.tcl.com.mx", "pantallas"),
    ("polaroid_mx", "https://polaroid.com.mx", "camaras"),
    ("kodak_mx", "https://kodak.com.mx", "camaras"),
    ("garmin_tienda", "https://tiendagarmin.com.mx", "relojeria"),
    ("fitbit_mx", "https://polar.com.mx", "relojeria"),
    ("casio_gshock", "https://gshock.com.mx", "relojeria"),
    ("swarovski_tienda", "https://swarovski.com.mx", "joyeria"),
    ("tous_tienda", "https://tous.com.mx", "joyeria"),
    ("uno_de_50_mx", "https://www.unode50.com/mx", "joyeria"),
    ("aristocrazy_mx", "https://www.aristocrazy.com/mx", "joyeria"),
    ("pdpaola_mx", "https://www.pdpaola.com/es-mx", "joyeria"),
    ("mejuri_mx", "https://mejuri.com/mx/es", "joyeria"),
    ("danielwellington_mx", "https://www.danielwellington.com/mx", "relojeria"),
    ("swatch_tienda", "https://swatch.com.mx", "relojeria"),
    ("relojes_mx", "https://relojes.com.mx", "relojeria"),
    ("cronos_relojes", "https://cronos.com.mx", "relojeria"),

    # --- HOGAR / MUEBLES / COCINA / CAFÉ / HERRAMIENTAS / MASCOTAS / BEBÉS ---
    ("petco_mx", "https://www.petco.com.mx", "hogar"),
    ("maskota_mx", "https://maskota.com.mx", "hogar"),
    ("petngo_mx", "https://www.petngo.com.mx", "hogar"),
    ("juguetron_mx", "https://www.juguetron.mx", "gaming"),
    ("juguetibici_mx", "https://www.juguetibici.com", "gaming"),
    ("lego_mx", "https://lego.juguetron.mx", "gaming"),
    ("funko_mx", "https://funko.com.mx", "gaming"),
    ("distroller_mx", "https://distroller.com", "hogar"),
    ("babycreysi_mx", "https://www.babycreysi.com", "hogar"),
    ("prinsel_mx", "https://www.prinsel.com.mx", "hogar"),
    ("evenflo_mx", "https://www.evenflo.com.mx", "hogar"),
    ("chicco_mx", "https://www.chicco.com.mx", "hogar"),
    ("bugaboo_mx", "https://www.bugaboo.com/mx-es", "hogar"),
    ("muebles_troncoso", "https://mueblestroncoso.com.mx", "hogar"),
    ("muebles_america", "https://www.mueblesamerica.mx", "hogar"),
    ("boal_mx", "https://boal.com.mx", "hogar"),
    ("ashley_mx", "https://www.ashleyfurniture.com.mx", "hogar"),
    ("pergamo_mx", "https://pergamo.com.mx", "hogar"),
    ("casa_palacio", "https://www.casapalacio.com.mx", "hogar"),
    ("hecho_en_mx_cafe", "https://www.cafepunta.com.mx", "hogar"),
    ("cafe_etrusca", "https://cafeetrusca.com", "electrodomesticos"),
    ("tupperware_tienda", "https://tienda.tupperware.com.mx", "hogar"),
    ("betterware_mx", "https://www.betterware.com.mx", "hogar"),
    ("miniso_tienda", "https://tienda.miniso.com.mx", "hogar"),
    ("mumuso_mx", "https://mumuso.com.mx", "hogar"),
    ("fantasias_miguel", "https://www.fantasiasmiguel.com", "hogar"),
    ("lumen_tienda", "https://tienda.lumen.com.mx", "tecnologia"),
    ("el_pendulo", "https://pendulo.com", "hogar"),
    ("sanborns_musica", "https://www.elpalaciodehierro.com", "hogar"),
    ("ferreteria_calzada", "https://www.ferreteriacalzada.mx", "herramientas"),
    ("ferremayoreo_mx", "https://www.ferremayoreo.com.mx", "herramientas"),
    ("toolcraft_mx", "https://toolcraft.com.mx", "herramientas"),
    ("urrea_mx", "https://urrea.com", "herramientas"),
    ("pretul_mx", "https://pretul.com.mx", "herramientas"),
    ("llantas_prodynamics", "https://www.prodynamics.com.mx", "herramientas"),
    ("llantas_chipinque", "https://www.llantas.com.mx", "herramientas"),
    ("llanteras_mx", "https://www.tiendadellantas.com.mx", "herramientas"),
    ("italika_tienda", "https://tienda.italika.mx", "motocicletas"),
    ("vento_tienda", "https://tienda.vento.com", "motocicletas"),
    ("moto_rad", "https://motorad.com.mx", "motocicletas"),
    ("motometa_mx", "https://motometa.com.mx", "motocicletas"),
    ("promoto_mx", "https://promoto.com.mx", "motocicletas"),
    ("motoexpress_mx", "https://motoexpress.com.mx", "motocicletas"),
    ("bicimex_mx", "https://bicimex.com", "bicicletas"),
    ("transvision_bike", "https://transvisionbike.com", "bicicletas"),
    ("we_rbikes", "https://werbikes.mx", "bicicletas"),
    ("bike_house_mx", "https://bikehouse.com.mx", "bicicletas"),
    ("coleman_mx", "https://coleman.com.mx", "deportes"),
    ("camping_mx", "https://camping.com.mx", "deportes"),
    ("sport_city_mx", "https://www.sporting.com.mx", "deportes"),
]


def main() -> int:
    cfg = yaml.safe_load(Path("config/stores.yaml").read_text(encoding="utf-8"))
    existing_ids = {s["id"] for s in cfg["stores"]}
    existing_hosts = {s["base_url"].rstrip("/").lower().replace("www.", "") for s in cfg["stores"]}

    to_probe = [
        c for c in ROUND2_CANDIDATES
        if c[0] not in existing_ids
        and c[1].rstrip("/").lower().replace("www.", "") not in existing_hosts
    ]
    print(f"Round 2: Probing {len(to_probe)} brand-new Mexican domains live...", flush=True)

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

    Path("/tmp/mega_r2.json").write_text(json.dumps(found, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nROUND 2 NEW VERIFIED DIRECT STORES: {len(found)} / {len(to_probe)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
