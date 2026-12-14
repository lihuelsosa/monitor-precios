from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .adapters.mercadolibre import (
    build_ml_auth_url,
    diagnose_ml_token,
    exchange_ml_code,
    generate_pkce_pair,
)
from .analytics import HUNTING_PROFILES, compute_csi_present_value
from .db import Database
from .fx import FxService
from .market import find_cross_store_matches
from .monitor import PriceMonitorService
from .notifier import EventBus, Notifier
from .stores_catalog import DEFAULT_STORES
from .telegram_bot import TelegramCommandBot

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
STATIC_DIR = ROOT_DIR / "static"

db = Database(DATA_DIR / "monitor.db")
event_bus = EventBus()
notifier = Notifier(event_bus)
fx_service = FxService()
monitor = PriceMonitorService(db, event_bus, notifier, fx_service)
telegram_bot = TelegramCommandBot(db, monitor, fx_service)
_ml_pkce_state: dict[str, str] = {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    monitor.start()
    telegram_bot.start()
    try:
        yield
    finally:
        await telegram_bot.stop()
        await monitor.stop()


app = FastAPI(title="Monitor de Precios", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class WatchRuleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    rule_type: str = Field(default="keyword", pattern="^(keyword|url)$")
    keyword: str = ""
    exclude_keywords: str = ""
    target_url: str = ""
    store_id: str = ""
    max_price: float | None = None
    max_price_usd: float | None = None
    min_drop_pct: float = 25.0
    enabled: bool = True


class WatchRuleToggle(BaseModel):
    enabled: bool


class QuickFollowRequest(BaseModel):
    product_key: str
    min_drop_pct: float = 15.0
    max_price: float | None = None


class ProbeUrlRequest(BaseModel):
    url: str = Field(..., min_length=4)


class ScanRequest(BaseModel):
    store_id: str | None = None


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
async def get_status() -> dict[str, Any]:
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
            "enabled_stores": sum(1 for s in stores_info if s["enabled"]),
        },
        "stores": stores_info,
    }


@app.get("/api/alerts")
async def list_alerts(
    only_unacked: bool = False,
    alert_type: str = "",
    store_id: str = "",
    sort_by: str = "recent",
    limit: int = Query(default=120, ge=1, le=500),
) -> dict[str, Any]:
    items = db.list_alerts(
        only_unacked=only_unacked,
        alert_type=alert_type,
        store_id=store_id,
        sort_by=sort_by,
        limit=limit,
    )
    return {"items": items}


@app.post("/api/alerts/{alert_id}/ack")
async def ack_alert(alert_id: int) -> dict[str, Any]:
    db.ack_alert(alert_id)
    return {"ok": True}


@app.post("/api/alerts/ack-all")
async def ack_all_alerts() -> dict[str, Any]:
    db.ack_all_alerts()
    return {"ok": True}


@app.get("/api/changes")
async def list_changes(
    direction: str = "drop",
    store_id: str = "",
    min_pct: float = 5.0,
    limit: int = Query(default=100, ge=1, le=300),
) -> dict[str, Any]:
    items = db.list_recent_changes(direction=direction, store_id=store_id, min_pct=min_pct, limit=limit)
    return {"items": items}


@app.get("/api/sniper-radar")
async def get_sniper_radar() -> dict[str, Any]:
    benchmarks = await asyncio.to_thread(monitor.get_spec_benchmarks_sync)
    return {"benchmarks": benchmarks}


@app.get("/api/opportunities")
async def list_opportunities(
    min_savings: float = 35.0,
    min_csi: int = 0,
    store_id: str = "",
    limit: int = Query(default=60, ge=1, le=120),
) -> dict[str, Any]:
    market_deals = await asyncio.to_thread(monitor.get_opportunities_sync, 80)
    filtered_deals = [
        d for d in market_deals
        if d["savings_pct"] >= min_savings
        and int(d.get("max_csi") or 0) >= min_csi
        and (not store_id or d["store_id"] == store_id)
    ][:limit]
    atls = await asyncio.to_thread(db.list_all_time_lows, 40)
    filtered_atls = [
        p for p in atls
        if int(p.get("max_csi") or 0) >= min_csi
        and (not store_id or p["store_id"] == store_id)
    ][:limit]
    return {"market_deals": filtered_deals, "all_time_lows": filtered_atls}


