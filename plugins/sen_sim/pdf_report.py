"""Official BAQOOL `SIM結果.pdf` Vector-Overlay & `室温確認` Report Generator.

Generates A3 Landscape PDF reports (`2976 x 2105` px @ 180 DPI via Pillow + NFC-normalized
CJK font discovery, or pure-Python `%PDF-1.4` fallback) following the official BAQOOL
`シミュレーション結果` drawing standard:
- Page 1: White A3 architectural sheet (`シミュレーション結果`), zoomed floor viewports with
          real JWW/JWC CAD vector linework (`cadBackdrops`) when provided, floor-colored circled
          room markers (`B`=red, `1F`=blue, `2F`=green), red-framed heat-source badge (`赤枠=熱源室`),
          7-vertex filled block airflow arrows (`warm`=red, `cool/return/supply`=blue,
          `underfloor`=green, `exhaust`=black) with `m3` labels, BAQOOL condition/load summary,
          blue-framed disclaimer box, and red-framed `【考察と注意事項】` box.
- Page 2: Crisp white architectural engineering appendix: Envelope `UA` / `etaAC` / Grade,
          Individual Sash U-value Audit, `室温確認` Winter + Summer 2.5D table, and
          `床ガラリ` Option A/B/C vs Near-Door comparison.

Also provides `render_baqool_spec_pdf(...)` for rendering BAQOOL `house_spec.json` +
`sim_result.json` cases directly in the official A3 `SIM結果.pdf` layout.
"""
from __future__ import annotations

import math
import os
import unicodedata
from pathlib import Path
from typing import Any

from .physics import BuildingModel

A3_W_MM = 420.0
A3_H_MM = 297.0
DPI = 180.0
PAGE_W = int(round(A3_W_MM / 25.4 * DPI))  # 2976
PAGE_H = int(round(A3_H_MM / 25.4 * DPI))  # 2105

DISCLAIMER_LINES = [
    "※このシミュレーション結果は、",
    "　「BAQOOL」システムを事前に",
    "　検証するためのものであり、",
    "　数値を保証するものではありません。",
]

COLORS: dict[str, tuple[int, int, int]] = {
    "black": (20, 20, 22),
    "red": (209, 20, 20),
    "blue": (10, 77, 204),
    "green": (0, 166, 31),
    "gray": (95, 102, 114),
    "slate": (46, 62, 86),
    "white": (255, 255, 255),
}

ARROW_FILL_COLORS: dict[str, tuple[int, int, int]] = {
    "red": (245, 12, 12),
    "blue": (36, 68, 250),
    "green": (0, 184, 0),
    "black": (34, 34, 38),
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
    "B": COLORS["red"],
    "FND": COLORS["red"],
    "1F": COLORS["blue"],
    "2F": COLORS["green"],
    "3F": (132, 42, 178),
}

# Softened architectural Jw_cad pen palette for CAD background linework
JWW_CAD_RGB: dict[int, tuple[int, int, int]] = {
    1: (125, 175, 195),   # cyan/grid
    2: (72, 78, 86),      # primary architectural lines
    3: (100, 165, 115),   # green
    4: (165, 152, 92),    # ochre
    5: (172, 110, 172),   # magenta
    6: (105, 132, 205),   # blue
    7: (150, 154, 160),   # light gray
    8: (205, 108, 108),   # red
    101: (72, 78, 86),
    102: (205, 108, 108),
    103: (100, 165, 115),
    104: (105, 132, 205),
    117: (95, 168, 112),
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
        .replace("㎡", "m²")
        .replace("✕", "×")
        .replace("·", "・")
    )


def _text_size(draw, text: str, font) -> tuple[int, int]:
    bb = draw.textbbox((0, 0), text, font=font)
    return (max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1]))


def _temp_tint(t_c: float, t_min: float, t_max: float) -> tuple[int, int, int]:
    if t_max <= t_min:
        return (220, 236, 248)
    u = max(0.0, min(1.0, (t_c - t_min) / (t_max - t_min)))
    stops = [
        (0.00, (120, 172, 238)),
        (0.35, (152, 218, 232)),
        (0.60, (186, 235, 192)),
        (0.82, (250, 220, 148)),
        (1.00, (242, 152, 134)),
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
    """Tracks placed rectangles & arrow segments to prevent label-on-arrow / label-on-label overlaps."""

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
        radii: tuple[float, ...] = (0.0, 14.0, 26.0, 40.0, 56.0, 74.0),
    ) -> tuple[float, float, tuple[float, float, float, float]]:
        bx0, by0, bx1, by1 = bounds or (18.0, 18.0, self.w - 18.0, self.h - 18.0)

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
            degs = (0,) if r == 0.0 else range(0, 360, 30)
            for deg in degs:
                rad = math.radians(deg)
                cx = ax + r * math.cos(rad)
                cy = ay + r * math.sin(rad)
                rect = make_rect(cx, cy)
                cost = 0.8 * r
                if rect[0] < bx0 or rect[1] < by0 or rect[2] > bx1 or rect[3] > by1:
                    cost += 100000.0
                if self._rect_hits_arrow(rect):
                    cost += 50000.0
                if any(self._intersects(rect, pr, pad=3.0) for pr in self.rects):
                    cost += 20000.0
                if any(self._intersects(rect, cr, pad=1.0) for cr in self.cad_rects):
                    cost += 1200.0
                if cost < best_cost:
                    best_cost = cost
                    best_xy = (cx, cy)
                    best_r = rect
                    if r == 0.0 and cost < 10.0:
                        return best_xy[0], best_xy[1], best_r
        return best_xy[0], best_xy[1], best_r


def _draw_office_block_arrow(
    draw,
    p0: tuple[float, float],
    p1: tuple[float, float],
    fill_rgb: tuple[int, int, int],
    *,
    shaft_px: float = 4.5,
    head_len_px: float = 17.0,
    head_w_px: float = 12.0,
) -> tuple[tuple[float, float], tuple[float, float], float] | None:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    seg_len = math.hypot(dx, dy)
    if seg_len < 6.0:
        return None
    ux, uy = dx / seg_len, dy / seg_len
    nx, ny = -uy, ux
    sw = max(2.2, min(shaft_px, seg_len * 0.22))
    hw = max(sw * 2.1, head_w_px * 0.62)
    hl = min(max(head_len_px * 0.95, hw * 1.45), seg_len * 0.55)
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
    draw.polygon(poly, fill=fill_rgb, outline=(0, 0, 0), width=1)
    return (p0, p1, hw + 4.5)


def _draw_circled_room_marker(
    draw,
    cx: float,
    cy: float,
    no: int,
    floor: str,
    font_small,
    radius: float = 14.0,
) -> tuple[float, float, float, float]:
    col = FLOOR_MARKER_RGB.get(floor, COLORS["black"])
    draw.ellipse([(cx - radius, cy - radius), (cx + radius, cy + radius)], fill=(255, 255, 255), outline=col, width=3)
    lbl = str(no)
    tw, th = _text_size(draw, lbl, font_small)
    draw.text((cx - tw * 0.5, cy - th * 0.55), lbl, fill=col, font=font_small)
    return (cx - radius, cy - radius, cx + radius, cy + radius)


def _draw_text_badge(
    draw,
    cx: float,
    cy: float,
    text: str,
    font,
    text_rgb: tuple[int, int, int],
    *,
    align: str = "center",
    border_rgb: tuple[int, int, int] | None = None,
    pad_x: int = 5,
    pad_y: int = 3,
) -> tuple[float, float, float, float]:
    txt = _safe_text(text)
    tw, th = _text_size(draw, txt, font)
    if align == "left":
        x0 = cx
    elif align == "right":
        x0 = cx - tw - 2 * pad_x
    else:
        x0 = cx - tw * 0.5 - pad_x
    y0 = cy - th * 0.5 - pad_y
    x1 = x0 + tw + 2 * pad_x
    y1 = y0 + th + 2 * pad_y
    draw.rectangle([(x0, y0), (x1, y1)], fill=(255, 255, 255), outline=border_rgb, width=2 if border_rgb else 0)
    draw.text((x0 + pad_x, y0 + pad_y - 1), txt, fill=text_rgb, font=font)
    return (x0, y0, x1, y1)


def _draw_disclaimer_box(draw, x0: float, y0: float, font, *, w: float | None = None) -> tuple[float, float, float, float]:
    widths = [_text_size(draw, _safe_text(ln), font)[0] for ln in DISCLAIMER_LINES]
    _, th = _text_size(draw, _safe_text(DISCLAIMER_LINES[0]), font)
    lead = int(th * 1.38)
    box_w = w or (max(widths) + 28)
    box_h = len(DISCLAIMER_LINES) * lead + 18
    rect = (x0, y0, x0 + box_w, y0 + box_h)
    draw.rectangle([(rect[0], rect[1]), (rect[2], rect[3])], fill=(255, 255, 255), outline=COLORS["blue"], width=2)
    cy = y0 + 9
    for ln in DISCLAIMER_LINES:
        draw.text((x0 + 13, cy), _safe_text(ln), fill=COLORS["black"], font=font)
        cy += lead
    return rect


def _draw_notes_box(
    draw,
    x0: float,
    y0: float,
    w: float,
    h: float,
    title: str,
    lines: list[str],
    font_title,
    font_body,
    *,
    columns: int = 1,
    split_index: int | None = None,
) -> tuple[float, float, float, float]:
    rect = (x0, y0, x0 + w, y0 + h)
    draw.rectangle([(rect[0], rect[1]), (rect[2], rect[3])], fill=(255, 255, 255), outline=COLORS["red"], width=2)
    draw.text((x0 + 12, y0 + 8), _safe_text(title), fill=COLORS["red"], font=font_title)
    _, th_t = _text_size(draw, _safe_text(title), font_title)
    _, th_b = _text_size(draw, "あ", font_body)
    lead = int(th_b * 1.38)
    y_start = y0 + th_t + 16
    if columns == 2 and len(lines) > 1:
        sp = split_index if split_index is not None else (len(lines) + 1) // 2
        col_w = (w - 28) * 0.5
        for ci, chunk in enumerate((lines[:sp], lines[sp:])):
            cx = x0 + 12 + ci * (col_w + 8)
            cy = y_start
            for ln in chunk:
                if cy + th_b > y0 + h - 6:
                    break
                draw.text((cx, cy), _safe_text(ln), fill=COLORS["red"], font=font_body)
                cy += lead
    else:
        cy = y_start
        for ln in lines:
            if cy + th_b > y0 + h - 6:
                break
            draw.text((x0 + 12, cy), _safe_text(ln), fill=COLORS["red"], font=font_body)
            cy += lead
    return rect


