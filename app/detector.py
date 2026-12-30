from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from .adapters.base import is_non_ars_currency, is_placeholder_price
from .analytics import classify_error_forensics, classify_liquidity
from .market import ACCESSORY_WORDS, build_signature
from .models import AlertCandidate, ProductSnapshot
from .stores_catalog import DEFAULT_ACCESSORY_KEYWORDS, DEFAULT_NOISE_KEYWORDS, get_store_fulfillment_tier
from .country import COUNTRY, money

# Ultra-conservative ARS floors ONLY for unmistakable missing-zero mistakes (e.g. $1.500 TV or $9.999 PS5)
_HIGH_TICKET_FLOORS: list[tuple[str, float, float, str]] = [
    ("tv", 25000.0, 480000.0, "Smart TV 43\"+"),
    ("notebook", 35000.0, 650000.0, "Notebook"),
    ("console", 45000.0, 1100000.0, "Consola"),
    ("gpu", 35000.0, 650000.0, "Placa de Video RTX/RX"),
    ("ac", 45000.0, 850000.0, "Aire Acondicionado"),
    ("fridge", 45000.0, 850000.0, "Heladera"),
    ("synth", 25000.0, 650000.0, "Sintetizador"),
    ("drum_machine", 25000.0, 650000.0, "Máquina de Ritmo / Sampler"),
]
_HIGH_TICKET_FLOORS = [(c, money(f), money(r), lbl) for c, f, r, lbl in _HIGH_TICKET_FLOORS]

_LARGE_TV_RE = re.compile(r"\b(43|50|55|58|60|65|70|75|77|83|85|98)\b")
_FLAGSHIP_PHONE_RE = re.compile(
    r"\b(iphone\s*1[3-7]|galaxy\s*s2[3-6]|galaxy\s*z\s*(fold|flip)|galaxy\s*a(35|36|55|56|57)|motorola\s*edge|razr\s*[4-6]0)\b"
)
_MID_GPU_RE = re.compile(r"\b(rtx\s*[3-5]0[5-9]0|rx\s*[6-9][6-9]00)\b")

_MAIN_DEVICE_HEAD_RE = re.compile(
    r"^(?:celular|smartphone|iphone|notebook|laptop|macbook|tablet|ipad|smart\s*tv|televisor|tv\s*led|tv\s*qled|"
    r"tv\s*oled|consola|placa\s*de\s*video|procesador|auriculares|monitor|impresora|heladera|lavarropas|"
    r"aire\s*acondicionado|cafetera|freidora|sintetizador)\b"
)
_ACCESSORY_COMPAT_RE = re.compile(
    r"\b(?:funda|carcasa|vidrio|film|protector|estuche|soporte|cable|adaptador|cargador|correa|malla|repuesto|bolsa)\s+"
    r"(?:para|compatible\s+con)\b"
)
_EMBEDDED_INCL_ACC_RE = re.compile(
    r"\b(?:incluye|con|\+)\s+(?:funda|carcasa|estuche|teclado|cargador|cable|cooler|bateria|control|auriculares)\b"
)


