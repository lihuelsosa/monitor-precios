from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import secrets
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from ..country import COUNTRY, LOCAL_CURRENCY
from ..models import ProductSnapshot

_SITE = COUNTRY.ml_site
_DOMAIN = COUNTRY.ml_domain
from .base import (
    DEFAULT_HEADERS,
    StoreAdapter,
    is_non_ars_currency,
    is_placeholder_price,
    is_valid_store_host,
    normalize_list_price,
    polite_request,
    sanitize_http_url,
    select_rotating_queries,
)

logger = logging.getLogger("monitor-precios.mercadolibre")


def generate_pkce_pair() -> tuple[str, str]:
    """Generate (code_verifier, S256 code_challenge) for OAuth 2.0 PKCE."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_ml_auth_url(
    client_id: str,
    redirect_uri: str,
    code_challenge: str | None = None,
    state: str | None = None,
) -> str:
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri.strip(),
    }
    if code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    if state:
        params["state"] = state
    return f"https://auth.{_DOMAIN}/authorization?{urlencode(params)}"


def extract_auth_code(raw_input: str) -> str:
    """Accept either a raw TG-... code or the full redirected URL containing ?code=TG-..."""
    s = (raw_input or "").strip()
    if "code=" in s:
        parsed = urlsplit(s)
        qs = parse_qs(parsed.query)
        if qs.get("code"):
            return qs["code"][0].strip()
        m = re.search(r"code=([^&\s]+)", s)
        if m:
            return m.group(1).strip()
    return s


def extract_auth_state(raw_input: str) -> str:
    s = (raw_input or "").strip()
    if "state=" in s:
        parsed = urlsplit(s)
        qs = parse_qs(parsed.query)
        if qs.get("state"):
            return qs["state"][0].strip()
    return ""


async def exchange_ml_code(
    client: httpx.AsyncClient,
    *,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code: str,
    code_verifier: str | None = None,
) -> dict[str, Any]:
    data: dict[str, str] = {
        "grant_type": "authorization_code",
        "client_id": client_id.strip(),
        "client_secret": client_secret.strip(),
        "code": extract_auth_code(code),
        "redirect_uri": redirect_uri.strip(),
    }
    if code_verifier:
        data["code_verifier"] = code_verifier

    resp = await client.post(
        "https://api.mercadolibre.com/oauth/token",
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        data=data,
        timeout=15.0,
    )
    payload = resp.json() if resp.content else {}
    if resp.status_code != 200:
        msg = payload.get("message") or payload.get("error_description") or payload.get("error") or f"HTTP {resp.status_code}"
        raise RuntimeError(f"Error al canjear código: {msg}")
    return payload


async def diagnose_ml_token(client: httpx.AsyncClient, access_token: str) -> dict[str, Any]:
    """Test which official Mercado Libre API endpoints are authorized for this token."""
    headers = {**DEFAULT_HEADERS, "Authorization": f"Bearer {access_token.strip()}"}
    checks: dict[str, Any] = {}
    endpoints = [
        ("users_me", "https://api.mercadolibre.com/users/me"),
        ("site_search", f"https://api.mercadolibre.com/sites/{_SITE}/search?q=samsung&limit=2"),
        ("highlights", f"https://api.mercadolibre.com/highlights/{_SITE}/category/{_SITE}1055"),
        ("catalog_products", f"https://api.mercadolibre.com/products/search?site_id={_SITE}&status=active&q=samsung&limit=2"),
    ]
    for name, url in endpoints:
        try:
            r = await client.get(url, headers=headers, timeout=12.0)
            info: dict[str, Any] = {"status": r.status_code, "ok": r.status_code == 200}
            if r.status_code == 200:
                j = r.json()
                if name == "users_me":
                    info["nickname"] = j.get("nickname")
                    info["user_id"] = j.get("id")
                elif name == "site_search":
                    info["count"] = len(j.get("results") or [])
                elif name == "highlights":
                    info["count"] = len(j.get("content") or [])
                elif name == "catalog_products":
                    info["count"] = len(j.get("results") or [])
            else:
                try:
                    j = r.json()
                    info["detail"] = j.get("message") or j.get("error") or ""
                except Exception:
                    info["detail"] = r.text[:120]
            checks[name] = info
        except Exception as exc:
            checks[name] = {"status": 0, "ok": False, "detail": str(exc)[:120]}
    return checks


class MercadoLibreAdapter(StoreAdapter):
    """Official Mercado Libre API adapter with OAuth token auto-refresh, ARS guard, CSI fix, and pagination."""

    API_BASE = "https://api.mercadolibre.com"

    async def _refresh_token_if_possible(
        self, client: httpx.AsyncClient, settings: dict[str, Any]
    ) -> str | None:
        cid = (settings.get("ml_client_id") or "").strip()
        csec = (settings.get("ml_client_secret") or "").strip()
        rtok = (settings.get("ml_refresh_token") or "").strip()
        if not (cid and csec and rtok):
            return None
        try:
            resp = await client.post(
                f"{self.API_BASE}/oauth/token",
                headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
                data={
                    "grant_type": "refresh_token",
                    "client_id": cid,
                    "client_secret": csec,
                    "refresh_token": rtok,
                },
                timeout=15.0,
            )
            if resp.status_code == 200:
                payload = resp.json()
                new_access = payload.get("access_token")
                if new_access:
                    settings["ml_access_token"] = new_access
                    if payload.get("refresh_token"):
                        settings["ml_refresh_token"] = payload["refresh_token"]
                    cb = settings.get("_on_ml_token_refresh")
                    if callable(cb):
                        try:
                            cb(settings["ml_access_token"], settings["ml_refresh_token"])
                        except Exception:
                            pass
                    return new_access
        except Exception as exc:
            logger.warning("ML token refresh failed: %s", type(exc).__name__)
        return None

    @staticmethod
    def _safe_float(val: Any) -> float:
        try:
            return float(val or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def _parse_item(self, item: dict[str, Any], category_label: str = "") -> ProductSnapshot | None:
        if not isinstance(item, dict):
            return None
        item_id = str(item.get("id") or "").strip()
        title = (item.get("title") or "").strip()
        currency = str(item.get("currency_id") or LOCAL_CURRENCY).strip().upper()
        if is_non_ars_currency(currency, title):
            return None
        price = self._safe_float(item.get("price"))
        if not item_id or not title or is_placeholder_price(price):
            return None

        orig = self._safe_float(item.get("original_price"))
        list_price = normalize_list_price(price, orig if orig > 0 else None)
        try:
            qty = int(item.get("available_quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        status = str(item.get("status") or "active")
        in_stock = qty > 0 and status == "active"

        seller = item.get("seller") or {}
        seller_name = str(seller.get("nickname") or "Mercado Libre").strip()
        official_store_id = item.get("official_store_id")

        thumb = sanitize_http_url(str(item.get("thumbnail") or "").replace("http://", "https://"))
        permalink = sanitize_http_url(str(item.get("permalink") or f"https://articulo.{_DOMAIN}/{item_id}"))
        if not permalink:
            return None

        # Fixed CSI check: 0.0 is falsy in Python! Must check `raw_rate is not None`.
        inst = item.get("installments") or {}
        max_csi = 0
        csi_val = 0.0
        if isinstance(inst, dict) and inst.get("rate") is not None:
            try:
                raw_rate = float(inst["rate"])
                iqty = int(inst.get("quantity") or 0)
                iamt = float(inst.get("amount") or 0.0)
                if raw_rate == 0.0 and iqty >= 2 and iamt > 0 and (iqty * iamt) <= price * 1.03:
                    max_csi = iqty
                    csi_val = round(iamt, 2)
            except (TypeError, ValueError):
                pass

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=item_id,
            title=title,
            price=round(price, 2),
            list_price=list_price,
            currency=LOCAL_CURRENCY,
            in_stock=in_stock,
            stock_qty=qty,
            url=permalink,
            image_url=thumb,
            category=category_label or str(item.get("category_id") or ""),
            brand="",
            seller_name=seller_name,
            is_official_seller=official_store_id is not None,
            max_csi=max_csi,
            csi_value=csi_val,
        )

    def _parse_catalog_product(self, prod: dict[str, Any], category_label: str = "") -> ProductSnapshot | None:
        if not isinstance(prod, dict):
            return None
        buy_box = prod.get("buy_box_winner") or {}
        currency = str(buy_box.get("currency_id") or LOCAL_CURRENCY).strip().upper()
        if is_non_ars_currency(currency):
            return None
        price = self._safe_float(buy_box.get("price"))
        pid = str(prod.get("id") or "").strip()
        title = str(prod.get("name") or "").strip()
        if not pid or not title or is_placeholder_price(price):
            return None
        orig = self._safe_float(buy_box.get("original_price"))
        list_price = normalize_list_price(price, orig if orig > 0 else None)
        pics = prod.get("pictures") or []
        thumb = sanitize_http_url(str(pics[0].get("url") or "").replace("http://", "https://")) if pics and isinstance(pics[0], dict) else ""
        # Stable external_id keyed by catalog product id so buy-box seller rotation preserves history!
        url = f"https://www.{_DOMAIN}/p/{pid}"
        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=pid,
            title=title,
            price=round(price, 2),
            list_price=list_price,
            currency=LOCAL_CURRENCY,
            in_stock=bool(buy_box),
            url=url,
            image_url=thumb,
            category=category_label,
            seller_name="Mercado Libre Catálogo",
            is_official_seller=buy_box.get("official_store_id") is not None,
        )

    async def _fetch_highlights_fallback(
        self, client: httpx.AsyncClient, headers: dict[str, str], category_id: str, label: str
    ) -> list[ProductSnapshot]:
        r = await polite_request(
            client, "GET", f"{self.API_BASE}/highlights/{_SITE}/category/{category_id}",
            headers=headers, retries=1, timeout=15.0,
        )
        if r.status_code != 200:
            return []
        content = r.json().get("content") or []
        item_ids = [c["id"] for c in content if c.get("type") == "ITEM"][:20]
        prod_ids = [c["id"] for c in content if c.get("type") == "PRODUCT"][:15]
        snaps: list[ProductSnapshot] = []

        if item_ids:
            ri = await polite_request(
                client, "GET", f"{self.API_BASE}/items",
                params={"ids": ",".join(item_ids)}, headers=headers, retries=1, timeout=15.0,
            )
            if ri.status_code == 200:
                for entry in ri.json():
                    if entry.get("code") == 200 and isinstance(entry.get("body"), dict):
                        s = self._parse_item(entry["body"], category_label=label)
                        if s:
                            snaps.append(s)

        for pid in prod_ids:
            rp = await polite_request(
                client, "GET", f"{self.API_BASE}/products/{pid}",
                headers=headers, retries=1, timeout=12.0,
            )
            if rp.status_code == 200:
                s = self._parse_catalog_product(rp.json(), category_label=label)
                if s:
                    snaps.append(s)
            await asyncio.sleep(0.12)
        return snaps

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any], *, fast_only: bool = False
    ) -> list[ProductSnapshot]:
        token = (settings.get("ml_access_token") or "").strip()
        if not token:
            token = await self._refresh_token_if_possible(client, settings) or ""
        if not token:
            raise RuntimeError(
                "Mercado Libre requiere un token OAuth oficial (usá el asistente en Tiendas y Config)."
            )

        headers = {**DEFAULT_HEADERS, "Authorization": f"Bearer {token}"}
        seen: dict[str, ProductSnapshot] = {}
        search_blocked = False

        all_queries = self.cfg.get("queries", [])
        if fast_only:
            queries, self._fast_cursor = select_rotating_queries(all_queries, 4, self._fast_cursor)
        else:
            queries = all_queries

        for query in queries:
            cat_id = query["category"]
            label = query.get("label", "")
            limit = min(int(query.get("limit", 50)), 50)
            pages = 1 if fast_only else int(query.get("pages", 2))

            if not search_blocked:
                hit_ok = False
                for page_idx in range(pages):
                    params: dict[str, Any] = {
                        "category": cat_id,
                        "limit": limit,
                        "offset": page_idx * limit,
                        "condition": "new",
                    }
                    if page_idx >= 1:
                        params["sort"] = "price_asc"
                    url = f"{self.API_BASE}/sites/{_SITE}/search"
                    try:
                        resp = await polite_request(client, "GET", url, params=params, headers=headers, retries=2, timeout=15.0)
                    except httpx.HTTPError as exc:
                        logger.warning("ML search error (%s): %s", cat_id, exc)
                        break
                    if resp.status_code == 401:
                        new_tok = await self._refresh_token_if_possible(client, settings)
                        if new_tok:
                            headers["Authorization"] = f"Bearer {new_tok}"
                            resp = await polite_request(client, "GET", url, params=params, headers=headers, retries=1, timeout=15.0)

                    if resp.status_code == 200:
                        hit_ok = True
                        results = resp.json().get("results") or []
                        for item in results:
                            snap = self._parse_item(item, category_label=label)
                            if snap:
                                seen[snap.external_id] = snap
                        if len(results) < limit:
                            break
                        await asyncio.sleep(0.25)
                        continue
                    if resp.status_code == 403:
                        search_blocked = True
                        break
                    logger.warning("ML API HTTP %s for %s", resp.status_code, cat_id)
                    break
                if hit_ok and not search_blocked:
                    continue

            fb_snaps = await self._fetch_highlights_fallback(client, headers, cat_id, label)
            for snap in fb_snaps:
                seen[snap.external_id] = snap
            await asyncio.sleep(0.25)

        if not seen and search_blocked:
            raise RuntimeError(
                "Mercado Libre bloqueó /search y /highlights con 403 PolicyAgent para esta app (verificá permisos en DevCenter)."
            )

        return list(seen.values())

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
        raw_url = (url or "").strip()
        if not raw_url.upper().startswith(_SITE) and not is_valid_store_host(raw_url, _DOMAIN):
            return None
        token = (settings.get("ml_access_token") or "").strip()
        if not token:
            token = await self._refresh_token_if_possible(client, settings) or ""
        if not token:
            return None
        headers = {**DEFAULT_HEADERS, "Authorization": f"Bearer {token}"}

        async def _get(target_url: str) -> httpx.Response:
            nonlocal headers
            r = await polite_request(client, "GET", target_url, headers=headers, retries=1, timeout=15.0)
            if r.status_code == 401:
                new_tok = await self._refresh_token_if_possible(client, settings)
                if new_tok:
                    headers["Authorization"] = f"Bearer {new_tok}"
                    r = await polite_request(client, "GET", target_url, headers=headers, retries=1, timeout=15.0)
            return r

        try:
            m_prod = re.search(rf"/p/({_SITE}\d+)", raw_url, re.I)
            if m_prod:
                rp = await _get(f"{self.API_BASE}/products/{m_prod.group(1).upper()}")
                if rp.status_code == 200:
                    return self._parse_catalog_product(rp.json())

            m = re.search(rf"({_SITE}-?\d+)", raw_url.upper())
            if not m:
                return None
            item_id = m.group(1).replace("-", "")
            resp = await _get(f"{self.API_BASE}/items/{item_id}")
            if resp.status_code == 200:
                return self._parse_item(resp.json())
            rp = await _get(f"{self.API_BASE}/products/{item_id}")
            if rp.status_code == 200:
                return self._parse_catalog_product(rp.json())
        except Exception as exc:
            logger.debug("ML fetch_single_url error: %s", exc)
        return None
