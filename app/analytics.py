from __future__ import annotations

import math
import re
import unicodedata
from typing import Any

from .country import COUNTRY, LOCAL_CURRENCY, fmt_money, money

HIGH_LIQUIDITY_RE = re.compile(
    r"\b(iphone\s*1[3-7]|macbook|ipad|playstation\s*5|ps5|nintendo\s*switch|xbox\s*series|"
    r"rtx\s*[4-5]0[6-9]0|rx\s*[7-9][7-9]00|rx\s*9070|galaxy\s*s\s*2[4-6]|galaxy\s*z\s*(?:fold|flip)|"
    r"ryzen\s*[79]\s*\d{4}x?3?d|core\s*i[79]|core\s*ultra\s*[79]|airpods|steam\s*deck|rog\s*ally|"
    r"sony\s*alpha|wh-?1000xm\d|apple\s*watch\s*ultra|\boled\b|"
    r"strymon|elektron|digitakt|digitone|syntakt|octatrack|moog|minilogue|microfreak|minifreak|"
    r"tr-?8s|tr-?6s|sp-?404|mpc\s*(?:one|live|x)|hx\s*stomp|helix|quad\s*cortex|scarlett|"
    r"teenage\s*engineering|op-?1|ddj-?flx|boss\s*(?:dd|rv|rc|ds|bd|sd|ce)-?\d|big\s*muff|cry\s*baby|tubescreamer|"
    r"dewalt|makita|milwaukee|bosch\s*(?:gsb|gsr|gws|gbh|gks)|dji\s*(?:mini|air|mavic|osmo|avata)|"
    r"gopro\s*hero|insta360|garmin\s*(?:forerunner|fenix|instinct|venu|epix)|"
    r"bambu\s*lab|creality\s*(?:k1|k2|ender)|anycubic\s*(?:kobra|photon)|elegoo\s*(?:saturn|mars|neptune|centauri)|"
    r"g-?shock|seiko\s*(?:5|prospex|presage)|tissot\s*prx|hamilton\s*khaki|lego\s*(?:technic|star\s*wars|icons|speed\s*champions|ideas)|"
    r"tromen\s*(?:malbec|cabernet|gaucha|duomo|angus)|kamado|erasmo|xiaomi\s*(?:scooter|watch|pad|redmi\s*note)|"
    r"air\s*force\s*1|air\s*max|ultraboost|pegasus|nimbus|kayano|kitchenaid\s*artisan|delonghi\s*(?:dedica|magnifica|dinamica)|"
    r"johnnie\s*walker\s*(?:black|green|gold|blue)|macallan|chivas\s*(?:18|21)|michelin|pirelli|bridgestone|"
    r"dior|chanel|carolina\s*herrera|paco\s*rabanne|giorgio\s*armani|yves\s*saint\s*laurent|ysl|lancome|"
    r"versace|jean\s*paul\s*gaultier|la\s*roche|cerave|simmons|la\s*cardeuse|levi'?s|royal\s*canin|pro\s*plan)\b",
    re.I,
)
_ACCESSORY_HEAD_RE = re.compile(
    r"^(?:funda|carcasa|vidrio|film|protector|cable|estuche|soporte|correa|malla|repuesto|bolsa|sticker|skin)\b",
    re.I,
)


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()
MEDIUM_LIQUIDITY_RE = re.compile(
    r"\b(smart\s*tv|oled|qled|notebook|laptop|monitor|galaxy\s*a[35]\d|motorola\s*edge|redmi\s*note|"
    r"ssd|nvme|ddr5|auricular|wh-1000|bose|jbl|gopro|dji|canon|sony|"
    r"sintetizador|caja\s*de\s*ritmo|maquina\s*de\s*ritmo|groovebox|sampler|eurorack|controlador\s*midi|"
    r"pedalera|pedal|korg|roland|arturia|behringer|novation|akai|boss|mxr|ehx|electro-?harmonix|"
    r"dunlop|tc\s*electronic|walrus|jhs|eventide|line\s*6|nux|valeton|focusrite|yamaha|"
    r"taladro|amoladora|ingletadora|rotomartillo|sierra\s*circular|stanley|einhell|lusqtoff|bremen|"
    r"impresora\s*3d|lego|g-?shock|casio|seiko|tissot|citizen|bulova|parrilla|fogonero|tromen|tramontina|"
    r"silla\s*ergon|silla\s*gamer|proyector|tocadiscos|godox|monopatin\s*electrico|scooter\s*electrico|ray-?ban|oakley|"
    r"zapatilla|nike|adidas|asics|under\s*armour|puma|fila|new\s*balance|salomon|vans|converse|quiksilver|termo\s*stanley|"
    r"cafetera\s*express|nespresso|oster|aspiradora\s*robot|roborock|roomba|neumatico|cubierta|goodyear|firestone|whisky|whiskey|"
    r"topper|rip\s*curl|kosiuko|paruolo|sarkany|arredo|givenchy|calvin\s*klein|hugo\s*boss|colchon|sommier|vitalcan|eukanuba)\b",
    re.I,
)


