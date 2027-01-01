from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

from .country import COUNTRY, LOCAL_CURRENCY
from .adapters.base import sanitize_http_url
from .notifier import (
    format_currency,
    format_usd,
    is_valid_telegram_token,
    redact_secrets,
    truncate_lines_safe,
)

if TYPE_CHECKING:
    from .db import Database
    from .fx import FxService

logger = logging.getLogger("monitor-precios.broadcast")

_CHANNEL_NUM_RE = re.compile(r"^-?\d{5,20}$")
_CHANNEL_USER_RE = re.compile(r"^@[A-Za-z0-9_]{5,32}$")
_BOT_USER_RE = re.compile(r"^@?[A-Za-z0-9_]{4,32}$")

_ALERT_KIND_LABELS: dict[str, str] = {
    "spec_outlier": "ERROR FUERA DE ESCALA",
    "digit_error": "POSIBLE FALTA DE CEROS",
    "price_error": "POSIBLE ERROR DE PRECIO",
    "market_outlier": "ANOMALÍA DE MERCADO",
    "csi_deal": COUNTRY.installments_label.upper() + " GANADORES" if COUNTRY.code == "MX" else "CUOTAS SIN INTERÉS GANADORAS",
    "historical_drop": "CAÍDA HISTÓRICA FUERTE",
    "list_discount": "DESCUENTO EXTREMO",
    "watchlist_hit": "OBJETIVO ALCANZADO",
}

_TIER_LABELS: dict[str, str] = {
    "alta": "Alto (despacho automático)",
    "media": "Medio",
    "baja": "Bajo (revisión manual)",
}


def is_valid_telegram_channel_id(raw: str) -> bool:
    s = str(raw or "").strip()
    if not s:
        return False
    return bool(_CHANNEL_NUM_RE.match(s) or _CHANNEL_USER_RE.match(s))


def _encode_telegram_url(raw_url: str) -> str:
    """Validate and percent-encode non-ASCII chars (e.g. curved quotes in Frávega slugs) for Telegram inline buttons."""
    clean = sanitize_http_url(str(raw_url or ""), reject_private=True)
    if not clean:
        return ""
    try:
        parsed = urlsplit(clean)
        path = quote(parsed.path, safe="/:@!$&'()*+,;=-._~%")
        query = quote(parsed.query, safe="=&:@!$'()*+,;/?-._~%")
        return urlunsplit((parsed.scheme, parsed.netloc, path, query, parsed.fragment))
    except ValueError:
        return clean


def _resolve_vip_cta_url(settings: dict[str, Any]) -> str:
    explicit = _encode_telegram_url(str(settings.get("tg_vip_cta_url") or "").strip())
    if explicit and explicit.startswith("https://"):
        return explicit
    bot_user = str(settings.get("tg_bot_username") or "").strip().lstrip("@")
    if bot_user and _BOT_USER_RE.match(bot_user):
        return f"https://t.me/{bot_user}?start=vip"
    return ""


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def should_enqueue_for_channel(
    alert: dict[str, Any],
    settings: dict[str, Any],
    channel_kind: str,
    *,
    force: bool = False,
) -> bool:
    kind = str(channel_kind or "").strip().lower()
    if kind not in ("vip", "free"):
        return False
    if not force:
        if int(alert.get("id") or 0) <= 0:
            return False
        if str(alert.get("alert_type") or "") == "watchlist_hit":
            return False

    token = str(settings.get("telegram_bot_token") or "").strip()
    if not is_valid_telegram_token(token):
        return False

    bot_user = str(settings.get("tg_bot_username") or "").strip().lstrip("@").lower()
    vip_cid = str(settings.get("tg_vip_channel_id") or "").strip()
    free_cid = str(settings.get("tg_free_channel_id") or "").strip()

    if kind == "vip":
        if not settings.get("tg_vip_enabled"):
            return False
        if not is_valid_telegram_channel_id(vip_cid):
            return False
        if bot_user and vip_cid.lower() == f"@{bot_user}":
            return False
        min_score = int(settings.get("tg_vip_min_score") or 0)
        return force or int(alert.get("score") or 0) >= min_score

    if not settings.get("tg_free_enabled"):
        return False
    if not is_valid_telegram_channel_id(free_cid):
        return False
    if bot_user and free_cid.lower() == f"@{bot_user}":
        return False
    if not force and settings.get("tg_vip_enabled") and vip_cid and vip_cid.lower() == free_cid.lower():
        return False
    min_score = int(settings.get("tg_free_min_score") or 0)
    return force or int(alert.get("score") or 0) >= min_score


