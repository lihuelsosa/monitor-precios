"""Generate crisp, mobile-first Telegram avatars, welcome banners, and daily recap headers.

Uses Pillow with system fonts (Segoe UI / Bahnschrift) and text-free base plates generated
into the conversation artifact directory (passed via CLI or auto-discovered).
Strictly zero mid-dots, bullets, pipes, pill badges, or AI-slop separators.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT_MP = Path(r"C:\Users\asusr\emprendimientos\monitor-precios")
BRAND_DIR = ROOT_MP / "assets" / "brand"
POLY_ASSETS_DIR = Path(r"C:\Users\asusr\emprendimientos\polyradar_mvp\assets")

FONT_DIR = Path(r"C:\Windows\Fonts")
FONT_BOLD = FONT_DIR / "segoeuib.ttf"
FONT_REG = FONT_DIR / "segoeui.ttf"
FONT_DISPLAY = FONT_DIR / "bahnschrift.ttf"
FONT_MONO = FONT_DIR / "consolab.ttf"

FLAGS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = {
    "AR": ((116, 172, 223), (248, 250, 252), (116, 172, 223)),
    "MX": ((0, 148, 96), (248, 250, 252), (206, 17, 38)),
    "CL": ((0, 57, 166), (248, 250, 252), (213, 43, 30)),
}

COUNTRIES = {
    "AR": {"name": "ARGENTINA", "stores": "112"},
    "MX": {"name": "MÉXICO", "stores": "35"},
    "CL": {"name": "CHILE", "stores": "23"},
}

EMERALD = (16, 185, 129)
EMERALD_BRIGHT = (16, 229, 165)
GOLD = (229, 207, 72)
CYAN = (34, 211, 238)
WHITE = (248, 250, 252)
SLATE_LIGHT = (203, 213, 225)
SLATE_MUTED = (148, 163, 184)
RULE_COLOR = (36, 41, 54)


def _font(path: Path, size: int, variation: str | None = None) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(path), size)
    if variation:
        try:
            f.set_variation_by_name(variation)
        except Exception:
            pass
    return f


def _cover_fit(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w, new_h = int(round(src_w * scale)), int(round(src_h * scale))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))


def _make_radial_bg(size: tuple[int, int], center: tuple[int, int], inner: tuple[int, int, int], outer: tuple[int, int, int], radius: float) -> Image.Image:
    w, h = size
    # Downsampled smooth gradient for speed and zero banding
    sw, sh = max(1, w // 4), max(1, h // 4)
    scx, scy = center[0] / 4.0, center[1] / 4.0
    sr = radius / 4.0
    bg = Image.new("RGB", (sw, sh), outer)
    px = bg.load()
    for y in range(sh):
        dy = y - scy
        for x in range(sw):
            dx = x - scx
            t = min(1.0, math.hypot(dx, dy) / sr)
            t = t * t * (3.0 - 2.0 * t)
            r = int(inner[0] * (1.0 - t) + outer[0] * t)
            g = int(inner[1] * (1.0 - t) + outer[1] * t)
            b = int(inner[2] * (1.0 - t) + outer[2] * t)
            px[x, y] = (r, g, b)
    return bg.resize((w, h), Image.Resampling.BICUBIC)


def _crop_bright_emblem(src: Image.Image, pad_frac: float = 0.08) -> Image.Image:
    """Extract central bright icon from dark background so it composites cleanly without seam."""
    rgb = src.convert("RGB")
    gray = rgb.convert("L")
    bbox = gray.point(lambda p: 255 if p > 38 else 0).getbbox()
    if not bbox:
        return rgb
    x0, y0, x1, y1 = bbox
    w, h = x1 - x0, y1 - y0
    side = int(max(w, h) * (1.0 + 2 * pad_frac))
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    crop_box = (max(0, cx - side // 2), max(0, cy - side // 2), min(rgb.width, cx + side // 2), min(rgb.height, cy + side // 2))
    return rgb.crop(crop_box)


def _screen_blend_emblem(canvas: Image.Image, emblem_rgb: Image.Image, box_size: int, center_xy: tuple[int, int], opacity: float = 0.92) -> None:
    icon = emblem_rgb.resize((box_size, box_size), Image.Resampling.LANCZOS)
    # Soft feathered mask keeping full emblem bounds unclipped while fading outer background edges
    mask = Image.new("L", (box_size, box_size), 0)
    md = ImageDraw.Draw(mask)
    inset = int(box_size * 0.02)
    md.rounded_rectangle((inset, inset, box_size - inset, box_size - inset), radius=int(box_size * 0.22), fill=int(255 * opacity))
    mask = mask.filter(ImageFilter.GaussianBlur(radius=box_size * 0.025))

    region_x = center_xy[0] - box_size // 2
    region_y = center_xy[1] - box_size // 2
    base_crop = canvas.crop((region_x, region_y, region_x + box_size, region_y + box_size)).convert("RGB")
    # Darken very dim background pixels of emblem before screen-blending
    adjusted = icon.point(lambda v: 0 if v < 18 else min(255, int((v - 18) * 1.12)))
    blended = ImageChops.screen(base_crop, adjusted)
    canvas.paste(blended, (region_x, region_y), mask)


def _draw_left_scrim(canvas: Image.Image, fade_end_x: int = 1120) -> None:
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    w, h = canvas.size
    for x in range(fade_end_x):
        if x < 680:
            alpha = 185
        else:
            t = (x - 680) / max(1, fade_end_x - 680)
            alpha = int(185 * (1.0 - t) ** 1.6)
        od.line([(x, 0), (x, h)], fill=(6, 8, 12, alpha))
    canvas.alpha_composite(overlay)


def build_cazador_avatars(free_emblem: Image.Image, vip_emblem: Image.Image) -> list[Path]:
    out_paths: list[Path] = []
    size = 1024
    f_code = _font(FONT_DISPLAY, 134, "Bold")
    for code in ("AR", "MX", "CL"):
        flag = FLAGS[code]
        for tier, emblem, inner_glow in (
            ("free", free_emblem, (12, 34, 28)),
            ("vip", vip_emblem, (38, 32, 12)),
        ):
            canvas = _make_radial_bg((size, size), (512, 410), inner_glow, (7, 9, 13), 580.0).convert("RGBA")
            _screen_blend_emblem(canvas, emblem, 540, (512, 392), opacity=1.0)
            draw = ImageDraw.Draw(canvas)

            # Country code centered inside circular safe zone (y~690..815)
            bbox = draw.textbbox((0, 0), code, font=f_code)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            tx = (size - tw) // 2 - bbox[0]
            ty = 668 - bbox[1]
            draw.text((tx, ty), code, font=f_code, fill=WHITE)

            # Minimal 3-band flag bar (no outer border or pill box)
            bar_w, bar_h = 192, 14
            seg_w = bar_w // 3
            bx0 = (size - bar_w) // 2
            by0 = ty + bbox[1] + th + 26
            for i, col in enumerate(flag):
                draw.rectangle([bx0 + i * seg_w, by0, bx0 + (i + 1) * seg_w, by0 + bar_h], fill=col)

            out = BRAND_DIR / f"cazador_{code.lower()}_{tier}.jpg"
            canvas.convert("RGB").save(out, "JPEG", quality=93, optimize=True)
            out_paths.append(out)
    return out_paths


def build_polyradar_avatar(poly_icon_path: Path) -> list[Path]:
    src = Image.open(poly_icon_path).convert("RGB")
    img = _cover_fit(src, 1024, 1024)
    out1 = BRAND_DIR / "polyradar_avatar.jpg"
    out2 = POLY_ASSETS_DIR / "polyradar_avatar.jpg"
    POLY_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    img.save(out1, "JPEG", quality=94, optimize=True)
    img.save(out2, "JPEG", quality=94, optimize=True)
    return [out1, out2]


def _draw_welcome_banner(
    plate_path: Path,
    emblem: Image.Image,
    *,
    top_left: str,
    top_right: str,
    accent: tuple[int, int, int],
    title_lines: Iterable[str],
    subtitle_lines: Iterable[str],
    metrics: list[tuple[str, str]],
    out_path: Path,
    flag_colors: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]] | None = None,
) -> None:
    w, h = 1600, 900
    base = _cover_fit(Image.open(plate_path).convert("RGB"), w, h).convert("RGBA")
    _draw_left_scrim(base, fade_end_x=1140)
    _screen_blend_emblem(base, emblem, 440, (1290, 410), opacity=0.88)

    draw = ImageDraw.Draw(base)
    f_meta = _font(FONT_DISPLAY, 28, "SemiBold")
    f_title = _font(FONT_DISPLAY, 106, "Bold")
    f_sub = _font(FONT_REG, 38)
    f_num = _font(FONT_DISPLAY, 62, "Bold")
    f_lbl = _font(FONT_REG, 26)

    margin_x = 96
    top_y = 74

    # Top-left anchor: country / scope + tiny flag accent if applicable
    tl_x = margin_x
    if flag_colors:
        seg_w, seg_h = 14, 22
        for i, col in enumerate(flag_colors):
            draw.rectangle([tl_x + i * seg_w, top_y + 3, tl_x + (i + 1) * seg_w, top_y + 3 + seg_h], fill=col)
        tl_x += 3 * seg_w + 18
    draw.text((tl_x, top_y), top_left, font=f_meta, fill=accent)

    # Top-right anchor: tier / mode (no pill badge, pure typography)
    rb = draw.textbbox((0, 0), top_right, font=f_meta)
    draw.text((w - margin_x - (rb[2] - rb[0]), top_y), top_right, font=f_meta, fill=SLATE_LIGHT)

    # Display title
    cur_y = 212
    for line in title_lines:
        draw.text((margin_x, cur_y), line, font=f_title, fill=WHITE)
        cur_y += 108

    # Subtitle
    cur_y += 26
    for line in subtitle_lines:
        draw.text((margin_x, cur_y), line, font=f_sub, fill=SLATE_LIGHT)
        cur_y += 52

    # Single full-width neutral architectural line (the only allowed 2D rule)
    rule_y = 656
    draw.line([(margin_x, rule_y), (w - margin_x, rule_y)], fill=RULE_COLOR, width=2)

    # 3 tabular metric columns
    col_w = (w - 2 * margin_x) // 3
    for i, (num, label) in enumerate(metrics):
        cx = margin_x + i * col_w
        num_color = accent if i == 1 else WHITE
        draw.text((cx, rule_y + 38), num, font=f_num, fill=num_color)
        draw.text((cx, rule_y + 114), label, font=f_lbl, fill=SLATE_MUTED)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    base.convert("RGB").save(out_path, "JPEG", quality=92, optimize=True)


def _draw_recap_header(
    plate_path: Path,
    emblem: Image.Image,
    *,
    top_left: str,
    top_right: str,
    accent: tuple[int, int, int],
    subtitle: str,
    out_path: Path,
    flag_colors: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]] | None = None,
) -> None:
    w, h = 1600, 640
    base = _cover_fit(Image.open(plate_path).convert("RGB"), w, h).convert("RGBA")
    _draw_left_scrim(base, fade_end_x=1140)
    _screen_blend_emblem(base, emblem, 370, (1295, 340), opacity=0.86)
    # Soft top gradient so right-aligned header label stays crisp over sonar arcs
    top_scrim = Image.new("RGBA", (w, 170), (0, 0, 0, 0))
    td = ImageDraw.Draw(top_scrim)
    for y in range(170):
        a = int(155 * (1.0 - y / 170.0) ** 1.4)
        td.line([(0, y), (w, y)], fill=(6, 8, 12, a))
    base.alpha_composite(top_scrim, (0, 0))

    draw = ImageDraw.Draw(base)
    f_meta = _font(FONT_DISPLAY, 28, "SemiBold")
    f_title = _font(FONT_DISPLAY, 110, "Bold")
    f_sub = _font(FONT_REG, 38)

    margin_x = 96
    top_y = 74
    tl_x = margin_x
    if flag_colors:
        seg_w, seg_h = 14, 22
        for i, col in enumerate(flag_colors):
            draw.rectangle([tl_x + i * seg_w, top_y + 3, tl_x + (i + 1) * seg_w, top_y + 3 + seg_h], fill=col)
        tl_x += 3 * seg_w + 18
    draw.text((tl_x, top_y), top_left, font=f_meta, fill=accent)

    rb = draw.textbbox((0, 0), top_right, font=f_meta)
    draw.text((w - margin_x - (rb[2] - rb[0]), top_y), top_right, font=f_meta, fill=SLATE_LIGHT)

    draw.text((margin_x, 224), "RESUMEN DEL DÍA", font=f_title, fill=WHITE)
    draw.text((margin_x, 362), subtitle, font=f_sub, fill=SLATE_LIGHT)
    draw.line([(margin_x, 514), (w - margin_x, 514)], fill=RULE_COLOR, width=2)
    f_foot = _font(FONT_REG, 26)
    draw.text((margin_x, 540), "Datos verificados en vivo de las últimas 24 horas", font=f_foot, fill=SLATE_MUTED)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    base.convert("RGB").save(out_path, "JPEG", quality=92, optimize=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--free-plate", required=True)
    parser.add_argument("--vip-plate", required=True)
    parser.add_argument("--poly-plate", required=True)
    parser.add_argument("--poly-icon", required=True)
    args = parser.parse_args()

    free_plate = Path(args.free_plate)
    vip_plate = Path(args.vip_plate)
    poly_plate = Path(args.poly_plate)
    poly_icon = Path(args.poly_icon)

    free_emblem = _crop_bright_emblem(Image.open(BRAND_DIR / "cazador_free_avatar.jpg"), pad_frac=0.18)
    vip_emblem = _crop_bright_emblem(Image.open(BRAND_DIR / "cazador_vip_avatar.jpg"), pad_frac=0.14)
    poly_emblem = _crop_bright_emblem(Image.open(poly_icon), pad_frac=0.10)

    generated: list[Path] = []
    generated.extend(build_cazador_avatars(free_emblem, vip_emblem))
    generated.extend(build_polyradar_avatar(poly_icon))

    for code, info in COUNTRIES.items():
        flag = FLAGS[code]
        stores = info["stores"]
        cname = info["name"]
        fin_label = "MSI y caídas reales" if code == "MX" else "cuotas y caídas reales"

        out_free = BRAND_DIR / f"welcome_{code.lower()}_free.jpg"
        _draw_welcome_banner(
            free_plate,
            free_emblem,
            top_left=cname,
            top_right="CANAL GRATUITO",
            accent=EMERALD,
            title_lines=("CAZADOR DE", "PRECIOS"),
            subtitle_lines=(f"Errores de precio, {fin_label}", f"monitoreados en {stores} tiendas."),
            metrics=[
                (stores, "Tiendas activas"),
                ("+20 min", "Tras el canal VIP"),
                ("24/7", "Escaneo automático"),
            ],
            out_path=out_free,
            flag_colors=flag,
        )
        generated.append(out_free)

        out_vip = BRAND_DIR / f"welcome_{code.lower()}_vip.jpg"
        _draw_welcome_banner(
            vip_plate,
            vip_emblem,
            top_left=cname,
            top_right="ACCESO VIP",
            accent=GOLD,
            title_lines=("CAZADOR DE", "PRECIOS VIP"),
            subtitle_lines=("Alertas en tiempo real sin espera,", "stock verificado y link directo al carrito."),
            metrics=[
                (stores, "Tiendas activas"),
                ("0 seg", "Tiempo real"),
                ("1 clic", "Directo al carrito"),
            ],
            out_path=out_vip,
            flag_colors=flag,
        )
        generated.append(out_vip)

        out_recap = BRAND_DIR / f"recap_{code.lower()}.jpg"
        _draw_recap_header(
            vip_plate,
            vip_emblem,
            top_left="CIERRE DE JORNADA",
            top_right=cname,
            accent=GOLD,
            subtitle="Las mayores caídas y oportunidades detectadas hoy",
            out_path=out_recap,
            flag_colors=flag,
        )
        generated.append(out_recap)

    poly_welcome = POLY_ASSETS_DIR / "welcome_polyradar.jpg"
    _draw_welcome_banner(
        poly_plate,
        poly_emblem,
        top_left="POLYMARKET ON-CHAIN",
        top_right="FEED PÚBLICO +10 MIN",
        accent=EMERALD_BRIGHT,
        title_lines=("POLYRADAR", "ALERTS"),
        subtitle_lines=("Señales de billeteras nuevas, snipers", "ganadores y barridos de libro en vivo."),
        metrics=[
            ("US$ 5k+", "Billeteras nuevas"),
            ("+70%", "Acierto snipers"),
            ("10 min", "Ventaja Plan Pro"),
        ],
        out_path=poly_welcome,
    )
    generated.append(poly_welcome)

    poly_recap = POLY_ASSETS_DIR / "polyradar_recap.jpg"
    _draw_recap_header(
        poly_plate,
        poly_emblem,
        top_left="RADAR DE BALLENAS",
        top_right="ÚLTIMAS 24 HORAS",
        accent=CYAN,
        subtitle="Flujo de ballenas, mercados calientes y señales confirmadas",
        out_path=poly_recap,
    )
    generated.append(poly_recap)

    for p in generated:
        print(f"OK {p} ({p.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
