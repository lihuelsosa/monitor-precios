from __future__ import annotations

import asyncio
import csv
import hmac
import io
import json
import logging
import os
import secrets
import signal
import sqlite3
import threading
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .adapters.base import is_safe_public_url, sanitize_http_url
from .adapters.mercadolibre import (
    build_ml_auth_url,
    diagnose_ml_token,
    exchange_ml_code,
    extract_auth_state,
    generate_pkce_pair,
)
from .analytics import HUNTING_PROFILES, compute_csi_present_value
from .country import COUNTRY, LOCAL_CURRENCY
from .db import Database
from .fx import FxService
from .monitor import PriceMonitorService
from .notifier import EventBus, Notifier, is_valid_discord_webhook, is_valid_telegram_token
from .stores_catalog import DEFAULT_SETTINGS, DEFAULT_STORES, get_store_fulfillment_tier
from .subscriptions import SubscriptionService
from .telegram_bot import TelegramCommandBot
from .telegram_broadcast import TelegramBroadcaster, is_valid_telegram_channel_id

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("MONITOR_DATA_DIR") or (ROOT_DIR / "data"))
STATIC_DIR = ROOT_DIR / "static"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _configure_logging() -> None:
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    root = logging.getLogger()
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        try:
            fh = RotatingFileHandler(
                DATA_DIR / "server.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"
            )
            fh.setFormatter(fmt)
            fh.setLevel(logging.INFO)
            root.addHandler(fh)
        except OSError:
            pass
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler) for h in root.handlers):
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


_configure_logging()
logger = logging.getLogger("monitor-precios.api")

_TEST_MODE = os.environ.get("MONITOR_TEST_MODE") == "1"
CSRF_TOKEN = secrets.token_urlsafe(32)
SHUTDOWN_TOKEN = os.environ.get("MONITOR_SHUTDOWN_TOKEN", "")
SECRET_SETTING_KEYS: tuple[str, ...] = (
    "telegram_bot_token",
    "discord_webhook_url",
    "mp_access_token",
    "whop_api_key",
    "ml_client_secret",
    "ml_access_token",
    "ml_refresh_token",
)
_PANEL_PORT = str(os.environ.get("MONITOR_PANEL_PORT") or ("8765" if COUNTRY.code == "AR" else "8766")).strip()
_ALLOWED_ORIGINS = {
    f"http://127.0.0.1:{_PANEL_PORT}",
    f"http://localhost:{_PANEL_PORT}",
    *(["http://testserver"] if _TEST_MODE else []),
}
_ALLOWED_HOSTS = [
    "127.0.0.1",
    "localhost",
    f"127.0.0.1:{_PANEL_PORT}",
    f"localhost:{_PANEL_PORT}",
    *(["testserver"] if _TEST_MODE else []),
]
_CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' https: data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)

db = Database(DATA_DIR / "monitor.db")
event_bus = EventBus()
notifier = Notifier(event_bus)
fx_service = FxService()
broadcaster = TelegramBroadcaster(db, fx_service)
subscriptions = SubscriptionService(db)
notifier.broadcaster = broadcaster
monitor = PriceMonitorService(db, event_bus, notifier, fx_service)
telegram_bot = TelegramCommandBot(
    db, monitor, fx_service, broadcaster=broadcaster, subscriptions=subscriptions
)
_ml_pkce_state: dict[str, str] = {}


def mask_settings_for_api(settings: dict[str, Any]) -> dict[str, Any]:
    """Strip raw secret values before returning settings over HTTP."""
    out = dict(settings)
    for key in SECRET_SETTING_KEYS:
        raw = str(out.get(key) or "")
        out[key] = ""
        out[f"has_{key}"] = bool(raw.strip())
        out[f"{key}_preview"] = f"••••{raw.strip()[-4:]}" if len(raw.strip()) >= 8 else ""
    return out


def _sanitize_csv_cell(val: Any) -> Any:
    if isinstance(val, str):
        stripped = val.lstrip()
        if stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + val
    return val


@asynccontextmanager
async def lifespan(_app: FastAPI):
    aborted = db.mark_aborted_scan_runs()
    if aborted:
        logger.info("Marked %d leftover 'running' scan_runs as 'aborted'", aborted)
    cached_fx = db.load_kv_internal("_fx_rates_cache")
    if isinstance(cached_fx, dict):
        fx_service.hydrate_from_dict(cached_fx)
    if not _TEST_MODE:
        notifier.start()
        broadcaster.start()
        subscriptions.start()
        monitor.start()
        telegram_bot.start()
    try:
        yield
    finally:
        await telegram_bot.stop()
        await monitor.stop()
        await subscriptions.stop()
        await broadcaster.stop()
        await notifier.stop()
        db.close()


app = FastAPI(title="Monitor de Precios", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=_ALLOWED_HOSTS)


