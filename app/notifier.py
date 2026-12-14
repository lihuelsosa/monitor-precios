from __future__ import annotations

import asyncio
import html
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Any

import httpx


def format_ars(value: float) -> str:
    return f"${value:,.0f}".replace(",", ".")


def format_usd(value: float, usd_rate: float) -> str:
    if usd_rate <= 0 or value <= 0:
        return ""
    return f"US$ {value / usd_rate:,.0f}".replace(",", ".")


class EventBus:
    """In-memory pub/sub for Server-Sent Events to connected dashboard tabs."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {"type": event_type, "data": data}
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in list(self._subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)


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
    t_esc = html.escape(title[:110], quote=True)
    b_esc = html.escape(body[:220], quote=True)
    launch_attr = f' launch="{html.escape(url, quote=True)}" activationType="protocol"' if url else ""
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
        self._last_auto_open_at: float = 0.0

    async def notify_alert(
        self,
        alert: dict[str, Any],
        settings: dict[str, Any],
        client: httpx.AsyncClient,
        usd_rate: float = 0.0,
    ) -> dict[str, Any]:
        """Dispatch an alert to dashboard SSE, Windows Toast/sound, Telegram, and Discord."""
        self.event_bus.publish("alert", alert)

        label_map = {
            "spec_outlier": "ERROR FUERA DE ESCALA",
            "digit_error": "POSIBLE FALTA DE CEROS",
            "price_error": "POSIBLE ERROR DE PRECIO",
            "market_outlier": "ANOMALÍA DE MERCADO",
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
        store = alert.get("store_name", "")
        title_prod = alert.get("title", "")
        url = alert.get("url", "")
        urgent = alert.get("severity") == "critical"

        results: dict[str, Any] = {}
        now_mono = time.monotonic()

        if settings.get("windows_sound_enabled", True):
            if alert.get("id") == 0 or (now_mono - self._last_sound_at >= 15.0):
                self._last_sound_at = now_mono
                threading.Thread(target=_play_windows_chime, args=(urgent,), daemon=True).start()
                results["sound"] = "ok"
            else:
                results["sound"] = "throttled"

        if settings.get("windows_toast_enabled", True):
            # Strict anti-spam cap: never fire more than 1 Windows toast every 20 seconds
            if alert.get("id") == 0 or (now_mono - self._last_toast_at >= 20.0):
                self._last_toast_at = now_mono
                toast_title = f"{kind} (-{drop:.0f}%) en {store}"
                toast_body = f"{price_display} (antes {ref_str}) — {title_prod}"
                ok, msg = await asyncio.to_thread(_show_windows_toast, toast_title, toast_body, url)
                results["windows_toast"] = "ok" if ok else f"error: {msg}"
            else:
                results["windows_toast"] = "throttled"

        # Optional: auto-open critical pricing errors in user's browser (strictly human checkout)
        if (
            settings.get("auto_open_critical_url", False)
            and urgent
            and alert.get("alert_type") in ("price_error", "digit_error", "market_outlier", "watchlist_hit")
            and alert.get("id", 0) != 0
            and url
            and (now_mono - self._last_auto_open_at >= 12.0)
        ):
            self._last_auto_open_at = now_mono
            threading.Thread(target=webbrowser.open_new_tab, args=(url,), daemon=True).start()
            results["auto_open"] = "opened"

        if settings.get("telegram_enabled") and settings.get("telegram_bot_token") and settings.get("telegram_chat_id"):
            results["telegram"] = await self._send_telegram(alert, kind, price_display, ref_str, settings, client)

        if settings.get("discord_enabled") and settings.get("discord_webhook_url"):
            results["discord"] = await self._send_discord(alert, kind, price_display, ref_str, settings, client)

        return results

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
        chat_id = str(settings["telegram_chat_id"]).strip()
        csi_n = int(alert.get("max_csi") or 0)
        csi_v = float(alert.get("csi_value") or 0.0)
        csi_line = f"Cuotas: <b>{csi_n} sin interés de {format_ars(csi_v)}</b>\n" if csi_n >= 2 and csi_v > 0 else ""
        err_tag = str(alert.get("error_tag") or "")
        margin_val = float(alert.get("margin_ars") or 0.0)
        liq = str(alert.get("liquidity") or "")
        meta_parts = []
        if err_tag:
            meta_parts.append(f"Patrón: <b>{html.escape(err_tag)}</b>")
        if margin_val > 0:
            meta_parts.append(f"Ahorro: <b>+{format_ars(margin_val)}</b>")
        if liq:
            meta_parts.append(f"Liquidez: {html.escape(liq)}")
        meta_line = (", ".join(meta_parts) + "\n") if meta_parts else ""
        cart_url = str(alert.get("cart_url") or "")
        cart_link = f' | <a href="{html.escape(cart_url, quote=True)}">Directo al carrito</a>' if cart_url else ""
        text = (
            f"<b>{html.escape(kind)} (-{float(alert['drop_pct']):.1f}%)</b>\n"
            f"<b>{html.escape(str(alert['title']))}</b>\n"
            f"Tienda: {html.escape(str(alert['store_name']))}\n"
            f"Precio actual: <b>{html.escape(price_display)}</b> (ref. {ref_str})\n"
            f"{csi_line}{meta_line}"
            f"Puntaje: {int(alert.get('score') or 50)}/100\n"
            f"Motivo: {html.escape(str(alert['reason']))}\n"
            f"<a href=\"{html.escape(str(alert['url']), quote=True)}\">Abrir producto</a>{cart_link}"
        )
        try:
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": False,
                },
                timeout=12.0,
            )
            return "ok" if resp.status_code == 200 else f"http {resp.status_code}: {resp.text[:120]}"
        except Exception as exc:
            return f"error: {exc}"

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
        color = 0xEF4444 if alert.get("severity") == "critical" else 0xF59E0B
        csi_n = int(alert.get("max_csi") or 0)
        csi_v = float(alert.get("csi_value") or 0.0)
        fields = [
            {"name": "Precio actual", "value": price_display, "inline": True},
            {"name": "Referencia", "value": ref_str, "inline": True},
            {"name": "Puntaje", "value": f"{int(alert.get('score') or 50)}/100", "inline": True},
            {"name": "Vendedor", "value": str(alert.get("seller_name") or alert["store_name"]), "inline": True},
        ]
        if csi_n >= 2 and csi_v > 0:
            fields.append({"name": "Financiación", "value": f"{csi_n} CSI de {format_ars(csi_v)}", "inline": True})
        if alert.get("error_tag"):
            fields.append({"name": "Diagnóstico", "value": str(alert["error_tag"]), "inline": True})
        if float(alert.get("margin_ars") or 0) > 0:
            fields.append({"name": "Ahorro / Margen", "value": f"+{format_ars(float(alert['margin_ars']))}", "inline": True})
        if alert.get("liquidity"):
            fields.append({"name": "Liquidez reventa", "value": str(alert["liquidity"]).capitalize(), "inline": True})
        fields.append({"name": "Detalle", "value": str(alert.get("reason") or ""), "inline": False})
        cart_url = str(alert.get("cart_url") or "")
        desc = f"[{alert['title']}]({alert['url']})" + (f"\n[Agregar directo al carrito]({cart_url})" if cart_url else "")
        embed: dict[str, Any] = {
            "title": f"{kind} (-{float(alert['drop_pct']):.1f}%) — {alert['store_name']}",
            "description": desc,
            "color": color,
            "fields": fields,
        }
        if alert.get("image_url"):
            embed["thumbnail"] = {"url": alert["image_url"]}
        try:
            resp = await client.post(webhook, json={"embeds": [embed]}, timeout=12.0)
            return "ok" if resp.status_code in (200, 204) else f"http {resp.status_code}: {resp.text[:120]}"
        except Exception as exc:
            return f"error: {exc}"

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
