from __future__ import annotations

import re
import unicodedata
from typing import Any

from .analytics import classify_error_forensics, classify_liquidity
from .market import ACCESSORY_WORDS, build_signature
from .models import AlertCandidate, ProductSnapshot
from .stores_catalog import DEFAULT_ACCESSORY_KEYWORDS, DEFAULT_NOISE_KEYWORDS

# Ultra-conservative ARS floors ONLY for unmistakable missing-zero mistakes (e.g. $1.500 TV or $9.999 PS5)
_HIGH_TICKET_FLOORS: list[tuple[str, float, float, str]] = [
    # (class, floor_ars, typical_ref_ars, label)
    ("tv", 25000.0, 480000.0, "Smart TV 43\"+"),
    ("notebook", 35000.0, 650000.0, "Notebook"),
    ("console", 45000.0, 1100000.0, "Consola"),
    ("gpu", 35000.0, 650000.0, "Placa de Video RTX/RX"),
    ("ac", 45000.0, 850000.0, "Aire Acondicionado"),
    ("fridge", 45000.0, 850000.0, "Heladera"),
]

_LARGE_TV_RE = re.compile(r"\b(43|50|55|58|60|65|70|75|77|83|85|98)\b")
_FLAGSHIP_PHONE_RE = re.compile(
    r"\b(iphone\s*1[3-7]|galaxy\s*s2[3-6]|galaxy\s*z\s*(fold|flip)|galaxy\s*a(35|36|55|56|57)|motorola\s*edge|razr\s*[4-6]0)\b"
)
_MID_GPU_RE = re.compile(r"\b(rtx\s*[3-5]0[5-9]0|rx\s*[6-9][6-9]00)\b")


def normalize_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def is_noise_product(snap: ProductSnapshot, exclude_accessories: bool = True) -> bool:
    title_norm = normalize_text(snap.title)
    if not title_norm or snap.price <= 0:
        return True
    padded = f" {title_norm} "
    for kw in DEFAULT_NOISE_KEYWORDS:
        if kw in padded or kw in title_norm:
            return True
    if exclude_accessories:
        for kw in DEFAULT_ACCESSORY_KEYWORDS:
            if kw in title_norm:
                return True
    return False


def _compute_score(alert_type: str, drop_pct: float, is_official: bool) -> int:
    base = {
        "digit_error": 76,
        "price_error": 72,
        "watchlist_hit": 70,
        "market_outlier": 64,
        "historical_drop": 54,
        "list_discount": 38,
    }.get(alert_type, 45)
    bonus = min(22, int(drop_pct * 0.28)) + (6 if is_official else 0)
    return max(10, min(99, base + bonus))


def _make_candidate(
    snap: ProductSnapshot,
    *,
    alert_type: str,
    severity: str,
    reference_price: float,
    drop_pct: float,
    reason: str,
    usd_rate: float = 1665.0,
    rule_id: int | None = None,
) -> AlertCandidate:
    forensics = classify_error_forensics(snap.price, reference_price, usd_rate=usd_rate)
    liq = classify_liquidity(snap.title)
    return AlertCandidate(
        product_key=snap.product_key,
        store_id=snap.store_id,
        store_name=snap.store_name,
        title=snap.title,
        url=snap.url,
        image_url=snap.image_url,
        seller_name=snap.seller_name,
        is_official_seller=snap.is_official_seller,
        alert_type=alert_type,
        severity=severity,
        price=snap.price,
        reference_price=reference_price,
        drop_pct=drop_pct,
        reason=reason,
        score=_compute_score(alert_type, drop_pct, snap.is_official_seller),
        max_csi=snap.max_csi,
        csi_value=snap.csi_value,
        cart_url=snap.cart_url,
        error_tag=forensics["tag"],
        liquidity=liq,
        margin_ars=forensics["margin_ars"],
        stock_qty=snap.stock_qty,
        rule_id=rule_id,
    )


