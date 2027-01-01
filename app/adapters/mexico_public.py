from __future__ import annotations

import html
import json
import re
from typing import Any

import httpx

from ..models import ProductSnapshot
from .base import (
    DEFAULT_HEADERS,
    StoreAdapter,
    is_placeholder_price,
    polite_request,
)


class SearsAlgoliaAdapter(StoreAdapter):
    """Reads Sears Mexico's public Algolia search index."""

    ALGOLIA_URL = "https://6M62U1ZBKU-dsn.algolia.net/1/indexes/*/queries"
    APPLICATION_ID = "6M62U1ZBKU"
    PUBLIC_API_KEY = "6698ccede119391b5f6db5c39352b1f2"

    async def fetch_products(
        self,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        *,
        fast_only: bool = False,
    ) -> list[ProductSnapshot]:
        queries = list(self.cfg.get("queries", []))
        if fast_only:
            queries = [q for q in queries if q.get("fast")] or queries[:4]
        seen: dict[str, ProductSnapshot] = {}
        headers = {
            **DEFAULT_HEADERS,
            "Content-Type": "application/json",
            "X-Algolia-Application-ID": self.APPLICATION_ID,
            "X-Algolia-API-Key": self.PUBLIC_API_KEY,
        }
        for query in queries:
            text = str(query.get("text") or "")
            if not text:
                continue
            body = {
                "requests": [{
                    "indexName": "sears",
                    "params": f"query={text}&page=0&hitsPerPage=100",
                }]
            }
            try:
                resp = await polite_request(
                    client,
                    "POST",
                    self.ALGOLIA_URL,
                    headers=headers,
                    json=body,
                    retries=2,
                    timeout=20,
                )
            except httpx.HTTPError:
                continue
            if resp.status_code != 200:
                continue
            try:
                payload = resp.json()
                hits = payload["results"][0].get("hits") or []
            except (KeyError, IndexError, ValueError):
                continue

            for hit in hits:
                if not isinstance(hit, dict):
                    continue
                if hit.get("is_active") is False:
                    continue
                title = str(hit.get("title") or hit.get("name") or "").strip()
                sku = str(hit.get("sku") or hit.get("objectID") or "").strip()
                try:
                    price = float(hit.get("sale_price") or hit.get("price") or 0)
                except (TypeError, ValueError):
                    continue
                if not title or not sku or is_placeholder_price(price):
                    continue
                try:
                    stock = int(hit.get("stock") or 0)
                except (TypeError, ValueError):
                    stock = 0
                photos = hit.get("photos") or []
                image_url = ""
                if isinstance(photos, list) and photos:
                    image_url = str(photos[0].get("source") or photos[0].get("thumbnail") or "")
                list_price = float(hit.get("price") or 0)
                if list_price <= price:
                    list_price = None
                seen[sku] = ProductSnapshot(
                    store_id=self.store_id,
                    store_name=self.store_name,
                    external_id=sku,
                    title=title,
                    price=price,
                    list_price=list_price,
                    currency="MXN",
                    in_stock=stock > 0,
                    stock_qty=stock,
                    url=f"https://www.sears.com.mx/producto/{sku}",
                    image_url=image_url,
                    category=str(query.get("label") or "Electro"),
                    brand=str(hit.get("brand") or ""),
                    seller_name="Sears",
                    is_official_seller=True,
                )
        return list(seen.values())

    async def fetch_single_url(
        self,
        client: httpx.AsyncClient,
        url: str,
        settings: dict[str, Any],
    ) -> ProductSnapshot | None:
        return None


class BodegaAurreraNextAdapter(StoreAdapter):
    """Reads server-rendered Next.js search product data from Bodega Aurrera."""

    BASE = "https://www.bodegaaurrera.com.mx"

    @staticmethod
    def _find_item_stacks(value: Any) -> list[Any]:
        found: list[Any] = []
        if isinstance(value, dict):
            if "itemStacks" in value and isinstance(value["itemStacks"], list):
                found.extend(value["itemStacks"])
                return found
            for nested in value.values():
                found.extend(BodegaAurreraNextAdapter._find_item_stacks(nested))
        elif isinstance(value, list):
            for nested in value:
                found.extend(BodegaAurreraNextAdapter._find_item_stacks(nested))
        return found

    async def fetch_products(
        self,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        *,
        fast_only: bool = False,
    ) -> list[ProductSnapshot]:
        queries = list(self.cfg.get("queries", []))
        if fast_only:
            queries = [q for q in queries if q.get("fast")] or queries[:4]
        seen: dict[str, ProductSnapshot] = {}
        for query in queries:
            text = str(query.get("text") or "")
            if not text:
                continue
            url = (
                f"{self.BASE}/search?"
                f"{httpx.QueryParams({'query': text, 'facet': '', 'stores': '3874', 'sort': 'best_match', 'page': '1'})}"
            )
            try:
                resp = await client.get(url, timeout=25)
            except httpx.HTTPError:
                continue
            if resp.status_code != 200:
                continue
            stacks: list[Any] = []
            next_match = re.search(
                r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>',
                resp.text,
                re.I | re.S,
            )
            if next_match:
                try:
                    next_data = json.loads(next_match.group(1))
                    stacks = self._find_item_stacks(next_data)
                except (json.JSONDecodeError, TypeError):
                    stacks = []
            for script_match in re.finditer(
                r"<script[^>]*>(.*?)</script>",
                resp.text,
                re.I | re.S,
            ):
                raw = script_match.group(1).strip()
                if not raw.startswith("{"):
                    continue
                try:
                    data = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                stacks = self._find_item_stacks(data)
                if stacks:
                    break
            if not stacks:
                continue
            for stack in stacks:
                if not isinstance(stack, dict):
                    continue
                for item in stack.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    title = str(item.get("name") or "").strip()
                    item_id = str(item.get("usItemId") or item.get("id") or "").strip()
                    if not title or not item_id:
                        continue
                    try:
                        price = float(item.get("price") or 0)
                    except (TypeError, ValueError):
                        continue
                    if is_placeholder_price(price):
                        continue
                    canonical = str(item.get("canonicalUrl") or "")
                    product_url = self.BASE + canonical if canonical.startswith("/") else canonical
                    image_info = item.get("imageInfo") or {}
                    image_url = str(image_info.get("thumbnailUrl") or "")
                    in_stock = not bool(item.get("isOutOfStock"))
                    seen[item_id] = ProductSnapshot(
                        store_id=self.store_id,
                        store_name=self.store_name,
                        external_id=item_id,
                        title=html.unescape(title),
                        price=price,
                        list_price=None,
                        currency="MXN",
                        in_stock=in_stock,
                        stock_qty=None,
                        url=product_url,
                        image_url=image_url,
                        category=str(query.get("label") or "General"),
                        brand=str(item.get("brand") or ""),
                        seller_name=str(item.get("sellerName") or "Bodega Aurrera"),
                        is_official_seller=True,
                    )
        return list(seen.values())

    async def fetch_single_url(
        self,
        client: httpx.AsyncClient,
        url: str,
        settings: dict[str, Any],
    ) -> ProductSnapshot | None:
        return None
