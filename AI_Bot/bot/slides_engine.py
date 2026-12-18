"""
Canva-darajasidagi taqdimot (PPTX) generatsiya moduli.
Pillow yordamida gradient/geometrik fonlar, grafiklar (bar/donut) va
python-pptx orqali 8 xil zamonaviy slayd maketini yaratadi.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass

import pptx
from PIL import Image, ImageDraw, ImageFilter
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

SLIDE_W = 13.333
SLIDE_H = 7.5
BG_PX_W = 1600
BG_PX_H = 900


@dataclass(frozen=True)
class Theme:
    name: str
    is_dark: bool
    bg1: str          # Asosiy gradient boshi
    bg2: str          # Asosiy gradient oxiri
    accent1: str      # Asosiy urg'u rangi
    accent2: str      # Ikkinchi urg'u rangi
    accent3: str      # Uchinchi urg'u rangi
    card: str         # Karta foni
    card_border: str  # Karta chegarasi
    text: str         # Asosiy matn
    muted: str        # Ikkinchi darajali matn
    on_accent: str    # Urg'u ustidagi matn


THEMES: dict[str, Theme] = {
    "tech_dark": Theme(
        name="Tech Midnight",
        is_dark=True,
        bg1="#070B19",
        bg2="#111C3D",
        accent1="#00D4FF",
        accent2="#8B5CF6",
        accent3="#10B981",
        card="#131E3A",
        card_border="#243562",
        text="#F8FAFC",
        muted="#94A3B8",
        on_accent="#070B19",
    ),
    "executive_navy": Theme(
        name="Executive Gold",
        is_dark=True,
        bg1="#0B132B",
        bg2="#1C2541",
        accent1="#F59E0B",
        accent2="#38BDF8",
        accent3="#34D399",
        card="#16203C",
        card_border="#2B3A67",
        text="#FFFFFF",
        muted="#CBD5E1",
        on_accent="#0B132B",
    ),
    "minimal_light": Theme(
        name="Canva Clean Light",
        is_dark=False,
        bg1="#F8FAFC",
        bg2="#EEF2FF",
        accent1="#4F46E5",
        accent2="#0EA5E9",
        accent3="#F43F5E",
        card="#FFFFFF",
        card_border="#E2E8F0",
        text="#0F172A",
        muted="#475569",
        on_accent="#FFFFFF",
    ),
    "creative_violet": Theme(
        name="Creative Studio",
        is_dark=True,
        bg1="#1A0B2E",
        bg2="#2D1458",
        accent1="#F472B6",
        accent2="#A78BFA",
        accent3="#38BDF8",
        card="#251345",
        card_border="#432874",
        text="#FAF5FF",
        muted="#C4B5FD",
        on_accent="#1A0B2E",
    ),
    "nature_sage": Theme(
        name="Eco Sage",
        is_dark=False,
        bg1="#F4FBF7",
        bg2="#E2F4EA",
        accent1="#059669",
        accent2="#0D9488",
        accent3="#D97706",
        card="#FFFFFF",
        card_border="#CBEAD8",
        text="#064E3B",
        muted="#3F6B5B",
        on_accent="#FFFFFF",
    ),
    "warm_terracotta": Theme(
        name="Warm Editorial",
        is_dark=False,
        bg1="#FFFBF5",
        bg2="#FEF0E1",
        accent1="#EA580C",
        accent2="#BE123C",
        accent3="#0F766E",
        card="#FFFFFF",
        card_border="#F5D5B8",
        text="#291A10",
        muted="#6B4F3B",
        on_accent="#FFFFFF",
    ),
    "ocean_teal": Theme(
        name="Oceanic Pro",
        is_dark=True,
        bg1="#041F2B",
        bg2="#0A3647",
        accent1="#2DD4BF",
        accent2="#38BDF8",
        accent3="#FBBF24",
        card="#092B3A",
        card_border="#164E63",
        text="#F0FDFA",
        muted="#99F6E4",
        on_accent="#041F2B",
    ),
}


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb(hex_color: str) -> RGBColor:
    r, g, b = _hex_to_rgb(hex_color)
    return RGBColor(r, g, b)


def _blend(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def pick_theme(theme_key: str | None = None, topic: str = "") -> Theme:
    if theme_key and theme_key in THEMES:
        return THEMES[theme_key]
    low = topic.lower()
    if any(k in low for k in ("biznes", "moliya", "invest", "marketing", "kompaniya", "startap", "reja")):
        return THEMES["executive_navy"]
    if any(k in low for k in ("tabiat", "ekologiya", "tibbiyot", "sog'liq", "biologiya", "qishloq")):
        return THEMES["nature_sage"]
    if any(k in low for k in ("san'at", "dizayn", "ijod", "musiqa", "kino", "moda", "brend")):
        return THEMES["creative_violet"]
    if any(k in low for k in ("tarix", "adabiyot", "madaniyat", "falsafa", "arxitektura")):
        return THEMES["warm_terracotta"]
    if any(k in low for k in ("ta'lim", "maktab", "universitet", "dars", "fan", "matematika", "fizika")):
        return THEMES["minimal_light"]
    if any(k in low for k in ("dengiz", "turizm", "sayohat", "suv", "energiya")):
        return THEMES["ocean_teal"]
    return THEMES["tech_dark"]


def render_slide_bg(theme: Theme, variant: int = 0) -> bytes:
    """Canva uslubidagi silliq gradient + yumshoq yorug'lik doiralari bilan fon yaratadi."""
    w, h = BG_PX_W, BG_PX_H
    c1 = _hex_to_rgb(theme.bg1)
    c2 = _hex_to_rgb(theme.bg2)

    img = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(img)
    # Tezkor vertikal-diagonal gradient (chiziqlar orqali)
    for y in range(h):
        t = y / (h - 1)
        col = _blend(c1, c2, t)
        draw.line([(0, y), (w, y)], fill=col)

    # Yumshoq dekorativ doiralar (mesh/glow effekti)
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    a1 = _hex_to_rgb(theme.accent1)
    a2 = _hex_to_rgb(theme.accent2)
    alpha1 = 36 if theme.is_dark else 26
    alpha2 = 30 if theme.is_dark else 22

    if variant % 3 == 0:
        gd.ellipse((w - 520, -180, w + 160, 500), fill=(*a1, alpha1))
        gd.ellipse((-220, h - 420, 420, h + 220), fill=(*a2, alpha2))
    elif variant % 3 == 1:
        gd.ellipse((-180, -180, 460, 460), fill=(*a2, alpha2))
        gd.ellipse((w - 440, h - 380, w + 180, h + 240), fill=(*a1, alpha1))
    else:
        gd.ellipse((w // 2 - 360, -260, w // 2 + 360, 460), fill=(*a1, alpha1))
        gd.ellipse((w - 360, h - 360, w + 220, h + 220), fill=(*a2, alpha2))

    glow = glow.filter(ImageFilter.GaussianBlur(radius=90))
    base = img.convert("RGBA")
    combined = Image.alpha_composite(base, glow).convert("RGB")

    # Nozik geometrik halqa (Canva uslubida)
    d2 = ImageDraw.Draw(combined, "RGBA")
    ring_alpha = 28 if theme.is_dark else 24
    if variant % 2 == 0:
        d2.ellipse((w - 290, -110, w + 90, 270), outline=(*a1, ring_alpha), width=3)
    else:
        d2.ellipse((-110, h - 250, 250, h + 110), outline=(*a2, ring_alpha), width=3)

    buf = io.BytesIO()
    combined.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def prepare_slide_image(raw_bytes: bytes, target_w_px: int, target_h_px: int, radius: int = 36) -> bytes:
    """Rasmni kerakli o'lchamga markazdan qirqib, burchaklarini yumaloqlaydi."""
    img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    src_w, src_h = img.size
    target_ratio = target_w_px / target_h_px
    src_ratio = src_w / src_h

    if src_ratio > target_ratio:
        new_w = int(src_h * target_ratio)
        left = (src_w - new_w) // 2
        img = img.crop((left, 0, left + new_w, src_h))
    else:
        new_h = int(src_w / target_ratio)
        top = (src_h - new_h) // 2
        img = img.crop((0, top, src_w, top + new_h))

    img = img.resize((target_w_px, target_h_px), Image.Resampling.LANCZOS)

    mask = Image.new("L", (target_w_px, target_h_px), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0, 0, target_w_px, target_h_px), radius=radius, fill=255)
    img.putalpha(mask)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_abstract_art(theme: Theme, width_px: int = 620, height_px: int = 680) -> bytes:
    """AI rasm bo'lmaganda Canva uslubidagi zamonaviy abstrakt illyustratsiya chizadi."""
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    a1 = _hex_to_rgb(theme.accent1)
    a2 = _hex_to_rgb(theme.accent2)
    a3 = _hex_to_rgb(theme.accent3)
    card = _hex_to_rgb(theme.card)

    # Karta foni
    d.rounded_rectangle((12, 12, width_px - 12, height_px - 12), radius=40, fill=(*card, 235), outline=(*a1, 90), width=3)

    # Ichki geometrik kompozitsiya
    cx, cy = width_px // 2, height_px // 2
    d.ellipse((cx - 190, cy - 190, cx + 190, cy + 190), fill=(*a1, 45))
    d.ellipse((cx - 135, cy - 135, cx + 135, cy + 135), fill=(*a2, 70))
    d.ellipse((cx - 80, cy - 80, cx + 80, cy + 80), fill=(*a1, 180))

    # Suzuvchi mini-kartalar
    d.rounded_rectangle((48, 56, 260, 142), radius=20, fill=(*a2, 210))
    d.rounded_rectangle((width_px - 260, height_px - 156, width_px - 48, height_px - 62), radius=20, fill=(*a3, 210))
    d.ellipse((width_px - 130, 68, width_px - 56, 142), outline=(*a1, 200), width=6)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_chart_image(theme: Theme, labels: list[str], values: list[float], chart_type: str = "bar") -> bytes:
    """Pillow yordamida toza va zamonaviy diagramma (bar yoki donut) chizadi."""
    w, h = 760, 480
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    card_rgb = _hex_to_rgb(theme.card)
    border_rgb = _hex_to_rgb(theme.card_border)
    d.rounded_rectangle((4, 4, w - 4, h - 4), radius=28, fill=(*card_rgb, 240), outline=(*border_rgb, 255), width=2)

    palette = [
        _hex_to_rgb(theme.accent1),
        _hex_to_rgb(theme.accent2),
        _hex_to_rgb(theme.accent3),
        _hex_to_rgb(theme.accent1),
        _hex_to_rgb(theme.accent2),
    ]
    text_rgb = _hex_to_rgb(theme.text)
    muted_rgb = _hex_to_rgb(theme.muted)

    clean_vals = [max(0.0, float(v)) for v in values[:6]]
    if not clean_vals or sum(clean_vals) == 0:
        clean_vals = [40.0, 65.0, 85.0]
        labels = labels[:3] if labels else ["A", "B", "C"]

    if chart_type == "donut" and len(clean_vals) >= 2:
        total = sum(clean_vals)
        cx, cy, r_out, r_in = 220, h // 2, 155, 88
        start_deg = -90.0
        for i, val in enumerate(clean_vals):
            sweep = (val / total) * 360.0
            col = palette[i % len(palette)]
            d.pieslice((cx - r_out, cy - r_out, cx + r_out, cy + r_out), start_deg, start_deg + sweep, fill=(*col, 245))
            start_deg += sweep
        d.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=(*card_rgb, 255))

        # Legend o'ng tomonda
        lx = 430
        ly = 95
        for i, (lbl, val) in enumerate(zip(labels, clean_vals)):
            col = palette[i % len(palette)]
            pct = int(round((val / total) * 100))
            d.rounded_rectangle((lx, ly + 4, lx + 22, ly + 26), radius=6, fill=(*col, 255))
            short_lbl = str(lbl)[:18]
            d.text((lx + 34, ly + 2), f"{short_lbl} ({pct}%)", fill=(*text_rgb, 255))
            ly += 54
    else:
        # Gorizontal yoki vertikal ustunli diagramma
        n = len(clean_vals)
        max_v = max(clean_vals) or 1.0
        pad_l, pad_r, pad_t, pad_b = 56, 44, 52, 72
        chart_w = w - pad_l - pad_r
        chart_h = h - pad_t - pad_b

        # Gorizontal grid chiziqlari
        for step in range(4):
            gy = pad_t + int(chart_h * (step / 3))
            d.line([(pad_l, gy), (w - pad_r, gy)], fill=(*muted_rgb, 45), width=2)

        slot_w = chart_w / n
        bar_w = min(76, int(slot_w * 0.55))
        for i, val in enumerate(clean_vals):
            col = palette[i % len(palette)]
            bh = max(14, int((val / max_v) * (chart_h - 18)))
            bx = int(pad_l + i * slot_w + (slot_w - bar_w) / 2)
            by = pad_t + chart_h - bh
            d.rounded_rectangle((bx, by, bx + bar_w, pad_t + chart_h), radius=12, fill=(*col, 240))
            lbl = str(labels[i] if i < len(labels) else f"#{i+1}")[:12]
            val_str = f"{int(val)}" if val == int(val) else f"{val:.1f}"
            d.text((bx + 4, max(16, by - 24)), val_str, fill=(*text_rgb, 255))
            d.text((bx, pad_t + chart_h + 14), lbl, fill=(*muted_rgb, 255))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _add_rounded_card(
    slide,
    box: tuple[float, float, float, float],
    fill_hex: str,
    border_hex: str | None = None,
    radius: float = 0.08,
    border_pt: float = 1.0,
):
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, *(Inches(v) for v in box))
    if shape.adjustments:
        shape.adjustments[0] = radius
    shape.fill.solid()
    shape.fill.fore_color.rgb = _rgb(fill_hex)
    if border_hex:
        shape.line.color.rgb = _rgb(border_hex)
        shape.line.width = Pt(border_pt)
    else:
        shape.line.fill.background()
    return shape


