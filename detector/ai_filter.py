from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Optional

import httpx


@dataclass
class AiEvaluation:
    evaluated: bool
    is_real_glitch: bool
    confidence: int
    estimated_market_price_mxn: float
    reason: str
    error: Optional[str] = None


@dataclass
class FlightAiEvaluation:
    evaluated: bool
    is_relevant_deal: bool
    confidence: int
    reason: str
    error: Optional[str] = None


class GeminiSemanticFilter:
    """
    Phase 2 semantic filter using Gemini API (free tier) via GEMINI_API_KEY & GEMINI_MODEL.
    Runs ONLY on mathematical anomaly candidates to keep cost at $0.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: int = 30,
    ) -> None:
        self.api_key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
        self.model = (model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _call_gemini_json(self, prompt: str, schema: dict[str, Any]) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        if not self.is_configured:
            return None, "GEMINI_API_KEY no configurada en variables de entorno"

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
                "responseSchema": schema,
            },
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=payload)
            if resp.status_code >= 400:
                return None, f"Gemini HTTP {resp.status_code}: {resp.text[:200]}"
            body = resp.json()
            text = body["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text), None
        except Exception as exc:
            return None, f"Gemini error: {exc}"

    def evaluate_product_anomaly(self, anomaly: dict[str, Any]) -> AiEvaluation:
        ref_str = (
            f"${anomaly['reference_price']:,.2f} MXN"
            if anomaly.get("reference_price")
            else "No disponible"
        )
        prompt = (
            "Eres un auditor experto en e-commerce en México encargado de distinguir "
            "errores reales de precio (glitches / ceros faltantes / descuentos anómalos) "
            "de falsos positivos (accesorios, correas, fundas, filtros, mangueras, cables, "
            "refacciones o precios inflados artificialmente).\n\n"
            f"Tienda: {anomaly['store']}\n"
            f"Título: {anomaly['title']}\n"
            f"Categoría: {anomaly['category']}\n"
            f"Precio detectado: ${anomaly['detected_price']:,.2f} MXN\n"
            f"Precio de referencia: {ref_str}\n"
            f"Motivo matemático: {anomaly.get('math_reasons', '')}\n"
            f"URL: {anomaly['url']}\n\n"
            "Evalúa si el producto principal realmente tiene un precio anómalamente bajo "
            "respecto a su valor real de mercado en México. Responde estrictamente en JSON."
        )
        schema = {
            "type": "OBJECT",
            "properties": {
                "is_real_glitch": {"type": "BOOLEAN"},
                "confidence": {"type": "INTEGER"},
                "estimated_market_price_mxn": {"type": "NUMBER"},
                "reason": {"type": "STRING"},
            },
            "required": [
                "is_real_glitch",
                "confidence",
                "estimated_market_price_mxn",
                "reason",
            ],
        }
        data, err = self._call_gemini_json(prompt, schema)
        if err or not data:
            return AiEvaluation(
                evaluated=False,
                is_real_glitch=False,
                confidence=0,
                estimated_market_price_mxn=0.0,
                reason="",
                error=err,
            )
        return AiEvaluation(
            evaluated=True,
            is_real_glitch=bool(data.get("is_real_glitch", False)),
            confidence=max(0, min(100, int(data.get("confidence", 0)))),
            estimated_market_price_mxn=float(data.get("estimated_market_price_mxn", 0.0)),
            reason=str(data.get("reason", "")).strip(),
        )

    def evaluate_flight_deal(self, title: str, summary: str, url: str) -> FlightAiEvaluation:
        prompt = (
            "Eres un experto en tarifas aéreas erróneas (Error Fares) y ofertas de vuelos "
            "aprovechables desde México (aeropuertos MEX, NLU, TLC, CUN, GDL, MTY, MID).\n\n"
            f"Título: {title}\n"
            f"Resumen: {summary[:600]}\n"
            f"URL: {url}\n\n"
            "Indica si es un Error Fare real o un descuento extraordinario (o Business/First "
            "a precio anómalo) saliendo desde México o fácilmente aprovechable desde México. "
            "Responde estrictamente en JSON."
        )
        schema = {
            "type": "OBJECT",
            "properties": {
                "is_relevant_deal": {"type": "BOOLEAN"},
                "confidence": {"type": "INTEGER"},
                "reason": {"type": "STRING"},
            },
            "required": ["is_relevant_deal", "confidence", "reason"],
        }
        data, err = self._call_gemini_json(prompt, schema)
        if err or not data:
            return FlightAiEvaluation(
                evaluated=False,
                is_relevant_deal=False,
                confidence=0,
                reason="",
                error=err,
            )
        return FlightAiEvaluation(
            evaluated=True,
            is_relevant_deal=bool(data.get("is_relevant_deal", False)),
            confidence=max(0, min(100, int(data.get("confidence", 0)))),
            reason=str(data.get("reason", "")).strip(),
        )