def format_channel_post(
    alert: dict[str, Any],
    usd_rate: float,
    settings: dict[str, Any],
    *,
    channel_kind: str,
    delay_minutes: int = 0,
    is_test: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Build clean Telegram HTML post and inline keyboard without decorative slop separators."""
    kind = str(channel_kind or "vip").strip().lower()
    currency = str(settings.get("broadcast_currency") or LOCAL_CURRENCY).strip().upper()
    alert_type = str(alert.get("alert_type") or "")
    label = _ALERT_KIND_LABELS.get(alert_type, "OPORTUNIDAD DE PRECIO")
    prefix = "[PRUEBA] " if is_test else ""

    drop_pct = float(alert.get("drop_pct") or 0.0)
    price = float(alert.get("price") or 0.0)
    ref_price = float(alert.get("reference_price") or 0.0)
    margin = float(alert.get("margin_ars") or max(0.0, ref_price - price))
    score = int(alert.get("score") or 0)
    title = str(alert.get("title") or "Producto").strip()
    store = str(alert.get("store_name") or "").strip()

    price_str = format_currency(price, currency)
    if currency == "ARS" and usd_rate > 0:
        usd_s = format_usd(price, usd_rate)
        price_display = f"{price_str} ({usd_s})" if usd_s else price_str
    else:
        price_display = price_str

    ref_str = format_currency(ref_price, currency) if ref_price > 0 else ""
    margin_str = format_currency(margin, currency) if margin > 0 else ""

    lines: list[str] = [
        f"<b>{html.escape(prefix + label)} (-{drop_pct:.0f}%)</b>",
        "",
        f"<b>{html.escape(title)}</b>",
    ]
    if store:
        lines.append(f"Tienda: {html.escape(store)}")
    lines.append(f"Precio actual: <b>{html.escape(price_display)}</b>")
    if ref_str:
        if margin_str:
            lines.append(f"Referencia: {html.escape(ref_str)} (ahorro {html.escape(margin_str)})")
        else:
            lines.append(f"Referencia: {html.escape(ref_str)}")

    csi_n = int(alert.get("max_csi") or 0)
    csi_v = float(alert.get("csi_value") or 0.0)
    if csi_n >= 2 and csi_v > 0:
        lines.append(f"Financiación: {csi_n} {COUNTRY.installments_label} de {html.escape(format_currency(csi_v, currency))}")

    if kind == "vip":
        ftier = str(alert.get("fulfillment_tier") or "")
        liq = str(alert.get("liquidity") or "").strip()
        extra_bits: list[str] = []
        if ftier in _TIER_LABELS:
            extra_bits.append(f"Cumplimiento: {_TIER_LABELS[ftier]}")
        if liq:
            extra_bits.append(f"liquidez {liq}")
        if extra_bits:
            lines.append(", ".join(extra_bits))
        if score > 0:
            lines.append(f"Puntaje: {score}/100")
    else:
        shown_delay = max(1, int(delay_minutes or settings.get("tg_free_delay_minutes") or 20))
        lines.append("")
        lines.append(f"Publicado en VIP hace {shown_delay} min")

    reason = str(alert.get("reason") or "").strip()
    if kind == "vip" and reason:
        lines.append(f"Detalle: {html.escape(reason[:240])}")

    text = truncate_lines_safe("\n".join(lines), 3800)

    safe_url = _encode_telegram_url(str(alert.get("url") or ""))
    safe_cart = _encode_telegram_url(str(alert.get("cart_url") or ""))
    keyboard_rows: list[list[dict[str, str]]] = []
    if kind == "vip":
        action_row: list[dict[str, str]] = []
        if safe_url:
            action_row.append({"text": "Abrir producto", "url": safe_url})
        if safe_cart:
            action_row.append({"text": "Directo al carrito", "url": safe_cart})
        if action_row:
            keyboard_rows.append(action_row)
    else:
        if safe_url:
            keyboard_rows.append([{"text": "Ver producto", "url": safe_url}])
        cta_url = _resolve_vip_cta_url(settings)
        if cta_url:
            keyboard_rows.append([{"text": "Entrar al VIP en tiempo real", "url": cta_url}])

    reply_markup: dict[str, Any] = {"inline_keyboard": keyboard_rows} if keyboard_rows else {}
    return text, reply_markup


class TelegramBroadcaster:
    """Persisted dual-channel broadcaster for VIP (instant) and Free (delayed) Telegram channels."""

    MAX_FREE_AGE_MINUTES = 180
    MAX_ATTEMPTS = 3

    def __init__(self, db: Database, fx: FxService) -> None:
        self.db = db
        self.fx = fx
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._wake.clear()
            self._task = asyncio.create_task(self._worker_loop(), name="telegram-broadcaster-loop")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    def wake(self) -> None:
        self._wake.set()

    def enqueue_alert(
        self,
        alert: dict[str, Any],
        settings: dict[str, Any],
        usd_rate: float = 0.0,
        *,
        force: bool = False,
        target_kind: str = "both",
    ) -> dict[str, bool]:
        alert_id = int(alert.get("id") or 0)
        if alert_id <= 0:
            return {"vip": False, "free": False}
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")
        delay_min = max(1, int(settings.get("tg_free_delay_minutes") or 20))
        payload = {
            "alert": dict(alert),
            "usd_rate": float(usd_rate or 0.0),
            "delay_minutes": delay_min,
        }

        kinds = ("vip", "free") if target_kind == "both" else (str(target_kind).strip().lower(),)
        out: dict[str, bool] = {"vip": False, "free": False}
        for kind in kinds:
            if not should_enqueue_for_channel(alert, settings, kind, force=force):
                continue
            sched_dt = now_dt if kind == "vip" else (now_dt + timedelta(minutes=delay_min))
            row = self.db.enqueue_broadcast(
                alert_id=alert_id,
                channel_kind=kind,
                product_key=str(alert.get("product_key") or ""),
                payload_dict=payload,
                scheduled_at=sched_dt.isoformat(timespec="seconds") if kind == "free" else now_iso,
            )
            if row is not None:
                out[kind] = True
        if out["vip"] or out["free"]:
            self._wake.set()
        return out

    async def _post_telegram_with_retry(
        self, client: httpx.AsyncClient, url: str, body: dict[str, Any], *, max_retries: int = 2
    ) -> httpx.Response:
        resp: httpx.Response | None = None
        for attempt in range(max_retries + 1):
            resp = await client.post(url, json=body, timeout=15.0, follow_redirects=False)
            if resp.status_code == 429 and attempt < max_retries:
                retry_after = 2.0
                try:
                    data = resp.json()
                    retry_after = float(((data.get("parameters") or {}).get("retry_after")) or 2.0)
                except Exception:
                    try:
                        retry_after = float(resp.headers.get("Retry-After") or 2.0)
                    except ValueError:
                        pass
                await asyncio.sleep(min(15.0, max(1.0, retry_after)))
                continue
            return resp
        assert resp is not None
        return resp

    async def _send_channel_message(
        self,
        client: httpx.AsyncClient,
        token: str,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any],
        image_url: str = "",
    ) -> tuple[bool, int | None, str]:
        base = f"https://api.telegram.org/bot{token}"
        safe_img = sanitize_http_url(image_url, reject_private=True)
        if safe_img and safe_img.startswith("https://") and len(text) <= 1000:
            photo_body: dict[str, Any] = {
                "chat_id": chat_id,
                "photo": safe_img,
                "caption": text,
                "parse_mode": "HTML",
            }
            if reply_markup:
                photo_body["reply_markup"] = reply_markup
            try:
                resp = await self._post_telegram_with_retry(client, f"{base}/sendPhoto", photo_body)
                if resp.status_code == 200:
                    mid = ((resp.json().get("result")) or {}).get("message_id")
                    return True, int(mid) if mid is not None else None, ""
                logger.info(
                    "sendPhoto fallback to sendMessage (HTTP %s): %s",
                    resp.status_code,
                    redact_secrets(resp.text[:120]),
                )
            except Exception as exc:
                logger.info("sendPhoto fallback to sendMessage (%s)", redact_secrets(type(exc).__name__))

        msg_body: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }
        if reply_markup:
            msg_body["reply_markup"] = reply_markup
        try:
            resp = await self._post_telegram_with_retry(client, f"{base}/sendMessage", msg_body)
            if resp.status_code == 200:
                mid = ((resp.json().get("result")) or {}).get("message_id")
                return True, int(mid) if mid is not None else None, ""
            if resp.status_code == 400:
                plain = re.sub(r"<[^>]+>", "", text)[:3900]
                fallback_body: dict[str, Any] = {
                    "chat_id": chat_id,
                    "text": plain,
                    "disable_web_page_preview": False,
                }
                if reply_markup:
                    fallback_body["reply_markup"] = reply_markup
                resp2 = await self._post_telegram_with_retry(client, f"{base}/sendMessage", fallback_body)
                if resp2.status_code == 200:
                    mid = ((resp2.json().get("result")) or {}).get("message_id")
                    return True, int(mid) if mid is not None else None, ""
                return False, None, redact_secrets(f"http {resp2.status_code}: {resp2.text[:140]}")
            return False, None, redact_secrets(f"http {resp.status_code}: {resp.text[:140]}")
        except Exception as exc:
            return False, None, redact_secrets(f"error: {type(exc).__name__}")

    async def process_due_once(self, client: httpx.AsyncClient) -> int:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")
        due_items = await asyncio.to_thread(self.db.list_due_broadcasts, now_iso, 20)
        if not due_items:
            return 0

        settings = self.db.get_settings()
        token = str(settings.get("telegram_bot_token") or "").strip()
        if not is_valid_telegram_token(token):
            return 0

        sent_count = 0
        max_free_per_hour = max(1, int(settings.get("tg_free_max_per_hour") or 6))
        hour_ago_iso = (now_dt - timedelta(hours=1)).isoformat(timespec="seconds")
        free_sent_last_hour = await asyncio.to_thread(self.db.count_sent_broadcasts_since, "free", hour_ago_iso)

        for item in due_items:
            qid = int(item["id"])
            kind = str(item["channel_kind"] or "vip").lower()
            chat_id = str(
                settings.get("tg_vip_channel_id") if kind == "vip" else settings.get("tg_free_channel_id")
            ).strip()
            if not is_valid_telegram_channel_id(chat_id):
                await asyncio.to_thread(
                    self.db.mark_broadcast_status, qid, "skipped", error_message=f"Canal {kind} no configurado"
                )
                continue

            if kind == "free":
                created_dt = _parse_iso_utc(item.get("created_at"))
                if created_dt and (now_dt - created_dt) > timedelta(minutes=self.MAX_FREE_AGE_MINUTES):
                    await asyncio.to_thread(
                        self.db.mark_broadcast_status,
                        qid,
                        "skipped",
                        error_message="Expirada por demora > 3 h",
                        increment_attempts=False,
                    )
                    continue
                if free_sent_last_hour >= max_free_per_hour:
                    await asyncio.to_thread(
                        self.db.mark_broadcast_status,
                        qid,
                        "skipped",
                        error_message="Tope horario alcanzado",
                        increment_attempts=False,
                    )
                    continue

            try:
                payload = json.loads(item.get("payload_json") or "{}")
            except json.JSONDecodeError:
                await asyncio.to_thread(
                    self.db.mark_broadcast_status, qid, "failed", error_message="Payload JSON inválido"
                )
                continue

            alert = payload.get("alert") if isinstance(payload, dict) else None
            if not isinstance(alert, dict):
                await asyncio.to_thread(
                    self.db.mark_broadcast_status, qid, "failed", error_message="Alerta ausente en cola"
                )
                continue

            usd_rate = float(payload.get("usd_rate") or self.fx.get_rate(settings.get("usd_rate_source", "bolsa")))
            delay_min = int(payload.get("delay_minutes") or settings.get("tg_free_delay_minutes") or 20)
            text, reply_markup = format_channel_post(
                alert, usd_rate, settings, channel_kind=kind, delay_minutes=delay_min
            )
            ok, msg_id, err = await self._send_channel_message(
                client, token, chat_id, text, reply_markup, str(alert.get("image_url") or "")
            )
            if ok:
                await asyncio.to_thread(
                    self.db.mark_broadcast_status, qid, "sent", message_id=msg_id, error_message=""
                )
                sent_count += 1
                if kind == "free":
                    free_sent_last_hour += 1
            else:
                attempts_now = int(item.get("attempts") or 0) + 1
                next_status = "failed" if attempts_now >= self.MAX_ATTEMPTS else "pending"
                await asyncio.to_thread(
                    self.db.mark_broadcast_status, qid, next_status, error_message=err
                )
        return sent_count

    async def send_channel_test(
        self, channel_kind: str, settings: dict[str, Any], usd_rate: float
    ) -> dict[str, Any]:
        kind = str(channel_kind or "vip").strip().lower()
        if kind not in ("vip", "free"):
            return {"ok": False, "error": "Canal inválido"}
        token = str(settings.get("telegram_bot_token") or "").strip()
        if not is_valid_telegram_token(token):
            return {"ok": False, "error": "Falta token de Telegram válido"}
        chat_id = str(
            settings.get("tg_vip_channel_id") if kind == "vip" else settings.get("tg_free_channel_id")
        ).strip()
        if not is_valid_telegram_channel_id(chat_id):
            return {"ok": False, "error": f"ID de canal {kind} inválido"}

        sample_alert: dict[str, Any] | None = None
        try:
            recent = await asyncio.to_thread(self.db.list_alerts, limit=1)
            for cand in recent:
                if sanitize_http_url(str(cand.get("url") or ""), reject_private=True):
                    sample_alert = dict(cand)
                    break
        except Exception:
            sample_alert = None

        if sample_alert is None:
            try:
                prods = await asyncio.to_thread(self.db.list_products, only_in_stock=True, limit=1)
                items = prods.get("items") or []
                if items and sanitize_http_url(str(items[0].get("url") or ""), reject_private=True):
                    p = items[0]
                    price = float(p.get("current_price") or 0.0)
                    ref = float(p.get("median_price") or p.get("list_price") or price)
                    sample_alert = {
                        "id": 0,
                        "store_name": p.get("store_name") or "",
                        "title": f"{p.get('title') or 'Producto'} (Vista previa del canal)",
                        "url": p.get("url") or "",
                        "cart_url": p.get("cart_url") or "",
                        "image_url": p.get("image_url") or "",
                        "alert_type": "price_error",
                        "score": 90,
                        "price": price,
                        "reference_price": ref,
                        "drop_pct": float(p.get("drop_from_median_pct") or 0.0),
                        "margin_ars": max(0.0, ref - price),
                        "max_csi": int(p.get("max_csi") or 0),
                        "csi_value": float(p.get("csi_value") or 0.0),
                        "fulfillment_tier": "alta",
                        "liquidity": "alta",
                        "reason": "Vista previa con producto real del catálogo",
                    }
            except Exception:
                sample_alert = None

        if sample_alert is None:
            sample_alert = {
                "id": 0,
                "store_name": "Tienda de prueba",
                "title": "Smart TV 55\" 4K QLED (Vista previa sin catálogo)",
                "url": "",
                "cart_url": "",
                "image_url": "",
                "alert_type": "price_error",
                "score": 94,
                "price": 249999.0,
                "reference_price": 899999.0,
                "drop_pct": 72.2,
                "margin_ars": 650000.0,
                "max_csi": 12,
                "csi_value": 20833.0,
                "fulfillment_tier": "alta",
                "liquidity": "alta",
                "reason": "Mensaje de prueba desde el panel local",
            }
        text, reply_markup = format_channel_post(
            sample_alert,
            usd_rate,
            settings,
            channel_kind=kind,
            delay_minutes=int(settings.get("tg_free_delay_minutes") or 20),
            is_test=True,
        )
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            ok, msg_id, err = await self._send_channel_message(client, token, chat_id, text, reply_markup)
        return {"ok": ok, "channel_kind": kind, "message_id": msg_id, "error": err}

    async def verify_bot_setup(self, settings: dict[str, Any]) -> dict[str, Any]:
        token = str(settings.get("telegram_bot_token") or "").strip()
        if not is_valid_telegram_token(token):
            return {"ok": False, "error": "Token de Telegram ausente o inválido"}
        base = f"https://api.telegram.org/bot{token}"
        out: dict[str, Any] = {"ok": True, "bot": None, "channels": {}}
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
            try:
                me_resp = await client.get(f"{base}/getMe")
                me_data = me_resp.json()
                if me_resp.status_code != 200 or not me_data.get("ok"):
                    return {"ok": False, "error": redact_secrets(str(me_data.get("description") or f"HTTP {me_resp.status_code}"))}
                bot_info = me_data.get("result") or {}
                bot_id = bot_info.get("id")
                out["bot"] = {
                    "id": bot_id,
                    "username": bot_info.get("username") or "",
                    "first_name": bot_info.get("first_name") or "",
                }
            except Exception as exc:
                return {"ok": False, "error": redact_secrets(type(exc).__name__)}

            for kind, key in (("vip", "tg_vip_channel_id"), ("free", "tg_free_channel_id")):
                cid = str(settings.get(key) or "").strip()
                if not cid:
                    out["channels"][kind] = {"configured": False}
                    continue
                if not is_valid_telegram_channel_id(cid):
                    out["channels"][kind] = {"configured": True, "ok": False, "error": "Formato de ID inválido"}
                    continue
                try:
                    c_resp = await client.get(f"{base}/getChat", params={"chat_id": cid})
                    c_data = c_resp.json()
                    if c_resp.status_code != 200 or not c_data.get("ok"):
                        out["channels"][kind] = {
                            "configured": True,
                            "ok": False,
                            "error": redact_secrets(str(c_data.get("description") or f"HTTP {c_resp.status_code}")),
                        }
                        continue
                    chat = c_data.get("result") or {}
                    m_resp = await client.get(
                        f"{base}/getChatMember", params={"chat_id": cid, "user_id": bot_id}
                    )
                    m_data = m_resp.json()
                    member = (m_data.get("result") or {}) if m_resp.status_code == 200 else {}
                    status = str(member.get("status") or "")
                    is_admin = status in ("administrator", "creator")
                    out["channels"][kind] = {
                        "configured": True,
                        "ok": is_admin,
                        "title": chat.get("title") or cid,
                        "username": chat.get("username") or "",
                        "status": status,
                        "can_post_messages": bool(member.get("can_post_messages") or status == "creator"),
                        "can_invite_users": bool(member.get("can_invite_users") or status == "creator"),
                        "can_restrict_members": bool(member.get("can_restrict_members") or status == "creator"),
                    }
                except Exception as exc:
                    out["channels"][kind] = {
                        "configured": True,
                        "ok": False,
                        "error": redact_secrets(type(exc).__name__),
                    }
        return out

    async def _worker_loop(self) -> None:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            while not self._stop.is_set():
                try:
                    await self.process_due_once(client)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Broadcast worker error: %s", redact_secrets(str(exc)))
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=15.0)
                except asyncio.TimeoutError:
                    pass
