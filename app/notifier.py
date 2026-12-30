from __future__ import annotations

import asyncio
import html
import logging
import re
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Any
from urllib.parse import urlsplit

import httpx

from .country import COUNTRY, LOCAL_CURRENCY, fmt_money
from .adapters.base import sanitize_http_url

logger = logging.getLogger("monitor-precios.notifier")

_TG_TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{20,100}$")
_DISCORD_HOSTS: frozenset[str] = frozenset(
    {"discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com"}
)
_DISCORD_PATH_RE = re.compile(r"^/api/webhooks/\d+/[A-Za-z0-9_-]+$")
_REDACT_TG_RE = re.compile(r"/bot[^/\s\"']+")
_REDACT_DISCORD_RE = re.compile(r"/webhooks/[^/\s\"']+/[^/\s\"']+")
_REDACT_MP_RE = re.compile(r"APP_USR-[A-Za-z0-9_-]+")


def redact_secrets(text: str) -> str:
    s = str(text or "")
    s = _REDACT_TG_RE.sub("/bot<REDACTED>", s)
    s = _REDACT_DISCORD_RE.sub("/webhooks/<REDACTED>", s)
    s = _REDACT_MP_RE.sub("APP_USR-<REDACTED>", s)
    return s


def is_valid_telegram_token(token: str) -> bool:
    return bool(_TG_TOKEN_RE.match(str(token or "").strip()))