def _add_shape(slide, box: tuple[float, float, float, float], fill_hex: str, shape_type=MSO_SHAPE.RECTANGLE):
    shape = slide.shapes.add_shape(shape_type, *(Inches(v) for v in box))
    shape.fill.solid()
    shape.fill.fore_color.rgb = _rgb(fill_hex)
    shape.line.fill.background()
    return shape


def _add_textbox(
    slide,
    box: tuple[float, float, float, float],
    lines: list[str],
    size: int,
    color_hex: str,
    bold: bool = False,
    align=PP_ALIGN.LEFT,
    valign=MSO_ANCHOR.TOP,
    font_name: str = "Aptos",
    space_after: int = 6,
):
    tb = slide.shapes.add_textbox(*(Inches(v) for v in box))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    for idx, line in enumerate(lines):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.text = str(line)
        p.alignment = align
        p.space_after = Pt(space_after)
        p.font.size = Pt(size)
        p.font.bold = bold
        p.font.color.rgb = _rgb(color_hex)
        p.font.name = font_name
    return tb


def _add_pill(slide, x: float, y: float, w: float, h: float, text: str, bg_hex: str, fg_hex: str, size: int = 11):
    pill = _add_rounded_card(slide, (x, y, w, h), bg_hex, radius=0.45)
    tf = pill.text_frame
    tf.word_wrap = False
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.text = text
    p.alignment = PP_ALIGN.CENTER
    p.font.size = Pt(size)
    p.font.bold = True
    p.font.color.rgb = _rgb(fg_hex)
    p.font.name = "Aptos"
    return pill


