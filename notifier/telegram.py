from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any, Optional

import httpx


class TelegramNotifier:
    """
    Phase 2 instant alert bot using TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID.
    Fires only when is_real_glitch=True and confidence >= 75.
    """

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
        timeout: int = 20,
    ) -> None:
        self.bot_token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
        self.chat_id = (chat_id or os.getenv("TELEGRAM_CHAT_ID") or "").strip()
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    @staticmethod
    def format_glitch_message(
        anomaly: dict[str, Any],
        ai_confidence: int,
        ai_estimated_price: Optional[float],
        ai_reason: str,
        evidence_hash: Optional[str] = None,
        dry_run: bool = False,
    ) -> str:
        prefix = "🧪 [DRY-RUN] " if dry_run else "🚨 "
        ref = ai_estimated_price or anomaly.get("reference_price") or 0
        detected = float(anomaly["detected_price"])
        disc = (
            ((ref - detected) / ref * 100.0)
            if ref and ref > detected
            else float(anomaly.get("discount_pct") or 0.0)
        )
        ref_line = f"${ref:,.2f} MXN" if ref else "N/D"
        ev_line = (
            f"\n🛡️ <b>Escudo Profeco SHA-256:</b> <code>{evidence_hash[:16]}...</code>"
            if evidence_hash
            else ""
        )
        return (
            f"{prefix}<b>GLITCH DETECTADO — {html.escape(str(anomaly['store']).upper())}</b>\n\n"
            f"📦 <b>{html.escape(str(anomaly['title']))}</b>\n"
            f"💰 <b>Detectado:</b> ${detected:,.2f} MXN\n"
            f"🏷️ <b>Referencia/Mercado:</b> {ref_line}\n"
            f"📉 <b>Descuento:</b> -{disc:.1f}%\n"
            f"🤖 <b>Confianza IA:</b> {ai_confidence}/100\n"
            f"📝 <b>Análisis:</b> {html.escape(ai_reason)}"
            f"{ev_line}"
        )

    def send_glitch_alert(
        self,
        anomaly: dict[str, Any],
        *,
        is_real_glitch: bool,
        ai_confidence: int,
        ai_estimated_price: Optional[float],
        ai_reason: str,
        screenshot_path: Optional[Path] = None,
        evidence_hash: Optional[str] = None,
        dry_run: bool = False,
    ) -> tuple[bool, str]:
        if not is_real_glitch or ai_confidence < 75:
            return False, f"Umbral no alcanzado (is_real_glitch={is_real_glitch}, confidence={ai_confidence})"

        text = self.format_glitch_message(
            anomaly,
            ai_confidence=ai_confidence,
            ai_estimated_price=ai_estimated_price,
            ai_reason=ai_reason,
            evidence_hash=evidence_hash,
            dry_run=dry_run,
        )
        reply_markup = {
            "inline_keyboard": [
                [{"text": "🔗 Ir directo al producto", "url": anomaly["url"]}]
            ]
        }

        if not self.is_configured:
            return False, "TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID no configurados (mensaje listo en preview)"

        base = f"https://api.telegram.org/bot{self.bot_token}"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                if screenshot_path and screenshot_path.exists():
                    with screenshot_path.open("rb") as img_fh:
                        resp = client.post(
                            f"{base}/sendPhoto",
                            data={
                                "chat_id": self.chat_id,
                                "caption": text[:1024],
                                "parse_mode": "HTML",
                                "reply_markup": httpx._utils.to_str(
                                    __import__("json").dumps(reply_markup)
                                ),
                            },
                            files={"photo": (screenshot_path.name, img_fh, "image/png")},
                        )
                else:
                    resp = client.post(
                        f"{base}/sendMessage",
                        json={
                            "chat_id": self.chat_id,
                            "text": text,
                            "parse_mode": "HTML",
                            "disable_web_page_preview": False,
                            "reply_markup": reply_markup,
                        },
                    )
            if resp.status_code >= 400:
                return False, f"Telegram HTTP {resp.status_code}: {resp.text[:160]}"
            return True, "Alerta enviada a Telegram"
        except Exception as exc:
            return False, f"Telegram error: {exc}"

    def send_flight_alert(self, deal: dict[str, Any], ai_confidence: int, ai_reason: str) -> tuple[bool, str]:
        if not self.is_configured:
            return False, "Telegram no configurado"
        text = (
            f"✈️ <b>ERROR FARE MÉXICO ({html.escape(deal['source'])})</b>\n\n"
            f"📌 <b>{html.escape(deal['title'])}</b>\n"
            f"🛫 <b>Aeropuertos:</b> {html.escape(deal.get('origin_airports') or 'MX')}\n"
            f"🤖 <b>Confianza IA:</b> {ai_confidence}/100\n"
            f"📝 <b>Análisis:</b> {html.escape(ai_reason)}"
        )
        base = f"https://api.telegram.org/bot{self.bot_token}"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(
                    f"{base}/sendMessage",
                    json={
                        "chat_id": self.chat_id,
                        "text": text,
                        "parse_mode": "HTML",
                        "reply_markup": {
                            "inline_keyboard": [[{"text": "✈️ Ver tarifa", "url": deal["url"]}]]
                        },
                    },
                )
            if resp.status_code >= 400:
                return False, f"Telegram HTTP {resp.status_code}: {resp.text[:160]}"
            return True, "Alerta de vuelo enviada"
        except Exception as exc:
            return False, f"Telegram error: {exc}"
