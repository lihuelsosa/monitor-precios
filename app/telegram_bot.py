from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

from .adapters.base import is_safe_public_url, sanitize_http_url
from .analytics import HUNTING_PROFILES
from .country import COUNTRY, LOCAL_CURRENCY
from .notifier import format_ars, format_currency, format_usd, is_valid_telegram_token, redact_secrets, truncate_lines_safe

if TYPE_CHECKING:
    from .db import Database
    from .fx import FxService
    from .monitor import PriceMonitorService
    from .subscriptions import SubscriptionService
    from .telegram_broadcast import TelegramBroadcaster

logger = logging.getLogger("monitor-precios.telegram")

_PUBLIC_COMMANDS: frozenset[str] = frozenset({"/start", "/vip", "/planes", "/mi_estado", "/invitar", "/mi_id"})
_MEMBER_STATUSES: frozenset[str] = frozenset({"member", "administrator", "creator"})
_SOURCE_LABELS: dict[str, str] = {
    "dm": "mensaje privado al bot",
    "start": "/start en el bot",
    "button": "botón del bot",
    "payment": "pago",
    "join_free": "entró al canal gratis",
    "join_vip": "entró al canal VIP",
    "join_request": "pidió unirse a un canal",
    "group": "grupo",
}
_STARS_PAYLOAD_RE = re.compile(r"^vip_stars:(\d{5,15}):(\d+)$")
_REF_START_RE = re.compile(r"^/start(?:@\w+)?\s+ref_(\d{5,15})$", re.I)
_INVITE_START_RE = re.compile(r"^/start(?:@\w+)?\s+invitar$", re.I)
_STATUS_START_RE = re.compile(r"^/start(?:@\w+)?\s+mi_estado$", re.I)


def _parse_allowed_user_ids(raw: str) -> set[str]:
    return {tok.strip() for tok in str(raw or "").split(",") if tok.strip().isdigit()}


def _fmt_exp_ar(iso_str: str | None) -> str:
    if not iso_str:
        return "-"
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(COUNTRY.tz).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return str(iso_str)[:16]


def _channel_matches(chat: dict[str, Any], configured: str) -> bool:
    cfg = str(configured or "").strip()
    if not cfg:
        return False
    if cfg.lstrip("-").isdigit():
        return str(chat.get("id") or "") == cfg
    return str(chat.get("username") or "").lower() == cfg.lstrip("@").lower()


def _member_state(member: dict[str, Any]) -> str:
    status = str((member or {}).get("status") or "").lower()
    if status in _MEMBER_STATUSES or (status == "restricted" and member.get("is_member")):
        return "member"
    return status or "left"


def format_bot_user(u: dict[str, Any]) -> str:
    name = " ".join(filter(None, [u.get("first_name"), u.get("last_name")])).strip() or "Sin nombre"
    handle = f" (@{u['username']})" if u.get("username") else ""
    return f"{html.escape(name)}{html.escape(handle)}, ID <code>{html.escape(str(u.get('telegram_user_id')))}</code>"


def is_public_command(raw_text: str) -> bool:
    txt = (raw_text or "").strip()
    if not txt.startswith("/"):
        return False
    cmd = txt.split(maxsplit=1)[0].split("@")[0].lower()
    return cmd in _PUBLIC_COMMANDS


