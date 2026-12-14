from __future__ import annotations

import asyncio
import html
import re
from typing import Any
from urllib.parse import urlencode

import httpx

from ..models import ProductSnapshot
from .base import DEFAULT_HEADERS, StoreAdapter

_ARTICLE_RE = re.compile(
    r'<article[^>]*itemtype="http://schema\.org/Product"[^>]*>(.*?)</article>',
    re.S | re.I,
)
_HREF_RE = re.compile(r'href="(/product/[^"]+)"', re.I)
_IMG_RE = re.compile(r'<img[^>]*src="([^"]+)"[^>]*itemprop="image"', re.I)
_IMG_ALT_RE = re.compile(r'itemprop="image"[^>]*src="([^"]+)"', re.I)
_STORE_RE = re.compile(r'<p[^>]*class="store"[^>]*>(.*?)</p>', re.S | re.I)
_NAME_RE = re.compile(r'itemprop="name"[^>]*>(.*?)</p>', re.S | re.I)
_PRICE_RE = re.compile(r'itemprop="price"[^>]*content="([0-9.,]+)"', re.I)
_INSTOCK_RE = re.compile(r'itemprop="availability"[^>]*href="[^"]*InStock"', re.I)


def _clean_html_text(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(txt)).strip()


class HardGamersAdapter(StoreAdapter):
    """Polite Schema.org reader for HardGamers (aggregates 30+ Argentine PC hardware stores)."""

    BASE = "https://www.hardgamers.com.ar"

    def _parse_cards(self, page_html: str, category_label: str = "") -> list[ProductSnapshot]:
        results: list[ProductSnapshot] = []
        for block in _ARTICLE_RE.findall(page_html):
            m_href = _HREF_RE.search(block)
            m_name = _NAME_RE.search(block)
            m_price = _PRICE_RE.search(block)
            if not (m_href and m_name and m_price):
                continue

            href = m_href.group(1).strip()
            ext_id = href.replace("/product/", "").strip("/")
            title = _clean_html_text(m_name.group(1))
            try:
                price = float(m_price.group(1).replace(",", "."))
            except ValueError:
                continue
            if not ext_id or not title or price <= 0:
                continue

            m_store = _STORE_RE.search(block)
            store_seller = _clean_html_text(m_store.group(1)) if m_store else "HardGamers"

            m_img = _IMG_RE.search(block) or _IMG_ALT_RE.search(block)
            img_url = html.unescape(m_img.group(1)) if m_img else ""
            if img_url.startswith("/"):
                img_url = self.BASE + img_url

            in_stock = bool(_INSTOCK_RE.search(block)) or True
            results.append(
                ProductSnapshot(
                    store_id=self.store_id,
                    store_name=self.store_name,
                    external_id=ext_id,
                    title=title,
                    price=round(price, 2),
                    list_price=None,
                    currency="ARS",
                    in_stock=in_stock,
                    stock_qty=None,
                    url=f"{self.BASE}{href}",
                    image_url=img_url,
                    category=category_label or "Hardware PC",
                    brand="",
                    seller_name=store_seller,
                    is_official_seller=True,
                )
            )
        return results

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        seen: dict[str, ProductSnapshot] = {}
        headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"}
        queries = self.cfg.get("queries", [])
        if fast_only:
            queries = [q for q in queries if q.get("fast")] or queries[:4]

        sem = asyncio.Semaphore(3)

        async def run_query(query: dict[str, Any]) -> list[ProductSnapshot]:
            async with sem:
                path = query.get("path")
                category = query.get("category")
                text_q = query.get("text")
                order = query.get("order")
                label = query.get("label", "Hardware PC")
                pages = 1 if fast_only else int(query.get("pages", 1))
                local: list[ProductSnapshot] = []

                for page_num in range(1, pages + 1):
                    if path:
                        url = f"{self.BASE}{path}" if page_num == 1 else f"{self.BASE}{path}?page={page_num}"
                    else:
                        params: dict[str, Any] = {"page": page_num}
                        if category:
                            params["category"] = category
                        if text_q:
                            params["text"] = text_q
                        if order:
                            params["order"] = order
                        url = f"{self.BASE}/search?{urlencode(params)}"

                    try:
                        resp = await client.get(url, headers=headers, timeout=16.0)
                    except httpx.HTTPError:
                        break

                    if resp.status_code != 200:
                        break

                    cards = self._parse_cards(resp.text, category_label=label)
                    if not cards:
                        break
                    local.extend(cards)
                    await asyncio.sleep(0.22)
                return local

        batches = await asyncio.gather(*(run_query(q) for q in queries))
        for batch in batches:
            for snap in batch:
                existing = seen.get(snap.external_id)
                if existing is None or snap.price < existing.price:
                    seen[snap.external_id] = snap

        return list(seen.values())

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
        if "hardgamers.com.ar/product/" not in url.lower():
            return None
        headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"}
        try:
            resp = await client.get(url.strip(), headers=headers, timeout=15.0)
            if resp.status_code != 200:
                return None
            txt = resp.text
            m_title = re.search(r'<h1[^>]*>(.*?)</h1>', txt, re.S | re.I)
            m_price = _PRICE_RE.search(txt)
            if not (m_title and m_price):
                return None
            title = _clean_html_text(m_title.group(1))
            price = float(m_price.group(1).replace(",", "."))
            ext_id = url.strip().split("/product/")[-1].split("?")[0].strip("/")
            m_store = _STORE_RE.search(txt)
            seller = _clean_html_text(m_store.group(1)) if m_store else "HardGamers"
            return ProductSnapshot(
                store_id=self.store_id,
                store_name=self.store_name,
                external_id=ext_id,
                title=title,
                price=round(price, 2),
                list_price=None,
                currency="ARS",
                in_stock=True,
                url=url.strip(),
                category="Hardware PC",
                seller_name=seller,
                is_official_seller=True,
            )
        except Exception:
            return None
