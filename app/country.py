"""Country profile selected at process start via MONITOR_COUNTRY (default AR).

Each country runs as its own instance (own data dir, DB, Telegram bot and channels).
All hardcoded money thresholds in the codebase were calibrated in ARS at ~1665 ARS/USD;
`money()` rescales them to the local currency so detection behaves the same everywhere.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta, timezone

_AR_CALIBRATION_USD_RATE = 1665.0


@dataclass(frozen=True)
class CountryProfile:
    code: str
    name: str
    currency: str
    usd_rate_default: float
    usd_rate_min: float
    usd_rate_max: float
    fx_provider: str  # "dolarapi" (AR multi-rate) or "open_er_api" (single market rate)
    ml_site: str
    ml_domain: str
    vtex_country: str
    default_postal_code: str
    utc_offset_hours: int
    tz_label: str
    thousands_sep: str
    installments_label: str
    installments_short: str
    brand_name: str
    locale_note: str
    peak_windows_local: tuple[tuple[int, int], ...]  # (start_minute, end_minute) local time
    stores_pitch: str = ""
    share_pitch: str = ""

    @property
    def price_scale(self) -> float:
        if self.code == "CL":
            return 950.0 / _AR_CALIBRATION_USD_RATE
        if self.code == "MX":
            return 18.5 / _AR_CALIBRATION_USD_RATE
        return 1.0

    @property
    def tz(self) -> timezone:
        return timezone(timedelta(hours=self.utc_offset_hours))


PROFILES: dict[str, CountryProfile] = {
    "AR": CountryProfile(
        code="AR",
        name="Argentina",
        currency="ARS",
        usd_rate_default=1665.0,
        usd_rate_min=300.0,
        usd_rate_max=20_000.0,
        fx_provider="dolarapi",
        ml_site="MLA",
        ml_domain="mercadolibre.com.ar",
        vtex_country="ARG",
        default_postal_code="1425",
        utc_offset_hours=-3,
        tz_label="hora Argentina",
        thousands_sep=".",
        installments_label="cuotas sin interés",
        installments_short="CSI",
        brand_name="Cazador de Precios AR",
        locale_note="ar",
        peak_windows_local=((23 * 60 + 50, 24 * 60), (0, 1 * 60 + 45), (8 * 60 + 55, 11 * 60 + 30)),
        stores_pitch="46 tiendas de Argentina",
        share_pitch="104 tiendas de Argentina",
    ),
    "MX": CountryProfile(
        code="MX",
        name="México",
        currency="MXN",
        usd_rate_default=18.5,
        usd_rate_min=10.0,
        usd_rate_max=40.0,
        fx_provider="open_er_api",
        ml_site="MLM",
        ml_domain="mercadolibre.com.mx",
        vtex_country="MEX",
        default_postal_code="06600",
        utc_offset_hours=-6,
        tz_label="hora del centro de México",
        thousands_sep=",",
        installments_label="meses sin intereses",
        installments_short="MSI",
        brand_name="Cazador de Precios MX",
        locale_note="mx",
        peak_windows_local=((23 * 60 + 50, 24 * 60), (0, 1 * 60 + 45), (8 * 60 + 55, 11 * 60 + 30)),
        stores_pitch="las principales tiendas de México",
        share_pitch="las principales tiendas de México",
    ),
    "CL": CountryProfile(
        code="CL",
        name="Chile",
        currency="CLP",
        usd_rate_default=950.0,
        usd_rate_min=700.0,
        usd_rate_max=1_500.0,
        fx_provider="open_er_api",
        ml_site="MLC",
        ml_domain="mercadolibre.cl",
        vtex_country="CHL",
        default_postal_code="8330000",
        utc_offset_hours=-3,
        tz_label="hora de Chile",
        thousands_sep=".",
        installments_label="cuotas",
        installments_short="CUOTAS",
        brand_name="Cazador de Precios CL",
        locale_note="cl",
        peak_windows_local=((23 * 60 + 50, 24 * 60), (0, 1 * 60 + 45), (8 * 60 + 55, 11 * 60 + 30)),
        stores_pitch="tiendas principales de Chile",
        share_pitch="tiendas principales de Chile",
    ),
}


def _select() -> CountryProfile:
    code = (os.environ.get("MONITOR_COUNTRY") or "AR").strip().upper()
    if code not in PROFILES:
        raise RuntimeError(f"MONITOR_COUNTRY={code!r} no soportado. Opciones: {', '.join(PROFILES)}")
    return PROFILES[code]


COUNTRY: CountryProfile = _select()
LOCAL_CURRENCY: str = COUNTRY.currency


def fmt_money(value: float) -> str:
    """Local price format: AR $199.999, MX $199,999."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = 0.0
    return "$" + f"{v:,.0f}".replace(",", COUNTRY.thousands_sep)


def money(ars_calibrated: float) -> float:
    """Rescale an ARS-calibrated threshold to the active country's currency."""
    v = float(ars_calibrated) * COUNTRY.price_scale
    if COUNTRY.code == "AR":
        return float(ars_calibrated)
    if COUNTRY.code == "CL":
        return round(v, 0)
    return round(v, 2)
