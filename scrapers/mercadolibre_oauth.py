from __future__ import annotations

import os
from typing import Any

from curl_cffi import requests as cffi_requests

from scrapers.base import normalize_product

OFFICIAL_QUERIES = [
    ("apple", "iphone"),
    ("apple", "macbook"),
    ("celulares", "samsung galaxy"),
    ("pantallas", "pantalla oled"),
    ("electrodomesticos", "lavadora"),
    ("audio", "sony wh-1000xm5"),
    ("relojeria", "reloj tissot"),
    ("skincare", "la roche posay"),
]


class MercadoLibreOAuthScraper:
    """
    Ready-to-activate official Mercado Libre Mexico scraper ($0 free developer app).
    Set MELI_ACCESS_TOKEN (or MELI_CLIENT_ID + MELI_CLIENT_SECRET) in GitHub Secrets / .env.
    """

    def __init__(self) -> None:
        self.access_token = os.getenv("MELI_ACCESS_TOKEN", "").strip()
        self.client_id = os.getenv("MELI_CLIENT_ID", "").strip()
        self.client_secret = os.getenv("MELI_CLIENT_SECRET", "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.access_token or (self.client_id and self.client_secret))

    def _get_token(self, session: cffi_requests.Session) -> str | None:
        if self.access_token:
            return self.access_token
        if not (self.client_id and self.client_secret):
            return None
        r = session.post(
            "https://api.mercadolibre.com/oauth/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            timeout=15,
        )
        if r.status_code == 200:
            return r.json().get("access_token")
        return None

    def scrape(self) -> list[dict[str, Any]]:
        if not self.is_configured:
            return []
        session = cffi_requests.Session(impersonate="chrome124")
        items: list[dict[str, Any]] = []
        try:
            token = self._get_token(session)
            if not token:
                return []
            headers = {"Authorization": f"Bearer {token}"}
            for cat, q in OFFICIAL_QUERIES:
                r = session.get(
                    "https://api.mercadolibre.com/sites/MLM/search",
                    params={"q": q, "sort": "price_asc", "price": "600-25000", "limit": 50},
                    headers=headers,
                    timeout=15,
                )
                if r.status_code != 200:
                    continue
                for row in r.json().get("results") or []:
                    price = float(row.get("price") or 0)
                    if price <= 0:
                        continue
                    orig = row.get("original_price")
                    list_price = float(orig) if orig and float(orig) > price else None
                    items.append(
                        normalize_product(
                            store="mercadolibre_mx",
                            sku=str(row.get("id")),
                            title=str(row.get("title") or ""),
                            category=cat,
                            current_price=price,
                            list_price=list_price,
                            currency="MXN",
                            in_stock=True,
                            url=str(row.get("permalink") or ""),
                            image_url=row.get("thumbnail"),
                            raw_payload={"id": row.get("id"), "official_store_id": row.get("official_store_id")},
                        )
                    )
        finally:
            session.close()
        return items
