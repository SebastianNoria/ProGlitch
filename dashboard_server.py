from __future__ import annotations

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import yaml

from db.repository import RadarRepository

BASE_DIR = Path(__file__).resolve().parent
DASHBOARD_DIR = BASE_DIR / "dashboard"
EVIDENCE_DIR = BASE_DIR / "evidence"
DB_PATH = BASE_DIR / "data" / "radar.db"
CONFIG_PATH = BASE_DIR / "config" / "stores.yaml"


class LocalDashboardHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(404, "Not found")
            return
        mime, _ = mimetypes.guess_type(str(path))
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        p = parsed.path

        if p.startswith("/api/"):
            endpoint = p[5:].strip("/")
            repo = RadarRepository(DB_PATH)
            try:
                if endpoint == "summary":
                    self._send_json({"counts": repo.get_summary_counts()})
                elif endpoint == "anomalies":
                    self._send_json({"items": repo.get_recent_anomalies(100)})
                elif endpoint == "health":
                    self._send_json({"items": repo.get_latest_store_health()})
                elif endpoint == "flights":
                    self._send_json({"items": repo.get_recent_flights(100)})
                elif endpoint == "products":
                    self._send_json({"items": repo.get_sample_products(60)})
                elif endpoint == "config":
                    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
                    self._send_json(cfg)
                else:
                    self._send_json({"error": "Not found"}, status=404)
            finally:
                repo.close()
            return

        if p.startswith("/evidence/"):
            rel = p[len("/evidence/"):].lstrip("/")
            target = (EVIDENCE_DIR / rel).resolve()
            if str(target).startswith(str(EVIDENCE_DIR.resolve())):
                self._send_file(target)
                return
            self.send_error(403, "Forbidden")
            return

        if p in ("/", "/index.html"):
            self._send_file(DASHBOARD_DIR / "index.html")
            return

        candidate = (DASHBOARD_DIR / p.lstrip("/")).resolve()
        if str(candidate).startswith(str(DASHBOARD_DIR.resolve())) and candidate.is_file():
            self._send_file(candidate)
            return
        self.send_error(404, "Not found")

    def log_message(self, format: str, *args) -> None:
        return


def run_server(host: str = "127.0.0.1", port: int = 8788) -> None:
    server = ThreadingHTTPServer((host, port), LocalDashboardHandler)
    print(f"[Radar MX Dashboard] Corriendo en http://{host}:{port} (SQLite: {DB_PATH})")
    server.serve_forever()


if __name__ == "__main__":
    run_server()
