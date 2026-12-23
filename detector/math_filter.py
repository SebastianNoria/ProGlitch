from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Optional


def _norm_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def is_placeholder_price(price: Optional[float]) -> bool:
    """
    Detects ERP/VTEX sentinel/placeholder prices (e.g. $99,999, $999,999, $9,999,999,
    $1,000,000 or >= $850,000 MXN) used by retailers like Doto/VTEX when updating SKUs.
    """
    if price is None or price <= 0:
        return True
    p = float(price)
    if p >= 850_000.0:
        return True
    rounded = int(round(p))
    if rounded in {99999, 999999, 9999999, 99999999, 1000000, 10000000}:
        return True
    s = str(rounded)
    if len(s) >= 5 and set(s) == {"9"}:
        return True
    return False


@dataclass
class MathAnomalyResult:
    is_candidate: bool
    score: int
    reference_price: Optional[float]
    discount_pct: Optional[float]
    reasons: list[str]


def _detect_human_error_signatures(ref_price: float, cur_price: float) -> list[str]:
    """
    Detecta firmas matemáticas clásicas de error humano de captura (no promociones planeadas):
      1) Punto decimal recorrido / cero faltante (~10x, ~100x, ~1000x)
      2) Dígito inicial borrado (ej. $24,999 -> $4,999)
      3) Precio en USD pegado directo en MXN sin convertir (~16.5x a 22.5x)
      4) Descuento extremo (>=82%) que no es porcentaje redondo de campaña
    """
    if cur_price <= 0 or ref_price <= cur_price or is_placeholder_price(ref_price) or is_placeholder_price(cur_price):
        return []
    sigs: list[str] = []
    ratio = ref_price / cur_price
    drop_pct = (ref_price - cur_price) / ref_price * 100.0

    # 1) Punto decimal recorrido / cero faltante
    if 8.5 <= ratio <= 11.5:
        sigs.append(f"error_humano:decimal_10x ({ratio:.1f}x)")
    elif 85.0 <= ratio <= 115.0:
        sigs.append(f"error_humano:decimal_100x ({ratio:.1f}x)")
    elif 850.0 <= ratio <= 1150.0:
        sigs.append(f"error_humano:decimal_1000x ({ratio:.1f}x)")

    # 2) Dígito inicial faltante (ej. 24999 -> 4999 o 18999 -> 8999)
    ref_int = str(int(round(ref_price)))
    cur_int = str(int(round(cur_price)))
    if len(ref_int) >= 5 and len(cur_int) == len(ref_int) - 1 and ref_int.endswith(cur_int):
        sigs.append(f"error_humano:digito_inicial_faltante ({ref_int}->{cur_int})")

    # 3) Posible precio USD sin convertir a MXN (~16.5x - 22.5x)
    if 16.5 <= ratio <= 22.5 and ref_price >= 5000:
        sigs.append(f"error_humano:posible_usd_sin_convertir ({ratio:.1f}x)")

    # 4) Descuento extremo no redondo (>=82% y no termina en .0 múltiplo de 5)
    if drop_pct >= 82.0 and (round(drop_pct, 1) % 5.0) not in (0.0, 5.0):
        sigs.append(f"error_humano:descuento_extremo_atipico (-{drop_pct:.1f}%)")

    return sigs


class MathAnomalyDetector:
    """
    Zero-cost deterministic anomaly filter with composite scoring (0-100)
    and 3-tier classification:
      - tipo:error_humano  (decimal shift, missing digit, unconverted USD, or sudden historical crash)
      - tipo:remate_fuerte (list_price drop >= 65%)
      - tipo:oferta_50     (list_price drop 50% - 64.9%)
    """

    def __init__(
        self,
        exclude_keywords: list[str],
        high_value_categories: list[str],
        low_price_threshold_mxn: float = 1500.0,
    ) -> None:
        self.exclude_patterns = [
            re.compile(r"\b" + re.escape(_norm_text(kw)) + r"\b")
            for kw in exclude_keywords
        ]
        self.high_value_categories = {_norm_text(c) for c in high_value_categories}
        self.low_price_threshold_mxn = low_price_threshold_mxn

    def is_excluded_accessory(self, title: str) -> bool:
        norm = _norm_text(title)
        return any(p.search(norm) for p in self.exclude_patterns)

    def evaluate(
        self,
        item: dict[str, Any],
        *,
        historical_median: Optional[float],
        history_samples: int,
        category_p10: Optional[float],
        is_new_product: bool,
        store_bootstrapped: bool,
    ) -> MathAnomalyResult:
        if not item.get("in_stock", True):
            return MathAnomalyResult(False, 0, None, None, [])

        price = float(item["current_price"])
        if is_placeholder_price(price):
            return MathAnomalyResult(False, 0, None, None, [])

        if self.is_excluded_accessory(item["title"]):
            return MathAnomalyResult(False, 0, None, None, [])

        raw_lp = float(item["list_price"]) if item.get("list_price") else None
        list_price = None if is_placeholder_price(raw_lp) else raw_lp
        if is_placeholder_price(historical_median):
            historical_median = None

        score = 0
        reasons: list[str] = []
        ref_price: Optional[float] = None
        discount_pct: Optional[float] = None
        is_human_error = False

        # Rule 1a: Historical median drop >= 50%
        if historical_median and history_samples >= 2 and historical_median > price:
            drop_hist = (historical_median - price) / historical_median * 100.0
            if drop_hist >= 50.0:
                score += 50 if drop_hist >= 65.0 else 40
                ref_price = historical_median
                discount_pct = round(drop_hist, 1)
                reasons.append(f"caida_historica_{discount_pct:.1f}%")
                if drop_hist >= 65.0:
                    is_human_error = True
            for sig in _detect_human_error_signatures(historical_median, price):
                score += 45
                ref_price = ref_price or historical_median
                discount_pct = discount_pct or round(drop_hist, 1)
                reasons.append(sig)
                is_human_error = True

        # Rule 1b: list_price drop >= 50% or human-error signature vs list_price
        if list_price and list_price > price:
            drop_list = (list_price - price) / list_price * 100.0
            if drop_list >= 50.0:
                score += 35 if drop_list >= 65.0 else 30
                if ref_price is None:
                    ref_price = list_price
                    discount_pct = round(drop_list, 1)
                reasons.append(f"caida_list_price_{drop_list:.1f}%")
            for sig in _detect_human_error_signatures(list_price, price):
                score += 45
                if ref_price is None:
                    ref_price = list_price
                    discount_pct = round(drop_list, 1)
                reasons.append(sig)
                is_human_error = True

        # Rule 3: New product in high-value category with unusually low price
        cat_norm = _norm_text(item.get("category", ""))
        if is_new_product and store_bootstrapped and cat_norm in self.high_value_categories:
            if price < self.low_price_threshold_mxn:
                score += 40
                reasons.append(f"nuevo_alto_valor_menor_{int(self.low_price_threshold_mxn)}")
                is_human_error = True
            elif category_p10 and price < category_p10 * 0.5:
                score += 35
                reasons.append(f"nuevo_debajo_50pct_p10({category_p10:.0f})")
                is_human_error = True

        if reasons:
            if is_human_error:
                tag = "tipo:error_humano"
            elif (discount_pct or 0.0) >= 65.0:
                tag = "tipo:remate_fuerte"
            else:
                tag = "tipo:oferta_50"
            reasons.insert(0, tag)

        score = min(100, score)
        is_candidate = score >= 30 and len(reasons) > 0
        return MathAnomalyResult(
            is_candidate=is_candidate,
            score=score,
            reference_price=ref_price,
            discount_pct=discount_pct,
            reasons=reasons,
        )
