from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ProductSnapshot:
    store_id: str
    store_name: str
    external_id: str
    title: str
    price: float
    list_price: float | None
    currency: str = "ARS"
    in_stock: bool = True
    stock_qty: int | None = None
    url: str = ""
    image_url: str = ""
    category: str = ""
    brand: str = ""
    seller_name: str = ""
    is_official_seller: bool = True
    max_csi: int = 0
    csi_value: float = 0.0
    cart_url: str = ""
    ean: str = ""
    raw_meta: dict[str, Any] = field(default_factory=dict)

    @property
    def product_key(self) -> str:
        return f"{self.store_id}:{self.external_id}"

    @property
    def list_discount_pct(self) -> float:
        if (
            not self.list_price
            or not math.isfinite(self.price)
            or not math.isfinite(self.list_price)
            or self.list_price <= self.price
            or self.price <= 0
        ):
            return 0.0
        return round((1.0 - (self.price / self.list_price)) * 100.0, 1)


@dataclass
class AlertCandidate:
    product_key: str
    store_id: str
    store_name: str
    title: str
    url: str
    image_url: str
    seller_name: str
    is_official_seller: bool
    alert_type: str  # "price_error" | "digit_error" | "market_outlier" | "spec_outlier" | "csi_deal" | "historical_drop" | "list_discount" | "watchlist_hit"
    severity: str    # "critical" | "high" | "medium"
    price: float
    reference_price: float
    drop_pct: float
    reason: str
    score: int = 50
    max_csi: int = 0
    csi_value: float = 0.0
    cart_url: str = ""
    error_tag: str = ""
    liquidity: str = "media"
    fulfillment_tier: str = "media"  # "alta" | "media" | "baja"
    margin_ars: float = 0.0
    stock_qty: int | None = None
    rule_id: int | None = None