def is_valid_discord_webhook(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if (parsed.hostname or "").lower() not in _DISCORD_HOSTS:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    return bool(_DISCORD_PATH_RE.match(parsed.path or ""))


def truncate_lines_safe(text: str, max_len: int = 3950) -> str:
    """Truncate HTML text at line boundaries so tags like <b> or <a> aren't sliced mid-tag."""
    if len(text) <= max_len:
        return text
    out: list[str] = []
    cur = 0
    for line in text.splitlines():
        add = len(line) + (1 if out else 0)
        if cur + add > max_len:
            break
        out.append(line)
        cur += add
    return "\n".join(out) if out else re.sub(r"<[^>]+>", "", text)[:max_len]


def _escape_md_link_text(text: str) -> str:
    return str(text or "").replace("[", "\\[").replace("]", "\\]")


def _safe_md_url(url: str) -> str:
    clean = sanitize_http_url(url)
    return clean.replace("(", "%28").replace(")", "%29") if clean else ""


def format_ars(value: float) -> str:
    """Local-currency price (name kept for compatibility): AR $199.999, MX $199,999."""
    return fmt_money(value)


def format_currency(value: float, currency: str = LOCAL_CURRENCY) -> str:
    code = str(currency or LOCAL_CURRENCY).strip().upper()
    if code == LOCAL_CURRENCY:
        return fmt_money(value)
    sep = "," if code in ("USD", "MXN") else "."
    num = f"{float(value):,.0f}".replace(",", sep)
    prefixes = {
        "ARS": "$",
        "USD": "US$ ",
        "MXN": "MX$ ",
        "CLP": "CLP$ ",
        "BRL": "R$ ",
        "EUR": "€ ",
    }
    return f"{prefixes.get(code, code + ' ')}{num}"


def format_usd(value: float, usd_rate: float) -> str:
    if usd_rate <= 0 or value <= 0:
        return ""
    return f"US$ {value / usd_rate:,.0f}".replace(",", COUNTRY.thousands_sep)


class EventBus:
    """In-memory pub/sub for Server-Sent Events with bounded clients & drop-oldest backpressure."""

    MAX_SUBSCRIBERS = 50

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        if len(self._subscribers) >= self.MAX_SUBSCRIBERS:
            oldest = next(iter(self._subscribers), None)
            if oldest is not None:
                self._subscribers.discard(oldest)
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {"type": event_type, "data": data}
        for q in list(self._subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                # Never silently kill a live SSE stream; drop the oldest event so alerts stay live
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass


def _play_windows_chime(urgent: bool = False) -> None:
    if sys.platform != "win32":
        return
    try:
        import winsound

        if urgent:
            for freq, dur in ((880, 120), (1174, 120), (1568, 220)):
                winsound.Beep(freq, dur)
        else:
            for freq, dur in ((740, 110), (987, 160)):
                winsound.Beep(freq, dur)
    except Exception:
        pass


def _show_windows_toast(title: str, body: str, url: str = "") -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Solo disponible en Windows"
    safe_url = sanitize_http_url(url)
    t_esc = html.escape(title[:110], quote=True)
    b_esc = html.escape(body[:220], quote=True)
    launch_attr = f' launch="{html.escape(safe_url, quote=True)}" activationType="protocol"' if safe_url else ""
    ps_script = f"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xmlStr = @'
<toast{launch_attr}>
  <visual>
    <binding template="ToastGeneric">
      <text>{t_esc}</text>
      <text>{b_esc}</text>
    </binding>
  </visual>
</toast>
'@
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($xmlStr)
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe')
$notifier.Show($toast)
"""
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=creationflags,
        )
        if res.returncode == 0:
            return True, "ok"
        return False, (res.stderr or res.stdout or f"exit {res.returncode}")[:200]
    except Exception as exc:
        return False, str(exc)[:200]


class Notifier:
    def __init__(self, event_bus: EventBus) -> None:
        self.event_bus = event_bus
        self._last_sound_at: float = 0.0
        self._last_toast_at: float = 0.0
        self._last_critical_toast_at: float = 0.0
        self._last_auto_open_at: float = 0.0
        self._queue: asyncio.Queue[tuple[dict[str, Any], dict[str, Any], float]] | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self.broadcaster: Any = None

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._queue = asyncio.Queue(maxsize=200)
            self._stop_event = asyncio.Event()
            self._worker_task = asyncio.create_task(self._worker_loop(), name="notifier-worker")

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        self._worker_task = None

    def enqueue_alert(self, alert: dict[str, Any], settings: dict[str, Any], usd_rate: float = 0.0) -> None:
        """Non-blocking alert dispatch: immediately pushes SSE and queues external channels."""
        self.event_bus.publish("alert", alert)
        if self.broadcaster is not None and int(alert.get("id") or 0) > 0:
            try:
                self.broadcaster.enqueue_alert(alert, settings, usd_rate=usd_rate)
            except Exception as exc:
                logger.warning("Broadcaster enqueue failed: %s", redact_secrets(str(exc)))
        if self._queue is None:
            return
        try:
            self._queue.put_nowait((dict(alert), dict(settings), float(usd_rate)))
        except asyncio.QueueFull:
            logger.warning("Notifier queue full; dropping oldest alert notification")
            try:
                self._queue.get_nowait()
                self._queue.put_nowait((dict(alert), dict(settings), float(usd_rate)))
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                pass

    async def _worker_loop(self) -> None:
        assert self._queue is not None
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=8.0, read=12.0, write=8.0, pool=8.0),
            follow_redirects=False,
        ) as client:
            while True:
                alert, settings, usd_rate = await self._queue.get()
                try:
                    res = await self.notify_alert(alert, settings, client, usd_rate=usd_rate, emit_sse=False)
                    for ch, status in res.items():
                        if isinstance(status, str) and (status.startswith("error") or status.startswith("http ")):
                            logger.warning("Notification channel %s failed: %s", ch, redact_secrets(status))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Notification dispatch failed: %s", redact_secrets(str(exc)))
                finally:
                    self._queue.task_done()

    async def notify_alert(
        self,
        alert: dict[str, Any],
        settings: dict[str, Any],
        client: httpx.AsyncClient,
        usd_rate: float = 0.0,
        *,
        emit_sse: bool = True,
    ) -> dict[str, Any]:
        """Dispatch an alert to SSE, Windows Toast/sound, Telegram, and Discord concurrently."""
        if emit_sse:
            self.event_bus.publish("alert", alert)

        label_map = {
            "spec_outlier": "ERROR FUERA DE ESCALA",
            "digit_error": "POSIBLE FALTA DE CEROS",
            "price_error": "POSIBLE ERROR DE PRECIO",
            "market_outlier": "ANOMALÍA DE MERCADO",
            "csi_deal": "OPORTUNIDAD EN " + COUNTRY.installments_label.upper(),
            "watchlist_hit": "OBJETIVO ALCANZADO",
            "historical_drop": "CAÍDA FUERTE",
            "list_discount": "DESCUENTO EXTREMO",
        }
        kind = label_map.get(alert.get("alert_type", ""), "ALERTA DE PRECIO")
        price_val = float(alert["price"])
        ref_val = float(alert["reference_price"])
        price_str = format_ars(price_val)
        usd_str = format_usd(price_val, usd_rate)
        price_display = f"{price_str} ({usd_str})" if usd_str else price_str
        ref_str = format_ars(ref_val)
        drop = float(alert.get("drop_pct") or 0.0)
        store = str(alert.get("store_name") or "")
        title_prod = str(alert.get("title") or "")
        safe_url = sanitize_http_url(str(alert.get("url") or ""))
        urgent = alert.get("severity") == "critical"

        results: dict[str, Any] = {}
        now_mono = time.monotonic()

        if settings.get("windows_sound_enabled", True):
            min_gap = 4.0 if urgent else 15.0
            if alert.get("id") == 0 or (now_mono - self._last_sound_at >= min_gap):
                self._last_sound_at = now_mono
                threading.Thread(target=_play_windows_chime, args=(urgent,), daemon=True).start()
                results["sound"] = "ok"
            else:
                results["sound"] = "throttled"

        # Critical alerts bypass non-critical toast cooldown
        should_toast = False
        if settings.get("windows_toast_enabled", True):
            if alert.get("id") == 0:
                should_toast = True
            elif urgent and (now_mono - self._last_critical_toast_at >= 5.0):
                self._last_critical_toast_at = now_mono
                self._last_toast_at = now_mono
                should_toast = True
            elif not urgent and (now_mono - self._last_toast_at >= 20.0):
                self._last_toast_at = now_mono
                should_toast = True
            else:
                results["windows_toast"] = "throttled"

        # Only ever auto-open strictly validated http/https URLs (prevents ShellExecuteW protocol abuse!)
        if (
            settings.get("auto_open_critical_url", False)
            and urgent
            and alert.get("alert_type") in ("spec_outlier", "price_error", "digit_error", "market_outlier", "watchlist_hit")
            and alert.get("id", 0) != 0
            and safe_url
            and (now_mono - self._last_auto_open_at >= 12.0)
        ):
            self._last_auto_open_at = now_mono
            threading.Thread(target=webbrowser.open_new_tab, args=(safe_url,), daemon=True).start()
            results["auto_open"] = "opened"

        coros: dict[str, Any] = {}
        if should_toast:
            ftier = str(alert.get("fulfillment_tier") or "")
            tier_tag = " [Cumpl. ALTO]" if ftier == "alta" else (" [Riesgo cancel.]" if ftier == "baja" else "")
            toast_title = f"{kind} (-{drop:.0f}%) en {store}{tier_tag}"
            toast_body = f"{price_display} (antes {ref_str}) — {title_prod}"
            coros["windows_toast"] = asyncio.to_thread(_show_windows_toast, toast_title, toast_body, safe_url)

        if settings.get("telegram_enabled") and settings.get("telegram_bot_token") and settings.get("telegram_chat_id"):
            coros["telegram"] = self._send_telegram(alert, kind, price_display, ref_str, settings, client)

        if settings.get("discord_enabled") and settings.get("discord_webhook_url"):
            coros["discord"] = self._send_discord(alert, kind, price_display, ref_str, settings, client)

        if coros:
            keys = list(coros.keys())
            outcomes = await asyncio.gather(*(coros[k] for k in keys), return_exceptions=True)
            for k, out in zip(keys, outcomes):
                if isinstance(out, Exception):
                    results[k] = f"error: {type(out).__name__}"
                elif k == "windows_toast":
                    ok, msg = out
                    results[k] = "ok" if ok else f"error: {msg}"
                else:
                    results[k] = out

        return results

    async def _post_with_retry(
        self, client: httpx.AsyncClient, url: str, payload: dict[str, Any], *, max_retries: int = 2
    ) -> httpx.Response:
        resp: httpx.Response | None = None
        for attempt in range(max_retries + 1):
            resp = await client.post(url, json=payload, timeout=12.0, follow_redirects=False)
            if resp.status_code == 429 and attempt < max_retries:
                retry_after = 1.5
                try:
                    retry_after = min(10.0, float(resp.headers.get("Retry-After") or 1.5))
                except ValueError:
                    pass
                await asyncio.sleep(retry_after)
                continue
            return resp
        assert resp is not None
        return resp

    async def _send_telegram(
        self,
        alert: dict[str, Any],
        kind: str,
        price_display: str,
        ref_str: str,
        settings: dict[str, Any],
        client: httpx.AsyncClient,
    ) -> str:
        token = str(settings["telegram_bot_token"]).strip()
        if not is_valid_telegram_token(token):
            return "error: token Telegram inválido"
        chat_id = str(settings["telegram_chat_id"]).strip()
        csi_n = int(alert.get("max_csi") or 0)
        csi_v = float(alert.get("csi_value") or 0.0)
        csi_line = f"Financiación: <b>{csi_n} {COUNTRY.installments_label} de {format_ars(csi_v)}</b>\n" if csi_n >= 2 and csi_v > 0 else ""
        err_tag = str(alert.get("error_tag") or "")
        margin_val = float(alert.get("margin_ars") or 0.0)
        liq = str(alert.get("liquidity") or "")
        ftier = str(alert.get("fulfillment_tier") or "")
        tier_labels = {"alta": "Alto (despacho automático)", "media": "Medio", "baja": "Bajo (riesgo cancelación)"}
        meta_parts = []
        if err_tag:
            meta_parts.append(f"Patrón: <b>{html.escape(err_tag)}</b>")
        if margin_val > 0:
            meta_parts.append(f"Ahorro: <b>+{format_ars(margin_val)}</b>")
        if liq:
            meta_parts.append(f"Liquidez: {html.escape(liq)}")
        if ftier in tier_labels:
            meta_parts.append(f"Cumplimiento: <b>{html.escape(tier_labels[ftier])}</b>")
        meta_line = (", ".join(meta_parts) + "\n") if meta_parts else ""
        safe_url = sanitize_http_url(str(alert.get("url") or ""))
        safe_cart = sanitize_http_url(str(alert.get("cart_url") or ""))
        links = []
        if safe_url:
            links.append(f'<a href="{html.escape(safe_url, quote=True)}">Abrir producto</a>')
        if safe_cart:
            links.append(f'<a href="{html.escape(safe_cart, quote=True)}">Directo al carrito</a>')
        link_line = "  ".join(links)

        text = (
            f"<b>{html.escape(kind)} (-{float(alert['drop_pct']):.1f}%)</b>\n"
            f"<b>{html.escape(str(alert['title']))}</b>\n"
            f"Tienda: {html.escape(str(alert['store_name']))}\n"
            f"Precio actual: <b>{html.escape(price_display)}</b> (ref. {ref_str})\n"
            f"{csi_line}{meta_line}"
            f"Puntaje: {int(alert.get('score') or 50)}/100\n"
            f"Motivo: {html.escape(str(alert.get('reason') or ''))}\n"
            f"{link_line}"
        )
        text = truncate_lines_safe(text, 3950)
        endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            resp = await self._post_with_retry(
                client,
                endpoint,
                {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": False},
            )
            if resp.status_code == 400:
                plain = re.sub(r"<[^>]+>", "", text)[:3950]
                if safe_url:
                    plain = f"{plain}\n{safe_url}"[:4000]
                resp = await self._post_with_retry(
                    client, endpoint, {"chat_id": chat_id, "text": plain, "disable_web_page_preview": False}
                )
            return "ok" if resp.status_code == 200 else f"http {resp.status_code}: {redact_secrets(resp.text[:120])}"
        except httpx.HTTPError as exc:
            return f"error: {type(exc).__name__}"
        except Exception as exc:
            return f"error: {type(exc).__name__}"

    async def _send_discord(
        self,
        alert: dict[str, Any],
        kind: str,
        price_display: str,
        ref_str: str,
        settings: dict[str, Any],
        client: httpx.AsyncClient,
    ) -> str:
        webhook = str(settings["discord_webhook_url"]).strip()
        if not is_valid_discord_webhook(webhook):
            return "error: webhook Discord inválido (debe ser https://discord.com/api/webhooks/...)"
        color = 0xEF4444 if alert.get("severity") == "critical" else 0xF59E0B
        csi_n = int(alert.get("max_csi") or 0)
        csi_v = float(alert.get("csi_value") or 0.0)
        fields = [
            {"name": "Precio actual", "value": price_display[:1000] or "-", "inline": True},
            {"name": "Referencia", "value": ref_str[:1000] or "-", "inline": True},
            {"name": "Puntaje", "value": f"{int(alert.get('score') or 50)}/100", "inline": True},
            {"name": "Vendedor", "value": str(alert.get("seller_name") or alert["store_name"])[:1000] or "-", "inline": True},
        ]
        if csi_n >= 2 and csi_v > 0:
            fields.append({"name": "Financiación", "value": f"{csi_n} {COUNTRY.installments_short} de {format_ars(csi_v)}", "inline": True})
        if alert.get("error_tag"):
            fields.append({"name": "Diagnóstico", "value": str(alert["error_tag"])[:1000], "inline": True})
        if float(alert.get("margin_ars") or 0) > 0:
            fields.append({"name": "Ahorro / Margen", "value": f"+{format_ars(float(alert['margin_ars']))}", "inline": True})
        if alert.get("liquidity"):
            fields.append({"name": "Liquidez reventa", "value": str(alert["liquidity"]).capitalize(), "inline": True})
        if alert.get("fulfillment_tier"):
            tier_map = {"alta": "Alto (despacho automático)", "media": "Medio", "baja": "Bajo (revisión manual)"}
            fields.append({"name": "Cumplimiento", "value": tier_map.get(str(alert["fulfillment_tier"]), str(alert["fulfillment_tier"])), "inline": True})
        detail = str(alert.get("reason") or "Sin detalle").strip()[:1020] or "Sin detalle"
        fields.append({"name": "Detalle", "value": detail, "inline": False})

        safe_url = _safe_md_url(str(alert.get("url") or ""))
        safe_cart = _safe_md_url(str(alert.get("cart_url") or ""))
        title_md = _escape_md_link_text(str(alert.get("title") or "Producto"))[:200]
        desc = f"[{title_md}]({safe_url})" if safe_url else title_md
        if safe_cart:
            desc += f"\n[Agregar directo al carrito]({safe_cart})"

        embed: dict[str, Any] = {
            "title": f"{kind} (-{float(alert['drop_pct']):.1f}%) — {alert['store_name']}"[:256],
            "description": desc[:4000],
            "color": color,
            "fields": fields[:25],
        }
        thumb_url = sanitize_http_url(str(alert.get("image_url") or ""))
        if thumb_url:
            embed["thumbnail"] = {"url": thumb_url}
        try:
            resp = await self._post_with_retry(client, webhook, {"embeds": [embed]})
            return "ok" if resp.status_code in (200, 204) else f"http {resp.status_code}: {redact_secrets(resp.text[:120])}"
        except httpx.HTTPError as exc:
            return f"error: {type(exc).__name__}"
        except Exception as exc:
            return f"error: {type(exc).__name__}"

    async def send_test(
        self, settings: dict[str, Any], client: httpx.AsyncClient, usd_rate: float = 0.0
    ) -> dict[str, Any]:
        sample = {
            "id": 0,
            "product_key": "test:demo",
            "store_id": "fravega",
            "store_name": "Monitor de Precios",
            "title": "Alerta de prueba (así te avisaremos cuando aparezca un precio bug)",
            "url": "http://127.0.0.1:8765/",
            "image_url": "",
            "seller_name": "Prueba local",
            "is_official_seller": 1,
            "alert_type": "price_error",
            "severity": "critical",
            "score": 96,
            "price": 199999.0,
            "reference_price": 899999.0,
            "drop_pct": 77.8,
            "reason": "Notificación de verificación manual",
            "stock_qty": 5,
            "created_at": "",
        }
        return await self.notify_alert(sample, settings, client, usd_rate=usd_rate)
