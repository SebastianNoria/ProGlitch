from __future__ import annotations

import os
from typing import Any

import httpx

from db.repository import RadarRepository


class CloudflareD1Sync:
    """
    Synchronizes local SQLite records (anomalies, store_health, flight_deals, recent products)
    to Cloudflare D1 via Cloudflare REST API so GitHub Actions stays stateless and $0.
    """

    def __init__(
        self,
        account_id: str | None = None,
        database_id: str | None = None,
        api_token: str | None = None,
    ) -> None:
        self.account_id = (account_id or os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip()
        self.database_id = (database_id or os.getenv("CLOUDFLARE_D1_DATABASE_ID") or "").strip()
        self.api_token = (api_token or os.getenv("CLOUDFLARE_API_TOKEN") or "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.account_id and self.database_id and self.api_token)

    def _query(self, sql: str, params: list[Any] | None = None) -> tuple[bool, str]:
        url = (
            f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}"
            f"/d1/database/{self.database_id}/query"
        )
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {"sql": sql}
        if params is not None:
            payload["params"] = params
        try:
            with httpx.Client(timeout=30) as client:
                resp = client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                return False, f"D1 HTTP {resp.status_code}: {resp.text[:160]}"
            body = resp.json()
            if not body.get("success", False):
                return False, f"D1 API error: {body.get('errors')}"
            return True, "ok"
        except Exception as exc:
            return False, f"D1 network error: {exc}"

    def sync_from_sqlite(self, repo: RadarRepository) -> dict[str, Any]:
        if not self.is_configured:
            return {
                "synced": False,
                "reason": "CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_D1_DATABASE_ID / CLOUDFLARE_API_TOKEN no configurados",
            }

        counts = {"store_health": 0, "anomalies": 0, "flight_deals": 0}
        errors: list[str] = []

        for row in repo.get_latest_store_health():
            ok, msg = self._query(
                """
                INSERT INTO store_health (
                    store, platform, endpoint, http_status, ok, items_extracted,
                    response_ms, error_message, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    row["store"],
                    row["platform"],
                    row["endpoint"],
                    row["http_status"],
                    row["ok"],
                    row["items_extracted"],
                    row["response_ms"],
                    row["error_message"],
                    row["checked_at"],
                ],
            )
            if ok:
                counts["store_health"] += 1
            else:
                errors.append(msg)

        for a in repo.get_recent_anomalies(50):
            ok, msg = self._query(
                """
                INSERT OR IGNORE INTO anomalies (
                    store, sku, title, category, detected_price, reference_price,
                    discount_pct, math_score, math_reasons, url, image_url,
                    ai_evaluated, ai_is_glitch, ai_confidence, ai_estimated_market_price,
                    ai_reason, notified_at, evidence_dir, evidence_hash, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    a["store"], a["sku"], a["title"], a["category"], a["detected_price"],
                    a["reference_price"], a["discount_pct"], a["math_score"], a["math_reasons"],
                    a["url"], a["image_url"], a["ai_evaluated"], a["ai_is_glitch"],
                    a["ai_confidence"], a["ai_estimated_market_price"], a["ai_reason"],
                    a["notified_at"], a["evidence_dir"], a["evidence_hash"], a["detected_at"],
                ],
            )
            if ok:
                counts["anomalies"] += 1
            else:
                errors.append(msg)

        for f in repo.get_recent_flights(50):
            ok, msg = self._query(
                """
                INSERT OR IGNORE INTO flight_deals (
                    source, guid, title, summary, url, origin_airports,
                    published_at, ai_is_deal, ai_confidence, ai_reason,
                    notified_at, scraped_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    f["source"], f["guid"], f["title"], f["summary"], f["url"],
                    f["origin_airports"], f["published_at"], f["ai_is_deal"],
                    f["ai_confidence"], f["ai_reason"], f["notified_at"], f["scraped_at"],
                ],
            )
            if ok:
                counts["flight_deals"] += 1
            else:
                errors.append(msg)

        return {"synced": len(errors) == 0, "counts": counts, "errors": errors[:5]}
