from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

from ..country import COUNTRY, LOCAL_CURRENCY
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

logger = logging.getLogger("monitor-precios.tiendanube")

_CARD_START_RE = re.compile(r'<div[^>]*data-product-id=["\'](\d+)["\']', re.I)
_DATA_VARIANTS_RE = re.compile(r'data-variants="([^"]+)"', re.I)
_ITEM_NAME_RE = re.compile(r'class="[^"]*js-item-name[^"]*"[^>]*>(.*?)</', re.S | re.I)
_PROD_LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']*/productos/[^"\']+)["\'][^>]*>', re.I)
_LINK_TITLE_RE = re.compile(r'<a[^>]*href=["\']([^"\']*/productos/[^"\']+)["\'][^>]*title=["\']([^"\']+)["\']', re.I)
_PRICE_DISPLAY_RE = re.compile(r'class="[^"]*js-price-display[^"]*"[^>]*>(.*?)</', re.S | re.I)
_CMP_PRICE_RE = re.compile(r'class="[^"]*js-compare-price-display[^"]*"[^>]*>(.*?)</', re.S | re.I)
_STOCK_MARKER_RE = re.compile(r'data-store=["\']stock-product-\d+-(\d+)["\']', re.I)
_IMG_SRC_RE = re.compile(
    r'<img[^>]+(?:data-src|src)=["\']((?:https?:)?//[^"\']+\.(?:webp|jpg|jpeg|png)[^"\']*)["\']',
    re.I,
)
_CSI_STRUCT_RE = re.compile(
    r'js-installment-amount[^>]*>\s*(\d+)\s*</[^>]+>.*?js-installment-price[^>]*>\s*([^<]+)</',
    re.S | re.I,
)
_CSI_TEXT_RE = re.compile(
    r'(\d+)\s*(?:x|cuotas?\s*sin\s*inter[eé]s|cuotas?\s*s/i)\s*(?:de\s*)?(\$?\s*[0-9.,]+)\s*(?:sin\s*inter[eé]s)?',
    re.I,
)
_JSONLD_RE = re.compile(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)
_LS_VARIANTS_HEAD_RE = re.compile(r'LS\.variants\s*=\s*', re.S)
_OOS_TAG_RE = re.compile(r'<[a-z0-9]+[^>]*class="[^"]*(?:label-out-of-stock|js-item-out-of-stock)[^"]*"[^>]*>', re.I)
_BOUNDARY_END_RE = re.compile(r'<footer\b|</main\b', re.I)


def _strip_tags(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(txt)).strip()


