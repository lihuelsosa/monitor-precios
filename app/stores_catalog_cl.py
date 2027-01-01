from __future__ import annotations

from typing import Any


CL_ML_CATEGORIES: list[dict[str, Any]] = [
    {"label": "Notebooks", "category": "MLC1648", "limit": 50},
    {"label": "Celulares", "category": "MLC1055", "limit": 50},
    {"label": "Televisores", "category": "MLC1002", "limit": 50},
    {"label": "Consolas", "category": "MLC4556", "limit": 50},
    {"label": "Tarjetas de Video", "category": "MLC9761", "limit": 50},
]


CL_STORES: list[dict[str, Any]] = [
    {
        "id": "abcdin_cl",
        "name": "Abcdin",
        "adapter": "abcdin_html",
        "enabled": True,
        "country": "CL",
        "currency": "CLP",
        "base_url": "https://www.abc.cl",
        "official_seller_tokens": ["abcdin", "abc"],
        "queries": [
            {"label": "Notebooks", "text": "notebook", "fast": True},
            {"label": "Celulares", "text": "celular", "fast": True},
            {"label": "Televisores", "text": "televisor", "fast": True},
            {"label": "Consolas", "text": "consola", "fast": True},
            {"label": "Monitores", "text": "monitor", "fast": True},
        ],
    },
    {
        "id": "mercadolibre_cl",
        "name": "Mercado Libre Chile",
        "adapter": "mercadolibre",
        "enabled": False,
        "requires_auth": True,
        "country": "CL",
        "currency": "CLP",
        "site_id": "MLC",
        "base_url": "https://www.mercadolibre.cl",
        "official_seller_tokens": [],
        "queries": [],
    },
]
