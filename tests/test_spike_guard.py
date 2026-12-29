from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.db import Database, compute_weighted_median
from app.detector import evaluate_snapshot
from app.models import ProductSnapshot
from app.stores_catalog import DEFAULT_SETTINGS


def _make_snap(
    *,
    product_key: str = "pardo:16342",
    title: str = "Parlante Portátil Aiwa AW-PP205 5W Resistente al Agua",
    price: float = 69999.0,
    in_stock: bool = True,
) -> ProductSnapshot:
    store_id, external_id = product_key.split(":", 1)
    return ProductSnapshot(
        store_id=store_id,
        store_name=store_id.title(),
        external_id=external_id,
        title=title,
        url="https://www.pardo.com.ar/parlante-portatil-aiwa-aw-pp205/p",
        price=price,
        list_price=price,
        in_stock=in_stock,
        is_official_seller=True,
    )


class SpikeGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        self.settings = dict(DEFAULT_SETTINGS)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def _upsert_at(self, snap: ProductSnapshot, dt: datetime):
        iso = dt.isoformat(timespec="seconds")
        with patch("app.db.utcnow_iso", return_value=iso):
            return self.db.upsert_product(snap)

    def test_weighted_median_basic(self) -> None:
        self.assertEqual(compute_weighted_median([(69999.0, 16374.0), (556499.0, 318.0)]), 69999.0)
        self.assertEqual(compute_weighted_median([(100.0, 300.0), (200.0, 300.0)]), 150.0)
        self.assertEqual(compute_weighted_median([(100.0, 100.0), (200.0, 500.0)]), 200.0)

    def test_aiwa_spike_with_brief_oos_does_not_alert(self) -> None:
        t0 = datetime(2026, 12, 15, 19, 34, 20, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0)
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0 + timedelta(hours=2))
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0 + timedelta(hours=4, minutes=25))

        # 5-minute +695% spike
        t_spike = t0 + timedelta(hours=4, minutes=32, seconds=54)
        self._upsert_at(_make_snap(price=556499.0, in_stock=True), t_spike)

        # Reverts to 69999 out of stock
        t_oos = t_spike + timedelta(minutes=5, seconds=18)
        self._upsert_at(_make_snap(price=69999.0, in_stock=False), t_oos)

        # Restocks at 69999
        t_restock = t_oos + timedelta(minutes=5, seconds=30)
        snap = _make_snap(price=69999.0, in_stock=True)
        prev, updated = self._upsert_at(snap, t_restock)

        self.assertEqual(updated["median_price"], 69999.0)
        self.assertEqual(updated["drop_from_median_pct"], 0.0)
        self.assertEqual(updated["is_all_time_low"], 0)
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(cands, [])

    def test_aiwa_spike_without_oos_does_not_alert(self) -> None:
        t0 = datetime(2026, 12, 15, 19, 34, 20, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0)
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0 + timedelta(hours=4))
        self._upsert_at(_make_snap(price=556499.0, in_stock=True), t0 + timedelta(hours=4, minutes=30))

        snap = _make_snap(price=69999.0, in_stock=True)
        prev, updated = self._upsert_at(snap, t0 + timedelta(hours=4, minutes=35))

        self.assertEqual(updated["median_price"], 69999.0)
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(cands, [])

    def test_short_baseline_longer_spike_reversion_suppressed(self) -> None:
        t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0)
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0 + timedelta(minutes=5))
        self._upsert_at(_make_snap(price=556499.0, in_stock=True), t0 + timedelta(minutes=10))
        self._upsert_at(_make_snap(price=556499.0, in_stock=True), t0 + timedelta(minutes=25))

        snap = _make_snap(price=69999.0, in_stock=True)
        prev, updated = self._upsert_at(snap, t0 + timedelta(minutes=40))

        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(cands, [])

    def test_overnight_pc_sleep_after_brief_spike_does_not_inflate_weight(self) -> None:
        t0 = datetime(2026, 12, 15, 21, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0)
        self._upsert_at(_make_snap(price=69999.0, in_stock=True), t0 + timedelta(hours=3, minutes=55))
        # Brief spike right before user turns off PC
        self._upsert_at(_make_snap(price=556499.0, in_stock=True), t0 + timedelta(hours=4))
        self._upsert_at(_make_snap(price=556499.0, in_stock=True), t0 + timedelta(hours=4, minutes=2))

        # 10 hours later PC wakes up and price is normal
        snap = _make_snap(price=69999.0, in_stock=True)
        prev, updated = self._upsert_at(snap, t0 + timedelta(hours=14))

        self.assertEqual(updated["median_price"], 69999.0)
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(cands, [])

        # Confirm next scan STILL has median 69999 (spike duration was permanently frozen at 120s)
        _, updated2 = self._upsert_at(snap, t0 + timedelta(hours=14, minutes=5))
        self.assertEqual(updated2["median_price"], 69999.0)

    def test_cybermonday_fake_inflate_then_discount_suppressed(self) -> None:
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(product_key="fravega:1", title="Smart TV Samsung 55", price=500000.0), t0)
        self._upsert_at(_make_snap(product_key="fravega:1", title="Smart TV Samsung 55", price=500000.0), t0 + timedelta(days=9, hours=23))
        self._upsert_at(_make_snap(product_key="fravega:1", title="Smart TV Samsung 55", price=750000.0), t0 + timedelta(days=10))
        self._upsert_at(_make_snap(product_key="fravega:1", title="Smart TV Samsung 55", price=750000.0), t0 + timedelta(days=10, hours=23))

        snap = _make_snap(product_key="fravega:1", title="Smart TV Samsung 55", price=500000.0)
        prev, updated = self._upsert_at(snap, t0 + timedelta(days=11))
        self.assertEqual(updated["median_price"], 500000.0)
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(cands, [])

    def test_genuine_price_error_still_fires(self) -> None:
        t0 = datetime(2026, 12, 15, 19, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(product_key="fravega:2", title="Smart TV LG OLED 55", price=1200000.0), t0)
        self._upsert_at(_make_snap(product_key="fravega:2", title="Smart TV LG OLED 55", price=1200000.0), t0 + timedelta(minutes=30))

        snap = _make_snap(product_key="fravega:2", title="Smart TV LG OLED 55", price=250000.0)
        prev, updated = self._upsert_at(snap, t0 + timedelta(hours=1))
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].alert_type, "price_error")
        self.assertEqual(cands[0].reference_price, 1200000.0)
        self.assertAlmostEqual(cands[0].drop_pct, 79.2, places=1)

    def test_genuine_drop_after_oos_still_fires(self) -> None:
        t0 = datetime(2026, 12, 15, 15, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(product_key="fravega:3", title="Notebook Lenovo ThinkPad", price=1200000.0, in_stock=True), t0)
        self._upsert_at(_make_snap(product_key="fravega:3", title="Notebook Lenovo ThinkPad", price=1200000.0, in_stock=True), t0 + timedelta(hours=3, minutes=50))
        self._upsert_at(_make_snap(product_key="fravega:3", title="Notebook Lenovo ThinkPad", price=1200000.0, in_stock=False), t0 + timedelta(hours=4))

        snap = _make_snap(product_key="fravega:3", title="Notebook Lenovo ThinkPad", price=250000.0, in_stock=True)
        prev, updated = self._upsert_at(snap, t0 + timedelta(hours=4, minutes=30))
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].alert_type, "price_error")
        self.assertIn("al volver a tener stock", cands[0].reason)

    def test_sustained_inflation_then_genuine_drop_fires(self) -> None:
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(product_key="fravega:4", title="Consola PlayStation 5", price=500000.0), t0)
        self._upsert_at(_make_snap(product_key="fravega:4", title="Consola PlayStation 5", price=500000.0), t0 + timedelta(days=9, hours=23))
        self._upsert_at(_make_snap(product_key="fravega:4", title="Consola PlayStation 5", price=700000.0), t0 + timedelta(days=10))
        self._upsert_at(_make_snap(product_key="fravega:4", title="Consola PlayStation 5", price=700000.0), t0 + timedelta(days=11, hours=23))

        snap = _make_snap(product_key="fravega:4", title="Consola PlayStation 5", price=200000.0)
        prev, updated = self._upsert_at(snap, t0 + timedelta(days=12))
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].alert_type, "price_error")
        self.assertEqual(cands[0].reference_price, 700000.0)

    def test_genuine_repeat_flash_sale_still_fires(self) -> None:
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(product_key="fravega:5", title="Sintetizador Korg Minilogue XD", price=1000000.0), t0)
        self._upsert_at(_make_snap(product_key="fravega:5", title="Sintetizador Korg Minilogue XD", price=1000000.0), t0 + timedelta(days=2, hours=23))
        self._upsert_at(_make_snap(product_key="fravega:5", title="Sintetizador Korg Minilogue XD", price=300000.0), t0 + timedelta(days=3))
        self._upsert_at(_make_snap(product_key="fravega:5", title="Sintetizador Korg Minilogue XD", price=1000000.0), t0 + timedelta(days=3, hours=1))
        self._upsert_at(_make_snap(product_key="fravega:5", title="Sintetizador Korg Minilogue XD", price=1000000.0), t0 + timedelta(days=4, hours=23))

        snap = _make_snap(product_key="fravega:5", title="Sintetizador Korg Minilogue XD", price=300000.0)
        prev, updated = self._upsert_at(snap, t0 + timedelta(days=5))
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].alert_type, "price_error")

    def test_unconfirmed_single_scan_does_not_alert(self) -> None:
        t0 = datetime(2026, 12, 15, 19, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(product_key="pardo:new", title="Heladera Samsung", price=900000.0), t0)
        snap = _make_snap(product_key="pardo:new", title="Heladera Samsung", price=200000.0)
        prev, updated = self._upsert_at(snap, t0 + timedelta(minutes=2))
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(cands, [])

    def test_oos_does_not_spam_duplicate_history_rows(self) -> None:
        t0 = datetime(2026, 12, 15, 19, 0, 0, tzinfo=timezone.utc)
        for i in range(10):
            self._upsert_at(
                _make_snap(product_key="oncity:11239", title="Smart TV", price=809999.0, in_stock=False),
                t0 + timedelta(minutes=i * 2),
            )
        hist = self.db.get_product_history("oncity:11239")
        self.assertEqual(len(hist), 1)

    def test_placeholder_reference_50m_suppressed(self) -> None:
        t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(
            _make_snap(product_key="samsung:odyssey", title="Monitor Samsung Odyssey G3 27", price=50_000_000.0),
            t0,
        )
        self._upsert_at(
            _make_snap(product_key="samsung:odyssey", title="Monitor Samsung Odyssey G3 27", price=50_000_000.0),
            t0 + timedelta(hours=8),
        )
        snap = _make_snap(product_key="samsung:odyssey", title="Monitor Samsung Odyssey G3 27", price=399_999.0)
        prev, updated = self._upsert_at(snap, t0 + timedelta(hours=10))
        cands = evaluate_snapshot(snap, prev, updated, self.settings, [])
        self.assertEqual(cands, [])

    def test_create_alert_if_not_suppressed_dedups_unchanged(self) -> None:
        from app.models import AlertCandidate

        cand = AlertCandidate(
            product_key="oncity:162402",
            store_id="oncity",
            store_name="OnCity",
            title="Smart TV 55",
            url="https://www.oncity.com/tv/p",
            image_url="",
            seller_name="",
            is_official_seller=True,
            alert_type="historical_drop",
            severity="high",
            price=450_000.0,
            reference_price=1_050_000.0,
            drop_pct=57.1,
            reason="Test drop",
            score=80,
        )
        first = self.db.create_alert_if_not_suppressed(cand, cooldown_hours=6.0)
        second = self.db.create_alert_if_not_suppressed(cand, cooldown_hours=6.0)
        self.assertIsNotNone(first)
        self.assertIsNone(second)

        err_cand = AlertCandidate(
            **{**cand.__dict__, "alert_type": "price_error", "severity": "critical"}
        )
        self.assertIsNotNone(self.db.create_alert_if_not_suppressed(err_cand, cooldown_hours=6.0))
        self.assertIsNone(self.db.create_alert_if_not_suppressed(err_cand, cooldown_hours=6.0))

    def test_get_product_history_returns_latest_rows_asc(self) -> None:
        t0 = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
        for i in range(150):
            price = 100_000.0 + (i * 100.0)
            self._upsert_at(
                _make_snap(product_key="fravega:hist150", title="Notebook Test", price=price),
                t0 + timedelta(minutes=i * 5),
            )
        hist = self.db.get_product_history("fravega:hist150", limit=120)
        self.assertEqual(len(hist), 120)
        prices = [float(r["price"]) for r in hist]
        self.assertEqual(prices, sorted(prices))
        self.assertEqual(prices[0], 103_000.0)
        self.assertEqual(prices[-1], 114_900.0)

    def test_compact_and_prune_preserve_latest_row(self) -> None:
        t0 = datetime(2026, 10, 1, 0, 0, 0, tzinfo=timezone.utc)
        self._upsert_at(_make_snap(product_key="pardo:comp1", price=50_000.0), t0)
        # Inject duplicate legacy rows directly
        with self.db._lock, self.db._conn:
            for j in range(1, 5):
                self.db._conn.execute(
                    "INSERT INTO price_history (product_key, price, list_price, in_stock, recorded_at, duration_sec) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("pardo:comp1", 50_000.0, 50_000.0, 1, (t0 + timedelta(hours=j)).isoformat(timespec="seconds"), 3600.0),
                )
        removed = self.db.compact_duplicate_history()
        self.assertEqual(removed, 4)
        hist = self.db.get_product_history("pardo:comp1", limit=10)
        self.assertEqual(len(hist), 1)
        self.db.prune_old_history(days=1)
        self.assertEqual(len(self.db.get_product_history("pardo:comp1", limit=10)), 1)


if __name__ == "__main__":
    unittest.main()
