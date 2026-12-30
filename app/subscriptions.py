from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import httpx

from .country import COUNTRY, LOCAL_CURRENCY
from .adapters.base import sanitize_http_url
from .notifier import format_currency, is_valid_telegram_token, redact_secrets
from .telegram_broadcast import is_valid_telegram_channel_id

if TYPE_CHECKING:
    from .db import Database

logger = logging.getLogger("monitor-precios.subscriptions")

MP_VIP_REF_RE = re.compile(r"^mpvip:(\d{5,15}):(\d+)$")
WHOP_VIP_REF_RE = re.compile(r"^whopvip:([A-Z]{2}):(\d{5,15}):(\d+)$")
WHOP_API_BASE = "https://api.whop.com/api/v1"
_WHOP_PAID_STATUSES = frozenset({"paid", "succeeded", "completed"})


def _whop_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    if isinstance(payload, dict):
        for key in ("data", "payments", "results", "items"):
            val = payload.get(key)
            if isinstance(val, list):
                return [p for p in val if isinstance(p, dict)]
    return []


def _whop_amount(pmt: dict[str, Any]) -> float:
    for key in ("usd_total", "total", "final_amount", "amount", "subtotal"):
        try:
            v = float(pmt.get(key) or 0.0)
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return 0.0


def _format_date_ar(iso_str: str | None) -> str:
    if not iso_str:
        return "-"
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local = dt.astimezone(COUNTRY.tz)
        return local.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return str(iso_str)[:16]


