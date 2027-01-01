from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_CL_SCRIPT = textwrap.dedent(
    """
    from app.country import COUNTRY, LOCAL_CURRENCY, fmt_money, money
    from app.stores_catalog import DEFAULT_STORES, DEFAULT_SETTINGS

    assert COUNTRY.code == "CL"
    assert LOCAL_CURRENCY == "CLP"
    assert COUNTRY.brand_name == "Cazador de Precios CL"
    assert fmt_money(609990) == "$609.990"
    assert money(200000.0) > 100000

    ids = [store["id"] for store in DEFAULT_STORES]
    assert len(ids) == len(set(ids))
    assert "abcdin_cl" in ids
    assert "fravega" not in ids
    assert next(store for store in DEFAULT_STORES if store["id"] == "mercadolibre")["enabled"] is False
    assert DEFAULT_SETTINGS["broadcast_currency"] == "CLP"
    assert DEFAULT_SETTINGS["postal_code"] == COUNTRY.default_postal_code
    print("CL_OK")
    """
)


class ChileProfileTests(unittest.TestCase):
    def test_cl_profile_catalog_and_formatting(self) -> None:
        env = {**os.environ, "MONITOR_COUNTRY": "CL", "PYTHONIOENCODING": "utf-8"}
        result = subprocess.run(
            [sys.executable, "-c", _CL_SCRIPT],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn("CL_OK", result.stdout)
