from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


@dataclass
class EvidencePackage:
    evidence_dir: Path
    json_path: Path
    screenshot_path: Optional[Path]
    sha256_hash: str
    captured_at: str
    screenshot_error: Optional[str] = None


def _safe_slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", value).strip("_")[:40] or "item"


def _compute_package_sha256(files: list[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(files, key=lambda x: x.name):
        if p and p.exists():
            h.update(p.name.encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()


def capture_profeco_evidence(
    anomaly: dict[str, Any],
    *,
    raw_payload: Optional[Any] = None,
    evidence_root: Path = Path("evidence"),
    timeout_ms: int = 30000,
) -> EvidencePackage:
    """
    Módulo 'Escudo Profeco':
    Saves raw store JSON + full-page Playwright screenshot + SHA-256 hash of the package.
    """
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    ts_slug = now_iso.replace(":", "-")
    folder_name = f"{ts_slug}_{_safe_slug(anomaly['store'])}_{_safe_slug(anomaly['sku'])}"
    pkg_dir = evidence_root / folder_name
    pkg_dir.mkdir(parents=True, exist_ok=True)

    json_path = pkg_dir / "raw_response.json"
    json_content = {
        "captured_at_utc": now_iso,
        "anomaly": {k: v for k, v in anomaly.items() if k != "raw_payload"},
        "raw_store_payload": raw_payload if raw_payload is not None else anomaly.get("raw_payload"),
    }
    json_path.write_text(
        json.dumps(json_content, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )

    screenshot_path: Optional[Path] = pkg_dir / "screenshot.png"
    screenshot_error: Optional[str] = None

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="es-MX",
                timezone_id="America/Mexico_City",
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            page.goto(anomaly["url"], wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(2500)
            # Inject unobtrusive timestamp banner for Profeco auditability
            page.evaluate(
                """(ts) => {
                    const bar = document.createElement('div');
                    bar.textContent = 'ESCUDO PROFECO | Captura automatizada UTC: ' + ts + ' | URL: ' + window.location.href;
                    bar.style.cssText = 'position:fixed;bottom:0;left:0;right:0;z-index:2147483647;background:#111827;color:#10b981;font:12px monospace;padding:6px 12px;border-top:2px solid #10b981;';
                    document.body.appendChild(bar);
                }""",
                now_iso,
            )
            page.screenshot(path=str(screenshot_path), full_page=True)
            browser.close()
    except Exception as exc:
        screenshot_error = str(exc)
        screenshot_path = None

    files = [json_path] + ([screenshot_path] if screenshot_path and screenshot_path.exists() else [])
    sha256_hash = _compute_package_sha256(files)

    manifest = {
        "captured_at_utc": now_iso,
        "store": anomaly["store"],
        "sku": anomaly["sku"],
        "url": anomaly["url"],
        "files": [f.name for f in files],
        "sha256": sha256_hash,
        "screenshot_error": screenshot_error,
    }
    (pkg_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    return EvidencePackage(
        evidence_dir=pkg_dir,
        json_path=json_path,
        screenshot_path=screenshot_path,
        sha256_hash=sha256_hash,
        captured_at=now_iso,
        screenshot_error=screenshot_error,
    )