class SubscriptionService:
    """Manages VIP subscribers, single-use invites, expiry sweeps and Mercado Pago polling."""

    MP_POLL_INTERVAL_SEC = 60.0
    EXPIRY_SWEEP_INTERVAL_SEC = 900.0
    MILESTONE_CHECK_INTERVAL_SEC = 3600.0

    def __init__(self, db: Database) -> None:
        self.db = db
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._last_expiry_sweep: float = 0.0
        self._last_milestone_check: float = 0.0

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._worker_loop(), name="subscriptions-worker-loop")

    async def stop(self) -> None:
        self._stop.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def send_dm(
        self,
        client: httpx.AsyncClient,
        token: str,
        user_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        if not (is_valid_telegram_token(token) and str(user_id or "").strip()):
            return False
        body: dict[str, Any] = {
            "chat_id": str(user_id).strip(),
            "text": text[:3950],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            body["reply_markup"] = reply_markup
        try:
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=body,
                timeout=12.0,
                follow_redirects=False,
            )
            if resp.status_code == 200:
                return True
            logger.warning("DM send HTTP %s to %s: %s", resp.status_code, user_id, redact_secrets(resp.text[:120]))
            return False
        except Exception as exc:
            logger.warning("DM send failed to %s: %s", user_id, redact_secrets(type(exc).__name__))
            return False

    async def create_vip_invite_link(
        self, client: httpx.AsyncClient, token: str, vip_channel_id: str, user_id: str
    ) -> str | None:
        if not (is_valid_telegram_token(token) and is_valid_telegram_channel_id(vip_channel_id)):
            return None
        try:
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/createChatInviteLink",
                json={
                    "chat_id": vip_channel_id.strip(),
                    "name": f"VIP {user_id}"[:32],
                    "member_limit": 1,
                    "expire_date": int(time.time()) + 86400,
                },
                timeout=12.0,
                follow_redirects=False,
            )
            data = resp.json()
            if resp.status_code == 200 and data.get("ok"):
                link = str(((data.get("result")) or {}).get("invite_link") or "").strip()
                return link or None
            logger.warning("createChatInviteLink failed HTTP %s: %s", resp.status_code, redact_secrets(resp.text[:140]))
            return None
        except Exception as exc:
            logger.warning("createChatInviteLink error: %s", redact_secrets(type(exc).__name__))
            return None

    async def kick_from_vip_channel(
        self, client: httpx.AsyncClient, token: str, vip_channel_id: str, user_id: str
    ) -> bool:
        if not (is_valid_telegram_token(token) and is_valid_telegram_channel_id(vip_channel_id)):
            return False
        uid_str = str(user_id).strip()
        if not uid_str.isdigit():
            return False
        base = f"https://api.telegram.org/bot{token}"
        try:
            ban_resp = await client.post(
                f"{base}/banChatMember",
                json={"chat_id": vip_channel_id.strip(), "user_id": int(uid_str)},
                timeout=12.0,
                follow_redirects=False,
            )
            if ban_resp.status_code != 200:
                logger.warning("banChatMember HTTP %s: %s", ban_resp.status_code, redact_secrets(ban_resp.text[:120]))
                return False
            await client.post(
                f"{base}/unbanChatMember",
                json={"chat_id": vip_channel_id.strip(), "user_id": int(uid_str), "only_if_banned": True},
                timeout=12.0,
                follow_redirects=False,
            )
            return True
        except Exception as exc:
            logger.warning("kick_from_vip_channel error: %s", redact_secrets(type(exc).__name__))
            return False

    async def grant_vip_access(
        self,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        *,
        telegram_user_id: str,
        days: int = 30,
        payment_provider: str = "manual",
        payment_ref: str = "",
        amount_paid: float = 0.0,
        currency: str = "ARS",
        username: str = "",
        full_name: str = "",
        notes: str = "",
        send_dm: bool = True,
        notify_owner: bool = True,
        raw_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        uid = str(telegram_user_id).strip()
        sub, newly_credited = await asyncio.to_thread(
            self.db.upsert_subscriber_grant,
            uid,
            days=days,
            payment_provider=payment_provider,
            payment_ref=payment_ref,
            amount_paid=amount_paid,
            currency=currency,
            username=username,
            full_name=full_name,
            notes=notes,
            raw_meta=raw_meta,
        )
        if not newly_credited:
            return {"ok": True, "already_processed": True, "subscriber": sub}

        token = str(settings.get("telegram_bot_token") or "").strip()
        vip_channel_id = str(settings.get("tg_vip_channel_id") or "").strip()
        invite_link = ""
        if is_valid_telegram_token(token) and is_valid_telegram_channel_id(vip_channel_id):
            link = await self.create_vip_invite_link(client, token, vip_channel_id, uid)
            if link:
                invite_link = link
                await asyncio.to_thread(self.db.set_subscriber_invite_link, uid, invite_link)
                sub["invite_link"] = invite_link

        dm_sent = False
        brand = str(settings.get("broadcast_brand_name") or "Canal VIP").strip()
        exp_fmt = _format_date_ar(sub.get("expires_at"))
        if send_dm and is_valid_telegram_token(token) and uid.isdigit():
            lines = [
                f"<b>Acceso VIP activo en {html.escape(brand)}</b>",
                "",
                f"Tu suscripción está vigente hasta el <b>{html.escape(exp_fmt)}</b> ({COUNTRY.tz_label}).",
            ]
            markup: dict[str, Any] | None = None
            if invite_link:
                lines.append("Usá el botón de abajo para entrar al canal privado. El enlace es de un solo uso y vence en 24 h.")
                markup = {"inline_keyboard": [[{"text": "Entrar al canal VIP", "url": invite_link}]]}
            dm_sent = await self.send_dm(client, token, uid, "\n".join(lines), reply_markup=markup)

        owner_chat = str(settings.get("telegram_chat_id") or "").strip()
        if notify_owner and owner_chat and owner_chat != uid and is_valid_telegram_token(token):
            who = f"@{username.lstrip('@')}" if username else uid
            paid_txt = f"{amount_paid:g} {currency}" if amount_paid > 0 else "sin monto"
            await self.send_dm(
                client,
                token,
                owner_chat,
                (
                    f"<b>Nueva alta VIP</b>\n"
                    f"Usuario: {html.escape(who)} (ID <code>{html.escape(uid)}</code>)\n"
                    f"Medio: {html.escape(payment_provider)}, {html.escape(paid_txt)}\n"
                    f"Vence: {html.escape(exp_fmt)}"
                ),
            )

        return {
            "ok": True,
            "already_processed": False,
            "subscriber": sub,
            "invite_link": invite_link,
            "dm_sent": dm_sent,
        }

    async def resend_invite(
        self, client: httpx.AsyncClient, settings: dict[str, Any], telegram_user_id: str
    ) -> dict[str, Any]:
        uid = str(telegram_user_id).strip()
        sub = await asyncio.to_thread(self.db.get_subscriber, uid)
        if not sub or sub.get("status") != "active":
            return {"ok": False, "error": "El suscriptor no está activo"}
        token = str(settings.get("telegram_bot_token") or "").strip()
        vip_channel_id = str(settings.get("tg_vip_channel_id") or "").strip()
        link = await self.create_vip_invite_link(client, token, vip_channel_id, uid)
        if not link:
            return {"ok": False, "error": "No se pudo generar el enlace único (revisá permisos de admin del bot)"}
        await asyncio.to_thread(self.db.set_subscriber_invite_link, uid, link)
        dm_sent = await self.send_dm(
            client,
            token,
            uid,
            f"<b>Nuevo enlace de ingreso VIP</b>\n\nVigente por 24 h y de un solo uso. Tu plan vence el {html.escape(_format_date_ar(sub.get('expires_at')))}.",
            reply_markup={"inline_keyboard": [[{"text": "Entrar al canal VIP", "url": link}]]},
        )
        return {"ok": True, "invite_link": link, "dm_sent": dm_sent}

    async def revoke_vip_access(
        self,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        telegram_user_id: str,
        *,
        status: str = "revoked",
        reason: str = "Baja manual",
        notify_user: bool = False,
    ) -> dict[str, Any]:
        uid = str(telegram_user_id).strip()
        token = str(settings.get("telegram_bot_token") or "").strip()
        vip_channel_id = str(settings.get("tg_vip_channel_id") or "").strip()
        kicked = False
        if is_valid_telegram_token(token) and is_valid_telegram_channel_id(vip_channel_id):
            kicked = await self.kick_from_vip_channel(client, token, vip_channel_id, uid)
        sub = await asyncio.to_thread(self.db.set_subscriber_status, uid, status, reason)
        if notify_user and is_valid_telegram_token(token) and uid.isdigit():
            markup = {"inline_keyboard": [[{"text": "Renovar acceso VIP", "callback_data": "sub:plans"}]]}
            msg = (
                "<b>Tu acceso VIP venció</b>\n\n"
                "Si querés volver a recibir las alertas en tiempo real con link directo al carrito, podés renovar cuando quieras."
                if status == "expired"
                else "<b>Tu acceso VIP fue dado de baja</b>\n\nSi creés que es un error o querés renovar, tocá el botón de abajo."
            )
            await self.send_dm(client, token, uid, msg, reply_markup=markup)
        return {"ok": sub is not None, "kicked": kicked, "subscriber": sub}

    async def create_mp_checkout_preference(
        self,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        telegram_user_id: str,
        username: str = "",
    ) -> dict[str, Any]:
        mp_token = str(settings.get("mp_access_token") or "").strip()
        if not mp_token:
            return {"ok": False, "error": "Mercado Pago API no está configurado"}
        price_ars = float(settings.get("tg_vip_price_ars") or 9900)
        days = max(1, int(settings.get("tg_vip_duration_days") or 30))
        brand = str(settings.get("broadcast_brand_name") or "VIP Alertas de Precios").strip()
        ext_ref = f"mpvip:{str(telegram_user_id).strip()}:{int(time.time())}"

        payload: dict[str, Any] = {
            "items": [
                {
                    "title": f"{brand} ({days} días)",
                    "quantity": 1,
                    "currency_id": LOCAL_CURRENCY,
                    "unit_price": round(price_ars, 2),
                }
            ],
            "external_reference": ext_ref,
            "metadata": {
                "telegram_user_id": str(telegram_user_id).strip(),
                "username": str(username or "").lstrip("@"),
                "days": days,
            },
        }
        try:
            resp = await client.post(
                "https://api.mercadopago.com/checkout/preferences",
                headers={"Authorization": f"Bearer {mp_token}"},
                json=payload,
                timeout=15.0,
                follow_redirects=False,
            )
            data = resp.json()
            if resp.status_code in (200, 201) and data.get("init_point"):
                init_url = sanitize_http_url(str(data["init_point"]), reject_private=True)
                if not init_url:
                    return {"ok": False, "error": "URL de checkout Mercado Pago inválida"}
                return {"ok": True, "init_point": init_url, "external_reference": ext_ref, "price_ars": price_ars}
            logger.warning("MP preference HTTP %s: %s", resp.status_code, redact_secrets(resp.text[:180]))
            return {"ok": False, "error": f"Mercado Pago respondió HTTP {resp.status_code}"}
        except Exception as exc:
            logger.warning("MP preference error: %s", redact_secrets(type(exc).__name__))
            return {"ok": False, "error": "No se pudo conectar con Mercado Pago"}

    async def poll_mp_approved_payments(self, client: httpx.AsyncClient, settings: dict[str, Any]) -> int:
        mp_token = str(settings.get("mp_access_token") or "").strip()
        if not mp_token:
            return 0
        min_expected = float(settings.get("tg_vip_price_ars") or 9900) * 0.90
        days = max(1, int(settings.get("tg_vip_duration_days") or 30))

        try:
            resp = await client.get(
                "https://api.mercadopago.com/v1/payments/search",
                headers={"Authorization": f"Bearer {mp_token}"},
                params={
                    "status": "approved",
                    "sort": "date_created",
                    "criteria": "desc",
                    "limit": 25,
                },
                timeout=15.0,
                follow_redirects=False,
            )
            if resp.status_code != 200:
                logger.warning("MP poll HTTP %s: %s", resp.status_code, redact_secrets(resp.text[:160]))
                return 0
            results = (resp.json() or {}).get("results") or []
        except Exception as exc:
            logger.warning("MP poll error: %s", redact_secrets(type(exc).__name__))
            return 0

        granted = 0
        for pmt in results:
            if not isinstance(pmt, dict):
                continue
            ext_ref = str(pmt.get("external_reference") or "").strip()
            m = MP_VIP_REF_RE.match(ext_ref)
            if not m:
                continue
            if str(pmt.get("status") or "").lower() != "approved":
                continue
            if str(pmt.get("currency_id") or "").upper() != LOCAL_CURRENCY:
                continue
            amount = float(pmt.get("transaction_amount") or 0.0)
            if amount < min_expected:
                continue
            payment_id = str(pmt.get("id") or "").strip()
            if not payment_id:
                continue
            if await asyncio.to_thread(self.db.has_payment_event, "mercadopago", payment_id):
                continue
            uid = m.group(1)
            meta = pmt.get("metadata") if isinstance(pmt.get("metadata"), dict) else {}
            username = str(meta.get("username") or "").strip().lstrip("@")
            res = await self.grant_vip_access(
                client,
                settings,
                telegram_user_id=uid,
                days=days,
                payment_provider="mercadopago",
                payment_ref=payment_id,
                amount_paid=amount,
                currency=LOCAL_CURRENCY,
                username=username,
                notes=f"MP auto {ext_ref}",
                raw_meta={"external_reference": ext_ref, "status": pmt.get("status")},
            )
            if res.get("ok") and not res.get("already_processed"):
                granted += 1
        return granted

    async def create_whop_checkout(
        self,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        telegram_user_id: str,
        username: str = "",
    ) -> dict[str, Any]:
        """Per-user Whop checkout carrying the Telegram ID in metadata, so the poller can grant VIP automatically."""
        api_key = str(settings.get("whop_api_key") or "").strip()
        plan_id = str(settings.get("whop_plan_id") or "").strip()
        if not (api_key and plan_id):
            return {"ok": False, "error": "Whop API no está configurado"}
        uid = str(telegram_user_id).strip()
        days = max(1, int(settings.get("tg_vip_duration_days") or 30))
        ref = f"whopvip:{COUNTRY.code}:{uid}:{int(time.time())}"
        body: dict[str, Any] = {
            "plan_id": plan_id,
            "metadata": {
                "vip_ref": ref,
                "telegram_user_id": uid,
                "username": str(username or "").lstrip("@"),
                "days": str(days),
                "instance": COUNTRY.code,
            },
        }
        bot_user = str(settings.get("tg_bot_username") or "").strip().lstrip("@")
        if re.fullmatch(r"[A-Za-z0-9_]{5,32}", bot_user):
            body["redirect_url"] = f"https://t.me/{bot_user}"
        try:
            resp = await client.post(
                f"{WHOP_API_BASE}/checkout_configurations",
                headers={"Authorization": f"Bearer {api_key}"},
                json=body,
                timeout=15.0,
                follow_redirects=False,
            )
            data = resp.json() if (resp.text or "").strip() else {}
            url = sanitize_http_url(str((data or {}).get("purchase_url") or ""), reject_private=True)
            if resp.status_code in (200, 201) and url.startswith("https://"):
                return {"ok": True, "purchase_url": url, "vip_ref": ref}
            logger.warning("Whop checkout HTTP %s: %s", resp.status_code, redact_secrets(resp.text[:200]))
            return {"ok": False, "error": f"Whop respondió HTTP {resp.status_code}"}
        except Exception as exc:
            logger.warning("Whop checkout error: %s", redact_secrets(type(exc).__name__))
            return {"ok": False, "error": "No se pudo conectar con Whop"}

    async def fetch_whop_payments(self, client: httpx.AsyncClient, settings: dict[str, Any]) -> list[dict[str, Any]] | None:
        api_key = str(settings.get("whop_api_key") or "").strip()
        company_id = str(settings.get("whop_company_id") or "").strip()
        if not api_key:
            return None
        headers = {"Authorization": f"Bearer {api_key}"}
        base_params: dict[str, Any] = {"first": 25, "direction": "desc"}
        attempts = [{**base_params, "company_id": company_id}, {**base_params, "account_id": company_id}] if company_id else [base_params]
        for params in attempts:
            try:
                resp = await client.get(
                    f"{WHOP_API_BASE}/payments", headers=headers, params=params, timeout=15.0, follow_redirects=False
                )
            except Exception as exc:
                logger.warning("Whop poll error: %s", redact_secrets(type(exc).__name__))
                return None
            if resp.status_code == 200:
                return _whop_list(resp.json())
            if resp.status_code not in (400, 422):
                logger.warning("Whop poll HTTP %s: %s", resp.status_code, redact_secrets(resp.text[:200]))
                return None
        logger.warning("Whop poll rejected query params")
        return None

    async def poll_whop_paid_payments(self, client: httpx.AsyncClient, settings: dict[str, Any]) -> int:
        plan_id = str(settings.get("whop_plan_id") or "").strip()
        payments = await self.fetch_whop_payments(client, settings)
        if not payments:
            return 0
        default_days = max(1, int(settings.get("tg_vip_duration_days") or 30))
        granted = 0
        for pmt in payments:
            meta = pmt.get("metadata") if isinstance(pmt.get("metadata"), dict) else {}
            m = WHOP_VIP_REF_RE.match(str(meta.get("vip_ref") or "").strip())
            # Only payments created by this instance's bot: same country tag and same plan.
            if not m or m.group(1) != COUNTRY.code:
                continue
            status = str(pmt.get("status") or "").lower()
            substatus = str(pmt.get("substatus") or "").lower()
            if status not in _WHOP_PAID_STATUSES and substatus not in _WHOP_PAID_STATUSES:
                continue
            if bool(pmt.get("refunded_at")) or substatus in ("refunded", "disputed"):
                continue
            plan = pmt.get("plan") if isinstance(pmt.get("plan"), dict) else {}
            pmt_plan = str(plan.get("id") or pmt.get("plan_id") or "").strip()
            if plan_id and pmt_plan and pmt_plan != plan_id:
                continue
            payment_id = str(pmt.get("id") or "").strip()
            if not payment_id or await asyncio.to_thread(self.db.has_payment_event, "whop", payment_id):
                continue
            uid = m.group(2)
            try:
                days = max(1, min(365, int(meta.get("days") or default_days)))
            except (TypeError, ValueError):
                days = default_days
            res = await self.grant_vip_access(
                client,
                settings,
                telegram_user_id=uid,
                days=days,
                payment_provider="whop",
                payment_ref=payment_id,
                amount_paid=_whop_amount(pmt),
                currency=str(pmt.get("currency") or "USD").upper()[:3],
                username=str(meta.get("username") or "").lstrip("@"),
                notes="Whop auto",
                raw_meta={"vip_ref": meta.get("vip_ref"), "status": status, "substatus": substatus},
            )
            if res.get("ok") and not res.get("already_processed"):
                granted += 1
        return granted

    async def run_expiry_sweep(self, client: httpx.AsyncClient, settings: dict[str, Any]) -> dict[str, int]:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")
        horizon_iso = (now_dt + timedelta(hours=48)).isoformat(timespec="seconds")
        token = str(settings.get("telegram_bot_token") or "").strip()
        price_ars = float(settings.get("tg_vip_price_ars") or 9900)
        currency = str(settings.get("broadcast_currency") or LOCAL_CURRENCY).upper()

        warned = 0
        expiring = await asyncio.to_thread(self.db.list_expiring_subscribers, horizon_iso, now_iso)
        for sub in expiring:
            uid = str(sub["telegram_user_id"])
            if is_valid_telegram_token(token) and uid.isdigit():
                exp_txt = _format_date_ar(sub.get("expires_at"))
                price_txt = format_currency(price_ars, currency)
                markup = {"inline_keyboard": [[{"text": f"Renovar VIP ({price_txt})", "callback_data": "sub:plans"}]]}
                sent = await self.send_dm(
                    client,
                    token,
                    uid,
                    (
                        "<b>Tu acceso VIP vence pronto</b>\n\n"
                        f"Fecha de vencimiento: {html.escape(exp_txt)} ({COUNTRY.tz_label}).\n"
                        "Si renovás ahora, los días nuevos se suman sobre tu fecha actual."
                    ),
                    reply_markup=markup,
                )
                if sent:
                    warned += 1
            await asyncio.to_thread(self.db.mark_subscriber_expiring_notified, uid)

        expired_count = 0
        expired = await asyncio.to_thread(self.db.list_expired_active_subscribers, now_iso)
        for sub in expired:
            uid = str(sub["telegram_user_id"])
            await self.revoke_vip_access(
                client,
                settings,
                uid,
                status="expired",
                reason="Vencimiento automático",
                notify_user=True,
            )
            expired_count += 1

        return {"warned": warned, "expired": expired_count}

    async def check_channel_milestones(
        self, client: httpx.AsyncClient, settings: dict[str, Any]
    ) -> dict[str, Any]:
        token = str(settings.get("telegram_bot_token") or "").strip()
        owner_chat = str(settings.get("telegram_chat_id") or "").strip()
        free_channel = str(settings.get("tg_free_channel_id") or "").strip()
        if not (
            is_valid_telegram_token(token)
            and owner_chat
            and is_valid_telegram_channel_id(free_channel)
        ):
            return {"ok": False, "reason": "not_configured"}

        try:
            resp = await client.get(
                f"https://api.telegram.org/bot{token}/getChatMemberCount",
                params={"chat_id": free_channel},
                timeout=12.0,
                follow_redirects=False,
            )
            data = resp.json()
            if resp.status_code != 200 or not data.get("ok"):
                return {"ok": False, "reason": redact_secrets(f"http {resp.status_code}")}
            count = int(data.get("result") or 0)
        except Exception as exc:
            logger.warning("getChatMemberCount failed: %s", redact_secrets(type(exc).__name__))
            return {"ok": False, "reason": type(exc).__name__}

        notified_raw = await asyncio.to_thread(self.db.load_kv_internal, "_free_channel_milestones")
        notified: dict[str, Any] = dict(notified_raw) if isinstance(notified_raw, dict) else {}
        notified_100 = False

        if count >= 100 and "100" not in notified:
            msg = (
                f"<b>Hito alcanzado: {count} suscriptores en {html.escape(free_channel)}</b>\n\n"
                "Recordatorio pendiente:\n"
                "1. Volver a enviar el canal a TelegramChannels.me (https://telegramchannels.me/cp/media/create).\n"
                "2. Volver a enviar el canal a tlgrm.eu (https://tlgrm.eu/channels), ahora que supera el mínimo de 100 miembros."
            )
            if await self.send_dm(client, token, owner_chat, msg):
                notified["100"] = {
                    "count": count,
                    "notified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                await asyncio.to_thread(self.db.save_kv_internal, "_free_channel_milestones", notified)
                notified_100 = True

        return {"ok": True, "count": count, "notified_100": notified_100}

    async def _worker_loop(self) -> None:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            while not self._stop.is_set():
                try:
                    settings = self.db.get_settings()
                    if settings.get("mp_access_token"):
                        await self.poll_mp_approved_payments(client, settings)
                    if settings.get("whop_api_key") and settings.get("whop_plan_id"):
                        await self.poll_whop_paid_payments(client, settings)
                    now_m = time.monotonic()
                    if (
                        is_valid_telegram_token(str(settings.get("telegram_bot_token") or ""))
                        and (self._last_expiry_sweep == 0.0 or now_m - self._last_expiry_sweep >= self.EXPIRY_SWEEP_INTERVAL_SEC)
                    ):
                        self._last_expiry_sweep = now_m
                        await self.run_expiry_sweep(client, settings)
                    if (
                        is_valid_telegram_token(str(settings.get("telegram_bot_token") or ""))
                        and (self._last_milestone_check == 0.0 or now_m - self._last_milestone_check >= self.MILESTONE_CHECK_INTERVAL_SEC)
                    ):
                        self._last_milestone_check = now_m
                        await self.check_channel_milestones(client, settings)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Subscriptions worker error: %s", redact_secrets(str(exc)))
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.MP_POLL_INTERVAL_SEC)
                except asyncio.TimeoutError:
                    pass