@app.exception_handler(sqlite3.Error)
async def sqlite_error_handler(_request: Request, exc: sqlite3.Error) -> JSONResponse:
    logger.warning("SQLite error: %s", exc)
    return JSONResponse(status_code=503, content={"detail": "Base de datos ocupada o no disponible"})


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    path = request.url.path
    method = request.method.upper()

    if method in ("POST", "PUT", "PATCH", "DELETE"):
        if path == "/api/internal/shutdown":
            supplied = request.headers.get("X-Shutdown-Token", "")
            if not SHUTDOWN_TOKEN or not hmac.compare_digest(supplied, SHUTDOWN_TOKEN):
                return JSONResponse(status_code=403, content={"detail": "Forbidden"})
        else:
            origin = (request.headers.get("Origin") or "").rstrip("/")
            if origin and origin not in _ALLOWED_ORIGINS:
                return JSONResponse(status_code=403, content={"detail": "Origin rejected"})
            tok = request.headers.get("X-Monitor-Token", "")
            if not tok or not hmac.compare_digest(tok, CSRF_TOKEN):
                return JSONResponse(status_code=403, content={"detail": "Missing or invalid X-Monitor-Token"})

    response = await call_next(request)
    response.headers["Content-Security-Policy"] = _CSP_HEADER
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if path == "/" and method == "GET":
        response.set_cookie(
            key="monitor_csrf",
            value=CSRF_TOKEN,
            httponly=False,
            samesite="strict",
            path="/",
        )
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class WatchRuleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    rule_type: str = Field(default="keyword", pattern="^(keyword|url)$")
    keyword: str = Field(default="", max_length=240)
    exclude_keywords: str = Field(default="", max_length=240)
    target_url: str = Field(default="", max_length=600)
    store_id: str = Field(default="", max_length=64)
    max_price: float | None = Field(default=None, gt=0, le=500_000_000)
    max_price_usd: float | None = Field(default=None, gt=0, le=500_000)
    min_drop_pct: float = Field(default=25.0, ge=1.0, le=99.0)
    enabled: bool = True

    @field_validator("target_url")
    @classmethod
    def validate_target_url(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            return ""
        clean = sanitize_http_url(s, reject_private=True)
        if not clean:
            raise ValueError("URL inválida o no permitida (solo http/https públicos)")
        return clean


class RulesBackupImport(BaseModel):
    rules: list[WatchRuleCreate] = Field(..., max_length=500)


class WatchRuleToggle(BaseModel):
    enabled: bool


class QuickFollowRequest(BaseModel):
    product_key: str = Field(..., min_length=2, max_length=180)
    min_drop_pct: float = Field(default=15.0, ge=1.0, le=99.0)
    max_price: float | None = Field(default=None, gt=0, le=500_000_000)


class ProbeUrlRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=600)


class ScanRequest(BaseModel):
    store_id: str | None = Field(default=None, max_length=64)


class IgnoreProductRequest(BaseModel):
    product_key: str = Field(..., min_length=2, max_length=180)
    title: str = Field(default="", max_length=240)
    store_name: str = Field(default="", max_length=120)
    reason: str = Field(default="Falso positivo", max_length=200)


