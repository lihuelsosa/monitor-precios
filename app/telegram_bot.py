from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from typing import TYPE_CHECKING, Any

import httpx

from .adapters.base import is_safe_public_url, sanitize_http_url
from .analytics import HUNTING_PROFILES
from .notifier import format_ars, format_usd, is_valid_telegram_token, redact_secrets, truncate_lines_safe

if TYPE_CHECKING:
    from .db import Database
    from .fx import FxService
    from .monitor import PriceMonitorService

logger = logging.getLogger("monitor-precios.telegram")


def _parse_allowed_user_ids(raw: str) -> set[str]:
    return {tok.strip() for tok in str(raw or "").split(",") if tok.strip().isdigit()}


class TelegramCommandBot:
    """Two-way Telegram controller locked to owner private chat or allowlisted sender user IDs."""

    def __init__(self, db: Database, monitor: PriceMonitorService, fx: FxService) -> None:
        self.db = db
        self.monitor = monitor
        self.fx = fx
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
        # Group / supergroup chats require an explicit sender user ID allowlist
        if allowed_user_ids and sender_id in allowed_user_ids:
            return True
        return False

    async def _send(self, client: httpx.AsyncClient, token: str, chat_id: str, text: str) -> None:
        safe_text = truncate_lines_safe(text, 3950)
        endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            resp = await client.post(
                endpoint,
                json={
                    "chat_id": chat_id,
                    "text": safe_text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=12.0,
            )
            if resp.status_code == 400:
                plain = re.sub(r"<[^>]+>", "", safe_text)[:3950]
                resp2 = await client.post(
                    endpoint,
                    json={"chat_id": chat_id, "text": plain, "disable_web_page_preview": True},
                    timeout=12.0,
                )
                if resp2.status_code != 200:
                    logger.warning("Telegram reply fallback failed HTTP %s", resp2.status_code)
            elif resp.status_code != 200:
                logger.warning("Telegram reply failed HTTP %s: %s", resp.status_code, redact_secrets(resp.text[:120]))
        except Exception as exc:
            logger.warning("Telegram reply failed: %s", redact_secrets(type(exc).__name__))

    def handle_command_text(self, raw_text: str) -> str:
        """Command router (run off event loop via asyncio.to_thread)."""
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
                "/seguir <i>palabra o URL</i> [precio o 550usd] — Crea regla en ARS o USD\n"
                "/perfil <i>sniper|arbitrage|deals</i> — Cambia perfil de caza\n"
                "/reglas — Lista tus reglas activas\n"
                "/escanear — Dispara un escaneo inmediato\n"
                "/pausar o /reanudar — Controla el monitoreo"
            )

        if cmd == "/estado":
            st = self.db.get_dashboard_stats()
            rt = self.monitor.get_runtime_status()
            fx_snap = self.fx.get_snapshot()
            shield = rt.get("shield") or {}
            estado = "En pausa" if rt["paused"] else ("Escaneando" if rt["scanning"] else "Activo")
            turbo = "Sí (30 s)" if rt.get("turbo_active") else "Normal"
            tot_fmt = f"{st['total_products']:,}".replace(",", ".")
            stk_fmt = f"{st['in_stock_products']:,}".replace(",", ".")
            return (
                f"<b>Estado del Monitor: {estado}</b>\n"
                f"Perfil: {html.escape(str(rt.get('hunting_profile', 'sniper')))} — Turbo: {turbo}\n"
                f"Productos: {tot_fmt} ({stk_fmt} con stock)\n"
                f"Alertas sin leer: {st['unacked_alerts']} — Reglas activas: {st['active_rules']}\n"
                f"Escudo CP/caché: {shield.get('ghosts_blocked', 0)} fantasmas, "
                f"{shield.get('stale_prices_blocked', 0)} cachés viejas bloqueadas\n"
                f"Dólar MEP: {format_ars(fx_snap['mep'])} / Blue: {format_ars(fx_snap['blue'])}\n"
                f"Oportunidades: {rt['opportunities_count']} | CSI: {rt['csi_deals_count']}"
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
                csi = f" | {p['max_csi']} CSI" if (p.get("max_csi") or 0) >= 2 else ""
                purl = sanitize_http_url(str(p.get("url") or ""))
                title_h = html.escape(p["title"][:60])
                link_h = f'<a href="{html.escape(purl, quote=True)}">{title_h}</a>' if purl else title_h
                lines.append(
                    f"• <b>{format_ars(float(p['current_price']))}</b>"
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
                csi = f" | {d['max_csi']} CSI" if (d.get("max_csi") or 0) >= 2 else ""
                durl = sanitize_http_url(str(d.get("url") or ""))
                title_h = html.escape(d["title"][:58])
                link_h = f'<a href="{html.escape(durl, quote=True)}">{title_h}</a>' if durl else title_h
                lines.append(
                    f"• <b>-{d['savings_pct']:.0f}%</b> ({format_ars(d['current_price'])} vs {format_ars(d['market_median'])}){csi}\n"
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
                obj = f" (máx US$ {max_price_usd:,.0f})".replace(",", ".")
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
                    mp = f"máx US$ {float(r['max_price_usd']):,.0f}".replace(",", ".")
                elif r.get("max_price"):
                    mp = f"máx {format_ars(float(r['max_price']))}"
                else:
                    mp = f"baja {r['min_drop_pct']}%"
                lines.append(f"• [{st}] #{r['id']} <b>{html.escape(r['name'])}</b> ({mp})")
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

    async def _poll_loop(self) -> None:
        async with httpx.AsyncClient(timeout=35.0) as client:
            while not self._stop.is_set():
                settings = self.db.get_settings()
                enabled = bool(settings.get("telegram_enabled")) and bool(settings.get("telegram_bot_commands", True))
                token = str(settings.get("telegram_bot_token") or "").strip()
                owner_chat = str(settings.get("telegram_chat_id") or "").strip()
                allowed_users = _parse_allowed_user_ids(settings.get("telegram_allowed_user_ids", ""))

                if not (enabled and token and owner_chat and is_valid_telegram_token(token)):
                    await asyncio.sleep(8.0)
                    continue

                try:
                    # Use JSON-encoded allowed_updates (fixing the silent HTTP 400 bug!)
                    resp = await client.get(
                        f"https://api.telegram.org/bot{token}/getUpdates",
                        params={
                            "timeout": 25,
                            "offset": self._offset,
                            "allowed_updates": json.dumps(["message"]),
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
                        msg = upd.get("message") or {}
                        if not self._is_authorized(msg, owner_chat, allowed_users):
                            sender_id = (msg.get("from") or {}).get("id")
                            chat_id = (msg.get("chat") or {}).get("id")
                            logger.warning(
                                "Rejected unauthorized Telegram command from chat=%s user=%s", chat_id, sender_id
                            )
                            continue
                        text = str(msg.get("text") or "")
                        reply = await asyncio.to_thread(self.handle_command_text, text)
                        if reply:
                            await self._send(client, token, owner_chat, reply)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Telegram poll error: %s", redact_secrets(type(exc).__name__))
                    await asyncio.sleep(8.0)
