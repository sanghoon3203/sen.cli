"""Official BAQOOL Monoline-Bold Architectural Vector `SIM結果.pdf` Generator.

Combines clean Apple-HIG dual-season structure (`unslop` layout & 4px grid discipline,
adapted from Damir Sokolovsky @heydamir, CC BY 4.0) with high-visibility **Monoline Bold**
architectural drafting treatment (`2.2px–2.6px` crisp dark-ink `#18202C` monoline strokes,
`100%` opaque `#FFFFFF` knock-out fills with white halos, bold solid index blocks, bold
monoline block arrows, and **all 15 Official BAQOOL Plot Legend Symbols (`BAQOOL 標準凡例`)**
rendered both directly on the floorplans and in a dedicated Official BAQOOL Visual Legend Box).

3-Page A3 Landscape (`420mm × 297mm`, pure zero-dependency `%PDF-1.5` vector output):
- Page 1: `設計・検算用 詳細SIM結果・BAQOOL標準凡例図`
    1F / 2F / 床下 panels with bold `柱芯` block borders, in-plan authentic BAQOOL equipment
    symbols (`YV-15079`, `YV-7560`, `リタン600角`, `床下点検口600角`, `ふかし壁`, `排気グリル[○○]`,
    `給気口150Φ×2`, `パイプファン⊕`, `床下AC`, `冷房AC`, `基礎人通口☒`, `FP板`, `床下ダクト経路`),
    Monoline-Bold Dual-Season `RoomThermalCard` (`暖 XX.X°C │ 冷 XX.X°C`), and the complete
    **15-Item Official BAQOOL Visual Legend (`BAQOOL 標準凡例`)** with live counts.
- Page 2: `季節別 室温・空気循環シミュレーション比較 (冬季暖房 vs 夏季冷房)`
    Top band = `冬季暖房モード (床下暖房AC稼働)` | Bottom band = `夏季冷房モード (上部冷房AC稼働)`
    with separate warm vs cool calibrated scales + 4 Monoline-Bold numeric KPI cards.
- Page 3: `技術検算・室温確認表・BAQOOL器具集計・開口風量リスト`
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any
import unicodedata
import zlib

from .equipment_symbols import extract_equipment_and_proposal
from .physics import BuildingModel

A3_W_MM = 420.0
A3_H_MM = 297.0
DPI = 180.0
PAGE_W = int(round(A3_W_MM / 25.4 * DPI))  # 2976 logical px
PAGE_H = int(round(A3_H_MM / 25.4 * DPI))  # 2105 logical px
PDF_W_PT = A3_W_MM * 72.0 / 25.4           # 1190.5512 pt
PDF_H_PT = A3_H_MM * 72.0 / 25.4           # 841.8898 pt
PX_TO_PT = PDF_W_PT / float(PAGE_W)        # 0.4000508 pt per logical px

DISCLAIMER_LINES = [
    "※本シートは「BAQOOL」システムの温熱・換気計画を事前検証する技術資料であり、実測値を保証するものではありません。",
    "※暖房時は床下エアコン稼働（自然対流＋第3種換気）、冷房時は上部エアコン稼働時の定常バランス室温を示します。",
]

# Monoline-Bold Architectural Tokens (High-Contrast Ink + Official BAQOOL Equipment Colors)
INK_TOKENS: dict[str, tuple[int, int, int]] = {
    "page_bg": (241, 244, 249),       # crisp drafting board tint
    "surface": (255, 255, 255),       # 100% opaque knock-out white
    "raised": (228, 234, 242),        # bold header fill
    "raised_warm": (254, 238, 234),   # winter header tint
    "raised_cool": (232, 242, 254),   # summer header tint
    "mono_ink": (24, 32, 44),         # #18202C primary monoline bold border ink
    "mono_sub": (71, 85, 105),        # #475569 inner monoline divider
    "mono_grid": (176, 187, 202),     # table cell gridline
    "text_primary": (15, 23, 42),     # #0F172A deep architectural black
    "text_secondary": (51, 65, 85),   # #334155
    "text_muted": (92, 104, 122),     # #5C687A
    # Official BAQOOL Plot Symbol Colors
    "bq_red": (217, 30, 24),          # #D91E18 official BAQOOL red
    "bq_blue": (13, 86, 200),         # #0D56C8 official BAQOOL blue
    "bq_green": (14, 138, 62),        # #0E8A3E official BAQOOL green
    "bq_teal": (2, 132, 199),         # #0284C7 FP板 / 床下ダクト
    "warning": (204, 24, 24),         # alert crimson
}

# Complete 15-Item Official BAQOOL Plot Legend Catalog (exact symbols from official BAQOOL drawings)
OFFICIAL_BAQOOL_LEGEND: list[tuple[str, str, str]] = [
    ("yv15079", "床ガラリ YV-15079", "主居室用 大風量床吹出"),
    ("yv7560", "床ガラリ YV-7560", "小室・水回り用 床吹出"),
    ("return600", "リタンガラリ 600角", "実開口面積1800cm²基準"),
    ("hatch600", "床下点検口 600角", "床下AC前面メンテナンス用"),
    ("inter_open", "室間開口 W750×H50", "建具上部通気またはドア開放"),
    ("fukashi", "ふかし壁 (内法60/105)", "1F床下→2F暖気上昇ダクト"),
    ("exhaust_vb", "排気グリル VB-GE150P", "150Φ×2 保温t25mm巻"),
    ("ceil_grille", "天井通気ガラリ 60×910", "FD付 階間通気用"),
    ("uf_ac", "床下暖房用エアコン", "定格暖房6.0kW以上・寒冷地用"),
    ("cool_ac", "冷房メイン用エアコン", "定格冷房2.8kW以上・上部設置"),
    ("supply_150", "給気口 150Φ×2", "外気導入 保温t25mm巻"),
    ("pipe_fan", "高気密パイプファン", "24h局所排気(三菱とじピタ等)"),
    ("uf_duct", "(仮)床下ダクト経路", "給気口→給気室 導入経路"),
    ("fp_board", "FP板 t=100mm", "①給気室 気密断熱囲い"),
    ("jintsuko", "基礎開口希望部(人通口)", "土間天端〜基礎天端まで全開"),
]

# Backward-compatibility exports
COLORS: dict[str, tuple[int, int, int]] = {
    "black": INK_TOKENS["text_primary"],
    "red": INK_TOKENS["bq_red"],
    "blue": INK_TOKENS["bq_blue"],
    "green": INK_TOKENS["bq_green"],
    "gray": INK_TOKENS["text_muted"],
    "slate": INK_TOKENS["text_secondary"],
    "white": INK_TOKENS["surface"],
}

ARROW_FILL_COLORS: dict[str, tuple[int, int, int]] = {
    "red": (224, 34, 28),
    "blue": (24, 94, 216),
    "green": (16, 148, 66),
    "black": (30, 36, 46),
}

FLOW_KIND_COLOR = {
    "supply": "blue",
    "return": "blue",
    "cool": "blue",
    "warm": "red",
    "exhaust": "black",
    "underfloor": "green",
}

FLOOR_MARKER_RGB: dict[str, tuple[int, int, int]] = {
    "B": INK_TOKENS["bq_red"],
    "FND": INK_TOKENS["bq_red"],
    "1F": INK_TOKENS["bq_blue"],
    "2F": INK_TOKENS["bq_green"],
    "3F": (109, 40, 217),
}

JWW_CAD_RGB: dict[int, tuple[int, int, int]] = {
    1: (135, 175, 195),
    2: (84, 92, 102),
    3: (108, 162, 120),
    4: (162, 150, 98),
    5: (168, 116, 168),
    6: (112, 136, 198),
    7: (156, 162, 170),
    8: (196, 114, 114),
    101: (84, 92, 102),
    102: (196, 114, 114),
    103: (108, 162, 120),
    104: (112, 136, 198),
    117: (104, 166, 118),
}

_FONT_DIRS = [
    "/System/Library/Fonts",
    "/System/Library/Fonts/Supplemental",
    "/Library/Fonts",
    "C:/Windows/Fonts",
    "/usr/share/fonts/opentype/noto",
    "/usr/share/fonts/truetype/noto",
    "/usr/share/fonts",
]

_PREFERRED_REGULAR = [
    "ヒラギノ角ゴシック w3.ttc",
    "ヒラギノ角ゴシック w4.ttc",
    "hiragino sans w3.ttc",
    "hiragino sans w4.ttc",
    "yugothm.ttc",
    "yugothr.ttc",
    "meiryo.ttc",
    "msgothic.ttc",
    "notosanscjk-regular.ttc",
    "notosanscjkjp-regular.otf",
    "arial unicode.ttf",
]

_PREFERRED_BOLD = [
    "ヒラギノ角ゴシック w6.ttc",
    "ヒラギノ角ゴシック w5.ttc",
    "hiragino sans w6.ttc",
    "hiragino sans w5.ttc",
    "yugothb.ttc",
    "meiryob.ttc",
    "notosanscjk-bold.ttc",
    "notosanscjkjp-bold.otf",
] + _PREFERRED_REGULAR

_FONT_PATH_CACHE: dict[bool, str | None] = {}

_WINANSI_DIRECT = {
    "\u00b0": 0xB0,  # °
    "\u00b1": 0xB1,  # ±
    "\u00b2": 0xB2,  # ²
    "\u00b3": 0xB3,  # ³
    "\u00d7": 0xD7,  # ×
}

_NOISY_CAD_TEXT_RE = re.compile(
    r"(?:^[-+]?\d[\d,.\s]*(?:mm|寸|帖|坪)?$"
    r"|^(?:Q[A-Z]{2,3}|SX[A-Z]{0,2}|W-?\d{1,2}|FL[+-=]|GL[+-=]|CH[+-=]|H=\d|W=\d)"
    r"|上端|下端|下がり壁|腰壁|手摺壁|非耐力壁|耐力壁|通気用|定格|メーカー|ワイヤード|※|注意|仕様|担当|平面.*図|S=1/)",
    re.IGNORECASE,
)


def _discover_font_path(bold: bool = False) -> str | None:
    if bold in _FONT_PATH_CACHE:
        return _FONT_PATH_CACHE[bold]
    found: dict[str, str] = {}
    for d in _FONT_DIRS:
        if not os.path.isdir(d):
            continue
        try:
            for fn in os.listdir(d):
                low = unicodedata.normalize("NFC", fn).lower()
                if low.endswith((".ttc", ".ttf", ".otf")) and low not in found:
                    found[low] = os.path.join(d, fn)
        except OSError:
            continue
    prefs = _PREFERRED_BOLD if bold else _PREFERRED_REGULAR
    picked = None
    for target in prefs:
        if target in found:
            picked = found[target]
            break
    if picked is None:
        for k, fp in found.items():
            if any(h in k for h in ("hiragino", "noto", "gothic", "meiryo", "ヒラギノ")):
                picked = fp
                break
    _FONT_PATH_CACHE[bold] = picked
    return picked


def _find_font(size: int, bold: bool = False):
    from PIL import ImageFont

    fp = _discover_font_path(bold=bold)
    if fp:
        try:
            return ImageFont.truetype(fp, max(8, int(size)))
        except Exception:
            pass
    return ImageFont.load_default()


def _safe_text(text: str) -> str:
    return (
        str(text)
        .replace("★", "")
        .replace("●", "")
        .replace("–", "〜")
        .replace("—", " - ")
        .replace("℃", "°C")
        .replace("㎡", "m²")
        .replace("㎥", "m³")
        .replace("✕", "×")
        .replace("·", "・")
    )


def _text_size(draw, text: str, font) -> tuple[int, int]:
    bb = draw.textbbox((0, 0), text, font=font)
    return (max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1]))


def _rot_rect_mm(cx: float, cy: float, w_mm: float, d_mm: float, angle_deg: float = 0.0) -> list[tuple[float, float]]:
    ang = math.radians(angle_deg)
    ca, sa = math.cos(ang), math.sin(ang)
    hw, hd = w_mm * 0.5, d_mm * 0.5
    return [
        (cx + x * ca - y * sa, cy + x * sa + y * ca)
        for x, y in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd))
    ]


def _winter_temp_tint(t_c: float, t_min: float = 16.0, t_max: float = 26.0) -> tuple[int, int, int]:
    if t_max <= t_min:
        return (242, 236, 226)
    u = max(0.0, min(1.0, (t_c - t_min) / (t_max - t_min)))
    stops = [
        (0.00, (182, 206, 238)),
        (0.35, (210, 232, 222)),
        (0.58, (250, 236, 198)),
        (0.80, (248, 208, 166)),
        (1.00, (240, 170, 148)),
    ]
    for k in range(len(stops) - 1):
        u0, c0 = stops[k]
        u1, c1 = stops[k + 1]
        if u <= u1:
            f = (u - u0) / max(u1 - u0, 1e-6)
            return (
                int(c0[0] + (c1[0] - c0[0]) * f),
                int(c0[1] + (c1[1] - c0[1]) * f),
                int(c0[2] + (c1[2] - c0[2]) * f),
            )
    return stops[-1][1]


def _summer_temp_tint(t_c: float, t_min: float = 23.0, t_max: float = 29.0) -> tuple[int, int, int]:
    if t_max <= t_min:
        return (210, 232, 248)
    u = max(0.0, min(1.0, (t_c - t_min) / (t_max - t_min)))
    stops = [
        (0.00, (170, 218, 246)),
        (0.42, (202, 230, 246)),
        (0.67, (230, 238, 220)),
        (0.85, (248, 214, 180)),
        (1.00, (244, 176, 166)),
    ]
    for k in range(len(stops) - 1):
        u0, c0 = stops[k]
        u1, c1 = stops[k + 1]
        if u <= u1:
            f = (u - u0) / max(u1 - u0, 1e-6)
            return (
                int(c0[0] + (c1[0] - c0[0]) * f),
                int(c0[1] + (c1[1] - c0[1]) * f),
                int(c0[2] + (c1[2] - c0[2]) * f),
            )
    return stops[-1][1]


class _OccupancyTracker:
    """Tracks placed rectangles & arrow segments to guarantee zero label-on-label collisions."""

    def __init__(self, width: int, height: int) -> None:
        self.w = width
        self.h = height
        self.rects: list[tuple[float, float, float, float]] = []
        self.cad_rects: list[tuple[float, float, float, float]] = []
        self.arrows: list[tuple[tuple[float, float], tuple[float, float], float]] = []

    @staticmethod
    def _intersects(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 0.0) -> bool:
        return (a[0] - pad) < b[2] and (a[2] + pad) > b[0] and (a[1] - pad) < b[3] and (a[3] + pad) > b[1]

    @staticmethod
    def _pt_seg_dist(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
        vx, vy = b[0] - a[0], b[1] - a[1]
        l2 = vx * vx + vy * vy
        if l2 < 1e-6:
            return math.hypot(px - a[0], py - a[1])
        t = max(0.0, min(1.0, ((px - a[0]) * vx + (py - a[1]) * vy) / l2))
        return math.hypot(px - (a[0] + t * vx), py - (a[1] + t * vy))

    def _rect_hits_arrow(self, rect: tuple[float, float, float, float]) -> bool:
        x0, y0, x1, y1 = rect
        pts = ((x0, y0), (x1, y0), (x0, y1), (x1, y1), ((x0 + x1) * 0.5, (y0 + y1) * 0.5))
        for a, b, clr in self.arrows:
            if max(a[0], b[0]) + clr < x0 or min(a[0], b[0]) - clr > x1:
                continue
            if max(a[1], b[1]) + clr < y0 or min(a[1], b[1]) - clr > y1:
                continue
            for px, py in pts:
                if self._pt_seg_dist(px, py, a, b) < clr:
                    return True
            for k in range(5):
                t = k / 4.0
                sx = a[0] + (b[0] - a[0]) * t
                sy = a[1] + (b[1] - a[1]) * t
                cx = min(max(sx, x0), x1)
                cy = min(max(sy, y0), y1)
                if math.hypot(sx - cx, sy - cy) < clr:
                    return True
        return False

    def place_clear(
        self,
        ax: float,
        ay: float,
        w: float,
        h: float,
        *,
        align: str = "center",
        bounds: tuple[float, float, float, float] | None = None,
        radii: tuple[float, ...] = (0.0, 16.0, 28.0, 44.0, 60.0, 80.0, 104.0, 132.0, 164.0, 200.0, 240.0, 284.0, 332.0),
    ) -> tuple[float, float, tuple[float, float, float, float]]:
        bx0, by0, bx1, by1 = bounds or (16.0, 16.0, self.w - 16.0, self.h - 16.0)

        def make_rect(cx: float, cy: float) -> tuple[float, float, float, float]:
            if align == "left":
                return (cx, cy - h * 0.5, cx + w, cy + h * 0.5)
            if align == "right":
                return (cx - w, cy - h * 0.5, cx, cy + h * 0.5)
            return (cx - w * 0.5, cy - h * 0.5, cx + w * 0.5, cy + h * 0.5)

        best_cost = 1e18
        best_xy = (ax, ay)
        best_r = make_rect(ax, ay)
        for r in radii:
            degs = (0,) if r == 0.0 else range(0, 360, 18)
            for deg in degs:
                rad = math.radians(deg)
                raw_cx = ax + r * math.cos(rad)
                raw_cy = ay + r * math.sin(rad)
                if align == "left":
                    cx = min(max(raw_cx, bx0), max(bx0, bx1 - w))
                elif align == "right":
                    cx = min(max(raw_cx, bx0 + w), max(bx0 + w, bx1))
                else:
                    cx = min(max(raw_cx, bx0 + w * 0.5), max(bx0 + w * 0.5, bx1 - w * 0.5))
                cy = min(max(raw_cy, by0 + h * 0.5), max(by0 + h * 0.5, by1 - h * 0.5))
                rect = make_rect(cx, cy)
                clamp_pen = 0.45 * math.hypot(cx - raw_cx, cy - raw_cy)
                cost = 0.75 * r + clamp_pen
                if rect[0] < bx0 - 1.0 or rect[1] < by0 - 1.0 or rect[2] > bx1 + 1.0 or rect[3] > by1 + 1.0:
                    cost += 140000.0
                hit_cnt = sum(1 for pr in self.rects if self._intersects(rect, pr, pad=4.0))
                if hit_cnt:
                    cost += 2400000.0 * hit_cnt
                if self._rect_hits_arrow(rect):
                    cost += 14000.0
                if any(self._intersects(rect, cr, pad=1.0) for cr in self.cad_rects):
                    cost += 600.0
                if cost < best_cost:
                    best_cost = cost
                    best_xy = (cx, cy)
                    best_r = rect
                    if r == 0.0 and cost < 10.0:
                        return best_xy[0], best_xy[1], best_r
        return best_xy[0], best_xy[1], best_r

    def count_overlaps(self) -> int:
        cnt = 0
        n = len(self.rects)
        for i in range(n):
            for j in range(i + 1, n):
                if self._intersects(self.rects[i], self.rects[j], pad=-2.5):
                    cnt += 1
        return cnt


def _draw_a3_sheet_frame(draw, w: int, h: int, title: str, right_note: str, f_title, f_sub) -> None:
    """Pillow helper retained for `proof_pdf.py` compatibility."""
    m = 32
    draw.rectangle([(0, 0), (w, h)], fill=INK_TOKENS["page_bg"])
    draw.rectangle([(m, m), (w - m, h - m)], fill=INK_TOKENS["surface"], outline=INK_TOKENS["mono_ink"], width=3)
    bar_h = 64
    draw.line([(m, m + bar_h), (w - m, m + bar_h)], fill=INK_TOKENS["mono_ink"], width=2)
    draw.text((m + 24, m + 16), _safe_text(title), fill=INK_TOKENS["text_primary"], font=f_title)
    if right_note:
        rn = _safe_text(right_note)
        rw, _ = _text_size(draw, rn, f_sub)
        draw.text((w - m - 24 - rw, m + 24), rn, fill=INK_TOKENS["text_secondary"], font=f_sub)


def _draw_cad_backdrop_in_viewport(
    draw,
    backdrop: dict[str, Any],
    story_meta: dict[str, Any],
    map_pt,
    clip_mm: tuple[float, float, float, float],
    occ: _OccupancyTracker,
    font_cad,
) -> None:
    """Pillow helper retained for diagnostic zoom crops (`verify_block_zuke.py`)."""
    reg = (story_meta.get("registration") or {}).get("offset") or [0.0, 0.0]
    dx_b, dy_b = float(reg[0]), float(reg[1])
    sc = float(story_meta.get("scale") or backdrop.get("scale") or 100.0)
    cx0, cy0, cx1, cy1 = clip_mm

    def to_bld(px_mm: float, py_mm: float) -> tuple[float, float]:
        return (px_mm * sc + dx_b, py_mm * sc + dy_b)

    for seg in backdrop.get("lines") or []:
        if len(seg) < 5:
            continue
        b0 = to_bld(float(seg[0]), float(seg[1]))
        b1 = to_bld(float(seg[2]), float(seg[3]))
        if max(b0[0], b1[0]) < cx0 or min(b0[0], b1[0]) > cx1 or max(b0[1], b1[1]) < cy0 or min(b0[1], b1[1]) > cy1:
            continue
        col_id = int(seg[4])
        sty = int(seg[5]) if len(seg) > 5 else 1
        rgb = JWW_CAD_RGB.get(col_id, (92, 98, 108))
        p0, p1 = map_pt(b0), map_pt(b1)
        w_px = 2 if col_id in (2, 6, 8, 101) else 1
        if sty >= 2:
            lx, ly = p1[0] - p0[0], p1[1] - p0[1]
            L = math.hypot(lx, ly)
            if L > 12.0:
                steps = min(80, int(L / 10.0))
                for k in range(0, max(1, steps), 2):
                    t0, t1 = k / max(1, steps), min(1.0, (k + 1) / max(1, steps))
                    draw.line([(p0[0] + lx * t0, p0[1] + ly * t0), (p0[0] + lx * t1, p0[1] + ly * t1)], fill=rgb, width=1)
                continue
        draw.line([p0, p1], fill=rgb, width=w_px)

    for arc in backdrop.get("arcs") or []:
        if len(arc) < 6:
            continue
        bc = to_bld(float(arc[0]), float(arc[1]))
        if bc[0] < cx0 or bc[0] > cx1 or bc[1] < cy0 or bc[1] > cy1:
            continue
        r_b = float(arc[2]) * sc
        start, sweep = float(arc[3]), float(arc[4])
        rgb = JWW_CAD_RGB.get(int(arc[5]), (120, 128, 138))
        steps = max(6, min(28, int(abs(sweep) / (math.pi / 12)) + 1))
        pts = [map_pt((bc[0] + r_b * math.cos(start + sweep * k / steps), bc[1] + r_b * math.sin(start + sweep * k / steps))) for k in range(steps + 1)]
        draw.line(pts, fill=rgb, width=1)


# =============================================================================
# Pure-Python Zero-Dependency Infinite-Resolution Vector PDF Engine (`%PDF-1.5`)
# =============================================================================

def _char_em_width(ch: str, bold: bool = False) -> float:
    code = ord(ch)
    if ch in " .,:;|!iIl1'`":
        return 0.30 if not bold else 0.32
    if ch in "()-/[]{}tfrj":
        return 0.36 if not bold else 0.39
    if ch in "²³°":
        return 0.40
    if 0x30 <= code <= 0x39:
        return 0.56 if not bold else 0.58
    if 0x61 <= code <= 0x7A:
        if ch in "mw":
            return 0.80 if not bold else 0.83
        return 0.53 if not bold else 0.56
    if 0x41 <= code <= 0x5A:
        if ch in "MW":
            return 0.88 if not bold else 0.91
        return 0.68 if not bold else 0.71
    if code <= 0x7E or ch in _WINANSI_DIRECT:
        return 0.58
    if "\uFF61" <= ch <= "\uFF9F":
        return 0.52
    return 1.00


def _measure_vec_text(text: str, size_px: float, bold: bool = False) -> tuple[float, float]:
    s = _safe_text(text)
    if not s:
        return (1.0, size_px)
    em_sum = sum(_char_em_width(ch, bold=bold) for ch in s)
    return (max(1.0, em_sum * size_px), size_px * 1.12)


def _is_winansi_char(ch: str) -> bool:
    c = ord(ch)
    return (0x20 <= c <= 0x7E) or (ch in _WINANSI_DIRECT)


def _encode_winansi_bytes(seg: str) -> str:
    out: list[str] = []
    for ch in seg:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "(":
            out.append("\\(")
        elif ch == ")":
            out.append("\\)")
        elif ch in _WINANSI_DIRECT:
            out.append(f"\\{_WINANSI_DIRECT[ch]:03o}")
        else:
            out.append(ch)
    return "".join(out)


class _VectorPage:
    """Single A3 landscape vector PDF page in `2976 × 2105` 4px-aligned logical coordinates."""

    _ALPHA_STATES = {
        1.00: "GS0",
        0.10: "GS10",
        0.22: "GS22",
        0.35: "GS35",
        0.48: "GS48",
        0.96: "GS96",
    }

    def __init__(self) -> None:
        self.ops: list[str] = ["1 j 1 J"]
        self.text_records: list[dict[str, Any]] = []
        self._cur_gs = "GS0"
        self.rect(0.0, 0.0, float(PAGE_W), float(PAGE_H), fill_rgb=INK_TOKENS["page_bg"])

    @staticmethod
    def _px(x: float) -> float:
        return x * PX_TO_PT

    @staticmethod
    def _py(y: float) -> float:
        return PDF_H_PT - y * PX_TO_PT

    @staticmethod
    def _rgb_str(rgb: tuple[int, int, int]) -> str:
        return f"{rgb[0] / 255.0:.3f} {rgb[1] / 255.0:.3f} {rgb[2] / 255.0:.3f}"

    def _set_alpha(self, alpha: float) -> None:
        nearest = min(self._ALPHA_STATES.keys(), key=lambda a: abs(a - alpha))
        gs = self._ALPHA_STATES[nearest]
        if gs != self._cur_gs:
            self.ops.append(f"/{gs} gs")
            self._cur_gs = gs

    def line(
        self,
        p0: tuple[float, float],
        p1: tuple[float, float],
        rgb: tuple[int, int, int],
        width_px: float = 2.0,
        *,
        dash_px: tuple[float, float] | None = None,
        alpha: float = 1.0,
    ) -> None:
        self._set_alpha(alpha)
        w_pt = max(0.20, width_px * PX_TO_PT)
        if dash_px:
            d0, d1 = dash_px[0] * PX_TO_PT, dash_px[1] * PX_TO_PT
            self.ops.append(f"[{d0:.2f} {d1:.2f}] 0 d")
        self.ops.append(
            f"{self._rgb_str(rgb)} RG {w_pt:.2f} w "
            f"{self._px(p0[0]):.2f} {self._py(p0[1]):.2f} m {self._px(p1[0]):.2f} {self._py(p1[1]):.2f} l S"
        )
        if dash_px:
            self.ops.append("[] 0 d")

    def polyline(
        self,
        pts: list[tuple[float, float]],
        rgb: tuple[int, int, int],
        width_px: float = 2.4,
        *,
        closed: bool = False,
        halo_px: float = 0.0,
        alpha: float = 1.0,
    ) -> None:
        if len(pts) < 2:
            return
        coords = [f"{self._px(pts[0][0]):.2f} {self._py(pts[0][1]):.2f} m"]
        for p in pts[1:]:
            coords.append(f"{self._px(p[0]):.2f} {self._py(p[1]):.2f} l")
        if closed:
            coords.append("h")
        path_cmd = " ".join(coords)
        if halo_px > 0.0:
            self._set_alpha(0.96)
            hw_pt = max(0.45, (width_px + 2.0 * halo_px) * PX_TO_PT)
            self.ops.append(f"1 1 1 RG {hw_pt:.2f} w {path_cmd} S")
        self._set_alpha(alpha)
        w_pt = max(0.22, width_px * PX_TO_PT)
        self.ops.append(f"{self._rgb_str(rgb)} RG {w_pt:.2f} w {path_cmd} S")

    def polygon(
        self,
        pts: list[tuple[float, float]],
        *,
        fill_rgb: tuple[int, int, int] | None = None,
        stroke_rgb: tuple[int, int, int] | None = None,
        width_px: float = 2.0,
        fill_alpha: float = 1.0,
        hatch_rgb: tuple[int, int, int] | None = None,
        hatch_step_px: float = 12.0,
        hatch_width_px: float = 1.5,
    ) -> None:
        if len(pts) < 3:
            return
        coords = [f"{self._px(pts[0][0]):.2f} {self._py(pts[0][1]):.2f} m"]
        for p in pts[1:]:
            coords.append(f"{self._px(p[0]):.2f} {self._py(p[1]):.2f} l")
        coords.append("h")
        path_cmd = " ".join(coords)
        if fill_rgb is not None:
            self._set_alpha(fill_alpha)
            self.ops.append(f"{self._rgb_str(fill_rgb)} rg {path_cmd} f")
        if hatch_rgb is not None:
            self._set_alpha(1.0)
            hw_pt = max(0.32, hatch_width_px * PX_TO_PT)
            self.ops.append(f"q {path_cmd} W n {self._rgb_str(hatch_rgb)} RG {hw_pt:.2f} w")
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
            h_span = y1 - y0
            cur = x0 - h_span
            while cur <= x1 + h_span:
                self.ops.append(
                    f"{self._px(cur):.2f} {self._py(y1):.2f} m {self._px(cur + h_span):.2f} {self._py(y0):.2f} l S"
                )
                cur += max(4.5, hatch_step_px)
            self.ops.append("Q")
            self._cur_gs = ""
            self._set_alpha(1.0)
        if stroke_rgb is not None:
            self._set_alpha(1.0)
            w_pt = max(0.24, width_px * PX_TO_PT)
            self.ops.append(f"{self._rgb_str(stroke_rgb)} RG {w_pt:.2f} w {path_cmd} S")

    def rect(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        *,
        fill_rgb: tuple[int, int, int] | None = None,
        stroke_rgb: tuple[int, int, int] | None = None,
        width_px: float = 2.2,
        radius_px: float = 0.0,
        fill_alpha: float = 1.0,
        halo_px: float = 0.0,
    ) -> None:
        lx0, lx1 = min(x0, x1), max(x0, x1)
        ly0, ly1 = min(y0, y1), max(y0, y1)
        r = min(max(0.0, radius_px), (lx1 - lx0) * 0.5, (ly1 - ly0) * 0.5)
        if r <= 0.4:
            px0, py1 = self._px(lx0), self._py(ly1)
            pw, ph = (lx1 - lx0) * PX_TO_PT, (ly1 - ly0) * PX_TO_PT
            path_cmd = f"{px0:.2f} {py1:.2f} {pw:.2f} {ph:.2f} re"
        else:
            k = 0.55228475 * r
            p = [
                (lx0 + r, ly0),
                (lx1 - r, ly0),
                (lx1 - r + k, ly0, lx1, ly0 + r - k, lx1, ly0 + r),
                (lx1, ly1 - r),
                (lx1, ly1 - r + k, lx1 - r + k, ly1, lx1 - r, ly1),
                (lx0 + r, ly1),
                (lx0 + r - k, ly1, lx0, ly1 - r + k, lx0, ly1 - r),
                (lx0, ly0 + r),
                (lx0, ly0 + r - k, lx0 + r - k, ly0, lx0 + r, ly0),
            ]
            cmds = [
                f"{self._px(p[0][0]):.2f} {self._py(p[0][1]):.2f} m",
                f"{self._px(p[1][0]):.2f} {self._py(p[1][1]):.2f} l",
                f"{self._px(p[2][0]):.2f} {self._py(p[2][1]):.2f} {self._px(p[2][2]):.2f} {self._py(p[2][3]):.2f} {self._px(p[2][4]):.2f} {self._py(p[2][5]):.2f} c",
                f"{self._px(p[3][0]):.2f} {self._py(p[3][1]):.2f} l",
                f"{self._px(p[4][0]):.2f} {self._py(p[4][1]):.2f} {self._px(p[4][2]):.2f} {self._py(p[4][3]):.2f} {self._px(p[4][4]):.2f} {self._py(p[4][5]):.2f} c",
                f"{self._px(p[5][0]):.2f} {self._py(p[5][1]):.2f} l",
                f"{self._px(p[6][0]):.2f} {self._py(p[6][1]):.2f} {self._px(p[6][2]):.2f} {self._py(p[6][3]):.2f} {self._px(p[6][4]):.2f} {self._py(p[6][5]):.2f} c",
                f"{self._px(p[7][0]):.2f} {self._py(p[7][1]):.2f} l",
                f"{self._px(p[8][0]):.2f} {self._py(p[8][1]):.2f} {self._px(p[8][2]):.2f} {self._py(p[8][3]):.2f} {self._px(p[8][4]):.2f} {self._py(p[8][5]):.2f} c h",
            ]
            path_cmd = " ".join(cmds)

        if halo_px > 0.0:
            self._set_alpha(0.96)
            hw_pt = max(0.6, (width_px + 2.0 * halo_px) * PX_TO_PT)
            self.ops.append(f"1 1 1 RG {hw_pt:.2f} w {path_cmd} S")

        if fill_rgb is not None and stroke_rgb is not None and abs(fill_alpha - 1.0) < 0.03:
            self._set_alpha(1.0)
            w_pt = max(0.24, width_px * PX_TO_PT)
            self.ops.append(f"{self._rgb_str(fill_rgb)} rg {self._rgb_str(stroke_rgb)} RG {w_pt:.2f} w {path_cmd} B")
        else:
            if fill_rgb is not None:
                self._set_alpha(fill_alpha)
                self.ops.append(f"{self._rgb_str(fill_rgb)} rg {path_cmd} f")
            if stroke_rgb is not None:
                self._set_alpha(1.0)
                w_pt = max(0.24, width_px * PX_TO_PT)
                self.ops.append(f"{self._rgb_str(stroke_rgb)} RG {w_pt:.2f} w {path_cmd} S")

    def circle(
        self,
        cx: float,
        cy: float,
        r_px: float,
        *,
        fill_rgb: tuple[int, int, int] | None = None,
        stroke_rgb: tuple[int, int, int] | None = None,
        width_px: float = 2.2,
        fill_alpha: float = 1.0,
    ) -> None:
        x, y, r = self._px(cx), self._py(cy), r_px * PX_TO_PT
        k = 0.55228475 * r
        path_cmd = (
            f"{x + r:.2f} {y:.2f} m "
            f"{x + r:.2f} {y + k:.2f} {x + k:.2f} {y + r:.2f} {x:.2f} {y + r:.2f} c "
            f"{x - k:.2f} {y + r:.2f} {x - r:.2f} {y + k:.2f} {x - r:.2f} {y:.2f} c "
            f"{x - r:.2f} {y - k:.2f} {x - k:.2f} {y - r:.2f} {x:.2f} {y - r:.2f} c "
            f"{x + k:.2f} {y - r:.2f} {x + r:.2f} {y - k:.2f} {x + r:.2f} {y:.2f} c h"
        )
        if fill_rgb is not None:
            self._set_alpha(fill_alpha)
            self.ops.append(f"{self._rgb_str(fill_rgb)} rg {path_cmd} f")
        if stroke_rgb is not None:
            self._set_alpha(1.0)
            w_pt = max(0.24, width_px * PX_TO_PT)
            self.ops.append(f"{self._rgb_str(stroke_rgb)} RG {w_pt:.2f} w {path_cmd} S")

    def text(
        self,
        x_px: float,
        y_top_px: float,
        text: str,
        size_px: float,
        rgb: tuple[int, int, int],
        *,
        bold: bool = False,
        align: str = "left",
        alpha: float = 1.0,
    ) -> tuple[float, float]:
        s = _safe_text(text)
        if not s:
            return (0.0, size_px)
        tw, th = _measure_vec_text(s, size_px, bold=bold)
        draw_x = x_px - tw * 0.5 if align == "center" else (x_px - tw if align == "right" else x_px)
        base_y = y_top_px + size_px * 0.83

        runs: list[tuple[bool, str]] = []
        cur: list[str] = []
        cur_wa: bool | None = None
        for ch in s:
            wa = _is_winansi_char(ch)
            if cur_wa is None or wa == cur_wa:
                cur.append(ch)
                cur_wa = wa
            else:
                runs.append((cur_wa, "".join(cur)))
                cur = [ch]
                cur_wa = wa
        if cur and cur_wa is not None:
            runs.append((cur_wa, "".join(cur)))

        f_lat = "F2" if bold else "F1"
        f_cjk = "F4" if bold else "F3"
        sz_pt = max(3.2, size_px * PX_TO_PT)
        tj_parts: list[str] = []
        for is_wa, seg in runs:
            if is_wa:
                tj_parts.append(f"/{f_lat} {sz_pt:.2f} Tf ({_encode_winansi_bytes(seg)}) Tj")
            else:
                hx = seg.encode("utf-16-be").hex().upper()
                tj_parts.append(f"/{f_cjk} {sz_pt:.2f} Tf <{hx}> Tj")

        self._set_alpha(alpha)
        self.text_records.append({
            "x_pt": self._px(draw_x),
            "y_pt": base_y * PX_TO_PT,
            "text": s,
            "size_pt": sz_pt,
            "rgb": rgb,
            "bold": bold,
            "alpha": alpha,
        })
        self.ops.append(
            f"BT {self._rgb_str(rgb)} rg {self._px(draw_x):.2f} {self._py(base_y):.2f} Td {' '.join(tj_parts)} ET"
        )
        return (tw, th)

    def block_arrow(
        self,
        p0: tuple[float, float],
        p1: tuple[float, float],
        fill_rgb: tuple[int, int, int],
        *,
        shaft_px: float = 3.6,
        head_len_px: float = 13.5,
        head_w_px: float = 10.5,
        halo: bool = True,
    ) -> tuple[tuple[float, float], tuple[float, float], float] | None:
        """High-visibility Monoline-Bold architectural block arrow (`1.6px` dark ink outline + white halo)."""
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        seg_len = math.hypot(dx, dy)
        if seg_len < 8.0:
            return None
        ux, uy = dx / seg_len, dy / seg_len
        nx, ny = -uy, ux
        sw = max(2.0, min(shaft_px, seg_len * 0.22))
        hw = max(sw * 2.05, head_w_px * 0.65)
        hl = min(max(head_len_px * 0.92, hw * 1.40), seg_len * 0.56)
        base = (p1[0] - ux * hl, p1[1] - uy * hl)
        poly = [
            (p0[0] + nx * sw, p0[1] + ny * sw),
            (base[0] + nx * sw, base[1] + ny * sw),
            (base[0] + nx * hw, base[1] + ny * hw),
            p1,
            (base[0] - nx * hw, base[1] - ny * hw),
            (base[0] - nx * sw, base[1] - ny * sw),
            (p0[0] - nx * sw, p0[1] - ny * sw),
        ]
        if halo:
            self.polyline(poly, (255, 255, 255), width_px=3.2, closed=True)
        self.polygon(poly, fill_rgb=fill_rgb, stroke_rgb=INK_TOKENS["mono_ink"], width_px=1.6)
        return (p0, p1, hw + 4.0)

    def sleek_flow_arrow(
        self,
        p0: tuple[float, float],
        p1: tuple[float, float],
        rgb: tuple[int, int, int],
        *,
        width_px: float = 3.6,
    ) -> tuple[tuple[float, float], tuple[float, float], float] | None:
        return self.block_arrow(p0, p1, rgb, shaft_px=width_px * 0.92, head_len_px=13.5, head_w_px=width_px * 2.8)

    def text_tag(
        self,
        cx: float,
        cy: float,
        text: str,
        size_px: float,
        text_rgb: tuple[int, int, int],
        *,
        bold: bool = True,
        align: str = "center",
        fill_rgb: tuple[int, int, int] = (255, 255, 255),
        border_rgb: tuple[int, int, int] | None = (24, 32, 44),
        border_w: float = 1.9,
        pad_x: float = 7.0,
        pad_y: float = 3.5,
        radius_px: float = 4.0,
        fill_alpha: float = 1.0,
    ) -> tuple[float, float, float, float]:
        """Monoline-Bold high-contrast tag (`100%` opaque fill + crisp `1.9px` monoline border)."""
        s = _safe_text(text)
        tw, th = _measure_vec_text(s, size_px, bold=bold)
        bw = tw + 2.0 * pad_x
        bh = th + 2.0 * pad_y
        x0 = cx if align == "left" else (cx - bw if align == "right" else cx - bw * 0.5)
        y0 = cy - bh * 0.5
        x1, y1 = x0 + bw, y0 + bh
        self.rect(
            x0, y0, x1, y1,
            fill_rgb=fill_rgb,
            stroke_rgb=border_rgb,
            width_px=border_w if border_rgb else 0.0,
            radius_px=radius_px,
            fill_alpha=fill_alpha,
            halo_px=1.6 if border_rgb else 0.0,
        )
        self.text(x0 + pad_x, y0 + pad_y, s, size_px, text_rgb, bold=bold, align="left")
        return (x0, y0, x1, y1)

    text_pill = text_tag

    # =========================================================================
    # Monoline-Bold `RoomThermalCard` & Authentic Official BAQOOL Symbol Renderer
    # =========================================================================

    @staticmethod
    def measure_room_thermal_card(
        no: int,
        room_name: str,
        winter_c: float | None,
        summer_c: float | None,
        *,
        compact: bool = False,
    ) -> tuple[float, float]:
        nm_sz = 14.0 if compact else 15.0
        val_sz = 12.5 if compact else 13.5
        w_nm, _ = _measure_vec_text(room_name, nm_sz, bold=True)
        w_no, _ = _measure_vec_text(str(no), 11.5, bold=True)
        top_w = max(22.0, w_no + 10.0) + 8.0 + w_nm

        if winter_c is not None and summer_c is not None:
            w_heat, _ = _measure_vec_text(f"暖 {winter_c:.1f}°C", val_sz, bold=True)
            w_cool, _ = _measure_vec_text(f"冷 {summer_c:.1f}°C", val_sz, bold=True)
            bot_w = w_heat + 26.0 + w_cool
            bh = 44.0 if compact else 48.0  # crisp 4px scale
            bw = math.ceil((max(top_w, bot_w) + 18.0) / 4.0) * 4.0
            return (bw, bh)

        single_txt = f"冬 {winter_c:.1f}°C" if winter_c is not None else (f"夏 {summer_c:.1f}°C" if summer_c is not None else "-")
        bot_w, _ = _measure_vec_text(single_txt, val_sz, bold=True)
        bh = 30.0
        return (math.ceil((top_w + 10.0 + bot_w + 16.0) / 4.0) * 4.0, bh)

    def room_thermal_card(
        self,
        cx: float,
        cy: float,
        no: int,
        story: str,
        room_name: str,
        winter_c: float | None,
        summer_c: float | None,
        *,
        compact: bool = False,
        warn_winter: bool = False,
        warn_summer: bool = False,
    ) -> tuple[float, float, float, float]:
        """Monoline-Bold Dual-Season Room Card (`2.4px` `#18202C` border, solid floor index badge, white knock-out halo)."""
        bw, bh = self.measure_room_thermal_card(no, room_name, winter_c, summer_c, compact=compact)
        x0, y0 = cx - bw * 0.5, cy - bh * 0.5
        x1, y1 = x0 + bw, y0 + bh
        has_warn = warn_winter or warn_summer
        border_c = INK_TOKENS["warning"] if has_warn else INK_TOKENS["mono_ink"]
        border_w = 2.8 if has_warn else 2.4
        card_fill = (255, 246, 246) if has_warn else INK_TOKENS["surface"]

        self.rect(
            x0, y0, x1, y1,
            fill_rgb=card_fill,
            stroke_rgb=border_c,
            width_px=border_w,
            radius_px=6.0,
            fill_alpha=1.0,
            halo_px=2.6,
        )

        nm_sz = 14.0 if compact else 15.0
        val_sz = 12.5 if compact else 13.5
        no_s = str(no)
        w_no, _ = _measure_vec_text(no_s, 11.5, bold=True)
        chip_w = max(22.0, w_no + 10.0)
        fl_col = (
            INK_TOKENS["bq_blue"]
            if (story == "B" and no == 1)
            else FLOOR_MARKER_RGB.get(story, INK_TOKENS["mono_ink"])
        )

        # Single-line card for crawlspace compartments (`[2] 熱源室  冬 32.0°C`)
        if winter_c is None or summer_c is None:
            cy_mid = (y0 + y1) * 0.5
            self.rect(x0 + 6.0, cy_mid - 9.0, x0 + 6.0 + chip_w, cy_mid + 9.0, fill_rgb=fl_col, radius_px=3.5)
            self.text(x0 + 6.0 + chip_w * 0.5, cy_mid - 6.2, no_s, 11.5, (255, 255, 255), bold=True, align="center")
            if room_name:
                self.text(x0 + 6.0 + chip_w + 6.0, cy_mid - nm_sz * 0.52, room_name, nm_sz, INK_TOKENS["text_primary"], bold=True)
            v_lbl = f"冬 {winter_c:.1f}°C" if winter_c is not None else (f"夏 {summer_c:.1f}°C" if summer_c is not None else "-")
            v_col = INK_TOKENS["bq_blue"] if (story == "B" and no == 1) else (INK_TOKENS["bq_red"] if (story == "B" and no == 2) else INK_TOKENS["text_primary"])
            self.text(x1 - 8.0, cy_mid - val_sz * 0.52, v_lbl, val_sz, v_col, bold=True, align="right")
            return (x0, y0, x1, y1)

        # Top Row: Solid bold floor-colored index block + Bold dark room name
        row1_y = y0 + 5.0
        self.rect(x0 + 7.0, row1_y, x0 + 7.0 + chip_w, row1_y + 17.0, fill_rgb=fl_col, radius_px=3.5)
        self.text(x0 + 7.0 + chip_w * 0.5, row1_y + 2.5, no_s, 11.5, (255, 255, 255), bold=True, align="center")
        self.text(x0 + 7.0 + chip_w + 7.0, row1_y + 1.2, room_name, nm_sz, INK_TOKENS["text_primary"], bold=True)

        # Crisp `1.6px` Monoline T-Divider
        div_y = y0 + (24.0 if compact else 26.0)
        self.line((x0 + 2.0, div_y), (x1 - 2.0, div_y), INK_TOKENS["mono_sub"], width_px=1.6)
        mid_x = (x0 + x1) * 0.5
        self.line((mid_x, div_y), (mid_x, y1 - 2.0), INK_TOKENS["mono_sub"], width_px=1.6)

        row2_y = div_y + (4.0 if compact else 5.0)
        # Left half: Winter Heating (`暖`)
        self.text(x0 + 8.0, row2_y + 0.5, "暖", val_sz - 0.5, INK_TOKENS["bq_red"], bold=True)
        w_val_col = INK_TOKENS["warning"] if warn_winter else INK_TOKENS["text_primary"]
        self.text(mid_x - 7.0, row2_y, f"{winter_c:.1f}°C", val_sz, w_val_col, bold=True, align="right")

        # Right half: Summer Cooling (`冷`)
        self.text(mid_x + 7.0, row2_y + 0.5, "冷", val_sz - 0.5, INK_TOKENS["bq_blue"], bold=True)
        c_val_col = INK_TOKENS["warning"] if warn_summer else INK_TOKENS["text_primary"]
        self.text(x1 - 8.0, row2_y, f"{summer_c:.1f}°C", val_sz, c_val_col, bold=True, align="right")
        return (x0, y0, x1, y1)

    def season_room_card(
        self,
        cx: float,
        cy: float,
        room_name: str,
        season_tag: str,
        temp_c: float,
        *,
        is_winter: bool = True,
        is_warning: bool = False,
    ) -> tuple[float, float, float, float]:
        """Monoline-Bold single-season card for Page 2 (`[暖] LDK  21.6°C` or `[冷] LDK  26.6°C`)."""
        acc = INK_TOKENS["bq_red"] if is_winter else INK_TOKENS["bq_blue"]
        t_str = f"{temp_c:.1f}°C"
        w_nm, _ = _measure_vec_text(room_name, 14.5, bold=True)
        w_t, _ = _measure_vec_text(t_str, 15.0, bold=True)
        bw = math.ceil((24.0 + 8.0 + w_nm + 12.0 + w_t + 16.0) / 4.0) * 4.0
        bh = 30.0
        x0, y0 = cx - bw * 0.5, cy - bh * 0.5
        x1, y1 = x0 + bw, y0 + bh
        b_col = INK_TOKENS["warning"] if is_warning else INK_TOKENS["mono_ink"]
        self.rect(x0, y0, x1, y1, fill_rgb=INK_TOKENS["surface"], stroke_rgb=b_col, width_px=(2.6 if is_warning else 2.2), radius_px=6.0, fill_alpha=1.0, halo_px=2.2)
        self.rect(x0 + 6.0, y0 + 5.0, x0 + 26.0, y1 - 5.0, fill_rgb=acc, radius_px=3.5)
        self.text(x0 + 16.0, y0 + 7.5, season_tag, 12.0, (255, 255, 255), bold=True, align="center")
        self.text(x0 + 33.0, y0 + 7.0, room_name, 14.5, INK_TOKENS["text_primary"], bold=True)
        self.text(x1 - 8.0, y0 + 6.8, t_str, 15.0, INK_TOKENS["warning"] if is_warning else INK_TOKENS["text_primary"], bold=True, align="right")
        return (x0, y0, x1, y1)

    def draw_baqool_official_symbol(
        self,
        cx: float,
        cy: float,
        sym_key: str,
        *,
        w_px: float = 36.0,
        h_px: float = 18.0,
    ) -> None:
        """Render the exact authentic Monoline-Bold BAQOOL Legend symbol matching official BAQOOL plot sheets."""
        red = INK_TOKENS["bq_red"]
        blue = INK_TOKENS["bq_blue"]
        green = INK_TOKENS["bq_green"]
        teal = INK_TOKENS["bq_teal"]
        hw, hh = w_px * 0.5, h_px * 0.5

        if sym_key == "yv15079":
            self.rect(cx - hw, cy - hh * 0.55, cx + hw, cy + hh * 0.55, fill_rgb=red, stroke_rgb=(136, 18, 14), width_px=2.0, radius_px=1.5)
        elif sym_key == "yv7560":
            self.rect(cx - hw, cy - hh * 0.50, cx + hw, cy + hh * 0.50, fill_rgb=(255, 255, 255), stroke_rgb=red, width_px=2.4, radius_px=1.5)
        elif sym_key == "return600":
            s = min(hw, hh) * 1.02
            pts = [(cx - s, cy - s), (cx + s, cy - s), (cx + s, cy + s), (cx - s, cy + s)]
            self.polygon(pts, fill_rgb=(255, 246, 246), stroke_rgb=red, width_px=2.3, hatch_rgb=red, hatch_step_px=6.5, hatch_width_px=1.6)
        elif sym_key == "hatch600":
            s = min(hw, hh) * 1.02
            self.rect(cx - s, cy - s, cx + s, cy + s, fill_rgb=(246, 255, 249), stroke_rgb=green, width_px=2.3)
            self.line((cx - s, cy - s), (cx + s, cy + s), green, width_px=2.0)
            self.line((cx - s, cy + s), (cx + s, cy - s), green, width_px=2.0)
        elif sym_key == "inter_open":
            p0 = (cx - hw * 0.72, cy + hh * 0.78)
            p1 = (cx + hw * 0.72, cy - hh * 0.78)
            self.line(p0, p1, red, width_px=2.4)
            self.polyline([(p1[0] - 6.5, p1[1] + 1.0), p1, (p1[0] - 1.0, p1[1] + 6.5)], red, width_px=2.2)
            self.polyline([(p0[0] + 6.5, p0[1] - 1.0), p0, (p0[0] + 1.0, p0[1] - 6.5)], red, width_px=2.2)
        elif sym_key == "fukashi":
            self.rect(cx - hw, cy - hh * 0.52, cx + hw * 0.08, cy + hh * 0.52, fill_rgb=blue, stroke_rgb=(8, 54, 138), width_px=2.0, radius_px=1.5)
            self.text(cx + hw * 0.18, cy - 5.5, "105", 10.0, blue, bold=True)
        elif sym_key == "exhaust_vb":
            self.rect(cx - hw * 0.88, cy - hh * 0.78, cx + hw * 0.88, cy + hh * 0.78, fill_rgb=(246, 255, 249), stroke_rgb=green, width_px=2.1, radius_px=2.0)
            r_c = min(hw * 0.32, hh * 0.52)
            self.circle(cx - hw * 0.40, cy, r_c, fill_rgb=(255, 255, 255), stroke_rgb=green, width_px=2.0)
            self.circle(cx + hw * 0.40, cy, r_c, fill_rgb=(255, 255, 255), stroke_rgb=green, width_px=2.0)
        elif sym_key == "ceil_grille":
            self.rect(cx - hw, cy - hh * 0.42, cx + hw, cy + hh * 0.42, fill_rgb=(255, 245, 245), stroke_rgb=red, width_px=2.0)
            for k in (-0.55, -0.18, 0.18, 0.55):
                self.line((cx + hw * k, cy - hh * 0.42), (cx + hw * k, cy + hh * 0.42), red, width_px=1.5)
        elif sym_key == "uf_ac":
            self.rect(cx - hw * 0.92, cy - hh * 0.75, cx + hw * 0.92, cy + hh * 0.75, fill_rgb=(255, 245, 245), stroke_rgb=red, width_px=2.3, radius_px=1.5)
            self.line((cx - hw * 0.92, cy + hh * 0.75), (cx + hw * 0.92, cy - hh * 0.75), red, width_px=2.0)
        elif sym_key == "cool_ac":
            self.rect(cx - hw * 0.92, cy - hh * 0.75, cx + hw * 0.92, cy + hh * 0.75, fill_rgb=(238, 246, 255), stroke_rgb=blue, width_px=2.3, radius_px=1.5)
            self.line((cx - hw * 0.92, cy + hh * 0.75), (cx + hw * 0.92, cy - hh * 0.75), blue, width_px=2.0)
        elif sym_key == "supply_150":
            for dy_s in (-4.2, 4.2):
                p0, p1 = (cx - hw * 0.85, cy + dy_s), (cx + hw * 0.85, cy + dy_s)
                self.line(p0, p1, blue, width_px=2.2)
                self.polyline([(p1[0] - 5.0, p1[1] - 2.6), p1, (p1[0] - 5.0, p1[1] + 2.6)], blue, width_px=1.9)
        elif sym_key == "pipe_fan":
            r_f = min(hw, hh) * 0.78
            self.circle(cx - 4.0, cy + 1.0, r_f, fill_rgb=(246, 255, 249), stroke_rgb=green, width_px=2.2)
            self.line((cx - 4.0 - r_f * 0.65, cy + 1.0 - r_f * 0.65), (cx - 4.0 + r_f * 0.65, cy + 1.0 + r_f * 0.65), green, width_px=1.6)
            self.line((cx - 4.0 - r_f * 0.65, cy + 1.0 + r_f * 0.65), (cx - 4.0 + r_f * 0.65, cy + 1.0 - r_f * 0.65), green, width_px=1.6)
            ax = cx + r_f + 4.5
            self.line((ax, cy + hh * 0.75), (ax, cy - hh * 0.80), green, width_px=2.1)
            self.polyline([(ax - 3.5, cy - hh * 0.80 + 4.5), (ax, cy - hh * 0.80), (ax + 3.5, cy - hh * 0.80 + 4.5)], green, width_px=1.9)
        elif sym_key == "uf_duct":
            self.line((cx - hw * 0.90, cy - 3.2), (cx + hw * 0.90, cy - 3.2), teal, width_px=2.3)
            self.line((cx - hw * 0.90, cy + 3.2), (cx + hw * 0.90, cy + 3.2), teal, width_px=2.3)
        elif sym_key == "fp_board":
            pts = [(cx - hw * 0.92, cy - hh * 0.62), (cx + hw * 0.92, cy - hh * 0.62), (cx + hw * 0.92, cy + hh * 0.62), (cx - hw * 0.92, cy + hh * 0.62)]
            self.polygon(pts, fill_rgb=(224, 244, 254), stroke_rgb=teal, width_px=2.1, hatch_rgb=teal, hatch_step_px=7.0, hatch_width_px=1.5)
        elif sym_key == "jintsuko":
            self.rect(cx - hw * 0.92, cy - hh * 0.58, cx + hw * 0.92, cy + hh * 0.58, fill_rgb=(255, 242, 242), stroke_rgb=red, width_px=2.3)
            self.line((cx - hw * 0.92, cy - hh * 0.58), (cx + hw * 0.92, cy + hh * 0.58), red, width_px=1.9)
            self.line((cx - hw * 0.92, cy + hh * 0.58), (cx + hw * 0.92, cy - hh * 0.58), red, width_px=1.9)

    def capsule_room_badge(
        self,
        cx: float,
        cy: float,
        no: int,
        floor: str,
        room_name: str,
        temp_str: str,
        *,
        size_px: float = 17.5,
        border_rgb: tuple[int, int, int] | None = None,
        text_rgb: tuple[int, int, int] | None = None,
        status_dot_rgb: tuple[int, int, int] | None = None,
    ) -> tuple[float, float, float, float]:
        m = re.search(r"[-+]?\d+(?:\.\d+)?", str(temp_str))
        val = float(m.group(0)) if m else 20.0
        return self.room_thermal_card(cx, cy, no, floor, room_name, val, None)

    @staticmethod
    def measure_capsule(room_name: str, temp_str: str, size_px: float = 17.5, has_dot: bool = False) -> tuple[float, float]:
        return _VectorPage.measure_room_thermal_card(10, room_name, 20.0, None)


def _try_import_fitz_for_embed():
    try:
        import fitz  # type: ignore

        return fitz
    except Exception:
        pass
    import sys

    py_tag = f"python{sys.version_info.major}.{sys.version_info.minor}"
    here = Path(__file__).resolve()
    roots = [
        Path(os.environ["BAQOOL_PDF_TOOLS_DIR"]) if os.environ.get("BAQOOL_PDF_TOOLS_DIR") else None,
        Path.cwd(),
        here.parents[2],
        here.parents[3] / "simul full auto",
    ]
    for r in roots:
        if not r or not r.exists():
            continue
        cands = [
            r / "tools" / "pdf-evidence",
            r / ".venv" / "lib" / py_tag / "site-packages",
            r / ".venv" / "Lib" / "site-packages",
        ]
        for d in cands:
            if d.is_dir() and ((d / "fitz").exists() or (d / "pymupdf").exists()):
                ds = str(d)
                added = ds not in sys.path
                if added:
                    sys.path.insert(0, ds)
                try:
                    import fitz  # type: ignore

                    return fitz
                except Exception:
                    if added and ds in sys.path:
                        sys.path.remove(ds)
                    continue
    return None


_FITZ_PYTHON_CACHE: list[str | None] = []

_SUBPROCESS_EMBED_SCRIPT = r"""
import json, sys, fitz
with open(sys.argv[1], "r", encoding="utf-8") as fh:
    cfg = json.load(fh)
