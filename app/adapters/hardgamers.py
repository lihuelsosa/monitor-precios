from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Any
from urllib.parse import urlencode

import httpx

from ..models import ProductSnapshot
from .base import (
    DEFAULT_HEADERS,
    StoreAdapter,
    dedupe_snapshots,
    is_non_ars_currency,
    is_placeholder_price,
    is_valid_store_host,
    parse_ar_price,
    polite_request,
    sanitize_http_url,
    select_rotating_queries,
)

logger = logging.getLogger("monitor-precios.hardgamers")

_ARTICLE_RE = re.compile(
    r'<article[^>]*itemtype="https?://schema\.org/Product"[^>]*>(.*?)</article>',
    re.S | re.I,
)
_HREF_RE = re.compile(r'href="(/product/[^"]+)"', re.I)
_IMG_RE = re.compile(r'<img[^>]*src="([^"]+)"[^>]*itemprop="image"', re.I)
_IMG_ALT_RE = re.compile(r'itemprop="image"[^>]*src="([^"]+)"', re.I)
_STORE_RE = re.compile(r'<p[^>]*class="store"[^>]*>(.*?)</p>', re.S | re.I)
_NAME_RE = re.compile(r'itemprop="name"[^>]*>(.*?)</(?:p|h[1-6]|div|span|a)>', re.S | re.I)
_PRICE_RE = re.compile(
    r'itemprop="price"[^>]*content="([0-9.,]+)"|content="([0-9.,]+)"[^>]*itemprop="price"',
    re.I,
)
_CURRENCY_RE = re.compile(
    r'itemprop="priceCurrency"[^>]*content="([A-Za-z]+)"|content="([A-Za-z]+)"[^>]*itemprop="priceCurrency"',
    re.I,
)
_INSTOCK_RE = re.compile(r'itemprop="availability"[^>]*href="[^"]*InStock"', re.I)
_OUTOFSTOCK_RE = re.compile(r'itemprop="availability"[^>]*href="[^"]*OutOfStock"', re.I)


def _clean_html_text(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(txt)).strip()


