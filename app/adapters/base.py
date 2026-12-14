from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import httpx

from ..models import ProductSnapshot

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-AR,es;q=0.9,en;q=0.8",
}


class StoreAdapter(ABC):
    def __init__(self, store_cfg: dict[str, Any]) -> None:
        self.cfg = store_cfg
        self.store_id: str = store_cfg["id"]
        self.store_name: str = store_cfg["name"]

    @abstractmethod
    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any]
    ) -> list[ProductSnapshot]:
        raise NotImplementedError

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
        return None

    async def check_delivery(
        self,
        client: httpx.AsyncClient,
        *,
        sku_id: str,
        seller_id: str,
        external_id: str,
        postal_code: str,
    ) -> dict[str, Any]:
        """Verify if product is actually deliverable to postal_code. Default: supported=False."""
        return {"supported": False, "deliverable": True, "postal_code": postal_code, "message": ""}