@app.get("/api/products")
async def list_products(
    search: str = "",
    store_id: str = "",
    category_group: str = "",
    min_discount: float = 0.0,
    min_csi: int = 0,
    only_in_stock: bool = True,
    official_only: bool = False,
    only_all_time_low: bool = False,
    sort_by: str = "drop",
    limit: int = Query(default=100, ge=1, le=300),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return db.list_products(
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
    product = db.get_product(product_key)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    history = db.get_product_history(product_key, limit=120)
    return {"product": product, "history": history}


@app.get("/api/products/{product_key:path}/compare")
async def product_compare(product_key: str) -> dict[str, Any]:
    product = db.get_product(product_key)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    settings = db.get_settings()
    csi_rate = float(settings.get("csi_monthly_rate_pct", 2.5))
    all_prods = await asyncio.to_thread(db.list_all_in_stock_products)
    by_key = {p["product_key"]: p for p in all_prods}
    matches = await asyncio.to_thread(find_cross_store_matches, product, all_prods, 12)
    for m in matches:
        full = by_key.get(m["product_key"], {})
        max_csi = int(full.get("max_csi") or 0)
        csi_val = float(full.get("csi_value") or 0.0)
        eff_p, fin_pct = compute_csi_present_value(m["current_price"], max_csi, csi_val, csi_rate)
        m["max_csi"] = max_csi
        m["csi_value"] = csi_val
        m["effective_price"] = eff_p
        m["financial_savings_pct"] = fin_pct
    return {"product": product, "matches": matches}


@app.get("/api/products/{product_key:path}/check-delivery")
async def product_check_delivery(product_key: str, postal_code: str = "") -> dict[str, Any]:
    product = db.get_product(product_key)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    return await monitor.check_product_delivery(product, postal_code=postal_code or None)


@app.get("/api/export/products.csv")
async def export_products_csv(
    search: str = "",
    store_id: str = "",
    category_group: str = "",
    min_discount: float = 0.0,
    min_csi: int = 0,
    only_in_stock: bool = True,
    official_only: bool = False,
    only_all_time_low: bool = False,
    sort_by: str = "drop",
) -> Response:
    data = db.list_products(
        search=search,
        store_id=store_id,
        category_group=category_group,
        min_discount=min_discount,
        min_csi=min_csi,
        only_in_stock=only_in_stock,
        official_only=official_only,
        only_all_time_low=only_all_time_low,
        sort_by=sort_by,
        limit=2500,
        offset=0,
    )
    settings = db.get_settings()
    rate = fx_service.get_rate(settings.get("usd_rate_source", "bolsa"))
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Tienda",
            "Vendedor",
            "Producto",
            "Marca",
            "Categoría",
            "Precio ARS",
            "Precio USD",
            "Cuotas Sin Interés",
            "Valor Cuota ARS",
            "Precio Lista ARS",
            "Mediana Histórica ARS",
            "Caída Histórica %",
            "Descuento vs Lista %",
            "Mínimo Histórico",
            "En Stock",
            "URL",
            "Link Carrito",
        ]
    )
    for p in data["items"]:
        usd = round(float(p["current_price"]) / rate, 1) if rate > 0 else ""
        writer.writerow(
            [
                p["store_name"],
                p["seller_name"],
                p["title"],
                p["brand"],
                p["category"],
                p["current_price"],
                usd,
                p.get("max_csi") or 0,
                p.get("csi_value") or "",
                p["list_price"] or "",
                p["median_price"],
                p["drop_from_median_pct"],
                p["list_discount_pct"],
                "Sí" if p.get("is_all_time_low") else "No",
                "Sí" if p["in_stock"] else "No",
                p["url"],
                p.get("cart_url") or "",
            ]
        )
    content = "\ufeff" + buf.getvalue()
    return Response(
        content=content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="monitor_precios.csv"'},
    )


