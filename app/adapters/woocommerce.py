from __future__ import annotations

import asyncio
import html
import logging
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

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
    polite_request,
    sanitize_http_url,
    select_rotating_queries,
)

logger = logging.getLogger("monitor-precios.woocommerce")

_STOCK_NUM_RE = re.compile(r"\b(\d+)\s*(?:en\s*stock|disponibles?|unidades?|hay)\b", re.I)


def _clean_text(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(raw or "")).strip()


def _norm_ascii(raw: str) -> str:
    nfkd = unicodedata.normalize("NFKD", raw or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


class WooStoreAdapter(StoreAdapter):
    """Official public WooCommerce Store REST API client (/wp-json/wc/store/v1/products)."""

    def _parse_item(self, item: dict[str, Any], fallback_category: str = "") -> ProductSnapshot | None:
        if not isinstance(item, dict):
            return None
        pid = item.get("id")
        title = _clean_text(str(item.get("name") or ""))
        if not pid or not title:
            return None

        prices = item.get("prices") or {}
        curr_code = str(prices.get("currency_code") or "").strip().upper()
        curr_sym = str(prices.get("currency_symbol") or "").strip()
        if is_non_ars_currency(curr_code, curr_sym):
            return None
        if not curr_code and curr_sym and curr_sym != "$":
            return None

        raw_minor = prices.get("currency_minor_unit")
        try:
            minor_unit = int(raw_minor) if raw_minor is not None else 2
        except (TypeError, ValueError):
            minor_unit = 2
        divisor = Decimal(10) ** minor_unit

        def to_amount(val: Any) -> float:
            if val is None or val == "":
                return 0.0
            try:
                dec = Decimal(str(val))
                return float(round(dec / divisor, 2))
            except (InvalidOperation, ValueError, TypeError):
                return 0.0

        price = to_amount(prices.get("price"))
        sale_price = to_amount(prices.get("sale_price"))
        regular_price = to_amount(prices.get("regular_price"))
        if price <= 0 and isinstance(prices.get("price_range"), dict):
            price = to_amount(prices["price_range"].get("min_amount"))
        if price <= 0 and sale_price > 0:
            price = sale_price
        if is_placeholder_price(price):
            return None

        list_price = normalize_list_price(price, regular_price if regular_price > 0 else None)

        avail = item.get("stock_availability") or {}
        avail_class = str(avail.get("class") or "").lower()
        avail_text = _clean_text(str(avail.get("text") or ""))
        avail_low = avail_text.lower()
        in_stock = (
            bool(item.get("is_in_stock", False))
            and bool(item.get("is_purchasable", True))
            and "out-of-stock" not in avail_class
            and "backorder" not in avail_class
            and "reserva" not in avail_low
            and "agotado" not in avail_low
            and "sin stock" not in avail_low
        )

        stock_qty: int | None = None
        if not in_stock:
            stock_qty = 0
        else:
            m_qty = _STOCK_NUM_RE.search(avail_text)
            if m_qty:
                stock_qty = int(m_qty.group(1))
                if stock_qty == 0:
                    in_stock = False

        images = item.get("images") or []
        image_url = sanitize_http_url(str(images[0].get("src") or "")) if images and isinstance(images[0], dict) else ""

        cats = item.get("categories") or []
        cat_name = _clean_text(str(cats[-1].get("name") or "")) if cats and isinstance(cats[-1], dict) else fallback_category
        if not cat_name:
            cat_name = fallback_category or "General"

        brands = item.get("brands") or []
        brand = _clean_text(str(brands[0].get("name") or "")) if brands and isinstance(brands[0], dict) else ""
        if not brand and self.cfg.get("default_brand"):
            brand = str(self.cfg["default_brand"]).strip()

        if self.cfg.get("prepend_category_if_missing") and fallback_category:
            cat_prefix_map = {
                "parrillas": "Parrilla",
                "hornos": "Horno",
                "duomos y fogoneros": "Fogonero",
                "conservadoras": "Conservadora",
                "calefactores a lena": "Calefactor a Leña",
                "sillas ergonomicas": "Silla Ergonómica",
                "high performance": "Silla Ergonómica",
                "sillones gerenciales": "Sillón Gerencial",
                "escritorios": "Escritorio",
            }
            prefix_word = cat_prefix_map.get(_norm_ascii(fallback_category), "")
            if prefix_word and _norm_ascii(prefix_word.split()[0]) not in _norm_ascii(title):
                title = f"{prefix_word} {title}"
        if self.cfg.get("prepend_brand_if_missing") and brand and _norm_ascii(brand) not in _norm_ascii(title):
            title = f"{brand} {title}"

        url = sanitize_http_url(str(item.get("permalink") or "").strip())
        if not url:
            return None

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=str(pid),
            title=title,
            price=price,
            list_price=list_price,
            currency=LOCAL_CURRENCY,
            in_stock=in_stock,
            stock_qty=stock_qty,
            url=url,
            image_url=image_url,
            category=cat_name,
            brand=brand,
            seller_name=self.store_name,
            is_official_seller=True,
            raw_meta={"sku": str(item.get("sku") or "")},
        )

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        base = self.cfg["base_url"].rstrip("/")
        per_page = min(int(self.cfg.get("page_size", 100)), 100)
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

        q_sem = asyncio.Semaphore(2)
        queries_failed = 0
        last_error = ""

        async def fetch_one_query(query: dict[str, Any]) -> tuple[list[ProductSnapshot], str]:
            async with q_sem:
                cat_id = query.get("category_id")
                search_q = query.get("search")
                label = str(query.get("label") or "Instrumentos Musicales")
                pages = 1 if fast_only else int(query.get("pages", default_pages))
                local_snaps: list[ProductSnapshot] = []
                err = ""

                for page_num in range(1, pages + 1):
                    params: dict[str, Any] = {"per_page": per_page, "page": page_num}
                    if cat_id:
                        params["category"] = cat_id
                    if search_q:
                        params["search"] = search_q
                    if fast_only or query.get("order") == "price_asc":
                        params["orderby"] = "price"
                        params["order"] = "asc"

                    url = f"{base}/wp-json/wc/store/v1/products"
                    try:
                        resp = await polite_request(client, "GET", url, params=params, headers=DEFAULT_HEADERS, timeout=18.0)
                    except httpx.HTTPError as exc:
                        err = f"{type(exc).__name__}: {exc}"
                        break

                    if resp.status_code != 200:
                        err = f"HTTP {resp.status_code}"
                        break

                    try:
                        payload = resp.json()
                    except Exception as exc:
                        err = f"invalid JSON: {exc}"
                        break

                    if not isinstance(payload, list):
                        err = "non-list JSON"
                        break
                    if not payload:
                        break

                    for raw in payload:
                        try:
                            snap = self._parse_item(raw, fallback_category=label)
                            if snap:
                                local_snaps.append(snap)
                        except Exception as exc:
                            logger.debug("woo %s item parse error: %s", self.store_id, exc)

                    raw_tp = resp.headers.get("X-WP-TotalPages")
                    if raw_tp is not None:
                        try:
                            if page_num >= int(raw_tp):
                                break
                        except ValueError:
                            pass
                    if len(payload) < per_page:
                        break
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

        parts = [p for p in urlsplit(raw_url).path.strip("/").split("/") if p]
        slug = parts[-1] if parts else ""
        if not slug:
            return None

        base = self.cfg["base_url"].rstrip("/")
        try:
            resp = await polite_request(
                client,
                "GET",
                f"{base}/wp-json/wc/store/v1/products",
                params={"slug": slug, "per_page": 5},
                headers=DEFAULT_HEADERS,
                retries=1,
                timeout=15.0,
            )
            if resp.status_code != 200:
                return None
            payload = resp.json()
            if isinstance(payload, list):
                for item in payload:
                    if isinstance(item, dict) and str(item.get("slug") or "").lower() == slug.lower():
                        return self._parse_item(item)
        except Exception as exc:
            logger.debug("woo %s fetch_single_url error: %s", self.store_id, exc)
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
        snap: ProductSnapshot | None = None
        if external_id and external_id.isdigit():
            base = self.cfg["base_url"].rstrip("/")
            try:
                resp = await polite_request(
                    client,
                    "GET",
                    f"{base}/wp-json/wc/store/v1/products/{external_id}",
                    headers=DEFAULT_HEADERS,
                    retries=1,
                    timeout=12.0,
                )
                if resp.status_code == 200 and isinstance(resp.json(), dict):
                    snap = self._parse_item(resp.json())
            except Exception:
                snap = None
        if snap is None and url:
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
                "message": "Sin stock real en tienda",
            }
        return {
            "supported": True,
            "deliverable": True,
            "postal_code": postal_code,
            "availability": "available",
            "live_checkout_price": snap.price,
            "message": "Stock verificado en tienda",
        }
