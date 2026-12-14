from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import httpx


class FxService:
    """Fetches and caches live Argentine USD exchange rates from DolarAPI."""

    API_URL = "https://dolarapi.com/v1/dolares"
    TTL_SECONDS = 1800  # 30 minutes

    def __init__(self) -> None:
        self._rates: dict[str, float] = {
            "oficial": 1650.0,
            "blue": 1680.0,
            "bolsa": 1665.0,
            "tarjeta": 2150.0,
        }
        self._fetched_at: float = 0.0
        self._updated_iso: str | None = None

    async def refresh(self, client: httpx.AsyncClient, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._fetched_at and (now - self._fetched_at) < self.TTL_SECONDS:
            return self.get_snapshot()
        try:
            resp = await client.get(self.API_URL, timeout=8.0)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    for item in data:
                        casa = str(item.get("casa") or "").lower()
                        venta = item.get("venta")
                        if casa and venta:
                            self._rates[casa] = float(venta)
                    self._fetched_at = now
                    self._updated_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        except Exception:
            pass
        return self.get_snapshot()

    def get_rate(self, kind: str = "bolsa") -> float:
        k = (kind or "bolsa").lower()
        if k == "mep":
            k = "bolsa"
        return float(self._rates.get(k) or self._rates.get("bolsa") or self._rates.get("blue") or 1650.0)

    def to_usd(self, ars_amount: float, kind: str = "bolsa") -> float:
        rate = self.get_rate(kind)
        if rate <= 0 or ars_amount <= 0:
            return 0.0
        return round(ars_amount / rate, 1)

    def get_snapshot(self) -> dict[str, Any]:
        return {
            "oficial": self._rates.get("oficial", 0.0),
            "blue": self._rates.get("blue", 0.0),
            "mep": self._rates.get("bolsa", 0.0),
            "tarjeta": self._rates.get("tarjeta", 0.0),
            "updated_at": self._updated_iso,
        }
