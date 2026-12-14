from .base import StoreAdapter
from .compragamer import CompraGamerAdapter
from .hardgamers import HardGamersAdapter
from .mercadolibre import MercadoLibreAdapter
from .vtex import VtexAdapter

__all__ = [
    "StoreAdapter",
    "VtexAdapter",
    "CompraGamerAdapter",
    "HardGamersAdapter",
    "MercadoLibreAdapter",
]
