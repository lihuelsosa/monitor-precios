from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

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

logger = logging.getLogger("monitor-precios.hcm")

_CARD_SPLIT_RE = re.compile(r'<div[^>]*class="[^"]*hcm-shop-card-root[^"]*"', re.I)
_TRACK_RE = re.compile(r'data-hcm-track="([^"]+)"', re.I)
_HREF_RE = re.compile(r'href=["\'](product-[^"\']+\.h)["\']', re.I)
_DEL_PRICE_RE = re.compile(r'<del[^>]*>(.*?)</del>', re.S | re.I)
_IMG_RE = re.compile(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', re.I)
_CSI_RE = re.compile(
    r'(\d+)\s*cuotas?\s*sin\s*inter[eé]s\s*(?:de\s*)?(?:<[^>]+>\s*)?(\$?\s*[0-9.,]+)',
    re.I,
)
_RUBRO_RE = re.compile(r"-(\d+)$")
_JSONLD_RE = re.compile(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)
_OPRODUCTO_HEAD_RE = re.compile(r"var\s+oProducto\s*=\s*", re.S)
_BOUNDARY_END_RE = re.compile(r'<footer\b|</main\b', re.I)


def _clean_ean(raw: Any) -> str:
    raw_s = str(raw or "").strip()
    if not raw_s or re.search(r"[A-Za-z#]", raw_s):
        return ""
    digits = re.sub(r"\D+", "", raw_s)
    if not (8 <= len(digits) <= 14):
        return ""
    if len(set(digits)) <= 1 or digits in ("12345678", "1234567890123"):
        return ""
    return digits


def _clean_text(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(txt)).strip()


def _extract_oproducto_json(page_html: str) -> dict[str, Any]:
    m = _OPRODUCTO_HEAD_RE.search(page_html)
    if not m:
        return {}
    brace = page_html.find("{", m.end())
    if brace == -1:
        return {}
    try:
        obj, _ = json.JSONDecoder().raw_decode(page_html[brace:])
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


class HcmMusicAdapter(StoreAdapter):
    """Polite reader for Argentine HCM music stores (Underground, Get Back, La Fusa)."""

    def _extract_oproducto_map(self, page_html: str) -> dict[str, dict[str, Any]]:
        data = _extract_oproducto_json(page_html)
        products = data.get("products")
        if not isinstance(products, list):
            return {}
        by_id: dict[str, dict[str, Any]] = {}
        for item in products:
            if not isinstance(item, dict):
                continue
            idc = str(item.get("idc") or "").strip()
            pid = str(item.get("id") or "").strip()
            if idc:
                by_id[idc] = item
            if pid and pid not in by_id:
                by_id[pid] = item
        return by_id

    def _parse_cards(self, page_html: str, category_label: str) -> list[ProductSnapshot]:
        base = self.cfg["base_url"].rstrip("/")
        matches = list(_CARD_SPLIT_RE.finditer(page_html))
        if not matches:
            return []

        oprod_map = self._extract_oproducto_map(page_html)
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

            m_tr = _TRACK_RE.search(blk)
            if not m_tr:
                continue
            try:
                tr = json.loads(html.unescape(m_tr.group(1)))
            except Exception:
                continue

            if is_non_ars_currency(str(tr.get("currency") or "")):
                continue

            item_id = str(tr.get("item_id") or "").strip()
            title = _clean_text(str(tr.get("item_name") or ""))
            brand = _clean_text(str(tr.get("item_brand") or ""))
            price = round(parse_ar_price(tr.get("price"), is_json_numeric=True), 2)
            if not item_id or not title or is_placeholder_price(price):
                continue

            m_href = _HREF_RE.search(blk)
            if not m_href:
                continue
            url = sanitize_http_url(urljoin(base + "/", m_href.group(1).strip()))
            if not url:
                continue

            list_price: float | None = None
            m_del = _DEL_PRICE_RE.search(blk)
            if m_del:
                lp = parse_ar_price(_clean_text(m_del.group(1)))
                list_price = normalize_list_price(price, lp if lp > 0 else None)

            m_img = _IMG_RE.search(blk)
            img_url = sanitize_http_url(html.unescape(m_img.group(1))) if m_img else ""

            max_csi = 0
            csi_val = 0.0
            m_csi = _CSI_RE.search(blk)
            if m_csi:
                n = int(m_csi.group(1))
                val = parse_ar_price(m_csi.group(2))
                if 2 <= n <= 24 and val > 0 and (n * val) <= price * 1.04:
                    max_csi = n
                    csi_val = round(val, 2)

            lower = blk.lower()
            meta = oprod_map.get(item_id)
            if meta is not None:
                if is_non_ars_currency(str(meta.get("moneda") or meta.get("currency") or "")):
                    continue
                in_stock = bool(meta.get("webDisponible", False)) and bool(meta.get("mostrarPrecio", True))
                ean = _clean_ean(meta.get("codigoBarras"))
            else:
                in_stock = not ("sin stock" in lower or "agotado" in lower or "consultar precio" in lower)
                ean = ""

            snaps.append(
                ProductSnapshot(
                    store_id=self.store_id,
                    store_name=self.store_name,
                    external_id=item_id,
                    title=title,
                    price=price,
                    list_price=list_price,
                    currency="ARS",
                    in_stock=in_stock,
                    stock_qty=0 if not in_stock else None,
                    url=url,
                    image_url=img_url,
                    category=category_label or "Instrumentos Musicales",
                    brand=brand,
                    seller_name=self.store_name,
                    is_official_seller=True,
                    max_csi=max_csi if in_stock else 0,
                    csi_value=csi_val if in_stock else 0.0,
                    ean=ean,
                )
            )
        return snaps

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        base = self.cfg["base_url"].rstrip("/")
        default_pages = int(self.cfg.get("pages_per_query", 3))
        seen: dict[str, ProductSnapshot] = {}

        all_queries = self.cfg.get("queries", [])
        if fast_only:
            fast_q = [q for q in all_queries if q.get("fast")]
            queries, self._fast_cursor = select_rotating_queries(fast_q or all_queries, 4, self._fast_cursor)
        else:
            queries = all_queries

        if not queries:
            return []

        headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"}
        q_sem = asyncio.Semaphore(2)
        queries_failed = 0
        last_error = ""

        async def fetch_one_query(query: dict[str, Any]) -> tuple[list[ProductSnapshot], str]:
            async with q_sem:
                path = "/" + str(query.get("path") or "").strip("/")
                search_q = query.get("q")
                label = str(query.get("label") or "Instrumentos Musicales")
                pages = 1 if fast_only else int(query.get("pages", default_pages))
                m_rubro = _RUBRO_RE.search(path)
                rubro_id = m_rubro.group(1) if m_rubro else ""
                is_subcat = path.lower().startswith("/scat-")

                local_snaps: list[ProductSnapshot] = []
                prev_ids: set[str] = set()
                err = ""

                for page_num in range(1, pages + 1):
                    if search_q:
                        params: dict[str, Any] = {"q": search_q}
                        if page_num > 1:
                            params["page"] = page_num
                        url = f"{base}/shop?{urlencode(params)}"
                    elif page_num == 1:
                        url = f"{base}{path}"
                    elif is_subcat and rubro_id:
                        url = f"{base}/shop?idSubCategoria={rubro_id}&page={page_num}"
                    elif rubro_id:
                        url = f"{base}/shop?idRubro={rubro_id}&page={page_num}"
                    else:
                        break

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
                    if cur_ids.issubset(prev_ids):
                        break
                    prev_ids.update(cur_ids)
                    local_snaps.extend(cards)

                    if f"page={page_num + 1}" not in resp.text:
                        break
                    await asyncio.sleep(0.25)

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

        m_id = re.search(r"-(\d{10,})\.h", raw_url)
        ext_id = m_id.group(1) if m_id else urlsplit(raw_url).path.strip("/").split("/")[-1]

        # Inspect authoritative oProducto inventory map FIRST (closes ghost-stock bypass!)
        oprod_map = self._extract_oproducto_map(txt)
        meta = oprod_map.get(ext_id)
        if meta is None and len(oprod_map) == 1:
            meta = next(iter(oprod_map.values()))
        stock_override: bool | None = None
        ean = ""
        if meta is not None:
            if is_non_ars_currency(str(meta.get("moneda") or meta.get("currency") or "")):
                return None
            stock_override = bool(meta.get("webDisponible", False)) and bool(meta.get("mostrarPrecio", True))
            ean = _clean_ean(meta.get("codigoBarras"))

        html_oos = bool(re.search(r"\b(?:sin\s+stock|agotado|consultar\s+precio)\b", txt.lower()))

        for block in _JSONLD_RE.findall(txt):
            try:
                data = json.loads(block)
            except Exception:
                continue
            items = data if isinstance(data, list) else [data]
            for obj in items:
                if not isinstance(obj, dict) or obj.get("@type") != "Product":
                    continue
                title = _clean_text(str(obj.get("name") or ""))
                offers = obj.get("offers")
                if isinstance(offers, list) and offers:
                    offers = offers[0]
                price = 0.0
                in_stock = True
                if isinstance(offers, dict):
                    if is_non_ars_currency(str(offers.get("priceCurrency") or "")):
                        return None
                    price = round(parse_ar_price(offers.get("price"), is_json_numeric=True), 2)
                    if "outofstock" in str(offers.get("availability") or "").lower():
                        in_stock = False
                if stock_override is not None:
                    in_stock = stock_override
                elif html_oos:
                    in_stock = False
                if not title or is_placeholder_price(price):
                    continue
                brand = ""
                if isinstance(obj.get("brand"), dict):
                    brand = _clean_text(str(obj["brand"].get("name") or ""))
                elif isinstance(obj.get("brand"), str):
                    brand = _clean_text(obj["brand"])
                img = obj.get("image")
                img_url = sanitize_http_url(str(img[0] if isinstance(img, list) and img else (img or "")))
                return ProductSnapshot(
                    store_id=self.store_id,
                    store_name=self.store_name,
                    external_id=ext_id,
                    title=title,
                    price=price,
                    list_price=None,
                    currency="ARS",
                    in_stock=in_stock,
                    stock_qty=0 if not in_stock else None,
                    url=raw_url,
                    image_url=img_url,
                    category="Instrumentos Musicales",
                    brand=brand,
                    seller_name=self.store_name,
                    is_official_seller=True,
                    ean=ean,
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
                "message": "Sin stock real en la página del producto",
            }
        return {
            "supported": True,
            "deliverable": True,
            "postal_code": postal_code,
            "availability": "available",
            "live_checkout_price": snap.price,
            "message": "Stock verificado en tienda",
        }
