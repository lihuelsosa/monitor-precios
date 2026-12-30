from __future__ import annotations

import asyncio
import ipaddress
import logging
import math
import random
import re
import socket
from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..models import ProductSnapshot
from ..country import COUNTRY, LOCAL_CURRENCY

logger = logging.getLogger("monitor-precios.adapters")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": f"es-{COUNTRY.code},es;q=0.9,en;q=0.8",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}

_NON_ARS_TEXT_RE = re.compile(r"(?:u\$s|u\$d|us\$|\busd\b|\beur\b|€)", re.I)
_FIRST_NUM_RE = re.compile(r"\d[\d.,]*")
_JSON_NUM_RE = re.compile(r"^\d+(?:\.\d{1,4})?$")
_AR_THOUSANDS_RE = re.compile(r"^\d{1,3}(?:\.\d{3})+$")
_CTRL_WS_RE = re.compile(r"[\s\x00-\x1f\x7f]")

_PLACEHOLDER_INT_SET: frozenset[int] = frozenset(
    {
        999999,
        9999999,
        99999999,
        11111110,
        11111111,
        111111110,
        49000000,
        50000000,
    }
)


def is_non_ars_currency(currency_code: str = "", raw_text: str = "") -> bool:
    """Return True if currency code or raw price text indicates a non-ARS currency (e.g. USD/EUR)."""
    code = str(currency_code or "").strip().upper()
    if code and code != LOCAL_CURRENCY:
        return True
    if raw_text and _NON_ARS_TEXT_RE.search(str(raw_text)):
        return True
    return False


def is_placeholder_price(price: float) -> bool:
    """Detect non-finite, non-positive, ceiling, or sentinel/repdigit placeholder ARS prices."""
    try:
        val = float(price)
    except (TypeError, ValueError):
        return True
    if not math.isfinite(val) or val <= 0.0 or val >= 48_000_000.0:
        return True
    iv = int(round(val))
    if iv in _PLACEHOLDER_INT_SET:
        return True
    if iv >= 1_000_000 and (iv % 100_000 != 0):
        digits = str(iv).rstrip("0")
        if len(digits) >= 5 and len(set(digits)) == 1:
            return True
    return False


def normalize_list_price(price: float, list_price: float | None) -> float | None:
    """Keep list_price only if finite and strictly within (price, price * 20]."""
    if list_price is None:
        return None
    try:
        lp = float(list_price)
        p = float(price)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(p) and math.isfinite(lp)):
        return None
    if p <= 0 or lp <= p or lp > p * 20.0:
        return None
    if is_placeholder_price(lp):
        return None
    return round(lp, 2)


def parse_ar_price(raw: Any, *, is_json_numeric: bool = False) -> float:
    """Parse Argentine or JSON numeric prices safely without 10x/100x/1000x corruption."""
    if raw is None or isinstance(raw, bool):
        return 0.0
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) and val > 0.0 else 0.0

    s = str(raw).strip()
    if not s:
        return 0.0
    if is_non_ars_currency("", s):
        return 0.0

    # Replace non-breaking spaces / thin spaces inside numbers carefully before extracting token
    s_clean = s.replace("\u00a0", " ").replace("\u202f", " ")
    m = _FIRST_NUM_RE.search(s_clean)
    if not m:
        return 0.0
    tok = m.group(0).strip(".,")
    if not tok:
        return 0.0

    if is_json_numeric and _JSON_NUM_RE.match(tok):
        try:
            val = float(tok)
            return val if math.isfinite(val) and val > 0.0 else 0.0
        except ValueError:
            return 0.0

    has_dot = "." in tok
    has_comma = "," in tok
    if has_dot and has_comma:
        if tok.rfind(",") > tok.rfind("."):
            normalized = tok.replace(".", "").replace(",", ".")
        else:
            normalized = tok.replace(",", "")
    elif has_comma:
        parts = tok.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            normalized = f"{parts[0]}.{parts[1]}"
        else:
            normalized = tok.replace(",", "")
    elif has_dot:
        if _AR_THOUSANDS_RE.match(tok):
            normalized = tok.replace(".", "")
        else:
            parts = tok.split(".")
            if len(parts) > 2:
                normalized = tok.replace(".", "")
            else:
                normalized = tok
    else:
        normalized = tok

    try:
        val = float(normalized)
    except ValueError:
        return 0.0
    return val if math.isfinite(val) and val > 0.0 else 0.0