def _add_header_and_footer(slide, theme: Theme, tag: str, title: str, page: int, total: int):
    # Yuqori kichik kategoriya nishoni
    _add_textbox(slide, (0.75, 0.38, 8.0, 0.32), [tag.upper()], 11, theme.accent1, bold=True)
    # Sarlavha
    t_size = 32 if len(title) < 42 else (27 if len(title) < 62 else 23)
    _add_textbox(slide, (0.75, 0.72, 11.8, 0.85), [title], t_size, theme.text, bold=True)
    # Aksent chiziq
    _add_rounded_card(slide, (0.75, 1.56, 1.1, 0.06), theme.accent1, radius=0.5)
    _add_rounded_card(slide, (1.92, 1.56, 0.35, 0.06), theme.accent2, radius=0.5)

    # Pastki footer
    _add_textbox(slide, (0.75, 7.05, 6.0, 0.28), ["SARDOR AI  •  CANVA STUDIO"], 9, theme.muted, bold=True)
    _add_pill(slide, 11.65, 7.0, 0.95, 0.3, f"{page:02d} / {total:02d}", theme.card, theme.accent1, size=10)


def _new_canva_slide(show: pptx.Presentation, bg_cache: dict[int, bytes], theme: Theme, variant: int):
    slide = show.slides.add_slide(show.slide_layouts[6])
    if variant not in bg_cache:
        bg_cache[variant] = render_slide_bg(theme, variant)
    slide.shapes.add_picture(io.BytesIO(bg_cache[variant]), Inches(0), Inches(0), Inches(SLIDE_W), Inches(SLIDE_H))
    return slide


