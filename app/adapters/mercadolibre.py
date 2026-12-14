from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import secrets
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..models import ProductSnapshot
from .base import DEFAULT_HEADERS, StoreAdapter


def generate_pkce_pair() -> tuple[str, str]:
    """Generate (code_verifier, S256 code_challenge) for OAuth 2.0 PKCE."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_ml_auth_url(
    client_id: str, redirect_uri: str, code_challenge: str | None = None
) -> str:
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri.strip(),
    }
    if code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    return f"https://auth.mercadolibre.com.ar/authorization?{urlencode(params)}"


def extract_auth_code(raw_input: str) -> str:
    """Accept either a raw TG-... code or the full redirected URL containing ?code=TG-..."""
    s = (raw_input or "").strip()
    if "code=" in s:
        parsed = urlparse(s)
        qs = parse_qs(parsed.query)
        if qs.get("code"):
            return qs["code"][0].strip()
        m = re.search(r"code=([^&\s]+)", s)
        if m:
            return m.group(1).strip()
    return s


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
        ("site_search", "https://api.mercadolibre.com/sites/MLA/search?category=MLA1055&limit=2"),
        ("highlights", "https://api.mercadolibre.com/highlights/MLA/category/MLA1055"),
        ("catalog_products", "https://api.mercadolibre.com/products/search?site_id=MLA&status=active&q=samsung&limit=2"),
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
    """Official Mercado Libre API adapter with OAuth token auto-refresh and multi-endpoint support."""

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
                    return new_access
        except Exception:
            pass
        return None

    def _parse_item(self, item: dict[str, Any], category_label: str = "") -> ProductSnapshot | None:
        item_id = str(item.get("id") or "").strip()
        title = (item.get("title") or "").strip()
        price = float(item.get("price") or 0.0)
        if not item_id or not title or price <= 0:
            return None

        orig = item.get("original_price")
        list_price = float(orig) if orig and float(orig) > price else None
        qty = int(item.get("available_quantity") or 0)
        status = str(item.get("status") or "active")
        in_stock = qty > 0 and status == "active"

        seller = item.get("seller") or {}
        seller_name = str(seller.get("nickname") or "Mercado Libre").strip()
        official_store_id = item.get("official_store_id")

        thumb = str(item.get("thumbnail") or "").replace("http://", "https://")
        permalink = str(item.get("permalink") or f"https://articulo.mercadolibre.com.ar/{item_id}")

        # Installments (CSI) if present on search result
        inst = item.get("installments") or {}
        max_csi = 0
        csi_val = 0.0
        if inst and float(inst.get("rate") or 1.0) == 0.0 and int(inst.get("quantity") or 0) >= 2:
            max_csi = int(inst["quantity"])
            csi_val = round(float(inst.get("amount") or 0.0), 2)

        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=item_id,
            title=title,
            price=round(price, 2),
            list_price=round(list_price, 2) if list_price else None,
            currency=str(item.get("currency_id") or "ARS"),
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
        buy_box = prod.get("buy_box_winner") or {}
        price = float(buy_box.get("price") or 0.0)
        pid = str(prod.get("id") or "").strip()
        title = str(prod.get("name") or "").strip()
        if not pid or not title or price <= 0:
            return None
        orig = buy_box.get("original_price")
        list_price = float(orig) if orig and float(orig) > price else None
        pics = prod.get("pictures") or []
        thumb = str(pics[0].get("url") or "").replace("http://", "https://") if pics else ""
        item_id = str(buy_box.get("item_id") or pid)
        url = f"https://www.mercadolibre.com.ar/p/{pid}"
        return ProductSnapshot(
            store_id=self.store_id,
            store_name=self.store_name,
            external_id=item_id,
            title=title,
            price=round(price, 2),
            list_price=round(list_price, 2) if list_price else None,
            currency=str(buy_box.get("currency_id") or "ARS"),
            in_stock=True,
            url=url,
            image_url=thumb,
            category=category_label,
            seller_name="Mercado Libre Catálogo",
            is_official_seller=buy_box.get("official_store_id") is not None,
        )

    async def _fetch_highlights_fallback(
        self, client: httpx.AsyncClient, headers: dict[str, str], category_id: str, label: str
    ) -> list[ProductSnapshot]:
        """Fallback when PolicyAgent blocks /sites/MLA/search: use official Highlights + Items/Products."""
        r = await client.get(f"{self.API_BASE}/highlights/MLA/category/{category_id}", headers=headers, timeout=15.0)
        if r.status_code != 200:
            return []
        content = r.json().get("content") or []
        item_ids = [c["id"] for c in content if c.get("type") == "ITEM"][:20]
        prod_ids = [c["id"] for c in content if c.get("type") == "PRODUCT"][:15]
        snaps: list[ProductSnapshot] = []

        if item_ids:
            ri = await client.get(
                f"{self.API_BASE}/items",
                params={"ids": ",".join(item_ids)},
                headers=headers,
                timeout=15.0,
            )
            if ri.status_code == 200:
                for entry in ri.json():
                    if entry.get("code") == 200 and isinstance(entry.get("body"), dict):
                        s = self._parse_item(entry["body"], category_label=label)
                        if s:
                            snaps.append(s)

        for pid in prod_ids:
            rp = await client.get(f"{self.API_BASE}/products/{pid}", headers=headers, timeout=12.0)
            if rp.status_code == 200:
                s = self._parse_catalog_product(rp.json(), category_label=label)
                if s:
                    snaps.append(s)
            await asyncio.sleep(0.12)
        return snaps

    async def fetch_products(
        self, client: httpx.AsyncClient, settings: dict[str, Any]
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

        for query in self.cfg.get("queries", []):
            cat_id = query["category"]
            label = query.get("label", "")

            if not search_blocked:
                params: dict[str, Any] = {
                    "category": cat_id,
                    "limit": int(query.get("limit", 50)),
                    "condition": "new",
                }
                url = f"{self.API_BASE}/sites/MLA/search"
                resp = await client.get(url, params=params, headers=headers, timeout=15.0)
                if resp.status_code == 401:
                    new_tok = await self._refresh_token_if_possible(client, settings)
                    if new_tok:
                        headers["Authorization"] = f"Bearer {new_tok}"
                        resp = await client.get(url, params=params, headers=headers, timeout=15.0)

                if resp.status_code == 200:
                    for item in resp.json().get("results") or []:
                        snap = self._parse_item(item, category_label=label)
                        if snap:
                            seen[snap.external_id] = snap
                    await asyncio.sleep(0.25)
                    continue
                if resp.status_code == 403:
                    search_blocked = True
                else:
                    raise RuntimeError(f"Mercado Libre API devolvió HTTP {resp.status_code}")

            # Fallback via official Highlights + Products/Items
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
        if "mercadolibre" not in url.lower() and not url.upper().startswith("MLA"):
            return None
        token = (settings.get("ml_access_token") or "").strip()
        if not token:
            return None
        headers = {**DEFAULT_HEADERS, "Authorization": f"Bearer {token}"}

        # Support catalog product URLs (/p/MLA123456)
        m_prod = re.search(r"/p/(MLA\d+)", url, re.I)
        if m_prod:
            rp = await client.get(f"{self.API_BASE}/products/{m_prod.group(1).upper()}", headers=headers, timeout=15.0)
            if rp.status_code == 200:
                return self._parse_catalog_product(rp.json())

        # Standard item listing URL (/MLA-1234567890-...)
        m = re.search(r"(MLA-?\d+)", url.upper())
        if not m:
            return None
        item_id = m.group(1).replace("-", "")
        resp = await client.get(f"{self.API_BASE}/items/{item_id}", headers=headers, timeout=15.0)
        if resp.status_code == 200:
            return self._parse_item(resp.json())
        # Fallback try as catalog product ID
        rp = await client.get(f"{self.API_BASE}/products/{item_id}", headers=headers, timeout=15.0)
        if rp.status_code == 200:
            return self._parse_catalog_product(rp.json())
        return None
