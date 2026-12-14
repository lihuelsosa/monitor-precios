from __future__ import annotations

import re
import statistics
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .models import AlertCandidate

KNOWN_BRANDS: tuple[str, ...] = (
    "samsung", "motorola", "apple", "xiaomi", "redmi", "poco", "realme", "oppo", "honor",
    "lg", "tcl", "philips", "sony", "hisense", "noblex", "philco", "bgh", "hitachi", "rca",
    "sansei", "kodak", "hyundai", "kanji", "enova", "quint", "jvc", "panasonic", "sharp",
    "lenovo", "hp", "asus", "acer", "dell", "msi", "gigabyte", "asrock", "zotac", "pny",
    "palit", "sapphire", "xfx", "powercolor", "inno3d", "galax", "amd", "intel", "nvidia",
    "nintendo", "playstation", "xbox", "valve", "jbl", "bose", "sennheiser", "audio-technica",
    "logitech", "hyperx", "razer", "corsair", "redragon", "steelseries", "kingston", "crucial",
    "sandisk", "seagate", "toshiba", "viewsonic", "benq", "aoc", "exo", "gfast", "bangho",
    "epson", "canon", "nikon", "dji", "gopro", "whirlpool", "drean", "patrick", "gafa",
    "midea", "carrier", "surrey", "electrolux", "atma", "liliana", "oster", "moulinex",
    "nespresso", "delonghi", "braun", "garmin", "huawei", "zte", "nubia", "tcl", "infinix",
)

STOPWORDS: set[str] = {
    "de", "del", "la", "el", "los", "las", "para", "con", "sin", "en", "por", "un", "una",
    "y", "o", "a", "al", "tv", "smart", "led", "celular", "smartphone", "liberado", "notebook",
    "laptop", "monitor", "placa", "video", "procesador", "consola", "auricular", "auriculares",
    "negro", "blanco", "gris", "azul", "rojo", "verde", "plata", "silver", "black", "white",
    "gray", "grey", "gold", "dorado", "rosa", "violeta", "naranja", "beige", "titanio",
    "titanium", "pulgadas", "pulg", "full", "hd", "fhd", "uhd", "4k", "5g", "4g", "wifi",
    "bluetooth", "bt", "usb", "hdmi", "gaming", "gamer", "nuevo", "nueva", "original",
    "oficial", "argentina", "ar", "version", "edicion", "edition", "color", "serie", "series",
    "windows", "android", "google", "free", "dos", "ssd", "ram", "ddr4", "ddr5", "nvme",
}

ACCESSORY_WORDS: set[str] = {
    "funda", "carcasa", "vidrio", "templado", "film", "protector", "hidrogel", "soporte",
    "brazo", "mochila", "maletin", "cable", "adaptador", "cargador", "estuche", "correa",
    "malla", "remoto", "pilas", "repuesto", "cabezal", "cuchilla", "bolsa", "pad", "mousepad",
    "sticker", "skin", "grip", "base", "cooler", "control", "joystick", "dualsense", "juego",
    "game", "volante", "pedales", "kit", "instalacion", "mensula", "mensulas", "cano", "filtro",
    "burlete", "estante", "cajon", "organizador", "limpiador", "riser", "waterblock", "bloque",
    "hub", "dock", "gift", "card", "suscripcion", "garantia", "seguro", "service", "prueba",
    "test", "aro", "tripode", "lampara", "foco", "tira", "antena", "caddy", "sintonizadora",
    "sintonizador", "sodimm", "bisagra", "bateria", "auricular", "auriculares", "headset",
    "microfono", "teclado", "mouse", "parlante", "webcam", "camara", "remastered", "adventures",
    "edition", "fisico", "cover", "cubierta", "cubiertas", "silicone", "silicona", "hardshell",
    "cobertor", "deflector", "armado", "folio", "sleeve", "case", "bumper", "pouch", "tennis",
    "fever", "mario", "zelda", "fifa", "ea", "fc", "spider", "wolverine",
}

_MODEL_CODE_RE = re.compile(r"^(?=.*[a-z])(?=.*\d)[a-z0-9]{2,}$")
_GPU_NUM_RE = re.compile(r"\b(rtx|gtx|rx)\s*(\d{3,4})\s*(ti|super|xt|xtx)?\b")
_TV_INCH_RE = re.compile(r"\b(24|32|40|42|43|50|55|58|60|65|70|75|77|83|85|98)\b")
_CAPACITY_RE = re.compile(r"\b(\d{1,4})\s*(gb|tb)\b")