def _build_cover(slide, theme: Theme, data: dict, hero_img: bytes | None, total: int):
    title = str(data.get("title") or "Taqdimot")[:100]
    subtitle = str(data.get("subtitle") or "")[:180]
    badge = str(data.get("badge") or "TAQDIMOT")[:28]

    _add_pill(slide, 0.85, 0.85, 2.35, 0.4, badge.upper(), theme.accent1, theme.on_accent, size=11)

    t_size = 44 if len(title) < 36 else (36 if len(title) < 58 else 30)
    _add_textbox(slide, (0.85, 1.55, 6.7, 2.5), [title], t_size, theme.text, bold=True, space_after=8)

    if subtitle:
        s_size = 19 if len(subtitle) < 110 else 16
        _add_textbox(slide, (0.85, 4.15, 6.5, 1.4), [subtitle], s_size, theme.muted, bold=False)

    # Pastki dekorativ chiziq va yozuv
    _add_rounded_card(slide, (0.85, 5.9, 1.8, 0.08), theme.accent2, radius=0.5)
    _add_textbox(slide, (0.85, 6.15, 6.0, 0.4), ["Sardor AI  •  Professional Taqdimot"], 12, theme.accent1, bold=True)

    # O'ng tomonda rasm yoki abstrakt Canva illyustratsiyasi
    if hero_img:
        framed = prepare_slide_image(hero_img, 620, 680, radius=40)
    else:
        framed = render_abstract_art(theme, 620, 680)
    slide.shapes.add_picture(io.BytesIO(framed), Inches(7.85), Inches(0.85), Inches(4.75), Inches(5.8))

    _add_pill(slide, 11.65, 7.0, 0.95, 0.3, f"01 / {total:02d}", theme.card, theme.accent1, size=10)


