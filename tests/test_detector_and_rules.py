from __future__ import annotations

import unittest

from app.analytics import classify_error_forensics, classify_liquidity, compute_csi_present_value
from app.detector import _rule_matches_product, evaluate_snapshot, is_noise_product
from app.models import ProductSnapshot
from app.stores_catalog import DEFAULT_SETTINGS


def _snap(**overrides) -> ProductSnapshot:
    base = dict(
        store_id="fravega",
        store_name="Frávega",
        external_id="123456",
        title="Smartphone Samsung Galaxy S24 256GB",
        url="https://www.fravega.com/p/smartphone-samsung-galaxy-s24-123456/",
        price=900_000.0,
        list_price=1_200_000.0,
        in_stock=True,
        is_official_seller=True,
        currency="ARS",
    )
    base.update(overrides)
    return ProductSnapshot(**base)


class DetectorAndRulesTests(unittest.TestCase):
    def test_non_ars_currency_and_placeholder_rejected(self) -> None:
        settings = dict(DEFAULT_SETTINGS)
        prev = {"current_price": 1_000_000.0, "in_stock": 1, "observations": 10, "last_price_change_at": "2026-12-01T00:00:00+00:00", "last_seen_at": "2026-12-10T00:00:00+00:00", "min_price": 1_000_000.0}
        upd = {"median_price": 1_000_000.0, "_hist_weighted": [(1_000_000.0, 86400.0)], "_prev_held_sec": 86400.0, "_total_in_stock_sec": 86400.0}

        usd_snap = _snap(currency="USD", price=900.0)
        self.assertEqual(evaluate_snapshot(usd_snap, prev, upd, settings, []), [])

        ph_snap = _snap(price=9_999_999.0)
        self.assertEqual(evaluate_snapshot(ph_snap, prev, upd, settings, []), [])

        ph_big = _snap(price=50_000_000.0)
        self.assertEqual(evaluate_snapshot(ph_big, prev, upd, settings, []), [])

    def test_noise_word_boundaries_and_device_head_noun(self) -> None:
        self.assertFalse(is_noise_product(_snap(title="PlayStation 5 Greatest Hits Bundle")))
        self.assertFalse(is_noise_product(_snap(title="Parlante JBL Charge 5 a prueba de agua")))
        self.assertFalse(is_noise_product(_snap(title="Tablet Samsung Galaxy Tab S9 incluye funda")))
        self.assertTrue(is_noise_product(_snap(title="Funda para Samsung Galaxy Tab S9")))
        self.assertTrue(is_noise_product(_snap(title="Vidrio templado para iPhone 15 Pro")))

    def test_url_rule_strict_matching(self) -> None:
        rule_short = {
            "id": 1,
            "name": "TV 55",
            "rule_type": "url",
            "target_url": "https://www.fravega.com/p/smart-tv-55-999999/",
            "store_id": "",
            "enabled": True,
        }
        # Short ext_id "55" must NOT accidentally match "smart-tv-55-999999"
        snap_other = _snap(
            external_id="55",
            url="https://www.fravega.com/p/otro-producto-55/",
        )
        self.assertFalse(_rule_matches_product(rule_short, snap_other))

        # Exact normalized URL matches regardless of trailing slash / query / www
        snap_exact = _snap(
            external_id="999999",
            url="https://fravega.com/p/smart-tv-55-999999?utm_source=test",
        )
        self.assertTrue(_rule_matches_product(rule_short, snap_exact))

        # Cross-host with same ext_id must NOT match
        snap_cross_host = _snap(
            external_id="999999",
            url="https://www.musimundo.com/p/smart-tv-55-999999/",
        )
        self.assertFalse(_rule_matches_product(rule_short, snap_cross_host))

    def test_keyword_rule_min_drop_and_usd_cap(self) -> None:
        settings = dict(DEFAULT_SETTINGS)
        rule_drop = {
            "id": 2,
            "name": "S24 drop",
            "rule_type": "keyword",
            "keyword": "galaxy s24",
            "exclude_keywords": "funda",
            "max_price": None,
            "max_price_usd": None,
            "min_drop_pct": 25.0,
            "enabled": True,
        }
        snap = _snap(price=700_000.0)
        prev = {"current_price": 1_000_000.0, "in_stock": 1, "observations": 5, "last_price_change_at": "2026-12-01T00:00:00+00:00", "last_seen_at": "2026-12-10T00:00:00+00:00", "min_price": 1_000_000.0}
        upd = {"median_price": 1_000_000.0, "_hist_weighted": [(1_000_000.0, 86400.0)], "_prev_held_sec": 86400.0, "_total_in_stock_sec": 86400.0}
        cands = evaluate_snapshot(snap, prev, upd, settings, [rule_drop], usd_rate=1000.0)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].alert_type, "watchlist_hit")
        self.assertEqual(cands[0].rule_id, 2)

        rule_usd = {
            "id": 3,
            "name": "S24 USD",
            "rule_type": "keyword",
            "keyword": "galaxy s24",
            "max_price_usd": 750.0,
            "min_drop_pct": 50.0,
            "enabled": True,
        }
        # At usd_rate=1000 cap is 750,000 -> price 700,000 triggers
        cands_hit = evaluate_snapshot(snap, None, {"median_price": 700_000.0}, settings, [rule_usd], usd_rate=1000.0)
        self.assertEqual(len(cands_hit), 1)
        # At usd_rate=900 cap is 675,000 -> price 700,000 does NOT trigger
        cands_miss = evaluate_snapshot(snap, None, {"median_price": 700_000.0}, settings, [rule_usd], usd_rate=900.0)
        self.assertEqual(cands_miss, [])

    def test_analytics_csi_forensics_and_liquidity(self) -> None:
        # Corrupted csi_value outside [0.95*price, 1.05*price] must fall back to cash price
        eff_bad, disc_bad = compute_csi_present_value(1_000_000.0, 12, 10_000.0, 2.5)
        self.assertEqual(eff_bad, 1_000_000.0)
        self.assertEqual(disc_bad, 0.0)

        # Valid 12 CSI should produce meaningful discount
        eff_ok, disc_ok = compute_csi_present_value(1_200_000.0, 12, 100_000.0, 2.5)
        self.assertLess(eff_ok, 1_200_000.0)
        self.assertGreater(disc_ok, 5.0)

        # Forensics always includes "ratio"
        f_zero = classify_error_forensics(0.0, 100_000.0, usd_rate=1500.0)
        self.assertIn("ratio", f_zero)
        self.assertEqual(f_zero["ratio"], 0.0)
        f_10x = classify_error_forensics(100_000.0, 1_000_000.0, usd_rate=1500.0)
        self.assertIn("ratio", f_10x)

        # Liquidity accent normalization & accessory guard
        self.assertEqual(classify_liquidity("Funda para iPhone 15 Pro"), "baja")
        self.assertEqual(classify_liquidity("PlayStation 5 Edición Digital"), "alta")


if __name__ == "__main__":
    unittest.main()