def _draw_cad_backdrop_in_viewport(
    draw,
    backdrop: dict[str, Any],
    story_meta: dict[str, Any],
    map_pt,
    clip_mm: tuple[float, float, float, float],
    occ: _OccupancyTracker,
    font_cad,
) -> None:
    """Render actual JWW/JWC architectural linework, arcs, and dimension texts into a viewport."""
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
            # Subtle dashed grid/hidden lines
            lx, ly = p1[0] - p0[0], p1[1] - p0[1]
            L = math.hypot(lx, ly)
            if L > 12.0:
                step = 10.0
                steps = min(80, int(L / step))
                for k in range(0, steps, 2):
                    t0, t1 = k / steps, min(1.0, (k + 1) / steps)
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
        start = float(arc[3])
        sweep = float(arc[4])
        rgb = JWW_CAD_RGB.get(int(arc[5]), (120, 128, 138))
        steps = max(6, min(28, int(abs(sweep) / (math.pi / 12)) + 1))
        pts = [map_pt((bc[0] + r_b * math.cos(start + sweep * k / steps), bc[1] + r_b * math.sin(start + sweep * k / steps))) for k in range(steps + 1)]
        draw.line(pts, fill=rgb, width=1)

    for t in backdrop.get("texts") or []:
        if len(t) < 6:
            continue
        bt = to_bld(float(t[0]), float(t[1]))
        if bt[0] < cx0 or bt[0] > cx1 or bt[1] < cy0 or bt[1] > cy1:
            continue
        txt = _safe_text(str(t[5]))
        if not txt or len(txt) > 36:
            continue
        px, py = map_pt(bt)
        draw.text((px, py - 8), txt, fill=(102, 108, 118), font=font_cad)
        tw, th = _text_size(draw, txt, font_cad)
        occ.cad_rects.append((px, py - 8, px + tw, py - 8 + th))


def _draw_a3_sheet_frame(draw, w: int, h: int, title: str, right_note: str, f_title, f_sub) -> None:
    """Draw official BAQOOL crisp white A3 landscape architectural sheet border & title bar."""
    m = 36
    draw.rectangle([(m, m), (w - m, h - m)], outline=(32, 42, 56), width=3)
    draw.rectangle([(m + 6, m + 6), (w - m - 6, h - m - 6)], outline=(120, 132, 148), width=1)
    bar_h = 68
    draw.line([(m + 6, m + 6 + bar_h), (w - m - 6, m + 6 + bar_h)], fill=(32, 42, 56), width=2)
    draw.text((m + 24, m + 19), _safe_text(title), fill=COLORS["black"], font=f_title)
    if right_note:
        rn = _safe_text(right_note)
        rw, _ = _text_size(draw, rn, f_sub)
        draw.text((w - m - 24 - rw, m + 28), rn, fill=COLORS["slate"], font=f_sub)


def _auto_build_notes_lines(
    uvalue_res: dict[str, Any],
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    recs: dict[str, Any],
    review_gate: dict[str, Any],
) -> list[str]:
    lines: list[str] = []
    t_hab = float((review_gate.get("targets") or {}).get("habitableMinC", 23.0))
    if review_gate.get("requiresDesignerReview"):
        for r in review_gate.get("reasons") or []:
            lines.append(f"1）要設計確認: {r}")
    else:
        lines.append(f"1）冬季居室 >= {t_hab:.1f}℃、居室間温度差 <= 3.5℃の目標を満たしています。")

    g = (winter_res or {}).get("heatSourceGuidance")
    if g:
        lines.append(
            f"2）必要熱源提案: 設定 {g.get('requiredHeatSourceTempC')}℃ / 負荷 {float(g.get('heatingLoadW', 0))/1000.0:.2f}kW ({g.get('suggestedAcCapacity')}) で{t_hab:.0f}℃達成可。"
        )
    elif winter_res:
        uf = winter_res.get("underfloorTempC")
        cold = [r["name"] for r in winter_res.get("rooms", []) if r.get("zoneKind") == "habitable" and float(r.get("coreLowerTempC", 99)) < t_hab]
        if cold:
            lines.append(f"2）{t_hab:.0f}℃未満の居室: {', '.join(cold[:4])}（推奨床ガラリA案または放熱調整を検討）")
        elif uf is not None:
            lines.append(f"2）床下平均温度は {uf:.1f}℃、暖房負荷は {float(winter_res.get('totalLoadW', 0))/1000.0:.2f}kW です。")

    fnd_c = uvalue_res.get("foundationComparison") or {}
    chases = (winter_res or {}).get("chaseAudit") or []
    if fnd_c:
        pass_cnt = sum(1 for c in chases if c.get("pass008"))
        lines.append(
            f"3）基礎式: 基礎{fnd_c.get('selectedMethod', 'A')} (B/A差 {fnd_c.get('diffPctBvsA', 0):+.1f}%) | 風道0.08㎡判定: {pass_cnt}/{len(chases)}合格。"
        )
    elif recs.get("rooms"):
        r0 = recs["rooms"][0]
        dv = (r0.get("avoidNearDoor") or {}).get("deltaVsOptionA") or {}
        if dv:
            lines.append(f"3）{r0['roomName']} 床ガラリA案は出入口近傍比で水平最小 {dv.get('perimeterTempC', 0):+.2f}℃ 改善。")

    if summer_res:
        lines.append(f"4）夏季冷房最大居住域温度: {summer_res.get('habitableMaxCoreC', '-')}℃（床下冷房結露ガード有効）。")

    u_ac = (winter_res or {}).get("upperCoolingAcAudit") or (summer_res or {}).get("upperCoolingAcAudit") or {}
    m_ac = u_ac.get("mainCoolingAc")
    if m_ac:
        st_m = m_ac.get("story", "2F")
        rm_m = m_ac.get("roomName") or "-"
        kw_m = m_ac.get("ratedCoolingKw") or "-"
        th_m = float(m_ac.get("unobstructedBlowMm") or 0.0) / 1000.0
        tag_m = "検出" if m_ac.get("detected") else "推奨仮設定"
        mod_s = f" {m_ac['modelCode']}" if m_ac.get("modelCode") else ""
        aux_s = ""
        a_ac = u_ac.get("auxCoolingAc1F")
        if a_ac and a_ac.get("detected"):
            aux_s = f" + 1F {a_ac.get('roomName', 'LDK')} サブAC({a_ac.get('ratedCoolingKw', 2.2)}kW)"
        ok_s = "OK" if (m_ac.get("blowClearanceOk") and m_ac.get("placementGrade") != "warning_closed_room") else "要確認"
        lines.append(f"5）上階冷房AC({tag_m}): {st_m} {rm_m}{mod_s} {kw_m}kW・吹出{th_m:.1f}m({ok_s}){aux_s}。")
    return lines[:6]


