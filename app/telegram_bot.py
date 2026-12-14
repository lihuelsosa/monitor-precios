from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import TYPE_CHECKING, Any

import httpx

from .analytics import HUNTING_PROFILES
from .notifier import format_ars, format_usd

if TYPE_CHECKING:
    from .db import Database
    from .fx import FxService
    from .monitor import PriceMonitorService

logger = logging.getLogger("monitor-precios.telegram")


class TelegramCommandBot:
    """Optional two-way Telegram controller strictly locked to the configured owner chat_id."""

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

    async def _send(self, client: httpx.AsyncClient, token: str, chat_id: str, text: str) -> None:
        try:
            await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": text[:4000],
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=12.0,
            )
        except Exception as exc:
            logger.debug("Telegram reply failed: %s", exc)

    def handle_command_text(self, raw_text: str) -> str:
        """Pure command router (also easily unit-testable without network)."""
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
            return (
                f"<b>Estado del Monitor: {estado}</b>\n"
                f"Perfil: {html.escape(str(rt.get('hunting_profile', 'sniper')))} — Turbo: {turbo}\n"
                f"Productos: {st['total_products']:,} ({st['in_stock_products']:,} con stock)\n"
                f"Alertas sin leer: {st['unacked_alerts']} — Reglas activas: {st['active_rules']}\n"
                f"Escudo CP/caché: {shield.get('ghosts_blocked', 0)} fantasmas, {shield.get('stale_prices_blocked', 0)} cachés viejas bloqueadas\n"
                f"Dólar MEP: {format_ars(fx_snap['mep'])} / Blue: {format_ars(fx_snap['blue'])}\n"
                f"Código Postal: {html.escape(str(settings.get('postal_code') or '-'))}"
            ).replace(",", ".")

        if cmd == "/perfil":
            aliases = {"francotirador": "sniper", "sniper": "sniper", "reventa": "arbitrage", "arbitraje": "arbitrage", "arbitrage": "arbitrage", "gangas": "deals", "ofertas": "deals", "deals": "deals"}
            pid = aliases.get(arg.lower())
            if not pid:
                return "Uso: <code>/perfil francotirador</code>, <code>/perfil reventa</code> o <code>/perfil gangas</code>"
            self.db.update_settings(HUNTING_PROFILES[pid]["patch"])
            return f"Perfil cambiado a <b>{html.escape(HUNTING_PROFILES[pid]['label'])}</b>."

        if cmd == "/buscar":
            if not arg:
                return "Escribí qué querés buscar, por ejemplo: <code>/buscar rtx 5070</code> o <code>/buscar tv 55 oled</code>"
            res = self.db.list_products(search=arg, only_in_stock=True, sort_by="price_asc", limit=6)
            items = res["items"]
            if not items:
                return f"No encontré productos con stock para <b>{html.escape(arg)}</b>."
            lines = [f"<b>Más baratos para \"{html.escape(arg)}\" ({res['total']} encontrados)</b>"]
            for p in items:
                usd = format_usd(float(p["current_price"]), rate)
                csi = f", {p['max_csi']} CSI" if p.get("max_csi") else ""
                lines.append(
                    f"• <b>{format_ars(float(p['current_price']))}</b> ({usd}{csi}) en {html.escape(p['store_name'])}\n"
                    f"  <a href=\"{html.escape(p['url'], quote=True)}\">{html.escape(p['title'][:75])}</a>"
                )
            return "\n".join(lines)

        if cmd == "/ofertas":
            opps = self.monitor.get_opportunities_sync(limit=6)
            if not opps:
                return "Todavía no hay oportunidades cruzadas calculadas; probá de nuevo tras el próximo ciclo."
            lines = ["<b>Top oportunidades debajo del mercado</b>"]
            for o in opps[:6]:
                usd = format_usd(float(o["current_price"]), rate)
                csi = f", {o['max_csi']} CSI" if o.get("max_csi") else ""
                lines.append(
                    f"• <b>-{o['savings_pct']:.1f}%</b> {format_ars(float(o['current_price']))} ({usd}{csi}) vs {format_ars(float(o['market_median']))} en {html.escape(o['store_name'])}\n"
                    f"  <a href=\"{html.escape(o['url'], quote=True)}\">{html.escape(o['title'][:75])}</a>"
                )
            return "\n".join(lines)

        if cmd == "/seguir":
            if not arg:
                return "Uso: <code>/seguir rtx 5070 750usd</code> o <code>/seguir ps5 900000</code>"
            tokens = arg.split()
            max_price: float | None = None
            max_price_usd: float | None = None
            if len(tokens) >= 2:
                last = tokens[-1].lower().replace(".", "").replace(",", "")
                m_usd = re.match(r"^(\d+)(?:usd|us\$|u\$s|d)$", last)
                if m_usd:
                    max_price_usd = float(m_usd.group(1))
                    target = " ".join(tokens[:-1]).strip()
                elif len(tokens) >= 3 and last in ("usd", "us$", "dolares") and re.match(r"^\d+$", tokens[-2]):
                    max_price_usd = float(tokens[-2])
                    target = " ".join(tokens[:-2]).strip()
                elif re.match(r"^\d{4,}$", last):
                    max_price = float(last)
                    target = " ".join(tokens[:-1]).strip()
                else:
                    target = arg
            else:
                target = arg
            is_url = target.lower().startswith("http://") or target.lower().startswith("https://")
            rule = self.db.create_watch_rule(
                {
                    "name": target[:80],
                    "rule_type": "url" if is_url else "keyword",
                    "keyword": "" if is_url else target,
                    "target_url": target if is_url else "",
                    "max_price": max_price,
                    "max_price_usd": max_price_usd,
                    "min_drop_pct": 20.0,
                    "enabled": True,
                }
            )
            if max_price_usd:
                price_txt = f"máx US$ {max_price_usd:,.0f} (autoajustable al dólar)".replace(",", ".")
            elif max_price:
                price_txt = f"máx {format_ars(max_price)}"
            else:
                price_txt = "caída >= 20%"
            return f"Regla creada (#{rule['id']}): <b>{html.escape(rule['name'])}</b> ({price_txt})."

        if cmd == "/reglas":
            rules = self.db.list_watch_rules()
            if not rules:
                return "No tenés reglas de seguimiento activas."
            lines = ["<b>Tus reglas de seguimiento</b>"]
            for r in rules[:12]:
                st = "ON" if r["enabled"] else "OFF"
                mp = f"máx {format_ars(float(r['max_price']))}" if r.get("max_price") else f"baja {r['min_drop_pct']}%"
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

                if not (enabled and token and owner_chat):
                    await asyncio.sleep(8.0)
                    continue

                try:
                    resp = await client.get(
                        f"https://api.telegram.org/bot{token}/getUpdates",
                        params={"timeout": 25, "offset": self._offset, "allowed_updates": ["message"]},
                    )
                    if resp.status_code != 200:
                        await asyncio.sleep(10.0)
                        continue
                    data = resp.json()
                    for upd in data.get("result") or []:
                        self._offset = max(self._offset, int(upd["update_id"]) + 1)
                        msg = upd.get("message") or {}
                        chat_id = str((msg.get("chat") or {}).get("id") or "")
                        if chat_id != owner_chat:
                            continue
                        text = str(msg.get("text") or "")
                        reply = self.handle_command_text(text)
                        if reply:
                            await self._send(client, token, owner_chat, reply)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("Telegram poll error: %s", exc)
                    await asyncio.sleep(8.0)