class HardGamersAdapter(StoreAdapter):
    """Polite Schema.org reader for HardGamers (aggregates 30+ 3P Argentine PC hardware stores)."""

    BASE = "https://www.hardgamers.com.ar"

    def _parse_cards(self, page_html: str, category_label: str = "") -> list[ProductSnapshot]:
        results: list[ProductSnapshot] = []
        for block in _ARTICLE_RE.findall(page_html):
            m_href = _HREF_RE.search(block)
            m_name = _NAME_RE.search(block)
            m_price = _PRICE_RE.search(block)
            if not (m_href and m_name and m_price):
                continue

            m_curr = _CURRENCY_RE.search(block)
            curr_code = (m_curr.group(1) or m_curr.group(2)) if m_curr else ""
            raw_price = m_price.group(1) or m_price.group(2)
            if is_non_ars_currency(curr_code, raw_price):
                continue

            href = m_href.group(1).strip()
            ext_id = href.replace("/product/", "").strip("/")
            title = _clean_html_text(m_name.group(1))
            price = parse_ar_price(raw_price, is_json_numeric=True)
            if not ext_id or not title or is_placeholder_price(price):
                continue

            m_store = _STORE_RE.search(block)
            store_seller = _clean_html_text(m_store.group(1)) if m_store else "HardGamers"

            m_img = _IMG_RE.search(block) or _IMG_ALT_RE.search(block)
            img_url = html.unescape(m_img.group(1)) if m_img else ""
            if img_url.startswith("/"):
                img_url = self.BASE + img_url
            img_url = sanitize_http_url(img_url)

            if _OUTOFSTOCK_RE.search(block):
                in_stock = False
            elif _INSTOCK_RE.search(block):
                in_stock = True
            else:
                in_stock = "sin stock" not in block.lower()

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
                    # HardGamers aggregates 3P stores — never tag them as official single-retailer stock
                    is_official_seller=False,
                )
            )
        return results

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        seen: dict[str, ProductSnapshot] = {}
        headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"}
        all_queries = self.cfg.get("queries", [])
        if fast_only:
            fast_q = [q for q in all_queries if q.get("fast")]
            queries, self._fast_cursor = select_rotating_queries(fast_q or all_queries, 4, self._fast_cursor)
        else:
            queries = all_queries

        if not queries:
            return []

        sem = asyncio.Semaphore(3)
        queries_failed = 0
        last_error = ""

        async def run_query(query: dict[str, Any]) -> tuple[list[ProductSnapshot], str]:
            async with sem:
                path = query.get("path")
                category = query.get("category")
                text_q = query.get("text")
                order = query.get("order")
                label = query.get("label", "Hardware PC")
                pages = 1 if fast_only else int(query.get("pages", 1))
                local: list[ProductSnapshot] = []
                prev_ids: set[str] = set()
                err = ""

                for page_num in range(1, pages + 1):
                    if path:
                        sep = "&" if "?" in path else "?"
                        url = f"{self.BASE}{path}" if page_num == 1 else f"{self.BASE}{path}{sep}page={page_num}"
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
                        resp = await polite_request(client, "GET", url, headers=headers, retries=2, timeout=16.0)
                    except httpx.HTTPError as exc:
                        err = f"{type(exc).__name__}: {exc}"
                        break

                    if resp.status_code != 200:
                        err = f"HTTP {resp.status_code}"
                        break

                    cards = self._parse_cards(resp.text, category_label=label)
                    if not cards:
                        break
                    cur_ids = {c.external_id for c in cards}
                    if prev_ids and cur_ids.issubset(prev_ids):
                        break
                    prev_ids.update(cur_ids)
                    local.extend(cards)
                    await asyncio.sleep(0.22)
                return local, err

        batches = await asyncio.gather(*(run_query(q) for q in queries), return_exceptions=True)
        for batch in batches:
            if isinstance(batch, Exception):
                queries_failed += 1
                last_error = str(batch)
                continue
            cards, err = batch
            if err and not cards:
                queries_failed += 1
                last_error = err
            for snap in cards:
                seen[snap.external_id] = dedupe_snapshots(seen.get(snap.external_id), snap)

        is_rate_limited = "HTTP 429" in last_error
        if not is_rate_limited and (
            queries_failed == len(queries)
            or (not seen and len(queries) > 0 and queries_failed / len(queries) >= 0.8)
        ):
            raise RuntimeError(f"{self.store_id}: {queries_failed}/{len(queries)} queries failed ({last_error})")

        return list(seen.values())

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
        raw_url = (url or "").strip()
        if not is_valid_store_host(raw_url, "hardgamers.com.ar") or "/product/" not in raw_url.lower():
            return None
        headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"}
        try:
            resp = await polite_request(client, "GET", raw_url, headers=headers, retries=1, timeout=15.0)
            if resp.status_code != 200:
                return None
            txt = resp.text
            # Scope extraction to the main product container when present
            m_main = re.search(r'<main[^>]*>(.*?)</main>', txt, re.S | re.I)
            scoped = m_main.group(1) if m_main else txt
            m_title = re.search(r'<h1[^>]*>(.*?)</h1>', scoped, re.S | re.I)
            m_price = _PRICE_RE.search(scoped)
            if not (m_title and m_price):
                return None
            m_curr = _CURRENCY_RE.search(scoped)
            curr_code = (m_curr.group(1) or m_curr.group(2)) if m_curr else ""
            raw_price = m_price.group(1) or m_price.group(2)
            if is_non_ars_currency(curr_code, raw_price):
                return None
            title = _clean_html_text(m_title.group(1))
            price = parse_ar_price(raw_price, is_json_numeric=True)
            if is_placeholder_price(price):
                return None
            if _OUTOFSTOCK_RE.search(scoped):
                in_stock = False
            elif _INSTOCK_RE.search(scoped):
                in_stock = True
            else:
                in_stock = not bool(re.search(r"\b(?:sin\s+stock|agotado|no\s+disponible)\b", scoped.lower()))
            ext_id = raw_url.split("/product/")[-1].split("?")[0].split("#")[0].strip("/")
            m_store = _STORE_RE.search(scoped)
            seller = _clean_html_text(m_store.group(1)) if m_store else "HardGamers"
            return ProductSnapshot(
                store_id=self.store_id,
                store_name=self.store_name,
                external_id=ext_id,
                title=title,
                price=round(price, 2),
                list_price=None,
                currency="ARS",
                in_stock=in_stock,
                url=raw_url,
                category="Hardware PC",
                seller_name=seller,
                is_official_seller=False,
            )
        except Exception as exc:
            logger.debug("HardGamers fetch_single_url error: %s", exc)
            return None

    async def check_delivery(
        self,
        client: httpx.AsyncClient,
        *,
        sku_id: str,
        seller_id: str,
        external_id: str,
        postal_code: str,
        url: str = "",
    ) -> dict[str, Any]:
        target_url = sanitize_http_url(url) or (f"{self.BASE}/product/{external_id}" if external_id else "")
        if not target_url or not is_valid_store_host(target_url, "hardgamers.com.ar"):
            return {"supported": False, "deliverable": True, "postal_code": postal_code, "message": ""}
        snap = await self.fetch_single_url(client, target_url, {})
        if snap is None:
            return {"supported": False, "deliverable": True, "postal_code": postal_code, "message": ""}
        if not snap.in_stock:
            return {
                "supported": True,
                "deliverable": False,
                "postal_code": postal_code,
                "availability": "out_of_stock",
                "message": "Sin stock en verificación en vivo",
            }
        return {
            "supported": True,
            "deliverable": True,
            "postal_code": postal_code,
            "availability": "available",
            "live_checkout_price": snap.price,
            "message": f"Stock confirmado en {snap.seller_name}",
        }