def _generate_pil_pdf(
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
) -> None:
    from PIL import Image, ImageDraw

    W, H = PAGE_W, PAGE_H
    f_title = _find_font(38, bold=True)
    f_h2 = _find_font(25, bold=True)
    f_bold = _find_font(21, bold=True)
    f_body = _find_font(20, bold=False)
    f_small = _find_font(17, bold=False)
    f_cad = _find_font(13, bold=False)

    fname = building_ir.get("fileName") or "drawing.jww"
    ua = uvalue_res.get("uaValueWM2K", 0.0)
    eta = uvalue_res.get("etaAC", 0.0)
    grade = uvalue_res.get("insulationGrade", "-")
    city = uvalue_res.get("city", "東京")

    # =========================================================================
    # PAGE 1: Official BAQOOL `シミュレーション結果` Sheet (White Architectural Canvas)
    # =========================================================================
    p1 = Image.new("RGB", (W, H), (255, 255, 255))
    d1 = ImageDraw.Draw(p1)
    gate_tag = "確認:PASS" if review_gate.get("passed") else "要設計確認"
    right_hdr = f"{fname}  |  {city}(R{uvalue_res.get('region', 6)}) UA={ua}({grade}) ηAC={eta}%  |  {gate_tag}  |  ※換気量のm3は1時間当たりを示す"
    _draw_a3_sheet_frame(d1, W, H, "シミュレーション結果", right_hdr, f_title, f_small)
    if input_gate and input_gate.get("mode") == "preview" and input_gate.get("watermark"):
        _draw_text_badge(d1, 560, 74, "PREVIEW (未確認図面・仮計算)", f_small, COLORS["red"], align="left", border_rgb=COLORS["red"], pad_x=10, pad_y=4)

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

    primary_sim = winter_res or summer_res or {"mode": "heating", "rooms": [], "flows": []}
    sim_by_ref = {r["ref"]: r for r in primary_sim.get("rooms", [])}
    recs_by_ref = {r["roomRef"]: r for r in recs.get("rooms", [])}
    t_min, t_max = (15.0, 26.0) if primary_sim.get("mode") == "heating" else (24.0, 31.0)

    crawl_blocks = list((winter_res or {}).get("crawlspaceBlocks") or [])
    hashira_room_geom = dict((winter_res or {}).get("hashiraRoomGeom") or {})
    excluded_genkan_polys = list((winter_res or {}).get("excludedGenkanPolys") or [])
    global_no = {str(k): int(v) for k, v in ((winter_res or {}).get("globalNoByRef") or {}).items()}
    raw_res = (winter_res or {}).get("baqoolRawResult") or {}
    raw_temp_by_no = {int(r["no"]): float(r["temp"]) for r in (raw_res.get("rooms") or [])}
    raw_openings = list(raw_res.get("openings") or [])
    has_crawl_panel = bool(crawl_blocks)
    is_two_story_pdf = len(stories_order) >= 2

    occ = _OccupancyTracker(W, H)

    margin_x = 58
    vp_top = 122
    panel_gap = 28

    if has_crawl_panel and is_two_story_pdf:
        # Official 2-story BAQOOL layout (matches koseki/SIM結果.pdf):
        # Top row: 1階区割図 (left) | 2階区割図 (right)
        # Bottom row: 床下区割図 (left) | Conditions + Disclaimer + 【考察と注意事項】 (right)
        top_h = int((H - vp_top - 64) * 0.56)
        bot_top = vp_top + top_h + 22
        bot_h = H - bot_top - 52
        panel_w = (W - 2 * margin_x - panel_gap) // 2
        panel_rects = {
            stories_order[0]: (margin_x, vp_top, panel_w, top_h),
            stories_order[1]: (margin_x + panel_w + panel_gap, vp_top, panel_w, top_h),
            "B": (margin_x, bot_top, panel_w, bot_h),
        }
    elif has_crawl_panel and not is_two_story_pdf:
        # Official 1-story 平屋 BAQOOL layout (matches shinkawa/sai SIM結果.pdf):
        # Main row: 1階区割図 (left) | 床下区割図 (right)
        # Bottom band: Conditions + Disclaimer + 【考察と注意事項】
        main_h = H - vp_top - 298
        panel_w = (W - 2 * margin_x - panel_gap) // 2
        panel_rects = {
            stories_order[0]: (margin_x, vp_top, panel_w, main_h),
            "B": (margin_x + panel_w + panel_gap, vp_top, panel_w, main_h),
        }
    else:
        vp_bottom = H - 310
        panel_count = min(len(stories_order), 2)
        panel_w = (W - 2 * margin_x - panel_gap * max(panel_count - 1, 0)) // max(panel_count, 1)
        panel_h = vp_bottom - vp_top
        panel_rects = {
            sid: (margin_x + pi * (panel_w + panel_gap), vp_top, panel_w, panel_h)
            for pi, sid in enumerate(stories_order[:2])
        }

    # Global sequential block numbering: ①..k (床下), k+1..m (1F), m+1..N (2F)
    r_idx_map = {r.ref: global_no.get(r.ref, i + 1 + len(crawl_blocks)) for i, r in enumerate(model.rooms)}

    # Draw subtle room temperature tint layer cleanly via RGBA alpha blend so CAD stays crisp
    tint_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(tint_layer)

    vp_data: list[dict[str, Any]] = []
    for sid in stories_order[:2]:
        if sid not in panel_rects:
            continue
        px0, py0, pw_cur, ph_cur = panel_rects[sid]
        s_rooms = [r for r in model.rooms if r.story == sid]
        if not s_rooms:
            continue

        bx0 = min(r.bbox_mm[0] for r in s_rooms) - 900.0
        by0 = min(r.bbox_mm[1] for r in s_rooms) - 900.0
        bx1 = max(r.bbox_mm[2] for r in s_rooms) + 900.0
        by1 = max(r.bbox_mm[3] for r in s_rooms) + 900.0
        cw = pw_cur - 76
        ch = ph_cur - 90
        scale = min(cw / max(bx1 - bx0, 1.0), ch / max(by1 - by0, 1.0))
        ox = px0 + 38 + (cw - (bx1 - bx0) * scale) * 0.5
        oy = py0 + 58 + (ch - (by1 - by0) * scale) * 0.5

        def make_mapper(ox_=ox, oy_=oy, bx0_=bx0, by1_=by1, sc_=scale):
            return lambda pt: (ox_ + (float(pt[0]) - bx0_) * sc_, oy_ + (by1_ - float(pt[1])) * sc_)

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

        map_pt = make_mapper()
        for r in s_rooms:
            sr = sim_by_ref.get(r.ref, {})
            tc = float(sr.get("macroTempC", sr.get("coreLowerTempC", 21.0)))
            tint = _temp_tint(tc, t_min, t_max)
            for pr in _room_render_polys(r):
                pts_px = [map_pt(p) for p in pr]
                tdraw.polygon(pts_px, fill=(*tint, 40))

        vp_data.append({
            "sid": sid,
            "px0": px0,
            "py0": py0,
            "pw": pw_cur,
            "ph": ph_cur,
            "map_pt": map_pt,
            "clip_mm": (bx0 - 200.0, by0 - 200.0, bx1 + 200.0, by1 + 200.0),
            "rooms": s_rooms,
        })

    p1 = Image.alpha_composite(p1.convert("RGBA"), tint_layer).convert("RGB")
    d1 = ImageDraw.Draw(p1)

    for vp in vp_data:
        sid = vp["sid"]
        px0, py0, pw_cur, ph_cur = vp["px0"], vp["py0"], vp["pw"], vp["ph"]
        map_pt = vp["map_pt"]
        s_rooms: list[Any] = vp["rooms"]

        d1.rectangle([(px0, py0), (px0 + pw_cur, py0 + ph_cur)], outline=(140, 152, 168), width=2)
        d1.rectangle([(px0, py0), (px0 + pw_cur, py0 + 42)], fill=(242, 246, 251), outline=(140, 152, 168), width=1)
        d1.text((px0 + 18, py0 + 8), _safe_text(f"{sid} 区割図・温度・換気風量分布 (1:{int(round((asm_stories.get(sid) or {}).get('scale') or 100))})"), fill=COLORS["black"], font=f_h2)

        st_meta = asm_stories.get(sid) or {}
        src_base = os.path.basename(str(st_meta.get("sourceFile") or fname))
        backdrop = backdrops_by_file.get(src_base) or (next(iter(backdrops_by_file.values()), None))
        if backdrop and (backdrop.get("lines") or backdrop.get("arcs")):
            _draw_cad_backdrop_in_viewport(d1, backdrop, st_meta, map_pt, vp["clip_mm"], occ, f_cad)
        else:
            for r in s_rooms:
                if len(r.polygon_mm) >= 3:
                    polys_fb = [r.polygon_mm]
                elif getattr(r, "sub_polygons_mm", None):
                    polys_fb = [p for p in r.sub_polygons_mm if len(p) >= 3]
                else:
                    sbs = getattr(r, "sub_bboxes_mm", None) or [r.bbox_mm]
                    polys_fb = [[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]] for b in sbs]
                for pf in polys_fb:
                    d1.polygon([map_pt(p) for p in pf], outline=(52, 62, 76), width=3)
                if r.has_exterior:
                    wx, wy = map_pt(r.window_pt_mm)
                    d1.rectangle([(wx - 18, wy - 4), (wx + 18, wy + 4)], fill=(220, 244, 255), outline=(14, 124, 188), width=2)

        # Draw bold opaque 柱芯 block-division borders on top of CAD underlay (matches legend: 1F=blue, 2F=green)
        blk_col = COLORS["blue"] if sid == "1F" else (COLORS["green"] if sid == "2F" else COLORS["slate"])
        for r in s_rooms:
            for pr in _room_render_polys(r):
                pts_px = [map_pt(p) for p in pr]
                if len(pts_px) >= 3:
                    d1.line(pts_px + [pts_px[0]], fill=blk_col, width=6, joint="curve")

        # Office-style subtle grey ghost 1F room numbers inside 2F panel (verify 1F<->2F overlap at a glance!)
        if sid == "2F":
            s1_ghost = [r for r in model.rooms if r.story == stories_order[0]]
            vp_inner = (px0 + 24.0, py0 + 54.0, px0 + pw_cur - 24.0, py0 + ph_cur - 24.0)
            for r1g in s1_ghost:
                gno = r_idx_map.get(r1g.ref)
                if gno is None:
                    continue
                gx, gy = map_pt(_room_label_cen(r1g))
                if vp_inner[0] <= gx <= vp_inner[2] and vp_inner[1] <= gy <= vp_inner[3]:
                    d1.ellipse([(gx - 11.5, gy - 11.5), (gx + 11.5, gy + 11.5)], outline=(170, 178, 190), width=1)
                    gtxt = str(gno)
                    gw, gh = _text_size(d1, gtxt, f_cad)
                    d1.text((gx - gw * 0.5, gy - gh * 0.55), gtxt, fill=(158, 166, 178), font=f_cad)

        for r in s_rooms:
            rec = recs_by_ref.get(r.ref)
            if rec and rec.get("options"):
                opt_a = rec["options"][0]
                gx, gy = map_pt(opt_a["xy"])
                d1.rectangle([(gx - 15, gy - 7), (gx + 15, gy + 7)], fill=(255, 232, 232), outline=COLORS["red"], width=2)
                occ.rects.append((gx - 15, gy - 7, gx + 15, gy + 7))

        # Draw empirically detected upper/wall-mounted cooling AC markers (2F main AC / 1F aux or bungalow AC)
        upper_ac_info = (winter_res or {}).get("upperCoolingAcAudit") or (summer_res or {}).get("upperCoolingAcAudit") or {}
        for u_key in ("mainCoolingAc", "auxCoolingAc1F"):
            u_item = upper_ac_info.get(u_key)
            if not u_item or not u_item.get("detected") or u_item.get("story") != sid or not u_item.get("xy"):
                continue
            ax_px, ay_px = map_pt(u_item["xy"])
            if not (px0 + 14 <= ax_px <= px0 + pw_cur - 14 and py0 + 48 <= ay_px <= py0 + ph_cur - 14):
                continue
            wside = str(u_item.get("wallSide") or "N")
            bdir = str(u_item.get("blowDir") or "S")
            # Indoor AC box oriented parallel to mounting wall
            bw_px, bh_px = (22, 8) if wside in ("N", "S") else (8, 22)
            ac_col = (0, 102, 204)
            d1.rectangle([(ax_px - bw_px, ay_px - bh_px), (ax_px + bw_px, ay_px + bh_px)], fill=(216, 238, 255), outline=ac_col, width=3)
            occ.rects.append((ax_px - bw_px, ay_px - bh_px, ax_px + bw_px, ay_px + bh_px))
            # Blow-direction blue indicator arrow from unit face
            bvec = {"N": (0, -22), "S": (0, 22), "E": (22, 0), "W": (-22, 0)}.get(bdir, (0, 22))
            _draw_office_block_arrow(d1, (ax_px, ay_px), (ax_px + bvec[0], ay_px + bvec[1]), ac_col, shaft_px=2.2, head_len_px=8.0, head_w_px=6.5)
            ac_tag = f"冷房AC {u_item.get('ratedCoolingKw', 2.8)}kW" if u_key == "mainCoolingAc" else f"サブAC {u_item.get('ratedCoolingKw', 2.2)}kW"
            tw_a, th_a = _text_size(d1, _safe_text(ac_tag), f_cad)
            vp_b_ac = (px0 + 12.0, py0 + 50.0, px0 + pw_cur - 12.0, py0 + ph_cur - 12.0)
            lx_a, ly_a, _ = occ.place_clear(ax_px, ay_px - bh_px - th_a * 0.6 - 6.0, tw_a + 10, th_a + 6, align="center", bounds=vp_b_ac)
            a_rect = _draw_text_badge(d1, lx_a, ly_a, ac_tag, f_cad, ac_col, align="center", border_rgb=ac_col, pad_x=4, pad_y=2)
            occ.rects.append(a_rect)

        r_by_ref = {r.ref: r for r in s_rooms}
        flow_labels_pending: list[tuple[float, float, str, tuple[int, int, int]]] = []
        for fl in primary_sim.get("flows", []):
            if float(fl.get("m3h", 0.0)) < 1.0:
                continue
            ra = r_by_ref.get(fl["from"])
            rb = r_by_ref.get(fl["to"])
            if ra and rb:
                pa = map_pt(ra.centroid_mm)
                pb = map_pt(rb.centroid_mm)
                dx, dy = pb[0] - pa[0], pb[1] - pa[1]
                L = math.hypot(dx, dy)
                if L < 24.0:
                    continue
                p0 = (pa[0] + 0.25 * dx, pa[1] + 0.25 * dy)
                p1_pt = (pa[0] + 0.75 * dx, pa[1] + 0.75 * dy)
                ta = float((sim_by_ref.get(ra.ref) or {}).get("macroTempC", 20.0))
                tb = float((sim_by_ref.get(rb.ref) or {}).get("macroTempC", 20.0))
                col = ARROW_FILL_COLORS["red"] if ta >= tb else ARROW_FILL_COLORS["blue"]
                seg = _draw_office_block_arrow(d1, p0, p1_pt, col, shaft_px=3.5, head_len_px=13.0, head_w_px=9.5)
                if seg:
                    occ.arrows.append(seg)
                    flow_labels_pending.append(((p0[0] + p1_pt[0]) * 0.5, (p0[1] + p1_pt[1]) * 0.5, f"{fl['m3h']:.0f}m³", col))

        vp_bounds = (px0 + 12.0, py0 + 50.0, px0 + pw_cur - 12.0, py0 + ph_cur - 12.0)
        for r in s_rooms:
            no = r_idx_map.get(r.ref, 1)
            cx, cy = map_pt(_room_label_cen(r))
            m_rect = _draw_circled_room_marker(d1, cx, cy - 16.0, no, r.story, f_small, radius=13.5)
            occ.rects.append(m_rect)

        for r in s_rooms:
            sr = sim_by_ref.get(r.ref, {})
            t_mac = float(sr.get("macroTempC", sr.get("coreLowerTempC", 20.0)))
            t_perim = float(sr.get("perimeterTempC", t_mac))
            cx, cy = map_pt(_room_label_cen(r))
            cold_warn = r.zone_kind == "habitable" and primary_sim.get("mode") == "heating" and t_mac < 20.0
            t_col = COLORS["red"] if cold_warn else COLORS["black"]
            border_c = COLORS["red"] if cold_warn else None
            label = f"{r.name} {t_mac:.1f}℃"
            tw, th = _text_size(d1, _safe_text(label), f_bold)
            lx, ly, _ = occ.place_clear(cx, cy + 16.0, tw + 12, th + 8, align="center", bounds=vp_bounds)
            b_rect = _draw_text_badge(d1, lx, ly, label, f_bold, t_col, align="center", border_rgb=border_c, pad_x=6, pad_y=3)
            occ.rects.append(b_rect)
            sub_lbl = f"(最小 {t_perim:.1f}℃)"
            sw, sh = _text_size(d1, _safe_text(sub_lbl), f_cad)
            sx, sy, s_rect = occ.place_clear(lx, b_rect[3] + sh * 0.5 + 4.0, sw + 8, sh + 4, align="center", bounds=vp_bounds, radii=(0.0, 12.0, 22.0))
            if not any(occ._intersects(s_rect, pr, pad=1.0) for pr in occ.rects):
                _draw_text_badge(d1, sx, sy, sub_lbl, f_cad, COLORS["slate"], align="center", pad_x=4, pad_y=2)
                occ.rects.append(s_rect)

        for fx, fy, ftxt, fcol in flow_labels_pending:
            tw, th = _text_size(d1, _safe_text(ftxt), f_small)
            px_l, py_l, _ = occ.place_clear(fx, fy, tw + 10, th + 6, align="center", bounds=vp_bounds)
            f_rect = _draw_text_badge(d1, px_l, py_l, ftxt, f_small, fcol, align="center", pad_x=4, pad_y=2)
            occ.rects.append(f_rect)

    # Render dedicated `床下区割図` Panel (①=給気室 blue, ②=熱源室 red, ③..k=床下)
    if has_crawl_panel and "B" in panel_rects:
        bx0_p, by0_p, bpw, bph = panel_rects["B"]
        d1.rectangle([(bx0_p, by0_p), (bx0_p + bpw, by0_p + bph)], outline=(140, 152, 168), width=2)
        d1.rectangle([(bx0_p, by0_p), (bx0_p + bpw, by0_p + 42)], fill=(242, 246, 251), outline=(140, 152, 168), width=1)
        d1.text((bx0_p + 18, by0_p + 8), _safe_text(f"床下区割図 (①給気室 / ②熱源室 / ③〜{len(crawl_blocks)}床下)"), fill=COLORS["black"], font=f_h2)

        s1_rooms = [r for r in model.rooms if r.story == stories_order[0]]
        f1_env_tight = (
            min(r.bbox_mm[0] for r in s1_rooms) - 350.0,
            min(r.bbox_mm[1] for r in s1_rooms) - 350.0,
            max(r.bbox_mm[2] for r in s1_rooms) + 350.0,
            max(r.bbox_mm[3] for r in s1_rooms) + 350.0,
        ) if s1_rooms else None
        in_env_bbs = [r.bbox_mm for r in s1_rooms]
        for b in crawl_blocks:
            bb = b.get("bbox")
            if not bb:
                continue
            bcx, bcy = (float(bb[0]) + float(bb[2])) * 0.5, (float(bb[1]) + float(bb[3])) * 0.5
            if f1_env_tight is None or (f1_env_tight[0] <= bcx <= f1_env_tight[2] and f1_env_tight[1] <= bcy <= f1_env_tight[3]):
                in_env_bbs.append(bb)
        mx0 = min(bb[0] for bb in in_env_bbs) - 750.0
        my0 = min(bb[1] for bb in in_env_bbs) - 750.0
        mx1 = max(bb[2] for bb in in_env_bbs) + 750.0
        my1 = max(bb[3] for bb in in_env_bbs) + 750.0
        mcw, mch = bpw - 76, bph - 84
        msc = min(mcw / max(mx1 - mx0, 1.0), mch / max(my1 - my0, 1.0))
        mox = bx0_p + 38 + (mcw - (mx1 - mx0) * msc) * 0.5
        moy = by0_p + 56 + (mch - (my1 - my0) * msc) * 0.5
        map_b = lambda pt: (mox + (float(pt[0]) - mx0) * msc, moy + (my1 - float(pt[1])) * msc)

        # Draw subtle 1F CAD underlay clipped tightly to 1F envelope (excludes margin legend tables)
        st1_meta = asm_stories.get(stories_order[0]) or {}
        src1 = os.path.basename(str(st1_meta.get("sourceFile") or fname))
        bd1 = backdrops_by_file.get(src1) or (next(iter(backdrops_by_file.values()), None))
        clip_f1 = (f1_env_tight[0] - 250.0, f1_env_tight[1] - 250.0, f1_env_tight[2] + 250.0, f1_env_tight[3] + 250.0) if f1_env_tight else (mx0, my0, mx1, my1)
        if bd1 and (bd1.get("lines") or bd1.get("arcs")):
            _draw_cad_backdrop_in_viewport(d1, bd1, st1_meta, map_b, clip_f1, occ, f_cad)

        # Draw clipped foundation walls
        fnd_meta = asm.get("foundation") or {}
        f1_env = f1_env_tight
        for fw in (fnd_meta.get("footingWalls") or []):
            fa, fb = fw["a"], fw["b"]
            if f1_env and not (f1_env[0] <= fa[0] <= f1_env[2] and f1_env[1] <= fa[1] <= f1_env[3] and f1_env[0] <= fb[0] <= f1_env[2] and f1_env[1] <= fb[1] <= f1_env[3]):
                continue
            d1.line([map_b(fa), map_b(fb)], fill=(60, 140, 80), width=3)

        # Shade ONLY excluded `玄関 土間コンクリート` zones lightly (NEVER exclude `浴室` — official BAQOOL rule!)
        if excluded_genkan_polys:
            for epoly in excluded_genkan_polys:
                if len(epoly) >= 3:
                    pts_e = [map_b(p) for p in epoly]
                    d1.polygon(pts_e, fill=(242, 244, 248), outline=(160, 165, 175))
                    d1.line(pts_e + [pts_e[0]], fill=(160, 165, 175), width=2)
                    xs_e = [p[0] for p in pts_e]
                    ys_e = [p[1] for p in pts_e]
                    d1.line([(min(xs_e), min(ys_e)), (max(xs_e), max(ys_e))], fill=(185, 190, 198), width=1)
                    d1.line([(min(xs_e), max(ys_e)), (max(xs_e), min(ys_e))], fill=(185, 190, 198), width=1)
        else:
            sup_bb = next((cb.get("bbox") for cb in crawl_blocks if int(cb["no"]) == 1 and cb.get("bbox")), None)
            for r1 in s1_rooms:
                entries = getattr(r1, "sub_entries", None) or []
                if not entries:
                    entries = [{"name": r1.name, "names": [r1.name], "bbox": r1.bbox_mm, "polygon": r1.polygon_mm, "zoneKind": r1.zone_kind}]
                for ent in entries:
                    e_name = str(ent.get("name") or "")
                    e_names = [str(x) for x in (ent.get("names") or [])]
                    is_genkan = any(k in e_name for k in ("玄関", "ポーチ", "土間")) or any(
                        ("玄関" in x and "玄関収納" not in x) or "土間" in x or "ポーチ" in x for x in e_names
                    )
                    is_pure_hall = ("ホール" in e_name or "ホール" in "".join(e_names)) and not is_genkan
                    if not is_genkan or is_pure_hall:
                        continue
                    ebb = ent.get("bbox") or r1.bbox_mm
                    if sup_bb and ("ホール" in e_name or any("ホール" in x for x in e_names)):
                        ox_s = max(0.0, min(float(ebb[2]), float(sup_bb[2])) - max(float(ebb[0]), float(sup_bb[0])))
                        oy_s = max(0.0, min(float(ebb[3]), float(sup_bb[3])) - max(float(ebb[1]), float(sup_bb[1])))
                        if ox_s > 250.0 and oy_s > 250.0:
                            continue
                    epoly = ent.get("polygon") or []
                    if len(epoly) >= 3:
                        pts_e = [map_b(p) for p in epoly]
                        d1.polygon(pts_e, outline=(160, 165, 175))
                        d1.line(pts_e + [pts_e[0]], fill=(160, 165, 175), width=2)
                    else:
                        ptl = map_b((ebb[0], ebb[3]))
                        pbr = map_b((ebb[2], ebb[1]))
                        d1.rectangle([ptl, pbr], outline=(160, 165, 175), width=2)

        # Draw crawlspace 柱芯 polygons: translucent tint for ① 給気室 (blue) and ② 熱源室 (red) so CAD plan stays crisp underneath!
        b_cen_px: dict[int, tuple[float, float]] = {}
        ordered_cb = sorted(crawl_blocks, key=lambda b: (2 if int(b["no"]) == 1 else (1 if int(b["no"]) == 2 else 0), int(b["no"])))
        tint_ov = Image.new("RGBA", p1.size, (0, 0, 0, 0))
        dtint = ImageDraw.Draw(tint_ov)
        for cb in ordered_cb:
            bno = int(cb["no"])
            bb = cb.get("bbox")
            c_polys = cb.get("sub_polygons") or ([cb["polygon"]] if cb.get("polygon") else None)
            if not bb and not c_polys:
                continue
            if bno in (1, 2):
                tfill = (160, 210, 255, 92) if bno == 1 else (255, 165, 165, 74)
                if c_polys:
                    for cp in c_polys:
                        pts_cp = [map_b(p) for p in cp]
                        if len(pts_cp) >= 3:
                            dtint.polygon(pts_cp, fill=tfill)
                else:
                    dtint.rectangle([map_b((bb[0], bb[3])), map_b((bb[2], bb[1]))], fill=tfill)
        p1 = Image.alpha_composite(p1.convert("RGBA"), tint_ov).convert("RGB")
        d1 = ImageDraw.Draw(p1)

        for cb in ordered_cb:
            bno = int(cb["no"])
            bb = cb.get("bbox")
            c_polys = cb.get("sub_polygons") or ([cb["polygon"]] if cb.get("polygon") else None)
            if not bb and not c_polys:
                continue
            col = COLORS["blue"] if bno == 1 else (COLORS["red"] if bno == 2 else (196, 36, 36))
            lw = 7 if bno in (1, 2) else (4 if len(crawl_blocks) >= 8 else 6)
            if c_polys:
                for cp in c_polys:
                    pts_cp = [map_b(p) for p in cp]
                    if len(pts_cp) >= 3:
                        d1.line(pts_cp + [pts_cp[0]], fill=col, width=lw, joint="curve")
                cen_mm = cb.get("centroid") or [((bb[0] + bb[2]) * 0.5), ((bb[1] + bb[3]) * 0.5)]
                b_cen_px[bno] = map_b(cen_mm)
            else:
                ptl = map_b((bb[0], bb[3]))
                pbr = map_b((bb[2], bb[1]))
                d1.rectangle([ptl, pbr], outline=col, width=lw)
                b_cen_px[bno] = ((ptl[0] + pbr[0]) * 0.5, (ptl[1] + pbr[1]) * 0.5)

        # Office-style subtle grey ghost 1F room numbers inside 床下区割図 (verify B<->1F overlap at a glance!)
        b_inner = (bx0_p + 24.0, by0_p + 52.0, bx0_p + bpw - 24.0, by0_p + bph - 24.0)
        for r1g in s1_rooms:
            gno = r_idx_map.get(r1g.ref)
            if gno is None:
                continue
            hg_r1 = hashira_room_geom.get(r1g.ref)
            c1_mm = hg_r1["centroid"] if (hg_r1 and hg_r1.get("centroid")) else r1g.centroid_mm
            gx, gy = map_b(c1_mm)
            if b_inner[0] <= gx <= b_inner[2] and b_inner[1] <= gy <= b_inner[3]:
                d1.ellipse([(gx - 11.5, gy - 11.5), (gx + 11.5, gy + 11.5)], outline=(165, 174, 186), width=1)
                gtxt = str(gno)
                gw, gh = _text_size(d1, gtxt, f_cad)
                d1.text((gx - gw * 0.5, gy - gh * 0.55), gtxt, fill=(150, 160, 174), font=f_cad)

        # Draw crawlspace-to-crawlspace airflow arrows from baqoolRawResult
        b_bounds = (bx0_p + 12.0, by0_p + 50.0, bx0_p + bpw - 12.0, by0_p + bph - 12.0)
        b_flow_lbls: list[tuple[float, float, str, tuple[int, int, int]]] = []
        for op in raw_openings:
            fn, tn = int(op.get("from", 0)), int(op.get("to", 0))
            mv = float(op.get("m3h", 0.0))
            if mv < 1.0:
                continue
            if fn in b_cen_px and tn in b_cen_px:
                pa, pb = b_cen_px[fn], b_cen_px[tn]
                dx, dy = pb[0] - pa[0], pb[1] - pa[1]
                L = math.hypot(dx, dy)
                if L < 22.0:
                    continue
                p0 = (pa[0] + 0.22 * dx, pa[1] + 0.22 * dy)
                p1_pt = (pa[0] + 0.78 * dx, pa[1] + 0.78 * dy)
                acol = ARROW_FILL_COLORS["blue"] if fn == 1 else ARROW_FILL_COLORS["red"]
                seg = _draw_office_block_arrow(d1, p0, p1_pt, acol, shaft_px=3.5, head_len_px=13.0, head_w_px=9.5)
                if seg:
                    occ.arrows.append(seg)
                    b_flow_lbls.append(((p0[0] + p1_pt[0]) * 0.5, (p0[1] + p1_pt[1]) * 0.5, f"{mv:.0f}m³", acol))

        compact_b = len(crawl_blocks) >= 8
        b_rad = 11.0 if compact_b else 13.0
        b_font = f_small if compact_b else f_bold
        for cb in crawl_blocks:
            bno = int(cb["no"])
            if bno not in b_cen_px:
                continue
            cx, cy = b_cen_px[bno]
            bt = raw_temp_by_no.get(bno, float((winter_res or {}).get("heatSourceTempC", 32.0)) if bno == 2 else 20.0)
            m_rect = _draw_circled_room_marker(d1, cx, cy - (11.0 if compact_b else 14.0), bno, "B", f_small, radius=b_rad)
            occ.rects.append(m_rect)
            blbl = (
                f"{cb.get('name', f'床下{bno}')} {bt:.1f}℃"
                if (bno in (1, 2) or not compact_b)
                else f"{bt:.1f}℃"
            )
            use_f = f_bold if bno in (1, 2) else b_font
            tw, th = _text_size(d1, _safe_text(blbl), use_f)
            lx, ly, _ = occ.place_clear(cx, cy + (12.0 if compact_b else 16.0), tw + 8, th + 5, align="center", bounds=b_bounds)
            bcol = COLORS["blue"] if bno == 1 else (COLORS["red"] if bno == 2 else COLORS["black"])
            b_rect = _draw_text_badge(d1, lx, ly, blbl, use_f, bcol, align="center", border_rgb=(bcol if bno in (1, 2) else None), pad_x=(5 if bno in (1, 2) else 3), pad_y=2)
            occ.rects.append(b_rect)

        for fx, fy, ftxt, fcol in b_flow_lbls:
            tw, th = _text_size(d1, _safe_text(ftxt), f_small)
            px_l, py_l, _ = occ.place_clear(fx, fy, tw + 10, th + 6, align="center", bounds=b_bounds)
            f_rect = _draw_text_badge(d1, px_l, py_l, ftxt, f_small, fcol, align="center", pad_x=4, pad_y=2)
            occ.rects.append(f_rect)

    # Bottom Official BAQOOL Annotation Band (Conditions + Disclaimer + 【考察と注意事項】)
    t_out = float(primary_sim.get("outdoorTempC", -10.0))
    t_uf = primary_sim.get("underfloorTempC")
    load_kw = abs(float(primary_sim.get("totalLoadW", 0.0))) / 1000.0
    uf_str = f"{float(t_uf):.1f}℃" if t_uf is not None else "-"
    cond_lines = [
        f"・外気温 {t_out:g}℃、熱源室(床下②) {uf_str} (赤枠=熱源室 / 青枠=①給気室) でSIM入力。",
        f"・{'暖房負荷' if primary_sim.get('mode') == 'heating' else '冷房負荷'} {load_kw:.2f}kW/h (外皮UA={ua} W/m²K・{grade})",
        f"・冬季最小居室温度: {(winter_res or {}).get('habitableMinMacroC', (winter_res or {}).get('habitableMinCoreC', '-'))}℃  |  居室間差: {(winter_res or {}).get('habitableSpreadMacroC', (winter_res or {}).get('habitableSpreadC', '-'))}℃",
        f"・フェーズ: {stage}  |  床下①〜{len(crawl_blocks)} → 1F/2F連番採番",
    ]
    notes_lines = _auto_build_notes_lines(uvalue_res, winter_res, summer_res, recs, review_gate)

    if has_crawl_panel and is_two_story_pdf:
        # Place conditions + disclaimer + notes cleanly inside bottom-right quadrant beside `床下区割図`
        rx0 = margin_x + panel_w + panel_gap
        ry0 = panel_rects["B"][1]
        rw = panel_w
        cy = ry0 + 6
        for ln in cond_lines:
            d1.text((rx0 + 6, cy), _safe_text(ln), fill=COLORS["black"], font=f_body)
            cy += 34
        if t_uf is not None:
            _draw_text_badge(d1, rx0 + 135, cy + 20, f"熱源室② {float(t_uf):.1f}℃", f_bold, COLORS["red"], align="center", border_rgb=COLORS["red"], pad_x=10, pad_y=5)
        d1.text((rx0 + 270, cy + 10), _safe_text("凡例: ①床下(赤)  1F(青)  2F(緑)  |  赤矢印=温風  青矢印=冷気/給気"), fill=COLORS["slate"], font=f_small)
        cy += 58
        _draw_disclaimer_box(d1, rx0, cy, f_small, w=min(560, rw))
        ny = cy + 122
        nh = max(140, (ry0 + panel_rects["B"][3]) - ny)
        _draw_notes_box(d1, rx0, ny, rw, nh, "【考察と注意事項】", notes_lines, f_h2, f_small, columns=1)
    else:
        band_y = H - 284
        cond_x = 58
        cy = band_y + 4
        for ln in cond_lines[:3]:
            d1.text((cond_x, cy), _safe_text(ln), fill=COLORS["black"], font=f_body)
            cy += 34
        if t_uf is not None:
            _draw_text_badge(d1, cond_x + 120, band_y + 130, f"熱源室② {float(t_uf):.1f}℃", f_bold, COLORS["red"], align="center", border_rgb=COLORS["red"], pad_x=10, pad_y=5)
        d1.text((cond_x, band_y + 174), _safe_text("凡例:  ①床下(赤)  1F(青)  2F(緑)   |   赤矢印=温風上昇   青矢印=冷気/リタン   |   □=推奨床ガラリA案"), fill=COLORS["slate"], font=f_small)
        _draw_disclaimer_box(d1, 1020, band_y + 4, f_small, w=560)
        _draw_notes_box(d1, 1610, band_y + 4, W - 1610 - 58, 224, "【考察と注意事項】", notes_lines, f_h2, f_small, columns=1)

    # =========================================================================
    # PAGE 2: Official Engineering & `室温確認` Appendix (Crisp White BAQOOL Tables)
    # =========================================================================
    p2 = Image.new("RGB", (W, H), (255, 255, 255))
    d2 = ImageDraw.Draw(p2)
    _draw_a3_sheet_frame(d2, W, H, "室温確認表・外皮U値監査・床ガラリ比較", right_hdr, f_title, f_small)
    if input_gate and input_gate.get("mode") == "preview" and input_gate.get("watermark"):
        _draw_text_badge(d2, 960, 74, "PREVIEW (未確認図面・仮計算)", f_small, COLORS["red"], align="left", border_rgb=COLORS["red"], pad_x=10, pad_y=4)

    # Block 1: Envelope UA / etaAC & Sash Audit Summary
    y = 126
    d2.text((58, y), _safe_text("1. 外皮熱性能サマリー (UA値・冷房期ηAC値・断熱等級・個別サッシュ監査)"), fill=COLORS["black"], font=f_h2)
    y += 38
    d2.rectangle([(58, y), (W - 58, y + 148)], fill=(250, 252, 255), outline=(140, 152, 168), width=2)
    comp = uvalue_res.get("components") or {}
    fnd_c = uvalue_res.get("foundationComparison") or {}
    d2.text((80, y + 14), _safe_text(f"外皮平均熱貫流率 UA = {ua} W/(m²・K)  |  Q値 = {uvalue_res.get('qValueWM2K', '-')}  |  断熱等級 (地域{uvalue_res.get('region', 6)}): {grade}  |  ηAC={eta}% / ηAH={uvalue_res.get('etaAH', '-')}%  |  採用基礎: 基礎{fnd_c.get('selectedMethod', 'A')} (B/A差 {fnd_c.get('diffPctBvsA', 0):+.1f}%)"), fill=COLORS["blue"], font=f_h2)
    d2.text(
        (80, y + 58),
        _safe_text(
            f"外壁 U={comp.get('wall', {}).get('u', '-')} ({comp.get('wall', {}).get('areaM2', 0)}m²)   "
            f"開口部 U={comp.get('window', {}).get('u', '-')} ({comp.get('window', {}).get('areaM2', 0)}m²)   "
            f"屋根・天井 U={comp.get('roof', {}).get('u', '-')} (上階{comp.get('roof', {}).get('upperM2', 0)} + 下屋{comp.get('roof', {}).get('lowerM2', 0)}m²)   "
            f"外気床 U={comp.get('overhangFloor', {}).get('u', '-')} ({comp.get('overhangFloor', {}).get('areaM2', 0)}m²)   "
            f"基礎 Ueq={comp.get('foundation', {}).get('u', '-')} ({comp.get('foundation', {}).get('areaM2', 0)}m²)"
        ),
        fill=COLORS["black"],
        font=f_body,
    )
    missing_s = sorted({s["code"] for s in (uvalue_res.get("sashes") or []) if s.get("u_W_m2K") is None})
    known_s = sum(1 for s in (uvalue_res.get("sashes") or []) if s.get("u_W_m2K") is not None)
    sash_note = (
        f"延床面積: {uvalue_res.get('floorAreaM2', 0)} m²  |  外皮面積: {uvalue_res.get('envelopeAreaM2', 0)} m²  |  "
        f"総熱損失 ΣUA: {uvalue_res.get('totalHeatLossWK', 0)} W/K  |  サッシュ確認: 確定{known_s}件 / 未確認{len(missing_s)}種"
    )
    d2.text((80, y + 102), _safe_text(sash_note), fill=COLORS["red"] if missing_s else COLORS["slate"], font=f_small)

    # Block 2: 室温確認 Table (Winter & Summer)
    y += 172
    w_tot = f"{winter_res['totalLoadW']:+.0f}W (床下 {winter_res.get('underfloorTempC', '-')}℃)" if winter_res else "-"
    c_tot = f"{summer_res['totalLoadW']:+.0f}W" if summer_res else "-"
    d2.text((58, y), _safe_text(f"2. 室温確認表 (冬季暖房・夏季冷房 水平3分割平均)   [暖房負荷: {w_tot}  |  冷房負荷: {c_tot}]"), fill=COLORS["black"], font=f_h2)
    y += 38
    w_by_ref = {r["ref"]: r for r in (winter_res or {}).get("rooms", [])}
    c_by_ref = {r["ref"]: r for r in (summer_res or {}).get("rooms", [])}
    cols_x = [72, 130, 385, 505, 675, 865, 1055, 1255, 1445, 1655, 1865, 2075]
    headers = ["No", "室名 (階)", "面積m²", "種別", "冬 3分割平均", "冬 水平最小", "水平温度差", "SC%", "夏 3分割平均", "夏 水平最大", "快適点", "室別供給熱量(W)"]
    d2.rectangle([(58, y), (W - 58, y + 40)], fill=(236, 242, 249), outline=(140, 152, 168), width=1)
    for cx, htxt in zip(cols_x, headers):
        d2.text((cx, y + 9), _safe_text(htxt), fill=COLORS["black"], font=f_small)
    y += 40
    for cb in crawl_blocks[:8]:
        bno = int(cb["no"])
        bt = raw_temp_by_no.get(bno, 0.0)
        d2.rectangle([(58, y), (W - 58, y + 32)], fill=(250, 246, 246) if bno == 2 else (244, 248, 255) if bno == 1 else (255, 255, 255), outline=(208, 214, 222), width=1)
        vals_b = [
            str(bno),
            f"{cb.get('name', f'床下{bno}')} (床下)",
            f"{float(cb.get('area_m2', 0.0)):.1f}",
            str(cb.get("zone_kind", "crawlspace")),
            f"{bt:.1f}℃",
            "-",
            "-",
            "-",
            "-",
            "-",
            "-",
            "熱源/給気" if bno in (1, 2) else "-",
        ]
        for ci, (cx, val) in enumerate(zip(cols_x, vals_b)):
            rgb = COLORS["red"] if (bno == 2 and ci in (0, 1, 4)) else (COLORS["blue"] if (bno == 1 and ci in (0, 1, 4)) else COLORS["black"])
            d2.text((cx, y + 6), _safe_text(str(val)), fill=rgb, font=f_small)
        y += 32

    for idx, r in enumerate(model.rooms[:16], start=1):
        wr = w_by_ref.get(r.ref, {})
        cr = c_by_ref.get(r.ref, {})
        cold_row = wr and r.zone_kind == "habitable" and float(wr.get("macroTempC", wr.get("coreLowerTempC", 99))) < 20.0
        d2.rectangle([(58, y), (W - 58, y + 32)], fill=(255, 245, 245) if cold_row else (255, 255, 255), outline=(208, 214, 222), width=1)
        w_sup = wr.get("netSupplyW", wr.get("loadW", 0.0)) if wr else 0.0
        c_sup = cr.get("netSupplyW", cr.get("loadW", 0.0)) if cr else 0.0
        g_no = global_no.get(r.ref, idx + len(crawl_blocks))
        vals = [
            str(g_no),
            f"{r.name} ({r.story})",
            f"{r.area_m2:.1f}",
            r.zone_kind,
            f"{wr.get('macroTempC', wr.get('coreLowerTempC', 0)):.1f}℃" if wr else "-",
            f"{wr.get('perimeterTempC', 0):.1f}℃" if wr else "-",
            f"{wr.get('horizontalSpreadC', 0):.1f}℃" if wr else "-",
            f"{wr.get('shortCircuitPct', 0):.1f}%" if wr else "-",
            f"{cr.get('coreLowerTempC', 0):.1f}℃" if cr else "-",
            f"{cr.get('perimeterTempC', 0):.1f}℃" if cr else "-",
            f"{wr.get('comfortScore', cr.get('comfortScore', '-'))}",
            f"暖{w_sup:+.0f} / 冷{c_sup:+.0f}",
        ]
        for ci, (cx, val) in enumerate(zip(cols_x, vals)):
            rgb = COLORS["red"] if (cold_row and ci in (1, 4, 5)) else COLORS["black"]
            d2.text((cx, y + 6), _safe_text(str(val)), fill=rgb, font=f_small)
        y += 32

    # Block 3: Floor Grille A/B/C vs Near-Door Comparison
    y += 24
    if y < H - 180 and recs.get("rooms"):
        d2.text((58, y), _safe_text("3. 床ガラリ推奨配置 (案A / 案B / 案C vs 出入口近傍・非推奨) 感度比較"), fill=COLORS["black"], font=f_h2)
        y += 36
        for rrec in recs.get("rooms", [])[:4]:
            if y + 132 > H - 52:
                break
            d2.rectangle([(58, y), (W - 58, y + 124)], fill=(255, 255, 255), outline=(140, 152, 168), width=1)
            d2.text((74, y + 6), _safe_text(f"■ {rrec['roomName']} ({rrec['story']}) [{rrec['roomRef']}]"), fill=COLORS["black"], font=f_bold)
            ry = y + 32
            for opt in rrec.get("options", []):
                ow = opt["winter"]
                d2.text(
                    (92, ry),
                    _safe_text(f"案{opt['option']} [{opt['label']}] xy=({opt['xy'][0]:.0f},{opt['xy'][1]:.0f}) -> 3分割平均:{ow['coreLowerTempC']:.1f}℃  水平最小:{ow['perimeterTempC']:.1f}℃  SC:{ow['shortCircuitPct']}%  Score:{opt['score']}"),
                    fill=COLORS["slate"],
                    font=f_small,
                )
                ry += 21
            av = rrec.get("avoidNearDoor")
            if av:
                aw = av["winter"]
                dv = av["deltaVsOptionA"]
                d2.text(
                    (92, ry),
                    _safe_text(f"× 非推奨 [出入口近傍] -> 3分割平均:{aw['coreLowerTempC']:.1f}℃  水平最小:{aw['perimeterTempC']:.1f}℃  (案A比: 平均{dv['coreLowerTempC']:+.2f}℃, 最小{dv['perimeterTempC']:+.2f}℃)"),
                    fill=COLORS["red"],
                    font=f_small,
                )
            y += 132

    p1.convert("RGB").save(str(out_path), "PDF", resolution=DPI, save_all=True, append_images=[p2.convert("RGB")])