def _build_cards_grid(slide, theme: Theme, data: dict, page: int, total: int):
    _add_header_and_footer(
        slide,
        theme,
        str(data.get("tag") or "ASOSIY YO'NALISHLAR"),
        str(data.get("title") or "Asosiy g'oyalar"),
        page,
        total,
    )
    items = data.get("items") or []
    if not items:
        return
    items = items[:4]
    n = len(items)
    accents = [theme.accent1, theme.accent2, theme.accent3, theme.accent1]

    if n <= 3:
        gap = 0.35
        card_w = (11.83 - gap * (n - 1)) / n
        card_h = 4.65
        top = 1.95
        for i, item in enumerate(items):
            x = 0.75 + i * (card_w + gap)
            acc = accents[i % len(accents)]
            _add_rounded_card(slide, (x, top, card_w, card_h), theme.card, theme.card_border, radius=0.06)
            _add_rounded_card(slide, (x, top, card_w, 0.14), acc, radius=0.3)

            if isinstance(item, dict):
                icon = str(item.get("icon") or f"0{i+1}")[:4]
                head = str(item.get("title") or "")[:60]
                body = str(item.get("desc") or item.get("text") or "")[:200]
            else:
                icon = f"0{i+1}"
                head = str(item)[:60]
                body = ""

            _add_pill(slide, x + 0.3, top + 0.4, 0.72, 0.48, icon, acc, theme.on_accent, size=14)
            _add_textbox(slide, (x + 0.3, top + 1.08, card_w - 0.6, 0.95), [head], 20 if len(head) < 30 else 17, theme.text, bold=True)
            if body:
                b_size = 15 if len(body) < 120 else 13
                _add_textbox(slide, (x + 0.3, top + 2.1, card_w - 0.6, 2.2), [body], b_size, theme.muted)
    else:
        # 2x2 grid
        cols, rows = 2, 2
        gap_x, gap_y = 0.38, 0.32
        card_w = (11.83 - gap_x) / cols
        card_h = (4.75 - gap_y) / rows
        for i, item in enumerate(items):
            r, c = divmod(i, 2)
            x = 0.75 + c * (card_w + gap_x)
            y = 1.92 + r * (card_h + gap_y)
            acc = accents[i % len(accents)]
            _add_rounded_card(slide, (x, y, card_w, card_h), theme.card, theme.card_border, radius=0.08)
            _add_rounded_card(slide, (x, y, 0.14, card_h), acc, radius=0.3)

            if isinstance(item, dict):
                icon = str(item.get("icon") or f"0{i+1}")[:4]
                head = str(item.get("title") or "")[:55]
                body = str(item.get("desc") or item.get("text") or "")[:160]
            else:
                icon = f"0{i+1}"
                head = str(item)[:55]
                body = ""

            _add_pill(slide, x + 0.32, y + 0.28, 0.65, 0.42, icon, acc, theme.on_accent, size=13)
            _add_textbox(slide, (x + 1.12, y + 0.28, card_w - 1.35, 0.55), [head], 18 if len(head) < 32 else 15, theme.text, bold=True)
            if body:
                _add_textbox(slide, (x + 0.32, y + 0.92, card_w - 0.58, card_h - 1.05), [body], 14 if len(body) < 110 else 12, theme.muted)


