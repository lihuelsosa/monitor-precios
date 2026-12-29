from .base import StoreAdapter
from .compragamer import CompraGamerAdapter
from .hardgamers import HardGamersAdapter
from .hcm import HcmMusicAdapter
from .magento import MagentoGqlAdapter
from .megatone import MegatoneAdapter
from .mercadolibre import MercadoLibreAdapter
from .tiendanube import TiendanubeAdapter
from .vtex import VtexAdapter
from .woocommerce import WooStoreAdapter

__all__ = [
    "StoreAdapter",
    "VtexAdapter",
    "CompraGamerAdapter",
    "HardGamersAdapter",
    "MercadoLibreAdapter",
    "TiendanubeAdapter",
    "WooStoreAdapter",
    "HcmMusicAdapter",
    "MagentoGqlAdapter",
    "MegatoneAdapter",
]
