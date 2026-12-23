from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Optional


def _norm_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


@dataclass
class MathAnomalyResult:
    is_candidate: bool
    score: int
    reference_price: Optional[float]
    discount_pct: Optional[float]
    reasons: list[str]


def _is_order_of_magnitude_drop(ref_price: float, cur_price: float) -> Optional[str]:
    if cur_price <= 0 or ref_price <= 0:
        return None
    ratio = ref_price / cur_price
    if 8.0 <= ratio <= 12.0:
        return f"caida_10x ({ratio:.1f}x)"
    if 80.0 <= ratio <= 120.0:
        return f"caida_100x ({ratio:.1f}x)"
    if 800.0 <= ratio <= 1200.0:
        return f"caida_1000x ({ratio:.1f}x)"
    return None


class MathAnomalyDetector:
    """
    Zero-cost deterministic anomaly filter with composite scoring (0-100).
    Flags candidates when:
      1) Price drops >= 65% vs historical median or list_price.
      2) Order-of-magnitude missing-zero drop (~10x / ~100x / ~1000x).
      3) New product in high-value category with unusually low price (< $1,500 MXN or < category P10).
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
        if price <= 0:
            return MathAnomalyResult(False, 0, None, None, [])

        if self.is_excluded_accessory(item["title"]):
            return MathAnomalyResult(False, 0, None, None, [])

        list_price = float(item["list_price"]) if item.get("list_price") else None
        score = 0
        reasons: list[str] = []
        ref_price: Optional[float] = None
        discount_pct: Optional[float] = None

        # Rule 1a: Historical median drop >= 65%
        if historical_median and history_samples >= 2 and historical_median > price:
            drop_hist = (historical_median - price) / historical_median * 100.0
            if drop_hist >= 65.0:
                score += 50
                ref_price = historical_median
                discount_pct = round(drop_hist, 1)
                reasons.append(f"caida_historica_{discount_pct:.1f}%")
            oom = _is_order_of_magnitude_drop(historical_median, price)
            if oom:
                score += 40
                ref_price = ref_price or historical_median
                discount_pct = discount_pct or round(drop_hist, 1)
                reasons.append(f"orden_magnitud_hist:{oom}")

        # Rule 1b: list_price drop >= 65% or missing zero vs list_price
        if list_price and list_price > price:
            drop_list = (list_price - price) / list_price * 100.0
            if drop_list >= 65.0:
                score += 35
                if ref_price is None:
                    ref_price = list_price
                    discount_pct = round(drop_list, 1)
                reasons.append(f"caida_list_price_{drop_list:.1f}%")
            oom_list = _is_order_of_magnitude_drop(list_price, price)
            if oom_list:
                score += 40
                if ref_price is None:
                    ref_price = list_price
                    discount_pct = round(drop_list, 1)
                reasons.append(f"orden_magnitud_list:{oom_list}")

        # Rule 3: New product in high-value category with unusually low price
        cat_norm = _norm_text(item.get("category", ""))
        if is_new_product and store_bootstrapped and cat_norm in self.high_value_categories:
            if price < self.low_price_threshold_mxn:
                score += 40
                reasons.append(f"nuevo_alto_valor_menor_{int(self.low_price_threshold_mxn)}")
            elif category_p10 and price < category_p10 * 0.5:
                score += 35
                reasons.append(f"nuevo_debajo_50pct_p10({category_p10:.0f})")

        # Clasificación explícita: glitch real (histórico / cero faltante / outlier nuevo) vs remate list_price
        is_true_glitch_signal = any(
            r.startswith(("caida_historica_", "orden_magnitud_", "nuevo_"))
            for r in reasons
        )
        if reasons:
            tag = "tipo:glitch_real" if is_true_glitch_signal else "tipo:remate_list_price"
            reasons.insert(0, tag)

        score = min(100, score)
        is_candidate = score >= 35 and len(reasons) > 0
        return MathAnomalyResult(
            is_candidate=is_candidate,
            score=score,
            reference_price=ref_price,
            discount_pct=discount_pct,
            reasons=reasons,
        )
