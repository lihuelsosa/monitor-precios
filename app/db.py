from __future__ import annotations

import json
import sqlite3
import statistics
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .analytics import compute_csi_present_value
from .models import AlertCandidate, ProductSnapshot
from .stores_catalog import DEFAULT_SETTINGS


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()
            self._run_migrations()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                product_key TEXT PRIMARY KEY,
                store_id TEXT NOT NULL,
                store_name TEXT NOT NULL,
                external_id TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                image_url TEXT DEFAULT '',
                category TEXT DEFAULT '',
                brand TEXT DEFAULT '',
                seller_name TEXT DEFAULT '',
                is_official_seller INTEGER DEFAULT 1,
                current_price REAL NOT NULL,
                previous_price REAL,
                list_price REAL,
                min_price REAL NOT NULL,
                max_price REAL NOT NULL,
                median_price REAL NOT NULL,
                list_discount_pct REAL DEFAULT 0,
                drop_from_median_pct REAL DEFAULT 0,
                in_stock INTEGER DEFAULT 1,
                stock_qty INTEGER,
                observations INTEGER DEFAULT 1,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                last_price_change_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_products_store ON products(store_id);
            CREATE INDEX IF NOT EXISTS idx_products_drop ON products(drop_from_median_pct DESC);
            CREATE INDEX IF NOT EXISTS idx_products_discount ON products(list_discount_pct DESC);
            CREATE INDEX IF NOT EXISTS idx_products_last_seen ON products(last_seen_at DESC);

            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_key TEXT NOT NULL,
                price REAL NOT NULL,
                list_price REAL,
                in_stock INTEGER NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_history_key_time ON price_history(product_key, recorded_at DESC);

            CREATE TABLE IF NOT EXISTS price_changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_key TEXT NOT NULL,
                store_id TEXT NOT NULL,
                store_name TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                image_url TEXT DEFAULT '',
                seller_name TEXT DEFAULT '',
                old_price REAL NOT NULL,
                new_price REAL NOT NULL,
                change_pct REAL NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_changes_recorded ON price_changes(id DESC);
            CREATE INDEX IF NOT EXISTS idx_changes_pct ON price_changes(change_pct ASC);

            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_key TEXT NOT NULL,
                store_id TEXT NOT NULL,
                store_name TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                image_url TEXT DEFAULT '',
                seller_name TEXT DEFAULT '',
                is_official_seller INTEGER DEFAULT 1,
                alert_type TEXT NOT NULL,
                severity TEXT NOT NULL,
                score INTEGER DEFAULT 50,
                price REAL NOT NULL,
                reference_price REAL NOT NULL,
                drop_pct REAL NOT NULL,
                reason TEXT NOT NULL,
                stock_qty INTEGER,
                rule_id INTEGER,
                acknowledged INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_alerts_key_type ON alerts(product_key, alert_type, created_at DESC);

            CREATE TABLE IF NOT EXISTS watch_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                rule_type TEXT NOT NULL DEFAULT 'keyword',
                keyword TEXT DEFAULT '',
                exclude_keywords TEXT DEFAULT '',
                target_url TEXT DEFAULT '',
                store_id TEXT DEFAULT '',
                max_price REAL,
                min_drop_pct REAL DEFAULT 25.0,
                enabled INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS scan_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                store_id TEXT NOT NULL,
                store_name TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                products_seen INTEGER DEFAULT 0,
                alerts_created INTEGER DEFAULT 0,
                error_message TEXT DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_scans_store ON scan_runs(store_id, id DESC);
            """
        )
        self._conn.commit()

    def _run_migrations(self) -> None:
        alert_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(alerts)").fetchall()
        }
        for col, ddl in (
            ("score", "INTEGER DEFAULT 50"),
            ("max_csi", "INTEGER DEFAULT 0"),
            ("csi_value", "REAL DEFAULT 0"),
            ("cart_url", "TEXT DEFAULT ''"),
            ("error_tag", "TEXT DEFAULT ''"),
            ("liquidity", "TEXT DEFAULT 'media'"),
            ("margin_ars", "REAL DEFAULT 0"),
        ):
            if col not in alert_cols:
                self._conn.execute(f"ALTER TABLE alerts ADD COLUMN {col} {ddl}")

        prod_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(products)").fetchall()
        }
        for col, ddl in (
            ("sku_id", "TEXT DEFAULT ''"),
            ("seller_id", "TEXT DEFAULT ''"),
            ("max_csi", "INTEGER DEFAULT 0"),
            ("csi_value", "REAL DEFAULT 0"),
            ("cart_url", "TEXT DEFAULT ''"),
            ("is_all_time_low", "INTEGER DEFAULT 0"),
            ("effective_price", "REAL DEFAULT 0"),
        ):
            if col not in prod_cols:
                self._conn.execute(f"ALTER TABLE products ADD COLUMN {col} {ddl}")

        rule_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(watch_rules)").fetchall()
        }
        if "max_price_usd" not in rule_cols:
            self._conn.execute("ALTER TABLE watch_rules ADD COLUMN max_price_usd REAL")

        scan_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(scan_runs)").fetchall()
        }
        if "duration_ms" not in scan_cols:
            self._conn.execute("ALTER TABLE scan_runs ADD COLUMN duration_ms INTEGER DEFAULT 0")
        self._conn.commit()

    # ---------- Settings ----------
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value_json FROM settings").fetchall()
        merged = json.loads(json.dumps(DEFAULT_SETTINGS))
        for row in rows:
            try:
                val = json.loads(row["value_json"])
            except json.JSONDecodeError:
                continue
            if row["key"] == "enabled_stores" and isinstance(val, dict):
                merged["enabled_stores"].update(val)
            else:
                merged[row["key"]] = val
        return merged

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        current = self.get_settings()
        with self._lock:
            for k, v in patch.items():
                if k not in DEFAULT_SETTINGS:
                    continue
                if k == "enabled_stores" and isinstance(v, dict):
                    merged_stores = dict(current.get("enabled_stores", {}))
                    merged_stores.update({str(sk): bool(sv) for sk, sv in v.items()})
                    v = merged_stores
                self._conn.execute(
                    "INSERT INTO settings (key, value_json) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                    (k, json.dumps(v, ensure_ascii=False)),
                )
            self._conn.commit()
        return self.get_settings()

    # ---------- Products & History ----------
    def get_product(self, product_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM products WHERE product_key = ?", (product_key,)
            ).fetchone()
            return dict(row) if row else None

    def list_all_in_stock_products(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT product_key, store_id, store_name, external_id, sku_id, seller_id, "
                "title, url, cart_url, image_url, category, brand, seller_name, is_official_seller, "
                "current_price, list_price, max_csi, csi_value, is_all_time_low, in_stock, stock_qty "
                "FROM products WHERE in_stock = 1 AND current_price > 0"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_recent_prices(self, product_key: str, limit: int = 20) -> list[float]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT price FROM price_history WHERE product_key = ? AND in_stock = 1 AND price > 0 "
                "ORDER BY id DESC LIMIT ?",
                (product_key, limit),
            ).fetchall()
            return [float(r["price"]) for r in rows]

    def upsert_product(
        self, snap: ProductSnapshot, *, csi_monthly_rate_pct: float = 2.5
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """Insert or update product snapshot and return (previous_record, updated_record)."""
        now = utcnow_iso()
        eff_price, _ = compute_csi_present_value(
            snap.price, int(snap.max_csi or 0), float(snap.csi_value or 0.0), csi_monthly_rate_pct
        )
        with self._lock:
            prev_row = self._conn.execute(
                "SELECT * FROM products WHERE product_key = ?", (snap.product_key,)
            ).fetchone()
            prev = dict(prev_row) if prev_row else None

            if prev is None:
                median_price = snap.price
                min_price = snap.price
                max_price = snap.price
                prev_price = None
                observations = 1
                first_seen = now
                last_price_change = now
                drop_from_median = 0.0

                sku_id = str(snap.raw_meta.get("sku_id") or "")
                seller_id = str(snap.raw_meta.get("seller_id") or "")
                self._conn.execute(
                    """
                    INSERT INTO products (
                        product_key, store_id, store_name, external_id, title, url, image_url,
                        category, brand, seller_name, is_official_seller, current_price,
                        previous_price, list_price, min_price, max_price, median_price,
                        list_discount_pct, drop_from_median_pct, in_stock, stock_qty,
                        observations, first_seen_at, last_seen_at, last_price_change_at,
                        sku_id, seller_id, max_csi, csi_value, cart_url, is_all_time_low, effective_price
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snap.product_key,
                        snap.store_id,
                        snap.store_name,
                        snap.external_id,
                        snap.title,
                        snap.url,
                        snap.image_url,
                        snap.category,
                        snap.brand,
                        snap.seller_name,
                        1 if snap.is_official_seller else 0,
                        snap.price,
                        prev_price,
                        snap.list_price,
                        min_price,
                        max_price,
                        median_price,
                        snap.list_discount_pct,
                        drop_from_median,
                        1 if snap.in_stock else 0,
                        snap.stock_qty,
                        observations,
                        first_seen,
                        now,
                        last_price_change,
                        sku_id,
                        seller_id,
                        int(snap.max_csi or 0),
                        float(snap.csi_value or 0.0),
                        snap.cart_url,
                        0,
                        eff_price,
                    ),
                )
                self._conn.execute(
                    "INSERT INTO price_history (product_key, price, list_price, in_stock, recorded_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (snap.product_key, snap.price, snap.list_price, 1 if snap.in_stock else 0, now),
                )
            else:
                old_price = float(prev["current_price"])
                old_stock = bool(prev["in_stock"])
                price_changed = abs(old_price - snap.price) >= 1.0
                stock_changed = old_stock != snap.in_stock

                recent_prices = self.get_recent_prices(snap.product_key, limit=20)
                if price_changed or stock_changed or not recent_prices:
                    self._conn.execute(
                        "INSERT INTO price_history (product_key, price, list_price, in_stock, recorded_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (snap.product_key, snap.price, snap.list_price, 1 if snap.in_stock else 0, now),
                    )

                # Record meaningful live price movements (>= 3%) for the live Changes Radar
                if price_changed and snap.in_stock and old_price > 0 and snap.price > 0:
                    change_pct = round(((snap.price - old_price) / old_price) * 100.0, 1)
                    if abs(change_pct) >= 3.0:
                        self._conn.execute(
                            """
                            INSERT INTO price_changes (
                                product_key, store_id, store_name, title, url, image_url,
                                seller_name, old_price, new_price, change_pct, recorded_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                snap.product_key,
                                snap.store_id,
                                snap.store_name,
                                snap.title,
                                snap.url,
                                snap.image_url or prev.get("image_url", ""),
                                snap.seller_name,
                                old_price,
                                snap.price,
                                change_pct,
                                now,
                            ),
                        )

                hist_for_median = recent_prices if recent_prices else [old_price]
                median_price = float(statistics.median(hist_for_median))
                drop_from_median = (
                    round((1.0 - snap.price / median_price) * 100.0, 1)
                    if median_price > snap.price > 0
                    else 0.0
                )

                new_min = min(float(prev["min_price"]), snap.price) if snap.price > 0 else float(prev["min_price"])
                new_max = max(float(prev["max_price"]), snap.price)
                observations = int(prev["observations"]) + 1
                prev_price = old_price if price_changed else prev["previous_price"]
                last_price_change = now if price_changed else prev["last_price_change_at"]

                sku_id = str(snap.raw_meta.get("sku_id") or prev.get("sku_id") or "")
                seller_id = str(snap.raw_meta.get("seller_id") or prev.get("seller_id") or "")
                is_atl = (
                    1
                    if (
                        snap.in_stock
                        and observations >= 3
                        and snap.price <= new_min + 1.0
                        and median_price > 0
                        and snap.price <= median_price * 0.92
                    )
                    else 0
                )
                self._conn.execute(
                    """
                    UPDATE products SET
                        title = ?,
                        url = ?,
                        image_url = CASE WHEN ? != '' THEN ? ELSE image_url END,
                        category = CASE WHEN ? != '' THEN ? ELSE category END,
                        brand = CASE WHEN ? != '' THEN ? ELSE brand END,
                        seller_name = ?,
                        is_official_seller = ?,
                        current_price = ?,
                        previous_price = ?,
                        list_price = ?,
                        min_price = ?,
                        max_price = ?,
                        median_price = ?,
                        list_discount_pct = ?,
                        drop_from_median_pct = ?,
                        in_stock = ?,
                        stock_qty = ?,
                        observations = ?,
                        last_seen_at = ?,
                        last_price_change_at = ?,
                        sku_id = ?,
                        seller_id = ?,
                        max_csi = ?,
                        csi_value = ?,
                        cart_url = ?,
                        is_all_time_low = ?,
                        effective_price = ?
                    WHERE product_key = ?
                    """,
                    (
                        snap.title,
                        snap.url,
                        snap.image_url,
                        snap.image_url,
                        snap.category,
                        snap.category,
                        snap.brand,
                        snap.brand,
                        snap.seller_name,
                        1 if snap.is_official_seller else 0,
                        snap.price,
                        prev_price,
                        snap.list_price,
                        new_min,
                        new_max,
                        median_price,
                        snap.list_discount_pct,
                        drop_from_median,
                        1 if snap.in_stock else 0,
                        snap.stock_qty,
                        observations,
                        now,
                        last_price_change,
                        sku_id,
                        seller_id,
                        int(snap.max_csi or 0),
                        float(snap.csi_value or 0.0),
                        snap.cart_url,
                        is_atl,
                        eff_price,
                        snap.product_key,
                    ),
                )

            self._conn.commit()
            updated_row = self._conn.execute(
                "SELECT * FROM products WHERE product_key = ?", (snap.product_key,)
            ).fetchone()
            return prev, dict(updated_row)

    def list_products(
        self,
        *,
        search: str = "",
        store_id: str = "",
        category_group: str = "",
        min_discount: float = 0.0,
        min_csi: int = 0,
        only_in_stock: bool = True,
        official_only: bool = False,
        only_all_time_low: bool = False,
        sort_by: str = "drop",
        limit: int = 120,
        offset: int = 0,
    ) -> dict[str, Any]:
        clauses = ["current_price > 0"]
        params: list[Any] = []

        if only_in_stock:
            clauses.append("in_stock = 1")
        if official_only:
            clauses.append("is_official_seller = 1")
        if only_all_time_low:
            clauses.append("is_all_time_low = 1")
        if min_csi > 0:
            clauses.append("max_csi >= ?")
            params.append(min_csi)
        if store_id:
            clauses.append("store_id = ?")
            params.append(store_id)
        if min_discount > 0:
            clauses.append("(list_discount_pct >= ? OR drop_from_median_pct >= ?)")
            params.extend([min_discount, min_discount])

        group_keywords: dict[str, list[str]] = {
            "tv": ["smart tv", "televisor", "oled", "qled", "nanocell"],
            "phone": ["celular", "smartphone", "galaxy", "iphone", "moto ", "motorola", "redmi"],
            "notebook": ["notebook", "macbook", "laptop"],
            "gpu": ["rtx", "radeon", "geforce", "placa de video"],
            "cpu": ["procesador", "ryzen", "core i5", "core i7", "core i9", "core ultra"],
            "monitor": ["monitor"],
            "console": ["playstation", "ps5", "nintendo switch", "xbox"],
            "audio": ["auricular", "parlante", "soundbar", "buds", "airpods", "headset"],
            "electro": ["heladera", "lavarropas", "aire acondicionado", "cafetera", "freidora", "microondas", "lavavajillas"],
        }
        if category_group in group_keywords:
            ors = []
            for kw in group_keywords[category_group]:
                ors.append("LOWER(title) LIKE ?")
                params.append(f"%{kw}%")
            clauses.append("(" + " OR ".join(ors) + ")")

        if search.strip():
            tokens = [t for t in search.strip().split() if t]
            for token in tokens:
                clauses.append(
                    "(LOWER(title) LIKE ? OR LOWER(brand) LIKE ? OR LOWER(category) LIKE ? OR LOWER(seller_name) LIKE ?)"
                )
                like = f"%{token.lower()}%"
                params.extend([like, like, like, like])

        where = " AND ".join(clauses)
        order_map = {
            "drop": "drop_from_median_pct DESC, list_discount_pct DESC, last_seen_at DESC",
            "discount": "list_discount_pct DESC, drop_from_median_pct DESC, current_price ASC",
            "csi": "max_csi DESC, current_price ASC",
            "effective_asc": "CASE WHEN effective_price > 0 THEN effective_price ELSE current_price END ASC",
            "price_asc": "current_price ASC",
            "price_desc": "current_price DESC",
            "recent": "last_price_change_at DESC, last_seen_at DESC",
        }
        order_sql = order_map.get(sort_by, order_map["drop"])

        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) AS c FROM products WHERE {where}", params
            ).fetchone()["c"]
            rows = self._conn.execute(
                f"SELECT * FROM products WHERE {where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return {"total": total, "items": [dict(r) for r in rows]}

    def list_all_time_lows(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM products WHERE is_all_time_low = 1 AND in_stock = 1 "
                "ORDER BY drop_from_median_pct DESC, last_price_change_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_product_history(self, product_key: str, limit: int = 120) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT price, list_price, in_stock, recorded_at FROM price_history "
                "WHERE product_key = ? ORDER BY id ASC LIMIT ?",
                (product_key, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_recent_changes(
        self,
        *,
        direction: str = "drop",
        store_id: str = "",
        min_pct: float = 3.0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if direction == "drop":
            clauses.append("change_pct <= ?")
            params.append(-abs(min_pct))
        elif direction == "rise":
            clauses.append("change_pct >= ?")
            params.append(abs(min_pct))
        else:
            clauses.append("ABS(change_pct) >= ?")
            params.append(abs(min_pct))
        if store_id:
            clauses.append("store_id = ?")
            params.append(store_id)
        where = " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM price_changes WHERE {where} ORDER BY id DESC LIMIT ?",
                [*params, limit],
            ).fetchall()
            return [dict(r) for r in rows]

    def prune_old_history(self, days: int = 30) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            cur1 = self._conn.execute("DELETE FROM price_history WHERE recorded_at < ?", (cutoff,))
            cur2 = self._conn.execute("DELETE FROM price_changes WHERE recorded_at < ?", (cutoff,))
            self._conn.execute(
                "DELETE FROM scan_runs WHERE id NOT IN (SELECT id FROM scan_runs ORDER BY id DESC LIMIT 1000)"
            )
            self._conn.commit()
            return int(cur1.rowcount + cur2.rowcount)

    # ---------- Alerts ----------
    def should_suppress_alert(
        self, product_key: str, alert_type: str, current_price: float, cooldown_hours: int
    ) -> bool:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=cooldown_hours)).isoformat(timespec="seconds")
        with self._lock:
            row = self._conn.execute(
                "SELECT price, created_at FROM alerts WHERE product_key = ? AND alert_type = ? "
                "ORDER BY id DESC LIMIT 1",
                (product_key, alert_type),
            ).fetchone()
            if not row:
                return False
            last_price = float(row["price"])
            last_time = str(row["created_at"])
            if current_price <= last_price * 0.95:
                return False
            if alert_type in ("list_discount", "market_outlier", "spec_outlier", "digit_error") and abs(current_price - last_price) < 1.0:
                return True
            return last_time >= cutoff

    def create_alert(self, cand: AlertCandidate) -> dict[str, Any]:
        now = utcnow_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO alerts (
                    product_key, store_id, store_name, title, url, image_url,
                    seller_name, is_official_seller, alert_type, severity, score,
                    price, reference_price, drop_pct, reason, max_csi, csi_value, cart_url,
                    error_tag, liquidity, margin_ars, stock_qty, rule_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cand.product_key,
                    cand.store_id,
                    cand.store_name,
                    cand.title,
                    cand.url,
                    cand.image_url,
                    cand.seller_name,
                    1 if cand.is_official_seller else 0,
                    cand.alert_type,
                    cand.severity,
                    int(cand.score),
                    cand.price,
                    cand.reference_price,
                    cand.drop_pct,
                    cand.reason,
                    int(cand.max_csi or 0),
                    float(cand.csi_value or 0.0),
                    cand.cart_url,
                    cand.error_tag,
                    cand.liquidity,
                    float(cand.margin_ars or 0.0),
                    cand.stock_qty,
                    cand.rule_id,
                    now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM alerts WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def list_alerts(
        self,
        *,
        only_unacked: bool = False,
        alert_type: str = "",
        store_id: str = "",
        sort_by: str = "recent",
        limit: int = 120,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if only_unacked:
            clauses.append("acknowledged = 0")
        if alert_type:
            clauses.append("alert_type = ?")
            params.append(alert_type)
        if store_id:
            clauses.append("store_id = ?")
            params.append(store_id)
        where = " AND ".join(clauses)
        order = "score DESC, id DESC" if sort_by == "score" else "id DESC"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM alerts WHERE {where} ORDER BY {order} LIMIT ?",
                [*params, limit],
            ).fetchall()
            return [dict(r) for r in rows]

    def ack_alert(self, alert_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
            self._conn.commit()

    def ack_all_alerts(self) -> None:
        with self._lock:
            self._conn.execute("UPDATE alerts SET acknowledged = 1 WHERE acknowledged = 0")
            self._conn.commit()

    # ---------- Watch Rules ----------
    def list_watch_rules(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM watch_rules ORDER BY id DESC").fetchall()
            return [dict(r) for r in rows]

    def create_watch_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO watch_rules (
                    name, rule_type, keyword, exclude_keywords, target_url,
                    store_id, max_price, max_price_usd, min_drop_pct, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["name"].strip(),
                    payload.get("rule_type", "keyword"),
                    payload.get("keyword", "").strip(),
                    payload.get("exclude_keywords", "").strip(),
                    payload.get("target_url", "").strip(),
                    payload.get("store_id", "").strip(),
                    payload.get("max_price"),
                    payload.get("max_price_usd"),
                    float(payload.get("min_drop_pct") or 25.0),
                    1 if payload.get("enabled", True) else 0,
                    now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM watch_rules WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def delete_watch_rule(self, rule_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM watch_rules WHERE id = ?", (rule_id,))
            self._conn.commit()

    def toggle_watch_rule(self, rule_id: int, enabled: bool) -> dict[str, Any] | None:
        with self._lock:
            self._conn.execute(
                "UPDATE watch_rules SET enabled = ? WHERE id = ?", (1 if enabled else 0, rule_id)
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM watch_rules WHERE id = ?", (rule_id,)).fetchone()
            return dict(row) if row else None

    # ---------- Scan Runs & Stats ----------
    def start_scan_run(self, store_id: str, store_name: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO scan_runs (store_id, store_name, started_at, status) VALUES (?, ?, ?, ?)",
                (store_id, store_name, utcnow_iso(), "running"),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def finish_scan_run(
        self,
        run_id: int,
        *,
        status: str,
        products_seen: int,
        alerts_created: int,
        duration_ms: int = 0,
        error_message: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE scan_runs
                SET finished_at = ?, status = ?, products_seen = ?, alerts_created = ?,
                    duration_ms = ?, error_message = ?
                WHERE id = ?
                """,
                (utcnow_iso(), status, products_seen, alerts_created, int(duration_ms), error_message[:500], run_id),
            )
            self._conn.commit()

    def get_dashboard_stats(self) -> dict[str, Any]:
        with self._lock:
            total_products = self._conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
            in_stock = self._conn.execute("SELECT COUNT(*) AS c FROM products WHERE in_stock = 1").fetchone()["c"]
            unacked_alerts = self._conn.execute(
                "SELECT COUNT(*) AS c FROM alerts WHERE acknowledged = 0"
            ).fetchone()["c"]
            critical_alerts = self._conn.execute(
                "SELECT COUNT(*) AS c FROM alerts WHERE acknowledged = 0 AND severity = 'critical'"
            ).fetchone()["c"]
            rules_count = self._conn.execute(
                "SELECT COUNT(*) AS c FROM watch_rules WHERE enabled = 1"
            ).fetchone()["c"]
            recent_drops = self._conn.execute(
                "SELECT COUNT(*) AS c FROM price_changes WHERE change_pct <= -5.0"
            ).fetchone()["c"]

            per_store = self._conn.execute(
                """
                SELECT store_id, COUNT(*) AS products_count,
                       SUM(CASE WHEN in_stock = 1 THEN 1 ELSE 0 END) AS in_stock_count,
                       MAX(last_seen_at) AS last_seen_at
                FROM products
                GROUP BY store_id
                """
            ).fetchall()

            last_scans = self._conn.execute(
                """
                SELECT s.* FROM scan_runs s
                INNER JOIN (
                    SELECT store_id, MAX(id) AS max_id FROM scan_runs GROUP BY store_id
                ) latest ON s.id = latest.max_id
                """
            ).fetchall()

        return {
            "total_products": total_products,
            "in_stock_products": in_stock,
            "unacked_alerts": unacked_alerts,
            "critical_alerts": critical_alerts,
            "active_rules": rules_count,
            "recent_drops": recent_drops,
            "store_counts": {r["store_id"]: dict(r) for r in per_store},
            "last_scans": {r["store_id"]: dict(r) for r in last_scans},
        }
