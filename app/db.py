from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .analytics import compute_csi_present_value
from .models import AlertCandidate, ProductSnapshot
from .stores_catalog import DEFAULT_SETTINGS


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_HISTORY_MIN_SEGMENT_SEC = 60.0
_HISTORY_GAP_CAP_SEC = 1800.0  # Cap active segment at last_seen_at if monitor was stopped >30m

_GROUP_KEYWORDS: dict[str, list[str]] = {
    "tv": ["smart tv", "televisor", "oled", "qled", "nanocell"],
    "phone": ["celular", "smartphone", "galaxy", "iphone", "moto ", "motorola", "redmi"],
    "notebook": ["notebook", "macbook", "laptop"],
    "gpu": ["rtx", "radeon", "geforce", "placa de video"],
    "cpu": ["procesador", "ryzen", "core i5", "core i7", "core i9", "core ultra"],
    "monitor": ["monitor"],
    "console": ["playstation", "ps5", "nintendo switch", "xbox"],
    "audio": ["auricular", "parlante", "soundbar", "buds", "airpods", "headset"],
    "electro": ["heladera", "lavarropas", "aire acondicionado", "cafetera", "freidora", "microondas", "lavavajillas"],
    "synth": [
        "sintetizador", "sinte ", "synth", "eurorack", "semimodular", "semi-modular",
        "sistemas modulares", "workstation", "vocoder",
        "minilogue", "monologue", "microfreak", "minifreak", "minibrute", "polybrute",
        "microkorg", "opsix", "wavestate", "modwave", "nts-1", "volca keys", "volca bass",
        "volca fm", "td-3", "behringer crave", "behringer neutron", "deepmind",
        "behringer model d", "moog model d", "behringer poly d", "behringer pro-1",
        "pro-800", "prophet", "subsequent", "grandmother", "matriarch", "mother-32",
        "hydrasynth", "digitone", "roland juno", "roland fantom", "xps-10", "xps-30",
        "jd-xi", "reface", "modx", "montage", "nord lead", "nord stage", "nord electro",
        "nord wave", "op-1",
    ],
    "drum_machine": [
        "caja de ritmo", "maquina de ritmo", "máquina de ritmo", "drum machine", "groovebox",
        "sampler", "secuenciador", "sequencer", "bateria electronica", "batería electrónica",
        "tr-8s", "tr-6s", "tr-08", "tr-09", "mc-101", "mc-707", "sp-404", "sh-4d",
        "volca drum", "volca beats", "volca sample", "volca kick", "electribe", "drumlogue",
        "rd-6", "rd-8", "rd-9", "drumbrute", "digitakt", "syntakt", "octatrack", "analog rytm",
        "mpc one", "mpc live", "mpc x", "mpc sample", "circuit rhythm", "circuit tracks",
        "ep-133", "po-33", "maschine", "perkons", "dfam",
    ],
    "midi_studio": [
        "controlador midi", "controladores midi", "teclado midi", "pad midi", "pads midi",
        "interfaz midi", "controlador dj", "controladora dj", "controladores dj", "equipos de dj",
        "mixer dj", "interfaz de audio", "placa de audio", "placas de audio", "monitor de estudio",
        "monitores de estudio", "keystep", "beatstep", "minilab", "keylab", "launchkey",
        "launchpad", "mpk mini", "apc mini", "ableton push", "scarlett", "universal audio volt",
        "volt 276", "volt 476", "audient", "ssl 2", "minifuse", "rokit", "ddj-", "xdj-",
        "traktor", "estudio de grabacion", "estudio de grabación", "producción electrónica",
        "instrumentos midi",
    ],
    "pedal": [
        "pedal", "pedalera", "multiefecto", "multi efecto", "stompbox", "overdrive",
        "distorsion", "distorsión", "distortion", "fuzz", "chorus", "flanger", "phaser",
        "tremolo", "vibrato", "octavador", "whammy", "wah", "cry baby", "crybaby",
        "looper", "reverb", "delay", "booster", "cab sim", "noise gate",
        "strymon", "bigsky", "bluesky", "timeline", "strymon mobius", "el capistan", "iridium",
        "hx stomp", "helix", "pod go", "quad cortex", "ampero", "big muff", "carbon copy",
        "tubescreamer", "hall of fame", "flashback", "ditto", "polytune", "sansamp",
        "dd-8", "dd-3", "rv-6", "rc-5", "rc-1", "ds-1", "sd-1", "bd-2", "mt-2", "mg-30", "gp-200",
    ],
    "tools": [
        "taladro", "atornillador", "amoladora", "sierra circular", "sierra caladora",
        "ingletadora", "rotomartillo", "lijadora", "fresadora", "hidrolavadora",
        "compresor", "soldadora", "motosierra", "electrosierra", "desmalezadora",
        "llave de impacto", "minitorno", "dremel", "dewalt", "makita", "milwaukee", "bosch",
    ],
    "printer3d": [
        "impresora 3d", "impresoras 3d", "bambu lab", "creality", "anycubic", "elegoo",
        "flashforge", "prusa", "artillery", "hellbot", "mingda",
    ],
    "lego": ["lego", "playmobil", "funko", "coleccionable", "juego de mesa"],
    "grill": [
        "parrilla", "kamado", "fogonero", "duomo", "tromen", "horno a leña", "horno a lena",
        "chulengo", "calefactor a leña", "calefactor a lena", "salamandra",
    ],
    "chair": [
        "silla ergonomica", "silla ergonómica", "silla gamer", "sillon gerencial",
        "sillón gerencial", "silla operativa", "erasmo", "standing desk", "escritorio elevable",
    ],
    "shoes": [
        "zapatilla", "zapatillas", "botin", "botines", "air force", "air max",
        "ultraboost", "pegasus", "nimbus", "kayano", "novablast", "superstar",
    ],
    "tire": [
        "neumatico", "neumático", "neumaticos", "neumáticos", "cubierta",
        "michelin", "bridgestone", "pirelli", "goodyear", "firestone", "hankook",
    ],
    "spirits": [
        "whisky", "whiskey", "scotch", "bourbon", "single malt", "johnnie walker",
        "chivas", "jack daniel", "jameson", "glenfiddich", "macallan", "malbec", "espumante",
    ],
    "watch": [
        "smartwatch", "reloj", "g-shock", "g shock", "casio", "seiko", "tissot",
        "citizen", "bulova", "hamilton", "garmin", "forerunner", "fenix", "instinct",
        "amazfit", "apple watch", "galaxy watch", "huawei watch",
    ],
    "camera": [
        "drone", "gopro", "insta360", "dji mini", "dji air", "osmo pocket", "osmo action",
        "canon eos", "sony alpha", "nikon z", "camara mirrorless", "cámara fotográfica",
        "lente sony", "proyector", "flash godox", "panel led", "ulanzi",
    ],
    "coffee": [
        "cafetera", "nespresso", "dolce gusto", "delonghi", "prima latte",
        "kitchenaid", "batidora planetaria", "aspiradora robot", "roborock", "roomba",
    ],
    "outdoor": [
        "bicicleta", "monopatin electrico", "monopatín eléctrico", "scooter", "ninebot",
        "segway", "termo stanley", "quencher", "conservadora", "camping", "carpa",
    ],
    "perfume": [
        "perfume", "eau de parfum", "eau de toilette", "edp", "edt", "fragancia",
        "dior", "chanel", "carolina herrera", "paco rabanne", "rabanne", "armani",
        "saint laurent", "ysl", "lancome", "lancôme", "versace", "jean paul gaultier",
        "givenchy", "gucci", "calvin klein", "hugo boss", "la roche", "cerave",
        "dermocosmetica", "dermocosmética", "crema facial", "serum", "maquillaje",
    ],
    "mattress": [
        "colchon", "colchón", "sommier", "box con cajones", "respaldo", "simmons",
        "la cardeuse", "cardeuse", "king size", "queen size",
    ],
    "home_decor": [
        "acolchado", "sabana", "sábana", "juego de sabanas", "toalla", "toallon",
        "toallón", "cortina", "vajilla", "cuchillo", "olla", "sarten", "sartén",
        "bateria de cocina", "pintura", "latex", "látex", "griferia", "grifería",
        "bacha", "ceramico", "cerámico", "porcelanato", "canasto", "organizador",
    ],
    "fashion": [
        "campera", "jean", "pantalon", "pantalón", "camisa", "remera", "buzo",
        "sweater", "vestido", "falda", "bota", "sandalia", "cartera", "billetera",
        "bikini", "bermuda", "chomba", "tapado", "saquito", "blusa", "levi's", "levis",
        "kosiuko", "paruolo", "sarkany", "tucci", "macowens", "rip curl", "legacy", "equus",
    ],
    "pets": [
        "alimento para perro", "alimento para gato", "perro adulto", "gato adulto",
        "royal canin", "pro plan", "excellent", "vitalcan", "eukanuba", "sieger",
        "piedritas", "rascador", "transportadora", "pipeta", "antiparasitario",
    ],
    "books": [
        "libro", "novela", "edicion", "edición", "editorial", "tapa blanda", "tapa dura",
        "diccionario", "atlas", "agenda 202", "cuaderno", "cambridge", "oxford", "student's book",
    ],
}

# Pre-ordered lookup for fast materialized category_group classification
_GROUP_ORDER: tuple[str, ...] = (
    "drum_machine", "synth", "midi_studio", "pedal", "printer3d", "lego", "grill",
    "chair", "tools", "tire", "spirits", "watch", "camera", "perfume", "mattress",
    "pets", "books", "shoes", "fashion", "home_decor", "coffee", "outdoor",
    "console", "gpu", "cpu", "notebook", "phone", "tablet", "tv", "monitor",
    "audio", "electro",
)


def classify_category_group(title: str, category: str = "") -> str:
    tl = (title or "").lower()
    cl = (category or "").lower()
    for grp in _GROUP_ORDER:
        kws = _GROUP_KEYWORDS.get(grp)
        if not kws:
            continue
        if grp in ("synth", "drum_machine", "midi_studio", "pedal"):
            if not any(kw in tl or kw in cl for kw in kws):
                continue
        else:
            if not any(kw in tl for kw in kws):
                continue
        if grp == "monitor" and ("estudio" in tl or "estudio" in cl):
            continue
        if grp == "pedal" and (
            any(bad in tl for bad in ("bombo", "sustain", "hi-hat", "hi hat", "peach fuzz", "celular", "smartphone", "cooler", "piano de mueble", "piano digital", "c/pedales"))
            or ("volante" in tl and "strymon" not in tl)
        ):
            continue
        if grp == "synth" and any(bad in tl for bad in ("software", "funda", "soporte", "fuente", "mouse", "mini pc", "nvidia")):
            continue
        if grp == "drum_machine" and any(bad in tl for bad in ("juego musical", "juguete")):
            continue
        if grp == "midi_studio" and any(bad in tl for bad in ("estabilizador", "fuente 650w", "80 plus")):
            continue
        return grp
    return ""


def _parse_iso_ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def compute_weighted_median(weighted_prices: list[tuple[float, float]]) -> float | None:
    """Compute time-weighted median from (price, duration_seconds) pairs."""
    valid: list[tuple[float, float]] = []
    for p, w in weighted_prices:
        fp = float(p)
        fw = float(w)
        if math.isfinite(fp) and math.isfinite(fw) and fp > 0 and fw > 0:
            valid.append((fp, fw))
    if not valid:
        return None
    valid.sort(key=lambda item: item[0])
    total_w = sum(w for _, w in valid)
    half = total_w * 0.5
    cum = 0.0
    for idx, (price, weight) in enumerate(valid):
        cum += weight
        if math.isclose(cum, half, rel_tol=1e-9, abs_tol=1e-9):
            if idx + 1 < len(valid):
                return (price + valid[idx + 1][0]) / 2.0
            return price
        if cum > half:
            return price
    return valid[-1][0]