def _safe_float(val: Any) -> float:
    try:
        return float(val or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _safe_int(val: Any, default: int | None = None) -> int | None:
    if val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _normalize_url(raw_url: str, base_url: str) -> str:
    u = html.unescape((raw_url or "").strip())
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    else:
        u = urljoin(base_url.rstrip("/") + "/", u)
    parsed = urlsplit(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    clean_path = parsed.path or "/"
    return sanitize_http_url(f"{parsed.scheme}://{parsed.netloc}{clean_path}")


def _normalize_img(raw_url: str) -> str:
    u = html.unescape((raw_url or "").strip()).replace("\\/", "/")
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    return sanitize_http_url(u)


def _extract_json_array_after(text: str, start_idx: int) -> list[Any]:
    bracket = text.find("[", start_idx)
    if bracket == -1:
        return []
    try:
        val, _ = json.JSONDecoder().raw_decode(text[bracket:])
        return val if isinstance(val, list) else []
    except Exception:
        return []


def _has_visible_oos_badge(card_html: str) -> bool:
    for m in _OOS_TAG_RE.finditer(card_html):
        tag = m.group(0).lower()
        if "d-none" in tag or " hidden" in tag or "display:none" in tag.replace(" ", ""):
            continue
        return True
    return False


class TiendanubeAdapter(StoreAdapter):
    """Polite reader for Tiendanube / Nuvemshop public catalog fragments (?results_only=true)."""

    _LOOP_SEMS: dict[int, asyncio.Semaphore] = {}

    @classmethod
    def _get_global_sem(cls) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        lid = id(loop)
        sem = cls._LOOP_SEMS.get(lid)
        if sem is None:
            sem = asyncio.Semaphore(3)
            if len(cls._LOOP_SEMS) > 8:
                cls._LOOP_SEMS.clear()
            cls._LOOP_SEMS[lid] = sem
        return sem

    async def _polite_get(
        self, client: httpx.AsyncClient, url: str, headers: dict[str, str], timeout: float = 18.0
    ) -> httpx.Response | None:
        sem = self._get_global_sem()
        async with sem:
            try:
                resp = await polite_request(client, "GET", url, headers=headers, retries=2, base_delay=0.9, timeout=timeout)
                await asyncio.sleep(0.28)
                return resp
            except httpx.HTTPError as exc:
                logger.debug("Tiendanube %s HTTP error: %s", self.store_id, exc)
                return None

    def _extract_csi(self, card_html: str, price: float) -> tuple[int, float]:
        if price <= 0:
            return 0, 0.0
        lower = card_html.lower()
        if "sin inter" not in lower and "installment-no-interest" not in lower:
            return 0, 0.0

        m = _CSI_STRUCT_RE.search(card_html)
        if m:
            n = int(m.group(1))
            val = parse_ar_price(m.group(2))
            if 2 <= n <= 24 and val > 0 and (n * val) <= price * 1.04:
                return n, round(val, 2)

        plain = _strip_tags(card_html)
        for m2 in _CSI_TEXT_RE.finditer(plain):
            span_ctx = plain[max(0, m2.start() - 15) : min(len(plain), m2.end() + 25)].lower()
            if "sin inter" not in span_ctx:
                continue
            n = int(m2.group(1))
            val = parse_ar_price(m2.group(2))
            if 2 <= n <= 24 and val > 0 and (n * val) <= price * 1.04:
                return n, round(val, 2)
        return 0, 0.0

    def _choose_variant(self, variants: list[Any]) -> tuple[dict[str, Any] | None, bool]:
        valid_dicts = [v for v in variants if isinstance(v, dict)]
        if not valid_dicts:
            return None, False

        def is_buyable(v: dict[str, Any]) -> bool:
            if not v.get("available") or v.get("contact"):
                return False
            st = _safe_int(v.get("stock"), None)
            if st is not None and st <= 0:
                return False
            return _safe_float(v.get("price_number")) > 0

        avail_vars = [v for v in valid_dicts if is_buyable(v)]
        if avail_vars:
            return min(avail_vars, key=lambda v: _safe_float(v.get("price_number"))), True
        priced = [v for v in valid_dicts if _safe_float(v.get("price_number")) > 0]
        return (min(priced, key=lambda v: _safe_float(v.get("price_number"))) if priced else None), False

    def _parse_card(self, prod_id: str, card_html: str, category_label: str) -> ProductSnapshot | None:
        base = self.cfg["base_url"].rstrip("/")

        m_name = _ITEM_NAME_RE.search(card_html)
        m_lt = _LINK_TITLE_RE.search(card_html)
        m_link = _PROD_LINK_RE.search(card_html)

        title = _strip_tags(m_name.group(1)) if m_name else ""
        if not title and m_lt:
            title = _strip_tags(m_lt.group(2))
        url_raw = m_lt.group(1) if m_lt else (m_link.group(1) if m_link else "")
        url = _normalize_url(url_raw, base)
        if not prod_id or not title or not url:
            return None

        price = 0.0
        list_price: float | None = None
        in_stock = True
        stock_qty: int | None = None
        image_url = ""
        sku = ""

        m_dv = _DATA_VARIANTS_RE.search(card_html)
        if m_dv:
            try:
                variants = json.loads(html.unescape(m_dv.group(1)))
            except Exception:
                variants = []
            if isinstance(variants, list) and variants:
                chosen, in_stock = self._choose_variant(variants)
                if chosen:
                    price_short = str(chosen.get("price_short") or "")
                    if is_non_ars_currency(str(chosen.get("currency") or ""), price_short):
                        return None
                    price = round(_safe_float(chosen.get("price_number")), 2)
                    cmp_num = _safe_float(chosen.get("compare_at_price_number"))
                    list_price = normalize_list_price(price, cmp_num if cmp_num > 0 else None)
                    stock_qty = _safe_int(chosen.get("stock"), None)
                    image_url = _normalize_img(str(chosen.get("image_url") or ""))
                    sku = str(chosen.get("sku") or "")

        if price <= 0:
            m_p = _PRICE_DISPLAY_RE.search(card_html)
            if m_p:
                price_txt = _strip_tags(m_p.group(1))
                if is_non_ars_currency("", price_txt):
                    return None
                price = round(parse_ar_price(price_txt), 2)
            m_c = _CMP_PRICE_RE.search(card_html)
            if m_c and price > 0:
                cmp_v = parse_ar_price(_strip_tags(m_c.group(1)))
                list_price = normalize_list_price(price, cmp_v if cmp_v > 0 else None)
            m_st = _STOCK_MARKER_RE.search(card_html)
            if m_st:
                stock_qty = int(m_st.group(1))
                in_stock = stock_qty > 0
            else:
                in_stock = not _has_visible_oos_badge(card_html)

        if is_placeholder_price(price):
            return None

        if not image_url:
            m_img = _IMG_SRC_RE.search(card_html)
            if m_img:
                image_url = _normalize_img(m_img.group(1))

        max_csi, csi_val = self._extract_csi(card_html, price) if in_stock else (0, 0.0)

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=prod_id,
            title=title,
            price=price,
            list_price=list_price,
            currency=LOCAL_CURRENCY,
            in_stock=in_stock,
            stock_qty=stock_qty,
            url=url,
            image_url=image_url,
            category=category_label or "Instrumentos Musicales",
            brand="",
            seller_name=self.store_name,
            is_official_seller=True,
            max_csi=max_csi,
            csi_value=csi_val,
            raw_meta={"sku": sku},
        )

    def _parse_listing_html(self, fragment: str, category_label: str) -> list[ProductSnapshot]:
        matches = list(_CARD_START_RE.finditer(fragment))
        if not matches:
            return []
        snaps: list[ProductSnapshot] = []
        seen_pid_in_page: set[str] = set()
        for idx, m in enumerate(matches):
            prod_id = m.group(1)
            # Ignore nested quick-shop/wishlist child elements carrying the same product id
            if prod_id in seen_pid_in_page:
                continue
            start = m.start()
            if idx + 1 < len(matches):
                end = matches[idx + 1].start()
            else:
                tail = fragment[start : start + 25_000]
                m_bound = _BOUNDARY_END_RE.search(tail)
                end = start + (m_bound.start() if m_bound else len(tail))
            snap = self._parse_card(prod_id, fragment[start:end], category_label)
            if snap:
                seen_pid_in_page.add(prod_id)
                snaps.append(snap)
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
                path = "/" + str(query.get("path") or "").strip("/") + "/"
                if path == "//":
                    path = "/productos/"
                label = str(query.get("label") or "Instrumentos Musicales")
                pages = 1 if fast_only else int(query.get("pages", default_pages))
                sort_by = "price-ascending" if fast_only else query.get("sort_by", "")
                local_snaps: list[ProductSnapshot] = []
                prev_ids: set[str] = set()
                err = ""

                for page_num in range(1, pages + 1):
                    params: dict[str, Any] = {"results_only": "true", "page": page_num}
                    if sort_by:
                        params["sort_by"] = sort_by
                    if query.get("q"):
                        params["q"] = query["q"]
                        url = f"{base}/search/?{urlencode(params)}"
                    else:
                        url = f"{base}{path}?{urlencode(params)}"

                    resp = await self._polite_get(client, url, headers=headers, timeout=18.0)
                    if resp is None:
                        err = "HTTP transport error"
                        break
                    if resp.status_code != 200:
                        err = f"HTTP {resp.status_code}"
                        break
                    if not resp.text.strip():
                        break

                    cards = self._parse_listing_html(resp.text, label)
                    if not cards:
                        break

                    cur_ids = {c.external_id for c in cards}
                    if cur_ids.issubset(prev_ids):
                        break
                    prev_ids.update(cur_ids)
                    local_snaps.extend(cards)

                    if 'class="last-page"' in resp.text:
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
        resp = await self._polite_get(client, raw_url, headers=headers, timeout=15.0)
        if resp is None or resp.status_code != 200:
            return None
        txt = resp.text

        title = ""
        price = 0.0
        list_price: float | None = None
        in_stock = True
        stock_qty: int | None = None
        image_url = ""
        brand = ""
        ext_id = ""

        m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", txt, re.S | re.I)
        if m_h1:
            title = _strip_tags(m_h1.group(1))
        if not title:
            m_og = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', txt, re.I)
            if m_og:
                title = html.unescape(m_og.group(1)).strip()

        has_ls_variants = False
        m_ls_head = _LS_VARIANTS_HEAD_RE.search(txt)
        if m_ls_head:
            variants = _extract_json_array_after(txt, m_ls_head.end())
            if variants:
                has_ls_variants = True
                chosen, in_stock = self._choose_variant(variants)
                if chosen:
                    if is_non_ars_currency(str(chosen.get("currency") or ""), str(chosen.get("price_short") or "")):
                        return None
                    ext_id = str(chosen.get("product_id") or "")
                    price = round(_safe_float(chosen.get("price_number")), 2)
                    cmp_v = _safe_float(chosen.get("compare_at_price_number"))
                    list_price = normalize_list_price(price, cmp_v if cmp_v > 0 else None)
                    stock_qty = _safe_int(chosen.get("stock"), None)
                    image_url = _normalize_img(str(chosen.get("image_url") or ""))

        req_slug = urlsplit(raw_url).path.strip("/").split("/")[-1].lower()
        for block in _JSONLD_RE.findall(txt):
            try:
                data = json.loads(block)
            except Exception:
                continue
            items = data if isinstance(data, list) else [data]
            for obj in items:
                if not isinstance(obj, dict) or obj.get("@type") != "Product":
                    continue
                offers = obj.get("offers")
                if isinstance(offers, list) and offers:
                    offers = offers[0]
                obj_url = str(obj.get("url") or (offers.get("url") if isinstance(offers, dict) else "") or "").lower()
                if req_slug and obj_url and req_slug not in obj_url:
                    continue
                if not title:
                    title = str(obj.get("name") or "").strip()
                if isinstance(obj.get("brand"), dict):
                    brand = str(obj["brand"].get("name") or "").strip()
                elif isinstance(obj.get("brand"), str):
                    brand = obj["brand"].strip()
                if not image_url:
                    img = obj.get("image")
                    image_url = _normalize_img(img[0] if isinstance(img, list) and img else str(img or ""))
                if not has_ls_variants and isinstance(offers, dict):
                    if is_non_ars_currency(str(offers.get("priceCurrency") or "")):
                        return None
                    if price <= 0:
                        price = round(parse_ar_price(offers.get("price"), is_json_numeric=True), 2)
                    avail_str = str(offers.get("availability") or "").lower()
                    if "outofstock" in avail_str:
                        in_stock = False
                break

        if not ext_id:
            # Prefer hidden form input product_id before generic data-product-id (avoids related carousel!)
            m_inp = re.search(r'name=["\']add_to_cart["\'][^>]*value=["\'](\d+)["\']', txt, re.I)
            ext_id = m_inp.group(1) if m_inp else req_slug

        if not title or is_placeholder_price(price) or not ext_id:
            return None

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=ext_id,
            title=title,
            price=price,
            list_price=list_price,
            currency=LOCAL_CURRENCY,
            in_stock=in_stock,
            stock_qty=stock_qty,
            url=_normalize_url(raw_url, self.cfg["base_url"]),
            image_url=image_url,
            category="Instrumentos Musicales",
            brand=brand,
            seller_name=self.store_name,
            is_official_seller=True,
        )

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
