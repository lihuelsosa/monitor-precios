from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from .country import COUNTRY, LOCAL_CURRENCY

logger = logging.getLogger("monitor-precios.fx")


class FxService:
    """Live USD rates: AR multi-rate from DolarAPI; other countries a single market rate from open.er-api.com."""

    API_URL = "https://dolarapi.com/v1/dolares"
    OPEN_ER_URL = "https://open.er-api.com/v6/latest/USD"
    TTL_SECONDS = 1800  # 30 minutes
    MIN_RATE = COUNTRY.usd_rate_min
    MAX_RATE = COUNTRY.usd_rate_max

    def __init__(self) -> None:
        if COUNTRY.fx_provider == "dolarapi":
            self._rates: dict[str, float] = {
                "oficial": 1650.0,
                "blue": 1680.0,
                "bolsa": 1665.0,
                "tarjeta": 2150.0,
            }
        else:
            r0 = COUNTRY.usd_rate_default
            self._rates = {"oficial": r0, "blue": r0, "bolsa": r0, "tarjeta": r0}
        self._fetched_at: float = 0.0
        self._updated_iso: str | None = None

    @property
    def is_stale(self) -> bool:
        if not self._fetched_at:
            return True
        return (time.monotonic() - self._fetched_at) >= (self.TTL_SECONDS * 2)

    def hydrate_from_dict(self, data: dict[str, Any] | None) -> None:
        if not isinstance(data, dict):
            return
        loaded = False
        for key in ("oficial", "blue", "bolsa", "tarjeta", "mep"):
            raw = data.get(key)
            if raw is None:
                continue
            try:
                val = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(val) and self.MIN_RATE <= val <= self.MAX_RATE:
                norm_key = "bolsa" if key == "mep" else key
                self._rates[norm_key] = val
                loaded = True
        if loaded and data.get("updated_at"):
            self._updated_iso = str(data["updated_at"])

    def export_rates(self) -> dict[str, Any]:
        return {
            "oficial": self._rates.get("oficial", 0.0),
            "blue": self._rates.get("blue", 0.0),
            "bolsa": self._rates.get("bolsa", 0.0),
            "tarjeta": self._rates.get("tarjeta", 0.0),
            "updated_at": self._updated_iso,
        }

    async def refresh(self, client: httpx.AsyncClient, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._fetched_at and (now - self._fetched_at) < self.TTL_SECONDS:
            return self.get_snapshot()
        if COUNTRY.fx_provider == "open_er_api":
            return await self._refresh_single_rate(client, now)
        try:
            resp = await client.get(self.API_URL, timeout=8.0)
            if resp.status_code != 200:
                logger.warning("FX refresh HTTP %s from %s", resp.status_code, self.API_URL)
                return self.get_snapshot()
            data = resp.json()
            if not isinstance(data, list):
                logger.warning("FX refresh returned non-list payload")
                return self.get_snapshot()
            updated_core = False
            for item in data:
                if not isinstance(item, dict):
                    continue
                casa = str(item.get("casa") or "").strip().lower()
                venta = item.get("venta")
                if not casa or venta is None:
                    continue
                try:
                    val = float(venta)
                except (TypeError, ValueError):
                    continue
                if not (math.isfinite(val) and self.MIN_RATE <= val <= self.MAX_RATE):
                    logger.warning("Ignoring out-of-bounds FX rate for %s: %r", casa, venta)
                    continue
                self._rates[casa] = val
                if casa in ("bolsa", "blue", "oficial"):
                    updated_core = True
            if updated_core:
                self._fetched_at = now
                self._updated_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
            else:
                logger.warning("FX refresh did not contain any valid core rates (bolsa/blue/oficial)")
        except Exception as exc:
            logger.warning("FX refresh failed: %s", exc)
        return self.get_snapshot()

    async def _refresh_single_rate(self, client: httpx.AsyncClient, now: float) -> dict[str, Any]:
        try:
            resp = await client.get(self.OPEN_ER_URL, timeout=8.0)
            if resp.status_code != 200:
                logger.warning("FX refresh HTTP %s from %s", resp.status_code, self.OPEN_ER_URL)
                return self.get_snapshot()
            data = resp.json()
            val = float(((data or {}).get("rates") or {}).get(LOCAL_CURRENCY) or 0.0)
            if not (math.isfinite(val) and self.MIN_RATE <= val <= self.MAX_RATE):
                logger.warning("Ignoring out-of-bounds USD/%s rate: %r", LOCAL_CURRENCY, val)
                return self.get_snapshot()
            for k in ("oficial", "blue", "bolsa", "tarjeta"):
                self._rates[k] = val
            self._fetched_at = now
            self._updated_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        except Exception as exc:
            logger.warning("FX refresh failed: %s", exc)
        return self.get_snapshot()

    def get_rate(self, kind: str = "bolsa") -> float:
        k = (kind or "bolsa").lower()
        if k == "mep":
            k = "bolsa"
        return float(self._rates.get(k) or self._rates.get("bolsa") or self._rates.get("blue") or COUNTRY.usd_rate_default)

    def to_usd(self, ars_amount: float, kind: str = "bolsa") -> float:
        rate = self.get_rate(kind)
        if rate <= 0 or ars_amount <= 0 or not math.isfinite(ars_amount):
            return 0.0
        return round(ars_amount / rate, 1)

    def get_snapshot(self) -> dict[str, Any]:
        return {
            "oficial": self._rates.get("oficial", 0.0),
            "blue": self._rates.get("blue", 0.0),
            "mep": self._rates.get("bolsa", 0.0),
            "tarjeta": self._rates.get("tarjeta", 0.0),
            "updated_at": self._updated_iso,
            "is_stale": self.is_stale,
        }