def _build_stats(slide, theme: Theme, data: dict, page: int, total: int):
    _add_header_and_footer(
        slide,
        theme,
        str(data.get("tag") or "RAQAMLAR VA KO'RSATKICHLAR"),
        str(data.get("title") or "Asosiy ko'rsatkichlar"),
        page,
        total,
    )
    stats = data.get("stats") or data.get("items") or []
    chart = data.get("chart")
    accents = [theme.accent1, theme.accent2, theme.accent3]

    if chart and isinstance(chart, dict) and chart.get("values"):
        # Chapda KPI kartalar, o'ngda Pillow grafik
        stats = stats[:3]
        y = 1.95
        card_h = 1.42
        for i, st in enumerate(stats):
            acc = accents[i % len(accents)]
            _add_rounded_card(slide, (0.75, y, 5.1, card_h), theme.card, theme.card_border, radius=0.08)
            _add_rounded_card(slide, (0.75, y, 0.14, card_h), acc, radius=0.3)
            val = str(st.get("value") or st.get("title") or "—")[:14]
            lbl = str(st.get("label") or st.get("desc") or "")[:75]
            _add_textbox(slide, (1.05, y + 0.15, 4.6, 0.62), [val], 32, acc, bold=True)
            _add_textbox(slide, (1.05, y + 0.78, 4.6, 0.52), [lbl], 14, theme.muted)
            y += card_h + 0.22

        chart_png = render_chart_image(
            theme,
            [str(x) for x in (chart.get("labels") or [])],
            [float(x) for x in (chart.get("values") or [])],
            str(chart.get("type") or "bar"),
        )
        slide.shapes.add_picture(io.BytesIO(chart_png), Inches(6.15), Inches(1.95), Inches(6.42), Inches(4.65))
    else:
        # 3 ta katta KPI karta yonma-yon
        stats = stats[:3] or [{"value": "100%", "label": "Samaradorlik"}]
        n = len(stats)
        gap = 0.4
        card_w = (11.83 - gap * (n - 1)) / n
        for i, st in enumerate(stats):
            x = 0.75 + i * (card_w + gap)
            acc = accents[i % len(accents)]
            _add_rounded_card(slide, (x, 2.05, card_w, 4.3), theme.card, theme.card_border, radius=0.07)
            _add_rounded_card(slide, (x + 0.4, 2.35, 0.9, 0.1), acc, radius=0.5)
            val = str(st.get("value") or st.get("title") or "—")[:14]
            lbl = str(st.get("label") or st.get("desc") or "")[:140]
            v_size = 54 if len(val) <= 6 else (42 if len(val) <= 10 else 32)
            _add_textbox(slide, (x + 0.35, 2.75, card_w - 0.7, 1.3), [val], v_size, acc, bold=True)
            _add_textbox(slide, (x + 0.35, 4.15, card_w - 0.7, 1.8), [lbl], 17 if len(lbl) < 80 else 14, theme.text)


def _build_two_column(slide, theme: Theme, data: dict, page: int, total: int):
    _add_header_and_footer(
        slide,
        theme,
        str(data.get("tag") or "TAQQOSLASH"),
        str(data.get("title") or "Ikki tomonlama tahlil"),
        page,
        total,
    )
    left = data.get("left") or {}
    right = data.get("right") or {}

    for idx, (col_data, acc, x) in enumerate([(left, theme.accent1, 0.75), (right, theme.accent2, 6.85)]):
        w = 5.72
        _add_rounded_card(slide, (x, 1.95, w, 4.72), theme.card, theme.card_border, radius=0.06)
        _add_rounded_card(slide, (x, 1.95, w, 0.68), acc, radius=0.06)
        head = str(col_data.get("title") or ("1-yo'nalish" if idx == 0 else "2-yo'nalish"))[:45]
        _add_textbox(slide, (x + 0.25, 2.02, w - 0.5, 0.55), [head], 20, theme.on_accent, bold=True, valign=MSO_ANCHOR.MIDDLE)

        points = col_data.get("points") or []
        py = 2.85
        for p_idx, pt in enumerate(points[:4]):
            pt_text = f"•  {str(pt)[:130]}"
            p_size = 15 if len(pt_text) < 85 else 13
            _add_textbox(slide, (x + 0.3, py, w - 0.6, 0.85), [pt_text], p_size, theme.text)
            py += 0.92