def _check_digit_error(snap: ProductSnapshot, settings: dict[str, Any]) -> AlertCandidate | None:
    if not settings.get("digit_error_enabled", False):
        return None
    if not snap.is_official_seller:
        return None

    title_norm = normalize_text(snap.title)
    words = set(re.findall(r"[a-z0-9]+", title_norm))
    if words & ACCESSORY_WORDS:
        return None
    if words & {"retro", "mini", "juguete", "portatil", "manual", "libro", "revista", "poster", "caja", "vacia"}:
        return None

    sig = build_signature(snap.title, snap.brand, snap.category)
    if sig.is_accessory:
        return None

    if sig.product_class == "phone" and _FLAGSHIP_PHONE_RE.search(title_norm) and snap.price < 25000.0:
        ref = snap.list_price if (snap.list_price and snap.list_price > snap.price * 2) else 650000.0
        drop = round((1.0 - snap.price / ref) * 100.0, 1)
        return _make_candidate(
            snap,
            alert_type="digit_error",
            severity="critical",
            reference_price=ref,
            drop_pct=drop,
            reason="Precio anormalmente bajo para Smartphone gama media/alta (posible falta de ceros)",
        )

    for pclass, floor_ars, typical_ref, label in _HIGH_TICKET_FLOORS:
        if sig.product_class != pclass:
            continue
        if pclass == "tv" and not _LARGE_TV_RE.search(title_norm):
            continue
        if pclass == "gpu" and not _MID_GPU_RE.search(title_norm):
            continue
        if snap.price < floor_ars:
            ref = snap.list_price if (snap.list_price and snap.list_price > snap.price * 2) else typical_ref
            drop = round((1.0 - snap.price / ref) * 100.0, 1)
            return _make_candidate(
                snap,
                alert_type="digit_error",
                severity="critical",
                reference_price=ref,
                drop_pct=drop,
                reason=f"Precio anormalmente bajo para {label} (posible falta de ceros)",
            )
    return None


def _rule_matches_product(rule: dict[str, Any], snap: ProductSnapshot) -> bool:
    if not rule.get("enabled"):
        return False
    rule_store = (rule.get("store_id") or "").strip().lower()
    if rule_store and rule_store != snap.store_id.lower():
        return False

    rule_type = rule.get("rule_type", "keyword")
    if rule_type == "url":
        target_url = (rule.get("target_url") or "").strip().lower().rstrip("/")
        if not target_url:
            return False
        snap_url = (snap.url or "").strip().lower().rstrip("/")
        if target_url == snap_url or target_url in snap_url or snap_url in target_url:
            return True
        if snap.external_id and snap.external_id.lower() in target_url:
            return True
        return False

    keyword = normalize_text(rule.get("keyword") or "")
    if not keyword:
        return False
    haystack = normalize_text(f"{snap.title} {snap.brand} {snap.category}")
    phrases = [p.strip() for p in keyword.split(",") if p.strip()]
    matched_any = False
    for phrase in phrases:
        tokens = [t for t in phrase.split() if t]
        if tokens and all(tok in haystack for tok in tokens):
            matched_any = True
            break
    if not matched_any:
        return False

    excludes = [normalize_text(x) for x in (rule.get("exclude_keywords") or "").split(",") if x.strip()]
    for ex in excludes:
        if ex and ex in haystack:
            return False
    return True


