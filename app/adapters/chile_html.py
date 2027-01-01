from __future__ import annotations

import html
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


class AbcdinHtmlAdapter(StoreAdapter):
    BASE = "https://www.abcdin.cl"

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
            url = f"{self.BASE}/on/demandware.store/Sites-Abc-Site/es_CL/Search-Show"
            try:
                request = client.build_request(
                    "GET",
                    url,
                    params={"q": text, "srule": "price-low-to-high"},
                    headers={**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml"},
                )
                resp = await client.send(request, follow_redirects=True)
            except httpx.HTTPError:
                continue
            if resp.status_code != 200:
                continue

            for pid_match in re.finditer(r'data-pid="(\d+)"', resp.text):
                product_id = pid_match.group(1)
                tile_start = resp.text.rfind("lp-product-tile", 0, pid_match.start())
                start = max(0, tile_start - 500 if tile_start >= 0 else pid_match.start() - 200)
                next_tile = resp.text.find("lp-product-tile", pid_match.start())
                end = min(len(resp.text), next_tile if next_tile >= 0 else pid_match.start() + 25000)
                block = resp.text[start:end]

                name_match = re.search(r'data-product-name="([^"]+)"', block, re.I)
                if name_match:
                    name = html.unescape(name_match.group(1)).strip()
                else:
                    name_match = re.search(r'<a[^>]+itemprop="url"[^>]*>(.*?)</a>', block, re.I | re.S)
                    if not name_match:
                        continue
                    name = html.unescape(re.sub(r"<[^>]+>", "", name_match.group(1) or "")).strip()

                price_match = re.search(
                    r'<span[^>]+class="[^"]*price[^"]*"[^>]+data-value="([0-9.]+)"',
                    block,
                    re.I,
                )
                if not price_match:
                    price_match = re.search(r'data-value="([0-9.]+)"', block, re.I)
                if not price_match:
                    continue
                try:
                    price = float(price_match.group(1).replace(",", "."))
                except (TypeError, ValueError):
                    continue
                if not name or is_placeholder_price(price):
                    continue

                link_match = re.search(r'href="([^"]+)"[^>]+itemprop="url"', block, re.I)
                if not link_match:
                    link_match = re.search(r'href="([^"]+\.html)"', block, re.I)
                product_url = link_match.group(1) if link_match else f"{self.BASE}/{product_id}.html"
                if product_url.startswith("/"):
                    product_url = self.BASE + product_url
                image_match = re.search(r'<img[^>]+itemprop="image"[^>]+src="([^"]+)"', block, re.I)
                if not image_match:
                    image_match = re.search(r'<img[^>]+src="([^"]+)"', block, re.I)
                image_url = image_match.group(1) if image_match else ""
                seen[product_id] = ProductSnapshot(
                    store_id=self.store_id,
                    store_name=self.store_name,
                    external_id=product_id,
                    title=name,
                    price=price,
                    list_price=None,
                    currency="CLP",
                    in_stock=True,
                    stock_qty=None,
                    url=product_url,
                    image_url=image_url,
                    category=str(query.get("label") or "General"),
                    brand="",
                    seller_name="Abcdin",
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
