from __future__ import annotations

import unittest

from app.adapters.base import (
    is_non_ars_currency,
    is_placeholder_price,
    is_valid_store_host,
    normalize_list_price,
    parse_ar_price,
    sanitize_http_url,
)
from app.stores_catalog import DEFAULT_STORES


class AdapterParsersTests(unittest.TestCase):
    def test_vtex_official_tokens_no_bare_1(self) -> None:
        for store in DEFAULT_STORES:
            if store.get("adapter") == "vtex":
                tokens = [str(t).strip().lower() for t in store.get("official_seller_tokens", [])]
                self.assertNotIn("1", tokens, f"Store {store['id']} still has bare '1' official token")

    def test_parse_ar_price(self) -> None:
        self.assertEqual(parse_ar_price("$ 1.234.567,89"), 1234567.89)
        self.assertEqual(parse_ar_price("1.299.999"), 1299999.0)
        self.assertEqual(parse_ar_price("450000"), 450000.0)
        self.assertEqual(parse_ar_price(899999.5, is_json_numeric=True), 899999.5)
        self.assertEqual(parse_ar_price("Consultar"), 0.0)
        self.assertEqual(parse_ar_price(""), 0.0)

    def test_url_sanitization_and_ssrf_host_guard(self) -> None:
        self.assertEqual(sanitize_http_url("javascript:alert(1)"), "")
        self.assertEqual(sanitize_http_url("file:///C:/Windows/win.ini"), "")
        self.assertEqual(sanitize_http_url("https://www.fravega.com/p/test"), "https://www.fravega.com/p/test")

        self.assertTrue(is_valid_store_host("https://www.fravega.com/p/123", "www.fravega.com"))
        self.assertTrue(is_valid_store_host("https://tienda.fravega.com/p/123", "fravega.com"))
        self.assertFalse(is_valid_store_host("https://fravega.com.evil.com/p/123", "fravega.com"))
        self.assertFalse(is_valid_store_host("https://127.0.0.1:8765/api/status", "fravega.com"))

    def test_list_price_and_placeholder_guards(self) -> None:
        self.assertTrue(is_placeholder_price(99_999_999.0))
        self.assertTrue(is_placeholder_price(9_999_999.0))
        self.assertFalse(is_placeholder_price(899_999.0))

        self.assertTrue(is_non_ars_currency("USD", ""))
        self.assertFalse(is_non_ars_currency("ARS", "$ 100.000"))

        self.assertIsNone(normalize_list_price(500_000.0, 400_000.0))
        self.assertIsNone(normalize_list_price(500_000.0, 50_000_000.0))
        self.assertEqual(normalize_list_price(500_000.0, 750_000.0), 750_000.0)


if __name__ == "__main__":
    unittest.main()