def evaluate_snapshot(
    snap: ProductSnapshot,
    prev_record: dict[str, Any] | None,
    updated_record: dict[str, Any],
    settings: dict[str, Any],
    watch_rules: list[dict[str, Any]],
    *,
    usd_rate: float = 1665.0,
) -> list[AlertCandidate]:
    """Evaluate a live product snapshot and return any alert candidates triggered."""
    if not snap.in_stock or snap.price <= 0:
        return []

    exclude_accessories = bool(settings.get("exclude_accessories", True))
    is_noise = is_noise_product(snap, exclude_accessories=exclude_accessories)
    candidates: list[AlertCandidate] = []

    # 1. Watchlist rules (supports both ARS and auto-adjusting USD targets!)
    if not is_noise_product(snap, exclude_accessories=False):
        for rule in watch_rules:
            if not _rule_matches_product(rule, snap):
                continue
            max_price = rule.get("max_price")
            max_price_usd = rule.get("max_price_usd")
            min_drop_pct = float(rule.get("min_drop_pct") or 25.0)

            effective_max_ars: float | None = None
            target_desc = ""
            if max_price is not None and float(max_price) > 0:
                effective_max_ars = float(max_price)
                target_desc = f"${effective_max_ars:,.0f}".replace(",", ".")
            if max_price_usd is not None and float(max_price_usd) > 0 and usd_rate > 0:
                usd_cap_ars = round(float(max_price_usd) * usd_rate, 2)
                if effective_max_ars is None or usd_cap_ars < effective_max_ars:
                    effective_max_ars = usd_cap_ars
                    target_desc = f"US$ {float(max_price_usd):,.0f} (${usd_cap_ars:,.0f})".replace(",", ".")

            if effective_max_ars is not None and snap.price <= effective_max_ars:
                ref = effective_max_ars
                pct = round((1.0 - snap.price / ref) * 100.0, 1) if ref > snap.price else 0.0
                candidates.append(
                    _make_candidate(
                        snap,
                        alert_type="watchlist_hit",
                        severity="critical",
                        reference_price=ref,
                        drop_pct=pct,
                        reason=f"Regla '{rule['name']}': debajo del objetivo de {target_desc}",
                        usd_rate=usd_rate,
                        rule_id=int(rule["id"]),
                    )
                )
                break

            if rule.get("rule_type") == "url" and prev_record is not None:
                prev_price = float(prev_record["current_price"])
                if prev_price > snap.price > 0:
                    drop = round((1.0 - snap.price / prev_price) * 100.0, 1)
                    if drop >= min_drop_pct:
                        candidates.append(
                            _make_candidate(
                                snap,
                                alert_type="watchlist_hit",
                                severity="critical" if drop >= 50 else "high",
                                reference_price=prev_price,
                                drop_pct=drop,
                                reason=f"Seguimiento '{rule['name']}': bajó {drop:.0f}% desde el último escaneo",
                                usd_rate=usd_rate,
                                rule_id=int(rule["id"]),
                            )
                        )
                        break

    if is_noise:
        return candidates

    # Profile filters (e.g., Arbitrage mode only alerts on high-liquidity tech with >= min_margin_ars)
    only_high_liq = bool(settings.get("only_high_liquidity_alerts", False))
    min_margin = float(settings.get("min_margin_ars", 0.0))
    if only_high_liq and classify_liquidity(snap.title) != "alta":
        return candidates

    # 2. Missing-zeros / impossibly low price detector (disabled by default)
    digit_cand = _check_digit_error(snap, settings)
    if digit_cand is not None:
        if digit_cand.margin_ars >= min_margin:
            candidates.append(digit_cand)
        return candidates

    # 3. Historical Drop / Possible Pricing Error
    hist_threshold = float(settings.get("historical_drop_pct", 55.0))
    bug_threshold = float(settings.get("bug_drop_pct", 65.0))
    min_ref_price = float(settings.get("min_reference_price_ars", 200000.0))

    if prev_record is not None:
        was_in_stock = bool(prev_record.get("in_stock", 1))
        prev_price = float(prev_record["current_price"]) if was_in_stock else 0.0
        median_price = float(updated_record["median_price"])
        reference = max(prev_price, median_price)
        restock_note = " al volver a tener stock" if not was_in_stock else ""

        if reference >= min_ref_price and reference > snap.price > 0 and (reference - snap.price) >= min_margin:
            drop_pct = round((1.0 - snap.price / reference) * 100.0, 1)
            if drop_pct >= bug_threshold:
                candidates.append(
                    _make_candidate(
                        snap,
                        alert_type="price_error",
                        severity="critical",
                        reference_price=reference,
                        drop_pct=drop_pct,
                        reason=f"Posible error de precio: cayó {drop_pct:.1f}% frente a su historial observado{restock_note}",
                        usd_rate=usd_rate,
                    )
                )
                return candidates
            if drop_pct >= hist_threshold:
                candidates.append(
                    _make_candidate(
                        snap,
                        alert_type="historical_drop",
                        severity="high",
                        reference_price=reference,
                        drop_pct=drop_pct,
                        reason=f"Caída histórica fuerte: -{drop_pct:.1f}% respecto a su precio habitual{restock_note}",
                        usd_rate=usd_rate,
                    )
                )
                return candidates

    # 4. Extreme discount vs List Price (disabled by default to avoid fake inflated crossed-out prices)
    if not settings.get("list_discount_enabled", False):
        return candidates

    list_threshold = float(settings.get("list_discount_pct", 80.0))
    min_list_price = max(min_ref_price, float(settings.get("list_discount_min_list_price", 250000.0)))
    official_only = bool(settings.get("list_discount_official_only", True))

    if (
        snap.list_price
        and snap.list_price >= min_list_price
        and (snap.list_price - snap.price) >= min_margin
        and snap.list_discount_pct >= list_threshold
        and (snap.is_official_seller or not official_only)
    ):
        severity = "critical" if snap.list_discount_pct >= 80.0 else "medium"
        candidates.append(
            _make_candidate(
                snap,
                alert_type="list_discount",
                severity=severity,
                reference_price=float(snap.list_price),
                drop_pct=snap.list_discount_pct,
                reason=f"Descuento extremo vs. precio de lista ({snap.list_discount_pct:.1f}% off)",
                usd_rate=usd_rate,
            )
        )

    return candidates