def normalize_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def _compile_word_patterns(keywords: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for raw in keywords:
        norm = normalize_text(raw)
        if not norm:
            continue
        if norm == "test":
            pat = re.compile(r"\btest\d*\b")
        elif norm == "prueba":
            pat = re.compile(r"(?<!a\s)\bprueba\b")
        else:
            pat = re.compile(rf"(?<!\w){re.escape(norm)}(?!\w)")
        compiled.append((norm, pat))
    return compiled


_NOISE_PATTERNS = _compile_word_patterns(DEFAULT_NOISE_KEYWORDS)
_ACCESSORY_PATTERNS = _compile_word_patterns(DEFAULT_ACCESSORY_KEYWORDS)


def _elapsed_seconds(start_iso: str | None, end_iso: str | None) -> float:
    if not start_iso or not end_iso:
        return 0.0
    try:
        t0 = datetime.fromisoformat(str(start_iso).replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(str(end_iso).replace("Z", "+00:00"))
        if t0.tzinfo is None:
            t0 = t0.replace(tzinfo=timezone.utc)
        if t1.tzinfo is None:
            t1 = t1.replace(tzinfo=timezone.utc)
        return max(0.0, (t1 - t0).total_seconds())
    except ValueError:
        return 0.0


def is_noise_product(snap: ProductSnapshot, exclude_accessories: bool = True) -> bool:
    title_norm = normalize_text(snap.title)
    if not title_norm or not math.isfinite(snap.price) or snap.price <= 0:
        return True
    for _, pat in _NOISE_PATTERNS:
        if pat.search(title_norm):
            return True
    if exclude_accessories:
        starts_as_main = bool(_MAIN_DEVICE_HEAD_RE.search(title_norm))
        # Allow main devices that merely advertise included accessories ("incluye funda con teclado", "freidora profunda")
        if starts_as_main and not _ACCESSORY_COMPAT_RE.search(title_norm):
            return False
        sanitized = _EMBEDDED_INCL_ACC_RE.sub(" ", title_norm) if starts_as_main else title_norm
        for _, pat in _ACCESSORY_PATTERNS:
            if pat.search(sanitized):
                return True
    return False


def _compute_score(alert_type: str, drop_pct: float, is_official: bool) -> int:
    base = {
        "digit_error": 76,
        "price_error": 72,
        "spec_outlier": 72,
        "watchlist_hit": 70,
        "market_outlier": 64,
        "csi_deal": 58,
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
    ftier = get_store_fulfillment_tier(snap.store_id, snap.is_official_seller)
    tier_bonus = 5 if ftier == "alta" else (-5 if ftier == "baja" else 0)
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
        score=max(10, min(99, _compute_score(alert_type, drop_pct, snap.is_official_seller) + tier_bonus)),
        max_csi=snap.max_csi,
        csi_value=snap.csi_value,
        cart_url=snap.cart_url,
        error_tag=forensics["tag"],
        liquidity=liq,
        fulfillment_tier=ftier,
        margin_ars=forensics["margin_ars"],
        stock_qty=snap.stock_qty,
        rule_id=rule_id,
    )


def _check_digit_error(
    snap: ProductSnapshot, settings: dict[str, Any], *, usd_rate: float = 1665.0
) -> AlertCandidate | None:
    if not settings.get("digit_error_enabled", False):
        return None
    if not snap.is_official_seller:
        return None

    title_norm = normalize_text(snap.title)
    words = set(re.findall(r"[a-z0-9]+", title_norm))
    if words & (ACCESSORY_WORDS - {"teclado", "camara", "bateria", "cooler", "control", "edition"}):
        return None
    if words & {"retro", "mini", "juguete", "portatil", "manual", "libro", "revista", "poster", "caja", "vacia", "monotron", "stylophone", "software", "licencia"}:
        return None

    sig = build_signature(snap.title, snap.brand, snap.category)
    if sig.is_accessory:
        return None

    if sig.product_class == "phone" and _FLAGSHIP_PHONE_RE.search(title_norm) and snap.price < money(25000.0):
        ref = snap.list_price if (snap.list_price and snap.list_price > snap.price * 2) else money(650000.0)
        drop = round((1.0 - snap.price / ref) * 100.0, 1)
        return _make_candidate(
            snap,
            alert_type="digit_error",
            severity="critical",
            reference_price=ref,
            drop_pct=drop,
            reason="Precio anormalmente bajo para Smartphone gama media/alta (posible falta de ceros)",
            usd_rate=usd_rate,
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
                usd_rate=usd_rate,
            )
    return None


def _norm_url_for_match(raw: str) -> tuple[str, str]:
    s = (raw or "").strip()
    if not s:
        return "", ""
    try:
        parsed = urlsplit(s)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        path = (parsed.path or "").lower().rstrip("/")
        return host, path
    except ValueError:
        return "", s.lower().rstrip("/")


def _token_in_haystack(tok: str, haystack: str) -> bool:
    if not tok:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", haystack))


def _rule_matches_product(rule: dict[str, Any], snap: ProductSnapshot) -> bool:
    if not rule.get("enabled"):
        return False
    rule_store = (rule.get("store_id") or "").strip().lower()
    if rule_store and rule_store != snap.store_id.lower():
        return False

    rule_type = rule.get("rule_type", "keyword")
    if rule_type == "url":
        target_raw = (rule.get("target_url") or "").strip()
        snap_raw = (snap.url or "").strip()
        if not target_raw:
            return False
        t_host, t_path = _norm_url_for_match(target_raw)
        s_host, s_path = _norm_url_for_match(snap_raw)
        if s_host and s_path and t_host and t_path:
            if t_host == s_host and t_path == s_path:
                return True
        # Require same host + path-segment match on external_id (never short bare IDs like "55"!)
        ext_id = str(snap.external_id or "").strip().lower()
        if t_host and s_host and t_host == s_host and len(ext_id) >= 5:
            if re.search(rf"(?:^|[-_/]){re.escape(ext_id)}(?:$|[-_/])", t_path):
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
        if tokens and all(_token_in_haystack(tok, haystack) for tok in tokens):
            matched_any = True
            break
    if not matched_any:
        return False

    excludes = [normalize_text(x) for x in (rule.get("exclude_keywords") or "").split(",") if x.strip()]
    for ex in excludes:
        if ex and _token_in_haystack(ex, haystack):
            return False
    return True


def _is_spike_reversion(
    snap_price: float,
    reference: float,
    prev_record: dict[str, Any] | None,
    updated_record: dict[str, Any],
) -> bool:
    """Return True if dropping to snap_price looks like reverting from a brief upward price spike."""
    if prev_record is None or reference <= snap_price:
        return False
    was_in_stock = bool(prev_record.get("in_stock", 1))
    hist_weighted: list[tuple[float, float]] = list(updated_record.get("_hist_weighted") or [])
    prev_held_sec = float(updated_record.get("_prev_held_sec") or 0.0)
    if prev_held_sec <= 0.0 and was_in_stock:
        prev_held_sec = _elapsed_seconds(
            prev_record.get("last_price_change_at"),
            prev_record.get("last_seen_at"),
        )

    # Ignore sub-5-minute 1-scan glitches once we have substantial history (>= 6h);
    # keep full history when total baseline is short so brief-baseline spike reversions stay suppressed.
    if hist_weighted:
        total_hist_w = sum(w for p, w in hist_weighted if p > 0 and w > 0)
        if total_hist_w >= 6 * 3600:
            stable_prices = [p for p, w in hist_weighted if p > 0 and w >= 300.0]
            if not stable_prices:
                stable_prices = [p for p, _ in hist_weighted if p > 0]
        else:
            stable_prices = [p for p, _ in hist_weighted if p > 0]
        min_in_stock_hist = min(stable_prices, default=0.0)
    else:
        min_in_stock_hist = float(prev_record.get("min_price") or 0.0) if was_in_stock else 0.0

    if min_in_stock_hist <= 0.0 or snap_price < min_in_stock_hist * 0.97:
        return False

    if hist_weighted:
        # Evaluate over trailing 7 days (walking backward from latest segment) so inflation doesn't hide crashes
        window_target = 7 * 86400.0
        window_segs: list[tuple[float, float]] = []
        acc_w = 0.0
        for p, w in reversed(hist_weighted):
            if w <= 0:
                continue
            window_segs.append((p, w))
            acc_w += w
            if acc_w >= window_target:
                break
        median_price = float(updated_record.get("median_price") or reference)
        high_thresh = min(reference, median_price if median_price > 0 else reference) * 0.85
        total_w = sum(w for _, w in window_segs)
        high_w = sum(w for p, w in window_segs if p >= high_thresh)
        # Also verify the reference price held long enough overall across recent history
        ref_held_w = sum(w for p, w in window_segs if p >= reference * 0.90)
        if ref_held_w < 6 * 3600 or (total_w > 0 and (high_w / total_w) < 0.75):
            return True
    elif prev_held_sec < 6 * 3600:
        return True
    return False


def _is_placeholder_reference(reference_price: float, current_price: float) -> bool:
    if is_placeholder_price(reference_price):
        return True
    if reference_price >= money(15_000_000.0) and current_price < money(2_500_000.0):
        return True
    return False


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
    if not snap.in_stock:
        return []
    if is_non_ars_currency(snap.currency, ""):
        return []
    if is_placeholder_price(snap.price):
        return []

    exclude_accessories = bool(settings.get("exclude_accessories", True))
    is_noise = is_noise_product(snap, exclude_accessories=exclude_accessories)
    candidates: list[AlertCandidate] = []

    # 1. Watchlist rules (supports both ARS and auto-adjusting USD targets, plus min_drop_pct for url AND keyword)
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
                target_desc = f"${effective_max_ars:,.0f}".replace(",", COUNTRY.thousands_sep)
            if max_price_usd is not None and float(max_price_usd) > 0 and usd_rate > 0:
                usd_cap_ars = round(float(max_price_usd) * usd_rate, 2)
                if effective_max_ars is None or usd_cap_ars < effective_max_ars:
                    effective_max_ars = usd_cap_ars
                    target_desc = f"US$ {float(max_price_usd):,.0f} (${usd_cap_ars:,.0f})".replace(",", COUNTRY.thousands_sep)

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

            if prev_record is not None:
                rule_type = rule.get("rule_type", "keyword")
                was_in_stock = bool(prev_record.get("in_stock", 1))
                median_price = float(updated_record.get("median_price") or 0.0)
                prev_price = float(prev_record["current_price"]) if was_in_stock else 0.0
                ref_price = median_price if (rule_type == "keyword" and median_price > 0) else (prev_price if prev_price > 0 else median_price)
                if (
                    ref_price > snap.price > 0
                    and not _is_placeholder_reference(ref_price, snap.price)
                    and not _is_spike_reversion(snap.price, ref_price, prev_record, updated_record)
                ):
                    drop = round((1.0 - snap.price / ref_price) * 100.0, 1)
                    if drop >= min_drop_pct:
                        basis = "su mediana habitual" if ref_price == median_price and rule_type == "keyword" else "el último escaneo"
                        candidates.append(
                            _make_candidate(
                                snap,
                                alert_type="watchlist_hit",
                                severity="critical" if drop >= 50 else "high",
                                reference_price=ref_price,
                                drop_pct=drop,
                                reason=f"Seguimiento '{rule['name']}': bajó {drop:.0f}% desde {basis}",
                                usd_rate=usd_rate,
                                rule_id=int(rule["id"]),
                            )
                        )
                        break

    if is_noise:
        return candidates

    only_high_liq = bool(settings.get("only_high_liquidity_alerts", False))
    min_margin = float(settings.get("min_margin_ars", 0.0))
    if only_high_liq and classify_liquidity(snap.title) != "alta":
        return candidates

    # 2. Missing-zeros / impossibly low price detector (disabled by default)
    digit_cand = _check_digit_error(snap, settings, usd_rate=usd_rate)
    if digit_cand is not None and digit_cand.margin_ars >= min_margin:
        candidates.append(digit_cand)
        return candidates

    # 3. Historical Drop / Possible Pricing Error
    hist_threshold = float(settings.get("historical_drop_pct", 55.0))
    bug_threshold = float(settings.get("bug_drop_pct", 65.0))
    min_ref_price = float(settings.get("min_reference_price_ars", money(200000.0)))

    if prev_record is not None:
        was_in_stock = bool(prev_record.get("in_stock", 1))
        prev_price = float(prev_record["current_price"]) if was_in_stock else 0.0
        median_price = float(updated_record["median_price"])
        prev_obs = int(prev_record.get("observations") or 1)
        total_in_stock_sec = float(updated_record.get("_total_in_stock_sec") or 0.0)
        prev_held_sec = float(updated_record.get("_prev_held_sec") or 0.0)
        if prev_held_sec <= 0.0 and was_in_stock:
            prev_held_sec = _elapsed_seconds(
                prev_record.get("last_price_change_at"),
                prev_record.get("last_seen_at"),
            )
        if total_in_stock_sec <= 0.0 and prev_held_sec > 0.0:
            total_in_stock_sec = prev_held_sec

        # Require confirmed baseline (>=2 scans or >=15 min observed) before firing historical drops
        skip_historical = prev_obs < 2 and total_in_stock_sec < 900.0

        # Anchor reference to time-weighted median; only trust a higher prev_price if sustained (>=6h) and sane
        reference = median_price if median_price > 0 else prev_price
        if (
            was_in_stock
            and prev_price > median_price > 0
            and prev_price <= median_price * 1.6
            and prev_held_sec >= 6 * 3600
            and snap.price < median_price * 0.85
        ):
            reference = prev_price

        if _is_placeholder_reference(reference, snap.price):
            skip_historical = True

        restock_note = " al volver a tener stock" if not was_in_stock else ""

        if not skip_historical and _is_spike_reversion(snap.price, reference, prev_record, updated_record):
            skip_historical = True

        if (
            not skip_historical
            and reference >= min_ref_price
            and reference > snap.price > 0
            and (reference - snap.price) >= min_margin
        ):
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
    min_list_price = max(min_ref_price, float(settings.get("list_discount_min_list_price", money(250000.0))))
    official_only = bool(settings.get("list_discount_official_only", True))

    if (
        snap.list_price
        and not is_placeholder_price(snap.list_price)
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
