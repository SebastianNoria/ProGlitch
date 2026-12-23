from __future__ import annotations

import os
from typing import Any

from curl_cffi import requests as cffi_requests

MX_ORIGINS = ["MEX", "NLU", "TLC", "QRO", "MID"]
EU_SA_TARGETS = [
    ("MAD", "Europa"), ("BCN", "Europa"), ("CDG", "Europa"), ("LHR", "Europa"),
    ("FCO", "Europa"), ("AMS", "Europa"), ("LIS", "Europa"), ("IST", "Europa"),
    ("BOG", "Sudamérica"), ("LIM", "Sudamérica"), ("EZE", "Sudamérica"),
    ("SCL", "Sudamérica"), ("GRU", "Sudamérica"), ("UIO", "Sudamérica"),
]


class AmadeusFlightsMonitor:
    """
    Ready-to-activate Amadeus Self-Service Free Tier GDS flight monitor ($0).
    Set AMADEUS_CLIENT_ID and AMADEUS_CLIENT_SECRET in GitHub Secrets / .env to scan
    cheapest dates from MEX, NLU, TLC, QRO, MID to Europe & South America directly from GDS.
    """

    def __init__(self) -> None:
        self.client_id = os.getenv("AMADEUS_CLIENT_ID", "").strip()
        self.client_secret = os.getenv("AMADEUS_CLIENT_SECRET", "").strip()
        self.base_url = os.getenv("AMADEUS_BASE_URL", "https://test.api.amadeus.com").rstrip("/")

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def fetch_cheapest_deals(self, max_price_mxn: float = 11500.0) -> list[dict[str, Any]]:
        if not self.is_configured:
            return []
        session = cffi_requests.Session(impersonate="chrome124")
        deals: list[dict[str, Any]] = []
        try:
            tok_resp = session.post(
                f"{self.base_url}/v1/security/oauth2/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                timeout=15,
            )
            if tok_resp.status_code != 200:
                return []
            token = tok_resp.json().get("access_token")
            if not token:
                return []

            headers = {"Authorization": f"Bearer {token}"}
            for orig in MX_ORIGINS:
                r = session.get(
                    f"{self.base_url}/v1/shopping/flight-destinations",
                    params={"origin": orig, "maxPrice": int(max_price_mxn)},
                    headers=headers,
                    timeout=15,
                )
                if r.status_code != 200:
                    continue
                target_map = dict(EU_SA_TARGETS)
                for row in (r.json().get("data") or [])[:25]:
                    dest = str(row.get("destination") or "").upper()
                    region = target_map.get(dest)
                    if not region:
                        continue
                    price = float((row.get("price") or {}).get("total") or 0)
                    deals.append(
                        {
                            "source": "amadeus_gds",
                            "origin_airports": f"{orig} → {dest} ({region})",
                            "title": f"GDS {orig}→{dest} ({region}) desde ${price:,.0f} · Salida {row.get('departureDate')}",
                            "url": f"https://www.google.com/travel/flights?q=Flights%20from%20{orig}%20to%20{dest}&curr=MXN",
                        }
                    )
        finally:
            session.close()
        return deals