def compute_history_stats(
    rows_asc: list[dict[str, Any]],
    *,
    now_iso: str,
    last_seen_iso: str | None = None,
    prev_in_stock: bool = True,
) -> dict[str, Any]:
    """Compute duration-weighted in-stock price statistics from chronological price_history rows."""
    now_ts = _parse_iso_ts(now_iso) or datetime.now(timezone.utc).timestamp()
    last_seen_ts = _parse_iso_ts(last_seen_iso)

    if not prev_in_stock and last_seen_ts is not None:
        active_end_ts = min(now_ts, last_seen_ts)
    elif last_seen_ts is not None and (now_ts - last_seen_ts) > _HISTORY_GAP_CAP_SEC:
        active_end_ts = last_seen_ts
    else:
        active_end_ts = now_ts

    weighted_in_stock: list[tuple[float, float]] = []
    last_in_stock_duration = 0.0
    total_in_stock_sec = 0.0

    n = len(rows_asc)
    for i, row in enumerate(rows_asc):
        price = float(row.get("price") or 0.0)
        in_stock = bool(row.get("in_stock", 0))
        if not in_stock or not math.isfinite(price) or price <= 0:
            continue

        stored_dur = row.get("duration_sec")
        is_last = i == n - 1

        if not is_last and stored_dur is not None and float(stored_dur) > 0:
            dur = max(_HISTORY_MIN_SEGMENT_SEC, float(stored_dur))
        elif is_last and stored_dur is not None and float(stored_dur) >= 0:
            # Incremental gap-safe duration: on >2h sleep gaps add 0.0 (never inflate brief spikes)
            extra = 0.0
            if prev_in_stock and last_seen_ts is not None:
                gap = max(0.0, now_ts - last_seen_ts)
                extra = gap if gap <= _HISTORY_GAP_CAP_SEC else 0.0
            dur = max(_HISTORY_MIN_SEGMENT_SEC, float(stored_dur) + extra)
        else:
            start_ts = _parse_iso_ts(row.get("recorded_at"))
            if start_ts is None:
                dur = _HISTORY_MIN_SEGMENT_SEC
            elif not is_last:
                next_ts = _parse_iso_ts(rows_asc[i + 1].get("recorded_at"))
                if next_ts is not None and next_ts >= start_ts:
                    dur = max(_HISTORY_MIN_SEGMENT_SEC, next_ts - start_ts)
                else:
                    dur = _HISTORY_MIN_SEGMENT_SEC
            else:
                end_ts = max(start_ts, active_end_ts)
                dur = max(_HISTORY_MIN_SEGMENT_SEC, end_ts - start_ts)

        weighted_in_stock.append((price, dur))
        total_in_stock_sec += dur
        if is_last:
            last_in_stock_duration = dur

    return {
        "median_price": compute_weighted_median(weighted_in_stock),
        "weighted_in_stock": weighted_in_stock,
        "total_in_stock_sec": total_in_stock_sec,
        "last_in_stock_duration": last_in_stock_duration,
    }


