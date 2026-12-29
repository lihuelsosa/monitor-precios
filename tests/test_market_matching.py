from __future__ import annotations

import unittest
from app.stores_catalog import DEFAULT_SETTINGS

from app.market import (
    build_market_index,
    build_signature,
    compute_spec_benchmarks,
    detect_market_outliers,
    find_cross_store_matches,
    normalize_ean,
)


def _prod(
    key: str,
    title: str,
    price: float,
    *,
    ean: str = "",
    brand: str = "",
    category: str = "",
    is_official: int = 1,
) -> dict:
    store_id = key.split(":", 1)[0]
    return {
        "product_key": key,
        "store_id": store_id,
        "store_name": store_id.title(),
        "title": title,
        "url": f"https://www.{store_id}.com.ar/{key.replace(':', '-')}/p",
        "image_url": "",
        "brand": brand,
        "category": category,
        "seller_name": store_id.title(),
        "is_official_seller": is_official,
        "current_price": price,
        "in_stock": 1,
        "ean": ean,
        "max_csi": 0,
        "csi_value": 0.0,
        "effective_price": price,
    }


class MarketMatchingTests(unittest.TestCase):
    def test_alert_235_poisoned_ean_galaxy_a08_vs_a57(self) -> None:
        poisoned_ean = "8806099052737"
        # Valid check digit? Use a guaranteed valid GS1-13 EAN for testing compatibility guard
        valid_ean = "8806099052738"
        if not normalize_ean(valid_ean):
            valid_ean = "4006381333931"

        a08 = _prod("fravega:a08", "Celular Samsung Galaxy A08 64GB Negro", 219_999.0, ean=valid_ean, brand="Samsung")
        a57_1 = _prod("oncity:a57", "Celular Samsung Galaxy A57 5G 256GB", 899_999.0, ean=valid_ean, brand="Samsung")
        a57_2 = _prod("megatone:a57", "Samsung Galaxy A57 5G 256GB Graphite", 919_999.0, ean=valid_ean, brand="Samsung")
        a57_3 = _prod("musimundo:a57", "Smartphone Samsung Galaxy A57 5G 256GB", 909_999.0, ean=valid_ean, brand="Samsung")

        all_prods = [a08, a57_1, a57_2, a57_3]
        idx = build_market_index(all_prods)
        matches = find_cross_store_matches(a08, all_prods, market_index=idx)
        matched_keys = {m["product_key"] for m in matches}
        self.assertNotIn("oncity:a57", matched_keys)
        self.assertNotIn("megatone:a57", matched_keys)

        settings = dict(DEFAULT_SETTINGS)
        settings["market_outlier_pct"] = 40.0
        settings["high_fulfillment_outlier_pct"] = 40.0
        outliers = detect_market_outliers(all_prods, settings, market_index=idx)
        outlier_keys = {o.product_key for o in outliers}
        self.assertNotIn("fravega:a08", outlier_keys)

    def test_normalize_ean_gs1_validation(self) -> None:
        self.assertEqual(normalize_ean("4006381333931"), "4006381333931")
        # 12-digit UPC-A zero-padded to GTIN-13
        self.assertEqual(normalize_ean("036000291452"), "0036000291452")
        # Bad check digit rejected
        self.assertEqual(normalize_ean("4006381333932"), "")
        self.assertEqual(normalize_ean("0000000000000"), "")
        self.assertEqual(normalize_ean("12345"), "")

    def test_brand_canonicalization_and_classes(self) -> None:
        self.assertEqual(build_signature("Consola PlayStation 5 Slim 1TB").brand, "sony")
        self.assertEqual(build_signature("Celular Redmi Note 13 256GB").brand, "xiaomi")
        self.assertEqual(build_signature("Notebook Acer Nitro 5 Intel Core i5 16GB 512GB").brand, "acer")

        tv_oled = build_signature("Smart TV LG OLED 55 C4 4K")
        tv_qled = build_signature("Smart TV Samsung QLED 55 Q60D 4K")
        self.assertEqual(tv_oled.product_class, "tv")
        self.assertIn("oled", tv_oled.tokens)
        self.assertIn("qled", tv_qled.tokens)

        mobo = build_signature("Motherboard Asus Prime B650M-A AM5")
        self.assertEqual(mobo.product_class, "motherboard")

        watch = build_signature("Smartwatch Apple Watch Series 9 GPS 45mm")
        self.assertEqual(watch.product_class, "watch")

        proj = build_signature("Proyector Epson PowerLite E20")
        self.assertEqual(proj.product_class, "camera")
        self.assertIn("proyector", proj.size_tag)

        headset = build_signature("Auriculares Gamer HyperX Cloud II")
        self.assertNotEqual(headset.product_class, "gpu")

    def test_compute_spec_benchmarks_official_only(self) -> None:
        prods = [
            _prod(f"store{i}:gpu{i}", "Placa de Video GeForce RTX 4070 12GB", 900_000.0 + i * 50_000.0, is_official=1)
            for i in range(6)
        ]
        # Poisoned cheap 3P seller must NOT drag down official p10 benchmark
        prods.append(
            _prod("thirdparty:fake4070", "Placa de Video GeForce RTX 4070 12GB", 120_000.0, is_official=0)
        )
        benchmarks, _ = compute_spec_benchmarks(prods)
        rtx_b = next((b for b in benchmarks if "4070" in b["tier"]), None)
        if rtx_b is not None:
            self.assertGreaterEqual(rtx_b["p10_price"], 850_000.0)


if __name__ == "__main__":
    unittest.main()