def _build_flow_matrix(sim_result: dict[str, Any]) -> dict[tuple[int, int], float]:
    qr: dict[tuple[int, int], float] = {}
    for o in sim_result.get("openings", []):
        key = (int(o["from"]), int(o["to"]))
        qr[key] = qr.get(key, 0.0) + float(o["m3h"])
    return qr


def _eval_flow(fl: dict[str, Any], sim_result: dict[str, Any], qr: dict[tuple[int, int], float]) -> float:
    if "between" in fl:
        i, j = int(fl["between"][0]), int(fl["between"][1])
        return qr.get((i, j), 0.0)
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
        total = 0.0
        for pair in fl["sum_between"]:
            i, j = int(pair[0]), int(pair[1])
            q = qr.get((i, j), 0.0) or qr.get((j, i), 0.0)
            total += q
        return total
    return 0.0


def _draw_finned_radiator(draw, r: tuple[float, float, float, float]) -> None:
    draw.rectangle([(r[0], r[1]), (r[2], r[3])], fill=(255, 222, 222), outline=COLORS["red"], width=2)
    rw, rh = r[2] - r[0], r[3] - r[1]
    if rw >= rh and rh >= 8.0:
        for k in (0.33, 0.67):
            fy = r[1] + rh * k
            draw.line([(r[0] + 3, fy), (r[2] - 3, fy)], fill=COLORS["red"], width=1)
    elif rh > rw and rw >= 8.0:
        for k in (0.33, 0.67):
            fx = r[0] + rw * k
            draw.line([(fx, r[1] + 3), (fx, r[3] - 3)], fill=COLORS["red"], width=1)


