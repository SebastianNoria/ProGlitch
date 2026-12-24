from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from curl_cffi import requests as cffi_requests

_SHOPIFY_ANYCAST_LOCK = threading.Lock()
_LAST_SHOPIFY_REQ_TS = 0.0


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


DEFAULT_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}


@dataclass
class ScrapeAttempt:
    store: str
    platform: str
    endpoint: str
    http_status: Optional[int]
    ok: bool
    items: list[dict[str, Any]] = field(default_factory=list)
    response_ms: int = 0
    error_message: Optional[str] = None
    raw_sample: Optional[Any] = None


class PoliteHttpClient:
    """HTTP client with realistic TLS impersonation, per-host 2-4s pauses, and global Anycast burst protection."""

    def __init__(
        self,
        min_delay: float = 2.0,
        max_delay: float = 4.0,
        timeout: int = 20,
    ) -> None:
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.timeout = timeout
        self.session = cffi_requests.Session(impersonate="chrome")
        self._last_request_by_host: dict[str, float] = {}

    def _polite_sleep(self, host: str, url: str = "") -> None:
        global _LAST_SHOPIFY_REQ_TS
        if "/products.json" in url or "/collections.json" in url or "/cart.js" in url or "sitemap_products" in url:
            with _SHOPIFY_ANYCAST_LOCK:
                gap = 0.24 - (time.monotonic() - _LAST_SHOPIFY_REQ_TS)
                if gap > 0:
                    time.sleep(gap)
                _LAST_SHOPIFY_REQ_TS = time.monotonic()
        last = self._last_request_by_host.get(host)
        if last is not None:
            elapsed = time.monotonic() - last
            target = random.uniform(self.min_delay, self.max_delay)
            if elapsed < target:
                time.sleep(target - elapsed)
        self._last_request_by_host[host] = time.monotonic()

    def get_json(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
        extra_headers: Optional[dict[str, str]] = None,
        host_key: Optional[str] = None,
    ) -> tuple[Optional[int], Optional[Any], int, Optional[str]]:
        key = host_key or url.split("/")[2]
        self._polite_sleep(key, url)
        headers = dict(DEFAULT_HEADERS)
        if extra_headers:
            headers.update(extra_headers)
        t0 = time.monotonic()
        try:
            resp = self.session.get(
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
                allow_redirects=True,
            )
            ms = int((time.monotonic() - t0) * 1000)
            status = int(resp.status_code)
            if status in (403, 429):
                return status, None, ms, f"Blocked/Rate-limited (HTTP {status})"
            if status >= 400:
                return status, None, ms, f"HTTP {status}: {resp.text[:160]}"
            try:
                data = resp.json()
                return status, data, ms, None
            except Exception as exc:
                snippet = resp.text[:140].replace("\n", " ")
                return status, None, ms, f"Non-JSON response ({exc}): {snippet}"
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return None, None, ms, f"Network/TLS error: {exc}"

    def get_text(
        self,
        url: str,
        extra_headers: Optional[dict[str, str]] = None,
        host_key: Optional[str] = None,
    ) -> tuple[Optional[int], Optional[str], int, Optional[str]]:
        key = host_key or url.split("/")[2]
        self._polite_sleep(key, url)
        headers = dict(DEFAULT_HEADERS)
        if extra_headers:
            headers.update(extra_headers)
        t0 = time.monotonic()
        try:
            resp = self.session.get(
                url,
                headers=headers,
                timeout=self.timeout,
                allow_redirects=True,
            )
            ms = int((time.monotonic() - t0) * 1000)
            status = int(resp.status_code)
            if status >= 400:
                return status, None, ms, f"HTTP {status}"
            return status, resp.text, ms, None
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return None, None, ms, f"Network/TLS error: {exc}"

    def close(self) -> None:
        self.session.close()


def clean_ean(raw: Any) -> Optional[str]:
    """Validates and normalizes a genuine 8, 12, 13, or 14-digit GTIN/EAN/UPC barcode."""
    if not raw:
        return None
    s = "".join(ch for ch in str(raw).strip() if ch.isdigit())
    if len(s) in (8, 12, 13, 14) and len(set(s)) > 2 and not s.startswith("000000"):
        return s
    return None


def strip_html_compact(raw_html: Any, max_len: int = 420) -> Optional[str]:
    """Strips HTML tags into compact whitespace-normalized text for weight/karat/spec extraction."""
    if not raw_html:
        return None
    import re
    txt = re.sub(r"<[^>]+>", " ", str(raw_html))
    txt = " ".join(txt.split())
    return txt[:max_len] if txt else None


def normalize_product(
    *,
    store: str,
    sku: str,
    title: str,
    category: str,
    current_price: float,
    list_price: Optional[float],
    currency: str,
    in_stock: bool,
    url: str,
    image_url: Optional[str],
    ean: Optional[str] = None,
    specs_text: Optional[str] = None,
    raw_payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    return {
        "store": store,
        "sku": str(sku).strip(),
        "title": " ".join(str(title).split()),
        "category": str(category).strip().lower(),
        "current_price": round(float(current_price), 2),
        "list_price": round(float(list_price), 2) if list_price and float(list_price) > 0 else None,
        "currency": (currency or "MXN").upper(),
        "in_stock": bool(in_stock),
        "url": str(url).strip(),
        "image_url": str(image_url).strip() if image_url else None,
        "ean": clean_ean(ean),
        "specs_text": specs_text[:650] if specs_text else None,
        "scraped_at": utc_now_iso(),
        "raw_payload": raw_payload,
    }