def _coerce_setting_value(key: str, val: Any, default_val: Any) -> Any:
    if key == "enabled_stores":
        return {str(k): bool(v) for k, v in val.items()} if isinstance(val, dict) else None
    if isinstance(default_val, bool):
        return bool(val) if isinstance(val, (bool, int)) else None
    if isinstance(default_val, int):
        try:
            iv = int(val)
            return iv if not isinstance(val, bool) else None
        except (TypeError, ValueError, OverflowError):
            return None
    if isinstance(default_val, float):
        try:
            fv = float(val)
            return fv if (not isinstance(val, bool) and math.isfinite(fv)) else None
        except (TypeError, ValueError, OverflowError):
            return None
    if isinstance(default_val, str):
        return str(val) if val is not None else None
    return val


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._is_memory = str(db_path) == ":memory:"
        if not self._is_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._read_local = threading.local()
        self._read_conns: set[sqlite3.Connection] = set()
        self._read_conns_lock = threading.Lock()
        self._settings_cache: dict[str, Any] | None = None
        self._stats_cache: tuple[float, dict[str, Any]] | None = None

        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=15000;")
            self._conn.execute("PRAGMA cache_size=-32000;")
            self._conn.execute("PRAGMA temp_store=MEMORY;")
            self._init_schema()
            self._run_migrations()

    def _get_read_conn(self) -> tuple[sqlite3.Connection, bool]:
        """Return (conn, needs_write_lock) — thread-local read-only WAL connection for real files."""
        if self._is_memory or not self.db_path.exists():
            return self._conn, True
        conn = getattr(self._read_local, "conn", None)
        if conn is not None:
            return conn, False
        uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON;")
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA cache_size=-16000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        self._read_local.conn = conn
        with self._read_conns_lock:
            self._read_conns.add(conn)
        return conn, False

    def close(self) -> None:
        with self._read_conns_lock:
            for rconn in list(self._read_conns):
                try:
                    rconn.close()
                except Exception:
                    pass
            self._read_conns.clear()
        with self._lock:
            if not self._is_memory:
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except Exception:
                    pass
            try:
                self._conn.close()
            except Exception:
                pass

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
                last_price_change_at TEXT NOT NULL,
                sku_id TEXT DEFAULT '',
                seller_id TEXT DEFAULT '',
                max_csi INTEGER DEFAULT 0,
                csi_value REAL DEFAULT 0,
                cart_url TEXT DEFAULT '',
                is_all_time_low INTEGER DEFAULT 0,
                effective_price REAL DEFAULT 0,
                ean TEXT DEFAULT '',
                currency TEXT DEFAULT 'ARS',
                category_group TEXT DEFAULT ''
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
                recorded_at TEXT NOT NULL,
                duration_sec REAL
            );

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
                created_at TEXT NOT NULL,
                max_csi INTEGER DEFAULT 0,
                csi_value REAL DEFAULT 0,
                cart_url TEXT DEFAULT '',
                error_tag TEXT DEFAULT '',
                liquidity TEXT DEFAULT 'media',
                fulfillment_tier TEXT DEFAULT 'media',
                margin_ars REAL DEFAULT 0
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
                max_price_usd REAL,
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
                error_message TEXT DEFAULT '',
                duration_ms INTEGER DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_scans_store ON scan_runs(store_id, id DESC);

            CREATE TABLE IF NOT EXISTS ignored_products (
                product_key TEXT PRIMARY KEY,
                store_name TEXT DEFAULT '',
                title TEXT DEFAULT '',
                reason TEXT DEFAULT 'Falso positivo',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS broadcast_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_id INTEGER NOT NULL,
                channel_kind TEXT NOT NULL,
                product_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                scheduled_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER DEFAULT 0,
                telegram_message_id INTEGER,
                error_message TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                sent_at TEXT,
                UNIQUE(alert_id, channel_kind)
            );

            CREATE INDEX IF NOT EXISTS idx_bqueue_due ON broadcast_queue(status, scheduled_at);
            CREATE INDEX IF NOT EXISTS idx_bqueue_sent ON broadcast_queue(channel_kind, status, sent_at DESC);

            CREATE TABLE IF NOT EXISTS subscribers (
                telegram_user_id TEXT PRIMARY KEY,
                username TEXT DEFAULT '',
                full_name TEXT DEFAULT '',
                plan TEXT DEFAULT 'vip_monthly',
                status TEXT NOT NULL DEFAULT 'active',
                payment_provider TEXT NOT NULL DEFAULT 'manual',
                payment_ref TEXT DEFAULT '',
                amount_paid REAL DEFAULT 0,
                currency TEXT DEFAULT 'ARS',
                started_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                invite_link TEXT DEFAULT '',
                notified_expiring INTEGER DEFAULT 0,
                notes TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_subscribers_status_exp ON subscribers(status, expires_at);

            CREATE TABLE IF NOT EXISTS payment_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL,
                payment_ref TEXT NOT NULL,
                telegram_user_id TEXT NOT NULL,
                amount REAL NOT NULL DEFAULT 0,
                currency TEXT NOT NULL DEFAULT 'ARS',
                days_granted INTEGER NOT NULL DEFAULT 30,
                raw_meta_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                UNIQUE(provider, payment_ref)
            );

            CREATE TABLE IF NOT EXISTS referrals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                referrer_user_id TEXT NOT NULL,
                referred_user_id TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                verified_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_user_id, status);

            CREATE TABLE IF NOT EXISTS bot_users (
                telegram_user_id TEXT PRIMARY KEY,
                username TEXT DEFAULT '',
                first_name TEXT DEFAULT '',
                last_name TEXT DEFAULT '',
                language_code TEXT DEFAULT '',
                is_bot INTEGER DEFAULT 0,
                first_source TEXT DEFAULT '',
                last_source TEXT DEFAULT '',
                free_channel_status TEXT DEFAULT '',
                vip_channel_status TEXT DEFAULT '',
                interactions INTEGER DEFAULT 0,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_bot_users_username ON bot_users(username COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_bot_users_last_seen ON bot_users(last_seen_at DESC);
            """
        )
        self._conn.commit()

    def _run_migrations(self) -> None:
        with self._conn:
            alert_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(alerts)").fetchall()}
            for col, ddl in (
                ("score", "INTEGER DEFAULT 50"),
                ("max_csi", "INTEGER DEFAULT 0"),
                ("csi_value", "REAL DEFAULT 0"),
                ("cart_url", "TEXT DEFAULT ''"),
                ("error_tag", "TEXT DEFAULT ''"),
                ("liquidity", "TEXT DEFAULT 'media'"),
                ("fulfillment_tier", "TEXT DEFAULT 'media'"),
                ("margin_ars", "REAL DEFAULT 0"),
            ):
                if col not in alert_cols:
                    self._conn.execute(f"ALTER TABLE alerts ADD COLUMN {col} {ddl}")

            prod_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(products)").fetchall()}
            added_cat_group = False
            for col, ddl in (
                ("sku_id", "TEXT DEFAULT ''"),
                ("seller_id", "TEXT DEFAULT ''"),
                ("max_csi", "INTEGER DEFAULT 0"),
                ("csi_value", "REAL DEFAULT 0"),
                ("cart_url", "TEXT DEFAULT ''"),
                ("is_all_time_low", "INTEGER DEFAULT 0"),
                ("effective_price", "REAL DEFAULT 0"),
                ("ean", "TEXT DEFAULT ''"),
                ("currency", "TEXT DEFAULT 'ARS'"),
                ("category_group", "TEXT DEFAULT ''"),
            ):
                if col not in prod_cols:
                    self._conn.execute(f"ALTER TABLE products ADD COLUMN {col} {ddl}")
                    if col == "category_group":
                        added_cat_group = True

            rule_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(watch_rules)").fetchall()}
            if "max_price_usd" not in rule_cols:
                self._conn.execute("ALTER TABLE watch_rules ADD COLUMN max_price_usd REAL")

            scan_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(scan_runs)").fetchall()}
            if "duration_ms" not in scan_cols:
                self._conn.execute("ALTER TABLE scan_runs ADD COLUMN duration_ms INTEGER DEFAULT 0")

            hist_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(price_history)").fetchall()}
            if "duration_sec" not in hist_cols:
                self._conn.execute("ALTER TABLE price_history ADD COLUMN duration_sec REAL")

            # Drop dead/redundant indexes that bloat DB & slow writes
            self._conn.execute("DROP INDEX IF EXISTS idx_history_key_time")
            self._conn.execute("DROP INDEX IF EXISTS idx_changes_recorded")

            # Add optimized / partial / composite indexes
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_products_ean ON products(ean)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_products_cat_group ON products(category_group, in_stock)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_instock_drop "
                "ON products(drop_from_median_pct DESC, list_discount_pct DESC, last_seen_at DESC) "
                "WHERE in_stock = 1 AND current_price > 0"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_atl "
                "ON products(drop_from_median_pct DESC, last_price_change_at DESC) "
                "WHERE is_all_time_low = 1 AND in_stock = 1"
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_history_key_id ON price_history(product_key, id DESC)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_history_recorded ON price_history(recorded_at)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_changes_recorded_at ON price_changes(recorded_at)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_changes_store_id ON price_changes(store_id, id DESC)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_key_type_id ON alerts(product_key, alert_type, id DESC)"
            )

            if added_cat_group:
                rows = self._conn.execute("SELECT product_key, title, category FROM products").fetchall()
                updates = []
                for r in rows:
                    grp = classify_category_group(r["title"], r["category"])
                    if grp:
                        updates.append((grp, r["product_key"]))
                if updates:
                    self._conn.executemany("UPDATE products SET category_group = ? WHERE product_key = ?", updates)

    # ---------- Settings ----------
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            if self._settings_cache is not None:
                return json.loads(json.dumps(self._settings_cache))
            rows = self._conn.execute("SELECT key, value_json FROM settings").fetchall()
            merged = json.loads(json.dumps(DEFAULT_SETTINGS))
            for row in rows:
                key = row["key"]
                try:
                    val = json.loads(row["value_json"])
                except json.JSONDecodeError:
                    continue
                if key == "enabled_stores":
                    if isinstance(val, dict):
                        merged["enabled_stores"].update({str(k): bool(v) for k, v in val.items()})
                elif key in DEFAULT_SETTINGS:
                    coerced = _coerce_setting_value(key, val, DEFAULT_SETTINGS[key])
                    if coerced is not None:
                        merged[key] = coerced
                else:
                    merged[key] = val
            self._settings_cache = merged
            return json.loads(json.dumps(merged))

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.get_settings()
            with self._conn:
                for k, v in patch.items():
                    if k not in DEFAULT_SETTINGS:
                        continue
                    if k == "enabled_stores":
                        if not isinstance(v, dict):
                            continue
                        merged_stores = dict(current.get("enabled_stores", {}))
                        merged_stores.update({str(sk): bool(sv) for sk, sv in v.items()})
                        v = merged_stores
                    else:
                        coerced = _coerce_setting_value(k, v, DEFAULT_SETTINGS[k])
                        if coerced is None:
                            continue
                        v = coerced
                    self._conn.execute(
                        "INSERT INTO settings (key, value_json) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                        (k, json.dumps(v, ensure_ascii=False)),
                    )
            self._settings_cache = None
            return self.get_settings()

    def save_kv_internal(self, key: str, value: Any) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO settings (key, value_json) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                    (key, json.dumps(value, ensure_ascii=False)),
                )
            self._settings_cache = None

    def load_kv_internal(self, key: str) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return None
            try:
                return json.loads(row["value_json"])
            except json.JSONDecodeError:
                return None

    # ---------- Products & History ----------
    def get_product(self, product_key: str) -> dict[str, Any] | None:
        conn, lock_needed = self._get_read_conn()
        if lock_needed:
            with self._lock:
                row = conn.execute("SELECT * FROM products WHERE product_key = ?", (product_key,)).fetchone()
                return dict(row) if row else None
        row = conn.execute("SELECT * FROM products WHERE product_key = ?", (product_key,)).fetchone()
        return dict(row) if row else None

    def list_all_in_stock_products(self, *, include_ignored: bool = False) -> list[dict[str, Any]]:
        ignore_sql = "" if include_ignored else " AND product_key NOT IN (SELECT product_key FROM ignored_products)"
        sql = (
            "SELECT product_key, store_id, store_name, external_id, sku_id, seller_id, ean, "
            "title, url, cart_url, image_url, category, brand, seller_name, is_official_seller, "
            "current_price, list_price, median_price, drop_from_median_pct, effective_price, "
            "max_csi, csi_value, is_all_time_low, in_stock, stock_qty, currency, category_group "
            f"FROM products WHERE in_stock = 1 AND current_price > 0{ignore_sql}"
        )
        conn, lock_needed = self._get_read_conn()
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql).fetchall()]
        return [dict(r) for r in conn.execute(sql).fetchall()]

    def mark_unseen_store_products_out_of_stock(
        self, store_id: str, seen_keys: set[str], *, min_seen_ratio: float = 0.70
    ) -> int:
        """Mark previously in-stock store SKUs as out of stock if missing from a healthy full scan."""
        if not seen_keys:
            return 0
        with self._lock:
            rows = self._conn.execute(
                "SELECT product_key, current_price FROM products WHERE store_id = ? AND in_stock = 1",
                (store_id,),
            ).fetchall()
            if not rows:
                return 0
            current_map = {str(r["product_key"]): float(r["current_price"] or 0.0) for r in rows}
            min_required = max(10, int(len(current_map) * min_seen_ratio))
            if len(seen_keys) < min_required:
                return 0
            missing = [pk for pk in current_map if pk not in seen_keys]
            if not missing:
                return 0
            now = utcnow_iso()
            with self._conn:
                for i in range(0, len(missing), 400):
                    chunk = missing[i : i + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    self._conn.execute(
                        f"UPDATE products SET in_stock = 0, stock_qty = 0, is_all_time_low = 0, last_seen_at = ? "
                        f"WHERE product_key IN ({placeholders})",
                        [now, *chunk],
                    )
            self._stats_cache = None
            return len(missing)

    def get_recent_prices(self, product_key: str, limit: int = 20) -> list[float]:
        conn, lock_needed = self._get_read_conn()
        sql = (
            "SELECT price FROM price_history WHERE product_key = ? AND in_stock = 1 AND price > 0 "
            "ORDER BY id DESC LIMIT ?"
        )
        if lock_needed:
            with self._lock:
                return [float(r["price"]) for r in conn.execute(sql, (product_key, limit)).fetchall()]
        return [float(r["price"]) for r in conn.execute(sql, (product_key, limit)).fetchall()]

    def get_recent_history_rows(self, product_key: str, limit: int = 80) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, price, in_stock, recorded_at, duration_sec FROM price_history "
                "WHERE product_key = ? ORDER BY id DESC LIMIT ?",
                (product_key, limit),
            ).fetchall()
            rows_asc = [dict(r) for r in reversed(rows)]
            if rows_asc and not any(r["in_stock"] and float(r["price"] or 0.0) > 0 for r in rows_asc):
                in_stock_rows = self._conn.execute(
                    "SELECT id, price, in_stock, recorded_at, duration_sec FROM price_history "
                    "WHERE product_key = ? AND in_stock = 1 AND price > 0 ORDER BY id DESC LIMIT 20",
                    (product_key,),
                ).fetchall()
                if in_stock_rows:
                    existing_ids = {r["id"] for r in rows_asc}
                    extra = [dict(r) for r in reversed(in_stock_rows) if r["id"] not in existing_ids]
                    rows_asc = extra + rows_asc
            return rows_asc

    def recalculate_time_weighted_medians(self, product_keys: list[str] | None = None) -> int:
        """Recompute time-weighted median_price, drop_from_median_pct and is_all_time_low in chunks."""
        now = utcnow_iso()
        updated_count = 0
        with self._lock:
            if product_keys is None:
                rows = self._conn.execute(
                    "SELECT product_key, current_price, min_price, median_price, drop_from_median_pct, "
                    "is_all_time_low, in_stock, observations, last_seen_at "
                    "FROM products WHERE product_key IN ("
                    "  SELECT product_key FROM price_history GROUP BY product_key HAVING COUNT(*) >= 2"
                    ")"
                ).fetchall()
            else:
                if not product_keys:
                    return 0
                rows = []
                for i in range(0, len(product_keys), 400):
                    chunk = product_keys[i : i + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    rows.extend(
                        self._conn.execute(
                            "SELECT product_key, current_price, min_price, median_price, drop_from_median_pct, "
                            "is_all_time_low, in_stock, observations, last_seen_at "
                            f"FROM products WHERE product_key IN ({placeholders})",
                            chunk,
                        ).fetchall()
                    )

            for i in range(0, len(rows), 250):
                batch = rows[i : i + 250]
                with self._conn:
                    for row in batch:
                        pk = str(row["product_key"])
                        curr = float(row["current_price"] or 0.0)
                        min_p = float(row["min_price"] or 0.0)
                        in_stock = bool(row["in_stock"])
                        obs = int(row["observations"] or 1)
                        hist_rows = self.get_recent_history_rows(pk, limit=80)
                        stats = compute_history_stats(
                            hist_rows,
                            now_iso=now,
                            last_seen_iso=row["last_seen_at"],
                            prev_in_stock=in_stock,
                        )
                        new_median = stats["median_price"]
                        if new_median is None or new_median <= 0:
                            continue
                        drop_pct = (
                            round((1.0 - curr / new_median) * 100.0, 1)
                            if in_stock and new_median > curr > 0
                            else 0.0
                        )
                        is_atl = (
                            1
                            if (
                                in_stock
                                and obs >= 3
                                and curr > 0
                                and curr <= min_p + 1.0
                                and curr <= new_median * 0.92
                            )
                            else 0
                        )
                        if (
                            abs(new_median - float(row["median_price"] or 0.0)) >= 0.5
                            or abs(drop_pct - float(row["drop_from_median_pct"] or 0.0)) >= 0.1
                            or is_atl != int(row["is_all_time_low"] or 0)
                        ):
                            self._conn.execute(
                                "UPDATE products SET median_price = ?, drop_from_median_pct = ?, is_all_time_low = ? "
                                "WHERE product_key = ?",
                                (new_median, drop_pct, is_atl, pk),
                            )
                            updated_count += 1
        return updated_count

    def _upsert_one_locked(
        self,
        snap: ProductSnapshot,
        prev: dict[str, Any] | None,
        *,
        now: str,
        now_ts: float,
        csi_monthly_rate_pct: float,
    ) -> tuple[dict[str, Any] | None, dict[str, Any], bool]:
        """Execute single upsert inside an active write transaction. Returns (prev, updated, state_changed)."""
        eff_price, _ = compute_csi_present_value(
            snap.price, int(snap.max_csi or 0), float(snap.csi_value or 0.0), csi_monthly_rate_pct
        )
        cat_group = classify_category_group(snap.title, snap.category)
        currency_val = str(snap.currency or "ARS").upper()
        in_stock_int = 1 if snap.in_stock else 0
        is_off_int = 1 if snap.is_official_seller else 0
        sku_id_new = str(snap.raw_meta.get("sku_id") or "")
        seller_id_new = str(snap.raw_meta.get("seller_id") or "")
        list_disc = snap.list_discount_pct

        if prev is None:
            self._conn.execute(
                """
                INSERT INTO products (
                    product_key, store_id, store_name, external_id, title, url, image_url,
                    category, brand, seller_name, is_official_seller, current_price,
                    previous_price, list_price, min_price, max_price, median_price,
                    list_discount_pct, drop_from_median_pct, in_stock, stock_qty,
                    observations, first_seen_at, last_seen_at, last_price_change_at,
                    sku_id, seller_id, max_csi, csi_value, cart_url, is_all_time_low,
                    effective_price, ean, currency, category_group
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snap.product_key, snap.store_id, snap.store_name, snap.external_id,
                    snap.title, snap.url, snap.image_url, snap.category, snap.brand,
                    snap.seller_name, is_off_int, snap.price, None, snap.list_price,
                    snap.price, snap.price, snap.price, list_disc, 0.0,
                    in_stock_int, snap.stock_qty, 1, now, now, now,
                    sku_id_new, seller_id_new, int(snap.max_csi or 0),
                    float(snap.csi_value or 0.0), snap.cart_url, 0,
                    eff_price, snap.ean or "", currency_val, cat_group,
                ),
            )
            self._conn.execute(
                "INSERT INTO price_history (product_key, price, list_price, in_stock, recorded_at, duration_sec) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (snap.product_key, snap.price, snap.list_price, in_stock_int, now, 0.0),
            )
            updated_dict: dict[str, Any] = {
                "product_key": snap.product_key, "store_id": snap.store_id, "store_name": snap.store_name,
                "external_id": snap.external_id, "title": snap.title, "url": snap.url,
                "image_url": snap.image_url, "category": snap.category, "brand": snap.brand,
                "seller_name": snap.seller_name, "is_official_seller": is_off_int,
                "current_price": snap.price, "previous_price": None, "list_price": snap.list_price,
                "min_price": snap.price, "max_price": snap.price, "median_price": snap.price,
                "list_discount_pct": list_disc, "drop_from_median_pct": 0.0,
                "in_stock": in_stock_int, "stock_qty": snap.stock_qty, "observations": 1,
                "first_seen_at": now, "last_seen_at": now, "last_price_change_at": now,
                "sku_id": sku_id_new, "seller_id": seller_id_new,
                "max_csi": int(snap.max_csi or 0), "csi_value": float(snap.csi_value or 0.0),
                "cart_url": snap.cart_url, "is_all_time_low": 0, "effective_price": eff_price,
                "ean": snap.ean or "", "currency": currency_val, "category_group": cat_group,
                "_hist_weighted": [], "_prev_held_sec": 0.0, "_total_in_stock_sec": 0.0,
            }
            return None, updated_dict, True

        old_price = float(prev["current_price"])
        old_stock = bool(prev["in_stock"])
        price_changed = abs(old_price - snap.price) >= 1.0
        stock_changed = old_stock != snap.in_stock
        last_seen_ts = _parse_iso_ts(prev.get("last_seen_at"))
        gap_sec = max(0.0, now_ts - last_seen_ts) if last_seen_ts is not None else 0.0
        close_extra = gap_sec if gap_sec <= _HISTORY_GAP_CAP_SEC else 0.0

        # Fast-path unchanged SKUs: skip 80-row history scan & full 30-col rewrite!
        if not price_changed and not stock_changed:
            observations = int(prev["observations"]) + 1
            sku_id = sku_id_new or str(prev.get("sku_id") or "")
            seller_id = seller_id_new or str(prev.get("seller_id") or "")
            ean_val = str(snap.ean or prev.get("ean") or "")
            median_price = float(prev["median_price"])
            drop_from_median = float(prev["drop_from_median_pct"] or 0.0)
            is_atl = int(prev.get("is_all_time_low") or 0)
            img_final = snap.image_url or str(prev.get("image_url") or "")
            cat_final = snap.category or str(prev.get("category") or "")
            brand_final = snap.brand or str(prev.get("brand") or "")

            self._conn.execute(
                """
                UPDATE products SET
                    title = ?, url = ?, image_url = ?, category = ?, brand = ?,
                    seller_name = ?, is_official_seller = ?, list_price = ?,
                    list_discount_pct = ?, stock_qty = ?, observations = ?,
                    last_seen_at = ?, sku_id = ?, seller_id = ?, max_csi = ?,
                    csi_value = ?, cart_url = ?, effective_price = ?, ean = ?,
                    currency = ?, category_group = ?
                WHERE product_key = ?
                """,
                (
                    snap.title, snap.url, img_final, cat_final, brand_final,
                    snap.seller_name, is_off_int, snap.list_price,
                    list_disc, snap.stock_qty, observations,
                    now, sku_id, seller_id, int(snap.max_csi or 0),
                    float(snap.csi_value or 0.0), snap.cart_url, eff_price, ean_val,
                    currency_val, cat_group, snap.product_key,
                ),
            )
            # Price & stock are confirmed STILL active right now, so accumulate full elapsed time
            if gap_sec > 0:
                prev_lpc_ts = _parse_iso_ts(prev.get("last_price_change_at"))
                legacy_base = (
                    max(0.0, last_seen_ts - prev_lpc_ts)
                    if (last_seen_ts is not None and prev_lpc_ts is not None)
                    else 0.0
                )
                self._conn.execute(
                    "UPDATE price_history SET duration_sec = ROUND(COALESCE(duration_sec, ?) + ?, 1) "
                    "WHERE id = (SELECT id FROM price_history WHERE product_key = ? ORDER BY id DESC LIMIT 1)",
                    (legacy_base, gap_sec, snap.product_key),
                )

            updated_dict = dict(prev)
            updated_dict.update(
                {
                    "title": snap.title, "url": snap.url, "image_url": img_final,
                    "category": cat_final, "brand": brand_final, "seller_name": snap.seller_name,
                    "is_official_seller": is_off_int, "list_price": snap.list_price,
                    "list_discount_pct": list_disc, "stock_qty": snap.stock_qty,
                    "observations": observations, "last_seen_at": now,
                    "sku_id": sku_id, "seller_id": seller_id, "max_csi": int(snap.max_csi or 0),
                    "csi_value": float(snap.csi_value or 0.0), "cart_url": snap.cart_url,
                    "effective_price": eff_price, "ean": ean_val,
                    "currency": currency_val, "category_group": cat_group,
                    "median_price": median_price, "drop_from_median_pct": drop_from_median,
                    "is_all_time_low": is_atl,
                    "_hist_weighted": [], "_prev_held_sec": 0.0, "_total_in_stock_sec": 0.0,
                }
            )
            return prev, updated_dict, False

        # Transition path (price or stock changed): compute full time-weighted stats
        history_rows = self.get_recent_history_rows(snap.product_key, limit=80)
        hist_stats = compute_history_stats(
            history_rows,
            now_iso=now,
            last_seen_iso=prev.get("last_seen_at"),
            prev_in_stock=old_stock,
        )

        # Dedup strictly against the ACTUAL latest history row (kills mark_unseen 46.6% duplicate bug!)
        should_insert_hist = True
        if history_rows:
            last_hist = history_rows[-1]
            same_as_last = (
                abs(float(last_hist.get("price") or 0.0) - snap.price) < 1.0
                and bool(last_hist.get("in_stock")) == snap.in_stock
            )
            if old_stock and last_hist.get("duration_sec") is None:
                last_start = _parse_iso_ts(last_hist.get("recorded_at"))
                if last_seen_ts is not None and gap_sec > _HISTORY_GAP_CAP_SEC:
                    seg_end = last_seen_ts
                else:
                    seg_end = now_ts
                closed_dur = max(_HISTORY_MIN_SEGMENT_SEC, seg_end - last_start) if last_start else _HISTORY_MIN_SEGMENT_SEC
                self._conn.execute(
                    "UPDATE price_history SET duration_sec = ? WHERE id = ? AND duration_sec IS NULL",
                    (round(closed_dur, 1), int(last_hist["id"])),
                )
            elif old_stock and last_hist.get("duration_sec") is not None:
                self._conn.execute(
                    "UPDATE price_history SET duration_sec = ROUND(MAX(?, duration_sec + ?), 1) WHERE id = ?",
                    (_HISTORY_MIN_SEGMENT_SEC, close_extra, int(last_hist["id"])),
                )
            if same_as_last:
                should_insert_hist = False

        if should_insert_hist:
            self._conn.execute(
                "INSERT INTO price_history (product_key, price, list_price, in_stock, recorded_at, duration_sec) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (snap.product_key, snap.price, snap.list_price, in_stock_int, now, 0.0),
            )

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
                        snap.product_key, snap.store_id, snap.store_name, snap.title,
                        snap.url, snap.image_url or prev.get("image_url", ""),
                        snap.seller_name, old_price, snap.price, change_pct, now,
                    ),
                )

        if hist_stats["median_price"] is not None:
            median_price = float(hist_stats["median_price"])
        elif old_stock and old_price > 0:
            median_price = old_price
        elif snap.in_stock and snap.price > 0:
            median_price = snap.price
        else:
            median_price = float(prev["median_price"])

        drop_from_median = (
            round((1.0 - snap.price / median_price) * 100.0, 1)
            if snap.in_stock and median_price > snap.price > 0
            else 0.0
        )

        # Only update min_price when actually IN STOCK so OOS $1 placeholders never poison min_price
        new_min = (
            min(float(prev["min_price"]), snap.price)
            if (snap.in_stock and snap.price > 0)
            else float(prev["min_price"])
        )
        new_max = max(float(prev["max_price"]), snap.price)
        observations = int(prev["observations"]) + 1
        prev_price = old_price if price_changed else prev["previous_price"]
        last_price_change = now if price_changed else prev["last_price_change_at"]

        sku_id = sku_id_new or str(prev.get("sku_id") or "")
        seller_id = seller_id_new or str(prev.get("seller_id") or "")
        ean_val = str(snap.ean or prev.get("ean") or "")
        img_final = snap.image_url or str(prev.get("image_url") or "")
        cat_final = snap.category or str(prev.get("category") or "")
        brand_final = snap.brand or str(prev.get("brand") or "")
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
                title = ?, url = ?, image_url = ?, category = ?, brand = ?,
                seller_name = ?, is_official_seller = ?, current_price = ?,
                previous_price = ?, list_price = ?, min_price = ?, max_price = ?,
                median_price = ?, list_discount_pct = ?, drop_from_median_pct = ?,
                in_stock = ?, stock_qty = ?, observations = ?, last_seen_at = ?,
                last_price_change_at = ?, sku_id = ?, seller_id = ?, max_csi = ?,
                csi_value = ?, cart_url = ?, is_all_time_low = ?, effective_price = ?,
                ean = ?, currency = ?, category_group = ?
            WHERE product_key = ?
            """,
            (
                snap.title, snap.url, img_final, cat_final, brand_final,
                snap.seller_name, is_off_int, snap.price, prev_price, snap.list_price,
                new_min, new_max, median_price, list_disc, drop_from_median,
                in_stock_int, snap.stock_qty, observations, now, last_price_change,
                sku_id, seller_id, int(snap.max_csi or 0), float(snap.csi_value or 0.0),
                snap.cart_url, is_atl, eff_price, ean_val, currency_val, cat_group,
                snap.product_key,
            ),
        )

        updated_dict = dict(prev)
        updated_dict.update(
            {
                "title": snap.title, "url": snap.url, "image_url": img_final,
                "category": cat_final, "brand": brand_final, "seller_name": snap.seller_name,
                "is_official_seller": is_off_int, "current_price": snap.price,
                "previous_price": prev_price, "list_price": snap.list_price,
                "min_price": new_min, "max_price": new_max, "median_price": median_price,
                "list_discount_pct": list_disc, "drop_from_median_pct": drop_from_median,
                "in_stock": in_stock_int, "stock_qty": snap.stock_qty,
                "observations": observations, "last_seen_at": now,
                "last_price_change_at": last_price_change,
                "sku_id": sku_id, "seller_id": seller_id,
                "max_csi": int(snap.max_csi or 0), "csi_value": float(snap.csi_value or 0.0),
                "cart_url": snap.cart_url, "is_all_time_low": is_atl,
                "effective_price": eff_price, "ean": ean_val,
                "currency": currency_val, "category_group": cat_group,
                "_hist_weighted": hist_stats["weighted_in_stock"],
                "_prev_held_sec": hist_stats["last_in_stock_duration"],
                "_total_in_stock_sec": hist_stats["total_in_stock_sec"],
            }
        )
        return prev, updated_dict, True

    def upsert_product(
        self, snap: ProductSnapshot, *, csi_monthly_rate_pct: float = 2.5
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """Insert or update product snapshot and return (previous_record, updated_record)."""
        now = utcnow_iso()
        now_ts = _parse_iso_ts(now) or datetime.now(timezone.utc).timestamp()
        with self._lock:
            prev_row = self._conn.execute(
                "SELECT * FROM products WHERE product_key = ?", (snap.product_key,)
            ).fetchone()
            prev = dict(prev_row) if prev_row else None
            with self._conn:
                prev_out, updated, changed = self._upsert_one_locked(
                    snap, prev, now=now, now_ts=now_ts, csi_monthly_rate_pct=csi_monthly_rate_pct
                )
            if changed:
                self._stats_cache = None
            return prev_out, updated

    def upsert_products_batch(
        self,
        snaps: list[ProductSnapshot],
        *,
        csi_monthly_rate_pct: float = 2.5,
        chunk_size: int = 250,
    ) -> tuple[list[tuple[ProductSnapshot, dict[str, Any] | None, dict[str, Any]]], int]:
        """Batch-upsert snapshots in chunked transactions. Returns (results, state_changes_count)."""
        if not snaps:
            return [], 0
        now = utcnow_iso()
        now_ts = _parse_iso_ts(now) or datetime.now(timezone.utc).timestamp()
        results: list[tuple[ProductSnapshot, dict[str, Any] | None, dict[str, Any]]] = []
        changes = 0

        for i in range(0, len(snaps), chunk_size):
            chunk = snaps[i : i + chunk_size]
            keys = list({s.product_key for s in chunk})
            with self._lock:
                prev_map: dict[str, dict[str, Any]] = {}
                for j in range(0, len(keys), 400):
                    ksub = keys[j : j + 400]
                    ph = ",".join("?" for _ in ksub)
                    for r in self._conn.execute(f"SELECT * FROM products WHERE product_key IN ({ph})", ksub).fetchall():
                        prev_map[str(r["product_key"])] = dict(r)
                with self._conn:
                    for snap in chunk:
                        prev = prev_map.get(snap.product_key)
                        prev_out, updated, changed = self._upsert_one_locked(
                            snap, prev, now=now, now_ts=now_ts, csi_monthly_rate_pct=csi_monthly_rate_pct
                        )
                        prev_map[snap.product_key] = {k: v for k, v in updated.items() if not k.startswith("_")}
                        results.append((snap, prev_out, updated))
                        if changed:
                            changes += 1
        if changes:
            self._stats_cache = None
        return results, changes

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
            params.append(int(min_csi))
        if store_id:
            clauses.append("store_id = ?")
            params.append(store_id)
        if min_discount > 0:
            clauses.append("(list_discount_pct >= ? OR drop_from_median_pct >= ?)")
            params.extend([float(min_discount), float(min_discount)])
        if category_group in _GROUP_KEYWORDS:
            clauses.append("category_group = ?")
            params.append(category_group)

        clean_search = (search or "").strip()[:120]
        if clean_search:
            tokens = [t for t in clean_search.split() if t][:8]
            for token in tokens:
                clauses.append(
                    "(LOWER(title) LIKE ? OR LOWER(brand) LIKE ? OR LOWER(category) LIKE ? OR LOWER(seller_name) LIKE ?)"
                )
                like = f"%{token.lower()}%"
                params.extend([like, like, like, like])

        safe_limit = max(1, min(int(limit), 2500))
        safe_offset = max(0, min(int(offset), 10_000))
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

        conn, lock_needed = self._get_read_conn()
        if lock_needed:
            with self._lock:
                total = conn.execute(f"SELECT COUNT(*) AS c FROM products WHERE {where}", params).fetchone()["c"]
                rows = conn.execute(
                    f"SELECT * FROM products WHERE {where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                    [*params, safe_limit, safe_offset],
                ).fetchall()
        else:
            total = conn.execute(f"SELECT COUNT(*) AS c FROM products WHERE {where}", params).fetchone()["c"]
            rows = conn.execute(
                f"SELECT * FROM products WHERE {where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                [*params, safe_limit, safe_offset],
            ).fetchall()
        return {"total": total, "items": [dict(r) for r in rows]}

    def list_all_time_lows(self, limit: int = 40) -> list[dict[str, Any]]:
        conn, lock_needed = self._get_read_conn()
        sql = (
            "SELECT * FROM products WHERE is_all_time_low = 1 AND in_stock = 1 "
            "AND product_key NOT IN (SELECT product_key FROM ignored_products) "
            "ORDER BY drop_from_median_pct DESC, last_price_change_at DESC LIMIT ?"
        )
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, (limit,)).fetchall()]
        return [dict(r) for r in conn.execute(sql, (limit,)).fetchall()]

    def get_product_history(self, product_key: str, limit: int = 120) -> list[dict[str, Any]]:
        """Return the MOST RECENT `limit` history rows ordered chronologically (oldest -> newest)."""
        safe_limit = max(1, min(int(limit), 500))
        sql = (
            "SELECT price, list_price, in_stock, recorded_at FROM ("
            "  SELECT id, price, list_price, in_stock, recorded_at "
            "  FROM price_history WHERE product_key = ? ORDER BY id DESC LIMIT ?"
            ") ORDER BY id ASC"
        )
        conn, lock_needed = self._get_read_conn()
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, (product_key, safe_limit)).fetchall()]
        return [dict(r) for r in conn.execute(sql, (product_key, safe_limit)).fetchall()]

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
        safe_limit = max(1, min(int(limit), 500))
        sql = f"SELECT * FROM price_changes WHERE {where} ORDER BY id DESC LIMIT ?"
        conn, lock_needed = self._get_read_conn()
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, [*params, safe_limit]).fetchall()]
        return [dict(r) for r in conn.execute(sql, [*params, safe_limit]).fetchall()]

    def compact_duplicate_history(self, batch_size: int = 10000) -> int:
        """Losslessly remove consecutive identical (price, in_stock) rows in price_history, merging duration_sec."""
        deleted_total = 0
        with self._lock:
            keys = [
                str(r[0])
                for r in self._conn.execute(
                    "SELECT product_key FROM price_history GROUP BY product_key HAVING COUNT(*) > 1"
                ).fetchall()
            ]
            to_delete: list[int] = []
            to_update: list[tuple[float, int]] = []

            for pk in keys:
                rows = self._conn.execute(
                    "SELECT id, price, in_stock, duration_sec FROM price_history "
                    "WHERE product_key = ? ORDER BY id ASC",
                    (pk,),
                ).fetchall()
                if len(rows) <= 1:
                    continue
                keep_id = int(rows[0]["id"])
                keep_price = float(rows[0]["price"] or 0.0)
                keep_stock = int(rows[0]["in_stock"])
                keep_dur = float(rows[0]["duration_sec"] or 0.0)
                dur_changed = False

                for r in rows[1:]:
                    rid = int(r["id"])
                    rp = float(r["price"] or 0.0)
                    rs = int(r["in_stock"])
                    rd = float(r["duration_sec"] or 0.0)
                    if abs(rp - keep_price) < 1.0 and rs == keep_stock:
                        to_delete.append(rid)
                        if rd > 0:
                            keep_dur += rd
                            dur_changed = True
                    else:
                        if dur_changed:
                            to_update.append((round(keep_dur, 1), keep_id))
                        keep_id, keep_price, keep_stock, keep_dur = rid, rp, rs, rd
                        dur_changed = False
                if dur_changed:
                    to_update.append((round(keep_dur, 1), keep_id))

                if len(to_delete) >= batch_size:
                    with self._conn:
                        if to_update:
                            self._conn.executemany(
                                "UPDATE price_history SET duration_sec = ? WHERE id = ?", to_update
                            )
                        for i in range(0, len(to_delete), 500):
                            chunk = to_delete[i : i + 500]
                            ph = ",".join("?" for _ in chunk)
                            self._conn.execute(f"DELETE FROM price_history WHERE id IN ({ph})", chunk)
                    deleted_total += len(to_delete)
                    to_delete.clear()
                    to_update.clear()

            if to_delete or to_update:
                with self._conn:
                    if to_update:
                        self._conn.executemany(
                            "UPDATE price_history SET duration_sec = ? WHERE id = ?", to_update
                        )
                    for i in range(0, len(to_delete), 500):
                        chunk = to_delete[i : i + 500]
                        ph = ",".join("?" for _ in chunk)
                        self._conn.execute(f"DELETE FROM price_history WHERE id IN ({ph})", chunk)
                deleted_total += len(to_delete)
        return deleted_total

    def prune_old_history(self, days: int = 30, *, batch_size: int = 5000) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        stale_oos_cutoff = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(timespec="seconds")
        total_deleted = 0

        with self._lock:
            # Always keep the latest row per product_key so stable products don't lose their baseline
            while True:
                with self._conn:
                    cur = self._conn.execute(
                        "DELETE FROM price_history WHERE id IN ("
                        "  SELECT h.id FROM price_history h "
                        "  LEFT JOIN (SELECT product_key, MAX(id) AS max_id FROM price_history GROUP BY product_key) m "
                        "    ON h.product_key = m.product_key "
                        "  WHERE h.recorded_at < ? AND h.id != COALESCE(m.max_id, -1) "
                        "  LIMIT ?"
                        ")",
                        (cutoff, batch_size),
                    )
                deleted = int(cur.rowcount or 0)
                total_deleted += deleted
                if deleted < batch_size:
                    break

            while True:
                with self._conn:
                    cur2 = self._conn.execute(
                        "DELETE FROM price_changes WHERE id IN ("
                        "  SELECT id FROM price_changes WHERE recorded_at < ? LIMIT ?"
                        ")",
                        (cutoff, batch_size),
                    )
                deleted2 = int(cur2.rowcount or 0)
                total_deleted += deleted2
                if deleted2 < batch_size:
                    break

            with self._conn:
                self._conn.execute(
                    "DELETE FROM scan_runs WHERE id NOT IN (SELECT id FROM scan_runs ORDER BY id DESC LIMIT 1000)"
                )
                self._conn.execute(
                    "DELETE FROM products WHERE in_stock = 0 AND last_seen_at < ? "
                    "AND product_key NOT IN (SELECT product_key FROM ignored_products)",
                    (stale_oos_cutoff,),
                )
            if not self._is_memory:
                try:
                    self._conn.execute("PRAGMA incremental_vacuum(2000);")
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    self._conn.execute("PRAGMA optimize;")
                except Exception:
                    pass
        self._stats_cache = None
        return total_deleted

    # ---------- Ignored Products (Persistent False-Positive Blacklist) ----------
    def is_ignored(self, product_key: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM ignored_products WHERE product_key = ?", (product_key,)
            ).fetchone()
            return row is not None

    def ignore_product(
        self, product_key: str, *, title: str = "", store_name: str = "", reason: str = "Falso positivo"
    ) -> dict[str, Any]:
        now = utcnow_iso()
        with self._lock:
            with self._conn:
                if not title or not store_name:
                    prod = self._conn.execute(
                        "SELECT title, store_name FROM products WHERE product_key = ?", (product_key,)
                    ).fetchone()
                    if prod:
                        title = title or str(prod["title"] or "")
                        store_name = store_name or str(prod["store_name"] or "")
                self._conn.execute(
                    """
                    INSERT INTO ignored_products (product_key, store_name, title, reason, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(product_key) DO UPDATE SET
                        reason = excluded.reason,
                        created_at = excluded.created_at
                    """,
                    (product_key, store_name, title or product_key, reason or "Falso positivo", now),
                )
                self._conn.execute(
                    "UPDATE alerts SET acknowledged = 1 WHERE product_key = ?", (product_key,)
                )
            row = self._conn.execute(
                "SELECT * FROM ignored_products WHERE product_key = ?", (product_key,)
            ).fetchone()
            self._stats_cache = None
            return dict(row)

    def unignore_product(self, product_key: str) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM ignored_products WHERE product_key = ?", (product_key,))
            self._stats_cache = None
            return (cur.rowcount or 0) > 0

    def list_ignored_products(self, limit: int = 500) -> list[dict[str, Any]]:
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT * FROM ignored_products ORDER BY created_at DESC LIMIT ?"
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, (limit,)).fetchall()]
        return [dict(r) for r in conn.execute(sql, (limit,)).fetchall()]

    # ---------- Alerts ----------
    def _should_suppress_locked(
        self, product_key: str, alert_type: str, current_price: float, cooldown_hours: int
    ) -> bool:
        if self._conn.execute("SELECT 1 FROM ignored_products WHERE product_key = ?", (product_key,)).fetchone():
            return True
        safe_cd = max(0, min(int(cooldown_hours), 720))
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=safe_cd)).isoformat(timespec="seconds")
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
        # Suppress unchanged-price re-alerts across ALL automated alert types (incl. historical_drop & price_error!)
        if (
            alert_type in ("list_discount", "market_outlier", "spec_outlier", "digit_error", "csi_deal", "historical_drop", "price_error")
            and abs(current_price - last_price) < 1.0
        ):
            return True
        return last_time >= cutoff

    def should_suppress_alert(
        self, product_key: str, alert_type: str, current_price: float, cooldown_hours: int
    ) -> bool:
        with self._lock:
            return self._should_suppress_locked(product_key, alert_type, current_price, cooldown_hours)

    def _insert_alert_locked(self, cand: AlertCandidate, now: str) -> dict[str, Any]:
        cur = self._conn.execute(
            """
            INSERT INTO alerts (
                product_key, store_id, store_name, title, url, image_url,
                seller_name, is_official_seller, alert_type, severity, score,
                price, reference_price, drop_pct, reason, max_csi, csi_value, cart_url,
                error_tag, liquidity, fulfillment_tier, margin_ars, stock_qty, rule_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cand.product_key, cand.store_id, cand.store_name, cand.title, cand.url,
                cand.image_url, cand.seller_name, 1 if cand.is_official_seller else 0,
                cand.alert_type, cand.severity, int(cand.score), cand.price,
                cand.reference_price, cand.drop_pct, cand.reason, int(cand.max_csi or 0),
                float(cand.csi_value or 0.0), cand.cart_url, cand.error_tag, cand.liquidity,
                cand.fulfillment_tier or "media", float(cand.margin_ars or 0.0),
                cand.stock_qty, cand.rule_id, now,
            ),
        )
        row = self._conn.execute("SELECT * FROM alerts WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def create_alert(self, cand: AlertCandidate) -> dict[str, Any]:
        now = utcnow_iso()
        with self._lock:
            with self._conn:
                record = self._insert_alert_locked(cand, now)
            self._stats_cache = None
            return record

    def create_alert_if_not_suppressed(
        self, cand: AlertCandidate, cooldown_hours: int
    ) -> dict[str, Any] | None:
        now = utcnow_iso()
        with self._lock:
            if self._should_suppress_locked(cand.product_key, cand.alert_type, cand.price, cooldown_hours):
                return None
            with self._conn:
                record = self._insert_alert_locked(cand, now)
            self._stats_cache = None
            return record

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
        safe_limit = max(1, min(int(limit), 500))
        sql = f"SELECT * FROM alerts WHERE {where} ORDER BY {order} LIMIT ?"
        conn, lock_needed = self._get_read_conn()
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, [*params, safe_limit]).fetchall()]
        return [dict(r) for r in conn.execute(sql, [*params, safe_limit]).fetchall()]

    def ack_alert(self, alert_id: int) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
            self._stats_cache = None
            return (cur.rowcount or 0) > 0

    def ack_all_alerts(self) -> int:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("UPDATE alerts SET acknowledged = 1 WHERE acknowledged = 0")
            self._stats_cache = None
            return int(cur.rowcount or 0)

    def delete_alert(self, alert_id: int) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM alerts WHERE id = ?", (alert_id,))
            self._stats_cache = None
            return (cur.rowcount or 0) > 0

    def list_alerts_since(
        self,
        since_iso: str,
        *,
        min_score: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        sql = (
            "SELECT * FROM alerts "
            "WHERE created_at >= ? AND alert_type != 'watchlist_hit' AND score >= ? "
            "ORDER BY score DESC, drop_pct DESC, id DESC LIMIT ?"
        )
        params = (str(since_iso), int(min_score), safe_limit)
        conn, lock_needed = self._get_read_conn()
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, params).fetchall()]
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    # ---------- Watch Rules ----------
    def list_watch_rules(self) -> list[dict[str, Any]]:
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT * FROM watch_rules ORDER BY id DESC"
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql).fetchall()]
        return [dict(r) for r in conn.execute(sql).fetchall()]

    def create_watch_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    """
                    INSERT INTO watch_rules (
                        name, rule_type, keyword, exclude_keywords, target_url,
                        store_id, max_price, max_price_usd, min_drop_pct, enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(payload["name"]).strip(),
                        str(payload.get("rule_type") or "keyword"),
                        str(payload.get("keyword") or "").strip(),
                        str(payload.get("exclude_keywords") or "").strip(),
                        str(payload.get("target_url") or "").strip(),
                        str(payload.get("store_id") or "").strip(),
                        payload.get("max_price"),
                        payload.get("max_price_usd"),
                        float(payload.get("min_drop_pct") or 25.0),
                        1 if payload.get("enabled", True) else 0,
                        now,
                    ),
                )
            row = self._conn.execute("SELECT * FROM watch_rules WHERE id = ?", (cur.lastrowid,)).fetchone()
            self._stats_cache = None
            return dict(row)

    def create_watch_rules_batch(self, payloads: list[dict[str, Any]]) -> int:
        if not payloads:
            return 0
        now = utcnow_iso()
        with self._lock:
            with self._conn:
                for payload in payloads:
                    self._conn.execute(
                        """
                        INSERT INTO watch_rules (
                            name, rule_type, keyword, exclude_keywords, target_url,
                            store_id, max_price, max_price_usd, min_drop_pct, enabled, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(payload["name"]).strip(),
                            str(payload.get("rule_type") or "keyword"),
                            str(payload.get("keyword") or "").strip(),
                            str(payload.get("exclude_keywords") or "").strip(),
                            str(payload.get("target_url") or "").strip(),
                            str(payload.get("store_id") or "").strip(),
                            payload.get("max_price"),
                            payload.get("max_price_usd"),
                            float(payload.get("min_drop_pct") or 25.0),
                            1 if payload.get("enabled", True) else 0,
                            now,
                        ),
                    )
            self._stats_cache = None
        return len(payloads)

    def delete_watch_rule(self, rule_id: int) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM watch_rules WHERE id = ?", (rule_id,))
            self._stats_cache = None
            return (cur.rowcount or 0) > 0

    def toggle_watch_rule(self, rule_id: int, enabled: bool) -> dict[str, Any] | None:
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "UPDATE watch_rules SET enabled = ? WHERE id = ?", (1 if enabled else 0, rule_id)
                )
            row = self._conn.execute("SELECT * FROM watch_rules WHERE id = ?", (rule_id,)).fetchone()
            self._stats_cache = None
            return dict(row) if row else None

    # ---------- Scan Runs & Stats ----------
    def mark_aborted_scan_runs(self) -> int:
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "UPDATE scan_runs SET status = 'aborted', finished_at = ?, "
                    "error_message = 'Interrumpido por reinicio' WHERE status = 'running'",
                    (utcnow_iso(),),
                )
            return int(cur.rowcount or 0)

    def start_scan_run(self, store_id: str, store_name: str) -> int:
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO scan_runs (store_id, store_name, started_at, status) VALUES (?, ?, ?, ?)",
                    (store_id, store_name, utcnow_iso(), "running"),
                )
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
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE scan_runs
                    SET finished_at = ?, status = ?, products_seen = ?, alerts_created = ?,
                        duration_ms = ?, error_message = ?
                    WHERE id = ?
                    """,
                    (utcnow_iso(), status, products_seen, alerts_created, int(duration_ms), error_message[:500], run_id),
                )

    def get_dashboard_stats(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._stats_cache is not None and (now - self._stats_cache[0]) < 5.0:
            return self._stats_cache[1]

        cutoff_24h = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
        conn, lock_needed = self._get_read_conn()

        def _query() -> dict[str, Any]:
            # Single pass over products table via GROUP BY store_id (replaces 4 separate full scans!)
            per_store_rows = conn.execute(
                """
                SELECT store_id,
                       COUNT(*) AS products_count,
                       SUM(CASE WHEN in_stock = 1 THEN 1 ELSE 0 END) AS in_stock_count,
                       SUM(CASE WHEN in_stock = 1 AND ean != '' THEN 1 ELSE 0 END) AS ean_count,
                       MAX(last_seen_at) AS last_seen_at
                FROM products
                GROUP BY store_id
                """
            ).fetchall()
            total_products = 0
            in_stock = 0
            ean_products = 0
            store_counts: dict[str, dict[str, Any]] = {}
            for r in per_store_rows:
                d = dict(r)
                total_products += int(d["products_count"] or 0)
                in_stock += int(d["in_stock_count"] or 0)
                ean_products += int(d["ean_count"] or 0)
                store_counts[d["store_id"]] = d

            unacked_alerts = conn.execute("SELECT COUNT(*) AS c FROM alerts WHERE acknowledged = 0").fetchone()["c"]
            critical_alerts = conn.execute(
                "SELECT COUNT(*) AS c FROM alerts WHERE acknowledged = 0 AND severity = 'critical'"
            ).fetchone()["c"]
            rules_count = conn.execute("SELECT COUNT(*) AS c FROM watch_rules WHERE enabled = 1").fetchone()["c"]
            recent_drops = conn.execute(
                "SELECT COUNT(*) AS c FROM price_changes WHERE change_pct <= -5.0 AND recorded_at >= ?",
                (cutoff_24h,),
            ).fetchone()["c"]
            ignored_count = conn.execute("SELECT COUNT(*) AS c FROM ignored_products").fetchone()["c"]
            last_scans = conn.execute(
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
                "ean_products": ean_products,
                "ignored_count": ignored_count,
                "store_counts": store_counts,
                "last_scans": {r["store_id"]: dict(r) for r in last_scans},
            }

        if lock_needed:
            with self._lock:
                res = _query()
        else:
            res = _query()
        self._stats_cache = (now, res)
        return res

    # ---------- Telegram Monetization: Alerts, Broadcast Queue & Subscribers ----------
    def get_alert(self, alert_id: int) -> dict[str, Any] | None:
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT * FROM alerts WHERE id = ?"
        if lock_needed:
            with self._lock:
                row = conn.execute(sql, (int(alert_id),)).fetchone()
                return dict(row) if row else None
        row = conn.execute(sql, (int(alert_id),)).fetchone()
        return dict(row) if row else None

    def enqueue_broadcast(
        self,
        alert_id: int,
        channel_kind: str,
        product_key: str,
        payload_dict: dict[str, Any],
        scheduled_at: str,
    ) -> dict[str, Any] | None:
        now = utcnow_iso()
        payload_json = json.dumps(payload_dict, ensure_ascii=False)
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO broadcast_queue (
                        alert_id, channel_kind, product_key, payload_json,
                        scheduled_at, status, attempts, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending', 0, ?)
                    """,
                    (int(alert_id), str(channel_kind), str(product_key), payload_json, str(scheduled_at), now),
                )
                if not cur.rowcount:
                    return None
                row = self._conn.execute(
                    "SELECT * FROM broadcast_queue WHERE id = ?", (int(cur.lastrowid),)
                ).fetchone()
                return dict(row) if row else None

    def list_due_broadcasts(self, now_iso: str, limit: int = 20) -> list[dict[str, Any]]:
        conn, lock_needed = self._get_read_conn()
        sql = (
            "SELECT * FROM broadcast_queue WHERE status = 'pending' AND scheduled_at <= ? "
            "ORDER BY scheduled_at ASC, id ASC LIMIT ?"
        )
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, (str(now_iso), int(limit))).fetchall()]
        return [dict(r) for r in conn.execute(sql, (str(now_iso), int(limit))).fetchall()]

    def mark_broadcast_status(
        self,
        queue_id: int,
        status: str,
        *,
        message_id: int | None = None,
        error_message: str = "",
        increment_attempts: bool = True,
    ) -> None:
        now = utcnow_iso()
        sent_at = now if status == "sent" else None
        inc = 1 if increment_attempts else 0
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE broadcast_queue
                    SET status = ?,
                        attempts = attempts + ?,
                        telegram_message_id = COALESCE(?, telegram_message_id),
                        error_message = ?,
                        sent_at = COALESCE(?, sent_at)
                    WHERE id = ?
                    """,
                    (str(status), inc, message_id, str(error_message)[:500], sent_at, int(queue_id)),
                )

    def reschedule_broadcast_now(self, queue_id: int, now_iso: str) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "UPDATE broadcast_queue SET scheduled_at = ? WHERE id = ? AND status = 'pending'",
                    (str(now_iso), int(queue_id)),
                )
            return bool(cur.rowcount)

    def cancel_broadcast(self, queue_id: int) -> bool:
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "UPDATE broadcast_queue SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                    (int(queue_id),),
                )
            return bool(cur.rowcount)

    def count_sent_broadcasts_since(self, channel_kind: str, since_iso: str) -> int:
        conn, lock_needed = self._get_read_conn()
        sql = (
            "SELECT COUNT(*) AS c FROM broadcast_queue "
            "WHERE channel_kind = ? AND status = 'sent' AND sent_at >= ?"
        )
        if lock_needed:
            with self._lock:
                return int(conn.execute(sql, (str(channel_kind), str(since_iso))).fetchone()["c"] or 0)
        return int(conn.execute(sql, (str(channel_kind), str(since_iso))).fetchone()["c"] or 0)

    def list_broadcast_queue(self, limit: int = 80, channel_kind: str = "") -> list[dict[str, Any]]:
        conn, lock_needed = self._get_read_conn()
        if channel_kind:
            sql = "SELECT * FROM broadcast_queue WHERE channel_kind = ? ORDER BY id DESC LIMIT ?"
            params: tuple[Any, ...] = (str(channel_kind), int(limit))
        else:
            sql = "SELECT * FROM broadcast_queue ORDER BY id DESC LIMIT ?"
            params = (int(limit),)
        if lock_needed:
            with self._lock:
                rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        else:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        for r in rows:
            try:
                p = json.loads(r.get("payload_json") or "{}")
            except json.JSONDecodeError:
                p = {}
            alert_p = p.get("alert") if isinstance(p, dict) else {}
            if not isinstance(alert_p, dict):
                alert_p = {}
            r["title"] = str(alert_p.get("title") or "")
            r["store_name"] = str(alert_p.get("store_name") or "")
            r["score"] = int(alert_p.get("score") or 0)
            r["drop_pct"] = float(alert_p.get("drop_pct") or 0.0)
            r["price"] = float(alert_p.get("price") or 0.0)
        return rows

    def has_payment_event(self, provider: str, payment_ref: str) -> bool:
        if not payment_ref:
            return False
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT 1 FROM payment_events WHERE provider = ? AND payment_ref = ? LIMIT 1"
        if lock_needed:
            with self._lock:
                return conn.execute(sql, (str(provider), str(payment_ref))).fetchone() is not None
        return conn.execute(sql, (str(provider), str(payment_ref))).fetchone() is not None

    def upsert_subscriber_grant(
        self,
        telegram_user_id: str,
        *,
        days: int,
        payment_provider: str,
        payment_ref: str = "",
        amount_paid: float = 0.0,
        currency: str = "ARS",
        username: str = "",
        full_name: str = "",
        invite_link: str = "",
        notes: str = "",
        raw_meta: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        uid = str(telegram_user_id).strip()
        grant_days = max(1, int(days))
        provider = str(payment_provider or "manual").strip()
        ref = str(payment_ref or "").strip()
        curr = str(currency or "ARS").strip().upper()
        amt = float(amount_paid or 0.0)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")
        meta_json = json.dumps(raw_meta or {}, ensure_ascii=False)

        with self._lock:
            with self._conn:
                if ref:
                    cur = self._conn.execute(
                        """
                        INSERT OR IGNORE INTO payment_events (
                            provider, payment_ref, telegram_user_id, amount, currency,
                            days_granted, raw_meta_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (provider, ref, uid, amt, curr, grant_days, meta_json, now_iso),
                    )
                    if not cur.rowcount:
                        existing = self._conn.execute(
                            "SELECT * FROM subscribers WHERE telegram_user_id = ?", (uid,)
                        ).fetchone()
                        return (dict(existing) if existing else {"telegram_user_id": uid}), False
                else:
                    synth_ref = f"manual:{uid}:{int(now_dt.timestamp() * 1000)}"
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO payment_events (
                            provider, payment_ref, telegram_user_id, amount, currency,
                            days_granted, raw_meta_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (provider, synth_ref, uid, amt, curr, grant_days, meta_json, now_iso),
                    )

                existing_row = self._conn.execute(
                    "SELECT * FROM subscribers WHERE telegram_user_id = ?", (uid,)
                ).fetchone()

                base_dt = now_dt
                started_at = now_iso
                final_username = str(username or "").strip().lstrip("@")
                final_full_name = str(full_name or "").strip()
                final_invite = str(invite_link or "").strip()
                final_notes = str(notes or "").strip()

                if existing_row:
                    started_at = str(existing_row["started_at"] or now_iso)
                    if not final_username:
                        final_username = str(existing_row["username"] or "")
                    if not final_full_name:
                        final_full_name = str(existing_row["full_name"] or "")
                    if not final_invite:
                        final_invite = str(existing_row["invite_link"] or "")
                    if not final_notes:
                        final_notes = str(existing_row["notes"] or "")
                    if existing_row["status"] == "active" and existing_row["expires_at"]:
                        try:
                            cur_exp = datetime.fromisoformat(str(existing_row["expires_at"]).replace("Z", "+00:00"))
                            if cur_exp.tzinfo is None:
                                cur_exp = cur_exp.replace(tzinfo=timezone.utc)
                            if cur_exp > now_dt:
                                base_dt = cur_exp
                        except ValueError:
                            base_dt = now_dt

                new_exp_iso = (base_dt + timedelta(days=grant_days)).isoformat(timespec="seconds")

                self._conn.execute(
                    """
                    INSERT INTO subscribers (
                        telegram_user_id, username, full_name, plan, status,
                        payment_provider, payment_ref, amount_paid, currency,
                        started_at, expires_at, invite_link, notified_expiring,
                        notes, updated_at
                    ) VALUES (?, ?, ?, 'vip_monthly', 'active', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    ON CONFLICT(telegram_user_id) DO UPDATE SET
                        username = excluded.username,
                        full_name = excluded.full_name,
                        status = 'active',
                        payment_provider = excluded.payment_provider,
                        payment_ref = excluded.payment_ref,
                        amount_paid = excluded.amount_paid,
                        currency = excluded.currency,
                        expires_at = excluded.expires_at,
                        invite_link = excluded.invite_link,
                        notified_expiring = 0,
                        notes = excluded.notes,
                        updated_at = excluded.updated_at
                    """,
                    (
                        uid,
                        final_username,
                        final_full_name,
                        provider,
                        ref,
                        amt,
                        curr,
                        started_at,
                        new_exp_iso,
                        final_invite,
                        final_notes,
                        now_iso,
                    ),
                )
                saved = self._conn.execute(
                    "SELECT * FROM subscribers WHERE telegram_user_id = ?", (uid,)
                ).fetchone()
                return dict(saved), True

    def get_subscriber(self, telegram_user_id: str) -> dict[str, Any] | None:
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT * FROM subscribers WHERE telegram_user_id = ?"
        if lock_needed:
            with self._lock:
                row = conn.execute(sql, (str(telegram_user_id).strip(),)).fetchone()
                return dict(row) if row else None
        row = conn.execute(sql, (str(telegram_user_id).strip(),)).fetchone()
        return dict(row) if row else None

    def list_subscribers(self, status: str = "", limit: int = 200) -> list[dict[str, Any]]:
        conn, lock_needed = self._get_read_conn()
        if status:
            sql = "SELECT * FROM subscribers WHERE status = ? ORDER BY updated_at DESC LIMIT ?"
            params: tuple[Any, ...] = (str(status), int(limit))
        else:
            sql = "SELECT * FROM subscribers ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'expired' THEN 1 ELSE 2 END, expires_at DESC LIMIT ?"
            params = (int(limit),)
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, params).fetchall()]
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def set_subscriber_invite_link(self, telegram_user_id: str, invite_link: str) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "UPDATE subscribers SET invite_link = ?, updated_at = ? WHERE telegram_user_id = ?",
                    (str(invite_link or "").strip(), utcnow_iso(), str(telegram_user_id).strip()),
                )

    def set_subscriber_status(
        self, telegram_user_id: str, status: str, notes: str | None = None
    ) -> dict[str, Any] | None:
        uid = str(telegram_user_id).strip()
        with self._lock:
            with self._conn:
                if notes is not None:
                    self._conn.execute(
                        "UPDATE subscribers SET status = ?, notes = ?, updated_at = ? WHERE telegram_user_id = ?",
                        (str(status), str(notes)[:300], utcnow_iso(), uid),
                    )
                else:
                    self._conn.execute(
                        "UPDATE subscribers SET status = ?, updated_at = ? WHERE telegram_user_id = ?",
                        (str(status), utcnow_iso(), uid),
                    )
            row = self._conn.execute("SELECT * FROM subscribers WHERE telegram_user_id = ?", (uid,)).fetchone()
            return dict(row) if row else None

    def list_expiring_subscribers(self, horizon_iso: str, now_iso: str) -> list[dict[str, Any]]:
        conn, lock_needed = self._get_read_conn()
        sql = (
            "SELECT * FROM subscribers "
            "WHERE status = 'active' AND notified_expiring = 0 AND expires_at > ? AND expires_at <= ? "
            "ORDER BY expires_at ASC"
        )
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, (str(now_iso), str(horizon_iso))).fetchall()]
        return [dict(r) for r in conn.execute(sql, (str(now_iso), str(horizon_iso))).fetchall()]

    def mark_subscriber_expiring_notified(self, telegram_user_id: str) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "UPDATE subscribers SET notified_expiring = 1, updated_at = ? WHERE telegram_user_id = ?",
                    (utcnow_iso(), str(telegram_user_id).strip()),
                )

    def list_expired_active_subscribers(self, now_iso: str) -> list[dict[str, Any]]:
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT * FROM subscribers WHERE status = 'active' AND expires_at <= ? ORDER BY expires_at ASC"
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, (str(now_iso),)).fetchall()]
        return [dict(r) for r in conn.execute(sql, (str(now_iso),)).fetchall()]

    def get_monetization_stats(self) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")
        horizon_48h = (now_dt + timedelta(hours=48)).isoformat(timespec="seconds")
        since_30d = (now_dt - timedelta(days=30)).isoformat(timespec="seconds")
        since_24h = (now_dt - timedelta(hours=24)).isoformat(timespec="seconds")
        conn, lock_needed = self._get_read_conn()

        def _query() -> dict[str, Any]:
            active_count = int(
                conn.execute("SELECT COUNT(*) AS c FROM subscribers WHERE status = 'active'").fetchone()["c"] or 0
            )
            expiring_48h = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM subscribers "
                    "WHERE status = 'active' AND expires_at > ? AND expires_at <= ?",
                    (now_iso, horizon_48h),
                ).fetchone()["c"]
                or 0
            )
            expired_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM subscribers WHERE status IN ('expired', 'revoked')"
                ).fetchone()["c"]
                or 0
            )
            rev_rows = conn.execute(
                "SELECT currency, SUM(amount) AS total FROM payment_events "
                "WHERE created_at >= ? AND amount > 0 GROUP BY currency",
                (since_30d,),
            ).fetchall()
            revenue_30d: dict[str, float] = {"ARS": 0.0, "USD": 0.0, "XTR": 0.0}
            for r in rev_rows:
                curr = str(r["currency"] or "ARS").upper()
                revenue_30d[curr] = round(float(r["total"] or 0.0), 2)

            pending_free = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM broadcast_queue WHERE channel_kind = 'free' AND status = 'pending'"
                ).fetchone()["c"]
                or 0
            )
            pending_vip = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM broadcast_queue WHERE channel_kind = 'vip' AND status = 'pending'"
                ).fetchone()["c"]
                or 0
            )
            sent_vip_today = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM broadcast_queue "
                    "WHERE channel_kind = 'vip' AND status = 'sent' AND sent_at >= ?",
                    (since_24h,),
                ).fetchone()["c"]
                or 0
            )
            sent_free_today = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM broadcast_queue "
                    "WHERE channel_kind = 'free' AND status = 'sent' AND sent_at >= ?",
                    (since_24h,),
                ).fetchone()["c"]
                or 0
            )
            verified_referrals = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM referrals WHERE status IN ('verified', 'rewarded')"
                ).fetchone()["c"]
                or 0
            )
            return {
                "active_subscribers": active_count,
                "expiring_48h": expiring_48h,
                "expired_subscribers": expired_count,
                "revenue_30d": revenue_30d,
                "pending_free": pending_free,
                "pending_vip": pending_vip,
                "sent_vip_today": sent_vip_today,
                "sent_free_today": sent_free_today,
                "verified_referrals": verified_referrals,
            }

        if lock_needed:
            with self._lock:
                return _query()
        return _query()

    # ---------- Bot users (ID capture) ----------
    def upsert_bot_user(
        self,
        user: dict[str, Any],
        *,
        source: str,
        free_channel_status: str | None = None,
        vip_channel_status: str | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Records any Telegram user that touches the bot or its channels. Returns (row, is_new)."""
        uid = str((user or {}).get("id") or "").strip()
        if not uid.isdigit():
            return None, False
        username = str(user.get("username") or "").lstrip("@").strip()[:64]
        first = str(user.get("first_name") or "").strip()[:80]
        last = str(user.get("last_name") or "").strip()[:80]
        lang = str(user.get("language_code") or "").strip()[:12]
        is_bot = 1 if user.get("is_bot") else 0
        src = str(source or "").strip()[:40]
        now = utcnow_iso()
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO bot_users (telegram_user_id, username, first_name, last_name, language_code, "
                    "is_bot, first_source, last_source, free_channel_status, vip_channel_status, interactions, "
                    "first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                    (uid, username, first, last, lang, is_bot, src, src,
                     free_channel_status or "", vip_channel_status or "", now, now),
                )
                is_new = bool(cur.rowcount)
                if not is_new:
                    self._conn.execute(
                        "UPDATE bot_users SET "
                        "username = CASE WHEN ? != '' THEN ? ELSE username END, "
                        "first_name = CASE WHEN ? != '' THEN ? ELSE first_name END, "
                        "last_name = CASE WHEN ? != '' THEN ? ELSE last_name END, "
                        "language_code = CASE WHEN ? != '' THEN ? ELSE language_code END, "
                        "last_source = ?, "
                        "free_channel_status = COALESCE(?, free_channel_status), "
                        "vip_channel_status = COALESCE(?, vip_channel_status), "
                        "interactions = interactions + 1, last_seen_at = ? "
                        "WHERE telegram_user_id = ?",
                        (username, username, first, first, last, last, lang, lang, src,
                         free_channel_status, vip_channel_status, now, uid),
                    )
                row = self._conn.execute("SELECT * FROM bot_users WHERE telegram_user_id = ?", (uid,)).fetchone()
                return (dict(row) if row else None), is_new

    def find_bot_users(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        q = str(query or "").strip().lstrip("@")
        conn, lock_needed = self._get_read_conn()
        if q:
            like = f"%{q}%"
            sql = (
                "SELECT * FROM bot_users WHERE telegram_user_id = ? OR username LIKE ? COLLATE NOCASE "
                "OR first_name LIKE ? COLLATE NOCASE OR last_name LIKE ? COLLATE NOCASE "
                "OR (first_name || ' ' || last_name) LIKE ? COLLATE NOCASE "
                "ORDER BY CASE WHEN lower(username) = lower(?) THEN 0 ELSE 1 END, last_seen_at DESC LIMIT ?"
            )
            params: tuple[Any, ...] = (q, like, like, like, like, q, int(limit))
        else:
            sql = "SELECT * FROM bot_users ORDER BY last_seen_at DESC LIMIT ?"
            params = (int(limit),)
        if lock_needed:
            with self._lock:
                return [dict(r) for r in conn.execute(sql, params).fetchall()]
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def resolve_bot_user_id(self, ref: str) -> str | None:
        """Accepts a numeric ID or @username and returns the numeric Telegram ID if known."""
        r = str(ref or "").strip()
        if r.isdigit():
            return r
        uname = r.lstrip("@")
        if not uname:
            return None
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT telegram_user_id FROM bot_users WHERE lower(username) = lower(?) ORDER BY last_seen_at DESC LIMIT 1"
        if lock_needed:
            with self._lock:
                row = conn.execute(sql, (uname,)).fetchone()
        else:
            row = conn.execute(sql, (uname,)).fetchone()
        return str(row["telegram_user_id"]) if row else None

    # ---------- Referrals ----------
    def record_referral_pending(self, referrer_user_id: str, referred_user_id: str) -> str:
        ref = str(referrer_user_id or "").strip()
        target = str(referred_user_id or "").strip()
        if not (ref.isdigit() and target.isdigit()):
            return "invalid"
        if ref == target:
            return "self_referral"
        with self._lock:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO referrals (referrer_user_id, referred_user_id, status, created_at) "
                    "VALUES (?, ?, 'pending', ?)",
                    (ref, target, utcnow_iso()),
                )
                return "created" if cur.rowcount else "already_referred"

    def get_pending_referrer(self, referred_user_id: str) -> str | None:
        target = str(referred_user_id or "").strip()
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT referrer_user_id FROM referrals WHERE referred_user_id = ? AND status = 'pending' LIMIT 1"
        if lock_needed:
            with self._lock:
                row = conn.execute(sql, (target,)).fetchone()
                return str(row["referrer_user_id"]) if row else None
        row = conn.execute(sql, (target,)).fetchone()
        return str(row["referrer_user_id"]) if row else None

    def verify_and_check_referral_reward(
        self, referred_user_id: str, *, needed: int = 3, max_rewards: int = 3
    ) -> dict[str, Any]:
        target = str(referred_user_id or "").strip()
        need = max(1, int(needed))
        cap = max(1, int(max_rewards))
        now = utcnow_iso()
        with self._lock:
            with self._conn:
                row = self._conn.execute(
                    "SELECT id, referrer_user_id, status FROM referrals WHERE referred_user_id = ?",
                    (target,),
                ).fetchone()
                if not row or str(row["status"]) != "pending":
                    return {"verified_now": False}
                ref_uid = str(row["referrer_user_id"])
                self._conn.execute(
                    "UPDATE referrals SET status = 'verified', verified_at = ? WHERE id = ?",
                    (now, int(row["id"])),
                )
                rewarded_count = int(
                    self._conn.execute(
                        "SELECT COUNT(*) AS c FROM referrals WHERE referrer_user_id = ? AND status = 'rewarded'",
                        (ref_uid,),
                    ).fetchone()["c"]
                    or 0
                )
                rewards_earned = rewarded_count // need
                verified_ids = [
                    int(r["id"])
                    for r in self._conn.execute(
                        "SELECT id FROM referrals WHERE referrer_user_id = ? AND status = 'verified' ORDER BY id ASC",
                        (ref_uid,),
                    ).fetchall()
                ]
                if rewards_earned < cap and len(verified_ids) >= need:
                    to_reward = verified_ids[:need]
                    placeholders = ",".join("?" for _ in to_reward)
                    self._conn.execute(
                        f"UPDATE referrals SET status = 'rewarded' WHERE id IN ({placeholders})",
                        to_reward,
                    )
                    return {
                        "verified_now": True,
                        "referrer_user_id": ref_uid,
                        "reward_unlocked": True,
                        "progress": len(verified_ids) - need,
                        "needed": need,
                        "rewards_earned": rewards_earned + 1,
                        "max_rewards": cap,
                    }
                return {
                    "verified_now": True,
                    "referrer_user_id": ref_uid,
                    "reward_unlocked": False,
                    "progress": len(verified_ids),
                    "needed": need,
                    "rewards_earned": rewards_earned,
                    "max_rewards": cap,
                }

    def get_referral_stats(self, user_id: str) -> dict[str, int]:
        uid = str(user_id or "").strip()
        conn, lock_needed = self._get_read_conn()
        sql = "SELECT status, COUNT(*) AS c FROM referrals WHERE referrer_user_id = ? GROUP BY status"
        if lock_needed:
            with self._lock:
                rows = conn.execute(sql, (uid,)).fetchall()
        else:
            rows = conn.execute(sql, (uid,)).fetchall()
        counts = {str(r["status"]): int(r["c"] or 0) for r in rows}
        verified_unrewarded = counts.get("verified", 0)
        rewarded_total = counts.get("rewarded", 0)
        return {
            "pending": counts.get("pending", 0),
            "verified_unrewarded": verified_unrewarded,
            "rewarded_total": rewarded_total,
            "total_verified": verified_unrewarded + rewarded_total,
        }