def render_baqool_spec_pdf(
    spec: dict[str, Any],
    sim_result: dict[str, Any],
    out_pdf: str | Path,
    meta: dict[str, Any] | None = None,
) -> str:
    """Render a BAQOOL `house_spec.json` + `sim_result.json` directly into an official A3 `SIM結果.pdf`."""
    from PIL import Image, ImageDraw

    out_path = Path(out_pdf).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    W, H = PAGE_W, PAGE_H
    px_per_mm = W / A3_W_MM

    def mm_pt(xy: list[float] | tuple[float, float]) -> tuple[float, float]:
        return ((A3_W_MM * 0.5 + float(xy[0])) * px_per_mm, (A3_H_MM * 0.5 - float(xy[1])) * px_per_mm)

    def mm_rect(box_jww: list[float]) -> tuple[float, float, float, float]:
        p0 = mm_pt((box_jww[0], box_jww[1]))
        p1 = mm_pt((box_jww[2], box_jww[3]))
        return (min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1]))

    f_title = _find_font(38, bold=True)
    f_h2 = _find_font(22, bold=True)
    f_bold = _find_font(19, bold=True)
    f_body = _find_font(18, bold=False)
    f_small = _find_font(16, bold=False)
    f_tiny = _find_font(14, bold=False)

    p1 = Image.new("RGB", (W, H), (255, 255, 255))
    d1 = ImageDraw.Draw(p1)
    ov = spec.get("overlay") or {}
    proj = str(spec.get("project_name") or "BAQOOL SIM")
    unit_note = (ov.get("unit_note") or {}).get("text") or "※換気量のm3は1時間当たりを示す"
    _draw_a3_sheet_frame(d1, W, H, f"{ov.get('title_replace', 'シミュレーション結果')}   [{proj}]", unit_note, f_title, f_small)

    # Floor grouping zones & heat pair topology lines so schematic A3 space reads clearly
    rooms_spec = list(spec.get("rooms") or [])
    room_at_by_no = {int(r["no"]): tuple(r["at"]) for r in rooms_spec if r.get("at")}
    floor_groups: dict[str, list[tuple[float, float]]] = {}
    for r in rooms_spec:
        if r.get("at"):
            floor_groups.setdefault(str(r.get("floor", "1F")), []).append(mm_pt(r["at"]))
    for fl, pts in floor_groups.items():
        pad = 90.0
        zx0 = max(60.0, min(p[0] for p in pts) - pad)
        zy0 = max(125.0, min(p[1] for p in pts) - pad)
        zx1 = min(W - 60.0, max(p[0] for p in pts) + pad)
        zy1 = min(H - 60.0, max(p[1] for p in pts) + pad)
        fcol = FLOOR_MARKER_RGB.get(fl, COLORS["gray"])
        d1.rectangle([(zx0, zy0), (zx1, zy1)], outline=fcol, width=2)
        d1.text((zx0 + 10, zy0 + 6), f"[{fl}]", fill=fcol, font=f_small)

    for pair in (spec.get("heat") or {}).get("pairs") or []:
        pa = room_at_by_no.get(int(pair["a"]))
        pb = room_at_by_no.get(int(pair["b"]))
        if pa and pb and math.hypot(pa[0] - pb[0], pa[1] - pb[1]) <= 65.0:
            d1.line([mm_pt(pa), mm_pt(pb)], fill=(224, 228, 234), width=1)

    occ = _OccupancyTracker(W, H)

    # Arrows (exact 7-vertex office style)
    for arr in ov.get("arrows") or []:
        cname = str(arr.get("color", "red"))
        col = ARROW_FILL_COLORS.get(cname, ARROW_FILL_COLORS["red"])
        pts = [mm_pt(p) for p in arr["points_jww"]] if arr.get("points_jww") else [mm_pt(arr["from_jww"]), mm_pt(arr["to_jww"])]
        if len(pts) >= 2:
            seg = _draw_office_block_arrow(
                d1,
                pts[0],
                pts[-1],
                col,
                shaft_px=float(arr.get("width", 2.0)) * 2.2,
                head_len_px=float(arr.get("head_len", 6.0)) * 2.8,
                head_w_px=float(arr.get("head_w", 5.0)) * 2.4,
            )
            if seg:
                occ.arrows.append(seg)

    # Radiator legend & markers
    if ov.get("radiator_box"):
        rc = ov["radiator_box"]
        for m in rc.get("plan_markers") or []:
            rrect = mm_rect(m["rect_jww"])
            _draw_finned_radiator(d1, rrect)
            occ.rects.append(rrect)
            if m.get("label") and m.get("label_at_jww"):
                lx, ly = mm_pt(m["label_at_jww"])
                lbl = f"放熱器{m['label']}" if len(str(m["label"])) == 1 else str(m["label"])
                lr = _draw_text_badge(d1, lx, ly, lbl, f_small, COLORS["red"], border_rgb=COLORS["red"])
                occ.rects.append(lr)
        bx0, by0, bx1, by1 = mm_rect(rc["box_jww"])
        bx1 = max(bx1, bx0 + 520.0)
        by1 = max(by1, by0 + 180.0)
        d1.rectangle([(bx0, by0), (bx1, by1)], fill=(255, 255, 255), outline=COLORS["red"], width=2)
        yc = by0 + 10
        if rc.get("header"):
            d1.text((bx0 + 12, yc), _safe_text(rc["header"]), fill=COLORS["black"], font=f_small)
            yc += 26
        for item in rc.get("models") or []:
            d1.text((bx0 + 12, yc), str(item.get("key", "")), fill=COLORS["black"], font=f_small)
            _draw_finned_radiator(d1, (bx0 + 44, yc + 2, bx0 + 110, yc + 18))
            d1.text((bx0 + 122, yc), _safe_text(str(item.get("spec", ""))), fill=COLORS["black"], font=f_small)
            yc += 24
        for ln in rc.get("notes") or []:
            if yc > by1 - 18:
                break
            d1.text((bx0 + 12, yc), _safe_text(ln), fill=COLORS["black"], font=f_tiny)
            yc += 21
        occ.rects.append((bx0, by0, bx1, by1))

    # Notes box
    if ov.get("notes_box"):
        nb = ov["notes_box"]
        nx0, ny0, nx1, ny1 = mm_rect(nb["box_jww"])
        nr = _draw_notes_box(
            d1, nx0, ny0, max(540.0, nx1 - nx0), max(190.0, ny1 - ny0),
            nb.get("title", "【考察と注意事項】"), list(nb.get("lines") or []),
            f_bold, f_tiny, columns=int(nb.get("columns", 1)), split_index=nb.get("split_index"),
        )
        occ.rects.append(nr)

    # Disclaimer box
    if ov.get("disclaimer_box_jww"):
        dx0, dy0, _, _ = mm_rect(ov["disclaimer_box_jww"])
        dr = _draw_disclaimer_box(d1, dx0, dy0, f_small)
        occ.rects.append(dr)
    else:
        occ.rects.append(_draw_disclaimer_box(d1, mm_pt((-35, -10))[0], mm_pt((-35, -10))[1], f_small))

    # Condition lines
    rooms_res = sim_result.get("rooms", [])
    cond = (meta or {}).get("conditions_used") or spec.get("conditions") or {}
    heat_t = next((float(r["temp"]) for r in rooms_res if r.get("heated")), float(cond.get("heat_source_temp", 32.0)))
    gains_w = int(round(sum(float(v) for v in (cond.get("internal_gains") or {}).values())))
    load_kw = float(sim_result["heatingLoad"]) / 1000.0
    ctx = {"outdoor": f"{float(sim_result['outdoorTemp']):g}", "heat_temp": f"{heat_t:g}", "load_kw": f"{load_kw:.3f}", "load_kw2": f"{load_kw:.2f}", "gains_w": str(gains_w)}
    c_lines = [ln.format(**ctx) for ln in ov["condition_lines"]] if ov.get("condition_lines") else [
        f"・外気温{ctx['outdoor']}℃、熱源室設定温度{ctx['heat_temp']}℃(赤枠=熱源室)でSIM入力。",
        f"・暖房負荷 {ctx['load_kw']}kW/h(内部発熱{gains_w}W、日射含まず)" if gains_w > 0 else f"・暖房負荷 {ctx['load_kw2']}kW/h(日射、内部発熱含まず)",
    ]
    cx, cy = mm_pt(ov["condition_at_jww"]) if ov.get("condition_at_jww") else (72.0, H - 180.0)
    for ln in c_lines:
        tw, th = _text_size(d1, _safe_text(ln), f_body)
        d1.text((cx, cy), _safe_text(ln), fill=COLORS["black"], font=f_body)
        occ.rects.append((cx, cy, cx + tw, cy + th))
        cy += 28

    # Circled room markers
    for rm in rooms_spec:
        if rm.get("at"):
            mx, my = mm_pt(rm["at"])
            occ.rects.append(_draw_circled_room_marker(d1, mx, my, int(rm["no"]), str(rm.get("floor", "1F")), f_small, radius=14.0))

    # Room temps
    temp_by_no = {int(r["no"]): r for r in rooms_res}
    for rm in rooms_spec:
        no = int(rm["no"])
        rr = temp_by_no.get(no)
        if not rr or not rm.get("at"):
            continue
        heated = bool(rr.get("heated"))
        t_str = f"{rm.get('name', '')} {float(rr['temp']):.1f}℃"
        tx, ty = mm_pt(rm["temp_at_jww"]) if rm.get("temp_at_jww") else (mm_pt(rm["at"])[0], mm_pt(rm["at"])[1] + 24.0)
        tw, th = _text_size(d1, _safe_text(t_str), f_bold)
        px_t, py_t, _ = occ.place_clear(tx, ty, tw + 10, th + 6, align="center")
        occ.rects.append(_draw_text_badge(d1, px_t, py_t, t_str, f_bold, COLORS["red"] if heated else COLORS["black"], border_rgb=COLORS["red"] if heated else None))

    # Flow labels
    qr = _build_flow_matrix(sim_result)
    for fl in ov.get("flows") or []:
        if "at_jww" not in fl:
            continue
        val = _eval_flow(fl, sim_result, qr)
        txt = f"{int(math.floor(val + 0.5))}m³" if fl.get("fmt") == "int" else f"{val:.1f}m³"
        fx, fy = mm_pt(fl["at_jww"])
        cname = fl.get("color_name") or FLOW_KIND_COLOR.get(fl.get("kind", "warm"), "red")
        col = COLORS.get(cname, COLORS["red"])
        tw, th = _text_size(d1, _safe_text(txt), f_small)
        px_f, py_f, _ = occ.place_clear(fx, fy, tw + 8, th + 4, align="center")
        occ.rects.append(_draw_text_badge(d1, px_f, py_f, txt, f_small, col, pad_x=4, pad_y=2))

    # Page 2: Official 室温確認 Summary Table
    p2 = Image.new("RGB", (W, H), (255, 255, 255))
    d2 = ImageDraw.Draw(p2)
    _draw_a3_sheet_frame(d2, W, H, f"室温確認・計算条件一覧   [{proj}]", f"外気温 {sim_result.get('outdoorTemp')}℃  |  暖房負荷 {load_kw:.3f}kW", f_title, f_small)
    y = 130
    d2.text((58, y), _safe_text(f"1. 室別シミュレーション結果 (収束: {sim_result.get('passes')}パス, ΔT={sim_result.get('lastChange')}℃)"), fill=COLORS["black"], font=f_h2)
    y += 40
    cols = [80, 180, 310, 620, 820, 1020]
    hdrs = ["室番号", "階", "室名", "室温 (℃)", "熱源", "負荷 (W)"]
    d2.rectangle([(58, y), (1400, y + 40)], fill=(236, 242, 249), outline=(140, 152, 168), width=1)
    for cx0, htxt in zip(cols, hdrs):
        d2.text((cx0, y + 9), htxt, fill=COLORS["black"], font=f_small)
    y += 40
    fmap = {int(r["no"]): str(r.get("floor", "")) for r in rooms_spec}
    for rr in rooms_res[:24]:
        no = int(rr["no"])
        heated = bool(rr.get("heated"))
        d2.rectangle([(58, y), (1400, y + 36)], fill=(255, 244, 244) if heated else (255, 255, 255), outline=(210, 216, 224), width=1)
        vals = [str(no), fmap.get(no, ""), str(rr.get("name", "")), f"{float(rr['temp']):.2f}℃", "熱源室" if heated else "", f"{rr.get('load', '')}" if heated else ""]
        for cx0, val in zip(cols, vals):
            d2.text((cx0, y + 7), _safe_text(val), fill=COLORS["red"] if heated else COLORS["black"], font=f_small)
        y += 36

    # Right-hand Opening Airflow Table (開口リスト) spanning remaining A3 sheet width
    rx0, rx1 = 1460, W - 58
    ry = 130
    d2.text((rx0, ry), _safe_text("2. 主要換気・循環風量一覧 (開口リスト)"), fill=COLORS["black"], font=f_h2)
    ry += 40
    rcols = [rx0 + 18, rx0 + 100, rx0 + 460, rx0 + 980]
    rhdrs = ["No", "開口・風路名", "流出元 → 流入先", "風量 (m³/h)"]
    d2.rectangle([(rx0, ry), (rx1, ry + 40)], fill=(236, 242, 249), outline=(140, 152, 168), width=1)
    for cx0, htxt in zip(rcols, rhdrs):
        d2.text((cx0, ry + 9), _safe_text(htxt), fill=COLORS["black"], font=f_small)
    ry += 40
    nonzero_ops = [o for o in (sim_result.get("openings") or []) if float(o.get("m3h", 0.0)) >= 0.5]
    for op_item in nonzero_ops[:28]:
        d2.rectangle([(rx0, ry), (rx1, ry + 36)], fill=(255, 255, 255), outline=(210, 216, 224), width=1)
        route = f"{op_item.get('from', '')}:{op_item.get('fromName', '')} → {op_item.get('to', '')}:{op_item.get('toName', '')}"
        rvals = [str(op_item.get("index", "")), str(op_item.get("name", "")), route, f"{float(op_item.get('m3h', 0.0)):.1f} m³/h"]
        for ci, (cx0, val) in enumerate(zip(rcols, rvals)):
            col = COLORS["blue"] if ci == 3 else COLORS["black"]
            d2.text((cx0, ry + 7), _safe_text(val), fill=col, font=f_small)
        ry += 36

    p1.convert("RGB").save(str(out_path), "PDF", resolution=DPI, save_all=True, append_images=[p2.convert("RGB")])
    return str(out_path)


