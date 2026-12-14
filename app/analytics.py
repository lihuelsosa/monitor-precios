from __future__ import annotations

import re
from typing import Any

HIGH_LIQUIDITY_RE = re.compile(
    r"\b(iphone\s*1[3-7]|macbook|ipad|playstation\s*5|ps5|nintendo\s*switch|xbox\s*series|"
    r"rtx\s*[4-5]0[6-9]0|rx\s*[7-9][7-9]00|rx\s*9070|galaxy\s*s\s*2[4-6]|"
    r"ryzen\s*[79]\s*\d{4}x?3?d|core\s*i[79]|core\s*ultra\s*[79]|airpods|steam\s*deck|rog\s*ally)\b",
    re.I,
)
MEDIUM_LIQUIDITY_RE = re.compile(
    r"\b(smart\s*tv|oled|qled|notebook|laptop|monitor|galaxy\s*a[35]\d|motorola\s*edge|redmi\s*note|"
    r"ssd|nvme|ddr5|auricular|wh-1000|bose|jbl|gopro|dji|canon|sony)\b",
    re.I,
)


def compute_csi_present_value(
    price: float, max_csi: int, csi_value: float, monthly_rate_pct: float = 2.5
) -> tuple[float, float]:
    """Return (effective_cash_price, financial_savings_pct) for 0%-interest installments.

    Uses standard discounted cash-flow annuity: PV = C * (1 - (1 + r)^-n) / r.
    """
    if price <= 0 or max_csi < 3 or csi_value <= 0 or monthly_rate_pct <= 0:
        return round(price, 2), 0.0
    r = monthly_rate_pct / 100.0
    pv = csi_value * (1.0 - (1.0 + r) ** (-max_csi)) / r
    pv = min(price, max(0.0, round(pv, 2)))
    savings_pct = round((1.0 - pv / price) * 100.0, 1) if price > pv else 0.0
    return pv, savings_pct


def classify_error_forensics(
    price: float, reference_price: float, usd_rate: float = 1665.0
) -> dict[str, Any]:
    """Identify the likely human data-entry bug behind a drastic price drop."""
    if price <= 0 or reference_price <= price:
        return {"tag": "", "margin_ars": 0.0, "margin_usd": 0.0}

    ratio = reference_price / price
    margin_ars = round(reference_price - price, 2)
    margin_usd = round(margin_ars / usd_rate, 1) if usd_rate > 0 else 0.0

    tag = "Desplome fuerte"
    if 850.0 <= ratio <= 1150.0:
        tag = "Error de coma/miles (÷1000)"
    elif 85.0 <= ratio <= 115.0:
        tag = "Error de 2 ceros (÷100)"
    elif 8.5 <= ratio <= 11.5:
        tag = "Error de 1 cero (÷10)"
    elif usd_rate > 0 and price < 15000.0:
        usd_equiv_ref = reference_price / usd_rate
        if usd_equiv_ref > 50.0 and 0.70 <= (usd_equiv_ref / price) <= 1.40:
            tag = "Cargado en USD como ARS"
    elif ratio >= 3.0:
        tag = "Posible error de carga"

    return {
        "tag": tag,
        "ratio": round(ratio, 2),
        "margin_ars": margin_ars,
        "margin_usd": margin_usd,
    }


def classify_liquidity(title: str) -> str:
    """Estimate resale liquidity: 'alta' | 'media' | 'baja'."""
    t = title or ""
    if HIGH_LIQUIDITY_RE.search(t):
        return "alta"
    if MEDIUM_LIQUIDITY_RE.search(t):
        return "media"
    return "baja"


def is_high_liquidity_tech(title: str) -> bool:
    return classify_liquidity(title) == "alta"


HUNTING_PROFILES: dict[str, dict[str, Any]] = {
    "sniper": {
        "label": "Francotirador (Errores brutos)",
        "description": "Solo desplomes brutales (55%–65%+), anomalías fuera de escala y electrónica de $200.000+.",
        "patch": {
            "hunting_profile": "sniper",
            "historical_drop_pct": 55.0,
            "bug_drop_pct": 65.0,
            "market_outlier_enabled": True,
            "market_outlier_pct": 55.0,
            "spec_outlier_enabled": True,
            "list_discount_enabled": False,
            "min_reference_price_ars": 200000.0,
            "only_high_liquidity_alerts": False,
            "min_margin_ars": 0.0,
        },
    },
    "arbitrage": {
        "label": "Reventa / Arbitraje (Alta liquidez)",
        "description": "Solo iPhone, MacBook, PS5, Switch, RTX/RX, Galaxy S y Ryzen/Core con margen neto >= $300.000.",
        "patch": {
            "hunting_profile": "arbitrage",
            "historical_drop_pct": 40.0,
            "bug_drop_pct": 55.0,
            "market_outlier_enabled": True,
            "market_outlier_pct": 40.0,
            "spec_outlier_enabled": True,
            "list_discount_enabled": False,
            "min_reference_price_ars": 350000.0,
            "only_high_liquidity_alerts": True,
            "min_margin_ars": 300000.0,
        },
    },
    "deals": {
        "label": "Cazador de Gangas (Ofertas 35%+)",
        "description": "Captura ofertas flash fuertes y desplomes reales de 35%+ en electrónica de $150.000+.",
        "patch": {
            "hunting_profile": "deals",
            "historical_drop_pct": 35.0,
            "bug_drop_pct": 55.0,
            "market_outlier_enabled": True,
            "market_outlier_pct": 35.0,
            "spec_outlier_enabled": True,
            "list_discount_enabled": False,
            "min_reference_price_ars": 150000.0,
            "only_high_liquidity_alerts": False,
            "min_margin_ars": 0.0,
        },
    },
}