@app.get("/api/backup/rules.json")
async def export_rules_backup() -> Response:
    rules = db.list_watch_rules()
    clean = [
        {
            "name": r["name"],
            "rule_type": r["rule_type"],
            "keyword": r["keyword"],
            "exclude_keywords": r["exclude_keywords"],
            "target_url": r["target_url"],
            "store_id": r["store_id"],
            "max_price": r["max_price"],
            "max_price_usd": r.get("max_price_usd"),
            "min_drop_pct": r["min_drop_pct"],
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
async def import_rules_backup(payload: dict[str, Any]) -> dict[str, Any]:
    incoming = payload.get("rules")
    if not isinstance(incoming, list):
        raise HTTPException(status_code=400, detail="Formato inválido: falta la lista 'rules'")
    existing = db.list_watch_rules()
    existing_sigs = {
        (r["rule_type"], r["keyword"].lower(), r["target_url"].lower(), r["store_id"].lower())
        for r in existing
    }
    imported = 0
    for item in incoming:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        sig = (
            str(item.get("rule_type", "keyword")),
            str(item.get("keyword", "")).strip().lower(),
            str(item.get("target_url", "")).strip().lower(),
            str(item.get("store_id", "")).strip().lower(),
        )
        if sig in existing_sigs:
            continue
        db.create_watch_rule(item)
        existing_sigs.add(sig)
        imported += 1
    return {"imported": imported, "total": len(db.list_watch_rules())}


@app.get("/api/watch-rules")
async def get_watch_rules() -> dict[str, Any]:
    return {"items": db.list_watch_rules()}


@app.post("/api/watch-rules")
async def create_watch_rule(payload: WatchRuleCreate) -> dict[str, Any]:
    if payload.rule_type == "keyword" and not payload.keyword.strip():
        raise HTTPException(status_code=400, detail="Ingresá al menos una palabra clave")
    if payload.rule_type == "url" and not payload.target_url.strip():
        raise HTTPException(status_code=400, detail="Ingresá la URL del producto")
    rule = db.create_watch_rule(payload.model_dump())
    return {"item": rule}


@app.post("/api/watch-rules/quick-follow")
async def quick_follow_product(payload: QuickFollowRequest) -> dict[str, Any]:
    product = db.get_product(payload.product_key)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    rule = db.create_watch_rule(
        {
            "name": product["title"][:90],
            "rule_type": "url",
            "target_url": product["url"],
            "store_id": product["store_id"],
            "max_price": payload.max_price,
            "min_drop_pct": payload.min_drop_pct,
            "enabled": True,
        }
    )
    return {"item": rule}


@app.patch("/api/watch-rules/{rule_id}")
async def toggle_watch_rule(rule_id: int, payload: WatchRuleToggle) -> dict[str, Any]:
    updated = db.toggle_watch_rule(rule_id, payload.enabled)
    if not updated:
        raise HTTPException(status_code=404, detail="Regla no encontrada")
    return {"item": updated}


@app.delete("/api/watch-rules/{rule_id}")
async def delete_watch_rule(rule_id: int) -> dict[str, Any]:
    db.delete_watch_rule(rule_id)
    return {"ok": True}


@app.post("/api/probe-url")
async def probe_url(payload: ProbeUrlRequest) -> dict[str, Any]:
    snap = await monitor.probe_url(payload.url)
    if snap is None:
        raise HTTPException(
            status_code=404,
            detail="No se pudo leer el producto desde esa URL (verificá que sea de una tienda soportada).",
        )
    return {
        "store_id": snap.store_id,
        "store_name": snap.store_name,
        "title": snap.title,
        "price": snap.price,
        "list_price": snap.list_price,
        "in_stock": snap.in_stock,
        "url": snap.url,
        "seller_name": snap.seller_name,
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
    event_bus.publish("status", monitor.get_runtime_status())
    return {"profile": profile_id, "settings": updated}


@app.post("/api/simulate-bug")
async def simulate_bug() -> dict[str, Any]:
    settings = db.get_settings()
    rate = fx_service.get_rate(settings.get("usd_rate_source", "bolsa"))
    sim_alert = {
        "id": 0,
        "product_key": "sim:ps5-bug",
        "store_id": "fravega",
        "store_name": "Simulación (Frávega)",
        "title": "Consola PlayStation 5 Slim 1TB Digital (Prueba de error ÷10)",
        "url": "http://127.0.0.1:8765/",
        "cart_url": "",
        "image_url": "",
        "seller_name": "Frávega",
        "is_official_seller": 1,
        "alert_type": "price_error",
        "severity": "critical",
        "score": 98,
        "price": 199999.0,
        "reference_price": 1999999.0,
        "drop_pct": 90.0,
        "max_csi": 12,
        "csi_value": 16666.58,
        "error_tag": "Error de 1 cero (÷10)",
        "liquidity": "alta",
        "margin_ars": 1800000.0,
        "reason": f"Simulación: cayó 90.0% — Disponible para CP {settings.get('postal_code', '1425')} (envío gratis)",
        "stock_qty": 8,
        "created_at": "",
    }
    async with httpx.AsyncClient(follow_redirects=True) as client:
        res = await notifier.notify_alert(sim_alert, settings, client, usd_rate=rate)
    return {"results": res, "alert": sim_alert}


class MlOAuthStartRequest(BaseModel):
    client_id: str = Field(..., min_length=4)
    client_secret: str = ""
    redirect_uri: str = Field(..., min_length=8)
    use_pkce: bool = True


class MlOAuthExchangeRequest(BaseModel):
    code_or_url: str = Field(..., min_length=4)
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = ""
    use_pkce: bool = True


@app.post("/api/ml/oauth/start")
async def ml_oauth_start(payload: MlOAuthStartRequest) -> dict[str, Any]:
    patch: dict[str, Any] = {
        "ml_client_id": payload.client_id.strip(),
        "ml_redirect_uri": payload.redirect_uri.strip(),
        "ml_use_pkce": payload.use_pkce,
    }
    if payload.client_secret.strip():
        patch["ml_client_secret"] = payload.client_secret.strip()
    db.update_settings(patch)

    challenge: str | None = None
    if payload.use_pkce:
        verifier, challenge = generate_pkce_pair()
        _ml_pkce_state["code_verifier"] = verifier
    else:
        _ml_pkce_state.pop("code_verifier", None)

    auth_url = build_ml_auth_url(payload.client_id, payload.redirect_uri, code_challenge=challenge)
    return {"auth_url": auth_url, "pkce_enabled": payload.use_pkce}


@app.post("/api/ml/oauth/exchange")
async def ml_oauth_exchange(payload: MlOAuthExchangeRequest) -> dict[str, Any]:
    settings = db.get_settings()
    cid = (payload.client_id or settings.get("ml_client_id") or "").strip()
    csec = (payload.client_secret or settings.get("ml_client_secret") or "").strip()
    ruri = (payload.redirect_uri or settings.get("ml_redirect_uri") or "").strip()
    if not (cid and csec and ruri):
        raise HTTPException(status_code=400, detail="Faltan Client ID, Client Secret o Redirect URI.")

    verifier = _ml_pkce_state.get("code_verifier") if payload.use_pkce else None
    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            tok = await exchange_ml_code(
                client,
                client_id=cid,
                client_secret=csec,
                redirect_uri=ruri,
                code=payload.code_or_url,
                code_verifier=verifier,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        access_token = str(tok.get("access_token") or "")
        refresh_token = str(tok.get("refresh_token") or "")
        db.update_settings(
            {
                "ml_client_id": cid,
                "ml_client_secret": csec,
                "ml_redirect_uri": ruri,
                "ml_access_token": access_token,
                "ml_refresh_token": refresh_token,
                "enabled_stores": {"mercadolibre": True},
            }
        )
        diag = await diagnose_ml_token(client, access_token)

    _ml_pkce_state.pop("code_verifier", None)
    return {
        "ok": True,
        "expires_in": tok.get("expires_in"),
        "has_refresh_token": bool(refresh_token),
        "diagnostics": diag,
    }


@app.post("/api/ml/oauth/test")
async def ml_oauth_test() -> dict[str, Any]:
    settings = db.get_settings()
    token = str(settings.get("ml_access_token") or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="No hay Access Token configurado todavía.")
    async with httpx.AsyncClient(follow_redirects=True) as client:
        diag = await diagnose_ml_token(client, token)
    return {"diagnostics": diag}


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return {"settings": db.get_settings()}


@app.put("/api/settings")
async def put_settings(payload: dict[str, Any]) -> dict[str, Any]:
    updated = db.update_settings(payload)
    return {"settings": updated}


@app.post("/api/scan/now")
async def scan_now(payload: ScanRequest | None = None) -> dict[str, Any]:
    store_id = payload.store_id if payload else None
    if monitor.scanning:
        return {"status": "already_running"}
    if store_id:
        asyncio.create_task(monitor.scan_cycle(only_store_id=store_id))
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
    async with httpx.AsyncClient(follow_redirects=True) as client:
        res = await notifier.send_test(settings, client, usd_rate=rate)
    return {"results": res}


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
