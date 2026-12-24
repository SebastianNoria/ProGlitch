from __future__ import annotations

import sqlite3
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class RadarRepository:
    def __init__(self, db_path: str | Path = "data/radar.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.execute("PRAGMA journal_mode = WAL;")
        self.conn.execute("PRAGMA synchronous = NORMAL;")
        # Ensure existing DBs migrate ean & specs_text before CREATE INDEX idx_products_ean runs
        tbl_exists = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='products'"
        ).fetchone()
        if tbl_exists:
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(products)").fetchall()}
            if "ean" not in cols:
                self.conn.execute("ALTER TABLE products ADD COLUMN ean TEXT")
            if "specs_text" not in cols:
                self.conn.execute("ALTER TABLE products ADD COLUMN specs_text TEXT")
        schema_file = Path(__file__).parent / "schema.sql"
        sql = schema_file.read_text(encoding="utf-8")
        self.conn.executescript(sql)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def is_store_bootstrapped(self, store: str) -> bool:
        row = self.conn.execute(
            "SELECT COUNT(1) AS cnt FROM products WHERE store = ?", (store,)
        ).fetchone()
        return bool(row and row["cnt"] > 0)

    def get_product(self, store: str, sku: str) -> Optional[dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM products WHERE store = ? AND sku = ?", (store, sku)
        ).fetchone()
        return dict(row) if row else None

    def get_historical_median(self, store: str, sku: str, limit: int = 30) -> tuple[Optional[float], int]:
        rows = self.conn.execute(
            """
            SELECT price FROM price_history
            WHERE store = ? AND sku = ? AND price > 0
            ORDER BY scraped_at DESC
            LIMIT ?
            """,
            (store, sku, limit),
        ).fetchall()
        prices = [float(r["price"]) for r in rows]
        if not prices:
            return None, 0
        return float(statistics.median(prices)), len(prices)

    def get_category_p10(self, category: str) -> tuple[Optional[float], int]:
        rows = self.conn.execute(
            """
            SELECT current_price FROM products
            WHERE category = ? AND in_stock = 1 AND current_price > 0
            ORDER BY current_price ASC
            """,
            (category,),
        ).fetchall()
        prices = [float(r["current_price"]) for r in rows]
        if len(prices) < 10:
            return None, len(prices)
        idx = max(0, int(len(prices) * 0.10) - 1)
        return prices[idx], len(prices)

    def upsert_product_and_history(self, item: dict[str, Any], *, commit: bool = True) -> bool:
        """Inserts or updates a product and appends to price_history. Returns True if product is brand new."""
        existing = self.get_product(item["store"], item["sku"])
        is_new = existing is None
        now = item["scraped_at"]

        if is_new:
            self.conn.execute(
                """
                INSERT INTO products (
                    store, sku, title, category, current_price, list_price,
                    currency, in_stock, url, image_url, ean, specs_text, first_seen_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["store"],
                    item["sku"],
                    item["title"],
                    item["category"],
                    item["current_price"],
                    item.get("list_price"),
                    item.get("currency", "MXN"),
                    1 if item.get("in_stock", True) else 0,
                    item["url"],
                    item.get("image_url"),
                    item.get("ean"),
                    item.get("specs_text"),
                    now,
                    now,
                ),
            )
        else:
            self.conn.execute(
                """
                UPDATE products
                SET title = ?, category = ?, current_price = ?, list_price = ?,
                    currency = ?, in_stock = ?, url = ?, image_url = ?,
                    ean = COALESCE(?, ean), specs_text = COALESCE(?, specs_text),
                    last_seen_at = ?
                WHERE store = ? AND sku = ?
                """,
                (
                    item["title"],
                    item["category"],
                    item["current_price"],
                    item.get("list_price"),
                    item.get("currency", "MXN"),
                    1 if item.get("in_stock", True) else 0,
                    item["url"],
                    item.get("image_url"),
                    item.get("ean"),
                    item.get("specs_text"),
                    now,
                    item["store"],
                    item["sku"],
                ),
            )

        self.conn.execute(
            """
            INSERT INTO price_history (store, sku, price, list_price, in_stock, scraped_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                item["store"],
                item["sku"],
                item["current_price"],
                item.get("list_price"),
                1 if item.get("in_stock", True) else 0,
                now,
            ),
        )
        if commit:
            self.conn.commit()
        return is_new

    def was_anomaly_recently_recorded(
        self, store: str, sku: str, detected_price: float, hours: int = 24
    ) -> bool:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(microsecond=0).isoformat()
        row = self.conn.execute(
            """
            SELECT id FROM anomalies
            WHERE store = ? AND sku = ? AND ABS(detected_price - ?) < 0.01 AND detected_at >= ?
            LIMIT 1
            """,
            (store, sku, detected_price, cutoff),
        ).fetchone()
        return row is not None

    def insert_anomaly(self, anomaly: dict[str, Any]) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO anomalies (
                store, sku, title, category, detected_price, reference_price,
                discount_pct, math_score, math_reasons, url, image_url,
                ai_evaluated, ai_is_glitch, ai_confidence, ai_estimated_market_price,
                ai_reason, notified_at, evidence_dir, evidence_hash, detected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                anomaly["store"],
                anomaly["sku"],
                anomaly["title"],
                anomaly["category"],
                anomaly["detected_price"],
                anomaly.get("reference_price"),
                anomaly.get("discount_pct"),
                anomaly["math_score"],
                anomaly["math_reasons"],
                anomaly["url"],
                anomaly.get("image_url"),
                1 if anomaly.get("ai_evaluated") else 0,
                anomaly.get("ai_is_glitch"),
                anomaly.get("ai_confidence"),
                anomaly.get("ai_estimated_market_price"),
                anomaly.get("ai_reason"),
                anomaly.get("notified_at"),
                anomaly.get("evidence_dir"),
                anomaly.get("evidence_hash"),
                anomaly.get("detected_at", utc_now_iso()),
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_anomaly_ai_and_evidence(
        self,
        anomaly_id: int,
        ai_is_glitch: Optional[bool] = None,
        ai_confidence: Optional[int] = None,
        ai_estimated_market_price: Optional[float] = None,
        ai_reason: Optional[str] = None,
        notified_at: Optional[str] = None,
        evidence_dir: Optional[str] = None,
        evidence_hash: Optional[str] = None,
    ) -> None:
        self.conn.execute(
            """
            UPDATE anomalies
            SET ai_evaluated = 1,
                ai_is_glitch = COALESCE(?, ai_is_glitch),
                ai_confidence = COALESCE(?, ai_confidence),
                ai_estimated_market_price = COALESCE(?, ai_estimated_market_price),
                ai_reason = COALESCE(?, ai_reason),
                notified_at = COALESCE(?, notified_at),
                evidence_dir = COALESCE(?, evidence_dir),
                evidence_hash = COALESCE(?, evidence_hash)
            WHERE id = ?
            """,
            (
                None if ai_is_glitch is None else (1 if ai_is_glitch else 0),
                ai_confidence,
                ai_estimated_market_price,
                ai_reason,
                notified_at,
                evidence_dir,
                evidence_hash,
                anomaly_id,
            ),
        )
        self.conn.commit()

    def record_store_health(
        self,
        store: str,
        platform: str,
        endpoint: str,
        http_status: Optional[int],
        ok: bool,
        items_extracted: int,
        response_ms: int,
        error_message: Optional[str] = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO store_health (
                store, platform, endpoint, http_status, ok, items_extracted,
                response_ms, error_message, checked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                store,
                platform,
                endpoint,
                http_status,
                1 if ok else 0,
                items_extracted,
                response_ms,
                error_message,
                utc_now_iso(),
            ),
        )
        self.conn.commit()

    def flight_deal_exists(self, guid: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM flight_deals WHERE guid = ? LIMIT 1", (guid,)
        ).fetchone()
        return row is not None

    def insert_flight_deal(self, deal: dict[str, Any]) -> int:
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO flight_deals (
                source, guid, title, summary, url, origin_airports,
                published_at, ai_is_deal, ai_confidence, ai_reason,
                notified_at, scraped_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                deal["source"],
                deal["guid"],
                deal["title"],
                deal.get("summary"),
                deal["url"],
                deal.get("origin_airports"),
                deal.get("published_at"),
                deal.get("ai_is_deal"),
                deal.get("ai_confidence"),
                deal.get("ai_reason"),
                deal.get("notified_at"),
                deal.get("scraped_at", utc_now_iso()),
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def get_summary_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for table in ("products", "price_history", "anomalies", "store_health", "flight_deals"):
            row = self.conn.execute(f"SELECT COUNT(1) AS cnt FROM {table}").fetchone()
            out[table] = int(row["cnt"]) if row else 0
        return out

    def get_latest_store_health(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT sh.*
            FROM store_health sh
            INNER JOIN (
                SELECT store, MAX(id) AS max_id
                FROM store_health
                GROUP BY store
            ) latest ON sh.id = latest.max_id
            ORDER BY sh.platform, sh.store
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def get_sample_products(self, limit: int = 15) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT store, sku, title, category, current_price, list_price, currency, in_stock, url
            FROM products
            WHERE in_stock = 1
            ORDER BY current_price DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_recent_anomalies(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM anomalies ORDER BY detected_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_recent_flights(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM flight_deals ORDER BY scraped_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
