from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from ..models import ProductSnapshot
from .base import DEFAULT_HEADERS, StoreAdapter


class VtexAdapter(StoreAdapter):
    """Polite client for VTEX public catalog search API (/api/catalog_system/pub/products/search)."""

    def _is_official(self, seller_id: str, seller_name: str) -> bool:
        tokens = [str(t).lower() for t in self.cfg.get("official_seller_tokens", [])]
        sid = (seller_id or "").strip().lower()
        sname = (seller_name or "").strip().lower()
        if sid == "1":
            return True
        return any(tok and (tok == sid or tok in sname) for tok in tokens)

    def _build_url(self, raw_prod: dict[str, Any]) -> str:
        link_text = (raw_prod.get("linkText") or "").strip("/")
        template = self.cfg.get("product_url_template")
        if link_text and template:
            return template.format(link_text=link_text)
        link = (raw_prod.get("link") or "").strip()
        if link:
            return link
        base = self.cfg["base_url"].rstrip("/")
        return f"{base}/{link_text}/p" if link_text else base

    @staticmethod
    def _extract_best_csi(offer: dict[str, Any], real_price: float) -> tuple[int, float]:
        """Extract maximum verified 0%-interest installments (Cuotas Sin Interés)."""
        if real_price <= 0:
            return 0, 0.0
        best_n = 0
        best_val = 0.0
        for inst in offer.get("Installments") or []:
            try:
                rate = float(inst.get("InterestRate") or 0.0)
                n = int(inst.get("NumberOfInstallments") or 0)
                val = float(inst.get("Value") or 0.0)
            except (TypeError, ValueError):
                continue
            if n < 2 or rate != 0.0 or val <= 0:
                continue
            total = n * val
            # Verify it is truly 0% interest (not padded into a higher base total)
            if total <= real_price * 1.03 and n > best_n:
                best_n = n
                best_val = round(val, 2)
        return best_n, best_val

    def _build_cart_url(self, sku_id: str, seller_id: str) -> str:
        if not sku_id:
            return ""
        base = self.cfg["base_url"].rstrip("/")
        sid = seller_id or "1"
        return f"{base}/checkout/cart/add?sku={sku_id}&qty=1&seller={sid}&redirect=true&sc=1"

    def _parse_product(self, raw_prod: dict[str, Any], fallback_category: str = "") -> ProductSnapshot | None:
        product_id = str(raw_prod.get("productId") or "").strip()
        title = (raw_prod.get("productName") or "").strip()
        if not product_id or not title:
            return None

        best_offer: dict[str, Any] | None = None
        best_price: float = float("inf")
        best_seller_name = ""
        best_seller_id = "1"
        best_sku_id = ""
        best_is_official = False
        best_image = ""
        best_qty: int | None = None
        best_csi: tuple[int, float] = (0, 0.0)
        any_available = False

        # Fallback offer in case all items are currently out of stock
        fallback_price: float = 0.0
        fallback_list: float | None = None
        fallback_seller_name = ""
        fallback_seller_id = "1"
        fallback_sku_id = ""
        fallback_official = False

        items = raw_prod.get("items") or []
        for item in items:
            sku_id = str(item.get("itemId") or "").strip()
            imgs = item.get("images") or []
            img_url = imgs[0].get("imageUrl", "") if imgs else ""
            if not best_image and img_url:
                best_image = img_url

            for seller in item.get("sellers") or []:
                offer = seller.get("commertialOffer") or {}
                raw_price = float(offer.get("Price") or 0.0)
                tax = float(offer.get("Tax") or 0.0)
                real_price = round(raw_price + tax, 2)
                raw_list = float(offer.get("ListPrice") or 0.0)
                if self.cfg.get("ignore_list_price"):
                    list_price = None
                else:
                    list_price = (
                        round(raw_list, 2)
                        if (raw_list > 0 and real_price > 0 and raw_list <= real_price * 20.0)
                        else None
                    )

                qty = int(offer.get("AvailableQuantity") or 0)
                is_avail = bool(offer.get("IsAvailable")) and qty > 0 and real_price > 0
                seller_id = str(seller.get("sellerId") or "1")
                seller_name = str(seller.get("sellerName") or self.store_name).strip()
                is_official = self._is_official(seller_id, seller_name)

                if is_avail and real_price < best_price:
                    any_available = True
                    best_price = real_price
                    best_offer = {
                        "price": real_price,
                        "list_price": list_price if (list_price and list_price >= real_price) else None,
                    }
                    best_seller_name = seller_name
                    best_seller_id = seller_id
                    best_sku_id = sku_id
                    best_is_official = is_official
                    best_qty = qty
                    best_csi = self._extract_best_csi(offer, real_price)
                    if img_url:
                        best_image = img_url
                elif fallback_price == 0.0 and real_price > 0:
                    fallback_price = real_price
                    fallback_list = list_price if (list_price and list_price >= real_price) else None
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
            stock_qty = best_qty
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

        cats = raw_prod.get("categories") or []
        category = cats[0].strip("/") if cats else fallback_category
        brand = (raw_prod.get("brand") or "").strip()

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=product_id,
            title=title,
            price=price,
            list_price=list_price,
            currency="ARS",
            in_stock=any_available,
            stock_qty=stock_qty,
            url=self._build_url(raw_prod),
            image_url=best_image,
            category=category,
            brand=brand,
            seller_name=seller_name,
            is_official_seller=is_official,
            max_csi=max_csi,
            csi_value=csi_value,
            cart_url=self._build_cart_url(sku_id_final, seller_id_final) if any_available else "",
            raw_meta={"sku_id": sku_id_final, "seller_id": seller_id_final},
        )

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        base = self.cfg["base_url"].rstrip("/")
        default_pages = int(self.cfg.get("pages_per_query", 2))
        page_size = min(int(self.cfg.get("page_size", 50)), 50)
        seen: dict[str, ProductSnapshot] = {}

        queries = self.cfg.get("queries", [])
        if fast_only:
            # Fast lane: scan lowest-price & brand-new queries (1 page each) to catch sudden bugs fast
            fast_q = [q for q in queries if q.get("order") in ("OrderByPriceASC", "OrderByReleaseDateDESC", "OrderByBestDiscountDESC")]
            queries = (fast_q or queries)[:6]

        q_sem = asyncio.Semaphore(2)

        async def fetch_one_query(query: dict[str, Any]) -> list[ProductSnapshot]:
            async with q_sem:
                pages = 1 if fast_only else int(query.get("pages", default_pages))
                fq = query.get("fq")
                ft = query.get("ft")
                order = query.get("order", "OrderByTopSaleDESC")
                label = query.get("label", "")
                local_snaps: list[ProductSnapshot] = []

                for page_idx in range(pages):
                    start = page_idx * page_size
                    end = start + page_size - 1
                    params: dict[str, Any] = {
                        "_from": start,
                        "_to": end,
                    }
                    if order:
                        params["O"] = order
                    if fq:
                        params["fq"] = fq
                    if ft:
                        params["ft"] = ft

                    url = f"{base}/api/catalog_system/pub/products/search?{urlencode(params)}"
                    try:
                        resp = await client.get(url, headers=DEFAULT_HEADERS, timeout=18.0)
                    except httpx.HTTPError:
                        break

                    if resp.status_code not in (200, 206):
                        break

                    try:
                        payload = resp.json()
                    except Exception:
                        break

                    if not isinstance(payload, list) or not payload:
                        break

                    for raw in payload:
                        snap = self._parse_product(raw, fallback_category=label)
                        if snap:
                            local_snaps.append(snap)

                    if len(payload) < page_size:
                        break
                    await asyncio.sleep(0.22)

                return local_snaps

        batches = await asyncio.gather(*(fetch_one_query(q) for q in queries))
        for batch in batches:
            for snap in batch:
                existing = seen.get(snap.external_id)
                if existing is None or (snap.in_stock and (not existing.in_stock or snap.price < existing.price)):
                    seen[snap.external_id] = snap

        return list(seen.values())

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
        parsed = urlparse(url.strip())
        base_host = urlparse(self.cfg["base_url"]).netloc.lower().replace("www.", "")
        url_host = parsed.netloc.lower().replace("www.", "")
        if not url_host or base_host not in url_host:
            return None

        # Extract VTEX slug: /p/<slug>/ (Fravega) or /<slug>/p (standard VTEX)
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
        candidate_urls: list[str] = []

        # If slug ends with a numeric ID (common on Fravega & VTEX), query by productId first
        m_id = re.search(r"-(\d{5,})$", slug)
        if m_id:
            candidate_urls.append(f"{base}/api/catalog_system/pub/products/search?fq=productId:{m_id.group(1)}")
        candidate_urls.append(f"{base}/api/catalog_system/pub/products/search/{slug}/p")

        for api_url in candidate_urls:
            try:
                resp = await client.get(api_url, headers=DEFAULT_HEADERS, timeout=15.0)
                if resp.status_code not in (200, 206):
                    continue
                data = resp.json()
                if isinstance(data, list) and data:
                    return self._parse_product(data[0])
            except Exception:
                continue

        # Fallback: full-text lookup using slug words and matching linkText
        try:
            words = " ".join(slug.split("-")[:6])
            api_ft = f"{base}/api/catalog_system/pub/products/search?{urlencode({'ft': words, '_from': 0, '_to': 9})}"
            resp = await client.get(api_ft, headers=DEFAULT_HEADERS, timeout=15.0)
            if resp.status_code in (200, 206):
                data = resp.json()
                if isinstance(data, list):
                    for item in data:
                        if (item.get("linkText") or "").strip("/").lower() == slug.lower():
                            return self._parse_product(item)
                    if data:
                        return self._parse_product(data[0])
        except Exception:
            return None
        return None

    async def check_delivery(
        self,
        client: httpx.AsyncClient,
        *,
        sku_id: str,
        seller_id: str,
        external_id: str,
        postal_code: str,
    ) -> dict[str, Any]:
        cp = re.sub(r"\D+", "", str(postal_code or ""))
        if not cp:
            return {"supported": False, "deliverable": True, "postal_code": "", "message": ""}

        base = self.cfg["base_url"].rstrip("/")

        # Resolve missing sku_id / seller_id on the fly if product came from an earlier scan
        if not sku_id and external_id:
            try:
                r = await client.get(
                    f"{base}/api/catalog_system/pub/products/search?fq=productId:{external_id}",
                    headers=DEFAULT_HEADERS,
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
                f"{base}/api/checkout/pub/orderForms/simulation",
                headers={**DEFAULT_HEADERS, "Content-Type": "application/json"},
                json={
                    "items": [{"id": str(sku_id), "quantity": 1, "seller": str(seller_id or "1")}],
                    "postalCode": cp,
                    "country": "ARG",
                },
                timeout=12.0,
            )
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
            if not items_sim:
                return {
                    "supported": True,
                    "deliverable": False,
                    "postal_code": cp,
                    "availability": "empty_checkout",
                    "message": f"Producto no disponible en checkout para CP {cp}",
                }
            item0 = items_sim[0]
            avail = str(item0.get("availability") or "").lower()
            log0 = (sim.get("logisticsInfo") or [{}])[0]
            slas = log0.get("slas") or []
            live_sell = float(item0.get("sellingPrice") or item0.get("price") or 0.0)
            live_tax = float(item0.get("tax") or 0.0)
            live_checkout_price = round((live_sell + live_tax) / 100.0, 2) if live_sell > 0 else 0.0
            promos = [
                str(b.get("name") or "").strip()
                for b in ((sim.get("ratesAndBenefitsData") or {}).get("rateAndBenefitsIdentifiers") or [])
                if b.get("name")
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

            # On Fravega, filter out generic internal branch placeholders that appear even for ghost stock
            valid_slas = slas
            if self.cfg.get("require_real_delivery_sla"):
                generic_names = {
                    "retiro en sucursal",
                    "sucursal - fravega - inmediata",
                    "sucursal - fravega - normal",
                }
                valid_slas = [
                    s for s in slas
                    if str(s.get("id") or "").strip().lower() not in generic_names
                    and str(s.get("name") or "").strip().lower() not in generic_names
                ]
                if not valid_slas:
                    return {
                        "supported": True,
                        "deliverable": False,
                        "postal_code": cp,
                        "availability": "noDeliveryForPostalCode",
                        "live_checkout_price": live_checkout_price,
                        "message": f"Sin envío disponible para CP {cp}",
                    }

            best_sla = min(valid_slas, key=lambda x: float(x.get("price") or 0.0))
            ship_ars = round(float(best_sla.get("price") or 0.0) / 100.0, 2)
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
            ship_txt = "envío gratis" if ship_ars <= 0 else f"envío ${ship_ars:,.0f}".replace(",", ".")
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
            # Fail open on transient network glitch so we don't drop a real alert
            return {"supported": False, "deliverable": True, "postal_code": cp, "message": ""}
