from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from ..country import COUNTRY, LOCAL_CURRENCY
from ..models import ProductSnapshot
from .base import (
    DEFAULT_HEADERS,
    StoreAdapter,
    dedupe_snapshots,
    is_placeholder_price,
    is_valid_store_host,
    normalize_list_price,
    polite_request,
    sanitize_http_url,
    select_rotating_queries,
)

logger = logging.getLogger("monitor-precios.vtex")


class VtexAdapter(StoreAdapter):
    """Polite client for VTEX public catalog search API (/api/catalog_system/pub/products/search)."""

    def _is_official(self, seller_id: str, seller_name: str) -> bool:
        tokens = [str(t).strip().lower() for t in self.cfg.get("official_seller_tokens", [])]
        sid = (seller_id or "").strip().lower()
        sname = (seller_name or "").strip().lower()
        if sid == "1":
            return True
        for tok in tokens:
            if not tok:
                continue
            # Numeric or short tokens must only match exact sellerId, never substrings like "1" in "CML 1"
            if len(tok) < 3 or tok.isdigit():
                if sid == tok:
                    return True
            elif tok == sid or tok in sname:
                return True
        return False

    def _build_url(self, raw_prod: dict[str, Any]) -> str:
        link_text = (raw_prod.get("linkText") or "").strip("/")
        template = self.cfg.get("product_url_template")
        if link_text and template:
            return sanitize_http_url(template.format(link_text=link_text))
        link = (raw_prod.get("link") or "").strip()
        if link:
            clean = sanitize_http_url(link)
            if clean:
                return clean
        base = self.cfg["base_url"].rstrip("/")
        return sanitize_http_url(f"{base}/{link_text}/p" if link_text else base)

    @staticmethod
    def _extract_best_csi(offer: dict[str, Any], real_price: float) -> tuple[int, float]:
        """Extract maximum verified 0%-interest installments (Cuotas Sin Interés)."""
        if real_price <= 0:
            return 0, 0.0
        best_n = 0
        best_val = 0.0
        for inst in offer.get("Installments") or []:
            raw_rate = inst.get("InterestRate")
            if raw_rate is None:
                continue
            try:
                rate = float(raw_rate)
                n = int(inst.get("NumberOfInstallments") or 0)
                val = float(inst.get("Value") or 0.0)
            except (TypeError, ValueError):
                continue
            if n < 2 or rate != 0.0 or val <= 0:
                continue
            total = n * val
            # Verify it is truly 0% interest (not padded into a higher base total)
            if total <= real_price * 1.05 and n > best_n:
                best_n = n
                best_val = round(val, 2)
        return best_n, best_val

    @staticmethod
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

    def _build_cart_url(self, sku_id: str, seller_id: str) -> str:
        if not sku_id:
            return ""
        base = (self.cfg.get("checkout_base_url") or self.cfg["base_url"]).rstrip("/")
        sid = seller_id or "1"
        sc = str(self.cfg.get("sales_channel") or "1")
        return sanitize_http_url(f"{base}/checkout/cart/add?sku={sku_id}&qty=1&seller={sid}&redirect=true&sc={sc}")

    @staticmethod
    def _safe_float(val: Any, default: float = 0.0) -> float:
        try:
            return float(val)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _safe_int(val: Any, default: int = 0) -> int:
        try:
            return int(val)
        except (TypeError, ValueError):
            return default

    def _parse_product(self, raw_prod: dict[str, Any], fallback_category: str = "") -> ProductSnapshot | None:
        if not isinstance(raw_prod, dict):
            return None
        product_id = str(raw_prod.get("productId") or "").strip()
        title = (raw_prod.get("productName") or "").strip()
        if not product_id or not title:
            return None

        best_offer: dict[str, Any] | None = None
        best_price: float = float("inf")
        best_seller_name = ""
        best_seller_id = "1"
        best_sku_id = ""
        best_sku_name = ""
        best_is_official = False
        best_image = ""
        best_qty: int = -1
        best_csi: tuple[int, float] = (0, 0.0)
        best_ean = ""
        fallback_ean = ""
        any_available = False
        alt_official_offer: dict[str, Any] | None = None

        fallback_price: float = 0.0
        fallback_list: float | None = None
        fallback_seller_name = ""
        fallback_seller_id = "1"
        fallback_sku_id = ""
        fallback_official = False

        items = raw_prod.get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            sku_id = str(item.get("itemId") or "").strip()
            item_ean = self._clean_ean(item.get("ean"))
            if item_ean and not fallback_ean:
                fallback_ean = item_ean
            imgs = item.get("images") or []
            img_url = sanitize_http_url(str(imgs[0].get("imageUrl") or "")) if imgs and isinstance(imgs[0], dict) else ""
            if not best_image and img_url:
                best_image = img_url

            for seller in item.get("sellers") or []:
                if not isinstance(seller, dict):
                    continue
                offer = seller.get("commertialOffer") or {}
                raw_price = self._safe_float(offer.get("Price"))
                tax = self._safe_float(offer.get("Tax"))
                real_price = round(raw_price + tax, 2)
                if is_placeholder_price(real_price):
                    continue
                raw_list = self._safe_float(offer.get("ListPrice"))
                if self.cfg.get("ignore_list_price"):
                    list_price = None
                else:
                    list_price_with_tax = round(raw_list + tax, 2) if raw_list > 0 else None
                    list_price = normalize_list_price(real_price, list_price_with_tax)

                qty = self._safe_int(offer.get("AvailableQuantity"))
                is_avail = bool(offer.get("IsAvailable")) and qty > 0 and real_price > 0
                seller_id = str(seller.get("sellerId") or "1")
                seller_name = str(seller.get("sellerName") or self.store_name).strip()
                is_official = self._is_official(seller_id, seller_name)

                if is_avail:
                    if is_official and (alt_official_offer is None or real_price < alt_official_offer["price"]):
                        alt_official_offer = {
                            "sku_id": sku_id,
                            "seller_id": seller_id,
                            "seller_name": seller_name,
                            "price": real_price,
                        }
                    take = False
                    if real_price < best_price:
                        take = True
                    elif real_price == best_price:
                        if is_official and not best_is_official:
                            take = True
                        elif is_official == best_is_official and qty > best_qty:
                            take = True
                    if take:
                        any_available = True
                        best_price = real_price
                        best_offer = {
                            "price": real_price,
                            "list_price": list_price,
                        }
                        best_seller_name = seller_name
                        best_seller_id = seller_id
                        best_sku_id = sku_id
                        best_sku_name = str(item.get("name") or "").strip()
                        best_is_official = is_official
                        best_qty = qty
                        best_csi = self._extract_best_csi(offer, real_price)
                        if item_ean:
                            best_ean = item_ean
                        if img_url:
                            best_image = img_url
                elif fallback_price == 0.0 and real_price > 0:
                    fallback_price = real_price
                    fallback_list = list_price
                    fallback_seller_name = seller_name
                    fallback_seller_id = seller_id
                    fallback_sku_id = sku_id
                    fallback_official = is_official

        if any_available and best_offer is not None:
            price = best_offer["price"]
            list_price = best_offer["list_price"]
            seller_name = best_seller_name
            seller_id_final = best_seller_id
            sku_id_final = best_sku_id
            is_official = best_is_official
            stock_qty = best_qty if best_qty >= 0 else None
            max_csi, csi_value = best_csi
        elif fallback_price > 0:
            price = fallback_price
            list_price = fallback_list
            seller_name = fallback_seller_name
            seller_id_final = fallback_seller_id
            sku_id_final = fallback_sku_id
            is_official = fallback_official
            stock_qty = 0
            max_csi, csi_value = 0, 0.0
        else:
            return None

        prod_url = self._build_url(raw_prod)
        if not prod_url:
            return None

        cats = raw_prod.get("categories") or []
        category = str(cats[0]).strip("/") if cats else fallback_category
        brand = (raw_prod.get("brand") or "").strip()

        if best_sku_name and re.search(r"\b\d+\s*(?:ml|cc|g|gr|kg|l|lt|gb|tb)\b", best_sku_name, re.I):
            t_low = title.lower()
            s_low = best_sku_name.lower()
            if not re.search(r"\b\d+\s*(?:ml|cc|g|gr|kg|l|lt|gb|tb)\b", t_low):
                if t_low in s_low and len(best_sku_name) > len(title):
                    title = best_sku_name
                elif s_low not in t_low:
                    title = f"{title} — {best_sku_name}"

        raw_meta: dict[str, Any] = {"sku_id": sku_id_final, "seller_id": seller_id_final}
        if alt_official_offer and not is_official:
            raw_meta["alt_official_offer"] = alt_official_offer

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=product_id,
            title=title,
            price=price,
            list_price=list_price,
            currency=LOCAL_CURRENCY,
            in_stock=any_available,
            stock_qty=stock_qty,
            url=prod_url,
            image_url=best_image,
            category=category,
            brand=brand,
            seller_name=seller_name,
            is_official_seller=is_official,
            max_csi=max_csi,
            csi_value=csi_value,
            cart_url=self._build_cart_url(sku_id_final, seller_id_final) if any_available else "",
            ean=best_ean or fallback_ean,
            raw_meta=raw_meta,
        )

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        base = self.cfg["base_url"].rstrip("/")
        default_pages = int(self.cfg.get("pages_per_query", 2))
        page_size = min(int(self.cfg.get("page_size", 50)), 50)
        seen: dict[str, ProductSnapshot] = {}

        all_queries = self.cfg.get("queries", [])
        if fast_only:
            fast_q = [q for q in all_queries if q.get("order") in ("OrderByPriceASC", "OrderByReleaseDateDESC", "OrderByBestDiscountDESC")]
            queries, self._fast_cursor = select_rotating_queries(fast_q or all_queries, 6, self._fast_cursor)
        else:
            queries = all_queries

        if not queries:
            return []

        q_sem = asyncio.Semaphore(2)
        queries_failed = 0
        last_error = ""

        async def fetch_one_query(query: dict[str, Any]) -> tuple[list[ProductSnapshot], str]:
            async with q_sem:
                pages = 1 if fast_only else int(query.get("pages", default_pages))
                fq = query.get("fq")
                ft = query.get("ft")
                order = query.get("order", "OrderByTopSaleDESC")
                label = query.get("label", "")
                local_snaps: list[ProductSnapshot] = []
                err = ""

                for page_idx in range(pages):
                    start = page_idx * page_size
                    end = start + page_size - 1
                    params: dict[str, Any] = {"_from": start, "_to": end}
                    if order:
                        params["O"] = order
                    if fq:
                        params["fq"] = fq
                    if ft:
                        params["ft"] = ft

                    url = f"{base}/api/catalog_system/pub/products/search?{urlencode(params)}"
                    try:
                        resp = await polite_request(client, "GET", url, headers=DEFAULT_HEADERS, timeout=18.0)
                    except httpx.HTTPError as exc:
                        err = f"{type(exc).__name__}: {exc}"
                        break

                    if resp.status_code not in (200, 206):
                        err = f"HTTP {resp.status_code}"
                        break

                    try:
                        payload = resp.json()
                    except Exception as exc:
                        err = f"invalid JSON: {exc}"
                        break

                    if not isinstance(payload, list):
                        err = "unexpected non-list JSON"
                        break
                    if not payload:
                        break

                    for raw in payload:
                        try:
                            snap = self._parse_product(raw, fallback_category=label)
                            if snap:
                                local_snaps.append(snap)
                        except Exception as exc:
                            logger.debug("vtex %s item parse error: %s", self.store_id, exc)

                    if len(payload) < page_size:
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
        if not is_valid_store_host(url, base_host):
            return None

        parsed = urlsplit(url.strip())
        path = parsed.path.strip("/")
        slug = ""
        m_frav = re.match(r"^p/([^/]+)", path)
        m_std = re.match(r"^(?:ar/)?([^/]+)/p$", path)
        if m_frav:
            slug = m_frav.group(1)
        elif m_std:
            slug = m_std.group(1)
        else:
            parts = [p for p in path.split("/") if p and p not in ("p", "ar")]
            slug = parts[-1] if parts else ""

        if not slug:
            return None

        base = self.cfg["base_url"].rstrip("/")
        # Always query exact /search/{slug}/p FIRST (trailing digits in Frávega slugs are refIds, not productIds!)
        candidate_urls: list[str] = [f"{base}/api/catalog_system/pub/products/search/{slug}/p"]
        m_id = re.search(r"-(\d{5,})$", slug)
        if m_id:
            candidate_urls.append(f"{base}/api/catalog_system/pub/products/search?fq=productId:{m_id.group(1)}")

        for api_url in candidate_urls:
            try:
                resp = await polite_request(client, "GET", api_url, headers=DEFAULT_HEADERS, retries=1, timeout=15.0)
                if resp.status_code not in (200, 206):
                    continue
                data = resp.json()
                if isinstance(data, list) and data:
                    return self._parse_product(data[0])
            except Exception:
                continue

        # Fallback: full-text lookup matching linkText strictly (never return unrelated data[0]!)
        try:
            words = " ".join(slug.split("-")[:6])
            api_ft = f"{base}/api/catalog_system/pub/products/search?{urlencode({'ft': words, '_from': 0, '_to': 9})}"
            resp = await polite_request(client, "GET", api_ft, headers=DEFAULT_HEADERS, retries=1, timeout=15.0)
            if resp.status_code in (200, 206):
                data = resp.json()
                if isinstance(data, list):
                    for item in data:
                        if (item.get("linkText") or "").strip("/").lower() == slug.lower():
                            return self._parse_product(item)
        except Exception:
            return None
        return None

    @staticmethod
    def _parse_pickup_distance_km(sla: dict[str, Any]) -> float | None:
        dist = sla.get("pickupDistance")
        if dist is None:
            return None
        try:
            return float(dist)
        except (TypeError, ValueError):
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
        cp = re.sub(r"\D+", "", str(postal_code or ""))
        if self.cfg.get("skip_delivery_simulation"):
            return {"supported": False, "deliverable": True, "postal_code": cp, "message": ""}
        if not cp:
            return {"supported": False, "deliverable": True, "postal_code": "", "message": ""}

        base = self.cfg["base_url"].rstrip("/")
        sc = str(self.cfg.get("sales_channel") or "1")
        max_pickup_km = float(self.cfg.get("max_pickup_km", 25.0))

        if not sku_id and external_id:
            try:
                r = await polite_request(
                    client,
                    "GET",
                    f"{base}/api/catalog_system/pub/products/search?fq=productId:{external_id}",
                    headers=DEFAULT_HEADERS,
                    retries=1,
                    timeout=10.0,
                )
                if r.status_code in (200, 206):
                    arr = r.json()
                    if isinstance(arr, list) and arr:
                        snap = self._parse_product(arr[0])
                        if snap:
                            sku_id = str(snap.raw_meta.get("sku_id") or "")
                            seller_id = str(snap.raw_meta.get("seller_id") or "1")
            except Exception:
                pass

        if not sku_id:
            return {"supported": False, "deliverable": True, "postal_code": cp, "message": ""}

        try:
            resp = await client.post(
                f"{base}/api/checkout/pub/orderForms/simulation?sc={sc}",
                headers={**DEFAULT_HEADERS, "Content-Type": "application/json"},
                json={
                    "items": [{"id": str(sku_id), "quantity": 1, "seller": str(seller_id or "1")}],
                    "postalCode": cp,
                    "country": COUNTRY.vtex_country,
                },
                timeout=12.0,
            )
            # Fail open on transient throttling/server errors so real deals aren't blacklisted for 30 min!
            if resp.status_code in (403, 408, 429) or resp.status_code >= 500:
                return {
                    "supported": False,
                    "deliverable": True,
                    "postal_code": cp,
                    "availability": f"transient_http_{resp.status_code}",
                    "message": "",
                }
            if resp.status_code != 200:
                return {
                    "supported": True,
                    "deliverable": False,
                    "postal_code": cp,
                    "availability": f"checkout_http_{resp.status_code}",
                    "message": f"Checkout del vendedor no disponible (HTTP {resp.status_code})",
                }
            sim = resp.json()
            items_sim = sim.get("items") or []
            if not items_sim or not isinstance(items_sim[0], dict):
                return {
                    "supported": True,
                    "deliverable": False,
                    "postal_code": cp,
                    "availability": "empty_checkout",
                    "message": f"Producto no disponible en checkout para CP {cp}",
                }
            item0 = items_sim[0]
            avail = str(item0.get("availability") or "").lower()
            log_list = sim.get("logisticsInfo") or []
            log0 = log_list[0] if (log_list and isinstance(log_list[0], dict)) else {}
            slas = log0.get("slas") or []
            live_sell = self._safe_float(item0.get("sellingPrice") or item0.get("price"))
            live_tax = self._safe_float(item0.get("tax"))
            live_checkout_price = round((live_sell + live_tax) / 100.0, 2) if live_sell > 0 else 0.0
            promos = [
                str(b.get("name") or "").strip()
                for b in ((sim.get("ratesAndBenefitsData") or {}).get("rateAndBenefitsIdentifiers") or [])
                if isinstance(b, dict) and b.get("name")
            ]

            if avail != "available" or not slas:
                return {
                    "supported": True,
                    "deliverable": False,
                    "postal_code": cp,
                    "availability": avail or "unavailable",
                    "live_checkout_price": live_checkout_price,
                    "message": f"No disponible para CP {cp}",
                }

            generic_names = {
                "retiro en sucursal",
                "sucursal - fravega - inmediata",
                "sucursal - fravega - normal",
            }
            valid_slas: list[dict[str, Any]] = []
            for s in slas:
                if not isinstance(s, dict):
                    continue
                sid_low = str(s.get("id") or "").strip().lower()
                sname_low = str(s.get("name") or "").strip().lower()
                if self.cfg.get("require_real_delivery_sla") and (sid_low in generic_names or sname_low in generic_names):
                    continue
                channel = str(s.get("deliveryChannel") or "").strip().lower()
                if channel == "pickup-in-point":
                    dist_km = self._parse_pickup_distance_km(s)
                    # Reject out-of-province pickup ghosts across ALL VTEX stores
                    if dist_km is None or dist_km > max_pickup_km:
                        continue
                valid_slas.append(s)

            if not valid_slas:
                return {
                    "supported": True,
                    "deliverable": False,
                    "postal_code": cp,
                    "availability": "noDeliveryForPostalCode",
                    "live_checkout_price": live_checkout_price,
                    "message": f"Sin envío ni retiro cercano disponible para CP {cp}",
                }

            best_sla = min(valid_slas, key=lambda x: self._safe_float(x.get("price")))
            ship_ars = round(self._safe_float(best_sla.get("price")) / 100.0, 2)
            sla_name = str(best_sla.get("name") or best_sla.get("id") or "Envío").strip()
            raw_est = str(best_sla.get("shippingEstimate") or "").strip().lower()
            if raw_est.endswith("bd"):
                num = raw_est[:-2]
                est = f"{num} día hábil" if num == "1" else f"{num} días hábiles"
            elif raw_est.endswith("d"):
                num = raw_est[:-1]
                est = f"{num} día" if num == "1" else f"{num} días"
            else:
                est = raw_est
            ship_txt = "envío gratis" if ship_ars <= 0 else f"envío ${ship_ars:,.0f}".replace(",", COUNTRY.thousands_sep)
            promo_note = f", promos en carrito: {', '.join(promos[:2])}" if promos else ""
            msg = f"Disponible para CP {cp} ({sla_name}, {ship_txt}" + (f", {est}" if est else "") + f"{promo_note})"
            return {
                "supported": True,
                "deliverable": True,
                "postal_code": cp,
                "availability": avail,
                "live_checkout_price": live_checkout_price,
                "shipping_price": ship_ars,
                "sla_name": sla_name,
                "estimate": est,
                "cart_promos": promos[:3],
                "message": msg,
            }
        except Exception:
            return {"supported": False, "deliverable": True, "postal_code": cp, "message": ""}
