from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Country profile is fixed at import time, so MX behavior is checked in a fresh interpreter.
_MX_SCRIPT = textwrap.dedent(
    """
    import tempfile
    from pathlib import Path
    from app.country import COUNTRY, LOCAL_CURRENCY, money, fmt_money
    from app.stores_catalog import DEFAULT_STORES, DEFAULT_SETTINGS, get_store_vertical
    from app.notifier import format_ars, format_currency
    from app.adapters.base import is_non_ars_currency
    from app.analytics import HUNTING_PROFILES, classify_error_forensics
    from app.fx import FxService
    from app.db import Database

    assert COUNTRY.code == "MX" and LOCAL_CURRENCY == "MXN"
    assert 0.005 < COUNTRY.price_scale < 0.03, COUNTRY.price_scale
    assert money(200000.0) < 5000, money(200000.0)
    assert fmt_money(12499) == "$12,499" and format_ars(12499) == "$12,499"
    assert format_currency(12499, "MXN") == "$12,499"
    assert is_non_ars_currency("ARS") and not is_non_ars_currency("MXN")

    ids = [s["id"] for s in DEFAULT_STORES]
    assert len(ids) == len(set(ids)), "duplicate store ids"
    enabled = [s for s in DEFAULT_STORES if s.get("enabled")]
    assert len(enabled) >= 35, f"expected >=35 enabled MX stores, got {len(enabled)}"
    for key in ("maytag_mx", "marti_mx", "gandhi_mx", "karcher_mx", "charly_mx", "dormimundo_mx"):
        assert key in ids, f"missing MX store {key}"
    for s in DEFAULT_STORES:
        if s.get("adapter") == "vtex":
            tokens = [str(t).strip().lower() for t in s.get("official_seller_tokens", [])]
            assert "1" not in tokens, f"bare '1' token in {s['id']}"
    for s in enabled:
        assert get_store_vertical(s["id"]) != "general", f"missing vertical for {s['id']}"
    assert "fravega" not in ids, "AR store leaked into MX catalog"
    ml = next(s for s in DEFAULT_STORES if s["id"] == "mercadolibre")
    assert ml["base_url"].endswith("mercadolibre.com.mx")
    assert all(str(q.get("category", "MLM")).startswith("MLM") for q in ml["queries"])

    assert DEFAULT_SETTINGS["broadcast_currency"] == "MXN"
    assert DEFAULT_SETTINGS["postal_code"] == COUNTRY.default_postal_code
    assert DEFAULT_SETTINGS["min_reference_price_ars"] == money(200000.0)
    assert set(DEFAULT_SETTINGS["enabled_stores"]) == set(ids)
    assert HUNTING_PROFILES["arbitrage"]["patch"]["min_margin_ars"] == money(300000.0)
    assert "$" in HUNTING_PROFILES["arbitrage"]["description"]

    fx = FxService()
    assert fx.get_rate("bolsa") == COUNTRY.usd_rate_default
    tag = classify_error_forensics(1200.0, 12000.0, usd_rate=18.5)["tag"]
    assert tag == "Error de 1 cero (÷10)", tag

    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "mx.db")
        st = db.get_settings()
        assert st["broadcast_brand_name"] == "Cazador de Precios MX"
        db.close()
    print("MX_OK")
    """
)


class MexicoProfileTests(unittest.TestCase):
    def test_mx_instance_profile_catalog_and_formatting(self) -> None:
        if not (ROOT / "app" / "stores_catalog_mx.py").exists():
            self.skipTest("stores_catalog_mx.py not present")
        env = {**os.environ, "MONITOR_COUNTRY": "MX", "PYTHONIOENCODING": "utf-8"}
        res = subprocess.run(
            [sys.executable, "-c", _MX_SCRIPT], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120
        )
        self.assertEqual(res.returncode, 0, res.stderr[-2000:])
        self.assertIn("MX_OK", res.stdout)

    def test_unknown_country_fails_fast(self) -> None:
        env = {**os.environ, "MONITOR_COUNTRY": "ZZ"}
        res = subprocess.run(
            [sys.executable, "-c", "import app.country"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("no soportado", res.stderr)


if __name__ == "__main__":
    unittest.main()
