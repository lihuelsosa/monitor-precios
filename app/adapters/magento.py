from __future__ import annotations

import asyncio
import html
import logging
import re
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

logger = logging.getLogger("monitor-precios.magento")

_ITEM_FIELDS = """
      __typename
      id
      sku
      name
      url_key
      stock_status
      image { url }
      price_range {
        minimum_price {
          regular_price { value currency }
          final_price { value currency }
        }
      }
"""

_CAT_PRODUCTS_QUERY = f"""
query ($cat: String!, $page: Int!, $size: Int!, $sort: ProductAttributeSortInput) {{
  products(filter: {{ category_id: {{ eq: $cat }} }}, pageSize: $size, currentPage: $page, sort: $sort) {{
    total_count
    page_info {{ total_pages current_page }}
    items {{ {_ITEM_FIELDS} }}
  }}
}}
"""

_SEARCH_PRODUCTS_QUERY = f"""
query ($search: String!, $page: Int!, $size: Int!, $sort: ProductAttributeSortInput) {{
  products(search: $search, pageSize: $size, currentPage: $page, sort: $sort) {{
    total_count
    page_info {{ total_pages current_page }}
    items {{ {_ITEM_FIELDS} }}
  }}
}}
"""

_CAT_PRODUCTS_QUERY_NOSORT = f"""
query ($cat: String!, $page: Int!, $size: Int!) {{
  products(filter: {{ category_id: {{ eq: $cat }} }}, pageSize: $size, currentPage: $page) {{
    total_count
    page_info {{ total_pages current_page }}
    items {{ {_ITEM_FIELDS} }}
  }}
}}
"""

_SEARCH_PRODUCTS_QUERY_NOSORT = f"""
query ($search: String!, $page: Int!, $size: Int!) {{
  products(search: $search, pageSize: $size, currentPage: $page) {{
    total_count
    page_info {{ total_pages current_page }}
    items {{ {_ITEM_FIELDS} }}
  }}
}}
"""

_VARIANT_FIELDS = """
      ... on ConfigurableProduct {
        variants {
          product {
            stock_status
            price_range { minimum_price { final_price { value currency } } }
          }
        }
      }
"""

_SKU_QUERY = f"""
query ($sku: String!) {{
  products(filter: {{ sku: {{ eq: $sku }} }}, pageSize: 1) {{
    items {{ {_ITEM_FIELDS} {_VARIANT_FIELDS} }}
  }}
}}
"""

_URL_KEY_QUERY = f"""
query ($key: String!) {{
  products(filter: {{ url_key: {{ eq: $key }} }}, pageSize: 1) {{
    items {{ {_ITEM_FIELDS} {_VARIANT_FIELDS} }}
  }}
}}
"""


def _clean_text(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(raw or "")).strip()