doc = fitz.open(cfg["in_pdf"])
reg_fp = cfg["reg_fp"]
bold_fp = cfg["bold_fp"]
for pidx, recs in enumerate(cfg["pages"]):
    f_page = doc[pidx]
    for rec in recs:
        fp_use = bold_fp if rec["bold"] else reg_fp
        fn_use = "baqool_jp_b" if rec["bold"] else "baqool_jp_r"
        r_c, g_c, b_c = rec["rgb"]
        kw_ins = {
            "fontsize": rec["size_pt"],
            "fontname": fn_use,
            "fontfile": fp_use,
            "color": (r_c / 255.0, g_c / 255.0, b_c / 255.0),
        }
        if rec["alpha"] < 0.99:
            kw_ins["fill_opacity"] = rec["alpha"]
        f_page.insert_text(fitz.Point(rec["x_pt"], rec["y_pt"]), rec["text"], **kw_ins)
doc.subset_fonts()
pdf_bytes = doc.tobytes(garbage=4, deflate=True)
doc.close()
if pdf_bytes.startswith(b"%PDF-1."):
    pdf_bytes = b"%PDF-1.5" + pdf_bytes[8:]
with open(cfg["out_pdf"], "wb") as out_fh:
    out_fh.write(pdf_bytes)
"""


def _find_fitz_python() -> str | None:
    if _FITZ_PYTHON_CACHE:
        return _FITZ_PYTHON_CACHE[0]
    here = Path(__file__).resolve()
    cands: list[Path] = []
    env_py = os.environ.get("BAQOOL_FITZ_PYTHON")
    if env_py:
        cands.append(Path(env_py))
    for root in (Path.cwd(), here.parents[2], here.parents[3] / "simul full auto"):
        cands.append(root / ".venv" / "bin" / "python")
        cands.append(root / ".venv" / "Scripts" / "python.exe")
    seen: set[str] = set()
    for cand in cands:
        cs = str(cand)
        if cs in seen or not cand.is_file() or not os.access(cs, os.X_OK):
            continue
        seen.add(cs)
        try:
            proc = subprocess.run([cs, "-W", "ignore", "-c", "import fitz"], capture_output=True, timeout=5)
            if proc.returncode == 0:
                _FITZ_PYTHON_CACHE.append(cs)
                return cs
        except Exception:
            continue
    _FITZ_PYTHON_CACHE.append(None)
    return None


def _build_pdf_bytes(pages: list[_VectorPage], *, strip_bt: bool) -> bytes:
    objs: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    f1_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    f2_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")

    fd3_id = add_obj(
        b"<< /Type /FontDescriptor /FontName /HiraKakuProN-W3 /Flags 4 "
        b"/FontBBox [-100 -250 1100 900] /ItalicAngle 0 /Ascent 880 /Descent -120 /CapHeight 750 /StemV 60 >>"
    )
    cid3_id = add_obj(
        f"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /HiraKakuProN-W3 "
        f"/CIDSystemInfo << /Registry (Adobe) /Ordering (Japan1) /Supplement 6 >> "
        f"/FontDescriptor {fd3_id} 0 R /DW 1000 >>".encode("ascii")
    )
    f3_id = add_obj(
        f"<< /Type /Font /Subtype /Type0 /BaseFont /HiraKakuProN-W3 "
        f"/Encoding /UniJIS-UTF16-H /DescendantFonts [{cid3_id} 0 R] >>".encode("ascii")
    )

    fd4_id = add_obj(
        b"<< /Type /FontDescriptor /FontName /HiraKakuProN-W6 /Flags 4 "
        b"/FontBBox [-100 -250 1100 900] /ItalicAngle 0 /Ascent 880 /Descent -120 /CapHeight 750 /StemV 96 >>"
    )
    cid4_id = add_obj(
        f"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /HiraKakuProN-W6 "
        f"/CIDSystemInfo << /Registry (Adobe) /Ordering (Japan1) /Supplement 6 >> "
        f"/FontDescriptor {fd4_id} 0 R /DW 1000 >>".encode("ascii")
    )
    f4_id = add_obj(
        f"<< /Type /Font /Subtype /Type0 /BaseFont /HiraKakuProN-W6 "
        f"/Encoding /UniJIS-UTF16-H /DescendantFonts [{cid4_id} 0 R] >>".encode("ascii")
    )

    gs_entries = " ".join(
        f"/{name} << /Type /ExtGState /ca {alpha:.2f} /CA {(0.96 if name == 'GS96' else 1.0):.2f} >>"
        for alpha, name in _VectorPage._ALPHA_STATES.items()
    )
    res_id = add_obj(
        f"<< /Font << /F1 {f1_id} 0 R /F2 {f2_id} 0 R /F3 {f3_id} 0 R /F4 {f4_id} 0 R >> "
        f"/ExtGState << {gs_entries} >> >>".encode("ascii")
    )

    pages_tree_id = add_obj(b"")
    page_ids: list[int] = []
    for pg in pages:
        ops_use = [op for op in pg.ops if not op.startswith("BT ")] if strip_bt else pg.ops
        raw_stream = ("\n".join(ops_use)).encode("latin1")
        comp = zlib.compress(raw_stream, level=6)
        c_id = add_obj(
            f"<< /Length {len(comp)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + comp
            + b"\nendstream"
        )
        p_id = add_obj(
            f"<< /Type /Page /Parent {pages_tree_id} 0 R "
            f"/MediaBox [0 0 {PDF_W_PT:.2f} {PDF_H_PT:.2f}] "
            f"/Resources {res_id} 0 R /Contents {c_id} 0 R >>".encode("ascii")
        )
        page_ids.append(p_id)

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[pages_tree_id - 1] = f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_ids)} >>".encode("ascii")
    cat_id = add_obj(f"<< /Type /Catalog /Pages {pages_tree_id} 0 R >>".encode("ascii"))

    buf = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for idx, body in enumerate(objs, start=1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root {cat_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(buf)


def _write_vector_pdf(out_path: Path, pages: list[_VectorPage]) -> None:
    fitz_mod = _try_import_fitz_for_embed()
    fitz_py = None if fitz_mod is not None else _find_fitz_python()
    reg_fp = _discover_font_path(False)
    bold_fp = _discover_font_path(True) or reg_fp
    use_embedded_fonts = bool(reg_fp and (fitz_mod is not None or fitz_py is not None))

    pdf_raw = _build_pdf_bytes(pages, strip_bt=use_embedded_fonts)

    if fitz_mod is not None and reg_fp:
        try:
            doc = fitz_mod.open("pdf", pdf_raw)
            for pidx, pg in enumerate(pages):
                f_page = doc[pidx]
                for rec in pg.text_records:
                    fp_use = bold_fp if rec["bold"] else reg_fp
                    fn_use = "baqool_jp_b" if rec["bold"] else "baqool_jp_r"
                    r_c, g_c, b_c = rec["rgb"]
                    kw_ins: dict[str, Any] = {
                        "fontsize": rec["size_pt"],
                        "fontname": fn_use,
                        "fontfile": fp_use,
                        "color": (r_c / 255.0, g_c / 255.0, b_c / 255.0),
                    }
                    if rec["alpha"] < 0.99:
                        kw_ins["fill_opacity"] = rec["alpha"]
                    f_page.insert_text(fitz_mod.Point(rec["x_pt"], rec["y_pt"]), rec["text"], **kw_ins)
            doc.subset_fonts()
            pdf_bytes = doc.tobytes(garbage=4, deflate=True)
            doc.close()
            if pdf_bytes.startswith(b"%PDF-1."):
                pdf_bytes = b"%PDF-1.5" + pdf_bytes[8:]
            out_path.write_bytes(pdf_bytes)
            return
        except Exception:
            pdf_raw = _build_pdf_bytes(pages, strip_bt=False)
    elif fitz_py is not None and reg_fp:
        try:
            with tempfile.TemporaryDirectory() as td:
                in_pdf_p = Path(td) / "base.pdf"
                cfg_p = Path(td) / "embed.json"
                in_pdf_p.write_bytes(pdf_raw)
                payload = {
                    "in_pdf": str(in_pdf_p),
                    "out_pdf": str(out_path),
                    "reg_fp": reg_fp,
                    "bold_fp": bold_fp,
                    "pages": [pg.text_records for pg in pages],
                }
                cfg_p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                subprocess.run(
                    [fitz_py, "-W", "ignore", "-c", _SUBPROCESS_EMBED_SCRIPT, str(cfg_p)],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
            return
        except Exception:
            pdf_raw = _build_pdf_bytes(pages, strip_bt=False)

    out_path.write_bytes(pdf_raw)


# =============================================================================
# Architectural De-Cluttering, Boundary-Orthogonal Arrows & Monoline Chrome
# =============================================================================

_DROP_ROLES = {"dimension", "aux", "hatch", "insulation", "added-insulation", "frame", "site", "fill"}
_GRID_ROLES = {"grid", "aux-grid", "grid-and-insulation"}
_STRUCT_ROLES = {"wall", "wall-face", "wall-core", "exterior-layers", "column", "structure", "foundation"}
_OPENING_ROLES = {"window", "door", "openings", "stair"}
_FIXTURE_ROLES = {"furniture", "equipment", "symbols"}


def _clip_segment_to_box(
    p0: tuple[float, float],
    p1: tuple[float, float],
    box: tuple[float, float, float, float],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    xmin, ymin, xmax, ymax = box
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - xmin), (dx, xmax - x0), (-dy, y0 - ymin), (dy, ymax - y0)):
        if abs(p) < 1e-12:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    if t0 > t1:
        return None
    return ((x0 + t0 * dx, y0 + t0 * dy), (x0 + t1 * dx, y0 + t1 * dy))


def _draw_vector_cad_backdrop(
    pg: _VectorPage,
    backdrop: dict[str, Any],
    story_meta: dict[str, Any],
    map_pt,
    house_bb_mm: tuple[float, float, float, float],
    occ: _OccupancyTracker | None = None,
    *,
    mode: str = "detail_floor",
) -> None:
    reg = (story_meta.get("registration") or {}).get("offset") or [0.0, 0.0]
    dx_b, dy_b = float(reg[0]), float(reg[1])
    sc = float(story_meta.get("scale") or backdrop.get("scale") or 100.0)
    hx0, hy0, hx1, hy1 = house_bb_mm
    solid_box = (hx0 - 550.0, hy0 - 550.0, hx1 + 550.0, hy1 + 550.0)
    grid_box = (hx0 - 160.0, hy0 - 160.0, hx1 + 160.0, hy1 + 160.0)

    def to_bld(px_mm: float, py_mm: float) -> tuple[float, float]:
        return (px_mm * sc + dx_b, py_mm * sc + dy_b)

    for seg in backdrop.get("lines") or []:
        if len(seg) < 5:
            continue
        role = str(seg[6]) if len(seg) > 6 else "unknown"
        if role in _DROP_ROLES:
            continue
        sty = int(seg[5]) if len(seg) > 5 else 1
        is_grid = (role in _GRID_ROLES) or (sty >= 2)
        if is_grid and mode in ("detail_crawl", "client_clean"):
            continue
        if mode == "detail_crawl" and role in (_FIXTURE_ROLES | {"door", "window", "openings", "roof", "other"}):
            continue

        b0 = to_bld(float(seg[0]), float(seg[1]))
        b1 = to_bld(float(seg[2]), float(seg[3]))
        clipped = _clip_segment_to_box(b0, b1, grid_box if is_grid else solid_box)
        if clipped is None:
            continue
        c0, c1 = clipped
        if math.hypot(c1[0] - c0[0], c1[1] - c0[1]) < 35.0:
            continue
        p0, p1 = map_pt(c0), map_pt(c1)

        if is_grid:
            pg.line(p0, p1, (222, 228, 236), width_px=0.60, dash_px=(6.0, 6.0))
        elif role in _STRUCT_ROLES or (role == "unknown" and int(seg[4]) in (2, 6, 8, 101)):
            if mode == "client_clean":
                pg.line(p0, p1, (48, 58, 72), width_px=1.80)
            elif mode == "detail_crawl":
                pg.line(p0, p1, (140, 150, 164), width_px=1.20)
            else:
                pg.line(p0, p1, (88, 98, 114), width_px=1.55)
        elif role in _OPENING_ROLES:
            pg.line(p0, p1, (120, 130, 146), width_px=1.00)
        elif role in _FIXTURE_ROLES:
            pg.line(p0, p1, (182, 190, 202), width_px=0.78)
        else:
            if mode != "detail_crawl":
                pg.line(p0, p1, (166, 174, 186), width_px=0.80)

    if mode != "detail_crawl":
        for arc in backdrop.get("arcs") or []:
            if len(arc) < 6:
                continue
            role = str(arc[6]) if len(arc) > 6 else "unknown"
            if role in (_DROP_ROLES | _GRID_ROLES):
                continue
            r_b = float(arc[2]) * sc
            sweep = float(arc[4])
            if r_b > 1150.0 and abs(sweep) < 5.8:
                continue
            if mode == "client_clean" and role in ("equipment", "other") and r_b > 500.0:
                continue
            bc = to_bld(float(arc[0]), float(arc[1]))
            if not (hx0 - 300.0 <= bc[0] <= hx1 + 300.0 and hy0 - 300.0 <= bc[1] <= hy1 + 300.0):
                continue
            start = float(arc[3])
            steps = max(8, min(28, int(abs(sweep) / (math.pi / 14)) + 1))
            pts = [
                map_pt((bc[0] + r_b * math.cos(start + sweep * k / steps), bc[1] + r_b * math.sin(start + sweep * k / steps)))
                for k in range(steps + 1)
            ]
            pg.polyline(pts, (164, 172, 184) if mode == "detail_floor" else (182, 190, 202), width_px=0.80)

    if mode == "detail_floor":
        for t in backdrop.get("texts") or []:
            if len(t) < 6:
                continue
            role = str(t[6]) if len(t) > 6 else "unknown"
            if role in (_DROP_ROLES | _GRID_ROLES):
                continue
            raw_txt = unicodedata.normalize("NFKC", str(t[5])).strip()
            if not raw_txt or len(raw_txt) > 14 or _NOISY_CAD_TEXT_RE.search(raw_txt):
                continue
            bt = to_bld(float(t[0]), float(t[1]))
            if not (hx0 + 40.0 <= bt[0] <= hx1 - 40.0 and hy0 + 40.0 <= bt[1] <= hy1 - 40.0):
                continue
            px, py = map_pt(bt)
            tw, th = pg.text(px, py - 6.0, raw_txt, 10.0, (148, 156, 168), bold=False, align="left")
            if occ is not None:
                occ.cad_rects.append((px, py - 6.0, px + tw, py - 6.0 + th))


def _poly_edges_mm(polys: list[list[list[float]]]) -> list[tuple[float, float, float, float]]:
    edges: list[tuple[float, float, float, float]] = []
    for poly in polys:
        n = len(poly)
        if n < 3:
            continue
        for i in range(n):
            p0, p1 = poly[i], poly[(i + 1) % n]
            edges.append((float(p0[0]), float(p0[1]), float(p1[0]), float(p1[1])))
    return edges


def _compute_boundary_arrow_px(
    polys_a: list[list[list[float]]],
    cen_a_mm: tuple[float, float],
    polys_b: list[list[list[float]]],
    cen_b_mm: tuple[float, float],
    map_pt,
    *,
    slot_idx: int = 0,
    arrow_len_px: float = 40.0,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    edges_a = _poly_edges_mm(polys_a)
    edges_b = _poly_edges_mm(polys_b)
    best_shared: tuple[float, str, float, float, float, float] | None = None

    for ax0, ay0, ax1, ay1 in edges_a:
        is_av = abs(ax0 - ax1) <= 25.0 and abs(ay1 - ay0) >= 240.0
        is_ah = abs(ay0 - ay1) <= 25.0 and abs(ax1 - ax0) >= 240.0
        if not (is_av or is_ah):
            continue
        for bx0, by0, bx1, by1 in edges_b:
            if is_av and abs(bx0 - bx1) <= 25.0 and abs(by1 - by0) >= 240.0:
                xa, xb = 0.5 * (ax0 + ax1), 0.5 * (bx0 + bx1)
                if abs(xa - xb) <= 380.0:
                    lo = max(min(ay0, ay1), min(by0, by1))
                    hi = min(max(ay0, ay1), max(by0, by1))
                    ov = hi - lo
                    if ov >= 260.0 and (best_shared is None or ov > best_shared[0]):
                        best_shared = (ov, "V", xa, xb, lo, hi)
            elif is_ah and abs(by0 - by1) <= 25.0 and abs(bx1 - bx0) >= 240.0:
                ya, yb = 0.5 * (ay0 + ay1), 0.5 * (by0 + by1)
                if abs(ya - yb) <= 380.0:
                    lo = max(min(ax0, ax1), min(bx0, bx1))
                    hi = min(max(ax0, ax1), max(bx0, bx1))
                    ov = hi - lo
                    if ov >= 260.0 and (best_shared is None or ov > best_shared[0]):
                        best_shared = (ov, "H", ya, yb, lo, hi)

    half_l = arrow_len_px * 0.5
    if best_shared is not None:
        ov, orient, pa_c, pb_c, lo, hi = best_shared
        shift_frac = 0.0 if slot_idx == 0 else (0.22 if slot_idx % 2 == 1 else -0.22)
        t_pos = 0.5 + shift_frac
        mid_span = lo + max(0.18, min(0.82, t_pos)) * ov
        mid_line = 0.5 * (pa_c + pb_c)
        if orient == "V":
            mp_px = map_pt((mid_line, mid_span))
            sgn_x = 1.0 if map_pt(cen_b_mm)[0] >= map_pt(cen_a_mm)[0] else -1.0
            return ((mp_px[0] - sgn_x * half_l, mp_px[1]), (mp_px[0] + sgn_x * half_l, mp_px[1]))
        mp_px = map_pt((mid_span, mid_line))
        sgn_y = 1.0 if map_pt(cen_b_mm)[1] >= map_pt(cen_a_mm)[1] else -1.0
        return ((mp_px[0], mp_px[1] - sgn_y * half_l), (mp_px[0], mp_px[1] + sgn_y * half_l))

    pa_px, pb_px = map_pt(cen_a_mm), map_pt(cen_b_mm)
    dx, dy = pb_px[0] - pa_px[0], pb_px[1] - pa_px[1]
    L = math.hypot(dx, dy)
    if L < 22.0:
        return None
    mx, my = 0.5 * (pa_px[0] + pb_px[0]), 0.5 * (pa_px[1] + pb_px[1])
    ux, uy = dx / L, dy / L
    use_h = min(half_l, L * 0.34)
    return ((mx - ux * use_h, my - uy * use_h), (mx + ux * use_h, my + uy * use_h))


def _draw_vec_sheet_frame(
    pg: _VectorPage,
    title: str,
    right_note: str,
    *,
    subtitle_tag: tuple[str, tuple[int, int, int]] | None = None,
) -> None:
    """Monoline-Bold architectural top bar (`80px` height, `2.6px` solid `#18202C` bottom divider)."""
    pg.rect(0.0, 0.0, float(PAGE_W), 80.0, fill_rgb=INK_TOKENS["surface"])
    pg.line((0.0, 80.0), (float(PAGE_W), 80.0), INK_TOKENS["mono_ink"], width_px=2.6)
    tw_t, _ = pg.text(44.0, 22.0, title, 30.0, INK_TOKENS["text_primary"], bold=True)
    left_used_x = 44.0 + tw_t
    if subtitle_tag:
        p_txt, p_col = subtitle_tag
        is_alert = p_col == INK_TOKENS["warning"] or p_col == INK_TOKENS["bq_red"]
        pg.text_tag(
            44.0 + tw_t + 18.0, 40.0, p_txt, 13.5,
            (255, 255, 255) if is_alert else INK_TOKENS["text_primary"],
            bold=True, align="left",
            fill_rgb=INK_TOKENS["bq_red"] if is_alert else INK_TOKENS["raised"],
            border_rgb=INK_TOKENS["mono_ink"],
            border_w=2.0,
            pad_x=10.0, pad_y=4.0, radius_px=4.0, fill_alpha=1.0,
        )
        left_used_x = 44.0 + tw_t + _measure_vec_text(p_txt, 13.5, bold=True)[0] + 44.0
    if right_note:
        right_x = PAGE_W - 58.0
        avail_w = max(120.0, right_x - (left_used_x + 28.0))
        r_sz = 11.0
        for cand_sz in (14.5, 13.2, 12.0, 11.0):
            if _measure_vec_text(right_note, cand_sz, bold=True)[0] * 1.08 <= avail_w:
                r_sz = cand_sz
                break
        pg.text(right_x, 30.0 + (14.5 - r_sz) * 0.45, right_note, r_sz, INK_TOKENS["text_primary"], bold=True, align="right")


def _auto_build_notes_lines(
    uvalue_res: dict[str, Any],
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    recs: dict[str, Any],
    review_gate: dict[str, Any],
) -> list[str]:
    lines: list[str] = []
    adv = (winter_res or {}).get("placementAdvisor") or (summer_res or {}).get("placementAdvisor") or {}
    tls = adv.get("roomTrafficLights") or []
    dz = adv.get("deadZones") or {}
    excl_2f = dz.get("excluded2FRooms") or []
    ovh_2f = dz.get("overhangFloorRooms") or []
    uf_rec = (adv.get("underfloorAcPlacement") or {}).get("recommended")
    uf_cands = (adv.get("underfloorAcPlacement") or {}).get("candidates") or []
    cool_adv = adv.get("coolingAcPlacement") or {}
    cool_rec = cool_adv.get("recommendedMain")
    aux_v = cool_adv.get("aux1FCoolingVerdict") or {}

    if excl_2f:
        ex_names = "・".join(f"2F {e['roomName']}" for e in excl_2f[:3])
        lines.append(f"1. 経路確認: {ex_names} は直下1F制約によりふかし壁設置の再確認要")
    elif tls:
        ok_cnt = sum(1 for r in tls if r.get("trafficLight") == "green")
        warn_cnt = len(tls) - ok_cnt
        lines.append(f"1. 循環診断: 適正 {ok_cnt}室 / 確認推奨 {warn_cnt}室（全2F居室のふかし壁確保）")
    else:
        t_hab = float((review_gate.get("targets") or {}).get("habitableMinC", 20.0))
        lines.append(f"1. 室温基準: 冬季居室 {t_hab:.1f}°C以上・温度差 3.5°C以内の検証結果")

    if uf_rec:
        cmp_note = f"（次点比 {uf_rec['minHabitableC'] - uf_cands[1]['minHabitableC']:+.1f}°C）" if len(uf_cands) >= 2 else ""
        is_rad_note = (
            str(((winter_res or {}).get("heatingCapacityAudit") or {}).get("heatSourceKind") or "") == "floor_radiator"
            or str(((uvalue_res.get("detectedSpecs") or {}).get("heating_source")) or "") in ("floor_radiator", "radiator", "ufn")
        )
        uf_pfx = "床下放熱器推奨" if is_rad_note else "床下暖房AC推奨"
        lines.append(f"2. {uf_pfx}: {uf_rec['label']}[区画{uf_rec['crawlBlockNo']}] 居室 {uf_rec['minHabitableC']:.1f}〜{uf_rec['maxHabitableC']:.1f}°C{cmp_note}")
    if cool_rec:
        aux_msg = (
            f"＋1F補助AC({aux_v.get('recommendedKw', 2.0):.1f}kW)併用推奨({aux_v.get('ldkTempWithoutAuxC')}→{aux_v.get('ldkTempWithAuxC')}°C)"
            if aux_v.get("needed")
            else f"（2F単独で1F LDK {aux_v.get('ldkTempWithoutAuxC', cool_rec['singleAc1FLdkC']):.1f}°C）"
        )
        lines.append(f"3. 冷房AC推奨: {cool_rec['label']}(2.8kW) {aux_msg}")
    if ovh_2f:
        ov_txt = "・".join(f"{o['roomName']}({o['overhangAreaM2']:.1f}m²)" for o in ovh_2f[:2])
        lines.append(f"4. 外気床注意: 2F {ov_txt} は外気接床範囲を除き床ガラリ配置")
    return lines[:4]


# =============================================================================
# 3-Page Monoline-Bold BAQOOL Vector `SIM結果.pdf` Generator
# =============================================================================

def _generate_twotrack_vector_pdf(
    out_path: Path,
    building_ir: dict[str, Any],
    uvalue_res: dict[str, Any],
    model: BuildingModel,
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    recs: dict[str, Any],
    stage: str,
    review_gate: dict[str, Any],
    input_gate: dict[str, Any] | None = None,
    plot_plan: dict[str, Any] | None = None,
) -> None:
    W, H = PAGE_W, PAGE_H
    fname = building_ir.get("fileName") or "drawing.jww"
    ua = uvalue_res.get("uaValueWM2K", 0.0)
    eta = uvalue_res.get("etaAC", 0.0)
    grade = uvalue_res.get("insulationGrade", "-")
    city = uvalue_res.get("city", "東京")
    region_no = uvalue_res.get("region", 6)
    is_radiator_pdf = (
        str(((winter_res or {}).get("heatingCapacityAudit") or {}).get("heatSourceKind") or "") == "floor_radiator"
        or str(((uvalue_res.get("detectedSpecs") or {}).get("heating_source")) or "") in ("floor_radiator", "radiator", "ufn")
    )
    gate_tag = "基準適合" if review_gate.get("passed") else "設計確認推奨"
    right_hdr = f"{fname}  |  {city}(地域{region_no}) UA {ua}({grade}) ηAC {eta}%  |  {gate_tag}  |  風量: m³/h"

    wm_tag: tuple[str, tuple[int, int, int]]
    if input_gate and input_gate.get("mode") == "preview" and input_gate.get("watermark"):
        wm_lbl = "仮提案検証 (基礎・仕様確定前)" if "仮提案" in str(input_gate.get("watermark")) else "事前検証プレビュー"
        wm_tag = (wm_lbl, INK_TOKENS["bq_red"])
    else:
        wm_tag = ("暖房・冷房 併記SIMシート", INK_TOKENS["mono_ink"])

    stories_order: list[str] = []
    for r in model.rooms:
        if r.story not in stories_order:
            stories_order.append(r.story)
    if not stories_order:
        stories_order = ["1F"]

    asm = building_ir.get("assembly") or {}
    asm_stories = {str(s.get("id", "")): s for s in (asm.get("stories") or []) if isinstance(asm, dict)}
    backdrops_by_file: dict[str, dict[str, Any]] = {}
    for bd in building_ir.get("cadBackdrops") or []:
        bf = os.path.basename(str(bd.get("fileName") or ""))
        if bf:
            backdrops_by_file[bf] = bd

    winter_by_ref = {r["ref"]: r for r in ((winter_res or {}).get("rooms") or [])}
    summer_by_ref = {r["ref"]: r for r in ((summer_res or {}).get("rooms") or [])}
    primary_sim = winter_res or summer_res or {"mode": "heating", "rooms": [], "flows": []}
    recs_by_ref = {r["roomRef"]: r for r in recs.get("rooms", [])}

    proposal = (
        (winter_res or {}).get("extractionProposal")
        or (summer_res or {}).get("extractionProposal")
        or extract_equipment_and_proposal(
            building_ir, model, uvalue_res,
            winter_res=winter_res, summer_res=summer_res,
            upper_ac_audit=(winter_res or {}).get("upperCoolingAcAudit") or (summer_res or {}).get("upperCoolingAcAudit"),
            recs=recs,
        )
    )
    eq_legend = proposal.get("equipmentLegend") or {}
    installed_syms = list(eq_legend.get("installedSymbols") or [])

    # Auto-synthesize `plot_plan` if caller didn't pass it so all 15 BAQOOL legend items & symbols always appear!
    if plot_plan is None:
        try:
            from .plot_planner import plan_baqool_plot

            plot_plan = plan_baqool_plot(building_ir, uvalue_res, model, winter_res, summer_res, recs, {})
        except Exception:
            plot_plan = {}
    pp = plot_plan or {}

    crawl_blocks = list((winter_res or {}).get("crawlspaceBlocks") or [])
    hashira_room_geom = dict((winter_res or {}).get("hashiraRoomGeom") or {})
    excluded_genkan_polys = list((winter_res or {}).get("excludedGenkanPolys") or [])
    global_no = {str(k): int(v) for k, v in ((winter_res or {}).get("globalNoByRef") or {}).items()}
    raw_res = (winter_res or {}).get("baqoolRawResult") or {}
    raw_temp_by_no = {int(r["no"]): float(r["temp"]) for r in (raw_res.get("rooms") or [])}
    raw_openings = list(raw_res.get("openings") or [])
    placement_adv = (winter_res or {}).get("placementAdvisor") or (summer_res or {}).get("placementAdvisor") or {}
    tl_by_ref = {str(it["roomRef"]): it for it in (placement_adv.get("roomTrafficLights") or [])}
    has_crawl_panel = bool(crawl_blocks)
    is_two_story_pdf = len(stories_order) >= 2
    r_idx_map = {r.ref: global_no.get(r.ref, i + 1 + len(crawl_blocks)) for i, r in enumerate(model.rooms)}

    # Live symbol quantity counts across all 15 Official BAQOOL Legend items
    pp_grilles = list(pp.get("floorGrilles") or [])
    n_yv15079 = sum(1 for g in pp_grilles if "15079" in str(g.get("model") or "YV-15079")) or sum(1 for r in recs.get("rooms", []) if "15079" in str(r.get("grilleSpec", "YV-15079")))
    n_yv7560 = sum(1 for g in pp_grilles if "7560" in str(g.get("model") or ""))
    n_return = 1 if (pp.get("returnGrille") or any(s["category"] == "return_grille" for s in installed_syms)) else 0
    n_hatch = max(
        1 if (pp.get("underfloorAc") or {}).get("hatch") else 0,
        sum(1 for s in installed_syms if "点検口" in str(s.get("rawText") or "")),
    )
    n_inter = max(
        sum(1 for op in raw_openings if "室間開口" in str(op.get("name") or "")),
        sum(1 for s in installed_syms if s["category"] == "inter_room_opening"),
    )
    n_fukashi = max(len(pp.get("chases") or []), sum(1 for s in installed_syms if s["category"] == "fukashi_chase"))
    n_exhaust = max(len(pp.get("exhaustGrilles") or []), sum(1 for s in installed_syms if s["category"] == "exhaust_grille"), (1 if is_two_story_pdf else 0))
    n_ceil_g = sum(1 for s in installed_syms if s["category"] == "ceiling_grille")
    n_uf_ac = 1 if (pp.get("underfloorAc") or has_crawl_panel) else 0
    n_cool_ac = (1 if (pp.get("coolingAc") or summer_res) else 0) + (1 if pp.get("auxCoolingAc1F") else 0)
    n_supply = max(len(pp.get("supplyDucts") or []), sum(1 for s in installed_syms if s["category"] == "supply_port"), (1 if has_crawl_panel else 0))
    n_pf = max(len(pp.get("pipeFans") or []), sum(1 for s in installed_syms if s["category"] == "local_exhaust_fan"))
    pp_fnd = pp.get("foundation") or {}
    n_duct = 1 if (pp_fnd.get("ductPath") or has_crawl_panel) else 0
    n_fp = max(len(pp_fnd.get("fpBoardBboxes") or []), (1 if pp_fnd.get("fpBoardBbox") or has_crawl_panel else 0))
    spec_fnd_ops = ((((winter_res or {}).get("baqoolSpec") or {}).get("openings") or {}).get("foundation") or [])
    n_spec_jintsuko = sum(len(fo.get("jintsukoBoxesMm") or [1]) for fo in spec_fnd_ops)
    n_jintsuko = max(
        len(pp_fnd.get("footingOpenings") or []),
        n_spec_jintsuko,
        len(placement_adv.get("recommendedJintsuko") or []),
        sum(1 for s in installed_syms if "人通口" in str(s.get("rawText") or "")),
    )
    legend_counts: dict[str, int] = {
        "yv15079": n_yv15079,
        "yv7560": n_yv7560,
        "return600": n_return,
        "hatch600": n_hatch,
        "inter_open": n_inter,
        "fukashi": n_fukashi,
        "exhaust_vb": n_exhaust,
        "ceil_grille": n_ceil_g,
        "uf_ac": n_uf_ac,
        "cool_ac": n_cool_ac,
        "supply_150": n_supply,
        "pipe_fan": n_pf,
        "uf_duct": n_duct,
        "fp_board": n_fp,
        "jintsuko": n_jintsuko,
    }

    def _room_render_polys(rm: Any) -> list[list[list[float]]]:
        hg_rm = hashira_room_geom.get(rm.ref)
        if hg_rm and hg_rm.get("sub_polygons"):
            return hg_rm["sub_polygons"]
        if len(rm.polygon_mm) >= 3:
            return [rm.polygon_mm]
        if getattr(rm, "sub_polygons_mm", None):
            sps = [p for p in rm.sub_polygons_mm if len(p) >= 3]
            if sps:
                return sps
        sbs = getattr(rm, "sub_bboxes_mm", None) or [rm.bbox_mm]
        return [[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]] for b in sbs]

    def _room_label_cen(rm: Any) -> tuple[float, float]:
        hg_rm = hashira_room_geom.get(rm.ref)
        if hg_rm and hg_rm.get("centroid"):
            return (float(hg_rm["centroid"][0]), float(hg_rm["centroid"][1]))
        return rm.centroid_mm

    def _story_tight_bbox(s_rooms: list[Any]) -> tuple[float, float, float, float]:
        xs_all: list[float] = []
        ys_all: list[float] = []
        for rm in s_rooms:
            for pl in _room_render_polys(rm):
                for pt in pl:
                    xs_all.append(float(pt[0]))
                    ys_all.append(float(pt[1]))
        if xs_all and ys_all:
            return (min(xs_all), min(ys_all), max(xs_all), max(ys_all))
        return (
            min(r.bbox_mm[0] for r in s_rooms),
            min(r.bbox_mm[1] for r in s_rooms),
            max(r.bbox_mm[2] for r in s_rooms),
            max(r.bbox_mm[3] for r in s_rooms),
        )

    def _room_winter_c(r: Any) -> float | None:
        wr = winter_by_ref.get(r.ref)
        return float(wr.get("macroTempC", wr.get("coreLowerTempC", 20.0))) if wr else None

    def _room_summer_c(r: Any) -> float | None:
        cr = summer_by_ref.get(r.ref)
        return float(cr.get("coreLowerTempC", cr.get("macroTempC", 26.0))) if cr else None

    # =========================================================================
    # PAGE 1: 設計・検算用 詳細SIM結果 & BAQOOL標準凡例図 (Monoline Bold!)
    # =========================================================================
    p1 = _VectorPage()
    _draw_vec_sheet_frame(p1, "BAQOOL 温熱・換気シミュレーション結果", right_hdr, subtitle_tag=wm_tag)
    occ = _OccupancyTracker(W, H)

    margin_x = 44.0
    vp_top = 100.0
    panel_gap = 24.0
    if has_crawl_panel and is_two_story_pdf:
        top_h = 1120.0
        bot_top = vp_top + top_h + 24.0
        bot_h = H - bot_top - 32.0
        panel_w = (W - 2.0 * margin_x - panel_gap) * 0.5
        panel_rects = {
            stories_order[0]: (margin_x, vp_top, panel_w, top_h),
            stories_order[1]: (margin_x + panel_w + panel_gap, vp_top, panel_w, top_h),
            "B": (margin_x, bot_top, panel_w, bot_h),
        }
    elif has_crawl_panel and not is_two_story_pdf:
        main_h = H - vp_top - 340.0
        panel_w = (W - 2.0 * margin_x - panel_gap) * 0.5
        panel_rects = {
            stories_order[0]: (margin_x, vp_top, panel_w, main_h),
            "B": (margin_x + panel_w + panel_gap, vp_top, panel_w, main_h),
        }
    else:
        vp_bottom = H - 340.0
        panel_count = min(len(stories_order), 2)
        panel_w = (W - 2.0 * margin_x - panel_gap * max(panel_count - 1, 0)) / max(panel_count, 1)
        panel_h = vp_bottom - vp_top
        panel_rects = {
            sid: (margin_x + pi * (panel_w + panel_gap), vp_top, panel_w, panel_h)
            for pi, sid in enumerate(stories_order[:2])
        }

    for sid in stories_order[:2]:
        if sid not in panel_rects:
            continue
        px0, py0, pw_cur, ph_cur = panel_rects[sid]
        s_rooms = [r for r in model.rooms if r.story == sid]
        if not s_rooms:
            continue

        hx0, hy0, hx1, hy1 = _story_tight_bbox(s_rooms)
        bx0, by0, bx1, by1 = hx0 - 680.0, hy0 - 680.0, hx1 + 680.0, hy1 + 680.0
        cw, ch = pw_cur - 64.0, ph_cur - 84.0
        scale = min(cw / max(bx1 - bx0, 1.0), ch / max(by1 - by0, 1.0))
        ox = px0 + 32.0 + (cw - (bx1 - bx0) * scale) * 0.5
        oy = py0 + 54.0 + (ch - (by1 - by0) * scale) * 0.5
        map_pt = lambda pt, ox_=ox, oy_=oy, bx0_=bx0, by1_=by1, sc_=scale: (
            ox_ + (float(pt[0]) - bx0_) * sc_,
            oy_ + (by1_ - float(pt[1])) * sc_,
        )

        # Monoline-Bold Panel Frame (`2.5px` `#18202C` stroke, `radius = 8px`, bold header bar)
        zone_acc = INK_TOKENS["bq_blue"] if sid == "1F" else INK_TOKENS["bq_green"]
        p1.rect(px0, py0, px0 + pw_cur, py0 + ph_cur, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.5, radius_px=8.0)
        p1.rect(px0 + 1.5, py0 + 1.5, px0 + pw_cur - 1.5, py0 + 44.0, fill_rgb=INK_TOKENS["raised"], radius_px=7.0)
        p1.line((px0, py0 + 44.0), (px0 + pw_cur, py0 + 44.0), INK_TOKENS["mono_ink"], width_px=2.2)
        p1.rect(px0 + 14.0, py0 + 9.0, px0 + 58.0, py0 + 35.0, fill_rgb=zone_acc, radius_px=4.0)
        p1.text(px0 + 36.0, py0 + 13.5, sid, 14.5, (255, 255, 255), bold=True, align="center")
        st_meta = asm_stories.get(sid) or {}
        sc_disp = int(round(st_meta.get("scale") or 50))
        p1.text(px0 + 70.0, py0 + 12.0, f"区割・暖房/冷房室温・BAQOOL器具配置 (1:{sc_disp})", 18.5, INK_TOKENS["text_primary"], bold=True)
        p1.text(px0 + pw_cur - 16.0, py0 + 14.0, "暖=冬季暖房 │ 冷=夏季冷房", 13.0, INK_TOKENS["text_secondary"], bold=True, align="right")

        # 1. Room background tint (`alpha = 0.22`)
        for r in s_rooms:
            wt = _room_winter_c(r)
            ct = _room_summer_c(r)
            tint = _winter_temp_tint(wt, 16.0, 25.5) if wt is not None else _summer_temp_tint(ct or 26.0)
            for pr in _room_render_polys(r):
                p1.polygon([map_pt(p) for p in pr], fill_rgb=tint, fill_alpha=0.22)

        # 2. CAD vector backdrop
        src_base = os.path.basename(str(st_meta.get("sourceFile") or fname))
        backdrop = backdrops_by_file.get(src_base) or next(iter(backdrops_by_file.values()), None)
        if backdrop and (backdrop.get("lines") or backdrop.get("arcs")):
            _draw_vector_cad_backdrop(p1, backdrop, st_meta, map_pt, (hx0, hy0, hx1, hy1), occ, mode="detail_floor")
        else:
            for r in s_rooms:
                for pf in _room_render_polys(r):
                    p1.polygon([map_pt(p) for p in pf], stroke_rgb=INK_TOKENS["text_secondary"], width_px=2.0)

        # 3. Bold `柱芯` Block Borders (`5.2px` monoline + `2.4px` white halo)
        for r in s_rooms:
            for pr in _room_render_polys(r):
                pts_px = [map_pt(p) for p in pr]
                if len(pts_px) >= 3:
                    p1.polyline(pts_px, zone_acc, width_px=5.2, closed=True, halo_px=2.4)

        # 4. In-Plan Authentic Monoline-Bold BAQOOL Equipment Symbols (`床ガラリ`, `リタン600角`, `ふかし壁`, `給気口`, `排気グリル`, `パイプファン`)
        vp_bounds = (px0 + 12.0, py0 + 50.0, px0 + pw_cur - 12.0, py0 + ph_cur - 12.0)

        def _register_icon_box(bx: tuple[float, float, float, float]) -> bool:
            if not (vp_bounds[0] <= bx[0] and bx[2] <= vp_bounds[2] and vp_bounds[1] <= bx[1] and bx[3] <= vp_bounds[3]):
                return False
            if any(occ._intersects(bx, pr, pad=1.0) for pr in occ.rects):
                return False
            occ.rects.append(bx)
            return True

        # 4a. Floor Grilles (`YV-15079` solid red / `YV-7560` hollow bold red)
        st_grilles = [g for g in pp_grilles if str(g.get("story") or "1F") == sid]
        if st_grilles:
            for g in st_grilles:
                pts_g = [map_pt(p) for p in _rot_rect_mm(float(g["xy"][0]), float(g["xy"][1]), max(450.0, float(g.get("widthMm", 600))), max(160.0, float(g.get("depthMm", 150))), float(g.get("angleDeg", 0.0)))]
                gx_s = [p[0] for p in pts_g]
                gy_s = [p[1] for p in pts_g]
                g_box = (min(gx_s) - 2.0, min(gy_s) - 2.0, max(gx_s) + 2.0, max(gy_s) + 2.0)
                if _register_icon_box(g_box):
                    is_15079 = "15079" in str(g.get("model") or "YV-15079")
                    p1.polyline(pts_g, (255, 255, 255), width_px=2.6, closed=True)
                    p1.polygon(pts_g, fill_rgb=(INK_TOKENS["bq_red"] if is_15079 else (255, 255, 255)), stroke_rgb=INK_TOKENS["bq_red"], width_px=2.2)
        else:
            for r in s_rooms:
                rec = recs_by_ref.get(r.ref)
                if rec and rec.get("options"):
                    gx, gy = map_pt(rec["options"][0]["xy"])
                    if _register_icon_box((gx - 15.0, gy - 6.5, gx + 15.0, gy + 6.5)):
                        is_15079 = "15079" in str(rec.get("grilleSpec") or "YV-15079")
                        p1.rect(gx - 14.0, gy - 5.5, gx + 14.0, gy + 5.5, fill_rgb=(INK_TOKENS["bq_red"] if is_15079 else (255, 255, 255)), stroke_rgb=INK_TOKENS["bq_red"], width_px=2.2, radius_px=1.5, halo_px=1.6)

        # 4b. `リタンガラリ 600角` (Red Hatched Square) & `床下点検口 600角` (Green Cross Square) on 1F
        if sid == "1F":
            rg = pp.get("returnGrille")
            if rg and rg.get("xy"):
                rx_p, ry_p = map_pt(rg["xy"])
                rs = max(10.0, 300.0 * scale)
                if _register_icon_box((rx_p - rs - 2.0, ry_p - rs - 2.0, rx_p + rs + 2.0, ry_p + rs + 2.0)):
                    pts_rg = [(rx_p - rs, ry_p - rs), (rx_p + rs, ry_p - rs), (rx_p + rs, ry_p + rs), (rx_p - rs, ry_p + rs)]
                    p1.polyline(pts_rg, (255, 255, 255), width_px=2.6, closed=True)
                    p1.polygon(pts_rg, fill_rgb=(255, 245, 245), stroke_rgb=INK_TOKENS["bq_red"], width_px=2.2, hatch_rgb=INK_TOKENS["bq_red"], hatch_step_px=6.5, hatch_width_px=1.5)
            uac_1f = pp.get("underfloorAc") or {}
            if uac_1f.get("xy"):
                ux_1, uy_1 = map_pt(uac_1f["xy"])
                ws_1 = str(uac_1f.get("wallSide") or "W")
                uw_1, uh_1 = (19.0, 7.5) if ws_1 in ("N", "S") else (7.5, 19.0)
                if _register_icon_box((ux_1 - uw_1 - 1.5, uy_1 - uh_1 - 1.5, ux_1 + uw_1 + 1.5, uy_1 + uh_1 + 1.5)):
                    p1.rect(ux_1 - uw_1, uy_1 - uh_1, ux_1 + uw_1, uy_1 + uh_1, fill_rgb=(255, 240, 240), stroke_rgb=INK_TOKENS["bq_red"], width_px=2.2, radius_px=2.0, halo_px=1.5)
                    p1.line((ux_1 - uw_1, uy_1 + uh_1), (ux_1 + uw_1, uy_1 - uh_1), INK_TOKENS["bq_red"], width_px=1.8)
            ht = uac_1f.get("hatch")
            if ht and ht.get("xy"):
                hx_p, hy_p = map_pt(ht["xy"])
                hs = max(9.5, 290.0 * scale)
                if _register_icon_box((hx_p - hs - 2.0, hy_p - hs - 2.0, hx_p + hs + 2.0, hy_p + hs + 2.0)):
                    p1.rect(hx_p - hs, hy_p - hs, hx_p + hs, hy_p + hs, fill_rgb=(245, 255, 248), stroke_rgb=INK_TOKENS["bq_green"], width_px=2.2, halo_px=1.5)
                    p1.line((hx_p - hs, hy_p - hs), (hx_p + hs, hy_p + hs), INK_TOKENS["bq_green"], width_px=1.9)
                    p1.line((hx_p - hs, hy_p + hs), (hx_p + hs, hy_p - hs), INK_TOKENS["bq_green"], width_px=1.9)

            # `ふかし壁 (60/105)` & `PS` solid blue symbols on 1F
            for ch_it in pp.get("chases") or []:
                if not ch_it.get("xy"):
                    continue
                pts_ch = [map_pt(p) for p in _rot_rect_mm(float(ch_it["xy"][0]), float(ch_it["xy"][1]), max(500.0, float(ch_it.get("widthMm", 910))), max(180.0, float(ch_it.get("depthMm", 105)) * 1.6), float(ch_it.get("angleDeg", 0.0)))]
                cx_s, cy_s = [p[0] for p in pts_ch], [p[1] for p in pts_ch]
                if _register_icon_box((min(cx_s) - 2.0, min(cy_s) - 2.0, max(cx_s) + 2.0, max(cy_s) + 2.0)):
                    p1.polyline(pts_ch, (255, 255, 255), width_px=2.4, closed=True)
                    p1.polygon(pts_ch, fill_rgb=INK_TOKENS["bq_blue"], stroke_rgb=(8, 52, 136), width_px=1.8)

            # `給気口 150Φ×2` (Bold Blue Twin Arrows on 1F exterior wall)
            for sd_it in pp.get("supplyDucts") or []:
                if sd_it.get("xy"):
                    sx_p, sy_p = map_pt(sd_it["xy"])
                    if _register_icon_box((sx_p - 15.0, sy_p - 10.0, sx_p + 15.0, sy_p + 10.0)):
                        p1.rect(sx_p - 14.0, sy_p - 9.0, sx_p + 14.0, sy_p + 9.0, fill_rgb=(255, 255, 255), stroke_rgb=INK_TOKENS["bq_blue"], width_px=1.8, radius_px=3.0)
                        p1.draw_baqool_official_symbol(sx_p, sy_p, "supply_150", w_px=24.0, h_px=13.0)

        # 4c. `排気グリル VB-GE150P [○○]` & `パイプファン ⊕↑`
        for eg_it in pp.get("exhaustGrilles") or []:
            if str(eg_it.get("story") or "2F") == sid and eg_it.get("xy"):
                ex_p, ey_p = map_pt(eg_it["xy"])
                if _register_icon_box((ex_p - 16.0, ey_p - 10.0, ex_p + 16.0, ey_p + 10.0)):
                    p1.draw_baqool_official_symbol(ex_p, ey_p, "exhaust_vb", w_px=28.0, h_px=16.0)

        for pf_it in pp.get("pipeFans") or []:
            if str(pf_it.get("story") or "1F") == sid and pf_it.get("xy"):
                fx_p, fy_p = map_pt(pf_it["xy"])
                if _register_icon_box((fx_p - 13.0, fy_p - 12.0, fx_p + 13.0, fy_p + 12.0)):
                    p1.draw_baqool_official_symbol(fx_p, fy_p, "pipe_fan", w_px=22.0, h_px=18.0)

        # 5. Upper Cooling AC units (`冷房メインAC [／]` blue slash-box)
        upper_ac_info = (winter_res or {}).get("upperCoolingAcAudit") or (summer_res or {}).get("upperCoolingAcAudit") or {}
        cool_adv_vp = placement_adv.get("coolingAcPlacement") or {}
        ac_draw_items: list[tuple[str, list[float], str, str]] = []
        for u_key in ("mainCoolingAc", "auxCoolingAc1F"):
            u_item = upper_ac_info.get(u_key)
            if u_item and u_item.get("detected") and u_item.get("story") == sid and u_item.get("xy"):
                tag_s = f"冷房AC {u_item.get('ratedCoolingKw', 2.8)}kW" if u_key == "mainCoolingAc" else f"1F補助AC {u_item.get('ratedCoolingKw', 2.2)}kW"
                ac_draw_items.append((tag_s, list(u_item["xy"]), str(u_item.get("wallSide") or "N"), str(u_item.get("blowDir") or "S")))
        if not any("冷房AC" in t for t, *_ in ac_draw_items):
            rec_m = cool_adv_vp.get("recommendedMain")
            if rec_m and rec_m.get("story") == sid and rec_m.get("xy"):
                ac_draw_items.append((
                    "冷房AC 2.8kW",
                    list(rec_m["xy"]),
                    str(rec_m.get("wallSide") or "N"),
                    str(rec_m.get("blowDir") or "S"),
                ))

        ac_tags_pending: list[tuple[float, float, str]] = []
        for ac_tag, ac_xy, wside, bdir in ac_draw_items:
            ax_px, ay_px = map_pt(ac_xy)
            if not (vp_bounds[0] <= ax_px <= vp_bounds[2] and vp_bounds[1] <= ay_px <= vp_bounds[3]):
                continue
            bw_px, bh_px = (20.0, 7.5) if wside in ("N", "S") else (7.5, 20.0)
            ac_box = (ax_px - bw_px - 2.0, ay_px - bh_px - 2.0, ax_px + bw_px + 2.0, ay_px + bh_px + 2.0)
            p1.rect(ax_px - bw_px, ay_px - bh_px, ax_px + bw_px, ay_px + bh_px, fill_rgb=(234, 244, 255), stroke_rgb=INK_TOKENS["bq_blue"], width_px=2.3, radius_px=2.0, halo_px=1.6)
            p1.line((ax_px - bw_px, ay_px + bh_px), (ax_px + bw_px, ay_px - bh_px), INK_TOKENS["bq_blue"], width_px=1.9)
            if not any(occ._intersects(ac_box, pr, pad=0.0) for pr in occ.rects):
                occ.rects.append(ac_box)
            bvec = {"N": (0.0, -20.0), "S": (0.0, 20.0), "E": (20.0, 0.0), "W": (-20.0, 0.0)}.get(bdir, (0.0, 20.0))
            p1.block_arrow((ax_px, ay_px), (ax_px + bvec[0], ay_px + bvec[1]), INK_TOKENS["bq_blue"], shaft_px=2.2, head_len_px=8.5, head_w_px=6.8)
            ac_tags_pending.append((ax_px, ay_px - bh_px - 13.0, ac_tag))

        # 6. Door-Gated Boundary-Orthogonal (`⊥`) Monoline-Bold Block Arrows (`>= 5.0 m³/h`)
        r_by_ref = {r.ref: r for r in s_rooms}
        pair_flows: dict[tuple[str, str], float] = defaultdict(float)
        max_flow_for_room: dict[str, float] = defaultdict(float)
        for fl in primary_sim.get("flows", []):
            mv = float(fl.get("m3h", 0.0))
            f_ref, t_ref = str(fl.get("from", "")), str(fl.get("to", ""))
            if f_ref in r_by_ref and t_ref in r_by_ref and f_ref != t_ref and mv >= 1.0:
                pair_flows[(f_ref, t_ref)] += mv
                max_flow_for_room[f_ref] = max(max_flow_for_room[f_ref], mv)
                max_flow_for_room[t_ref] = max(max_flow_for_room[t_ref], mv)

        undirected_pairs: dict[tuple[str, str], tuple[str, str, float]] = {}
        for (fa, fb), mv in pair_flows.items():
            key = (fa, fb) if fa < fb else (fb, fa)
            rev = pair_flows.get((fb, fa), 0.0)
            if fa < fb or (fb, fa) not in pair_flows:
                net_mv = abs(mv - rev)
                if net_mv < 4.0:
                    continue
                if mv >= rev:
                    undirected_pairs[key] = (fa, fb, net_mv)
                else:
                    undirected_pairs[key] = (fb, fa, net_mv)

        flow_labels_pending: list[tuple[float, float, str, tuple[int, int, int]]] = []
        edge_slot_counter: dict[tuple[str, str], int] = defaultdict(int)
        for key, (fa, fb, mv) in sorted(undirected_pairs.items(), key=lambda kv: kv[1][2], reverse=True):
            is_sole_link = (max_flow_for_room[fa] < 5.0 or max_flow_for_room[fb] < 5.0) and mv >= 2.5
            if mv < 5.0 and not is_sole_link:
                continue
            ra, rb = r_by_ref[fa], r_by_ref[fb]
            slot = edge_slot_counter[key]
            edge_slot_counter[key] += 1
            pts_arr = _compute_boundary_arrow_px(
                _room_render_polys(ra), _room_label_cen(ra),
                _room_render_polys(rb), _room_label_cen(rb),
                map_pt, slot_idx=slot, arrow_len_px=40.0,
            )
            if not pts_arr:
                continue
            ta = _room_winter_c(ra) or 20.0
            tb = _room_winter_c(rb) or 20.0
            col = ARROW_FILL_COLORS["red"] if ta >= tb - 0.15 else ARROW_FILL_COLORS["blue"]
            sw_px = 2.6 if mv < 15.0 else (3.5 if mv < 55.0 else 4.4)
            seg = p1.block_arrow(pts_arr[0], pts_arr[1], col, shaft_px=sw_px, head_len_px=12.5, head_w_px=sw_px * 2.7)
            if seg:
                occ.arrows.append(seg)
                flow_labels_pending.append((0.5 * (pts_arr[0][0] + pts_arr[1][0]), 0.5 * (pts_arr[0][1] + pts_arr[1][1]), f"{mv:.0f}m³", col))

        # 7. Monoline-Bold Dual-Season `RoomThermalCard` (`[No] 室名` / `暖 XX.X°C │ 冷 XX.X°C`)
        is_compact_cards = len(s_rooms) >= 8
        for r in s_rooms:
            no = r_idx_map.get(r.ref, 1)
            wt = _room_winter_c(r)
            ct = _room_summer_c(r)
            cx, cy = map_pt(_room_label_cen(r))
            tl_info = tl_by_ref.get(r.ref) or {}
            is_excl_risk = bool(tl_info.get("baqoolExcludedRisk"))
            warn_w = is_excl_risk or (r.zone_kind == "habitable" and wt is not None and wt < 20.0)
            warn_c = r.zone_kind == "habitable" and ct is not None and ct > 27.0

            bw_c, bh_c = p1.measure_room_thermal_card(no, r.name, wt, ct, compact=is_compact_cards)
            lx, ly, _ = occ.place_clear(cx, cy, bw_c + 4.0, bh_c + 4.0, align="center", bounds=vp_bounds)
            b_rect = p1.room_thermal_card(
                lx, ly, no, r.story, r.name, wt, ct,
                compact=is_compact_cards, warn_winter=warn_w, warn_summer=warn_c,
            )
            occ.rects.append(b_rect)

            sub_lbl: str | None = None
            if is_excl_risk:
                sub_lbl = "ふかし壁経路 要確認"
            elif r.story != "1F" and r.overhang_m2 >= 1.0:
                sub_lbl = f"外気床 {r.overhang_m2:.1f}m²"
            if sub_lbl:
                sw, sh = _measure_vec_text(sub_lbl, 11.5, bold=True)
                sx, sy, s_rect = occ.place_clear(lx, b_rect[3] + sh * 0.5 + 5.0, sw + 14.0, sh + 7.0, align="center", bounds=vp_bounds, radii=(0.0, 14.0, 28.0))
                if not any(occ._intersects(s_rect, pr, pad=1.5) for pr in occ.rects):
                    pr_sub = p1.text_tag(
                        sx, sy, sub_lbl, 11.5,
                        INK_TOKENS["warning"] if is_excl_risk else INK_TOKENS["text_primary"],
                        bold=True,
                        border_rgb=INK_TOKENS["warning"] if is_excl_risk else INK_TOKENS["mono_ink"],
                        border_w=1.8, pad_x=6.0, pad_y=2.5, radius_px=4.0,
                    )
                    occ.rects.append(pr_sub)

        # 8. Monoline-Bold AC tags & `m³` flow boxes
        for ax_t, ay_t, ac_tag in ac_tags_pending:
            tw_a, th_a = _measure_vec_text(ac_tag, 12.0, bold=True)
            lx_a, ly_a, a_cand = occ.place_clear(ax_t, ay_t, tw_a + 14.0, th_a + 7.0, align="center", bounds=vp_bounds)
            if not any(occ._intersects(a_cand, pr, pad=1.0) for pr in occ.rects):
                ar = p1.text_tag(lx_a, ly_a, ac_tag, 12.0, INK_TOKENS["bq_blue"], bold=True, fill_rgb=(240, 247, 255), border_rgb=INK_TOKENS["bq_blue"], border_w=2.0, pad_x=6.0, pad_y=2.5, radius_px=4.0)
                occ.rects.append(ar)

        for fx, fy, ftxt, fcol in flow_labels_pending:
            tw_f, th_f = _measure_vec_text(ftxt, 12.5, bold=True)
            px_l, py_l, f_cand = occ.place_clear(fx, fy, tw_f + 12.0, th_f + 6.0, align="center", bounds=vp_bounds)
            if not any(occ._intersects(f_cand, pr, pad=1.0) for pr in occ.rects):
                fr = p1.text_tag(px_l, py_l, ftxt, 12.5, fcol, bold=True, border_rgb=fcol, border_w=1.8, pad_x=5.0, pad_y=2.0, radius_px=4.0)
                occ.rects.append(fr)

    # -------------------------------------------------------------------------
    # Page 1 Dedicated `床下区割・基礎換気暖房図` Panel (with FP板, ダクト経路, 人通口, 床下AC, 点検口!)
    # -------------------------------------------------------------------------
    if has_crawl_panel and "B" in panel_rects:
        bx0_p, by0_p, bpw, bph = panel_rects["B"]
        p1.rect(bx0_p, by0_p, bx0_p + bpw, by0_p + bph, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.5, radius_px=8.0)
        p1.rect(bx0_p + 1.5, by0_p + 1.5, bx0_p + bpw - 1.5, by0_p + 44.0, fill_rgb=INK_TOKENS["raised"], radius_px=7.0)
        p1.line((bx0_p, by0_p + 44.0), (bx0_p + bpw, by0_p + 44.0), INK_TOKENS["mono_ink"], width_px=2.2)
        p1.rect(bx0_p + 14.0, by0_p + 9.0, bx0_p + 66.0, by0_p + 35.0, fill_rgb=INK_TOKENS["bq_red"], radius_px=4.0)
        p1.text(bx0_p + 40.0, by0_p + 13.5, "床下", 14.5, (255, 255, 255), bold=True, align="center")
        p1.text(bx0_p + 78.0, by0_p + 12.0, f"基礎区割・床下熱源プロット (1:給気室 / 2:熱源室 / 3〜{len(crawl_blocks)}:床下)", 18.5, INK_TOKENS["text_primary"], bold=True)

        s1_rooms = [r for r in model.rooms if r.story == stories_order[0]]
        hx0_1, hy0_1, hx1_1, hy1_1 = _story_tight_bbox(s1_rooms) if s1_rooms else (0.0, 0.0, 9100.0, 7280.0)
        in_env_bbs = [[hx0_1, hy0_1, hx1_1, hy1_1]]
        for b in crawl_blocks:
            bb = b.get("bbox")
            if bb:
                bcx, bcy = (float(bb[0]) + float(bb[2])) * 0.5, (float(bb[1]) + float(bb[3])) * 0.5
                if hx0_1 - 450.0 <= bcx <= hx1_1 + 450.0 and hy0_1 - 450.0 <= bcy <= hy1_1 + 450.0:
                    in_env_bbs.append(bb)
        mx0 = min(bb[0] for bb in in_env_bbs) - 680.0
        my0 = min(bb[1] for bb in in_env_bbs) - 680.0
        mx1 = max(bb[2] for bb in in_env_bbs) + 680.0
        my1 = max(bb[3] for bb in in_env_bbs) + 680.0
        mcw, mch = bpw - 64.0, bph - 80.0
        msc = min(mcw / max(mx1 - mx0, 1.0), mch / max(my1 - my0, 1.0))
        mox = bx0_p + 32.0 + (mcw - (mx1 - mx0) * msc) * 0.5
        moy = by0_p + 54.0 + (mch - (my1 - my0) * msc) * 0.5
        map_b = lambda pt, ox_=mox, oy_=moy, bx0_=mx0, by1_=my1, sc_=msc: (
            ox_ + (float(pt[0]) - bx0_) * sc_,
            oy_ + (by1_ - float(pt[1])) * sc_,
        )

        st1_meta = asm_stories.get(stories_order[0]) or {}
        src1 = os.path.basename(str(st1_meta.get("sourceFile") or fname))
        bd1 = backdrops_by_file.get(src1) or next(iter(backdrops_by_file.values()), None)
        if bd1 and (bd1.get("lines") or bd1.get("arcs")):
            _draw_vector_cad_backdrop(p1, bd1, st1_meta, map_b, (hx0_1, hy0_1, hx1_1, hy1_1), None, mode="detail_crawl")

        for epoly in excluded_genkan_polys:
            if len(epoly) >= 3:
                p1.polygon(
                    [map_b(p) for p in epoly],
                    fill_rgb=(234, 238, 244),
                    stroke_rgb=(132, 144, 160),
                    width_px=1.8,
                    fill_alpha=0.96,
                    hatch_rgb=(164, 174, 188),
                    hatch_step_px=11.0,
                    hatch_width_px=1.2,
                )

        b_cen_mm: dict[int, tuple[float, float]] = {}
        b_polys_mm: dict[int, list[list[list[float]]]] = {}
        ordered_cb = sorted(crawl_blocks, key=lambda b: (2 if int(b["no"]) == 1 else (1 if int(b["no"]) == 2 else 0), int(b["no"])))
        for cb in ordered_cb:
            bno = int(cb["no"])
            bb = cb.get("bbox")
            c_polys = cb.get("sub_polygons") or ([cb["polygon"]] if cb.get("polygon") else ([[[bb[0], bb[1]], [bb[2], bb[1]], [bb[2], bb[3]], [bb[0], bb[3]]]] if bb else []))
            if not c_polys:
                continue
            b_polys_mm[bno] = c_polys
            cen_m = cb.get("centroid") or [((bb[0] + bb[2]) * 0.5), ((bb[1] + bb[3]) * 0.5)]
            b_cen_mm[bno] = (float(cen_m[0]), float(cen_m[1]))
            if bno == 1:
                # `FP板 t=100mm` teal-hatched airtight supply chamber!
                for cp in c_polys:
                    p1.polygon([map_b(p) for p in cp], fill_rgb=(208, 238, 254), fill_alpha=0.48, hatch_rgb=INK_TOKENS["bq_teal"], hatch_step_px=11.0, hatch_width_px=1.1)
            elif bno == 2:
                for cp in c_polys:
                    p1.polygon([map_b(p) for p in cp], fill_rgb=(254, 206, 198), fill_alpha=0.42)

        for cb in ordered_cb:
            bno = int(cb["no"])
            c_polys = b_polys_mm.get(bno) or []
            col = INK_TOKENS["bq_blue"] if bno == 1 else INK_TOKENS["bq_red"]
            lw = 5.4 if bno in (1, 2) else (3.8 if len(crawl_blocks) >= 8 else 4.4)
            for cp in c_polys:
                pts_cp = [map_b(p) for p in cp]
                if len(pts_cp) >= 3:
                    p1.polyline(pts_cp, col, width_px=lw, closed=True, halo_px=2.0)

        # `(仮)床下ダクト経路`: Bold Blue Double-Line Duct Path from `給気口` into `①給気室`
        dpath = list(pp_fnd.get("ductPath") or [])
        if len(dpath) >= 2:
            pts_dp = [map_b(pt_d) for pt_d in dpath]
            for k_d in range(len(pts_dp) - 1):
                a_d, b_d = pts_dp[k_d], pts_dp[k_d + 1]
                dx_d, dy_d = b_d[0] - a_d[0], b_d[1] - a_d[1]
                Ld = math.hypot(dx_d, dy_d)
                if Ld >= 6.0:
                    nx_d, ny_d = -dy_d / Ld * 3.2, dx_d / Ld * 3.2
                    p1.line((a_d[0] + nx_d, a_d[1] + ny_d), (b_d[0] + nx_d, b_d[1] + ny_d), INK_TOKENS["bq_teal"], width_px=2.2)
                    p1.line((a_d[0] - nx_d, a_d[1] - ny_d), (b_d[0] - nx_d, b_d[1] - ny_d), INK_TOKENS["bq_teal"], width_px=2.2)

        b_bounds = (bx0_p + 12.0, by0_p + 50.0, bx0_p + bpw - 12.0, by0_p + bph - 12.0)
        b_pair_flows: dict[tuple[int, int], float] = defaultdict(float)
        for op in raw_openings:
            fn, tn = int(op.get("from", 0)), int(op.get("to", 0))
            mv = float(op.get("m3h", 0.0))
            if fn in b_cen_mm and tn in b_cen_mm and fn != tn and mv >= 1.0:
                b_pair_flows[(fn, tn)] += mv

        b_undir: dict[tuple[int, int], tuple[int, int, float]] = {}
        for (fn, tn), mv in b_pair_flows.items():
            key_b = (fn, tn) if fn < tn else (tn, fn)
            rev = b_pair_flows.get((tn, fn), 0.0)
            if fn < tn or (tn, fn) not in b_pair_flows:
                b_undir[key_b] = (fn, tn, mv) if mv >= rev else (tn, fn, rev)

        b_flow_lbls: list[tuple[float, float, str, tuple[int, int, int]]] = []
        for _kb, (fn, tn, mv) in sorted(b_undir.items(), key=lambda kv: kv[1][2], reverse=True):
            if mv < 5.0 and fn != 1:
                continue
            pts_b = _compute_boundary_arrow_px(
                b_polys_mm[fn], b_cen_mm[fn],
                b_polys_mm[tn], b_cen_mm[tn],
                map_b, arrow_len_px=38.0,
            )
            if not pts_b:
                continue
            acol = ARROW_FILL_COLORS["blue"] if fn == 1 else ARROW_FILL_COLORS["red"]
            sw_b = 2.5 if mv < 20.0 else (3.4 if mv < 70.0 else 4.2)
            seg = p1.block_arrow(pts_b[0], pts_b[1], acol, shaft_px=sw_b, head_len_px=12.0, head_w_px=sw_b * 2.6)
            if seg:
                occ.arrows.append(seg)
                b_flow_lbls.append((0.5 * (pts_b[0][0] + pts_b[1][0]), 0.5 * (pts_b[0][1] + pts_b[1][1]), f"{mv:.0f}m³", acol))

        # `基礎開口希望部 (人通口 ☒)`
        for jt in (placement_adv.get("recommendedJintsuko") or [])[:8]:
            jxy = jt.get("xy")
            if not jxy or len(jxy) < 2:
                continue
            jx, jy = map_b(jxy)
            if not (b_bounds[0] <= jx <= b_bounds[2] and b_bounds[1] <= jy <= b_bounds[3]):
                continue
            jw, jh = (13.0, 5.5) if jt.get("orientation") == "H" else (5.5, 13.0)
            j_box = (jx - jw, jy - jh, jx + jw, jy + jh)
            if any(occ._intersects(j_box, pr, pad=1.0) for pr in occ.rects):
                continue
            p1.rect(jx - jw, jy - jh, jx + jw, jy + jh, fill_rgb=(255, 240, 240), stroke_rgb=INK_TOKENS["bq_red"], width_px=2.0, halo_px=1.2)
            p1.line((jx - jw, jy - jh), (jx + jw, jy + jh), INK_TOKENS["bq_red"], width_px=1.7)
            p1.line((jx - jw, jy + jh), (jx + jw, jy - jh), INK_TOKENS["bq_red"], width_px=1.7)
            occ.rects.append(j_box)

        # `床下暖房用エアコン [／]` + `床下点検口 600角 [☒]` — unified single source of truth (`pp["underfloorAc"]`)!
        uf_adv_b = placement_adv.get("underfloorAcPlacement") or {}
        uf_rec_tag_pending: tuple[float, float, str] | None = None
        uac_b_actual = pp.get("underfloorAc") or {}
        if uac_b_actual.get("xy"):
            ux, uy = map_b(uac_b_actual["xy"])
            ws_b = str(uac_b_actual.get("wallSide") or "W")
            uw_b, uh_b = (19.0, 8.0) if ws_b in ("N", "S") else (8.0, 19.0)
            if b_bounds[0] + 8.0 <= ux <= b_bounds[2] - 8.0 and b_bounds[1] + 8.0 <= uy <= b_bounds[3] - 8.0:
                u_box = (ux - uw_b - 1.5, uy - uh_b - 1.5, ux + uw_b + 1.5, uy + uh_b + 1.5)
                p1.rect(ux - uw_b, uy - uh_b, ux + uw_b, uy + uh_b, fill_rgb=(255, 240, 240), stroke_rgb=INK_TOKENS["bq_red"], width_px=2.4, radius_px=2.0, halo_px=1.8)
                p1.line((ux - uw_b, uy + uh_b), (ux + uw_b, uy - uh_b), INK_TOKENS["bq_red"], width_px=2.0)
                if not any(occ._intersects(u_box, pr, pad=0.0) for pr in occ.rects):
                    occ.rects.append(u_box)
                uf_rec_tag_pending = (ux, uy, "床下放熱器" if is_radiator_pdf else "床下暖房AC 6.0kW")
        else:
            for cand_uf in reversed((uf_adv_b.get("candidates") or [])[:1]):
                uxy = cand_uf.get("xy")
                if not uxy or len(uxy) < 2:
                    continue
                ux, uy = map_b(uxy)
                if not (b_bounds[0] + 10.0 <= ux <= b_bounds[2] - 10.0 and b_bounds[1] + 10.0 <= uy <= b_bounds[3] - 10.0):
                    continue
                u_box = (ux - 20.0, uy - 10.0, ux + 20.0, uy + 10.0)
                p1.rect(ux - 19.0, uy - 9.0, ux + 19.0, uy + 9.0, fill_rgb=(255, 240, 240), stroke_rgb=INK_TOKENS["bq_red"], width_px=2.4, radius_px=2.0, halo_px=1.8)
                p1.line((ux - 19.0, uy + 9.0), (ux + 19.0, uy - 9.0), INK_TOKENS["bq_red"], width_px=2.0)
                if not any(occ._intersects(u_box, pr, pad=0.0) for pr in occ.rects):
                    occ.rects.append(u_box)
                uf_rec_tag_pending = (ux, uy, "床下放熱器" if is_radiator_pdf else "床下暖房AC 6.0kW")

        ht_b = (pp.get("underfloorAc") or {}).get("hatch")
        if ht_b and ht_b.get("xy"):
            hxb, hyb = map_b(ht_b["xy"])
            hsb = max(9.5, 280.0 * msc)
            hb_box = (hxb - hsb - 1.5, hyb - hsb - 1.5, hxb + hsb + 1.5, hyb + hsb + 1.5)
            if b_bounds[0] <= hb_box[0] and hb_box[2] <= b_bounds[2] and b_bounds[1] <= hb_box[1] and hb_box[3] <= b_bounds[3]:
                if not any(occ._intersects(hb_box, pr, pad=1.0) for pr in occ.rects):
                    p1.rect(hxb - hsb, hyb - hsb, hxb + hsb, hyb + hsb, fill_rgb=(245, 255, 248), stroke_rgb=INK_TOKENS["bq_green"], width_px=2.2, halo_px=1.4)
                    p1.line((hxb - hsb, hyb - hsb), (hxb + hsb, hyb + hsb), INK_TOKENS["bq_green"], width_px=1.8)
                    p1.line((hxb - hsb, hyb + hsb), (hxb + hsb, hyb - hsb), INK_TOKENS["bq_green"], width_px=1.8)
                    occ.rects.append(hb_box)

        compact_b = len(crawl_blocks) >= 8
        for cb in crawl_blocks:
            bno = int(cb["no"])
            if bno not in b_cen_mm:
                continue
            cx, cy = map_b(b_cen_mm[bno])
            bt = raw_temp_by_no.get(bno, float((winter_res or {}).get("heatSourceTempC", 32.0)) if bno == 2 else 20.0)
            b_name = "給気室" if bno == 1 else ("熱源室" if bno == 2 else ("" if compact_b else cb.get("name", f"床下{bno}")))
            bw_b, bh_b = p1.measure_room_thermal_card(bno, b_name, bt, None, compact=True)
            lx_b, ly_b, _ = occ.place_clear(cx, cy, bw_b + 4.0, bh_b + 4.0, align="center", bounds=b_bounds)
            br = p1.room_thermal_card(lx_b, ly_b, bno, "B", b_name, bt, None, compact=True)
            occ.rects.append(br)

        if uf_rec_tag_pending is not None:
            ux, uy, utag = uf_rec_tag_pending
            tw_u, th_u = _measure_vec_text(utag, 12.0, bold=True)
            lx_u, ly_u, u_cand = occ.place_clear(ux, uy - 22.0, tw_u + 14.0, th_u + 7.0, align="center", bounds=b_bounds)
            if not any(occ._intersects(u_cand, pr, pad=1.0) for pr in occ.rects):
                ur = p1.text_tag(lx_u, ly_u, utag, 12.0, INK_TOKENS["bq_red"], bold=True, fill_rgb=(255, 245, 245), border_rgb=INK_TOKENS["bq_red"], border_w=2.0, pad_x=6.0, pad_y=2.5, radius_px=4.0)
                occ.rects.append(ur)

        for fx, fy, ftxt, fcol in b_flow_lbls:
            tw_f, th_f = _measure_vec_text(ftxt, 12.0, bold=True)
            px_l, py_l, f_cand = occ.place_clear(fx, fy, tw_f + 10.0, th_f + 5.5, align="center", bounds=b_bounds)
            if not any(occ._intersects(f_cand, pr, pad=1.0) for pr in occ.rects):
                fr = p1.text_tag(px_l, py_l, ftxt, 12.0, fcol, bold=True, border_rgb=fcol, border_w=1.8, pad_x=4.5, pad_y=2.0, radius_px=4.0)
                occ.rects.append(fr)

    # -------------------------------------------------------------------------
    # Page 1 Official 15-Item BAQOOL Visual Legend Box (`BAQOOL 標準凡例`) + Conditions & Notes
    # -------------------------------------------------------------------------
    t_out_w = float((winter_res or primary_sim).get("outdoorTempC", -8.0))
    t_out_c = float((summer_res or {}).get("outdoorTempC", 33.0))
    t_uf = (winter_res or primary_sim).get("underfloorTempC")
    w_load_kw = abs(float((winter_res or {}).get("totalLoadW", 0.0))) / 1000.0
    c_load_kw = abs(float((summer_res or {}).get("totalLoadW", 0.0))) / 1000.0
    uf_str = f"{float(t_uf):.1f}°C" if t_uf is not None else "-"
    w_min_hab = (winter_res or {}).get("habitableMinMacroC", (winter_res or {}).get("habitableMinCoreC", "-"))
    c_max_hab = (summer_res or {}).get("habitableMaxCoreC", "-")
    notes_lines = _auto_build_notes_lines(uvalue_res, winter_res, summer_res, recs, review_gate)

    def _draw_official_baqool_legend_and_notes(sx0: float, sy0: float, sw: float, sh: float) -> None:
        is_tall = sh >= 640.0
        leg_card_h = min(sh * 0.68, 560.0) if is_tall else sh
        p1.rect(sx0, sy0, sx0 + sw, sy0 + leg_card_h, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.5, radius_px=8.0)
        p1.rect(sx0 + 1.5, sy0 + 1.5, sx0 + sw - 1.5, sy0 + 42.0, fill_rgb=INK_TOKENS["raised"], radius_px=7.0)
        p1.line((sx0, sy0 + 42.0), (sx0 + sw, sy0 + 42.0), INK_TOKENS["mono_ink"], width_px=2.2)
        p1.text(sx0 + 18.0, sy0 + 11.0, "BAQOOL 標準凡例・換気冷暖房器具一覧 (図面プロット記号)", 18.0, INK_TOKENS["text_primary"], bold=True)
        p1.text(sx0 + sw - 18.0, sy0 + 13.0, f"暖:外気{t_out_w:g}°C/熱源{uf_str} │ 冷:外気{t_out_c:g}°C", 13.0, INK_TOKENS["text_primary"], bold=True, align="right")

        # Dual-Season Summary Strip inside top of Legend Panel
        ry = sy0 + 52.0
        if is_tall:
            half_sw = (sw - 44.0) * 0.5
            p1.rect(sx0 + 16.0, ry, sx0 + 16.0 + half_sw, ry + 52.0, fill_rgb=INK_TOKENS["raised_warm"], stroke_rgb=INK_TOKENS["bq_red"], width_px=2.0, radius_px=6.0)
            p1.text(sx0 + 28.0, ry + 7.0, "冬季暖房モード (暖)", 12.5, INK_TOKENS["bq_red"], bold=True)
            p1.text(sx0 + 28.0, ry + 26.0, f"外気 {t_out_w:g}°C → 熱源② {uf_str} │ 居室最低 {w_min_hab}°C ({w_load_kw:.2f}kW)", 13.5, INK_TOKENS["text_primary"], bold=True)

            cx2 = sx0 + 28.0 + half_sw
            p1.rect(cx2, ry, cx2 + half_sw, ry + 52.0, fill_rgb=INK_TOKENS["raised_cool"], stroke_rgb=INK_TOKENS["bq_blue"], width_px=2.0, radius_px=6.0)
            p1.text(cx2 + 12.0, ry + 7.0, "夏季冷房モード (冷)", 12.5, INK_TOKENS["bq_blue"], bold=True)
            p1.text(cx2 + 12.0, ry + 26.0, f"外気 {t_out_c:g}°C → 上部AC稼働 │ 居室最高 {c_max_hab}°C ({c_load_kw:.2f}kW)", 13.5, INK_TOKENS["text_primary"], bold=True)
            gy_start = ry + 66.0
        else:
            gy_start = ry + 2.0

        # 3-Column × 5-Row Authentic Official 15-Item BAQOOL Legend Matrix!
        cols_g = 3
        cell_w = (sw - 36.0) / cols_g
        avail_h = (sy0 + leg_card_h - 32.0) - gy_start
        row_h = max(36.0, min(80.0, avail_h / 5.0))
        for idx_l, (sym_k, title_l, desc_l) in enumerate(OFFICIAL_BAQOOL_LEGEND):
            if sym_k == "uf_ac" and is_radiator_pdf:
                title_l = "床下放熱器 (温水FC)"
                desc_l = "温水ファンコンベクター・放熱器"
            col_i = idx_l % cols_g
            row_i = idx_l // cols_g
            gx_c = sx0 + 18.0 + col_i * cell_w
            gy_c = gy_start + row_i * row_h
            # Crisp monoline-bold cell card around each legend item
            p1.rect(gx_c, gy_c, gx_c + cell_w - 8.0, gy_c + row_h - 6.0, fill_rgb=(252, 253, 255), stroke_rgb=INK_TOKENS["mono_sub"], width_px=1.6, radius_px=5.0)
            sym_cy = gy_c + (row_h - 6.0) * 0.5
            p1.draw_baqool_official_symbol(gx_c + 26.0, sym_cy, sym_k, w_px=34.0, h_px=18.0)

            cnt_v = legend_counts.get(sym_k, 0)
            if row_h >= 54.0:
                p1.text(gx_c + 56.0, gy_c + 8.0, title_l, 13.0, INK_TOKENS["text_primary"], bold=True)
                p1.text(gx_c + 56.0, gy_c + 28.0, desc_l, 11.0, INK_TOKENS["text_secondary"], bold=False)
            else:
                p1.text(gx_c + 54.0, sym_cy - 6.5, title_l, 12.0, INK_TOKENS["text_primary"], bold=True)

            if cnt_v > 0:
                p1.rect(gx_c + cell_w - 50.0, gy_c + 7.0, gx_c + cell_w - 14.0, gy_c + 25.0, fill_rgb=INK_TOKENS["mono_ink"], radius_px=3.5)
                p1.text(gx_c + cell_w - 32.0, gy_c + 10.0, f"×{cnt_v}", 11.5, (255, 255, 255), bold=True, align="center")

        p1.text(sx0 + 18.0, sy0 + leg_card_h - 22.0, DISCLAIMER_LINES[0], 11.5, INK_TOKENS["text_secondary"], bold=False)

        if is_tall:
            ny0 = sy0 + leg_card_h + 16.0
            nh = sh - leg_card_h - 16.0
            p1.rect(sx0, ny0, sx0 + sw, ny0 + nh, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.5, radius_px=8.0)
            p1.rect(sx0 + 1.5, ny0 + 1.5, sx0 + sw - 1.5, ny0 + 38.0, fill_rgb=(255, 242, 242), radius_px=7.0)
            p1.line((sx0, ny0 + 38.0), (sx0 + sw, ny0 + 38.0), INK_TOKENS["mono_ink"], width_px=2.0)
            p1.text(sx0 + 18.0, ny0 + 9.0, "設計考察・注意事項", 17.0, INK_TOKENS["bq_red"], bold=True)
            cy_n = ny0 + 48.0
            lead_n = min(26.0, max(20.0, (nh - 54.0) / max(len(notes_lines), 1)))
            for ln in notes_lines:
                if cy_n + 15.0 > ny0 + nh - 8.0:
                    break
                txt_u = ln
                while len(txt_u) > 12 and _measure_vec_text(txt_u, 13.5, bold=True)[0] > sw - 36.0:
                    txt_u = txt_u[:-2] + "…"
                p1.text(sx0 + 18.0, cy_n, txt_u, 13.5, INK_TOKENS["text_primary"], bold=True)
                cy_n += lead_n

    if has_crawl_panel and is_two_story_pdf:
        rx0 = margin_x + panel_w + panel_gap
        ry0 = panel_rects["B"][1]
        _draw_official_baqool_legend_and_notes(rx0, ry0, panel_w, panel_rects["B"][3])
    else:
        band_y = H - 320.0
        leg_w = (W - 2.0 * margin_x) * 0.64
        _draw_official_baqool_legend_and_notes(margin_x, band_y, leg_w, 288.0)
        nx0 = margin_x + leg_w + 20.0
        nw = W - margin_x - nx0
        p1.rect(nx0, band_y, nx0 + nw, band_y + 288.0, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.5, radius_px=8.0)
        p1.rect(nx0 + 1.5, band_y + 1.5, nx0 + nw - 1.5, band_y + 40.0, fill_rgb=(255, 242, 242), radius_px=7.0)
        p1.line((nx0, band_y + 40.0), (nx0 + nw, band_y + 40.0), INK_TOKENS["mono_ink"], width_px=2.0)
        p1.text(nx0 + 18.0, band_y + 10.0, "設計考察・季節別条件", 17.0, INK_TOKENS["bq_red"], bold=True)
        p1.text(nx0 + 18.0, band_y + 52.0, f"・冬季暖房: 外気 {t_out_w:g}°C / 熱源② {uf_str} / 最低 {w_min_hab}°C ({w_load_kw:.2f}kW)", 13.5, INK_TOKENS["bq_red"], bold=True)
        p1.text(nx0 + 18.0, band_y + 78.0, f"・夏季冷房: 外気 {t_out_c:g}°C / 上部AC稼働 / 最高 {c_max_hab}°C ({c_load_kw:.2f}kW)", 13.5, INK_TOKENS["bq_blue"], bold=True)
        cy_n = band_y + 112.0
        for ln in notes_lines:
            txt_u = ln
            while len(txt_u) > 12 and _measure_vec_text(txt_u, 13.0, bold=True)[0] > nw - 36.0:
                txt_u = txt_u[:-2] + "…"
            p1.text(nx0 + 18.0, cy_n, txt_u, 13.0, INK_TOKENS["text_primary"], bold=True)
            cy_n += 28.0

    if winter_res is not None:
        winter_res["pdfLayoutQa"] = {"overlapCount": occ.count_overlaps(), "placedBadges": len(occ.rects)}

    # =========================================================================
    # PAGE 2: 冬季暖房 vs 夏季冷房 季節別温熱・循環比較シート (Monoline Bold!)
    # =========================================================================
    p2 = _VectorPage()
    p2_right = f"{city}(地域{region_no})  |  外皮性能 UA {ua} W/m²K ({grade}) ηAC {eta}%  |  冬季暖房・夏季冷房 並列比較"
    _draw_vec_sheet_frame(
        p2,
        "季節別 室温・空気循環シミュレーション比較",
        p2_right,
        subtitle_tag=("冬季暖房 vs 夏季冷房", INK_TOKENS["mono_ink"]),
    )
    occ2 = _OccupancyTracker(W, H)

    def _draw_season_band(band_top: float, band_h: float, *, is_winter: bool) -> None:
        sim_use = (winter_res if is_winter else summer_res) or primary_sim
        by_ref_s = winter_by_ref if is_winter else summer_by_ref
        acc_c = INK_TOKENS["bq_red"] if is_winter else INK_TOKENS["bq_blue"]
        hdr_bg = INK_TOKENS["raised_warm"] if is_winter else INK_TOKENS["raised_cool"]
        mode_lbl = (
            ("冬季暖房モード (床下放熱器稼働)" if is_radiator_pdf else "冬季暖房モード (床下暖房エアコン稼働)")
            if is_winter
            else "夏季冷房モード (上部冷房エアコン稼働)"
        )
        short_tag = "暖" if is_winter else "冷"
        out_t = t_out_w if is_winter else t_out_c
        ld_kw = w_load_kw if is_winter else c_load_kw

        p2.rect(margin_x, band_top, W - margin_x, band_top + band_h, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.5, radius_px=8.0)
        p2.rect(margin_x + 1.5, band_top + 1.5, W - margin_x - 1.5, band_top + 46.0, fill_rgb=hdr_bg, radius_px=7.0)
        p2.line((margin_x, band_top + 46.0), (W - margin_x, band_top + 46.0), INK_TOKENS["mono_ink"], width_px=2.2)

        p2.rect(margin_x + 16.0, band_top + 9.0, margin_x + 114.0, band_top + 37.0, fill_rgb=acc_c, radius_px=4.0)
        p2.text(margin_x + 65.0, band_top + 14.5, "冬季暖房" if is_winter else "夏季冷房", 14.0, (255, 255, 255), bold=True, align="center")
        cond_txt = (
            f"{mode_lbl}  |  外気温 {out_t:g}°C  |  床下熱源設定 {uf_str}  |  暖房負荷 {ld_kw:.2f} kW"
            if is_winter
            else f"{mode_lbl}  |  外気温 {out_t:g}°C  |  目標上限 27.0°C以下  |  冷房負荷 {ld_kw:.2f} kW"
        )
        p2.text(margin_x + 128.0, band_top + 13.5, cond_txt, 16.0, INK_TOKENS["text_primary"], bold=True)

        gx0, gx1 = W - margin_x - 560.0, W - margin_x - 24.0
        n_seg = 36
        seg_w = (gx1 - gx0) / n_seg
        s_lo, s_hi = (16.0, 26.0) if is_winter else (23.0, 29.0)
        for ks in range(n_seg):
            ts = s_lo + (s_hi - s_lo) * (ks + 0.5) / n_seg
            c_seg = _winter_temp_tint(ts, s_lo, s_hi) if is_winter else _summer_temp_tint(ts, s_lo, s_hi)
            p2.rect(gx0 + ks * seg_w, band_top + 9.0, gx0 + (ks + 1) * seg_w + 0.5, band_top + 25.0, fill_rgb=c_seg)
        p2.rect(gx0, band_top + 9.0, gx1, band_top + 25.0, stroke_rgb=INK_TOKENS["mono_ink"], width_px=1.6)
        ticks = ((16.0, "16°C"), (20.0, "20°C基準"), (23.0, "23°C快適"), (26.0, "26°C")) if is_winter else ((23.0, "23°C涼"), (25.5, "25.5°C適温"), (27.0, "27°C上限"), (29.0, "29°C"))
        for tv_k, tl_k in ticks:
            tx_k = gx0 + (tv_k - s_lo) / (s_hi - s_lo) * (gx1 - gx0)
            p2.text(tx_k, band_top + 28.0, tl_k, 11.0, INK_TOKENS["text_primary"], bold=True, align="center")

        in_top = band_top + 58.0
        in_h = band_h - 70.0
        in_w = (W - 2.0 * margin_x - 48.0) * 0.5
        sub_panels = (
            [(stories_order[0], "1階 暖房室温マップ" if is_winter else "1階 冷房室温マップ"), (stories_order[1], "2階 暖房室温マップ" if is_winter else "2階 冷房室温マップ")]
            if is_two_story_pdf
            else [(stories_order[0], "1階 暖房室温マップ" if is_winter else "1階 冷房室温マップ"), ("B", "床下熱源分布 (冬季稼働)" if is_winter else "冷房気流・AC配置概要")]
        )

        for sp_i, (sid_s, sp_title) in enumerate(sub_panels):
            vx0 = margin_x + 16.0 + sp_i * (in_w + 16.0)
            vy0 = in_top
            p2.rect(vx0, vy0, vx0 + in_w, vy0 + in_h, fill_rgb=(252, 253, 255), stroke_rgb=INK_TOKENS["mono_sub"], width_px=1.8, radius_px=6.0)
            p2.text(vx0 + 16.0, vy0 + 10.0, sp_title, 15.5, INK_TOKENS["text_primary"], bold=True)
            vp_bs = (vx0 + 12.0, vy0 + 36.0, vx0 + in_w - 12.0, vy0 + in_h - 10.0)

            if sid_s != "B":
                s_rms = [r for r in model.rooms if r.story == sid_s]
                if not s_rms:
                    continue
                hx0, hy0, hx1, hy1 = _story_tight_bbox(s_rms)
                bx0, by0, bx1, by1 = hx0 - 520.0, hy0 - 520.0, hx1 + 520.0, hy1 + 520.0
                cw_s, ch_s = in_w - 48.0, in_h - 54.0
                sc_s = min(cw_s / max(bx1 - bx0, 1.0), ch_s / max(by1 - by0, 1.0))
                ox_s = vx0 + 24.0 + (cw_s - (bx1 - bx0) * sc_s) * 0.5
                oy_s = vy0 + 38.0 + (ch_s - (by1 - by0) * sc_s) * 0.5
                map_s = lambda pt, ox_=ox_s, oy_=oy_s, bx0_=bx0, by1_=by1, sc_=sc_s: (
                    ox_ + (float(pt[0]) - bx0_) * sc_,
                    oy_ + (by1_ - float(pt[1])) * sc_,
                )

                for r in s_rms:
                    sr = by_ref_s.get(r.ref) or {}
                    tc = float(sr.get("macroTempC" if is_winter else "coreLowerTempC", sr.get("coreLowerTempC", 22.0 if is_winter else 26.0)))
                    tint = _winter_temp_tint(tc, 16.0, 26.0) if is_winter else _summer_temp_tint(tc, 23.0, 29.0)
                    for pr in _room_render_polys(r):
                        p2.polygon([map_s(p) for p in pr], fill_rgb=tint, fill_alpha=0.48)

                st_m = asm_stories.get(sid_s) or {}
                sb_name = os.path.basename(str(st_m.get("sourceFile") or fname))
                bd_s = backdrops_by_file.get(sb_name) or next(iter(backdrops_by_file.values()), None)
                if bd_s and (bd_s.get("lines") or bd_s.get("arcs")):
                    _draw_vector_cad_backdrop(p2, bd_s, st_m, map_s, (hx0, hy0, hx1, hy1), None, mode="client_clean")

                for r in s_rms:
                    for pr in _room_render_polys(r):
                        p2.polyline([map_s(p) for p in pr], INK_TOKENS["mono_ink"], width_px=2.4, closed=True)

                if is_winter:
                    for r in s_rms:
                        rec = recs_by_ref.get(r.ref)
                        if rec and rec.get("options"):
                            gx, gy = map_s(rec["options"][0]["xy"])
                            p2.rect(gx - 12.0, gy - 4.5, gx + 12.0, gy + 4.5, fill_rgb=INK_TOKENS["bq_red"], stroke_rgb=(128, 16, 16), width_px=1.6, radius_px=1.5)
                else:
                    c_adv_s = placement_adv.get("coolingAcPlacement") or {}
                    rec_ms = c_adv_s.get("recommendedMain")
                    if rec_ms and rec_ms.get("story") == sid_s and rec_ms.get("xy"):
                        ax2, ay2 = map_s(rec_ms["xy"])
                        if vp_bs[0] <= ax2 <= vp_bs[2] and vp_bs[1] <= ay2 <= vp_bs[3]:
                            ws2 = str(rec_ms.get("wallSide") or "N")
                            bw2, bh2 = (18.0, 7.0) if ws2 in ("N", "S") else (7.0, 18.0)
                            p2.rect(ax2 - bw2, ay2 - bh2, ax2 + bw2, ay2 + bh2, fill_rgb=(228, 240, 255), stroke_rgb=INK_TOKENS["bq_blue"], width_px=2.2, radius_px=2.0)
                            p2.line((ax2 - bw2, ay2 + bh2), (ax2 + bw2, ay2 - bh2), INK_TOKENS["bq_blue"], width_px=1.8)
                            tx2 = max(vp_bs[0] + 46.0, min(vp_bs[2] - 46.0, ax2 + (36.0 if ws2 == "W" else (-36.0 if ws2 == "E" else 0.0))))
                            ty2 = ay2 - (19.0 if ws2 in ("N", "S") else 16.0)
                            occ2.rects.append(p2.text_tag(tx2, ty2, "冷房AC 2.8kW", 11.5, INK_TOKENS["bq_blue"], bold=True, fill_rgb=(255, 255, 255), border_rgb=INK_TOKENS["bq_blue"], border_w=1.8, pad_x=6.0, pad_y=2.0, radius_px=4.0))

                rm_map_s = {r.ref: r for r in s_rms}
                pf_s: dict[tuple[str, str], float] = defaultdict(float)
                for fl in sim_use.get("flows", []):
                    mv = float(fl.get("m3h", 0.0))
                    fa, fb = str(fl.get("from", "")), str(fl.get("to", ""))
                    if fa in rm_map_s and fb in rm_map_s and fa != fb and mv >= 12.0:
                        pf_s[(fa, fb)] += mv
                drawn_s: set[tuple[str, str]] = set()
                for (fa, fb), mv in sorted(pf_s.items(), key=lambda kv: kv[1], reverse=True):
                    ks = (fa, fb) if fa < fb else (fb, fa)
                    if ks in drawn_s:
                        continue
                    rev = pf_s.get((fb, fa), 0.0)
                    src_r, dst_r, net_m = (rm_map_s[fa], rm_map_s[fb], mv) if mv >= rev else (rm_map_s[fb], rm_map_s[fa], rev)
                    drawn_s.add(ks)
                    pts_s = _compute_boundary_arrow_px(_room_render_polys(src_r), _room_label_cen(src_r), _room_render_polys(dst_r), _room_label_cen(dst_r), map_s, arrow_len_px=38.0)
                    if pts_s:
                        arr_c = ARROW_FILL_COLORS["red"] if is_winter else ARROW_FILL_COLORS["blue"]
                        seg_s = p2.block_arrow(pts_s[0], pts_s[1], arr_c, shaft_px=(2.8 if net_m < 40.0 else 3.8), head_len_px=12.0, head_w_px=9.5)
                        if seg_s:
                            occ2.arrows.append(seg_s)

                for r in s_rms:
                    sr = by_ref_s.get(r.ref) or {}
                    tc = float(sr.get("macroTempC" if is_winter else "coreLowerTempC", sr.get("coreLowerTempC", 22.0 if is_winter else 26.0)))
                    warn_s = r.zone_kind == "habitable" and ((tc < 20.0) if is_winter else (tc > 27.0))
                    cx, cy = map_s(_room_label_cen(r))
                    w_nm, _ = _measure_vec_text(r.name, 14.5, bold=True)
                    lx_s, ly_s, _ = occ2.place_clear(cx, cy, 114.0 + w_nm, 34.0, align="center", bounds=vp_bs)
                    cr_s = p2.season_room_card(lx_s, ly_s, r.name, short_tag, tc, is_winter=is_winter, is_warning=warn_s)
                    occ2.rects.append(cr_s)
            elif has_crawl_panel and is_winter:
                s1_r = [r for r in model.rooms if r.story == stories_order[0]]
                hx0, hy0, hx1, hy1 = _story_tight_bbox(s1_r)
                bx0, by0, bx1, by1 = hx0 - 520.0, hy0 - 520.0, hx1 + 520.0, hy1 + 520.0
                cw_s, ch_s = in_w - 48.0, in_h - 54.0
                sc_b = min(cw_s / max(bx1 - bx0, 1.0), ch_s / max(by1 - by0, 1.0))
                ox_b = vx0 + 24.0 + (cw_s - (bx1 - bx0) * sc_b) * 0.5
                oy_b = vy0 + 38.0 + (ch_s - (by1 - by0) * sc_b) * 0.5
                map_cb = lambda pt, ox_=ox_b, oy_=oy_b, bx0_=bx0, by1_=by1, sc_=sc_b: (
                    ox_ + (float(pt[0]) - bx0_) * sc_,
                    oy_ + (by1_ - float(pt[1])) * sc_,
                )
                for cb in crawl_blocks:
                    bno = int(cb["no"])
                    bt = raw_temp_by_no.get(bno, 22.0)
                    c_polys = cb.get("sub_polygons") or ([cb["polygon"]] if cb.get("polygon") else [])
                    fill_c = (196, 226, 254) if bno == 1 else _winter_temp_tint(bt, 16.0, 28.0)
                    for cp in c_polys:
                        p2.polygon([map_cb(p) for p in cp], fill_rgb=fill_c, stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.0, fill_alpha=0.48)
                    if cb.get("centroid") and (bno in (1, 2) or float(cb.get("area_m2", 0.0)) >= 3.5):
                        cx, cy = map_cb(cb["centroid"])
                        nm = "給気室" if bno == 1 else ("熱源室" if bno == 2 else f"床下{bno}")
                        lx_cb, ly_cb, _ = occ2.place_clear(cx, cy, 140.0, 32.0, align="center", bounds=vp_bs)
                        occ2.rects.append(p2.room_thermal_card(lx_cb, ly_cb, bno, "B", nm, bt, None, compact=True))
            else:
                p2.text(vx0 + 28.0, vy0 + 64.0, "平屋 夏季冷房 気流計画のポイント", 18.0, INK_TOKENS["text_primary"], bold=True)
                p2.text(vx0 + 28.0, vy0 + 104.0, "・床下熱源は夏季停止し、壁掛冷房エアコン主体で除湿・冷房を行います。" if is_radiator_pdf else "・床下暖房エアコンは夏季停止し、壁掛冷房エアコン主体で除湿・冷房を行います。", 14.5, INK_TOKENS["text_secondary"], bold=True)
                p2.text(vx0 + 28.0, vy0 + 138.0, "・第3種24時間換気によりLDKの冷気が廊下・水回り・各洋室へ緩やかに循環します。", 14.5, INK_TOKENS["text_secondary"], bold=True)

    _draw_season_band(100.0, 868.0, is_winter=True)
    _draw_season_band(988.0, 868.0, is_winter=False)

    # Bottom 4 Monoline-Bold Numeric KPI Cards (`2.4px` `#18202C` frame)
    w_hab = [_room_winter_c(r) for r in model.rooms if r.zone_kind == "habitable" and _room_winter_c(r) is not None]
    c_hab = [_room_summer_c(r) for r in model.rooms if r.zone_kind == "habitable" and _room_summer_c(r) is not None]
    w_range = f"{min(w_hab):.1f}〜{max(w_hab):.1f}°C" if w_hab else "-"
    w_avg_s = f"平均 {(sum(w_hab)/len(w_hab)):.1f}°C │ 温度差 {(max(w_hab)-min(w_hab)):.1f}°C (外気 {t_out_w:g}°C)" if w_hab else "-"
    c_range = f"{min(c_hab):.1f}〜{max(c_hab):.1f}°C" if c_hab else "-"
    c_avg_s = f"平均 {(sum(c_hab)/len(c_hab)):.1f}°C │ 上限27.0°C比 {(max(c_hab)-27.0):+.1f}°C (外気 {t_out_c:g}°C)" if c_hab else "冷房対象外"

    def _clean_loc_tag(raw_s: str, max_len: int = 14) -> str:
        base = re.sub(r"\s*[（(].*", "", str(raw_s)).strip()
        return base if len(base) <= max_len else (base[: max_len - 1] + "…")

    uf_rec_card = _clean_loc_tag(((placement_adv.get("underfloorAcPlacement") or {}).get("recommended") or {}).get("label", "熱源室②"))
    cool_rec_card = _clean_loc_tag(((placement_adv.get("coolingAcPlacement") or {}).get("recommendedMain") or {}).get("label", "2Fホール"))

    total_kw_w = W - 2.0 * margin_x - 3.0 * 20.0
    widths_kpi = [total_kw_w * 0.22, total_kw_w * 0.26, total_kw_w * 0.26, total_kw_w * 0.26]
    kpi_items = [
        ("外皮断熱性能", f"UA {ua} W/m²K", f"{grade} │ {city}(地域{region_no}) ηAC {eta}%", INK_TOKENS["text_primary"]),
        ("冬季暖房 居室室温レンジ", w_range, w_avg_s, INK_TOKENS["bq_red"]),
        ("夏季冷房 居室室温レンジ", c_range, c_avg_s, INK_TOKENS["bq_blue"]),
        ("推奨空調構成", "床下放熱器 + 冷房 2.8kW" if is_radiator_pdf else "床下 6.0kW + 冷房 2.8kW", f"暖房: {uf_rec_card} │ 冷房: {cool_rec_card}", INK_TOKENS["text_primary"]),
    ]
    ky0 = 1876.0
    kh = 196.0
    cur_kx = margin_x
    for (k_lbl, k_fig, k_ref, k_col), kw_i in zip(kpi_items, widths_kpi):
        p2.rect(cur_kx, ky0, cur_kx + kw_i, ky0 + kh, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.4, radius_px=8.0)
        p2.rect(cur_kx + 1.5, ky0 + 1.5, cur_kx + kw_i - 1.5, ky0 + 40.0, fill_rgb=INK_TOKENS["raised"], radius_px=7.0)
        p2.line((cur_kx, ky0 + 40.0), (cur_kx + kw_i, ky0 + 40.0), INK_TOKENS["mono_ink"], width_px=1.8)
        p2.text(cur_kx + 20.0, ky0 + 11.0, k_lbl, 14.5, INK_TOKENS["text_primary"], bold=True)
        p2.text(cur_kx + 20.0, ky0 + 68.0, k_fig, 28.0, k_col, bold=True)
        p2.text(cur_kx + 20.0, ky0 + 146.0, k_ref, 13.5, INK_TOKENS["text_secondary"], bold=True)
        cur_kx += kw_i + 20.0

    # =========================================================================
    # PAGE 3: 技術検算・室温確認表・BAQOOL標準凡例集計・開口風量リスト
    # =========================================================================
    p3 = _VectorPage()
    _draw_vec_sheet_frame(p3, "技術検算・室温確認表・BAQOOL器具集計", right_hdr, subtitle_tag=wm_tag)

    y = 100.0
    p3.rect(margin_x, y, W - margin_x, y + 132.0, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.4, radius_px=8.0)
    comp = uvalue_res.get("components") or {}
    fnd_c = uvalue_res.get("foundationComparison") or {}
    p3.text(margin_x + 24.0, y + 15.0, "1. 外皮熱性能・個別サッシュU値監査", 18.5, INK_TOKENS["text_primary"], bold=True)
    p3.text(
        margin_x + 390.0, y + 16.0,
        f"UA = {ua} W/(m²・K)  │  Q = {uvalue_res.get('qValueWM2K', '-')}  │  {grade} (地域{region_no})  │  ηAC = {eta}% / ηAH = {uvalue_res.get('etaAH', '-')}%  │  基礎{fnd_c.get('selectedMethod', 'A')} (B/A差 {fnd_c.get('diffPctBvsA', 0):+.1f}%)",
        16.0, INK_TOKENS["bq_blue"], bold=True,
    )
    p3.line((margin_x + 20.0, y + 48.0), (W - margin_x - 20.0, y + 48.0), INK_TOKENS["mono_ink"], width_px=1.6)
    p3.text(
        margin_x + 24.0, y + 60.0,
        f"外壁 U={comp.get('wall', {}).get('u', '-')} ({comp.get('wall', {}).get('areaM2', 0)}m²)   "
        f"開口部 U={comp.get('window', {}).get('u', '-')} ({comp.get('window', {}).get('areaM2', 0)}m²)   "
        f"屋根 U={comp.get('roof', {}).get('u', '-')} (上階{comp.get('roof', {}).get('upperM2', 0)}+下屋{comp.get('roof', {}).get('lowerM2', 0)}m²)   "
        f"外気床 U={comp.get('overhangFloor', {}).get('u', '-')} ({comp.get('overhangFloor', {}).get('areaM2', 0)}m²)   "
        f"基礎 Ueq={comp.get('foundation', {}).get('u', '-')} ({comp.get('foundation', {}).get('areaM2', 0)}m²)",
        15.0, INK_TOKENS["text_primary"], bold=True,
    )
    missing_s = sorted({s["code"] for s in (uvalue_res.get("sashes") or []) if s.get("u_W_m2K") is None})
    known_s = sum(1 for s in (uvalue_res.get("sashes") or []) if s.get("u_W_m2K") is not None)
    p3.text(
        margin_x + 24.0, y + 94.0,
        f"延床面積 {uvalue_res.get('floorAreaM2', 0)} m²  │  外皮面積 {uvalue_res.get('envelopeAreaM2', 0)} m²  │  総熱損失 {uvalue_res.get('totalHeatLossWK', 0)} W/K  │  サッシュU値: 確定 {known_s}件 / 未確認 {len(missing_s)}種",
        14.0, INK_TOKENS["warning"] if missing_s else INK_TOKENS["text_secondary"], bold=True,
    )

    # Section 2: Monoline-Bold Dual-Season Room Table
    y += 150.0
    w_tot = f"{winter_res['totalLoadW']:+.0f}W (熱源 {winter_res.get('underfloorTempC', '-')}°C)" if winter_res else "-"
    c_tot = f"{summer_res['totalLoadW']:+.0f}W" if summer_res else "-"
    p3.text(margin_x + 4.0, y, f"2. 季節別 室温確認表 (冬季暖房 / 夏季冷房)     暖房負荷: {w_tot}  │  冷房負荷: {c_tot}", 19.5, INK_TOKENS["text_primary"], bold=True)
    y += 32.0
    cols_x = [margin_x + 20.0, margin_x + 88.0, margin_x + 380.0, margin_x + 505.0, margin_x + 690.0, margin_x + 890.0, margin_x + 1090.0, margin_x + 1280.0, margin_x + 1465.0, margin_x + 1675.0, margin_x + 1885.0, margin_x + 2085.0]
    headers = ["No", "室名 (階)", "面積 m²", "種別", "冬季暖房 平均", "冬季暖房 最小", "暖房水平差", "SC率", "夏季(開放)", "夏ドア閉/最大", "快適度", "供給熱量 (暖 / 冷 W)"]
    tbl_top = y
    p3.rect(margin_x, y, W - margin_x, y + 36.0, fill_rgb=INK_TOKENS["raised"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.0)
    for ci, (cx_t, htxt) in enumerate(zip(cols_x, headers)):
        h_col = INK_TOKENS["bq_red"] if ci in (4, 5) else (INK_TOKENS["bq_blue"] if ci in (8, 9) else INK_TOKENS["text_primary"])
        p3.text(cx_t, y + 9.0, htxt, 14.5, h_col, bold=True)
    y += 36.0

    max_rows = 24
    rows_drawn = 0
    for cb in crawl_blocks[:8]:
        if rows_drawn >= max_rows:
            break
        bno = int(cb["no"])
        bt = raw_temp_by_no.get(bno, 0.0)
        rfill = INK_TOKENS["raised_warm"] if bno == 2 else (INK_TOKENS["raised_cool"] if bno == 1 else INK_TOKENS["surface"])
        p3.rect(margin_x, y, W - margin_x, y + 28.0, fill_rgb=rfill, stroke_rgb=INK_TOKENS["mono_grid"], width_px=1.0)
        vals_b = [
            str(bno), f"{cb.get('name', f'床下{bno}')} (床下)", f"{float(cb.get('area_m2', 0.0)):.1f}",
            "床下区画", f"{bt:.1f}°C", "-", "-", "-", "停止(非稼働)", "-", "-", "熱源/給気" if bno in (1, 2) else "-",
        ]
        for ci, (cx_t, val) in enumerate(zip(cols_x, vals_b)):
            rgb_t = INK_TOKENS["bq_red"] if (bno == 2 and ci in (0, 1, 4)) else (INK_TOKENS["bq_blue"] if (bno == 1 and ci in (0, 1, 4)) else (INK_TOKENS["text_muted"] if ci == 8 else INK_TOKENS["text_primary"]))
            p3.text(cx_t, y + 6.0, val, 14.0, rgb_t, bold=(ci in (0, 1, 4)))
        y += 28.0
        rows_drawn += 1

    for idx, r in enumerate(model.rooms, start=1):
        if rows_drawn >= max_rows or y + 28.0 > H - 380.0:
            break
        wr = winter_by_ref.get(r.ref, {})
        cr = summer_by_ref.get(r.ref, {})
        wt_v = float(wr.get("macroTempC", wr.get("coreLowerTempC", 99))) if wr else 99.0
        ct_v = float(cr.get("coreLowerTempC", 0)) if cr else 0.0
        cd_v = cr.get("closedDoorMacroTempC") if cr else None
        cd_hot_row = bool(cd_v is not None and float(cd_v) > 27.5)
        cold_row = bool(wr and r.zone_kind == "habitable" and wt_v < 20.0)
        hot_row = bool(cr and r.zone_kind == "habitable" and ct_v > 27.0)
        zfill = (255, 240, 240) if (cold_row or hot_row) else ((246, 249, 253) if idx % 2 == 0 else INK_TOKENS["surface"])
        p3.rect(margin_x, y, W - margin_x, y + 28.0, fill_rgb=zfill, stroke_rgb=INK_TOKENS["mono_grid"], width_px=1.0)
        w_sup = wr.get("netSupplyW", wr.get("loadW", 0.0)) if wr else 0.0
        c_sup = cr.get("netSupplyW", cr.get("loadW", 0.0)) if cr else 0.0
        g_no = global_no.get(r.ref, idx + len(crawl_blocks))
        zk_ja = "居室" if r.zone_kind == "habitable" else "非居室"
        c_col9_str = (f"閉 {float(cd_v):.1f}°C" if cd_v is not None else f"{cr.get('perimeterTempC', 0):.1f}°C") if cr else "-"
        vals = [
            str(g_no), f"{r.name} ({r.story})", f"{r.area_m2:.1f}", zk_ja,
            f"{wt_v:.1f}°C" if wr else "-",
            f"{wr.get('perimeterTempC', 0):.1f}°C" if wr else "-",
            f"{wr.get('horizontalSpreadC', 0):.1f}°C" if wr else "-",
            f"{wr.get('shortCircuitPct', 0):.1f}%" if wr else "-",
            f"{ct_v:.1f}°C" if cr else "-",
            c_col9_str,
            f"{wr.get('comfortScore', cr.get('comfortScore', '-'))}",
            f"暖 {w_sup:+.0f}  /  冷 {c_sup:+.0f}",
        ]
        for ci, (cx_t, val) in enumerate(zip(cols_x, vals)):
            if cold_row and ci in (1, 4, 5):
                rgb_t = INK_TOKENS["warning"]
            elif hot_row and ci in (8, 9):
                rgb_t = INK_TOKENS["warning"]
            elif cd_hot_row and ci == 9:
                rgb_t = INK_TOKENS["warning"]
            elif ci == 4:
                rgb_t = INK_TOKENS["bq_red"]
            elif ci == 8 or (ci == 9 and cd_v is not None):
                rgb_t = INK_TOKENS["bq_blue"]
            else:
                rgb_t = INK_TOKENS["text_primary"]
            p3.text(cx_t, y + 6.0, val, 14.0, rgb_t, bold=(ci in (0, 1, 4, 8) or (ci == 9 and cd_v is not None)))
        y += 28.0
        rows_drawn += 1
    p3.rect(margin_x, tbl_top, W - margin_x, y, stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.2)

    # Section 3 & 4 Side-by-Side: Left = Official BAQOOL Equipment & Proposal Summary | Right = AC & Grille Sensitivity
    y += 16.0
    rem_h = H - 36.0 - y
    box34_h = min(max(152.0, rem_h * 0.52), 188.0)
    mid_x = W * 0.5
    p3.rect(margin_x, y, mid_x - 12.0, y + box34_h, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.2, radius_px=8.0)
    p3.rect(mid_x + 12.0, y, W - margin_x, y + box34_h, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.2, radius_px=8.0)

    p3.text(margin_x + 20.0, y + 12.0, "3. BAQOOL 換気・冷暖房器具 数量集計表", 16.5, INK_TOKENS["text_primary"], bold=True)
    # Compact 3-column × 5-row visual icon + count matrix inside Section 3 (all 15 official BAQOOL items)
    ix_s = margin_x + 20.0
    iy_s = y + 44.0
    short_p3_titles = {
        "yv15079": "床ガラリ YV-15079",
        "yv7560": "床ガラリ YV-7560",
        "return600": "リタンガラリ 600角",
        "hatch600": "床下点検口 600角",
        "inter_open": "室間開口 W750×H50",
        "fukashi": "ふかし壁 60/105",
        "exhaust_vb": "排気グリル VB-GE150P",
        "ceil_grille": "天井通気ガラリ 60×910",
        "uf_ac": "床下放熱器 (温水FC)" if is_radiator_pdf else "床下暖房AC 6.0kW",
        "cool_ac": "冷房メインAC 2.8kW",
        "supply_150": "給気口 150Φ×2",
        "pipe_fan": "高気密パイプファン",
        "uf_duct": "(仮)床下ダクト経路",
        "fp_board": "FP板 t=100mm",
        "jintsuko": "基礎開口(人通口)",
    }
    col3_step = (mid_x - margin_x - 48.0) / 3.0
    for idx_a, (sk_a, tl_a, _) in enumerate(OFFICIAL_BAQOOL_LEGEND):
        col_a = idx_a % 3
        row_a = idx_a // 3
        ax_a = ix_s + col_a * col3_step
        ay_a = iy_s + row_a * 25.0
        if ay_a + 18.0 > y + box34_h - 6.0:
            break
        cv_a = legend_counts.get(sk_a, 0)
        p3.draw_baqool_official_symbol(ax_a + 16.0, ay_a + 7.5, sk_a, w_px=26.0, h_px=13.0)
        lbl_a = short_p3_titles.get(sk_a, tl_a)
        txt_col_a = INK_TOKENS["text_primary"] if cv_a > 0 else INK_TOKENS["text_muted"]
        p3.text(ax_a + 38.0, ay_a + 1.0, f"{lbl_a} ×{cv_a}", 12.0, txt_col_a, bold=(cv_a > 0))

    p3.text(mid_x + 32.0, y + 12.0, "4. エアコン最適配置・床ガラリ感度比較", 16.5, INK_TOKENS["text_primary"], bold=True)
    ry_c = y + 42.0
    for c_uf in ((placement_adv.get("underfloorAcPlacement") or {}).get("candidates") or [])[:2]:
        is_r1 = c_uf.get("rank") == 1
        p3.text(
            mid_x + 36.0, ry_c,
            f"{'推奨1位' if is_r1 else '比較2位'} 床下AC [{c_uf['label']}] 区画{c_uf['crawlBlockNo']} → 最低 {c_uf['minHabitableC']:.1f}°C / 平均 {c_uf['avgHabitableC']:.1f}°C / 差 {c_uf['spreadC']:.1f}°C",
            13.5, INK_TOKENS["bq_red"] if is_r1 else INK_TOKENS["text_secondary"], bold=True,
        )
        ry_c += 24.0
    for c_cl in ((placement_adv.get("coolingAcPlacement") or {}).get("candidates") or [])[:1]:
        p3.text(
            mid_x + 36.0, ry_c,
            f"推奨1位 冷房AC [{c_cl['label']}] → 1F LDK {c_cl['singleAc1FLdkC']:.1f}°C / 2F最高 {c_cl['singleAc2FMaxC']:.1f}°C",
            13.5, INK_TOKENS["bq_blue"], bold=True,
        )
        ry_c += 24.0
    for rrec in (recs.get("rooms") or [])[:2]:
        if ry_c + 20.0 > y + box34_h - 8.0:
            break
        opts = rrec.get("options") or []
        if opts:
            ow = opts[0]["winter"]
            p3.text(
                mid_x + 36.0, ry_c,
                f"床ガラリ {rrec['roomName']}({rrec['story']}): 案A[{opts[0]['label']}] 平均 {ow['coreLowerTempC']:.1f}°C / 最小 {ow['perimeterTempC']:.1f}°C",
                13.0, INK_TOKENS["text_primary"], bold=True,
            )
            ry_c += 22.0

    # Section 5: Door-Gated Opening & Circulation Airflow List
    y5 = y + box34_h + 16.0
    rem5 = H - 36.0 - y5
    active_ops = [op_i for op_i in raw_openings if float(op_i.get("m3h", 0.0)) >= 0.4]
    active_ops.sort(key=lambda o: float(o.get("m3h", 0.0)), reverse=True)
    if rem5 >= 104.0 and active_ops:
        p3.text(margin_x + 4.0, y5, f"5. 開口部ゲート・循環風量リスト (計 {len(active_ops)} 開口 — 無開口壁体の貫通風量は0 m³/h遮断済)", 17.5, INK_TOKENS["text_primary"], bold=True)
        y5 += 28.0
        n_cols5 = 3
        col5_w = (W - 2.0 * margin_x - 20.0 * (n_cols5 - 1)) / n_cols5
        max_r5 = max(1, int((H - 36.0 - y5 - 28.0) // 24.0))
        for c_i in range(n_cols5):
            chunk_ops = active_ops[c_i * max_r5 : (c_i + 1) * max_r5]
            if not chunk_ops:
                break
            cx5 = margin_x + c_i * (col5_w + 20.0)
            p3.rect(cx5, y5, cx5 + col5_w, y5 + 28.0, fill_rgb=INK_TOKENS["raised"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=1.8)
            p3.text(cx5 + 12.0, y5 + 6.0, "開口種別", 13.0, INK_TOKENS["text_primary"], bold=True)
            p3.text(cx5 + 190.0, y5 + 6.0, "経路 (流出 → 流入)", 13.0, INK_TOKENS["text_primary"], bold=True)
            p3.text(cx5 + col5_w - 14.0, y5 + 6.0, "風量 m³/h", 13.0, INK_TOKENS["text_primary"], bold=True, align="right")
            ry5 = y5 + 28.0
            for r_idx, op_i in enumerate(chunk_ops):
                mv5 = float(op_i.get("m3h", 0.0))
                p3.rect(cx5, ry5, cx5 + col5_w, ry5 + 24.0, fill_rgb=(246, 249, 253) if r_idx % 2 == 1 else INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_grid"], width_px=0.9)
                onm = str(op_i.get("name", "開口"))[:11]
                rt_s = f"{op_i.get('fromName', op_i.get('from', ''))} → {op_i.get('toName', op_i.get('to', ''))}"
                while len(rt_s) > 10 and _measure_vec_text(rt_s, 13.0, bold=True)[0] > (col5_w - 305.0):
                    rt_s = rt_s[:-2] + "…"
                p3.text(cx5 + 12.0, ry5 + 4.5, onm, 13.0, INK_TOKENS["text_secondary"], bold=True)
                p3.text(cx5 + 190.0, ry5 + 4.5, rt_s, 13.0, INK_TOKENS["text_primary"], bold=True)
                p3.text(cx5 + col5_w - 14.0, ry5 + 4.5, f"{mv5:.1f}", 13.0, INK_TOKENS["text_muted"] if mv5 < 5.0 else INK_TOKENS["bq_blue"], bold=True, align="right")
                ry5 += 24.0
            p3.rect(cx5, y5, cx5 + col5_w, ry5, stroke_rgb=INK_TOKENS["mono_ink"], width_px=1.8)

    _write_vector_pdf(out_path, [p1, p2, p3])


# =============================================================================
# Standalone `house_spec.json` + `sim_result.json` Vector PDF Renderer
# =============================================================================

def _build_flow_matrix(sim_result: dict[str, Any]) -> dict[tuple[int, int], float]:
    qr: dict[tuple[int, int], float] = {}
    for o in sim_result.get("openings", []):
        key = (int(o["from"]), int(o["to"]))
        qr[key] = qr.get(key, 0.0) + float(o["m3h"])
    return qr


def _eval_flow(fl: dict[str, Any], sim_result: dict[str, Any], qr: dict[tuple[int, int], float]) -> float:
    if "between" in fl:
        return qr.get((int(fl["between"][0]), int(fl["between"][1])), 0.0)
    if "net" in fl:
        i, j = int(fl["net"][0]), int(fl["net"][1])
        return abs(qr.get((i, j), 0.0) - qr.get((j, i), 0.0))
    if "opening" in fl:
        idx = int(fl["opening"]) - 1
        ops = sim_result.get("openings", [])
        return float(ops[idx]["m3h"]) if 0 <= idx < len(ops) else 0.0
    if "into" in fl:
        target = int(fl["into"])
        return sum(v for (_, dst), v in qr.items() if dst == target)
    if "sum_between" in fl:
        return sum(qr.get((int(p[0]), int(p[1])), 0.0) or qr.get((int(p[1]), int(p[0])), 0.0) for p in fl["sum_between"])
    return 0.0


def render_baqool_spec_pdf(
    spec: dict[str, Any],
    sim_result: dict[str, Any],
    out_pdf: str | Path,
    meta: dict[str, Any] | None = None,
) -> str:
    out_path = Path(out_pdf).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    W, H = PAGE_W, PAGE_H
    px_per_mm = W / A3_W_MM

    def mm_pt(xy: list[float] | tuple[float, float]) -> tuple[float, float]:
        return ((A3_W_MM * 0.5 + float(xy[0])) * px_per_mm, (A3_H_MM * 0.5 - float(xy[1])) * px_per_mm)

    p1 = _VectorPage()
    ov = spec.get("overlay") or {}
    proj = str(spec.get("project_name") or "BAQOOL SIM")
    unit_note = (ov.get("unit_note") or {}).get("text") or "※換気量のm³は1時間当たりを示す"
    _draw_vec_sheet_frame(p1, f"{ov.get('title_replace', 'シミュレーション結果')}  [{proj}]", unit_note)

    rooms_spec = list(spec.get("rooms") or [])
    room_at_by_no = {int(r["no"]): tuple(r["at"]) for r in rooms_spec if r.get("at")}
    floor_groups: dict[str, list[tuple[float, float]]] = {}
    for r in rooms_spec:
        if r.get("at"):
            floor_groups.setdefault(str(r.get("floor", "1F")), []).append(mm_pt(r["at"]))
    for fl, pts in floor_groups.items():
        pad = 92.0
        zx0, zy0 = max(44.0, min(p[0] for p in pts) - pad), max(108.0, min(p[1] for p in pts) - pad)
        zx1, zy1 = min(W - 44.0, max(p[0] for p in pts) + pad), min(H - 44.0, max(p[1] for p in pts) + pad)
        fcol = FLOOR_MARKER_RGB.get(fl, INK_TOKENS["mono_ink"])
        p1.rect(zx0, zy0, zx1, zy1, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.4, radius_px=8.0)
        p1.rect(zx0 + 12.0, zy0 + 10.0, zx0 + 58.0, zy0 + 36.0, fill_rgb=fcol, radius_px=4.0)
        p1.text(zx0 + 35.0, zy0 + 14.5, fl, 14.0, (255, 255, 255), bold=True, align="center")

    for pair in (spec.get("heat") or {}).get("pairs") or []:
        pa = room_at_by_no.get(int(pair["a"]))
        pb = room_at_by_no.get(int(pair["b"]))
        if pa and pb and math.hypot(pa[0] - pb[0], pa[1] - pb[1]) <= 65.0:
            p1.line(mm_pt(pa), mm_pt(pb), INK_TOKENS["mono_grid"], width_px=1.2)

    occ = _OccupancyTracker(W, H)
    for arr in ov.get("arrows") or []:
        cname = str(arr.get("color", "red"))
        col = ARROW_FILL_COLORS.get(cname, ARROW_FILL_COLORS["red"])
        pts = [mm_pt(p) for p in arr["points_jww"]] if arr.get("points_jww") else [mm_pt(arr["from_jww"]), mm_pt(arr["to_jww"])]
        if len(pts) >= 2:
            seg = p1.block_arrow(pts[0], pts[-1], col, shaft_px=float(arr.get("width", 2.0)) * 1.7)
            if seg:
                occ.arrows.append(seg)

    rooms_res = sim_result.get("rooms", [])
    temp_by_no = {int(r["no"]): r for r in rooms_res}
    for rm in rooms_spec:
        no = int(rm["no"])
        rr = temp_by_no.get(no)
        if not rr or not rm.get("at"):
            continue
        cx, cy = mm_pt(rm["at"])
        fl_s = str(rm.get("floor", "1F"))
        nm_s = str(rm.get("name", ""))
        tv = float(rr["temp"])
        bw_c, bh_c = p1.measure_room_thermal_card(no, nm_s, tv, None)
        lx, ly, _ = occ.place_clear(cx, cy, bw_c + 4.0, bh_c + 4.0, align="center")
        br = p1.room_thermal_card(lx, ly, no, fl_s, nm_s, tv, None)
        occ.rects.append(br)

    qr = _build_flow_matrix(sim_result)
    for fl in ov.get("flows") or []:
        if "at_jww" not in fl:
            continue
        val = _eval_flow(fl, sim_result, qr)
        if val < 1.0:
            continue
        txt = f"{int(math.floor(val + 0.5))}m³" if fl.get("fmt") == "int" else f"{val:.1f}m³"
        fx, fy = mm_pt(fl["at_jww"])
        cname = fl.get("color_name") or FLOW_KIND_COLOR.get(fl.get("kind", "warm"), "red")
        col = COLORS.get(cname, INK_TOKENS["bq_red"])
        tw_f, th_f = _measure_vec_text(txt, 13.5, bold=True)
        px_f, py_f, _ = occ.place_clear(fx, fy, tw_f + 10.0, th_f + 5.0, align="center")
        occ.rects.append(p1.text_tag(px_f, py_f, txt, 13.5, col, bold=True, border_rgb=col, border_w=1.8, pad_x=4.5, pad_y=2.0, radius_px=4.0))

    cond = (meta or {}).get("conditions_used") or spec.get("conditions") or {}
    heat_t = next((float(r["temp"]) for r in rooms_res if r.get("heated")), float(cond.get("heat_source_temp", 30.0)))
    load_kw = float(sim_result["heatingLoad"]) / 1000.0
    p1.text(52.0, H - 92.0, f"冬季暖房条件: 外気温 {float(sim_result['outdoorTemp']):g}°C  │  熱源室設定 {heat_t:g}°C  │  暖房負荷 {load_kw:.3f} kW", 17.0, INK_TOKENS["text_primary"], bold=True)

    p2 = _VectorPage()
    _draw_vec_sheet_frame(p2, f"室温確認・計算条件一覧  [{proj}]", f"外気温 {sim_result.get('outdoorTemp')}°C  │  暖房負荷 {load_kw:.3f} kW")
    y = 108.0
    p2.text(44.0, y, f"1. 室別シミュレーション結果 (冬季暖房 / 収束 {sim_result.get('passes')}パス)", 20.0, INK_TOKENS["text_primary"], bold=True)
    y += 36.0
    cols = [64.0, 164.0, 292.0, 604.0, 804.0, 1004.0]
    p2.rect(44.0, y, 1388.0, y + 36.0, fill_rgb=INK_TOKENS["raised"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.0)
    for cx0, htxt in zip(cols, ["No", "階", "室名", "暖房室温 (°C)", "区分", "負荷 (W)"]):
        p2.text(cx0, y + 9.0, htxt, 14.5, INK_TOKENS["text_primary"], bold=True)
    y += 36.0
    fmap = {int(r["no"]): str(r.get("floor", "")) for r in rooms_spec}
    for rr in rooms_res[:24]:
        no = int(rr["no"])
        heated = bool(rr.get("heated"))
        p2.rect(44.0, y, 1388.0, y + 32.0, fill_rgb=INK_TOKENS["raised_warm"] if heated else INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_grid"], width_px=1.0)
        for cx0, val in zip(cols, [str(no), fmap.get(no, ""), str(rr.get("name", "")), f"{float(rr['temp']):.2f}°C", "熱源室" if heated else "", f"{rr.get('load', '')}" if heated else ""]):
            p2.text(cx0, y + 7.0, val, 14.5, INK_TOKENS["bq_red"] if heated else INK_TOKENS["text_primary"], bold=True)
        y += 32.0

    rx0, rx1, ry = 1444.0, W - 44.0, 108.0
    p2.text(rx0, ry, "2. 主要換気・循環風量一覧", 20.0, INK_TOKENS["text_primary"], bold=True)
    ry += 36.0
    rcols = [rx0 + 18.0, rx0 + 96.0, rx0 + 448.0, rx0 + 976.0]
    p2.rect(rx0, ry, rx1, ry + 36.0, fill_rgb=INK_TOKENS["raised"], stroke_rgb=INK_TOKENS["mono_ink"], width_px=2.0)
    for cx0, htxt in zip(rcols, ["No", "開口・風路名", "流出元 → 流入先", "風量 (m³/h)"]):
        p2.text(cx0, ry + 9.0, htxt, 14.5, INK_TOKENS["text_primary"], bold=True)
    ry += 36.0
    for op_item in [o for o in (sim_result.get("openings") or []) if float(o.get("m3h", 0.0)) >= 0.5][:28]:
        p2.rect(rx0, ry, rx1, ry + 32.0, fill_rgb=INK_TOKENS["surface"], stroke_rgb=INK_TOKENS["mono_grid"], width_px=1.0)
        route = f"{op_item.get('from', '')}:{op_item.get('fromName', '')} → {op_item.get('to', '')}:{op_item.get('toName', '')}"
        for ci, (cx0, val) in enumerate(zip(rcols, [str(op_item.get("index", "")), str(op_item.get("name", "")), route, f"{float(op_item.get('m3h', 0.0)):.1f} m³/h"])):
            p2.text(cx0, ry + 7.0, val, 14.5, INK_TOKENS["bq_blue"] if ci == 3 else INK_TOKENS["text_primary"], bold=True)
        ry += 32.0

    _write_vector_pdf(out_path, [p1, p2])
    return str(out_path)


def generate_pdf_report(
    pdf_path: str,
    building_ir: dict[str, Any],
    uvalue_res: dict[str, Any],
    model: BuildingModel,
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    recs: dict[str, Any],
    stage: str,
    review_gate: dict[str, Any],
    input_gate: dict[str, Any] | None = None,
    plot_plan: dict[str, Any] | None = None,
) -> str:
    """Write 3-page Monoline-Bold pure-vector official BAQOOL `SIM結果.pdf` and return resolved path."""
    out = Path(pdf_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    _generate_twotrack_vector_pdf(
        out, building_ir, uvalue_res, model, winter_res, summer_res, recs, stage, review_gate,
        input_gate=input_gate, plot_plan=plot_plan,
    )
    return str(out)