class SettingsPatch(BaseModel):
    scan_interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    fast_lane_enabled: bool | None = None
    fast_lane_seconds: int | None = Field(default=None, ge=15, le=3600)
    turbo_hours_enabled: bool | None = None
    turbo_fast_lane_seconds: int | None = Field(default=None, ge=15, le=600)
    hunting_profile: str | None = Field(default=None, max_length=40)
    historical_drop_pct: float | None = Field(default=None, ge=5.0, le=99.0)
    bug_drop_pct: float | None = Field(default=None, ge=5.0, le=99.0)
    market_outlier_enabled: bool | None = None
    market_outlier_pct: float | None = Field(default=None, ge=5.0, le=99.0)
    high_fulfillment_outlier_pct: float | None = Field(default=None, ge=5.0, le=99.0)
    spec_outlier_enabled: bool | None = None
    spec_outlier_ratio: float | None = Field(default=None, ge=0.05, le=0.95)
    list_discount_enabled: bool | None = None
    list_discount_pct: float | None = Field(default=None, ge=5.0, le=99.0)
    list_discount_min_list_price: float | None = Field(default=None, ge=0.0, le=500_000_000)
    list_discount_official_only: bool | None = None
    digit_error_enabled: bool | None = None
    csi_deal_alert_enabled: bool | None = None
    csi_deal_min_csi: int | None = Field(default=None, ge=2, le=36)
    csi_deal_min_savings_pct: float | None = Field(default=None, ge=5.0, le=95.0)
    csi_monthly_rate_pct: float | None = Field(default=None, ge=0.0, le=25.0)
    min_reference_price_ars: float | None = Field(default=None, ge=0.0, le=100_000_000)
    min_margin_ars: float | None = Field(default=None, ge=0.0, le=100_000_000)
    only_high_liquidity_alerts: bool | None = None
    exclude_accessories: bool | None = None
    alert_cooldown_hours: int | None = Field(default=None, ge=0, le=720)
    verify_delivery_before_alert: bool | None = None
    postal_code: str | None = Field(default=None, max_length=12)
    usd_rate_source: str | None = Field(default=None, pattern="^(bolsa|mep|blue|oficial|tarjeta)$")
    windows_sound_enabled: bool | None = None
    windows_toast_enabled: bool | None = None
    auto_open_critical_url: bool | None = None
    telegram_enabled: bool | None = None
    telegram_bot_commands: bool | None = None
    telegram_bot_token: str | None = Field(default=None, max_length=160)
    telegram_chat_id: str | None = Field(default=None, max_length=64)
    telegram_allowed_user_ids: str | None = Field(default=None, max_length=240)
    broadcast_region: str | None = Field(default=None, pattern="^(AR|MX|CL|BR|GLOBAL)$")
    broadcast_currency: str | None = Field(default=None, pattern="^(ARS|USD|MXN|CLP|BRL|EUR)$")
    broadcast_brand_name: str | None = Field(default=None, max_length=80)
    tg_vip_enabled: bool | None = None
    tg_vip_channel_id: str | None = Field(default=None, max_length=64)
    tg_vip_min_score: int | None = Field(default=None, ge=0, le=100)
    tg_free_enabled: bool | None = None
    tg_free_channel_id: str | None = Field(default=None, max_length=64)
    tg_free_delay_minutes: int | None = Field(default=None, ge=1, le=240)
    tg_free_min_score: int | None = Field(default=None, ge=0, le=100)
    tg_free_max_per_hour: int | None = Field(default=None, ge=1, le=60)
    tg_vip_cta_url: str | None = Field(default=None, max_length=300)
    tg_public_bot_enabled: bool | None = None
    tg_bot_username: str | None = Field(default=None, max_length=64)
    tg_vip_price_ars: float | None = Field(default=None, ge=10, le=5_000_000)
    tg_vip_price_stars: int | None = Field(default=None, ge=0, le=100_000)
    tg_vip_duration_days: int | None = Field(default=None, ge=1, le=365)
    tg_referral_enabled: bool | None = None
    tg_referral_needed: int | None = Field(default=None, ge=1, le=20)
    tg_referral_reward_days: int | None = Field(default=None, ge=1, le=60)
    tg_referral_max_rewards: int | None = Field(default=None, ge=1, le=20)
    tg_notify_new_users: bool | None = None
    mp_payment_link: str | None = Field(default=None, max_length=400)
    mp_access_token: str | None = Field(default=None, max_length=300)
    whop_checkout_url: str | None = Field(default=None, max_length=400)
    whop_api_key: str | None = Field(default=None, max_length=300)
    whop_company_id: str | None = Field(default=None, pattern=r"^(biz_[A-Za-z0-9]{4,40})?$")
    whop_plan_id: str | None = Field(default=None, pattern=r"^(plan_[A-Za-z0-9]{4,40})?$")
    whop_price_usd: float | None = Field(default=None, ge=0, le=10_000)
    discord_enabled: bool | None = None
    discord_webhook_url: str | None = Field(default=None, max_length=300)
    ml_client_id: str | None = Field(default=None, max_length=80)
    ml_client_secret: str | None = Field(default=None, max_length=160)
    ml_redirect_uri: str | None = Field(default=None, max_length=300)
    ml_use_pkce: bool | None = None
    ml_access_token: str | None = Field(default=None, max_length=400)
    ml_refresh_token: str | None = Field(default=None, max_length=400)
    enabled_stores: dict[str, bool] | None = None
    clear_telegram_bot_token: bool = False
    clear_discord_webhook_url: bool = False
    clear_mp_access_token: bool = False
    clear_whop_api_key: bool = False
    clear_ml_client_secret: bool = False
    clear_ml_access_token: bool = False
    clear_ml_refresh_token: bool = False

    @field_validator("tg_vip_channel_id", "tg_free_channel_id")
    @classmethod
    def validate_tg_channel_id(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return v
        if not is_valid_telegram_channel_id(v.strip()):
            raise ValueError("ID de canal Telegram inválido (usá -100... o @usuario)")
        return v.strip()

    @field_validator("tg_vip_cta_url", "mp_payment_link", "whop_checkout_url")
    @classmethod
    def validate_public_https_links(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return v
        clean = sanitize_http_url(v.strip(), reject_private=True)
        if not clean or not clean.startswith("https://"):
            raise ValueError("La URL debe ser https:// pública válida")
        return clean

    @field_validator("telegram_bot_token")
    @classmethod
    def validate_tg_tok(cls, v: str | None) -> str | None:
        if v is None or not v.strip() or v.strip().startswith("••••"):
            return v
        if not is_valid_telegram_token(v.strip()):
            raise ValueError("Token de Telegram con formato inválido")
        return v.strip()

    @field_validator("discord_webhook_url")
    @classmethod
    def validate_discord_url(cls, v: str | None) -> str | None:
        if v is None or not v.strip() or v.strip().startswith("••••"):
            return v
        if not is_valid_discord_webhook(v.strip()):
            raise ValueError("Webhook de Discord inválido (solo https://discord.com/api/webhooks/...)")
        return v.strip()

    @field_validator("enabled_stores")
    @classmethod
    def validate_store_keys(cls, v: dict[str, bool] | None) -> dict[str, bool] | None:
        if v is None:
            return None
        valid_ids = {s["id"] for s in DEFAULT_STORES}
        return {k: bool(val) for k, val in v.items() if k in valid_ids}


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    """Lock-free ultra-fast liveness probe for MonitorLauncher."""
    return {"app": "monitor-precios", "ok": True, "pid": os.getpid()}


@app.post("/api/internal/shutdown")
async def internal_shutdown() -> dict[str, Any]:
    """Graceful shutdown trigger invoked by MonitorLauncher (triggers lifespan + WAL checkpoint)."""
    def _send_sigterm() -> None:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            pass
    timer = threading.Timer(0.15, _send_sigterm)
    timer.daemon = True
    timer.start()
    return {"ok": True}


@app.get("/api/status")
async def get_status() -> dict[str, Any]:
    def _build():
        stats = db.get_dashboard_stats()
        settings = db.get_settings()
        enabled_map = settings.get("enabled_stores", {})
        usd_source = settings.get("usd_rate_source", "bolsa")
        fx_snap = fx_service.get_snapshot()
        fx_snap["active_source"] = usd_source
        fx_snap["active_rate"] = fx_service.get_rate(usd_source)

        stores_info = []
        for cfg in DEFAULT_STORES:
            sid = cfg["id"]
            counts = stats["store_counts"].get(sid, {})
            last_scan = stats["last_scans"].get(sid)
            stores_info.append(
                {
                    "id": sid,
                    "name": cfg["name"],
                    "adapter": cfg["adapter"],
                    "fulfillment_tier": get_store_fulfillment_tier(sid, True),
                    "requires_auth": bool(cfg.get("requires_auth", False)),
                    "enabled": bool(enabled_map.get(sid, False)),
                    "products_count": int(counts.get("products_count", 0)),
                    "in_stock_count": int(counts.get("in_stock_count", 0)),
                    "last_seen_at": counts.get("last_seen_at"),
                    "last_scan": last_scan,
                }
            )
        return {
            "runtime": monitor.get_runtime_status(),
            "fx": fx_snap,
            "stats": {
                "total_products": stats["total_products"],
                "in_stock_products": stats["in_stock_products"],
                "unacked_alerts": stats["unacked_alerts"],
                "critical_alerts": stats["critical_alerts"],
                "active_rules": stats["active_rules"],
                "recent_drops": stats["recent_drops"],
                "ean_products": stats.get("ean_products", 0),
                "ignored_count": stats.get("ignored_count", 0),
                "enabled_stores": sum(1 for s in stores_info if s["enabled"]),
            },
            "stores": stores_info,
        }

    return await asyncio.to_thread(_build)


@app.get("/api/alerts")
async def list_alerts(
    only_unacked: bool = False,
    alert_type: str = "",
    store_id: str = "",
    sort_by: str = "recent",
    limit: int = Query(default=120, ge=1, le=500),
) -> dict[str, Any]:
    items = await asyncio.to_thread(
        db.list_alerts,
        only_unacked=only_unacked,
        alert_type=alert_type,
        store_id=store_id,
        sort_by=sort_by,
        limit=limit,
    )
    return {"items": items}


@app.post("/api/alerts/{alert_id}/ack")
async def ack_alert(alert_id: int) -> dict[str, Any]:
    if not await asyncio.to_thread(db.ack_alert, alert_id):
        raise HTTPException(status_code=404, detail="Alerta no encontrada")
    return {"ok": True}


@app.post("/api/alerts/ack-all")
async def ack_all_alerts() -> dict[str, Any]:
    count = await asyncio.to_thread(db.ack_all_alerts)
    return {"ok": True, "count": count}


@app.get("/api/changes")
async def list_changes(
    direction: str = "drop",
    store_id: str = "",
    min_pct: float = 5.0,
    limit: int = Query(default=100, ge=1, le=300),
) -> dict[str, Any]:
    items = await asyncio.to_thread(
        db.list_recent_changes, direction=direction, store_id=store_id, min_pct=min_pct, limit=limit
    )
    return {"items": items}


@app.get("/api/sniper-radar")
async def get_sniper_radar() -> dict[str, Any]:
    benchmarks = await asyncio.to_thread(monitor.get_spec_benchmarks_sync)
    return {"benchmarks": benchmarks}


@app.get("/api/opportunities")
async def list_opportunities(
    min_savings: float = 25.0,
    min_csi: int = 0,
    store_id: str = "",
    category_class: str = "",
    sort_by: str = "savings",
    limit: int = Query(default=60, ge=1, le=120),
) -> dict[str, Any]:
    def _build():
        market_deals = monitor.get_opportunities_sync(100)
        filtered_deals = [
            d for d in market_deals
            if (d.get("effective_savings_pct", d["savings_pct"]) if sort_by == "effective" else d["savings_pct"]) >= min_savings
            and int(d.get("max_csi") or 0) >= min_csi
            and (not store_id or d["store_id"] == store_id)
            and (not category_class or d.get("category_class") == category_class)
        ]
        if sort_by == "effective":
            filtered_deals.sort(key=lambda x: (-float(x.get("effective_savings_pct") or x["savings_pct"]), -float(x["savings_ars"])))
        filtered_deals = filtered_deals[:limit]

        csi_deals_raw = monitor.get_csi_deals_sync(80)
        csi_min_n = max(6, min_csi)
        filtered_csi = [
            d for d in csi_deals_raw
            if int(d.get("max_csi") or 0) >= csi_min_n
            and (not store_id or d["store_id"] == store_id)
            and (not category_class or d.get("category_class") == category_class)
        ][:limit]

        atls = db.list_all_time_lows(40)
        filtered_atls = [
            p for p in atls
            if int(p.get("max_csi") or 0) >= min_csi
            and (not store_id or p["store_id"] == store_id)
        ][:limit]
        return {
            "market_deals": filtered_deals,
            "csi_deals": filtered_csi,
            "all_time_lows": filtered_atls,
        }

    return await asyncio.to_thread(_build)


@app.get("/api/ignored")
async def list_ignored() -> dict[str, Any]:
    return {"items": await asyncio.to_thread(db.list_ignored_products, 500)}


@app.post("/api/ignored")
async def add_ignored(payload: IgnoreProductRequest) -> dict[str, Any]:
    item = await asyncio.to_thread(
        db.ignore_product,
        payload.product_key.strip(),
        title=payload.title.strip(),
        store_name=payload.store_name.strip(),
        reason=payload.reason.strip() or "Falso positivo",
    )
    monitor.invalidate_opportunity_caches()
    return {"item": item}


@app.delete("/api/ignored/{product_key:path}")
async def remove_ignored(product_key: str) -> dict[str, Any]:
    if not await asyncio.to_thread(db.unignore_product, product_key):
        raise HTTPException(status_code=404, detail="Producto ignorado no encontrado")
    monitor.invalidate_opportunity_caches()
    return {"ok": True}


@app.get("/api/products")
async def list_products(
    search: str = Query(default="", max_length=120),
    store_id: str = "",
    category_group: str = "",
    min_discount: float = 0.0,
    min_csi: int = 0,
    only_in_stock: bool = True,
    official_only: bool = False,
    only_all_time_low: bool = False,
    sort_by: str = "drop",
    limit: int = Query(default=100, ge=1, le=300),
    offset: int = Query(default=0, ge=0, le=10000),
) -> dict[str, Any]:
    return await asyncio.to_thread(
        db.list_products,
        search=search,
        store_id=store_id,
        category_group=category_group,
        min_discount=min_discount,
        min_csi=min_csi,
        only_in_stock=only_in_stock,
        official_only=official_only,
        only_all_time_low=only_all_time_low,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@app.get("/api/products/{product_key:path}/history")
async def product_history(product_key: str) -> dict[str, Any]:
    product = await asyncio.to_thread(db.get_product, product_key)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    history = await asyncio.to_thread(db.get_product_history, product_key, 120)
    return {"product": product, "history": history}


@app.get("/api/products/{product_key:path}/compare")
async def product_compare(product_key: str) -> dict[str, Any]:
    product = await asyncio.to_thread(db.get_product, product_key)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    def _compare():
        settings = db.get_settings()
        csi_rate = float(settings.get("csi_monthly_rate_pct", 2.5))
        matches = monitor.compare_product_sync(product, limit=12)
        for m in matches:
            full = db.get_product(m["product_key"]) or {}
            max_csi = int(full.get("max_csi") or 0)
            csi_val = float(full.get("csi_value") or 0.0)
            eff_p, fin_pct = compute_csi_present_value(m["current_price"], max_csi, csi_val, csi_rate)
            m["max_csi"] = max_csi
            m["csi_value"] = csi_val
            m["effective_price"] = eff_p
            m["financial_savings_pct"] = fin_pct
        return matches

    matches = await asyncio.to_thread(_compare)
    return {"product": product, "matches": matches}


@app.get("/api/products/{product_key:path}/check-delivery")
async def product_check_delivery(product_key: str, postal_code: str = "") -> dict[str, Any]:
    product = await asyncio.to_thread(db.get_product, product_key)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    return await monitor.check_product_delivery(product, postal_code=postal_code or None)


@app.get("/api/export/products.csv")
async def export_products_csv(
    search: str = Query(default="", max_length=120),
    store_id: str = "",
    category_group: str = "",
    min_discount: float = 0.0,
    min_csi: int = 0,
    only_in_stock: bool = True,
    official_only: bool = False,
    only_all_time_low: bool = False,
    sort_by: str = "drop",
) -> Response:
    def _build_csv() -> str:
        data = db.list_products(
            search=search, store_id=store_id, category_group=category_group,
            min_discount=min_discount, min_csi=min_csi, only_in_stock=only_in_stock,
            official_only=official_only, only_all_time_low=only_all_time_low,
            sort_by=sort_by, limit=2500, offset=0,
        )
        settings = db.get_settings()
        rate = fx_service.get_rate(settings.get("usd_rate_source", "bolsa"))
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Tienda", "Vendedor", "Producto", "Marca", "Categoría", "Precio ARS",
            "Precio USD", "Cuotas Sin Interés", "Valor Cuota ARS", "Precio Lista ARS",
            "Mediana Histórica ARS", "Caída Histórica %", "Descuento vs Lista %",
            "Mínimo Histórico", "En Stock", "URL", "Link Carrito",
        ])
        for p in data["items"]:
            usd = round(float(p["current_price"]) / rate, 1) if rate > 0 else ""
            row = [
                p["store_name"], p["seller_name"], p["title"], p["brand"], p["category"],
                p["current_price"], usd, p.get("max_csi") or 0, p.get("csi_value") or "",
                p["list_price"] or "", p["median_price"], p["drop_from_median_pct"],
                p["list_discount_pct"], "Sí" if p.get("is_all_time_low") else "No",
                "Sí" if p["in_stock"] else "No", p["url"], p.get("cart_url") or "",
            ]
            writer.writerow([_sanitize_csv_cell(v) for v in row])
        return "\ufeff" + buf.getvalue()

    content = await asyncio.to_thread(_build_csv)
    return Response(
        content=content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="monitor_precios.csv"'},
    )


@app.get("/api/backup/rules.json")
async def export_rules_backup() -> Response:
    rules = await asyncio.to_thread(db.list_watch_rules)
    clean = [
        {
            "name": r["name"], "rule_type": r["rule_type"], "keyword": r["keyword"],
            "exclude_keywords": r["exclude_keywords"], "target_url": r["target_url"],
            "store_id": r["store_id"], "max_price": r["max_price"],
            "max_price_usd": r.get("max_price_usd"), "min_drop_pct": r["min_drop_pct"],
            "enabled": bool(r["enabled"]),
        }
        for r in rules
    ]
    return Response(
        content=json.dumps({"rules": clean}, ensure_ascii=False, indent=2).encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="reglas_monitor_precios.json"'},
    )


@app.post("/api/backup/rules.json")
async def import_rules_backup(payload: RulesBackupImport) -> dict[str, Any]:
    existing = await asyncio.to_thread(db.list_watch_rules)
    existing_sigs = {
        (r["rule_type"], r["keyword"].lower(), r["target_url"].lower(), r["store_id"].lower())
        for r in existing
    }
    to_insert: list[dict[str, Any]] = []
    for item in payload.rules:
        d = item.model_dump()
        sig = (
            d["rule_type"],
            d["keyword"].strip().lower(),
            d["target_url"].strip().lower(),
            d["store_id"].strip().lower(),
        )
        if sig in existing_sigs:
            continue
        existing_sigs.add(sig)
        to_insert.append(d)
    imported = await asyncio.to_thread(db.create_watch_rules_batch, to_insert)
    total = len(await asyncio.to_thread(db.list_watch_rules))
    return {"imported": imported, "total": total}


@app.get("/api/watch-rules")
async def get_watch_rules() -> dict[str, Any]:
    return {"items": await asyncio.to_thread(db.list_watch_rules)}


@app.post("/api/watch-rules")
async def create_watch_rule(payload: WatchRuleCreate) -> dict[str, Any]:
    if payload.rule_type == "keyword" and not payload.keyword.strip():
        raise HTTPException(status_code=400, detail="Ingresá al menos una palabra clave")
    if payload.rule_type == "url" and not payload.target_url.strip():
        raise HTTPException(status_code=400, detail="Ingresá la URL del producto")
    rule = await asyncio.to_thread(db.create_watch_rule, payload.model_dump())
    return {"item": rule}


@app.post("/api/watch-rules/quick-follow")
async def quick_follow_product(payload: QuickFollowRequest) -> dict[str, Any]:
    product = await asyncio.to_thread(db.get_product, payload.product_key)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    target_url = sanitize_http_url(str(product.get("url") or ""), reject_private=True)
    if not target_url:
        raise HTTPException(status_code=400, detail="URL del producto no válida")
    existing = await asyncio.to_thread(db.list_watch_rules)
    for r in existing:
        if r.get("rule_type") == "url" and str(r.get("target_url") or "").strip().lower() == target_url.lower():
            return {"item": r, "already_exists": True}
    rule = await asyncio.to_thread(
        db.create_watch_rule,
        {
            "name": product["title"][:90],
            "rule_type": "url",
            "target_url": target_url,
            "store_id": product["store_id"],
            "max_price": payload.max_price,
            "min_drop_pct": payload.min_drop_pct,
            "enabled": True,
        },
    )
    return {"item": rule}


@app.patch("/api/watch-rules/{rule_id}")
async def toggle_watch_rule(rule_id: int, payload: WatchRuleToggle) -> dict[str, Any]:
    updated = await asyncio.to_thread(db.toggle_watch_rule, rule_id, payload.enabled)
    if not updated:
        raise HTTPException(status_code=404, detail="Regla no encontrada")
    return {"item": updated}


@app.delete("/api/watch-rules/{rule_id}")
async def delete_watch_rule(rule_id: int) -> dict[str, Any]:
    if not await asyncio.to_thread(db.delete_watch_rule, rule_id):
        raise HTTPException(status_code=404, detail="Regla no encontrada")
    return {"ok": True}


@app.post("/api/probe-url")
async def probe_url(payload: ProbeUrlRequest) -> dict[str, Any]:
    if not is_safe_public_url(payload.url):
        raise HTTPException(status_code=400, detail="URL inválida o no permitida (solo http/https públicos)")
    snap = await monitor.probe_url(payload.url)
    if snap is None:
        raise HTTPException(
            status_code=404,
            detail="No se pudo leer el producto desde esa URL (verificá que sea de una tienda soportada).",
        )
    return {
        "store_id": snap.store_id, "store_name": snap.store_name, "title": snap.title,
        "price": snap.price, "list_price": snap.list_price, "in_stock": snap.in_stock,
        "url": snap.url, "seller_name": snap.seller_name,
    }


@app.get("/api/profiles")
async def list_profiles() -> dict[str, Any]:
    current = db.get_settings().get("hunting_profile", "sniper")
    return {
        "active": current,
        "profiles": [
            {"id": pid, "label": p["label"], "description": p["description"]}
            for pid, p in HUNTING_PROFILES.items()
        ],
    }


@app.post("/api/profiles/{profile_id}")
async def apply_profile(profile_id: str) -> dict[str, Any]:
    prof = HUNTING_PROFILES.get(profile_id)
    if not prof:
        raise HTTPException(status_code=404, detail="Perfil no encontrado")
    updated = db.update_settings(prof["patch"])
    monitor.invalidate_opportunity_caches()
    event_bus.publish("status", monitor.get_runtime_status())
    return {"profile": profile_id, "settings": mask_settings_for_api(updated)}


@app.post("/api/simulate-bug")
async def simulate_bug() -> dict[str, Any]:
    settings = db.get_settings()
    rate = fx_service.get_rate(settings.get("usd_rate_source", "bolsa"))
    sim_alert = {
        "id": 0, "product_key": "sim:ps5-bug", "store_id": "fravega",
        "store_name": "Simulación (Frávega)",
        "title": "Consola PlayStation 5 Slim 1TB Digital (Prueba de error ÷10)",
        "url": "http://127.0.0.1:8765/", "cart_url": "", "image_url": "",
        "seller_name": "Frávega", "is_official_seller": 1, "alert_type": "price_error",
        "severity": "critical", "score": 98, "price": 199999.0, "reference_price": 1999999.0,
        "drop_pct": 90.0, "max_csi": 12, "csi_value": 16666.58,
        "error_tag": "Error de 1 cero (÷10)", "liquidity": "alta", "margin_ars": 1800000.0,
        "reason": f"Simulación: cayó 90.0% — Disponible para CP {settings.get('postal_code', '1425')} (envío gratis)",
        "stock_qty": 8, "created_at": "",
    }
    async with httpx.AsyncClient(follow_redirects=False, timeout=12.0) as client:
        res = await notifier.notify_alert(sim_alert, settings, client, usd_rate=rate)
    return {"results": res, "alert": sim_alert}


class MlOAuthStartRequest(BaseModel):
    client_id: str = Field(..., min_length=4, max_length=80)
    client_secret: str = Field(default="", max_length=160)
    redirect_uri: str = Field(..., min_length=8, max_length=300)
    use_pkce: bool = True


class MlOAuthExchangeRequest(BaseModel):
    code_or_url: str = Field(..., min_length=4, max_length=800)
    client_id: str = Field(default="", max_length=80)
    client_secret: str = Field(default="", max_length=160)
    redirect_uri: str = Field(default="", max_length=300)
    use_pkce: bool = True


@app.post("/api/ml/oauth/start")
async def ml_oauth_start(payload: MlOAuthStartRequest) -> dict[str, Any]:
    patch: dict[str, Any] = {
        "ml_client_id": payload.client_id.strip(),
        "ml_redirect_uri": payload.redirect_uri.strip(),
        "ml_use_pkce": payload.use_pkce,
    }
    if payload.client_secret.strip() and not payload.client_secret.strip().startswith("••••"):
        patch["ml_client_secret"] = payload.client_secret.strip()
    db.update_settings(patch)

    state = secrets.token_urlsafe(24)
    _ml_pkce_state["state"] = state
    challenge: str | None = None
    if payload.use_pkce:
        verifier, challenge = generate_pkce_pair()
        _ml_pkce_state["code_verifier"] = verifier
    else:
        _ml_pkce_state.pop("code_verifier", None)

    auth_url = build_ml_auth_url(payload.client_id, payload.redirect_uri, code_challenge=challenge, state=state)
    return {"auth_url": auth_url, "pkce_enabled": payload.use_pkce, "state": state}


@app.post("/api/ml/oauth/exchange")
async def ml_oauth_exchange(payload: MlOAuthExchangeRequest) -> dict[str, Any]:
    settings = db.get_settings()
    cid = (payload.client_id or settings.get("ml_client_id") or "").strip()
    csec_raw = (payload.client_secret or "").strip()
    csec = (settings.get("ml_client_secret") or "").strip() if (not csec_raw or csec_raw.startswith("••••")) else csec_raw
    ruri = (payload.redirect_uri or settings.get("ml_redirect_uri") or "").strip()
    if not (cid and csec and ruri):
        raise HTTPException(status_code=400, detail="Faltan Client ID, Client Secret o Redirect URI.")

    expected_state = _ml_pkce_state.get("state")
    returned_state = extract_auth_state(payload.code_or_url)
    if expected_state and returned_state and not hmac.compare_digest(expected_state, returned_state):
        raise HTTPException(status_code=400, detail="Estado OAuth inválido (posible CSRF)")

    verifier = _ml_pkce_state.get("code_verifier") if payload.use_pkce else None
    async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
        try:
            tok = await exchange_ml_code(
                client, client_id=cid, client_secret=csec, redirect_uri=ruri,
                code=payload.code_or_url, code_verifier=verifier,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        access_token = str(tok.get("access_token") or "")
        refresh_token = str(tok.get("refresh_token") or "")
        db.update_settings({
            "ml_client_id": cid, "ml_client_secret": csec, "ml_redirect_uri": ruri,
            "ml_access_token": access_token, "ml_refresh_token": refresh_token,
            "enabled_stores": {"mercadolibre": True},
        })
        diag = await diagnose_ml_token(client, access_token)

    _ml_pkce_state.pop("code_verifier", None)
    _ml_pkce_state.pop("state", None)
    return {"ok": True, "expires_in": tok.get("expires_in"), "has_refresh_token": bool(refresh_token), "diagnostics": diag}


@app.post("/api/ml/oauth/test")
async def ml_oauth_test() -> dict[str, Any]:
    settings = db.get_settings()
    token = str(settings.get("ml_access_token") or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="No hay Access Token configurado todavía.")
    async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
        diag = await diagnose_ml_token(client, token)
    return {"diagnostics": diag}


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return {"settings": mask_settings_for_api(db.get_settings())}


@app.put("/api/settings")
async def put_settings(payload: SettingsPatch) -> dict[str, Any]:
    raw_patch = payload.model_dump(exclude_none=True)
    clean_patch: dict[str, Any] = {}
    for key in SECRET_SETTING_KEYS:
        clear_flag = raw_patch.pop(f"clear_{key}", False)
        if clear_flag:
            clean_patch[key] = ""
        elif key in raw_patch:
            val = str(raw_patch.pop(key) or "").strip()
            # Keep existing secret when client submits empty or masked placeholder
            if val and not val.startswith("••••"):
                clean_patch[key] = val
    for k, v in raw_patch.items():
        if k in DEFAULT_SETTINGS:
            clean_patch[k] = v
    updated = db.update_settings(clean_patch)
    monitor.invalidate_opportunity_caches()
    return {"settings": mask_settings_for_api(updated)}


@app.post("/api/scan/now")
async def scan_now(payload: ScanRequest | None = None) -> dict[str, Any]:
    store_id = (payload.store_id or "").strip() if payload else ""
    if store_id and store_id not in monitor.adapters:
        raise HTTPException(status_code=404, detail="Tienda no encontrada")
    if monitor.paused:
        return {"status": "paused"}
    if monitor.scanning:
        return {"status": "already_running"}
    if store_id:
        monitor.trigger_store_scan(store_id)
    else:
        monitor.trigger_now()
    return {"status": "triggered"}


@app.post("/api/monitor/pause")
async def pause_monitor() -> dict[str, Any]:
    monitor.pause()
    return {"runtime": monitor.get_runtime_status()}


@app.post("/api/monitor/resume")
async def resume_monitor() -> dict[str, Any]:
    monitor.resume()
    return {"runtime": monitor.get_runtime_status()}


@app.post("/api/test-notification")
async def test_notification() -> dict[str, Any]:
    settings = db.get_settings()
    rate = fx_service.get_rate(settings.get("usd_rate_source", "bolsa"))
    async with httpx.AsyncClient(follow_redirects=False, timeout=12.0) as client:
        res = await notifier.send_test(settings, client, usd_rate=rate)
    return {"results": res}


class ChannelTestRequest(BaseModel):
    channel_kind: str = Field(..., pattern="^(vip|free)$")


class BroadcastAlertRequest(BaseModel):
    channel_kind: str = Field(default="vip", pattern="^(vip|free|both)$")


class SubscriberGrantRequest(BaseModel):
    telegram_user_id: str = Field(..., pattern=r"^\d{5,15}$")
    days: int = Field(default=30, ge=1, le=365)
    payment_provider: str = Field(default="manual", pattern="^(mercadopago|telegram_stars|whop|manual)$")
    payment_ref: str = Field(default="", max_length=120)
    amount_paid: float = Field(default=0.0, ge=0.0, le=50_000_000)
    currency: str = Field(default="ARS", pattern="^(ARS|USD|XTR|MXN|CLP|BRL|EUR)$")
    username: str = Field(default="", max_length=80)
    full_name: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=240)
    send_dm: bool = True


@app.get("/api/telegram/overview")
async def telegram_overview() -> dict[str, Any]:
    def _build() -> dict[str, Any]:
        return {
            "stats": db.get_monetization_stats(),
            "subscribers": db.list_subscribers(limit=150),
            "queue": db.list_broadcast_queue(limit=80),
        }

    return await asyncio.to_thread(_build)


@app.get("/api/country")
async def country_profile() -> dict[str, Any]:
    return {
        "code": COUNTRY.code,
        "name": COUNTRY.name,
        "currency": LOCAL_CURRENCY,
        "installments_label": COUNTRY.installments_label,
        "installments_short": COUNTRY.installments_short,
        "brand_name": COUNTRY.brand_name,
        "ml_site": COUNTRY.ml_site,
    }


@app.get("/api/telegram/users")
async def telegram_users(q: str = Query(default="", max_length=80), limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    users = await asyncio.to_thread(db.find_bot_users, q, limit)
    return {"users": users}


@app.post("/api/telegram/check-setup")
async def telegram_check_setup() -> dict[str, Any]:
    settings = db.get_settings()
    return await broadcaster.verify_bot_setup(settings)


@app.post("/api/telegram/test-channel")
async def telegram_test_channel(payload: ChannelTestRequest) -> dict[str, Any]:
    settings = db.get_settings()
    rate = fx_service.get_rate(settings.get("usd_rate_source", "bolsa"))
    return await broadcaster.send_channel_test(payload.channel_kind, settings, rate)


@app.post("/api/telegram/broadcast/{alert_id}")
async def telegram_broadcast_alert(alert_id: int, payload: BroadcastAlertRequest | None = None) -> dict[str, Any]:
    alert = await asyncio.to_thread(db.get_alert, alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail="Alerta no encontrada")
    settings = db.get_settings()
    rate = fx_service.get_rate(settings.get("usd_rate_source", "bolsa"))
    kind = payload.channel_kind if payload else "vip"
    res = broadcaster.enqueue_alert(alert, settings, usd_rate=rate, force=True, target_kind=kind)
    return {"ok": True, "enqueued": res}


@app.post("/api/telegram/queue/{queue_id}/cancel")
async def telegram_queue_cancel(queue_id: int) -> dict[str, Any]:
    ok = await asyncio.to_thread(db.cancel_broadcast, queue_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Elemento pendiente no encontrado")
    return {"ok": True}


@app.post("/api/telegram/queue/{queue_id}/send-now")
async def telegram_queue_send_now(queue_id: int) -> dict[str, Any]:
    from .db import utcnow_iso

    ok = await asyncio.to_thread(db.reschedule_broadcast_now, queue_id, utcnow_iso())
    if not ok:
        raise HTTPException(status_code=404, detail="Elemento pendiente no encontrado")
    broadcaster.wake()
    return {"ok": True}


@app.post("/api/telegram/subscribers")
async def telegram_grant_subscriber(payload: SubscriberGrantRequest) -> dict[str, Any]:
    settings = db.get_settings()
    async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
        return await subscriptions.grant_vip_access(
            client,
            settings,
            telegram_user_id=payload.telegram_user_id,
            days=payload.days,
            payment_provider=payload.payment_provider,
            payment_ref=payload.payment_ref,
            amount_paid=payload.amount_paid,
            currency=payload.currency,
            username=payload.username,
            full_name=payload.full_name,
            notes=payload.notes,
            send_dm=payload.send_dm,
            notify_owner=False,
        )


@app.post("/api/telegram/subscribers/{telegram_user_id}/resend-invite")
async def telegram_resend_invite(telegram_user_id: str) -> dict[str, Any]:
    if not telegram_user_id.isdigit():
        raise HTTPException(status_code=400, detail="Telegram User ID inválido")
    settings = db.get_settings()
    async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
        return await subscriptions.resend_invite(client, settings, telegram_user_id)


@app.post("/api/telegram/subscribers/{telegram_user_id}/revoke")
async def telegram_revoke_subscriber(telegram_user_id: str) -> dict[str, Any]:
    if not telegram_user_id.isdigit():
        raise HTTPException(status_code=400, detail="Telegram User ID inválido")
    settings = db.get_settings()
    async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
        return await subscriptions.revoke_vip_access(
            client, settings, telegram_user_id, status="revoked", reason="Baja desde panel"
        )


@app.get("/api/events")
async def sse_events(request: Request) -> StreamingResponse:
    q = event_bus.subscribe()

    async def stream():
        try:
            init_payload = json.dumps(monitor.get_runtime_status(), ensure_ascii=False)
            yield f"event: status\ndata: {init_payload}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"event: {msg['type']}\ndata: {json.dumps(msg['data'], ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            event_bus.unsubscribe(q)

    return StreamingResponse(stream(), media_type="text/event-stream")