def compute_csi_present_value(
    price: float, max_csi: int, csi_value: float, monthly_rate_pct: float = 2.5
) -> tuple[float, float]:
    """Return (effective_cash_price, financial_savings_pct) for 0%-interest installments.

    Uses standard discounted cash-flow annuity: PV = C * (1 - (1 + r)^-n) / r.
    Rejects inconsistent csi_value totals (must satisfy 0.95*price <= n*C <= 1.05*price).
    """
    if (
        not math.isfinite(price)
        or price <= 0
        or max_csi < 2
        or not math.isfinite(monthly_rate_pct)
        or monthly_rate_pct <= 0
    ):
        return round(price, 2) if math.isfinite(price) and price > 0 else 0.0, 0.0

    installment = float(csi_value or 0.0)
    if not math.isfinite(installment) or installment <= 0.0:
        installment = price / float(max_csi)
    else:
        total_paid = installment * float(max_csi)
        if total_paid < price * 0.95 or total_paid > price * 1.05:
            return round(price, 2), 0.0

    if max_csi < 3:
        return round(price, 2), 0.0

    r = monthly_rate_pct / 100.0
    pv = installment * (1.0 - (1.0 + r) ** (-max_csi)) / r
    pv = min(price, max(0.0, round(pv, 2)))
    savings_pct = round((1.0 - pv / price) * 100.0, 1) if price > pv else 0.0
    return pv, savings_pct


def classify_error_forensics(
    price: float, reference_price: float, usd_rate: float = 1665.0
) -> dict[str, Any]:
    """Identify the likely human data-entry bug behind a drastic price drop."""
    if not math.isfinite(price) or not math.isfinite(reference_price) or price <= 0 or reference_price <= price:
        return {"tag": "", "ratio": 0.0, "margin_ars": 0.0, "margin_usd": 0.0}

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
    elif (
        usd_rate > 0
        and price < money(15000.0)
        and (reference_price / usd_rate) > 50.0
        and 0.55 <= (reference_price / (price * usd_rate)) <= 1.65
    ):
        tag = f"Cargado en USD como {LOCAL_CURRENCY}"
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
    t = _strip_accents(title).strip()
    if not t:
        return "baja"
    if _ACCESSORY_HEAD_RE.search(t):
        return "baja"
    if HIGH_LIQUIDITY_RE.search(t):
        return "alta"
    if MEDIUM_LIQUIDITY_RE.search(t):
        return "media"
    return "baja"


def is_high_liquidity_tech(title: str) -> bool:
    return classify_liquidity(title) == "alta"


HUNTING_PROFILES: dict[str, dict[str, Any]] = {
    "sniper": {
        "label": "Francotirador (Errores + Cumplimiento)",
        "description": "Desplomes fuertes (45%+ en cadenas de alto cumplimiento, 55%–65%+ en resto) y Cuotas Sin Interés ganadoras.",
        "patch": {
            "hunting_profile": "sniper",
            "historical_drop_pct": 55.0,
            "bug_drop_pct": 65.0,
            "market_outlier_enabled": True,
            "market_outlier_pct": 55.0,
            "high_fulfillment_outlier_pct": 45.0,
            "spec_outlier_enabled": True,
            "list_discount_enabled": False,
            "min_reference_price_ars": money(200000.0),
            "only_high_liquidity_alerts": False,
            "min_margin_ars": 0.0,
            "csi_deal_alert_enabled": True,
        },
    },
    "arbitrage": {
        "label": "Reventa / Arbitraje (Alta liquidez)",
        "description": "Solo alta liquidez (iPhone, MacBook, PS5, Switch, RTX/RX, Galaxy S, Ryzen/Core, Strymon, Elektron, Moog, Minilogue, MPC, HX Stomp, TR-8S) con margen >= " + fmt_money(money(300000.0)) + ".",
        "patch": {
            "hunting_profile": "arbitrage",
            "historical_drop_pct": 40.0,
            "bug_drop_pct": 55.0,
            "market_outlier_enabled": True,
            "market_outlier_pct": 40.0,
            "spec_outlier_enabled": True,
            "list_discount_enabled": False,
            "min_reference_price_ars": money(350000.0),
            "only_high_liquidity_alerts": True,
            "min_margin_ars": money(300000.0),
            "csi_deal_alert_enabled": False,
        },
    },
    "deals": {
        "label": "Cazador de Gangas (Ofertas 35%+ y CSI)",
        "description": "Captura ofertas flash fuertes (35%+) y compras ganadoras en 12+ " + COUNTRY.installments_label + ".",
        "patch": {
            "hunting_profile": "deals",
            "historical_drop_pct": 35.0,
            "bug_drop_pct": 55.0,
            "market_outlier_enabled": True,
            "market_outlier_pct": 35.0,
            "spec_outlier_enabled": True,
            "list_discount_enabled": False,
            "min_reference_price_ars": money(150000.0),
            "only_high_liquidity_alerts": False,
            "min_margin_ars": 0.0,
            "csi_deal_alert_enabled": True,
        },
    },
}