def _build_timeline(slide, theme: Theme, data: dict, page: int, total: int):
    _add_header_and_footer(
        slide,
        theme,
        str(data.get("tag") or "JARAYON VA BOSQICHLAR"),
        str(data.get("title") or "Rivojlanish bosqichlari"),
        page,
        total,
    )
    steps = (data.get("steps") or data.get("items") or [])[:5]
    if not steps:
        return
    n = len(steps)
    gap = 0.26
    card_w = (11.83 - gap * (n - 1)) / n
    accents = [theme.accent1, theme.accent2, theme.accent3, theme.accent1, theme.accent2]

    # Bog'lovchi gorizontal chiziq
    line_y = 2.52
    _add_rounded_card(slide, (1.2, line_y, 10.9, 0.06), theme.card_border, radius=0.5)

    for i, st in enumerate(steps):
        x = 0.75 + i * (card_w + gap)
        acc = accents[i % len(accents)]
        cx = x + card_w / 2 - 0.32
        # Doira raqam
        circle = _add_shape(slide, (cx, 2.2, 0.64, 0.64), acc, MSO_SHAPE.OVAL)
        tf = circle.text_frame
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = tf.paragraphs[0]
        p.text = f"0{i+1}"
        p.alignment = PP_ALIGN.CENTER
        p.font.size = Pt(15)
        p.font.bold = True
        p.font.color.rgb = _rgb(theme.on_accent)

        # Karta
        _add_rounded_card(slide, (x, 3.1, card_w, 3.45), theme.card, theme.card_border, radius=0.07)
        if isinstance(st, dict):
            head = str(st.get("title") or "")[:45]
            body = str(st.get("desc") or st.get("text") or "")[:150]
        else:
            head = str(st)[:45]
            body = ""

        _add_textbox(
            slide,
            (x + 0.2, 3.3, card_w - 0.4, 0.85),
            [head],
            17 if n <= 4 else 15,
            acc,
            bold=True,
            align=PP_ALIGN.CENTER,
        )
        if body:
            _add_textbox(
                slide,
                (x + 0.2, 4.18, card_w - 0.4, 2.15),
                [body],
                14 if n <= 4 else 12,
                theme.text,
                align=PP_ALIGN.CENTER,
            )


def _build_split_image(slide, theme: Theme, data: dict, slide_img: bytes | None, page: int, total: int):
    _add_header_and_footer(
        slide,
        theme,
        str(data.get("tag") or "VIZUAL TAHLIL"),
        str(data.get("title") or "Asosiy tushuncha"),
        page,
        total,
    )
    if slide_img:
        framed = prepare_slide_image(slide_img, 580, 560, radius=32)
    else:
        framed = render_abstract_art(theme, 580, 560)
    slide.shapes.add_picture(io.BytesIO(framed), Inches(0.75), Inches(1.95), Inches(4.85), Inches(4.7))

    points = data.get("points") or data.get("items") or []
    y = 1.98
    accents = [theme.accent1, theme.accent2, theme.accent3]
    for i, pt in enumerate(points[:4]):
        acc = accents[i % len(accents)]
        text = pt.get("desc") or pt.get("title") if isinstance(pt, dict) else str(pt)
        text = str(text)[:155]
        _add_rounded_card(slide, (5.95, y, 6.62, 1.04), theme.card, theme.card_border, radius=0.1)
        _add_rounded_card(slide, (5.95, y, 0.12, 1.04), acc, radius=0.3)
        _add_textbox(
            slide,
            (6.25, y + 0.08, 6.15, 0.88),
            [text],
            15 if len(text) < 95 else 13,
            theme.text,
            valign=MSO_ANCHOR.MIDDLE,
        )
        y += 1.2


def _build_quote(slide, theme: Theme, data: dict, page: int, total: int):
    quote = str(data.get("quote") or data.get("title") or "Muhim xulosa")[:220]
    author = str(data.get("author") or data.get("subtitle") or "")[:70]

    _add_rounded_card(slide, (1.1, 1.45, 11.13, 4.65), theme.card, theme.card_border, radius=0.06)
    _add_textbox(slide, (1.55, 1.65, 1.2, 1.1), ["“"], 76, theme.accent1, bold=True)
    q_size = 30 if len(quote) < 90 else (25 if len(quote) < 150 else 21)
    _add_textbox(
        slide,
        (1.65, 2.55, 10.0, 2.3),
        [quote],
        q_size,
        theme.text,
        bold=True,
        align=PP_ALIGN.CENTER,
        valign=MSO_ANCHOR.MIDDLE,
    )
    _add_rounded_card(slide, (6.05, 5.0, 1.2, 0.07), theme.accent2, radius=0.5)
    if author:
        _add_textbox(slide, (2.0, 5.25, 9.3, 0.45), [author], 16, theme.accent1, bold=True, align=PP_ALIGN.CENTER)

    _add_textbox(slide, (0.75, 7.05, 6.0, 0.28), ["SARDOR AI  •  CANVA STUDIO"], 9, theme.muted, bold=True)
    _add_pill(slide, 11.65, 7.0, 0.95, 0.3, f"{page:02d} / {total:02d}", theme.card, theme.accent1, size=10)


