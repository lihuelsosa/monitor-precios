from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from ..models import ProductSnapshot
from .base import (
    DEFAULT_HEADERS,
    StoreAdapter,
    dedupe_snapshots,
    is_non_ars_currency,
    is_placeholder_price,
    is_valid_store_host,
    normalize_list_price,
    parse_ar_price,
    polite_request,
    sanitize_http_url,
    select_rotating_queries,
)

logger = logging.getLogger("monitor-precios.megatone")

_CARD_SPLIT_RE = re.compile(
    r'<a\s+href="(/producto/[^"]+)"\s+onclick="gtmClickProductoListado\(',
    re.I,
)
_GTM_CALL_RE = re.compile(
    r"gtmClickProductoListado\(\s*'([^']+)'\s*,\s*\d+\s*,\s*([0-9.,]+)\s*,\s*'((?:\\'|[^'])*)'\s*,\s*'((?:\\'|[^'])*)'",
    re.I,
)
_TITLE_RE = re.compile(r'<h3[^>]*class="[^"]*TituloListado[^"]*"[^>]*>(.*?)</h3>', re.S | re.I)
_SELLER_RE = re.compile(r'class="[^"]*nombreSeller[^"]*"[^>]*>(.*?)</', re.S | re.I)
_LIST_PRICE_RE = re.compile(r'class="[^"]*PrecioTachado[^"]*"[^>]*>(.*?)</', re.S | re.I)
_PRICE_RE = re.compile(r'class="[^"]*(?<!Cuota)(?<!Lista)(?<!Tachado)\bPrecio(?!Cuota|Tachado|Lista)\b[^"]*"[^>]*>(.*?)</', re.S | re.I)
_IMG_RE = re.compile(r'<img[^>]+class="[^"]*imagenListado[^"]*"[^>]+src="([^"]+)"', re.I)
_CSI_RE = re.compile(
    r'InfoCuotaListado[^>]*>.*?<span[^>]*>\s*(\d+)\s*</span>.*?<span[^>]*>\s*\$?\s*([0-9.,]+)\s*</span>.*?Sin\s+Inter[eé]s',
    re.S | re.I,
)
_JSONLD_RE = re.compile(r'<script[^>]*type=["\']?application/ld\+json["\']?[^>]*>(.*?)</script>', re.S | re.I)
_BOUNDARY_END_RE = re.compile(r'<footer\b|</main\b', re.I)


def _strip_tags(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(txt)).strip()


def _title_from_slug(url_path: str, fallback: str) -> str:
    if fallback and "..." not in fallback:
        return fallback
    slug = url_path.strip("/").split("/")[-1]
    slug = re.sub(r"_[A-Z0-9]+$", "", slug)
    words = [w for w in slug.split("-") if w]
    if len(words) < 3:
        return fallback
    return " ".join(w.upper() if (len(w) <= 3 and any(c.isdigit() for c in w)) else w.capitalize() for w in words)