class TelegramCommandBot:
    """Two-way Telegram controller locked to owner chat + optional public VIP sales funnel."""

    def __init__(
        self,
        db: Database,
        monitor: PriceMonitorService,
        fx: FxService,
        *,
        broadcaster: TelegramBroadcaster | None = None,
        subscriptions: SubscriptionService | None = None,
    ) -> None:
        self.db = db
        self.monitor = monitor
        self.fx = fx
        self.broadcaster = broadcaster
        self.subscriptions = subscriptions
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._offset: int = 0

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._poll_loop(), name="telegram-bot-loop")

    async def stop(self) -> None:
        self._stop.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    @staticmethod
    def _is_authorized(msg: dict[str, Any], owner_chat: str, allowed_user_ids: set[str]) -> bool:
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id") or "").strip()
        chat_type = str(chat.get("type") or "").strip().lower()
        sender_id = str((msg.get("from") or {}).get("id") or "").strip()
        if not chat_id or chat_id != owner_chat:
            return False
        if chat_type == "private":
            return True
        if allowed_user_ids and sender_id in allowed_user_ids:
            return True
        return False

    async def _send(
        self,
        client: httpx.AsyncClient,
        token: str,
        chat_id: str,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        safe_text = truncate_lines_safe(text, 3950)
        endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "text": safe_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            body["reply_markup"] = reply_markup
        try:
            resp = await client.post(endpoint, json=body, timeout=12.0)
            if resp.status_code == 400:
                plain = re.sub(r"<[^>]+>", "", safe_text)[:3950]
                fb: dict[str, Any] = {"chat_id": chat_id, "text": plain, "disable_web_page_preview": True}
                if reply_markup:
                    fb["reply_markup"] = reply_markup
                resp2 = await client.post(endpoint, json=fb, timeout=12.0)
                if resp2.status_code != 200:
                    logger.warning("Telegram reply fallback failed HTTP %s", resp2.status_code)
            elif resp.status_code != 200:
                logger.warning("Telegram reply failed HTTP %s: %s", resp.status_code, redact_secrets(resp.text[:120]))
        except Exception as exc:
            logger.warning("Telegram reply failed: %s", redact_secrets(type(exc).__name__))

    async def _answer_callback(
        self, client: httpx.AsyncClient, token: str, callback_id: str, text: str = "", *, show_alert: bool = False
    ) -> None:
        if not callback_id:
            return
        try:
            await client.post(
                f"https://api.telegram.org/bot{token}/answerCallbackQuery",
                json={"callback_query_id": callback_id, "text": text[:190], "show_alert": show_alert},
                timeout=10.0,
            )
        except Exception:
            pass

    async def _send_stars_invoice(
        self, client: httpx.AsyncClient, token: str, user_id: str, settings: dict[str, Any]
    ) -> bool:
        stars = int(settings.get("tg_vip_price_stars") or 0)
        days = max(1, int(settings.get("tg_vip_duration_days") or 30))
        brand = str(settings.get("broadcast_brand_name") or "Alertas VIP").strip()
        if stars <= 0:
            return False
        payload = {
            "chat_id": user_id,
            "title": f"{brand} ({days} días)"[:32],
            "description": f"Acceso por {days} días al canal privado con alertas en tiempo real y link directo al carrito."[:255],
            "payload": f"vip_stars:{user_id}:{days}",
            "provider_token": "",
            "currency": "XTR",
            "prices": [{"label": f"VIP {days} días", "amount": stars}],
        }
        try:
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendInvoice",
                json=payload,
                timeout=12.0,
            )
            if resp.status_code != 200:
                logger.warning("sendInvoice HTTP %s: %s", resp.status_code, redact_secrets(resp.text[:160]))
                return False
            return True
        except Exception as exc:
            logger.warning("sendInvoice failed: %s", redact_secrets(type(exc).__name__))
            return False

    def build_plans_message(self, settings: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        brand = str(settings.get("broadcast_brand_name") or COUNTRY.brand_name).strip()
        days = max(1, int(settings.get("tg_vip_duration_days") or 30))
        price_ars = float(settings.get("tg_vip_price_ars") or 9900)
        currency = str(settings.get("broadcast_currency") or LOCAL_CURRENCY).upper()
        stars = int(settings.get("tg_vip_price_stars") or 0)
        delay_min = max(1, int(settings.get("tg_free_delay_minutes") or 20))
        mp_ready = bool(str(settings.get("mp_access_token") or "").strip()) or bool(
            sanitize_http_url(str(settings.get("mp_payment_link") or ""), reject_private=True)
        )
        whop_url = sanitize_http_url(str(settings.get("whop_checkout_url") or ""), reject_private=True)

        price_line = f"Plan {days} días: <b>{html.escape(format_currency(price_ars, currency))}</b>"
        whop_usd = float(settings.get("whop_price_usd") or 0.0)
        if whop_usd > 0 and str(settings.get("whop_plan_id") or "").strip():
            price_line += f" o <b>US$ {whop_usd:g}</b> con tarjeta"
        if stars > 0:
            price_line += f" o <b>{stars} Stars</b>"

        text = (
            f"<b>{html.escape(brand)} VIP</b>\n\n"
            f"Alertas en tiempo real (sin los {delay_min} min de espera del canal gratis) sobre errores de precio, "
            f"caídas reales y {COUNTRY.installments_label} en {COUNTRY.stores_pitch}, con stock verificado y link directo al carrito.\n\n"
            f"{price_line}\n\n"
            "Elegí tu medio de pago:"
        )
        rows: list[list[dict[str, str]]] = []
        if mp_ready:
            rows.append(
                [{"text": f"Pagar en {currency} (Mercado Pago)", "callback_data": "sub:buy_mp"}]
            )
        if stars > 0:
            rows.append(
                [{"text": f"Pagar con Telegram Stars ({stars} Stars)", "callback_data": "sub:buy_stars"}]
            )
        whop_api_ready = bool(str(settings.get("whop_api_key") or "").strip() and str(settings.get("whop_plan_id") or "").strip())
        if whop_api_ready:
            rows.append([{"text": "Pagar con tarjeta en USD (Whop)", "callback_data": "sub:buy_whop"}])
        elif whop_url and whop_url.startswith("https://"):
            rows.append([{"text": "Pagar en USD (Whop)", "url": whop_url}])
        if settings.get("tg_referral_enabled", True) and str(settings.get("tg_bot_username") or "").strip():
            rdays = max(1, int(settings.get("tg_referral_reward_days") or 7))
            rows.append([{"text": f"Ganar {rdays} días VIP gratis (Invitar amigos)", "callback_data": "sub:referral"}])
        rows.append([{"text": "Mi estado VIP", "callback_data": "sub:status"}])
        return text, {"inline_keyboard": rows}

    def build_referral_message(self, user_id: str, settings: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        bot_user = str(settings.get("tg_bot_username") or "").strip().lstrip("@")
        needed = max(1, int(settings.get("tg_referral_needed") or 3))
        reward_days = max(1, int(settings.get("tg_referral_reward_days") or 7))
        max_rewards = max(1, int(settings.get("tg_referral_max_rewards") or 3))
        free_channel = str(settings.get("tg_free_channel_id") or "@cazadorpreciosar").strip()
        stats = self.db.get_referral_stats(user_id)
        rewards_earned = stats["rewarded_total"] // needed
        progress = stats["verified_unrewarded"]
        ref_link = f"https://t.me/{bot_user}?start=ref_{user_id}" if bot_user else ""
        share_text = f"Mirá este canal de alertas de errores de precio y {COUNTRY.installments_label} en {COUNTRY.share_pitch} ({free_channel}):"
        share_url = (
            f"https://t.me/share/url?url={quote(ref_link, safe='')}&text={quote(share_text, safe='')}"
            if ref_link
            else ""
        )

        text = (
            f"<b>Invitá {needed} amigos y ganá {reward_days} días de VIP gratis</b>\n\n"
            f"Cada amigo que entre con tu enlace y se sume a {html.escape(free_channel)} te suma 1 invitación verificada.\n"
            f"Progreso actual: <b>{progress} de {needed}</b> amigos verificados\n"
            f"Premios ganados: <b>{rewards_earned} de {max_rewards}</b>\n\n"
            + (f"Tu enlace personal:\n<code>{html.escape(ref_link)}</code>" if ref_link else "El bot aún no tiene usuario configurado.")
        )
        rows: list[list[dict[str, str]]] = []
        if share_url:
            rows.append([{"text": "Compartir mi enlace", "url": share_url}])
        rows.append([{"text": "Ver planes VIP", "callback_data": "sub:plans"}])
        return text, {"inline_keyboard": rows}

    async def _is_member_of_free_channel(
        self, client: httpx.AsyncClient, token: str, free_channel_id: str, user_id: str
    ) -> bool:
        if not (token and free_channel_id and str(user_id or "").isdigit()):
            return False
        try:
            resp = await client.get(
                f"https://api.telegram.org/bot{token}/getChatMember",
                params={"chat_id": free_channel_id, "user_id": int(user_id)},
                timeout=10.0,
            )
            data = resp.json()
            if resp.status_code != 200 or not data.get("ok"):
                return False
            status = str(((data.get("result")) or {}).get("status") or "").lower()
            return status in ("member", "administrator", "creator")
        except Exception:
            return False

    async def _try_verify_referral(
        self, client: httpx.AsyncClient, token: str, referred_uid: str, settings: dict[str, Any]
    ) -> tuple[bool, str]:
        if not settings.get("tg_referral_enabled", True):
            return False, "disabled"
        pending_ref = await asyncio.to_thread(self.db.get_pending_referrer, referred_uid)
        if not pending_ref:
            return False, "no_pending"
        free_channel = str(settings.get("tg_free_channel_id") or "").strip()
        is_member = await self._is_member_of_free_channel(client, token, free_channel, referred_uid)
        if not is_member:
            return False, "not_member"

        needed = max(1, int(settings.get("tg_referral_needed") or 3))
        reward_days = max(1, int(settings.get("tg_referral_reward_days") or 7))
        max_rewards = max(1, int(settings.get("tg_referral_max_rewards") or 3))
        res = await asyncio.to_thread(
            self.db.verify_and_check_referral_reward, referred_uid, needed=needed, max_rewards=max_rewards
        )
        if not res.get("verified_now"):
            return False, "already_verified"

        ref_uid = str(res["referrer_user_id"])
        if res.get("reward_unlocked") and self.subscriptions is not None:
            earned = int(res["rewards_earned"])
            await self.subscriptions.grant_vip_access(
                client,
                settings,
                telegram_user_id=ref_uid,
                days=reward_days,
                payment_provider="referral",
                payment_ref=f"ref:{ref_uid}:{earned}",
                amount_paid=0.0,
                currency=LOCAL_CURRENCY,
                notes=f"Premio referidos ({earned}/{max_rewards})",
                send_dm=True,
                notify_owner=True,
            )
            return True, "rewarded"

        prog = int(res.get("progress") or 0)
        await self._send(
            client,
            token,
            ref_uid,
            f"<b>Sumaste 1 amigo verificado</b>\n\nLlevás <b>{prog} de {needed}</b> para ganar {reward_days} días de VIP gratis.",
        )
        return True, "verified"

    def build_subscriber_status_message(self, user_id: str, settings: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        sub = self.db.get_subscriber(user_id)
        if sub and sub.get("status") == "active":
            exp_txt = _fmt_exp_ar(sub.get("expires_at"))
            text = (
                "<b>Tu acceso VIP está activo</b>\n\n"
                f"Vencimiento: <b>{html.escape(exp_txt)}</b> ({COUNTRY.tz_label})\n"
                f"Medio registrado: {html.escape(str(sub.get('payment_provider') or 'manual'))}"
            )
            markup = {"inline_keyboard": [[{"text": "Renovar o sumar días", "callback_data": "sub:plans"}]]}
            return text, markup
        status_desc = "vencido" if (sub and sub.get("status") == "expired") else "inactivo"
        text = (
            f"<b>Estado VIP: {status_desc}</b>\n\n"
            "Todavía no tenés un plan activo. Tocá el botón de abajo para ver los medios de pago."
        )
        markup = {"inline_keyboard": [[{"text": "Ver planes VIP", "callback_data": "sub:plans"}]]}
        return text, markup

    def handle_command_text(self, raw_text: str) -> str:
        """Admin command router (run off event loop via asyncio.to_thread)."""
        txt = (raw_text or "").strip()
        if not txt.startswith("/"):
            return ""
        parts = txt.split(maxsplit=1)
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        settings = self.db.get_settings()
        rate = self.fx.get_rate(settings.get("usd_rate_source", "bolsa"))

        if cmd in ("/start", "/ayuda", "/help"):
            return (
                "<b>Monitor de Precios — Comandos</b>\n"
                "/estado — Resumen en vivo, modo Turbo y escudo\n"
                "/buscar <i>texto</i> — 6 precios más baratos en todas las tiendas\n"
                "/ofertas — Mejores oportunidades debajo del mercado\n"
                f"/seguir <i>palabra o URL</i> [precio o 550usd] — Crea regla en {LOCAL_CURRENCY} o USD\n"
                "/perfil <i>sniper|arbitrage|deals</i> — Cambia perfil de caza\n"
                "/reglas — Lista tus reglas activas\n"
                "/escanear — Dispara un escaneo inmediato\n"
                "/pausar o /reanudar — Controla el monitoreo\n"
                "/vip_stats — Métricas de suscriptores, ingresos y cola\n"
                "/vip_lista — Suscriptores VIP activos y recientes\n"
                "/usuarios [<i>nombre o @usuario</i>] — Busca IDs de la gente que pasó por el bot o los canales\n"
                "/vip_alta <i>user_id o @usuario</i> [dias] [nota] — Otorga VIP y envía link único\n"
                "/vip_baja <i>user_id o @usuario</i> — Expulsa del VIP y marca baja\n"
                "/difundir <i>alert_id</i> — Encola una alerta en VIP/Gratis"
            )

        if cmd == "/vip_stats":
            ms = self.db.get_monetization_stats()
            rev = ms["revenue_30d"]
            return (
                "<b>Resumen VIP (30 días)</b>\n"
                f"VIP activos: {ms['active_subscribers']} (vencen en 48 h: {ms['expiring_48h']})\n"
                f"Ingresos {LOCAL_CURRENCY}: {format_ars(rev.get(LOCAL_CURRENCY, 0.0))}\n"
                f"Ingresos USD: {format_currency(rev.get('USD', 0.0), 'USD')}\n"
                f"Ingresos Stars: {int(rev.get('XTR', 0))} XTR\n"
                f"Enviados hoy: VIP {ms['sent_vip_today']}, Gratis {ms['sent_free_today']}\n"
                f"Pendientes en cola: VIP {ms['pending_vip']}, Gratis {ms['pending_free']}"
            )

        if cmd == "/usuarios":
            users = self.db.find_bot_users(arg, limit=15)
            if not users:
                return "No encontré a nadie con ese dato." if arg else "Todavía no se registró nadie."
            title = f"Usuarios que coinciden con {html.escape(arg)}" if arg else "Últimos usuarios"
            lines = [f"<b>{title}</b>"]
            for u in users:
                src = _SOURCE_LABELS.get(str(u.get("last_source") or ""), str(u.get("last_source") or ""))
                lines.append(f"{format_bot_user(u)}, {html.escape(src)}, visto {_fmt_exp_ar(u.get('last_seen_at'))}")
            lines.append("\nTocá un ID para copiarlo y usalo con /vip_alta.")
            return "\n".join(lines)

        if cmd == "/vip_lista":
            subs = self.db.list_subscribers(limit=15)
            if not subs:
                return "No hay suscriptores registrados todavía."
            lines = ["<b>Suscriptores VIP</b>"]
            for s in subs:
                who = f"@{s['username']}" if s.get("username") else s["telegram_user_id"]
                lines.append(
                    f"[{html.escape(s['status'])}] {html.escape(who)} (ID <code>{html.escape(s['telegram_user_id'])}</code>), "
                    f"vence {_fmt_exp_ar(s.get('expires_at'))}"
                )
            return "\n".join(lines)

        if cmd == "/difundir":
            if not arg.isdigit():
                return "Usá: <code>/difundir 123</code> (ID de la alerta)"
            alert = self.db.get_alert(int(arg))
            if not alert:
                return f"No encontré la alerta #{html.escape(arg)}."
            if self.broadcaster is None:
                return "Difusor de canales no inicializado."
            res = self.broadcaster.enqueue_alert(alert, settings, usd_rate=rate, force=True, target_kind="both")
            return f"Alerta #{alert['id']} encolada: VIP={res['vip']}, Gratis={res['free']}."

        if cmd == "/estado":
            st = self.db.get_dashboard_stats()
            rt = self.monitor.get_runtime_status()
            fx_snap = self.fx.get_snapshot()
            shield = rt.get("shield") or {}
            estado = "En pausa" if rt["paused"] else ("Escaneando" if rt["scanning"] else "Activo")
            turbo = "Sí (30 s)" if rt.get("turbo_active") else "Normal"
            tot_fmt = f"{st['total_products']:,}".replace(",", COUNTRY.thousands_sep)
            stk_fmt = f"{st['in_stock_products']:,}".replace(",", COUNTRY.thousands_sep)
            fx_line = (
                f"Dólar MEP: {format_ars(fx_snap['mep'])} / Blue: {format_ars(fx_snap['blue'])}\n"
                if COUNTRY.code == "AR"
                else f"Dólar: {fx_snap['oficial']:.2f} {LOCAL_CURRENCY}\n"
            )
            return (
                f"<b>Estado del Monitor: {estado}</b>\n"
                f"Perfil: {html.escape(str(rt.get('hunting_profile', 'sniper')))} — Turbo: {turbo}\n"
                f"Productos: {tot_fmt} ({stk_fmt} con stock)\n"
                f"Alertas sin leer: {st['unacked_alerts']} — Reglas activas: {st['active_rules']}\n"
                f"Escudo CP/caché: {shield.get('ghosts_blocked', 0)} fantasmas, "
                f"{shield.get('stale_prices_blocked', 0)} cachés viejas bloqueadas\n"
                f"{fx_line}"
                f"Oportunidades: {rt['opportunities_count']}, {COUNTRY.installments_short}: {rt['csi_deals_count']}"
            )

        if cmd == "/perfil":
            pid = arg.lower().strip()
            if pid not in HUNTING_PROFILES:
                opts = ", ".join(HUNTING_PROFILES.keys())
                return f"Usá: <code>/perfil {opts}</code> (actual: <b>{html.escape(str(settings.get('hunting_profile', 'sniper')))}</b>)"
            self.db.update_settings(HUNTING_PROFILES[pid]["patch"])
            self.monitor.invalidate_opportunity_caches()
            self.monitor.event_bus.publish("status", self.monitor.get_runtime_status())
            return f"Perfil cambiado a <b>{html.escape(HUNTING_PROFILES[pid]['label'])}</b>."

        if cmd == "/buscar":
            if not arg:
                return "Usá: <code>/buscar rtx 5080</code> o <code>/buscar oled 55</code>"
            data = self.db.list_products(search=arg, only_in_stock=True, sort_by="price_asc", limit=6)
            items = data["items"]
            if not items:
                return f"No encontré productos en stock para <b>{html.escape(arg)}</b>."
            lines = [f"<b>Más baratos para: {html.escape(arg)}</b>"]
            for p in items:
                u = format_usd(float(p["current_price"]), rate)
                csi = f", {p['max_csi']} {COUNTRY.installments_short}" if (p.get("max_csi") or 0) >= 2 else ""
                purl = sanitize_http_url(str(p.get("url") or ""))
                title_h = html.escape(p["title"][:60])
                link_h = f'<a href="{html.escape(purl, quote=True)}">{title_h}</a>' if purl else title_h
                lines.append(
                    f"<b>{format_ars(float(p['current_price']))}</b>"
                    + (f" ({u})" if u else "")
                    + f"{csi} — {html.escape(p['store_name'])}\n  {link_h}"
                )
            return "\n".join(lines)

        if cmd == "/ofertas":
            opps = self.monitor.get_opportunities_sync(limit=6)
            if not opps:
                return "Todavía se están calculando las oportunidades de mercado."
            lines = ["<b>Top Oportunidades (debajo del consenso)</b>"]
            for d in opps:
                csi = f", {d['max_csi']} {COUNTRY.installments_short}" if (d.get("max_csi") or 0) >= 2 else ""
                durl = sanitize_http_url(str(d.get("url") or ""))
                title_h = html.escape(d["title"][:58])
                link_h = f'<a href="{html.escape(durl, quote=True)}">{title_h}</a>' if durl else title_h
                lines.append(
                    f"<b>-{d['savings_pct']:.0f}%</b> ({format_ars(d['current_price'])} vs {format_ars(d['market_median'])}){csi}\n"
                    f"  {html.escape(d['store_name'])} — {link_h}"
                )
            return "\n".join(lines)

        if cmd == "/seguir":
            if not arg:
                return "Usá: <code>/seguir ps5 slim 950000</code>, <code>/seguir rtx 5070 550usd</code> o <code>/seguir https://...</code>"
            toks = arg.split()
            max_price: float | None = None
            max_price_usd: float | None = None
            if len(toks) >= 2:
                last_tok = toks[-1].lower().replace(".", "").replace(",", "")
                m_usd = re.match(r"^(?:us\$|\$|usd)?(\d+)(?:usd|us\$|u\$s)$", last_tok)
                if m_usd:
                    max_price_usd = float(m_usd.group(1))
                    toks = toks[:-1]
                elif toks[-1].replace(".", "").replace(",", "").isdigit():
                    max_price = float(toks[-1].replace(".", "").replace(",", ""))
                    toks = toks[:-1]
            target = " ".join(toks).strip()
            if target.startswith(("http://", "https://")):
                if not is_safe_public_url(target):
                    return "URL inválida o no permitida."
                rule = self.db.create_watch_rule(
                    {
                        "name": f"URL {target[:50]}",
                        "rule_type": "url",
                        "target_url": target,
                        "max_price": max_price,
                        "max_price_usd": max_price_usd,
                        "min_drop_pct": 15.0,
                        "enabled": True,
                    }
                )
            else:
                rule = self.db.create_watch_rule(
                    {
                        "name": target[:80],
                        "rule_type": "keyword",
                        "keyword": target,
                        "max_price": max_price,
                        "max_price_usd": max_price_usd,
                        "min_drop_pct": 25.0,
                        "enabled": True,
                    }
                )
            if max_price_usd:
                obj = f" (máx US$ {max_price_usd:,.0f})".replace(",", COUNTRY.thousands_sep)
            elif max_price:
                obj = f" (máx {format_ars(max_price)})"
            else:
                obj = ""
            return f"Regla #{rule['id']} creada: <b>{html.escape(rule['name'])}</b>{obj}"

        if cmd == "/reglas":
            rules = self.db.list_watch_rules()
            if not rules:
                return "No tenés reglas creadas. Probá <code>/seguir rtx 5080 2500000</code> o <code>/seguir ps5 700usd</code>"
            lines = ["<b>Tus reglas de seguimiento</b>"]
            for r in rules[:12]:
                st = "ON" if r["enabled"] else "OFF"
                if r.get("max_price_usd"):
                    mp = f"máx US$ {float(r['max_price_usd']):,.0f}".replace(",", COUNTRY.thousands_sep)
                elif r.get("max_price"):
                    mp = f"máx {format_ars(float(r['max_price']))}"
                else:
                    mp = f"baja {r['min_drop_pct']}%"
                lines.append(f"[{st}] #{r['id']} <b>{html.escape(r['name'])}</b> ({mp})")
            return "\n".join(lines)

        if cmd == "/escanear":
            self.monitor.trigger_now()
            return "Escaneo inmediato disparado."

        if cmd == "/pausar":
            self.monitor.pause()
            return "Monitor pausado."

        if cmd == "/reanudar":
            self.monitor.resume()
            return "Monitor reanudado."

        return "Comando no reconocido. Enviá /ayuda para ver las opciones."

    async def _handle_owner_vip_async_command(
        self, client: httpx.AsyncClient, token: str, owner_chat: str, raw_text: str, settings: dict[str, Any]
    ) -> bool:
        parts = raw_text.strip().split()
        if not parts:
            return False
        cmd = parts[0].split("@")[0].lower()
        if cmd in ("/vip_alta", "/vip_baja") and len(parts) >= 2 and not parts[1].isdigit():
            resolved = await asyncio.to_thread(self.db.resolve_bot_user_id, parts[1])
            if not resolved:
                await self._send(
                    client,
                    token,
                    owner_chat,
                    f"No tengo registrado a <code>{html.escape(parts[1])}</code>. Pedile que le mande /start al bot "
                    "o que entre al canal, y probá de nuevo. También podés buscarlo con /usuarios.",
                )
                return True
            parts[1] = resolved

        if cmd == "/vip_alta":
            if len(parts) < 2 or not parts[1].isdigit():
                await self._send(client, token, owner_chat, "Usá: <code>/vip_alta 123456789 30 nota opcional</code> o <code>/vip_alta @usuario 30</code>")
                return True
            if self.subscriptions is None:
                await self._send(client, token, owner_chat, "Servicio de suscripciones no inicializado.")
                return True
            uid = parts[1]
            days = int(parts[2]) if (len(parts) >= 3 and parts[2].isdigit()) else int(settings.get("tg_vip_duration_days") or 30)
            note_idx = 3 if (len(parts) >= 3 and parts[2].isdigit()) else 2
            notes = " ".join(parts[note_idx:]).strip()
            res = await self.subscriptions.grant_vip_access(
                client,
                settings,
                telegram_user_id=uid,
                days=days,
                payment_provider="manual",
                notes=notes or "Alta por Telegram",
                send_dm=True,
                notify_owner=False,
            )
            sub = res.get("subscriber") or {}
            inv = res.get("invite_link") or "sin enlace (revisá canal VIP)"
            await self._send(
                client,
                token,
                owner_chat,
                f"VIP activo para <code>{html.escape(uid)}</code> hasta {_fmt_exp_ar(sub.get('expires_at'))}\n"
                f"DM enviado: {'sí' if res.get('dm_sent') else 'no'}\n"
                f"Enlace: {html.escape(inv)}",
            )
            return True

        if cmd == "/vip_baja":
            if len(parts) < 2 or not parts[1].isdigit():
                await self._send(client, token, owner_chat, "Usá: <code>/vip_baja 123456789</code>")
                return True
            if self.subscriptions is None:
                await self._send(client, token, owner_chat, "Servicio de suscripciones no inicializado.")
                return True
            uid = parts[1]
            res = await self.subscriptions.revoke_vip_access(
                client, settings, uid, status="revoked", reason="Baja por Telegram", notify_user=False
            )
            await self._send(
                client,
                token,
                owner_chat,
                f"Baja aplicada para <code>{html.escape(uid)}</code>. Expulsado del canal: {'sí' if res.get('kicked') else 'no'}.",
            )
            return True

        return False

    async def _handle_public_command(
        self, client: httpx.AsyncClient, token: str, chat_id: str, text: str, settings: dict[str, Any]
    ) -> None:
        raw = text.strip()
        cmd = raw.split(maxsplit=1)[0].split("@")[0].lower()
        if cmd == "/invitar" or _INVITE_START_RE.match(raw):
            msg, markup = await asyncio.to_thread(self.build_referral_message, chat_id, settings)
            await self._send(client, token, chat_id, msg, reply_markup=markup)
            return

        m_ref = _REF_START_RE.match(raw)
        if m_ref and settings.get("tg_referral_enabled", True):
            referrer_id = m_ref.group(1)
            rec = await asyncio.to_thread(self.db.record_referral_pending, referrer_id, chat_id)
            if rec == "created":
                verified, state = await self._try_verify_referral(client, token, chat_id, settings)
                if not verified and state == "not_member":
                    free_ch = str(settings.get("tg_free_channel_id") or "").strip().lstrip("@")
                    join_url = f"https://t.me/{free_ch}" if free_ch and not free_ch.startswith("-100") else ""
                    rows: list[list[dict[str, str]]] = []
                    if join_url:
                        rows.append([{"text": f"1. Unirme a @{free_ch}", "url": join_url}])
                    rows.append([{"text": "2. Ya me uní, validar invitación", "callback_data": "sub:verify_ref"}])
                    await self._send(
                        client,
                        token,
                        chat_id,
                        f"<b>Bienvenido a {html.escape(COUNTRY.brand_name)}</b>\n\n"
                        "Para validar la invitación de tu amigo, unite al canal público gratis y después tocá el botón de validación.",
                        reply_markup={"inline_keyboard": rows},
                    )
                    return

        if cmd == "/mi_id":
            await self._send(client, token, chat_id, f"Tu ID de Telegram es <code>{html.escape(chat_id)}</code>")
            return

        if cmd == "/mi_estado" or _STATUS_START_RE.match(raw):
            msg, markup = await asyncio.to_thread(self.build_subscriber_status_message, chat_id, settings)
            await self._send(client, token, chat_id, msg, reply_markup=markup)
            return
        msg, markup = self.build_plans_message(settings)
        await self._send(client, token, chat_id, msg, reply_markup=markup)

    async def _handle_callback_query(
        self,
        client: httpx.AsyncClient,
        token: str,
        owner_chat: str,
        allowed_users: set[str],
        cb: dict[str, Any],
        settings: dict[str, Any],
    ) -> None:
        cb_id = str(cb.get("id") or "")
        data = str(cb.get("data") or "").strip()
        msg = cb.get("message") or {}
        sender = cb.get("from") or {}
        sender_id = str(sender.get("id") or "").strip()
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id") or "").strip()
        chat_type = str(chat.get("type") or "").strip().lower()

        if data.startswith("owner:"):
            check_msg = {"chat": chat, "from": sender}
            if not self._is_authorized(check_msg, owner_chat, allowed_users):
                logger.warning("Rejected unauthorized owner callback=%s from chat=%s user=%s", data, chat_id, sender_id)
                await self._answer_callback(client, token, cb_id, "No autorizado", show_alert=True)
                return
            parts = data.split(":")
            action = parts[1] if len(parts) > 1 else ""
            if action == "approve" and len(parts) >= 4 and parts[2].isdigit() and parts[3].isdigit():
                uid = parts[2]
                days = int(parts[3])
                if self.subscriptions is None:
                    await self._answer_callback(client, token, cb_id, "Servicio no disponible", show_alert=True)
                    return
                res = await self.subscriptions.grant_vip_access(
                    client,
                    settings,
                    telegram_user_id=uid,
                    days=days,
                    payment_provider="mercadopago",
                    amount_paid=float(settings.get("tg_vip_price_ars") or 0.0),
                    currency=str(settings.get("broadcast_currency") or LOCAL_CURRENCY),
                    notes="Aprobado en 1 toque por Telegram",
                    send_dm=True,
                    notify_owner=False,
                )
                sub = res.get("subscriber") or {}
                await self._answer_callback(client, token, cb_id, "VIP aprobado")
                await self._send(
                    client,
                    token,
                    owner_chat,
                    f"Aprobado: <code>{html.escape(uid)}</code> activo hasta {_fmt_exp_ar(sub.get('expires_at'))}.",
                )
                return
            if action == "gift" and len(parts) >= 4 and parts[2].isdigit() and parts[3].isdigit():
                uid = parts[2]
                days = max(1, min(365, int(parts[3])))
                if self.subscriptions is None:
                    await self._answer_callback(client, token, cb_id, "Servicio no disponible", show_alert=True)
                    return
                known = await asyncio.to_thread(self.db.find_bot_users, uid, 1)
                u = known[0] if known else {}
                full_name = " ".join(filter(None, [u.get("first_name"), u.get("last_name")])).strip()
                res = await self.subscriptions.grant_vip_access(
                    client,
                    settings,
                    telegram_user_id=uid,
                    days=days,
                    payment_provider="manual",
                    username=str(u.get("username") or ""),
                    full_name=full_name,
                    notes="VIP de regalo desde aviso de nuevo usuario",
                    send_dm=True,
                    notify_owner=False,
                )
                sub = res.get("subscriber") or {}
                await self._answer_callback(client, token, cb_id, "VIP otorgado")
                await self._send(
                    client,
                    token,
                    owner_chat,
                    f"VIP activo para <code>{html.escape(uid)}</code> hasta {_fmt_exp_ar(sub.get('expires_at'))}. "
                    f"DM enviado: {'sí' if res.get('dm_sent') else 'no'}.",
                )
                return
            if action == "reject" and len(parts) >= 3 and parts[2].isdigit():
                uid = parts[2]
                await self._answer_callback(client, token, cb_id, "Solicitud rechazada")
                if self.subscriptions is not None:
                    await self.subscriptions.send_dm(
                        client,
                        token,
                        uid,
                        "No pudimos validar tu pago todavía. Si ya transferiste, respondé con el comprobante o intentá nuevamente.",
                    )
                await self._send(client, token, owner_chat, f"Solicitud rechazada para <code>{html.escape(uid)}</code>.")
                return
            await self._answer_callback(client, token, cb_id, "Acción inválida")
            return

        if not data.startswith("sub:"):
            await self._answer_callback(client, token, cb_id)
            return

        if not settings.get("tg_public_bot_enabled") or chat_type != "private" or not sender_id:
            await self._answer_callback(client, token, cb_id, "Bot público desactivado", show_alert=True)
            return

        if data == "sub:plans":
            await self._answer_callback(client, token, cb_id)
            text, markup = self.build_plans_message(settings)
            await self._send(client, token, sender_id, text, reply_markup=markup)
            return

        if data == "sub:status":
            await self._answer_callback(client, token, cb_id)
            text, markup = await asyncio.to_thread(self.build_subscriber_status_message, sender_id, settings)
            await self._send(client, token, sender_id, text, reply_markup=markup)
            return

        if data == "sub:referral":
            await self._answer_callback(client, token, cb_id)
            text, markup = await asyncio.to_thread(self.build_referral_message, sender_id, settings)
            await self._send(client, token, sender_id, text, reply_markup=markup)
            return

        if data == "sub:verify_ref":
            verified, state = await self._try_verify_referral(client, token, sender_id, settings)
            if verified:
                await self._answer_callback(client, token, cb_id, "Invitación validada")
                text, markup = self.build_plans_message(settings)
                await self._send(client, token, sender_id, "<b>Invitación validada, gracias por sumarte.</b>\n\n" + text, reply_markup=markup)
            elif state == "not_member":
                await self._answer_callback(client, token, cb_id, "Todavía no figurás en el canal gratis", show_alert=True)
            else:
                await self._answer_callback(client, token, cb_id, "No hay invitación pendiente")
            return

        if data == "sub:buy_stars":
            await self._answer_callback(client, token, cb_id)
            ok = await self._send_stars_invoice(client, token, sender_id, settings)
            if not ok:
                await self._send(client, token, sender_id, "Los pagos con Telegram Stars no están disponibles en este momento.")
            return

        if data == "sub:buy_whop":
            await self._answer_callback(client, token, cb_id)
            days = max(1, int(settings.get("tg_vip_duration_days") or 30))
            if self.subscriptions is not None:
                co = await self.subscriptions.create_whop_checkout(client, settings, sender_id, str(sender.get("username") or ""))
                if co.get("ok"):
                    await self._send(
                        client,
                        token,
                        sender_id,
                        (
                            f"<b>Pago con tarjeta por Whop ({days} días)</b>\n\n"
                            "Abrí el botón para pagar. El enlace es personal: cuando se acredite, tu acceso VIP y el enlace único "
                            "al canal llegan solos en un par de minutos."
                        ),
                        reply_markup={"inline_keyboard": [[{"text": "Pagar con Whop", "url": co["purchase_url"]}]]},
                    )
                    return
            fallback = sanitize_http_url(str(settings.get("whop_checkout_url") or ""), reject_private=True)
            if fallback.startswith("https://"):
                await self._send(
                    client,
                    token,
                    sender_id,
                    "<b>Pago por Whop</b>\n\nCuando termines, tocá <b>Ya pagué, avisar para activar</b>.",
                    reply_markup={
                        "inline_keyboard": [
                            [{"text": "Abrir Whop", "url": fallback}],
                            [{"text": "Ya pagué, avisar para activar", "callback_data": "sub:paid_manual"}],
                        ]
                    },
                )
                return
            await self._send(client, token, sender_id, "Los pagos con Whop no están disponibles en este momento.")
            return

        if data == "sub:buy_mp":
            await self._answer_callback(client, token, cb_id)
            price_ars = float(settings.get("tg_vip_price_ars") or 9900)
            days = max(1, int(settings.get("tg_vip_duration_days") or 30))
            currency = str(settings.get("broadcast_currency") or LOCAL_CURRENCY).upper()
            mp_token = str(settings.get("mp_access_token") or "").strip()
            if mp_token and self.subscriptions is not None:
                pref = await self.subscriptions.create_mp_checkout_preference(
                    client, settings, sender_id, str(sender.get("username") or "")
                )
                if pref.get("ok"):
                    markup = {"inline_keyboard": [[{"text": f"Pagar {format_currency(price_ars, currency)}", "url": pref["init_point"]}]]}
                    await self._send(
                        client,
                        token,
                        sender_id,
                        (
                            f"<b>Pago automático por Mercado Pago ({days} días)</b>\n\n"
                            "Abrí el botón para pagar. Una vez acreditado, tu acceso VIP y el enlace único llegan solos en menos de 1 minuto."
                        ),
                        reply_markup=markup,
                    )
                    return

            static_link = sanitize_http_url(str(settings.get("mp_payment_link") or ""), reject_private=True)
            if static_link and static_link.startswith("https://"):
                markup = {
                    "inline_keyboard": [
                        [{"text": f"Abrir Mercado Pago ({format_currency(price_ars, currency)})", "url": static_link}],
                        [{"text": "Ya pagué, avisar para activar", "callback_data": "sub:paid_manual"}],
                    ]
                }
                await self._send(
                    client,
                    token,
                    sender_id,
                    (
                        f"<b>Pago por Mercado Pago ({days} días)</b>\n\n"
                        "1. Abrí el enlace de pago y completá el monto.\n"
                        "2. Cuando termines, tocá <b>Ya pagué, avisar para activar</b> para recibir tu enlace único."
                    ),
                    reply_markup=markup,
                )
                return
            await self._send(client, token, sender_id, "Mercado Pago todavía no está configurado.")
            return

        if data == "sub:paid_manual":
            await self._answer_callback(client, token, cb_id, "Aviso enviado")
            days = max(1, int(settings.get("tg_vip_duration_days") or 30))
            username = str(sender.get("username") or "").lstrip("@")
            full_name = " ".join(filter(None, [sender.get("first_name"), sender.get("last_name")])).strip()
            who = f"@{username}" if username else full_name or sender_id
            if owner_chat:
                markup = {
                    "inline_keyboard": [
                        [
                            {"text": f"Aprobar VIP {days}d", "callback_data": f"owner:approve:{sender_id}:{days}"},
                            {"text": "Rechazar", "callback_data": f"owner:reject:{sender_id}"},
                        ]
                    ]
                }
                await self._send(
                    client,
                    token,
                    owner_chat,
                    (
                        "<b>Solicitud de alta VIP (Mercado Pago)</b>\n"
                        f"Usuario: {html.escape(who)}\n"
                        f"ID: <code>{html.escape(sender_id)}</code>\n"
                        f"Plan: {days} días"
                    ),
                    reply_markup=markup,
                )
            await self._send(
                client,
                token,
                sender_id,
                "Listo, avisamos para validar tu pago. Apenas esté confirmado te llega acá el enlace único al canal VIP.",
            )
            return

        await self._answer_callback(client, token, cb_id)

    async def _handle_pre_checkout(
        self, client: httpx.AsyncClient, token: str, pcq: dict[str, Any]
    ) -> None:
        pcq_id = str(pcq.get("id") or "")
        payload = str(pcq.get("invoice_payload") or "")
        ok = bool(_STARS_PAYLOAD_RE.match(payload)) and str(pcq.get("currency") or "") == "XTR"
        body: dict[str, Any] = {"pre_checkout_query_id": pcq_id, "ok": ok}
        if not ok:
            body["error_message"] = "Factura inválida o vencida."
        try:
            await client.post(
                f"https://api.telegram.org/bot{token}/answerPreCheckoutQuery",
                json=body,
                timeout=10.0,
            )
        except Exception as exc:
            logger.warning("answerPreCheckoutQuery failed: %s", redact_secrets(type(exc).__name__))

    async def _handle_successful_payment(
        self, client: httpx.AsyncClient, token: str, msg: dict[str, Any], settings: dict[str, Any]
    ) -> None:
        sp = msg.get("successful_payment") or {}
        if str(sp.get("currency") or "") != "XTR":
            return
        payload = str(sp.get("invoice_payload") or "")
        m = _STARS_PAYLOAD_RE.match(payload)
        if not m or self.subscriptions is None:
            return
        uid = m.group(1)
        days = max(1, int(m.group(2)))
        charge_id = str(sp.get("telegram_payment_charge_id") or "").strip()
        amount = float(sp.get("total_amount") or 0.0)
        sender = msg.get("from") or {}
        username = str(sender.get("username") or "").lstrip("@")
        full_name = " ".join(filter(None, [sender.get("first_name"), sender.get("last_name")])).strip()

        await self.subscriptions.grant_vip_access(
            client,
            settings,
            telegram_user_id=uid,
            days=days,
            payment_provider="telegram_stars",
            payment_ref=charge_id,
            amount_paid=amount,
            currency="XTR",
            username=username,
            full_name=full_name,
            notes="Pago automático con Telegram Stars",
            send_dm=True,
            notify_owner=True,
            raw_meta={"payload": payload},
        )

    async def _track_update(
        self, client: httpx.AsyncClient, token: str, owner_chat: str, upd: dict[str, Any], settings: dict[str, Any]
    ) -> None:
        """Stores the ID of everyone who interacts with the bot or joins its channels, and pings the owner."""
        free_cfg = str(settings.get("tg_free_channel_id") or "")
        vip_cfg = str(settings.get("tg_vip_channel_id") or "")
        records: list[tuple[dict[str, Any], str, dict[str, Any]]] = []

        if "message" in upd:
            msg = upd.get("message") or {}
            chat = msg.get("chat") or {}
            sender = msg.get("from") or {}
            if str(chat.get("type") or "") == "private":
                if msg.get("successful_payment"):
                    src = "payment"
                elif str(msg.get("text") or "").lower().startswith("/start"):
                    src = "start"
                else:
                    src = "dm"
                records.append((sender, src, {}))
            else:
                for member in msg.get("new_chat_members") or []:
                    records.append((member, "group", {}))
        elif "callback_query" in upd:
            records.append(((upd.get("callback_query") or {}).get("from") or {}, "button", {}))
        elif "pre_checkout_query" in upd:
            records.append(((upd.get("pre_checkout_query") or {}).get("from") or {}, "payment", {}))
        elif "chat_member" in upd:
            cm = upd.get("chat_member") or {}
            chat = cm.get("chat") or {}
            new_member = cm.get("new_chat_member") or {}
            user = new_member.get("user") or {}
            state = _member_state(new_member)
            was = _member_state(cm.get("old_chat_member") or {})
            if _channel_matches(chat, vip_cfg):
                src = "join_vip" if state == "member" and was != "member" else "vip_status"
                records.append((user, src, {"vip_channel_status": state}))
            elif _channel_matches(chat, free_cfg):
                src = "join_free" if state == "member" and was != "member" else "free_status"
                records.append((user, src, {"free_channel_status": state}))
            else:
                records.append((user, "group", {}))
        elif "chat_join_request" in upd:
            records.append(((upd.get("chat_join_request") or {}).get("from") or {}, "join_request", {}))

        notify = bool(settings.get("tg_notify_new_users", True))
        for user, src, extra in records:
            if not user or user.get("is_bot"):
                continue
            row, is_new = await asyncio.to_thread(self.db.upsert_bot_user, user, source=src, **extra)
            if not row:
                continue
            uid = str(row["telegram_user_id"])
            if not (notify and owner_chat and uid != owner_chat and is_valid_telegram_token(token)):
                continue
            # Ping on first contact with the bot and on every VIP channel entry; free-channel joins are stored silently.
            if not ((is_new and src in ("start", "dm", "button", "payment", "join_request")) or src == "join_vip"):
                continue
            label = "Entró al canal VIP" if src == "join_vip" else "Nuevo usuario en el bot"
            days = max(1, int(settings.get("tg_vip_duration_days") or 30))
            sub = await asyncio.to_thread(self.db.get_subscriber, uid)
            rows: list[list[dict[str, str]]] = []
            if not (sub and sub.get("status") == "active"):
                rows.append([{"text": f"Dar VIP {days} días", "callback_data": f"owner:gift:{uid}:{days}"}])
            await self._send(
                client,
                token,
                owner_chat,
                f"<b>{label}</b>\n{format_bot_user(row)}\nOrigen: {html.escape(_SOURCE_LABELS.get(src, src))}\n"
                f"Alta manual: <code>/vip_alta {html.escape(uid)} {days}</code>",
                reply_markup={"inline_keyboard": rows} if rows else None,
            )

    async def _poll_loop(self) -> None:
        async with httpx.AsyncClient(timeout=35.0) as client:
            while not self._stop.is_set():
                settings = self.db.get_settings()
                enabled = bool(settings.get("telegram_enabled")) and bool(settings.get("telegram_bot_commands", True))
                public_enabled = bool(settings.get("tg_public_bot_enabled"))
                token = str(settings.get("telegram_bot_token") or "").strip()
                owner_chat = str(settings.get("telegram_chat_id") or "").strip()
                allowed_users = _parse_allowed_user_ids(settings.get("telegram_allowed_user_ids", ""))

                if not (token and is_valid_telegram_token(token) and ((enabled and owner_chat) or public_enabled)):
                    await asyncio.sleep(8.0)
                    continue

                try:
                    resp = await client.get(
                        f"https://api.telegram.org/bot{token}/getUpdates",
                        params={
                            "timeout": 25,
                            "offset": self._offset,
                            "allowed_updates": json.dumps(
                                ["message", "channel_post", "callback_query", "pre_checkout_query", "chat_member", "chat_join_request"]
                            ),
                        },
                    )
                    if resp.status_code != 200:
                        logger.warning(
                            "Telegram getUpdates HTTP %s: %s",
                            resp.status_code,
                            redact_secrets(resp.text[:160]),
                        )
                        await asyncio.sleep(10.0)
                        continue
                    data = resp.json()
                    for upd in data.get("result") or []:
                        self._offset = max(self._offset, int(upd["update_id"]) + 1)

                        channel_post = upd.get("channel_post") or {}
                        if channel_post:
                            channel_chat = channel_post.get("chat") or {}
                            logger.info(
                                "Channel update observed: chat_id=%s title=%s",
                                channel_chat.get("id"),
                                channel_chat.get("title", ""),
                            )
                            continue

                        try:
                            await self._track_update(client, token, owner_chat, upd, settings)
                        except Exception as exc:
                            logger.warning("Telegram user tracking error: %s", redact_secrets(type(exc).__name__))

                        if "chat_member" in upd or "chat_join_request" in upd:
                            continue

                        if "pre_checkout_query" in upd:
                            await self._handle_pre_checkout(client, token, upd["pre_checkout_query"] or {})
                            continue

                        if "callback_query" in upd:
                            await self._handle_callback_query(
                                client, token, owner_chat, allowed_users, upd["callback_query"] or {}, settings
                            )
                            continue

                        msg = upd.get("message") or {}
                        if msg.get("successful_payment"):
                            await self._handle_successful_payment(client, token, msg, settings)
                            continue

                        text = str(msg.get("text") or "")
                        if not text:
                            continue

                        if owner_chat and self._is_authorized(msg, owner_chat, allowed_users):
                            if await self._handle_owner_vip_async_command(client, token, owner_chat, text, settings):
                                continue
                            reply = await asyncio.to_thread(self.handle_command_text, text)
                            if reply:
                                await self._send(client, token, owner_chat, reply)
                            continue

                        chat = msg.get("chat") or {}
                        chat_type = str(chat.get("type") or "").strip().lower()
                        chat_id = str(chat.get("id") or "").strip()
                        if public_enabled and chat_type == "private" and chat_id and is_public_command(text):
                            await self._handle_public_command(client, token, chat_id, text, settings)
                            continue

                        sender_id = (msg.get("from") or {}).get("id")
                        logger.warning(
                            "Rejected unauthorized Telegram command from chat=%s user=%s", chat_id, sender_id
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Telegram poll error: %s", redact_secrets(type(exc).__name__))
                    await asyncio.sleep(8.0)