def _build_closing(slide, theme: Theme, data: dict, page: int, total: int):
    title = str(data.get("title") or "E'tiboringiz uchun rahmat!")[:80]
    subtitle = str(data.get("subtitle") or "Savollar va takliflar uchun doimo tayyormiz.")[:160]

    _add_pill(slide, 5.45, 1.65, 2.4, 0.42, "YAKUNIY XULOSA", theme.accent2, theme.on_accent, size=11)
    _add_textbox(slide, (1.2, 2.35, 10.9, 1.5), [title], 42 if len(title) < 40 else 34, theme.text, bold=True, align=PP_ALIGN.CENTER)
    _add_textbox(slide, (1.8, 3.95, 9.7, 1.1), [subtitle], 20, theme.muted, align=PP_ALIGN.CENTER)
    _add_rounded_card(slide, (5.75, 5.25, 1.8, 0.08), theme.accent1, radius=0.5)
    _add_textbox(slide, (2.0, 5.6, 9.3, 0.45), ["Sardor AI  •  Canva Studio"], 13, theme.accent1, bold=True, align=PP_ALIGN.CENTER)
    _add_pill(slide, 11.65, 7.0, 0.95, 0.3, f"{page:02d} / {total:02d}", theme.card, theme.accent1, size=10)


def build_canva_presentation(plan: dict, images: dict[int, bytes] | None = None) -> bytes:
    """Strukturaviy JSON rejadan Canva darajasidagi PPTX fayl yaratadi."""
    images = images or {}
    theme = pick_theme(plan.get("theme"), str(plan.get("title") or ""))
    slides_data = plan.get("slides") or []
    if not slides_data:
        slides_data = [{"layout": "cover", "title": plan.get("title", "Taqdimot"), "subtitle": plan.get("subtitle", "")}]

    show = pptx.Presentation()
    show.slide_width, show.slide_height = Inches(SLIDE_W), Inches(SLIDE_H)
    bg_cache: dict[int, bytes] = {}
    total = len(slides_data)

    for idx, sdata in enumerate(slides_data):
        page = idx + 1
        layout = str(sdata.get("layout") or ("cover" if idx == 0 else "cards_grid")).lower()
        slide = _new_canva_slide(show, bg_cache, theme, variant=idx)

        if idx == 0 or layout == "cover":
            _build_cover(slide, theme, sdata, images.get(idx), total)
        elif layout == "stats":
            _build_stats(slide, theme, sdata, page, total)
        elif layout == "two_column":
            _build_two_column(slide, theme, sdata, page, total)
        elif layout == "timeline":
            _build_timeline(slide, theme, sdata, page, total)
        elif layout == "split_image":
            _build_split_image(slide, theme, sdata, images.get(idx), page, total)
        elif layout == "quote":
            _build_quote(slide, theme, sdata, page, total)
        elif layout == "closing":
            _build_closing(slide, theme, sdata, page, total)
        else:
            _build_cards_grid(slide, theme, sdata, page, total)

    buf = io.BytesIO()
    show.save(buf)
    return buf.getvalue()


def build_slides_from_markdown(content: str) -> bytes:
    """Oddiy markdown (# Sarlavha / - band) matnini ham Canva uslubida chiroyli PPTX ga aylantiradi."""
    sections: list[tuple[str, list[str]]] = []
    for line in content.splitlines():
        line = line.strip().replace("**", "")
        if line.startswith("```") or line.startswith(("FILENAME:", "Izoh:", "Mana taqdimot")):
            continue
        if line.startswith("#"):
            title = line.lstrip("# ").strip()
            if title:
                sections.append((title[:100], []))
        elif line:
            if not sections:
                sections.append(("Taqdimot", []))
            point = line.removeprefix("- ").removeprefix("* ").strip()
            if point:
                sections[-1][1].append(point)
    sections = sections or [("Taqdimot", [])]

    cover_title, cover_pts = sections[0]
    slides: list[dict] = [
        {
            "layout": "cover",
            "title": cover_title,
            "subtitle": cover_pts[0] if cover_pts else "Aniq g'oyalar. Zamonaviy dizayn.",
            "badge": "TAQDIMOT",
        }
    ]
    for i, (stitle, pts) in enumerate(sections[1:]):
        if len(pts) <= 4 and i % 2 == 0:
            slides.append(
                {
                    "layout": "cards_grid",
                    "title": stitle,
                    "items": [{"icon": f"0{j+1}", "title": p[:45], "desc": p if len(p) > 45 else ""} for j, p in enumerate(pts[:4])],
                }
            )
        else:
            slides.append(
                {
                    "layout": "split_image",
                    "title": stitle,
                    "points": pts[:4],
                }
            )
    return build_canva_presentation({"title": cover_title, "slides": slides})
