from __future__ import annotations

import re
import unicodedata
from typing import Any

import httpx

from ..models import ProductSnapshot
from .base import DEFAULT_HEADERS, StoreAdapter


def _slugify_cg(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", name or "")
    ascii_str = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_str).strip("_")
    return cleaned or "producto"


class CompraGamerAdapter(StoreAdapter):
    """Fetches the entire public Compra Gamer JSON catalog in a single lightweight request."""

    PRODUCTS_URL = "https://static.compragamer.com/productos"
    SUBCATS_URL = "https://static.compragamer.com/subcategorias"
    BRANDS_URL = "https://static.compragamer.com/marcas"
    IMG_BASE = "https://imagenes.compragamer.com/productos/compragamer_Imganen_general_"

    def __init__(self, store_cfg: dict[str, Any]) -> None:
        super().__init__(store_cfg)
        self._subcats: dict[int, str] = {}
        self._brands: dict[int, str] = {}

    async def _ensure_metadata(self, client: httpx.AsyncClient) -> None:
        if not self._subcats:
            try:
                r = await client.get(self.SUBCATS_URL, headers=DEFAULT_HEADERS, timeout=12.0)
                if r.status_code == 200:
                    for item in r.json():
                        self._subcats[int(item["id"])] = str(item.get("subCate") or "").strip()
            except Exception:
                pass
        if not self._brands:
            try:
                r = await client.get(self.BRANDS_URL, headers=DEFAULT_HEADERS, timeout=12.0)
                if r.status_code == 200:
                    for item in r.json():
                        self._brands[int(item["id"])] = str(item.get("nombre") or "").strip()
            except Exception:
                pass

    def _parse_item(self, item: dict[str, Any]) -> ProductSnapshot | None:
        pid = item.get("id_producto")
        title = (item.get("nombre") or "").strip()
        if not pid or not title:
            return None

        # precioEspecial is transfer/cash price; precioLista is list/card price
        price = float(item.get("precioEspecial") or 0.0)
        list_price_raw = float(item.get("precioLista") or 0.0)
        prev_special = float(item.get("precioEspecialAnterior") or 0.0)
        if price <= 0:
            price = list_price_raw
        if price <= 0:
            return None

        # Use previous special price if greater, else list price (if noticeably above special)
        ref_list: float | None = None
        if prev_special > price:
            ref_list = prev_special
        elif list_price_raw > price * 1.15:
            ref_list = list_price_raw

        stock = int(item.get("stock") or 0)
        vendible = int(item.get("vendible") or 0)
        in_stock = vendible == 1 and stock > 0

        slug = _slugify_cg(title)
        url = f"https://compragamer.com/producto/{slug}_{pid}"

        imgs = item.get("imagenes") or []
        img_url = ""
        if imgs:
            imgs_sorted = sorted(imgs, key=lambda x: int(x.get("orden") or 99))
            img_name = imgs_sorted[0].get("nombre") or ""
            if img_name:
                img_url = f"{self.IMG_BASE}{img_name}-med.jpg"

        category = self._subcats.get(int(item.get("id_subcategoria") or 0), "Hardware PC")
        brand = self._brands.get(int(item.get("id_marca") or 0), "")

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=str(pid),
            title=title,
            price=round(price, 2),
            list_price=round(ref_list, 2) if ref_list else None,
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
        self, client: httpx.AsyncClient, settings: dict[str, Any]
    ) -> list[ProductSnapshot]:
        await self._ensure_metadata(client)
        resp = await client.get(self.PRODUCTS_URL, headers=DEFAULT_HEADERS, timeout=20.0)
        resp.raise_for_status()
        data = resp.json()
        snaps: list[ProductSnapshot] = []
        for item in data:
            if item.get("visible_solo_en_combo"):
                continue
            snap = self._parse_item(item)
            if snap:
                snaps.append(snap)
        return snaps

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
        if "compragamer.com" not in url.lower():
            return None
        m = re.search(r"(\d+)(?:/)?(?:\?.*)?$", url.strip())
        if not m:
            return None
        target_id = m.group(1)
        snaps = await self.fetch_products(client, settings)
        for s in snaps:
            if s.external_id == target_id:
                return s
        return None