def _is_private_or_reserved_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def sanitize_http_url(url: str, *, reject_private: bool = False) -> str:
    """Validate and return an HTTP(S) URL, or '' if invalid/unsafe."""
    raw = str(url or "").strip()
    if not raw or _CTRL_WS_RE.search(raw):
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return ""
    if reject_private:
        if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
            return ""
        try:
            ip_obj = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            ip_obj = None
        if ip_obj is not None and _is_private_or_reserved_ip(ip_obj):
            return ""
    return raw


def is_safe_public_url(url: str) -> bool:
    """Strict SSRF guard checking scheme, host literals, and DNS resolution."""
    clean = sanitize_http_url(url, reject_private=True)
    if not clean:
        return False
    host = (urlsplit(clean).hostname or "").strip().lower().strip("[]")
    try:
        ipaddress.ip_address(host)
        return True  # already verified public by sanitize_http_url
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return True  # let HTTP client fail normally if DNS temporarily unreachable
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        try:
            ip_obj = ipaddress.ip_address(sockaddr[0])
            if _is_private_or_reserved_ip(ip_obj):
                return False
        except ValueError:
            return False
    return True


def is_valid_store_host(url: str, base_host: str) -> bool:
    """Return True iff url is a safe public HTTP(S) URL whose hostname matches base_host or a subdomain."""
    clean = sanitize_http_url(url, reject_private=True)
    if not clean:
        return False
    target_host = (urlsplit(clean).hostname or "").strip().lower().removeprefix("www.")
    expected = str(base_host or "").strip().lower().removeprefix("www.").strip(".")
    if not target_host or not expected:
        return False
    return target_host == expected or target_host.endswith("." + expected)


def select_rotating_queries(
    queries: list[dict[str, Any]],
    limit: int,
    cursor: int,
) -> tuple[list[dict[str, Any]], int]:
    """Round-robin slice of fast queries so no category is permanently starved."""
    n = len(queries)
    if n == 0 or limit <= 0:
        return [], 0
    if n <= limit:
        return list(queries), 0
    start = cursor % n
    selected = [queries[(start + i) % n] for i in range(limit)]
    return selected, (start + limit) % n


def dedupe_snapshots(existing: ProductSnapshot | None, candidate: ProductSnapshot) -> ProductSnapshot:
    """Prefer in-stock over OOS, then lower price."""
    if existing is None:
        return candidate
    if candidate.in_stock and not existing.in_stock:
        return candidate
    if existing.in_stock and not candidate.in_stock:
        return existing
    if candidate.price < existing.price:
        return candidate
    if candidate.price == existing.price and candidate.is_official_seller and not existing.is_official_seller:
        return candidate
    return existing


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        secs = float(value.strip())
        if math.isfinite(secs) and secs >= 0:
            return min(15.0, secs)
    except ValueError:
        pass
    return None


async def polite_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    retries: int = 2,
    base_delay: float = 0.6,
    **kwargs: Any,
) -> httpx.Response:
    """HTTP request with bounded retries, Retry-After support, and jittered exponential backoff."""
    last_exc: Exception | None = None
    last_resp: httpx.Response | None = None
    attempts = max(1, retries + 1)
    for attempt in range(attempts):
        try:
            resp = await client.request(method, url, **kwargs)
            last_resp = resp
            if resp.status_code in (429, 502, 503, 504) and attempt + 1 < attempts:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                delay = (
                    retry_after
                    if retry_after is not None
                    else min(15.0, base_delay * (2 ** attempt)) * random.uniform(0.75, 1.25)
                )
                await asyncio.sleep(delay)
                continue
            return resp
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                delay = min(10.0, base_delay * (2 ** attempt)) * random.uniform(0.75, 1.25)
                await asyncio.sleep(delay)
                continue
            raise
    if last_resp is not None:
        return last_resp
    assert last_exc is not None
    raise last_exc


class StoreAdapter(ABC):
    def __init__(self, store_cfg: dict[str, Any]) -> None:
        self.cfg = store_cfg
        self.store_id: str = store_cfg["id"]
        self.store_name: str = store_cfg["name"]
        self._fast_cursor: int = 0

    @abstractmethod
    async def fetch_products(
        self,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        *,
        fast_only: bool = False,
    ) -> list[ProductSnapshot]:
        raise NotImplementedError

    async def fetch_single_url(
        self, client: httpx.AsyncClient, url: str, settings: dict[str, Any]
    ) -> ProductSnapshot | None:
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
        """Verify if product is actually buyable / deliverable. Default: supported=False."""
        return {"supported": False, "deliverable": True, "postal_code": postal_code, "message": ""}