class MagentoGqlAdapter(StoreAdapter):
    """Official Magento 2 public GraphQL (/graphql) catalog client (Rodó, Oscar Barbieri, Fava)."""

    def __init__(self, store_cfg: dict[str, Any]) -> None:
        super().__init__(store_cfg)
        self._supports_price_sort: bool = bool(store_cfg.get("supports_price_sort", True))
        self._omit_stock_status: bool = bool(store_cfg.get("omit_stock_status", False))

    def _build_product_url(self, url_key: str) -> str:
        base = self.cfg["base_url"].rstrip("/")
        suffix = str(self.cfg.get("url_suffix", ""))
        key = (url_key or "").strip("/")
        if not key:
            return base
        return sanitize_http_url(f"{base}/{key}{suffix}")

    def _parse_item(self, item: dict[str, Any], fallback_category: str = "") -> ProductSnapshot | None:
        if not isinstance(item, dict):
            return None
        ext_id = str(item.get("sku") or item.get("id") or "").strip()
        title = _clean_text(str(item.get("name") or ""))
        url_key = str(item.get("url_key") or "").strip()
        if not ext_id or not title or not url_key:
            return None

        pr = (item.get("price_range") or {}).get("minimum_price") or {}
        fin_obj = pr.get("final_price") or {}
        reg_obj = pr.get("regular_price") or {}
        currency = str(fin_obj.get("currency") or "").strip().upper()
        if is_non_ars_currency(currency):
            return None

        try:
            price = round(float(fin_obj.get("value") or 0.0), 2)
        except (TypeError, ValueError):
            price = 0.0
        if is_placeholder_price(price):
            return None

        reg_val = 0.0
        try:
            reg_val = round(float(reg_obj.get("value") or 0.0), 2)
        except (TypeError, ValueError):
            pass
        list_price = normalize_list_price(price, reg_val if reg_val > 0 else None)

        if self._omit_stock_status:
            in_stock = True
        else:
            stock_status = str(item.get("stock_status") or "").upper()
            in_stock = stock_status == "IN_STOCK"

        # For ConfigurableProduct details (variants loaded), verify an IN_STOCK variant actually has the min price
        if item.get("__typename") == "ConfigurableProduct" and isinstance(item.get("variants"), list):
            in_stock_prices: list[float] = []
            for v in item["variants"]:
                vp = (v or {}).get("product") or {}
                if str(vp.get("stock_status") or "").upper() != "IN_STOCK":
                    continue
                vfp = ((vp.get("price_range") or {}).get("minimum_price") or {}).get("final_price") or {}
                if is_non_ars_currency(str(vfp.get("currency") or "")):
                    continue
                try:
                    val = round(float(vfp.get("value") or 0.0), 2)
                    if not is_placeholder_price(val):
                        in_stock_prices.append(val)
                except (TypeError, ValueError):
                    pass
            if in_stock_prices:
                price = min(in_stock_prices)
                in_stock = True
            else:
                in_stock = False

        img_obj = item.get("image") or {}
        img_url = sanitize_http_url(str(img_obj.get("url") or "").strip())
        if img_url and "placeholder" in img_url.lower():
            img_url = ""

        prod_url = self._build_product_url(url_key)
        if not prod_url:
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
            stock_qty=0 if not in_stock else None,
            url=prod_url,
            image_url=img_url,
            category=fallback_category or "Electro y Tecnología",
            brand="",
            seller_name=self.store_name,
            is_official_seller=True,
            raw_meta={"sku": ext_id},
        )

    @staticmethod
    def _is_sort_error(errors: Any) -> bool:
        if not isinstance(errors, list):
            return False
        msg = " ".join(str(e.get("message") or "") for e in errors if isinstance(e, dict)).lower()
        return "sort" in msg or "productattributesortinput" in msg

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        base = self.cfg["base_url"].rstrip("/")
        gql_url = f"{base}/graphql"
        page_size = min(int(self.cfg.get("page_size", 48)), 60)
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

        headers = {**DEFAULT_HEADERS, "Content-Type": "application/json"}
        q_sem = asyncio.Semaphore(2)
        queries_failed = 0
        last_error = ""

        async def fetch_one_query(query: dict[str, Any]) -> tuple[list[ProductSnapshot], str]:
            async with q_sem:
                cat_id = query.get("category_id")
                search_q = query.get("search")
                label = str(query.get("label") or "Electro y Tecnología")
                pages = 1 if fast_only else int(query.get("pages", default_pages))
                # Never pass {"position": "ASC"} on search-only queries (some Magento themes reject it)
                if fast_only or query.get("order") == "price_asc":
                    sort_obj: dict[str, str] | None = {"price": "ASC"}
                elif cat_id is not None:
                    sort_obj = {"position": "ASC"}
                else:
                    sort_obj = None

                local_snaps: list[ProductSnapshot] = []
                err = ""

                for page_num in range(1, pages + 1):
                    use_sort = self._supports_price_sort and bool(sort_obj)
                    if cat_id is not None:
                        if use_sort:
                            q_str = _CAT_PRODUCTS_QUERY
                            vars_d: dict[str, Any] = {"cat": str(cat_id), "page": page_num, "size": page_size, "sort": sort_obj}
                        else:
                            q_str = _CAT_PRODUCTS_QUERY_NOSORT
                            vars_d = {"cat": str(cat_id), "page": page_num, "size": page_size}
                    elif search_q:
                        if use_sort:
                            q_str = _SEARCH_PRODUCTS_QUERY
                            vars_d = {"search": str(search_q), "page": page_num, "size": page_size, "sort": sort_obj}
                        else:
                            q_str = _SEARCH_PRODUCTS_QUERY_NOSORT
                            vars_d = {"search": str(search_q), "page": page_num, "size": page_size}
                    else:
                        break
                    if self._omit_stock_status:
                        q_str = q_str.replace("stock_status\n", "")
                    payload = {"query": q_str, "variables": vars_d}

                    try:
                        resp = await polite_request(client, "POST", gql_url, headers=headers, json=payload, timeout=18.0)
                    except httpx.HTTPError as exc:
                        err = f"{type(exc).__name__}: {exc}"
                        break

                    if resp.status_code != 200:
                        err = f"HTTP {resp.status_code}"
                        break
                    try:
                        body = resp.json()
                    except Exception as exc:
                        err = f"invalid JSON: {exc}"
                        break

                    if use_sort and body.get("errors") and not (body.get("data") or {}).get("products"):
                        if self._is_sort_error(body.get("errors")):
                            self._supports_price_sort = False
                        fb_payload = (
                            {"query": _CAT_PRODUCTS_QUERY_NOSORT, "variables": {"cat": str(cat_id), "page": page_num, "size": page_size}}
                            if cat_id is not None
                            else {"query": _SEARCH_PRODUCTS_QUERY_NOSORT, "variables": {"search": str(search_q), "page": page_num, "size": page_size}}
                        )
                        try:
                            resp = await polite_request(client, "POST", gql_url, headers=headers, json=fb_payload, retries=1, timeout=18.0)
                            body = resp.json() if resp.status_code == 200 else {}
                        except Exception as exc:
                            err = str(exc)
                            break

                    prod_block = (body.get("data") or {}).get("products") or {}
                    items = prod_block.get("items") or []
                    if not items:
                        if body.get("errors"):
                            err = str(body["errors"][0].get("message") or "GraphQL error")
                        break

                    for raw in items:
                        try:
                            snap = self._parse_item(raw, fallback_category=label)
                            if snap:
                                local_snaps.append(snap)
                        except Exception as exc:
                            logger.debug("magento %s item parse error: %s", self.store_id, exc)

                    total_pages = int((prod_block.get("page_info") or {}).get("total_pages") or 1)
                    if page_num >= total_pages:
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

        slug = urlsplit(raw_url).path.strip("/").split("/")[-1]
        if slug.endswith(".html"):
            slug = slug[:-5]
        if not slug:
            return None

        base = self.cfg["base_url"].rstrip("/")
        headers = {**DEFAULT_HEADERS, "Content-Type": "application/json"}
        try:
            resp = await polite_request(
                client, "POST", f"{base}/graphql", headers=headers,
                json={"query": _URL_KEY_QUERY, "variables": {"key": slug}},
                retries=1, timeout=15.0,
            )
            if resp.status_code != 200:
                return None
            items = ((resp.json().get("data") or {}).get("products") or {}).get("items") or []
            if items:
                return self._parse_item(items[0])
        except Exception as exc:
            logger.debug("magento %s fetch_single_url error: %s", self.store_id, exc)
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
        if not url and not external_id:
            return {"supported": False, "deliverable": True, "postal_code": postal_code, "message": ""}
        snap = await self.fetch_single_url(client, url, {}) if url else None
        if snap is None and external_id:
            base = self.cfg["base_url"].rstrip("/")
            try:
                r = await polite_request(
                    client, "POST", f"{base}/graphql",
                    headers={**DEFAULT_HEADERS, "Content-Type": "application/json"},
                    json={"query": _SKU_QUERY, "variables": {"sku": str(external_id)}},
                    retries=1, timeout=12.0,
                )
                if r.status_code == 200:
                    items = ((r.json().get("data") or {}).get("products") or {}).get("items") or []
                    if items:
                        snap = self._parse_item(items[0])
            except Exception:
                pass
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