def _generate_minimal_ascii_pdf(
    out_path: Path,
    building_ir: dict[str, Any],
    uvalue_res: dict[str, Any],
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
) -> None:
    lines = [
        f"sen.cli BAQOOL SIM Result - {building_ir.get('fileName') or 'drawing.jww'}",
        f"UA={uvalue_res.get('uaValueWM2K')} W/m2K | etaAC={uvalue_res.get('etaAC')}% | Grade={uvalue_res.get('insulationGrade')}",
    ]
    if winter_res:
        lines.append(f"Heating (Tout={winter_res['outdoorTempC']}C): minCore={winter_res['habitableMinCoreC']}C Load={winter_res['totalLoadW']}W")
    if summer_res:
        lines.append(f"Cooling (Tout={summer_res['outdoorTempC']}C): maxCore={summer_res['habitableMaxCoreC']}C Load={summer_res['totalLoadW']}W")

    stream_ops = ["BT", "/F1 11 Tf", "50 780 Td"]
    for ln in lines:
        safe = ln.encode("ascii", "replace").decode("ascii").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream_ops.append(f"({safe}) Tj")
        stream_ops.append("0 -16 Td")
    stream_ops.append("ET")
    stream_bytes = "\n".join(stream_ops).encode("latin1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream\nendobj\n",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(pdf))
        pdf.extend(obj)
    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    out_path.write_bytes(bytes(pdf))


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
) -> str:
    """Write multi-page official BAQOOL `SIM結果.pdf` report and return resolved path."""
    out = Path(pdf_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        import PIL  # noqa: F401
        _generate_pil_pdf(out, building_ir, uvalue_res, model, winter_res, summer_res, recs, stage, review_gate, input_gate=input_gate)
    except Exception:
        _generate_minimal_ascii_pdf(out, building_ir, uvalue_res, winter_res, summer_res)
    return str(out)