class MegatoneAdapter(StoreAdapter):
    """Polite reader for Megatone AR public /listado/ pages and Schema.org Product detail pages."""

    def _parse_cards(self, page_html: str, category_label: str) -> list[ProductSnapshot]:
        base = self.cfg["base_url"].rstrip("/")
        matches = list(_CARD_SPLIT_RE.finditer(page_html))
        if not matches:
            return []

        snaps: list[ProductSnapshot] = []
        for idx, m in enumerate(matches):
            start = m.start()
            if idx + 1 < len(matches):
                end = matches[idx + 1].start()
            else:
                tail = page_html[start : start + 20_000]
                m_bound = _BOUNDARY_END_RE.search(tail)
                end = start + (m_bound.start() if m_bound else len(tail))
            blk = page_html[start:end]

            raw_href = m.group(1).split("?")[0]
            url = sanitize_http_url(urljoin(base + "/", raw_href))
            if not url:
                continue

            m_gtm = _GTM_CALL_RE.search(blk)
            if not m_gtm:
                continue
            sku = m_gtm.group(1).strip()
            price = round(parse_ar_price(m_gtm.group(2), is_json_numeric=True), 2)
            gtm_name = html.unescape(m_gtm.group(3).replace("\\'", "'")).strip()
            brand = html.unescape(m_gtm.group(4).replace("\\'", "'")).strip()

            m_title = _TITLE_RE.search(blk)
            card_title = _strip_tags(m_title.group(1)) if m_title else gtm_name
            title = _title_from_slug(raw_href, card_title or gtm_name)

            if price <= 0:
                m_p = _PRICE_RE.search(blk)
                if m_p:
                    p_txt = _strip_tags(m_p.group(1))
                    if is_non_ars_currency("", p_txt):
                        continue
                    price = round(parse_ar_price(p_txt), 2)
            if not sku or not title or is_placeholder_price(price):
                continue

            list_price: float | None = None
            m_lp = _LIST_PRICE_RE.search(blk)
            if m_lp:
                lp = parse_ar_price(_strip_tags(m_lp.group(1)))
                list_price = normalize_list_price(price, lp if lp > 0 else None)

            m_sel = _SELLER_RE.search(blk)
            seller_raw = _strip_tags(m_sel.group(1)) if m_sel else "Megatone"
            seller_name = re.sub(r"^vendido\s+por\s+", "", seller_raw, flags=re.I).strip() or "Megatone"
            is_official = "megatone" in seller_name.lower()

            m_img = _IMG_RE.search(blk)
            img_url = sanitize_http_url(html.unescape(m_img.group(1))) if m_img else ""

            blk_low = blk.lower()
            in_stock = not bool(re.search(r"\b(?:sin\s+stock|agotado|no\s+disponible)\b", blk_low))

            max_csi = 0
            csi_val = 0.0
            if in_stock:
                m_csi = _CSI_RE.search(blk)
                if m_csi:
                    n = int(m_csi.group(1))
                    val = parse_ar_price(m_csi.group(2))
                    if 2 <= n <= 24 and val > 0 and (n * val) <= price * 1.04:
                        max_csi = n
                        csi_val = round(val, 2)

            snaps.append(
                ProductSnapshot(
                    store_id=self.store_id,
                    store_name=self.store_name,
                    external_id=sku,
                    title=title,
                    price=price,
                    list_price=list_price,
                    currency="ARS",
                    in_stock=in_stock,
                    stock_qty=0 if not in_stock else None,
                    url=url,
                    image_url=img_url,
                    category=category_label or "Electro y Tecnología",
                    brand=brand,
                    seller_name=seller_name,
                    is_official_seller=is_official,
                    max_csi=max_csi,
                    csi_value=csi_val,
                    raw_meta={"sku": sku},
                )
            )
        return snaps

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        base = self.cfg["base_url"].rstrip("/")
        default_pages = int(self.cfg.get("pages_per_query", 2))
        seen: dict[str, ProductSnapshot] = {}

        all_queries = self.cfg.get("queries", [])
        if fast_only:
            fast_q = [q for q in all_queries if q.get("fast")]
            queries, self._fast_cursor = select_rotating_queries(fast_q or all_queries, 5, self._fast_cursor)
        else:
            queries = all_queries

        if not queries:
            return []

        headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"}
        q_sem = asyncio.Semaphore(3)
        queries_failed = 0
        last_error = ""

        async def fetch_one_query(query: dict[str, Any]) -> tuple[list[ProductSnapshot], str]:
            async with q_sem:
                path = "/" + str(query.get("path") or "").strip("/") + "/"
                label = str(query.get("label") or "Electro y Tecnología")
                pages = 1 if fast_only else int(query.get("pages", default_pages))
                local_snaps: list[ProductSnapshot] = []
                prev_ids: set[str] = set()
                err = ""

                for page_num in range(1, pages + 1):
                    url = f"{base}{path}" if page_num == 1 else f"{base}{path}?Page={page_num}"
                    try:
                        resp = await polite_request(client, "GET", url, headers=headers, timeout=18.0)
                    except httpx.HTTPError as exc:
                        err = f"{type(exc).__name__}: {exc}"
                        break
                    if resp.status_code != 200:
                        err = f"HTTP {resp.status_code}"
                        break
                    cards = self._parse_cards(resp.text, label)
                    if not cards:
                        break
                    cur_ids = {c.external_id for c in cards}
                    if prev_ids and cur_ids.issubset(prev_ids):
                        break
                    prev_ids.update(cur_ids)
                    local_snaps.extend(cards)
                    await asyncio.sleep(0.22)

                return local_snaps, err

        batches = await asyncio.gather(*(fetch_one_query(q) for q in queries), return_exceptions=True)
        for batch in batches:
            if isinstance(batch, Exception):
                queries_failed += 1
                last_error = str(batch)
                continue
            snaps, err = batch
            if err and not snaps:
                queries_failed += 1
                last_error = err
            for snap in snaps:
                seen[snap.external_id] = dedupe_snapshots(seen.get(snap.external_id), snap)

        if queries_failed == len(queries) or (not seen and len(queries) > 0 and queries_failed / len(queries) >= 0.8):
            raise RuntimeError(f"{self.store_id}: {queries_failed}/{len(queries)} queries failed ({last_error})")

        return list(seen.values())

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
        base_host = urlsplit(self.cfg["base_url"]).hostname or ""
        raw_url = (url or "").strip()
        if not is_valid_store_host(raw_url, base_host):
            return None

        headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"}
        try:
            resp = await polite_request(client, "GET", raw_url, headers=headers, retries=1, timeout=15.0)
            if resp.status_code != 200:
                return None
            txt = resp.text
        except Exception:
            return None

        m_sku = re.search(r"_([A-Z0-9]+)/?(?:\?|$)", raw_url, re.I)
        ext_id = m_sku.group(1).upper() if m_sku else urlsplit(raw_url).path.strip("/").split("/")[-1]

        for block in _JSONLD_RE.findall(txt):
            try:
                data = json.loads(block)
            except Exception:
                continue
            items = data if isinstance(data, list) else [data]
            for obj in items:
                if not isinstance(obj, dict) or obj.get("@type") != "Product":
                    continue
                title = html.unescape(str(obj.get("name") or "")).strip()
                offers = obj.get("offers")
                if isinstance(offers, list) and offers:
                    offers = offers[0]
                price = 0.0
                in_stock = True
                seller_name = "Megatone"
                if isinstance(offers, dict):
                    if is_non_ars_currency(str(offers.get("priceCurrency") or "")):
                        return None
                    price = round(parse_ar_price(offers.get("price"), is_json_numeric=True), 2)
                    avail = str(offers.get("availability") or "").lower()
                    if "outofstock" in avail or "discontinued" in avail:
                        in_stock = False
                    if isinstance(offers.get("seller"), dict) and offers["seller"].get("name"):
                        seller_name = str(offers["seller"]["name"]).strip()
                if not title or is_placeholder_price(price):
                    continue
                brand = ""
                if isinstance(obj.get("brand"), dict):
                    brand = str(obj["brand"].get("name") or "").strip()
                img = obj.get("image")
                img_url = sanitize_http_url(str(img[0] if isinstance(img, list) and img else (img or "")))
                return ProductSnapshot(
                    store_id=self.store_id,
                    store_name=self.store_name,
                    external_id=str(obj.get("sku") or ext_id),
                    title=title,
                    price=price,
                    list_price=None,
                    currency="ARS",
                    in_stock=in_stock,
                    url=raw_url.split("?")[0].split("#")[0],
                    image_url=img_url,
                    category="Electro y Tecnología",
                    brand=brand,
                    seller_name=seller_name,
                    is_official_seller="megatone" in seller_name.lower(),
                )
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
        if not url:
            return {"supported": False, "deliverable": True, "postal_code": postal_code, "message": ""}
        snap = await self.fetch_single_url(client, url, {})
        if snap is None:
            return {"supported": False, "deliverable": True, "postal_code": postal_code, "message": ""}
        if not snap.in_stock or snap.price <= 0:
            return {
                "supported": True,
                "deliverable": False,
                "postal_code": postal_code,
                "availability": "out_of_stock",
                "live_checkout_price": snap.price,
                "message": "Sin stock real en Megatone",
            }
        return {
            "supported": True,
            "deliverable": True,
            "postal_code": postal_code,
            "availability": "available",
            "live_checkout_price": snap.price,
            "message": "Stock verificado en Megatone",
        }