_TYPO_MAP: dict[str, str] = {
    "xiami": "xiaomi",
    "xiaom": "xiaomi",
    "samsug": "samsung",
    "samsng": "samsung",
    "samsumg": "samsung",
    "motorla": "motorola",
    "motrola": "motorola",
    "noteboock": "notebook",
    "notebok": "notebook",
    "playstaton": "playstation",
    "playstion": "playstation",
    "nintend": "nintendo",
    "lenov": "lenovo",
    "televisor": "tv",
}


def normalize_str(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    ascii_only = ascii_only.lower()
    ascii_only = re.sub(r"[\"''´`°º]", " ", ascii_only)
    ascii_only = re.sub(r"[^a-z0-9]+", " ", ascii_only)
    # Split common glued tokens like "note17", "17pro", "s26ultra", "55qled"
    ascii_only = re.sub(r"\b(note|edge|moto|redmi|iphone|galaxy|ryzen)(\d+)", r"\1 \2", ascii_only)
    ascii_only = re.sub(r"\b(\d+)(pro|ultra|plus|max|lite|oled|qled|mini)\b", r"\1 \2", ascii_only)
    words = [_TYPO_MAP.get(w, w) for w in ascii_only.split()]
    return " ".join(words).strip()


@dataclass
class ProductSignature:
    product_class: str
    brand: str
    tokens: frozenset[str]
    model_codes: frozenset[str]
    size_tag: str
    cap_tag: str
    is_accessory: bool


def classify_product(title_norm: str, cat_norm: str) -> tuple[str, bool]:
    words = set(title_norm.split())
    # Peripheral / audio / parts check first so "Auriculares PS5" or "Caddy Notebook" never misclassify
    if any(k in title_norm for k in ("auricular", "headphone", "headset", "earbud", "airpods", "buds", "parlante", "soundbar")):
        return "audio", False
    if any(k in words for k in ("caddy", "sintonizadora", "sintonizador", "teclado", "mouse", "webcam", "microfono", "gabinete", "fuente")):
        return "other", True

    is_acc = bool(words & (ACCESSORY_WORDS - {"auricular", "auriculares", "headset", "parlante", "edition"}))

    if any(k in title_norm for k in ("rtx ", "gtx ", "rx ", "geforce", "radeon", "placa de video")) and "notebook" not in title_norm and "pc armada" not in title_norm:
        return "gpu", is_acc

    # Consoles require explicit console markers (avoids PS5/Switch video games!)
    is_console_hardware = (
        ("consola" in words and any(k in title_norm for k in ("playstation 5", "ps5", "xbox", "nintendo switch", "switch")))
        or any(k in title_norm for k in ("ps5 slim", "ps5 pro", "ps5 bundle", "playstation 5 slim", "playstation 5 pro", "playstation 5 edicion", "xbox series x", "xbox series s", "nintendo switch oled", "nintendo switch lite", "nintendo switch 2", "steam deck", "rog ally"))
    )
    if is_console_hardware:
        return "console", is_acc

    if any(k in title_norm for k in ("notebook", "macbook", "chromebook", "ultrabook", "laptop")) and not any(
        w in words for w in ("memoria", "ram", "sodimm", "disco", "ssd", "hdd", "bateria", "cargador", "pantalla", "display", "caddy", "sintonizadora", "bolso", "mochila", "funda", "maletin", "base", "cooler", "soporte")
    ):
        return "notebook", is_acc
    if any(k in title_norm for k in ("smart tv", "televisor", "oled", "qled", "nanocell", "miniled", "android tv", "google tv")) and "monitor" not in title_norm and "stick" not in title_norm and "box" not in title_norm and "sintonizadora" not in title_norm:
        return "tv", is_acc
    if "monitor" in title_norm and "soporte" not in title_norm and "brazo" not in title_norm:
        return "monitor", is_acc
    if any(k in title_norm for k in ("celular", "smartphone", "iphone", "galaxy s", "galaxy a", "galaxy z", "moto g", "moto e", "motorola edge", "razr", "redmi", "poco ")) or "celulares" in cat_norm:
        return "phone", is_acc
    if any(k in title_norm for k in ("procesador", "ryzen ", "core i3", "core i5", "core i7", "core i9", "core ultra", "celeron", "pentium")):
        return "cpu", is_acc
    if "aire acondicionado" in title_norm or ("split" in title_norm and "frigorias" in title_norm):
        return "ac", is_acc
    if "heladera" in title_norm and not any(w in title_norm for w in ("mini", "portatil", "camping", "conservadora")):
        return "fridge", is_acc
    if any(k in title_norm for k in ("tablet", "ipad", "galaxy tab")):
        return "tablet", is_acc
    if any(k in title_norm for k in ("ssd", "nvme", "disco solido", "m 2")):
        return "storage", is_acc
    if any(k in title_norm for k in ("memoria ram", "ddr4", "ddr5")) and "notebook" not in title_norm and "celular" not in title_norm:
        return "ram", is_acc
    return "other", is_acc


def extract_brand(title_norm: str, brand_raw: str) -> str:
    b = normalize_str(brand_raw)
    if b in KNOWN_BRANDS:
        return b
    words = title_norm.split()
    for w in words:
        if w in KNOWN_BRANDS:
            return w
    if "moto" in words and any(x in title_norm for x in ("moto g", "moto e", "moto edge")):
        return "motorola"
    if "iphone" in words or "ipad" in words or "macbook" in words or "airpods" in words:
        return "apple"
    if "galaxy" in words:
        return "samsung"
    if "playstation" in words or "ps5" in words or "dualsense" in words:
        return "sony"
    if "ryzen" in words or "radeon" in words:
        return "amd"
    if "geforce" in words or "rtx" in words:
        return "nvidia"
    return b.split()[0] if b else ""


def build_signature(title: str, brand_raw: str = "", category_raw: str = "") -> ProductSignature:
    title_norm = normalize_str(title)
    cat_norm = normalize_str(category_raw)
    pclass, is_acc = classify_product(title_norm, cat_norm)
    brand = extract_brand(title_norm, brand_raw)

    # Canonicalize GPU model tokens (e.g. "rtx 4070 ti" -> "rtx4070ti")
    model_codes: set[str] = set()
    for m in _GPU_NUM_RE.finditer(title_norm):
        gpu_tok = f"{m.group(1)}{m.group(2)}{m.group(3) or ''}"
        model_codes.add(gpu_tok)

    # Canonicalize capacities (e.g. "256 gb" -> "256gb")
    caps = [f"{m.group(1)}{m.group(2)}" for m in _CAPACITY_RE.finditer(title_norm)]
    cap_tag = max(caps, key=lambda c: int(re.match(r"\d+", c).group(0)) * (1024 if c.endswith("tb") else 1)) if caps else ""

    # TV/Monitor inch size
    size_tag = ""
    if pclass in ("tv", "monitor"):
        m_sz = _TV_INCH_RE.search(title_norm)
        if m_sz:
            size_tag = f"{m_sz.group(1)}in"

    raw_tokens = title_norm.split()
    tokens: set[str] = set()
    for tok in raw_tokens:
        if len(tok) < 2 or tok in STOPWORDS or tok == brand:
            continue
        tokens.add(tok)
        if _MODEL_CODE_RE.match(tok) and not tok.endswith(("gb", "tb", "hz", "mah", "mp", "kg", "cm", "mm", "w")):
            model_codes.add(tok)

    # Merge common 2-token phone/console/cpu model identifiers (e.g., "s 26", "g 15", "edge 70", "iphone 16", "ryzen 7")
    for a, b in zip(raw_tokens, raw_tokens[1:]):
        if a in ("iphone", "galaxy", "edge", "razr", "note", "redmi", "poco", "moto", "tab", "ipad", "switch", "ryzen", "core"):
            if re.match(r"^[a-z]?\d+[a-z0-9]*$", b):
                model_codes.add(f"{a}{b}")

    if "ps5" in raw_tokens or "playstation 5" in title_norm:
        model_codes.add("ps5")
        if "digital" in raw_tokens:
            model_codes.add("ps5digital")
        elif "pro" in raw_tokens:
            model_codes.add("ps5pro")
    if "switch" in raw_tokens and "oled" in raw_tokens:
        model_codes.add("switcholed")
    if "ultra" in raw_tokens:
        model_codes.add("ultra")
    if "pro" in raw_tokens and pclass in ("phone", "console", "tablet", "notebook"):
        model_codes.add("pro")
    if "fe" in raw_tokens and brand == "samsung":
        model_codes.add("fe")

    return ProductSignature(
        product_class=pclass,
        brand=brand,
        tokens=frozenset(tokens),
        model_codes=frozenset(model_codes),
        size_tag=size_tag,
        cap_tag=cap_tag,
        is_accessory=is_acc,
    )


def similarity_score(a: ProductSignature, b: ProductSignature) -> float:
    if a.is_accessory != b.is_accessory:
        return 0.0
    if a.product_class != "other" and b.product_class != "other" and a.product_class != b.product_class:
        return 0.0
    if a.brand and b.brand and a.brand != b.brand:
        return 0.0
    if a.size_tag and b.size_tag and a.size_tag != b.size_tag:
        return 0.0
    # Require compatible primary model codes when both have them
    if a.model_codes and b.model_codes:
        shared_codes = a.model_codes & b.model_codes
        if not shared_codes:
            return 0.0
        code_ratio = len(shared_codes) / max(len(a.model_codes), len(b.model_codes))
    else:
        code_ratio = 0.0

    union_t = a.tokens | b.tokens
    if not union_t:
        return 0.0
    tok_jaccard = len(a.tokens & b.tokens) / len(union_t)

    # Strong bonus for matching brand + storage + exact model codes
    score = tok_jaccard * 0.45 + code_ratio * 0.45
    if a.brand and a.brand == b.brand:
        score += 0.06
    if a.cap_tag and a.cap_tag == b.cap_tag:
        score += 0.06
    elif a.cap_tag and b.cap_tag and a.cap_tag != b.cap_tag:
        score -= 0.12
    return max(0.0, min(1.0, score))


def find_cross_store_matches(
    target: dict[str, Any], all_products: list[dict[str, Any]], limit: int = 12
) -> list[dict[str, Any]]:
    """Find matching in-stock offers of the same model across other stores, sorted cheapest first."""
    t_sig = build_signature(target["title"], target.get("brand", ""), target.get("category", ""))
    t_key = target["product_key"]
    t_price = float(target["current_price"])

    scored: list[tuple[float, dict[str, Any]]] = []
    for p in all_products:
        if p["product_key"] == t_key or not p.get("in_stock") or float(p["current_price"]) <= 0:
            continue
        sig = build_signature(p["title"], p.get("brand", ""), p.get("category", ""))
        sim = similarity_score(t_sig, sig)
        # Require meaningful model match
        if sim >= 0.42:
            p_price = float(p["current_price"])
            diff_pct = round(((p_price - t_price) / t_price) * 100.0, 1) if t_price > 0 else 0.0
            scored.append(
                (
                    sim,
                    {
                        "product_key": p["product_key"],
                        "store_id": p["store_id"],
                        "store_name": p["store_name"],
                        "seller_name": p.get("seller_name", ""),
                        "title": p["title"],
                        "url": p["url"],
                        "current_price": p_price,
                        "diff_pct": diff_pct,
                        "similarity": round(sim * 100),
                    },
                )
            )

    # Prioritize high similarity first, keep top candidates, then sort by price ascending
    scored.sort(key=lambda x: (-x[0], x[1]["current_price"]))
    top = [item for _, item in scored[:limit]]
    top.sort(key=lambda x: x["current_price"])
    return top


def detect_market_outliers(
    all_products: list[dict[str, Any]], settings: dict[str, Any]
) -> list[AlertCandidate]:
    """Cross-store outlier bug detector: catches items priced >= X% below tight multi-store consensus."""
    if not settings.get("market_outlier_enabled", True):
        return []

    outlier_pct = float(settings.get("market_outlier_pct", 55.0))
    # Build buckets by (product_class, brand, primary_model_code) for O(N) fast grouping
    buckets: dict[tuple[str, str, str], list[tuple[dict[str, Any], ProductSignature]]] = defaultdict(list)

    for p in all_products:
        if not p.get("in_stock") or float(p["current_price"]) <= 0:
            continue
        sig = build_signature(p["title"], p.get("brand", ""), p.get("category", ""))
        if sig.is_accessory or sig.product_class == "other" or not sig.brand or not sig.model_codes:
            continue
        # Only use strong model codes (length >= 3 and contains at least one digit)
        strong_codes = [c for c in sig.model_codes if len(c) >= 3 and any(ch.isdigit() for ch in c)]
        if not strong_codes:
            continue
        # Primary key combines class + brand + sorted strong codes + size_tag
        primary = "|".join(sorted(strong_codes)[:2])
        if sig.size_tag:
            primary += f"|{sig.size_tag}"
        if sig.cap_tag and sig.product_class in ("phone", "tablet", "storage"):
            primary += f"|{sig.cap_tag}"
        buckets[(sig.product_class, sig.brand, primary)].append((p, sig))

    candidates: list[AlertCandidate] = []
    seen_keys: set[str] = set()

    for (_pclass, _brand, _code), group in buckets.items():
        if len(group) < 3:
            continue
        # Require at least 2 distinct stores in the bucket
        distinct_stores = {p["store_id"] for p, _ in group}
        if len(distinct_stores) < 2:
            continue

        for target_p, target_sig in group:
            pk = target_p["product_key"]
            if pk in seen_keys:
                continue
            t_price = float(target_p["current_price"])

            # Peers must be from OTHER stores (or distinct sellers in HardGamers) and closely match
            peer_prices: list[float] = []
            peer_stores: set[str] = set()
            for other_p, other_sig in group:
                if other_p["product_key"] == pk:
                    continue
                same_retailer = (
                    other_p["store_id"] == target_p["store_id"]
                    and (other_p.get("seller_name") or "").lower() == (target_p.get("seller_name") or "").lower()
                )
                if same_retailer:
                    continue
                if similarity_score(target_sig, other_sig) >= 0.62:
                    peer_prices.append(float(other_p["current_price"]))
                    peer_stores.add(f"{other_p['store_id']}:{other_p.get('seller_name', '')}")

            if len(peer_stores) < 2 or len(peer_prices) < 2:
                continue

            # Ensure peer consensus itself is tight (prevents mixed-tier false positives)
            peer_med = float(statistics.median(peer_prices))
            min_ref = float(settings.get("min_reference_price_ars", 200000.0))
            if peer_med < min_ref:
                continue
            if max(peer_prices) / max(1.0, min(peer_prices)) > 2.3:
                continue

            if t_price < peer_med:
                drop_pct = round((1.0 - t_price / peer_med) * 100.0, 1)
                if drop_pct >= outlier_pct:
                    seen_keys.add(pk)
                    severity = "critical" if drop_pct >= 65.0 else "high"
                    score = min(99, int(55 + drop_pct * 0.45 + (6 if target_p.get("is_official_seller") else 0)))
                    candidates.append(
                        AlertCandidate(
                            product_key=pk,
                            store_id=target_p["store_id"],
                            store_name=target_p["store_name"],
                            title=target_p["title"],
                            url=target_p["url"],
                            image_url=target_p.get("image_url", ""),
                            seller_name=target_p.get("seller_name", ""),
                            is_official_seller=bool(target_p.get("is_official_seller", 1)),
                            alert_type="market_outlier",
                            severity=severity,
                            price=t_price,
                            reference_price=round(peer_med, 2),
                            drop_pct=drop_pct,
                            reason=f"Anomalía de mercado: {drop_pct:.1f}% debajo de {len(peer_stores)} tiendas comparables",
                            score=score,
                            max_csi=int(target_p.get("max_csi") or 0),
                            csi_value=float(target_p.get("csi_value") or 0.0),
                            cart_url=str(target_p.get("cart_url") or ""),
                            stock_qty=target_p.get("stock_qty"),
                        )
                    )

    return candidates


def compute_market_opportunities(
    all_products: list[dict[str, Any]],
    *,
    min_savings_pct: float = 30.0,
    min_market_median: float = 200000.0,
    limit: int = 80,
) -> list[dict[str, Any]]:
    """Find top verified cross-store bargains (priced noticeably below tight consensus of >=2 other stores)."""
    buckets: dict[tuple[str, str, str], list[tuple[dict[str, Any], ProductSignature]]] = defaultdict(list)

    for p in all_products:
        if not p.get("in_stock") or float(p["current_price"]) <= 0:
            continue
        sig = build_signature(p["title"], p.get("brand", ""), p.get("category", ""))
        if sig.is_accessory or sig.product_class == "other" or not sig.brand or not sig.model_codes:
            continue
        strong_codes = [c for c in sig.model_codes if len(c) >= 3 and any(ch.isdigit() for ch in c)]
        if not strong_codes:
            continue
        primary = "|".join(sorted(strong_codes)[:2])
        if sig.size_tag:
            primary += f"|{sig.size_tag}"
        if sig.cap_tag and sig.product_class in ("phone", "tablet", "storage"):
            primary += f"|{sig.cap_tag}"
        buckets[(sig.product_class, sig.brand, primary)].append((p, sig))

    deals: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    for (_pclass, _brand, _code), group in buckets.items():
        if len(group) < 3:
            continue
        if len({p["store_id"] for p, _ in group}) < 2:
            continue

        for target_p, target_sig in group:
            pk = target_p["product_key"]
            if pk in seen_keys:
                continue
            t_price = float(target_p["current_price"])
            peer_prices: list[float] = []
            peer_stores: set[str] = set()

            for other_p, other_sig in group:
                if other_p["product_key"] == pk:
                    continue
                same_retailer = (
                    other_p["store_id"] == target_p["store_id"]
                    and (other_p.get("seller_name") or "").lower() == (target_p.get("seller_name") or "").lower()
                )
                if same_retailer:
                    continue
                if similarity_score(target_sig, other_sig) >= 0.62:
                    peer_prices.append(float(other_p["current_price"]))
                    peer_stores.add(f"{other_p['store_id']}:{other_p.get('seller_name', '')}")

            if len(peer_stores) < 2 or len(peer_prices) < 2:
                continue
            peer_med = float(statistics.median(peer_prices))
            if peer_med < min_market_median or max(peer_prices) / max(1.0, min(peer_prices)) > 2.3:
                continue
            if t_price >= peer_med:
                continue

            savings_pct = round((1.0 - t_price / peer_med) * 100.0, 1)
            if savings_pct >= min_savings_pct:
                seen_keys.add(pk)
                deals.append(
                    {
                        "product_key": pk,
                        "store_id": target_p["store_id"],
                        "store_name": target_p["store_name"],
                        "seller_name": target_p.get("seller_name", ""),
                        "is_official_seller": bool(target_p.get("is_official_seller", 1)),
                        "title": target_p["title"],
                        "url": target_p["url"],
                        "cart_url": target_p.get("cart_url", ""),
                        "image_url": target_p.get("image_url", ""),
                        "current_price": t_price,
                        "market_median": round(peer_med, 2),
                        "savings_pct": savings_pct,
                        "savings_ars": round(peer_med - t_price, 2),
                        "peer_count": len(peer_stores),
                        "max_csi": int(target_p.get("max_csi") or 0),
                        "csi_value": float(target_p.get("csi_value") or 0.0),
                        "kind": "market_deal",
                    }
                )

    deals.sort(key=lambda x: (-x["savings_pct"], -x["savings_ars"]))
    return deals[:limit]


# ---------- Self-Calibrating Spec-Tier p10 Outlier Detector ----------
_SPEC_HARD_BANNED: frozenset[str] = frozenset(
    ACCESSORY_WORDS
    | {
        "retro", "mini", "juguete", "portatil", "manual", "libro", "revista", "poster",
        "caja", "vacia", "usado", "usada", "reacondicionado", "refurbished", "outlet",
        "combo", "pc", "armada", "desktop", "escritorio", "all", "one", "aio",
        "watch", "smartwatch", "buds", "airpods", "tab", "tablet", "ipad", "stick", "box",
        "reproductor", "proyector", "impresora", "scanner", "router", "modem", "teclado",
        "mouse", "parlante", "barra", "soundbar", "silla", "escritorio", "mesa", "rack",
        "mueble", "funda", "protector", "vidrio", "templado", "silicone", "silicona",
        "cover", "cubierta", "cubiertas", "cobertor", "hardshell", "sleeve", "case",
        "juego", "game", "fisico", "digital", "codigo", "card", "gift", "plus", "pass",
        "control", "joystick", "dualsense", "joycon", "volante", "pedales", "vr",
        "memoria", "ram", "sodimm", "disco", "hdd", "bateria", "cargador", "pantalla",
        "display", "flex", "bisagra", "caddy", "sintonizadora", "armado", "servicio",
        "soporte", "brazo", "mensula", "mensulas", "deflector", "repuesto", "filtro",
        "mario", "zelda", "fifa", "fc25", "fc26", "wolverine", "spider", "horizon", "gran", "turismo",
        "sonic", "pokemon", "kirby", "metroid", "splatoon", "minecraft", "fortnite", "gta",
        "call", "duty", "resident", "evil", "astro", "bot", "god", "war", "elden", "ring",
    }
)

_HAS_STORAGE_OR_RAM_RE = re.compile(r"\b(4|6|8|12|16|24|32|64|128|256|512)\s*gb\b|\b(1|2|4)\s*tb\b|\bssd\b")
_GPU_TIER_RE = re.compile(r"\b(rtx\s*4060|rtx\s*4070|rtx\s*5060|rtx\s*5070|rtx\s*5080|rtx\s*5090|rx\s*7700|rx\s*7800|rx\s*7900|rx\s*9070)\b")
_MONITOR_HZ_RE = re.compile(r"\b(144|165|170|180|200|240|280|300|360)\s*hz\b")


def classify_strict_spec_tier(title: str, brand_raw: str = "", category_raw: str = "") -> str | None:
    """Assign ONLY unmistakable high-ticket main electronics products to a tight spec tier."""
    tn = normalize_str(title)
    words = set(tn.split())

    # Allow "digital" only for PlayStation 5 Console edition ("consola ps5 edicion digital")
    banned_here = _SPEC_HARD_BANNED - ({"digital"} if "consola" in words else set())
    if words & banned_here:
        return None

    # 1. Placas de Video RTX / RX (must NOT be a notebook or desktop)
    m_gpu = _GPU_TIER_RE.search(tn)
    if m_gpu and "notebook" not in words and "laptop" not in words and "macbook" not in words:
        if any(k in tn for k in ("gb", "gddr", "geforce", "radeon", "placa", "vga")):
            code = re.sub(r"\s+", " ", m_gpu.group(1)).upper()
            return f"Placa {code}"

    # 2. Consolas principales (strictly requires explicit console hardware phrase!)
    if ("consola" in words and any(k in tn for k in ("playstation 5", "ps5"))) or any(
        k in tn for k in ("ps5 slim", "ps5 pro", "playstation 5 slim", "playstation 5 pro")
    ):
        return "Consola PlayStation 5"
    if "consola" in words and "nintendo switch" in tn and "oled" in words:
        return "Consola Switch OLED"
    if "xbox series x" in tn or "xbox series s" in tn:
        return "Consola Xbox Series"

    # 3. Smart TVs by exact inch bracket (43", 50", 55", 65", 75")
    if any(k in tn for k in ("smart tv", "tv led", "tv qled", "tv oled", "tv 4k", "tv uhd", "tv google", "tv android", "tv nanocell", "tv miniled", "tv")):
        if "monitor" not in words:
            m_sz = _TV_INCH_RE.search(tn)
            if m_sz and m_sz.group(1) in ("43", "50", "55", "65", "75"):
                sz = m_sz.group(1)
                if "oled" in words:
                    return f"Smart TV {sz}\" OLED"
                return f"Smart TV {sz}\""

    # 4. Notebooks by CPU tier (requires notebook/macbook + RAM/SSD marker!)
    if "macbook" in words and any(k in words for k in ("air", "pro", "m1", "m2", "m3", "m4", "m5")):
        return "MacBook"
    if ("notebook" in words or "laptop" in words) and _HAS_STORAGE_OR_RAM_RE.search(tn):
        if any(k in tn for k in ("core i7", "i7 ", "core ultra 7")):
            return "Notebook Core i7"
        if any(k in tn for k in ("core i5", "i5 ", "core ultra 5")):
            return "Notebook Core i5"
        if any(k in tn for k in ("ryzen 7", " r7 ")):
            return "Notebook Ryzen 7"
        if any(k in tn for k in ("ryzen 5", " r5 ")):
            return "Notebook Ryzen 5"
        if any(k in tn for k in ("core i3", "i3 ", "ryzen 3", " r3 ")):
            return "Notebook i3 / Ryzen 3"

    # 5. Flagship Smartphones (requires explicit storage capacity like 128gb/256gb/512gb/1tb!)
    if _HAS_STORAGE_OR_RAM_RE.search(tn):
        if re.search(r"\biphone\s*1[5-7]\b", tn):
            return "iPhone 15 / 16 / 17"
        if re.search(r"\bgalaxy\s*s\s*2[4-6]\b", tn) and "fe" not in words:
            return "Samsung Galaxy S24-S26"
        if re.search(r"\b(motorola|moto)\s*edge\s*[5-7]0\b", tn):
            return "Motorola Edge"

    # 6. Monitores Gamer 144Hz+
    if "monitor" in words and _MONITOR_HZ_RE.search(tn):
        return "Monitor Gamer 144Hz+"

    return None


def compute_spec_benchmarks(
    all_products: list[dict[str, Any]],
    *,
    outlier_ratio: float = 0.40,
    min_group_size: int = 4,
    min_p10_ars: float = 280000.0,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Compute live p10/median benchmarks and tripwire prices across strict electronics spec tiers."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in all_products:
        if not p.get("in_stock") or float(p["current_price"]) <= 0:
            continue
        tier = classify_strict_spec_tier(p["title"], p.get("brand", ""), p.get("category", ""))
        if tier:
            groups[tier].append(p)

    benchmarks: list[dict[str, Any]] = []
    valid_groups: dict[str, list[dict[str, Any]]] = {}

    for tier, items in sorted(groups.items()):
        if len(items) < min_group_size:
            continue
        prices = sorted(float(x["current_price"]) for x in items)
        p10_idx = max(0, int(len(prices) * 0.10))
        p10 = prices[p10_idx]
        med = float(statistics.median(prices))
        if p10 < min_p10_ars:
            continue
        tripwire = round(p10 * outlier_ratio, 2)
        benchmarks.append(
            {
                "tier": tier,
                "count": len(items),
                "min_price": prices[0],
                "p10_price": p10,
                "median_price": med,
                "tripwire_price": tripwire,
            }
        )
        valid_groups[tier] = items

    benchmarks.sort(key=lambda b: -b["median_price"])
    return benchmarks, valid_groups


def detect_spec_tier_outliers(
    all_products: list[dict[str, Any]], settings: dict[str, Any]
) -> tuple[list[AlertCandidate], list[dict[str, Any]]]:
    """Detect brand-new or exclusive SKUs priced <= 40% of live p10 of their own spec tier."""
    ratio = float(settings.get("spec_outlier_ratio", 0.40))
    min_ref = max(250000.0, float(settings.get("min_reference_price_ars", 200000.0)))
    benchmarks, valid_groups = compute_spec_benchmarks(
        all_products, outlier_ratio=ratio, min_group_size=4, min_p10_ars=min_ref
    )
    if not settings.get("spec_outlier_enabled", True):
        return [], benchmarks

    candidates: list[AlertCandidate] = []
    for bm in benchmarks:
        tier = bm["tier"]
        tripwire = bm["tripwire_price"]
        p10 = bm["p10_price"]
        med = bm["median_price"]
        for p in valid_groups.get(tier, []):
            price = float(p["current_price"])
            if price <= tripwire and price > 0:
                drop_vs_med = round((1.0 - price / med) * 100.0, 1)
                drop_vs_p10 = round((1.0 - price / p10) * 100.0, 1)
                score = min(99, int(74 + drop_vs_p10 * 0.25 + (5 if p.get("is_official_seller") else 0)))
                candidates.append(
                    AlertCandidate(
                        product_key=p["product_key"],
                        store_id=p["store_id"],
                        store_name=p["store_name"],
                        title=p["title"],
                        url=p["url"],
                        image_url=p.get("image_url", ""),
                        seller_name=p.get("seller_name", ""),
                        is_official_seller=bool(p.get("is_official_seller", 1)),
                        alert_type="spec_outlier",
                        severity="critical",
                        price=price,
                        reference_price=round(med, 2),
                        drop_pct=drop_vs_med,
                        reason=(
                            f"Error fuera de escala en {tier}: {drop_vs_p10:.0f}% debajo del piso real "
                            f"de mercado (${p10:,.0f}".replace(",", ".") + f", {bm['count']} modelos)"
                        ),
                        score=score,
                        max_csi=int(p.get("max_csi") or 0),
                        csi_value=float(p.get("csi_value") or 0.0),
                        cart_url=str(p.get("cart_url") or ""),
                        stock_qty=p.get("stock_qty"),
                    )
                )
    return candidates, benchmarks
