from __future__ import annotations

import logging
import re
import time
import unicodedata
from typing import Any

import httpx

from ..models import ProductSnapshot
from .base import (
    DEFAULT_HEADERS,
    StoreAdapter,
    is_placeholder_price,
    is_valid_store_host,
    normalize_list_price,
    polite_request,
    sanitize_http_url,
)

logger = logging.getLogger("monitor-precios.compragamer")

_CG_SKIP_RE = re.compile(
    r"\b(?:armado\s+de\s+pc|armado\s+item|armado\s+express|armado\s+de\s+brix|usado\s+en\s+evento)\b",
    re.I,
)


def _slugify_cg(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", name or "")
    ascii_str = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_str).strip("_")
    return cleaned or "producto"


class CompraGamerAdapter(StoreAdapter):
    """Fetches the entire public Compra Gamer JSON catalog with short TTL cache for single-URL probes."""

    PRODUCTS_URL = "https://static.compragamer.com/productos"
    SUBCATS_URL = "https://static.compragamer.com/subcategorias"
    BRANDS_URL = "https://static.compragamer.com/marcas"
    IMG_BASE = "https://imagenes.compragamer.com/productos/compragamer_Imganen_general_"

    def __init__(self, store_cfg: dict[str, Any]) -> None:
        super().__init__(store_cfg)
        self._subcats: dict[int, str] = {}
        self._brands: dict[int, str] = {}
        self._meta_retry_at: float = 0.0
        self._catalog_cache: list[ProductSnapshot] = []
        self._catalog_cache_at: float = 0.0

    async def _ensure_metadata(self, client: httpx.AsyncClient) -> None:
        now = time.monotonic()
        if self._subcats and self._brands:
            return
        if now < self._meta_retry_at:
            return
        failed = False
        if not self._subcats:
            try:
                r = await polite_request(client, "GET", self.SUBCATS_URL, headers=DEFAULT_HEADERS, retries=1, timeout=12.0)
                if r.status_code == 200 and isinstance(r.json(), list):
                    for item in r.json():
                        if isinstance(item, dict) and item.get("id") is not None:
                            self._subcats[int(item["id"])] = str(item.get("subCate") or "").strip()
                else:
                    failed = True
            except Exception as exc:
                failed = True
                logger.debug("CG subcats fetch error: %s", exc)
        if not self._brands:
            try:
                r = await polite_request(client, "GET", self.BRANDS_URL, headers=DEFAULT_HEADERS, retries=1, timeout=12.0)
                if r.status_code == 200 and isinstance(r.json(), list):
                    for item in r.json():
                        if isinstance(item, dict) and item.get("id") is not None:
                            self._brands[int(item["id"])] = str(item.get("nombre") or "").strip()
                else:
                    failed = True
            except Exception as exc:
                failed = True
                logger.debug("CG brands fetch error: %s", exc)
        if failed:
            self._meta_retry_at = now + 300.0

    @staticmethod
    def _safe_float(val: Any) -> float:
        try:
            return float(val or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _safe_int(val: Any) -> int:
        try:
            return int(val or 0)
        except (TypeError, ValueError):
            return 0

    def _parse_item(self, item: dict[str, Any]) -> ProductSnapshot | None:
        if not isinstance(item, dict):
            return None
        pid = item.get("id_producto")
        title = (item.get("nombre") or "").strip()
        if not pid or not title:
            return None
        if _CG_SKIP_RE.search(title):
            return None

        special_price = self._safe_float(item.get("precioEspecial"))
        list_price_raw = self._safe_float(item.get("precioLista"))
        prev_special = self._safe_float(item.get("precioEspecialAnterior"))

        price = special_price if special_price > 0 else list_price_raw
        if is_placeholder_price(price):
            return None

        raw_ref: float | None = None
        if prev_special > price:
            raw_ref = prev_special
        elif special_price > 0 and list_price_raw > price * 1.15:
            raw_ref = list_price_raw
        ref_list = normalize_list_price(price, raw_ref)

        stock = self._safe_int(item.get("stock"))
        vendible = self._safe_int(item.get("vendible"))
        in_stock = vendible == 1 and stock > 0

        slug = _slugify_cg(title)
        url = f"https://compragamer.com/producto/{slug}_{pid}"

        imgs = item.get("imagenes") or []
        img_url = ""
        if imgs and isinstance(imgs, list):
            imgs_sorted = sorted(
                (x for x in imgs if isinstance(x, dict)),
                key=lambda x: self._safe_int(x.get("orden") or 99),
            )
            if imgs_sorted:
                img_name = str(imgs_sorted[0].get("nombre") or "").strip()
                if img_name:
                    img_url = sanitize_http_url(f"{self.IMG_BASE}{img_name}-med.jpg")

        category = self._subcats.get(self._safe_int(item.get("id_subcategoria")), "Hardware PC")
        brand = self._brands.get(self._safe_int(item.get("id_marca")), "")

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=str(pid),
            title=title,
            price=round(price, 2),
            list_price=ref_list,
            currency="ARS",
            in_stock=in_stock,
            stock_qty=stock,
            url=url,
            image_url=img_url,
            category=category,
            brand=brand,
            seller_name="Compra Gamer",
            is_official_seller=True,
        )

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        await self._ensure_metadata(client)
        resp = await polite_request(client, "GET", self.PRODUCTS_URL, headers=DEFAULT_HEADERS, retries=2, timeout=20.0)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            raise RuntimeError("compragamer: /productos returned non-list JSON")
        snaps: list[ProductSnapshot] = []
        for item in data:
            if not isinstance(item, dict) or item.get("visible_solo_en_combo"):
                continue
            snap = self._parse_item(item)
            if snap:
                snaps.append(snap)
        self._catalog_cache = snaps
        self._catalog_cache_at = time.monotonic()
        return snaps

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
        if not is_valid_store_host(url, "compragamer.com"):
            return None
        if "/producto/" not in url.lower():
            return None
        m = re.search(r"_(\d+)(?:[/?#]|$)", url.strip())
        if not m:
            return None
        target_id = m.group(1)
        if self._catalog_cache and (time.monotonic() - self._catalog_cache_at) < 25.0:
            snaps = self._catalog_cache
        else:
            snaps = await self.fetch_products(client, settings)
        for s in snaps:
            if s.external_id == target_id:
                return s
        return None
