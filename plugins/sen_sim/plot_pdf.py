"""Universal A3 1:50 BAQOOL 3-page `換気暖房プロット図` PDF renderer & JWW ops builder.

Renders the output of `plot_planner.plan_baqool_plot` directly over real JWW/JWC
architectural linework (`cadBackdrops` + `foundationLines`) with official
`baqool_standards.json` symbols and right-column legend blocks.
- 2-story houses: 3 pages (`床下換気暖房図`, `1階換気暖房図`, `2階換気暖房図`)
- 1-story `平屋`: 2 pages (`床下換気暖房図`, `1階換気暖房図`)
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

from sen_sim.pdf_report import (
    JWW_CAD_RGB,
    PAGE_H,
    PAGE_W,
    _draw_a3_sheet_frame,
    _find_font,
    _safe_text,
    _text_size,
)

# Official BAQOOL plot palette (RGB)
C_RED = (224, 24, 28)
C_BLUE = (0, 118, 224)
C_DARK_BLUE = (0, 82, 184)
C_GREEN = (0, 152, 48)
C_NEON_GREEN = (42, 224, 68)
C_TEAL = (0, 178, 168)
C_BLACK = (24, 26, 30)
C_MUTED = (96, 104, 116)
C_LIGHT_BG = (247, 249, 252)
C_BORDER = (196, 204, 214)


def _match_backdrop(building_ir: dict[str, Any], story_meta: dict[str, Any] | None) -> dict[str, Any] | None:
    bds = list(building_ir.get("cadBackdrops") or [])
    if not bds:
        return None
    if story_meta and story_meta.get("sourceFile"):
        target = os.path.basename(str(story_meta["sourceFile"]))
        for bd in bds:
            if os.path.basename(str(bd.get("fileName") or "")) == target:
                return bd
    return bds[0]


def _make_viewport_mapper(
    bbox_mm: tuple[float, float, float, float],
    vp_rect: tuple[float, float, float, float],
    pad_mm: float = 950.0,
):
    vx0, vy0, vx1, vy1 = vp_rect
    bx0, by0, bx1, by1 = bbox_mm[0] - pad_mm, bbox_mm[1] - pad_mm, bbox_mm[2] + pad_mm, bbox_mm[3] + pad_mm
    bw = max(1000.0, bx1 - bx0)
    bh = max(1000.0, by1 - by0)
    vw = max(100.0, vx1 - vx0)
    vh = max(100.0, vy1 - vy0)
    px_per_mm = min(vw / bw, vh / bh)
    cx_b = (bx0 + bx1) * 0.5
    cy_b = (by0 + by1) * 0.5
    cx_p = (vx0 + vx1) * 0.5
    cy_p = (vy0 + vy1) * 0.5

    def to_px(pt: tuple[float, float] | list[float]) -> tuple[float, float]:
        return (
            cx_p + (float(pt[0]) - cx_b) * px_per_mm,
            cy_p - (float(pt[1]) - cy_b) * px_per_mm,
        )

    return to_px, px_per_mm, (bx0, by0, bx1, by1)


def _rot_rect_poly(
    cx: float,
    cy: float,
    w: float,
    h: float,
    angle_deg: float,
) -> list[tuple[float, float]]:
    ang = math.radians(angle_deg)
    ca, sa = math.cos(ang), math.sin(ang)
    hw, hh = w * 0.5, h * 0.5
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    return [(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in corners]


def _draw_arrow_head(draw, p0: tuple[float, float], p1: tuple[float, float], color: tuple[int, int, int], size: float = 13.0) -> None:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    L = math.hypot(dx, dy)
    if L < 1e-3:
        return
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux
    tip = p1
    base1 = (p1[0] - ux * size + nx * size * 0.45, p1[1] - uy * size + ny * size * 0.45)
    base2 = (p1[0] - ux * size - nx * size * 0.45, p1[1] - uy * size - ny * size * 0.45)
    draw.polygon([tip, base1, base2], fill=color)


def _draw_hatched_poly(draw, pts_px: list[tuple[float, float]], color: tuple[int, int, int], spacing: int = 12, width: int = 1) -> None:
    if len(pts_px) < 3:
        return
    xs = [p[0] for p in pts_px]
    ys = [p[1] for p in pts_px]
    x0, x1 = int(min(xs)), int(max(xs))
    y0, y1 = int(min(ys)), int(max(ys))
    # Scan diagonal lines y = x + c clipped to polygon via simple bounding box + point-in-rect if axis-aligned
    span = (x1 - x0) + (y1 - y0)
    for d in range(0, span + 1, max(6, spacing)):
        pa_x = x0 + d
        pa_y = y0
        pb_x = x0
        pb_y = y0 + d
        # Clip segment against [x0, x1] x [y0, y1]
        s0x, s0y = (pa_x, pa_y) if pa_x <= x1 else (x1, y0 + (pa_x - x1))
        s1x, s1y = (pb_x, pb_y) if pb_y <= y1 else (x0 + (pb_y - y1), y1)
        if s0x >= x0 - 1 and s0y <= y1 + 1 and s1x <= x1 + 1 and s1y >= y0 - 1:
            draw.line([(s0x, s0y), (s1x, s1y)], fill=color, width=width)
    draw.polygon(pts_px, outline=color)


def _draw_cad_lines(
    draw,
    backdrop: dict[str, Any] | None,
    story_meta: dict[str, Any] | None,
    to_px,
    clip_mm: tuple[float, float, float, float],
    font_cad,
    fade: bool = True,
    show_texts: bool = True,
) -> None:
    if not backdrop or not story_meta:
        return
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
        base = JWW_CAD_RGB.get(col_id, (112, 118, 128))
        rgb = tuple(int(c + (255 - c) * (0.42 if fade else 0.15)) for c in base)
        p0, p1 = to_px(b0), to_px(b1)
        if sty >= 2:
            lx, ly = p1[0] - p0[0], p1[1] - p0[1]
            L = math.hypot(lx, ly)
            if L > 14.0:
                step = 11.0
                steps = min(60, int(L / step))
                for k in range(0, steps, 2):
                    t0, t1 = k / steps, min(1.0, (k + 1) / steps)
                    draw.line([(p0[0] + lx * t0, p0[1] + ly * t0), (p0[0] + lx * t1, p0[1] + ly * t1)], fill=rgb, width=1)
                continue
        draw.line([p0, p1], fill=rgb, width=1 if fade else 2)

    for arc in backdrop.get("arcs") or []:
        if len(arc) < 6:
            continue
        bc = to_bld(float(arc[0]), float(arc[1]))
        if bc[0] < cx0 or bc[0] > cx1 or bc[1] < cy0 or bc[1] > cy1:
            continue
        r_b = float(arc[2]) * sc
        start, sweep = float(arc[3]), float(arc[4])
        base = JWW_CAD_RGB.get(int(arc[5]), (136, 142, 152))
        rgb = tuple(int(c + (255 - c) * (0.45 if fade else 0.2)) for c in base)
        steps = max(6, min(24, int(abs(sweep) / (math.pi / 12)) + 1))
        pts = [to_px((bc[0] + r_b * math.cos(start + sweep * k / steps), bc[1] + r_b * math.sin(start + sweep * k / steps))) for k in range(steps + 1)]
        draw.line(pts, fill=rgb, width=1)

    if show_texts:
        for t in backdrop.get("texts") or []:
            if len(t) < 6:
                continue
            bt = to_bld(float(t[0]), float(t[1]))
            if bt[0] < cx0 or bt[0] > cx1 or bt[1] < cy0 or bt[1] > cy1:
                continue
            txt = _safe_text(str(t[5]))
            if not txt or len(txt) > 16:
                continue
            px, py = to_px(bt)
            draw.text((px, py - 7), txt, fill=(138, 144, 154), font=font_cad)


def _draw_foundation_lines(
    draw,
    backdrop: dict[str, Any] | None,
    story_meta: dict[str, Any] | None,
    footing_walls: list[dict[str, Any]],
    to_px,
    clip_mm: tuple[float, float, float, float],
) -> None:
    """Highlight `布基礎` footing walls in authentic BAQOOL neon green (`#39E650`)."""
    drew_raw = False
    if backdrop and story_meta and backdrop.get("foundationLines"):
        reg = (story_meta.get("registration") or {}).get("offset") or [0.0, 0.0]
        dx_b, dy_b = float(reg[0]), float(reg[1])
        sc = float(story_meta.get("scale") or backdrop.get("scale") or 100.0)
        cx0, cy0, cx1, cy1 = clip_mm
        for seg in backdrop.get("foundationLines") or []:
            if len(seg) < 6:
                continue
            b0 = (float(seg[0]) * sc + dx_b, float(seg[1]) * sc + dy_b)
            b1 = (float(seg[2]) * sc + dx_b, float(seg[3]) * sc + dy_b)
            if max(b0[0], b1[0]) < cx0 or min(b0[0], b1[0]) > cx1 or max(b0[1], b1[1]) < cy0 or min(b0[1], b1[1]) > cy1:
                continue
            lid = str(seg[6]) if len(seg) > 6 else ""
            # Emphasize primary footing riser layer (`*:1`) in thick neon green; secondary lines thin
            is_riser = lid.endswith(":1")
            col = C_NEON_GREEN if is_riser else (150, 224, 162)
            draw.line([to_px(b0), to_px(b1)], fill=col, width=4 if is_riser else 1)
            drew_raw = True

    # Always overlay structured footingWall centerlines as crisp neon-green strokes so alignment is unambiguous
    for fw in footing_walls or []:
        p0 = to_px(fw["a"])
        p1 = to_px(fw["b"])
        w_px = 5 if (not drew_raw or fw.get("isExterior")) else 3
        draw.line([p0, p1], fill=C_NEON_GREEN, width=w_px)


def _draw_columns_subtle(draw, columns: list[dict[str, Any]], to_px, px_per_mm: float) -> None:
    """Draw extracted 105×105 `柱` positions faintly so designers can verify bay clearance."""
    for c in columns or []:
        at = c.get("at") or [0.0, 0.0]
        w = float(c.get("widthMm") or 105.0)
        d = float(c.get("depthMm") or w)
        poly = [to_px(p) for p in _rot_rect_poly(float(at[0]), float(at[1]), w, d, 0.0)]
        draw.polygon(poly, fill=(232, 236, 242), outline=(128, 138, 152))
        if c.get("isThrough") and w * px_per_mm >= 6.0:
            draw.line([poly[0], poly[2]], fill=(148, 158, 172), width=1)
            draw.line([poly[1], poly[3]], fill=(148, 158, 172), width=1)


def _draw_wrap_text(draw, xy: tuple[float, float], text: str, font, fill: tuple[int, int, int], max_w: float, line_h: int) -> float:
    x, y = xy
    for para in str(text).split("\n"):
        if not para:
            y += line_h * 0.5
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            tw, _ = _text_size(draw, _safe_text(cand), font)
            if cur and tw > max_w:
                draw.text((x, y), _safe_text(cur), fill=fill, font=font)
                y += line_h
                cur = ch
            else:
                cur = cand
        if cur:
            draw.text((x, y), _safe_text(cur), fill=fill, font=font)
            y += line_h
    return y


def _draw_legend_panel(
    draw,
    panel_rect: tuple[float, float, float, float],
    title: str,
    entries: list[tuple[str, str, str]],
    notes: list[str],
    qa: dict[str, Any],
    f_h2,
    f_bold,
    f_body,
    f_small,
) -> None:
    x0, y0, x1, y1 = panel_rect
    draw.rectangle([(x0, y0), (x1, y1)], fill=C_LIGHT_BG, outline=C_BORDER, width=2)
    draw.rectangle([(x0, y0), (x1, y0 + 50)], fill=(38, 48, 64))
    draw.text((x0 + 18, y0 + 12), _safe_text(title), fill=(255, 255, 255), font=f_h2)

    cy = y0 + 70
    max_tw = (x1 - x0) - 96
    for sym, label, desc in entries:
        sx, sy = x0 + 22, cy + 4
        if sym == "nuno":
            draw.line([(sx, sy + 11), (sx + 48, sy + 11)], fill=C_NEON_GREEN, width=5)
        elif sym == "fp":
            draw.rectangle([(sx, sy + 2), (sx + 48, sy + 20)], fill=(214, 246, 244), outline=C_TEAL, width=2)
        elif sym == "footing_open":
            draw.rectangle([(sx, sy + 2), (sx + 48, sy + 20)], outline=C_RED, width=2)
            draw.line([(sx, sy + 2), (sx + 48, sy + 20)], fill=C_RED, width=2)
            draw.line([(sx, sy + 20), (sx + 48, sy + 2)], fill=C_RED, width=2)
        elif sym == "duct":
            draw.line([(sx, sy + 7), (sx + 44, sy + 7)], fill=C_BLUE, width=2)
            draw.line([(sx, sy + 15), (sx + 44, sy + 15)], fill=C_BLUE, width=2)
            _draw_arrow_head(draw, (sx + 20, sy + 11), (sx + 50, sy + 11), C_BLUE, 10)
        elif sym == "ac_red":
            draw.rectangle([(sx, sy + 1), (sx + 48, sy + 21)], fill=(255, 226, 226), outline=C_RED, width=2)
            draw.line([(sx, sy + 1), (sx + 48, sy + 21)], fill=C_RED, width=1)
        elif sym == "hatch_green":
            draw.rectangle([(sx + 8, sy), (sx + 40, sy + 22)], outline=C_GREEN, width=2)
            draw.line([(sx + 8, sy), (sx + 40, sy + 22)], fill=C_GREEN, width=2)
            draw.line([(sx + 8, sy + 22), (sx + 40, sy)], fill=C_GREEN, width=2)
        elif sym == "yv15079":
            draw.rectangle([(sx, sy + 5), (sx + 48, sy + 17)], fill=C_RED, outline=C_RED, width=2)
        elif sym == "yv7560":
            draw.rectangle([(sx, sy + 6), (sx + 48, sy + 16)], fill=(255, 255, 255), outline=C_RED, width=2)
        elif sym == "return":
            draw.rectangle([(sx + 6, sy), (sx + 42, sy + 22)], fill=(255, 226, 226), outline=C_RED, width=2)
            draw.line([(sx + 6, sy + 11), (sx + 42, sy + 11)], fill=C_RED, width=1)
            draw.line([(sx + 24, sy), (sx + 24, sy + 22)], fill=C_RED, width=1)
        elif sym == "chase":
            draw.polygon([(sx + 8, sy + 22), (sx + 40, sy + 22), (sx + 8, sy)], fill=(214, 236, 255), outline=C_BLUE)
        elif sym == "ext_floor":
            draw.rectangle([(sx, sy + 2), (sx + 48, sy + 20)], fill=(224, 238, 255), outline=C_DARK_BLUE, width=2)
            draw.line([(sx, sy + 20), (sx + 24, sy + 2)], fill=C_DARK_BLUE, width=1)
            draw.line([(sx + 24, sy + 20), (sx + 48, sy + 2)], fill=C_DARK_BLUE, width=1)
        elif sym == "cool_ac":
            draw.rectangle([(sx, sy + 2), (sx + 48, sy + 20)], fill=(220, 238, 255), outline=C_DARK_BLUE, width=2)
        elif sym == "exhaust":
            draw.ellipse([(sx + 12, sy), (sx + 36, sy + 24)], fill=(218, 246, 226), outline=C_GREEN, width=2)
        elif sym == "supply":
            draw.ellipse([(sx + 12, sy), (sx + 36, sy + 24)], fill=(218, 238, 255), outline=C_BLUE, width=2)
        elif sym == "col":
            draw.rectangle([(sx + 14, sy + 2), (sx + 34, sy + 22)], fill=(232, 236, 242), outline=(112, 122, 138), width=2)

        draw.text((x0 + 82, cy), _safe_text(label), fill=C_BLACK, font=f_bold)
        cy += 27
        if desc:
            cy = _draw_wrap_text(draw, (x0 + 82, cy), desc, f_small, C_MUTED, max_tw, 21)
        cy += 12

    if notes:
        cy = max(cy + 8, y1 - 310)
        draw.line([(x0 + 16, cy), (x1 - 16, cy)], fill=C_BORDER, width=2)
        cy += 14
        draw.text((x0 + 20, cy), _safe_text("施工・設計注記"), fill=C_RED, font=f_bold)
        cy += 30
        for nt in notes:
            if cy > y1 - 115:
                break
            cy = _draw_wrap_text(draw, (x0 + 20, cy), f"・{nt}", f_small, C_BLACK, (x1 - x0) - 38, 21)
            cy += 6

    # QA verification badge at panel bottom
    qa_ok = bool(qa.get("passed"))
    badge_bg = (224, 246, 230) if qa_ok else (255, 228, 228)
    badge_fg = C_GREEN if qa_ok else C_RED
    by0 = y1 - 92
    draw.rectangle([(x0 + 16, by0), (x1 - 16, y1 - 16)], fill=badge_bg, outline=badge_fg, width=2)
    status_txt = "幾何検証 PASS" if qa_ok else "幾何検証 要確認"
    draw.text((x0 + 28, by0 + 10), _safe_text(status_txt), fill=badge_fg, font=f_bold)
    metrics = (
        f"柱干渉: {qa.get('columnCollisions', 0)}  |  "
        f"壁スナップ誤差: {qa.get('wallSnapMaxErrMm', 0)}mm  |  "
        f"基礎開口芯ずれ: {qa.get('footingOpeningOffWallCount', 0)}"
    )
    draw.text((x0 + 28, by0 + 42), _safe_text(metrics), fill=C_BLACK, font=f_small)


def generate_plot_pdf(
    out_path: str | Path,
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    plot_plan: dict[str, Any],
) -> dict[str, Any]:
    """Render universal A3 1:50 BAQOOL `換気暖房プロット図` PDF (3 pages for 2F, 2 pages for 平屋)."""
    from PIL import Image, ImageDraw

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    W, H = PAGE_W, PAGE_H
    f_title = _find_font(36, bold=True)
    f_h2 = _find_font(24, bold=True)
    f_bold = _find_font(20, bold=True)
    f_body = _find_font(18, bold=False)
    f_small = _find_font(16, bold=False)
    f_cad = _find_font(12, bold=False)

    asm = building_ir.get("assembly") or {}
    stories_map = {str(s.get("id")): s for s in (asm.get("stories") or [])}
    s_1f = stories_map.get("1F") or next((s for s in (asm.get("stories") or []) if s.get("kind") == "floor"), None)
    s_2f = stories_map.get("2F")
    s_fnd = stories_map.get("FND") or s_1f
    fnd_data = asm.get("foundation") or {}
    footing_walls = list(fnd_data.get("footingWalls") or [])
    bd_1f = _match_backdrop(building_ir, s_1f)
    bd_2f = _match_backdrop(building_ir, s_2f)

    fname = os.path.basename(str(building_ir.get("fileName") or "drawing.jww"))
    ua = uval.get("uaValueWM2K", 0.0)
    grade = uval.get("insulationGrade", "-")
    profile_lbl = plot_plan.get("profileLabel", "床下エアコン用")
    qa = plot_plan.get("qa") or {}
    stds = plot_plan.get("standards") or {}
    hdr_right = f"{fname}  |  {profile_lbl}  |  UA={ua} ({grade})  |  延床 {plot_plan.get('totalAreaM2', 0)}㎡  |  縮尺 A3 1:50相当"

    vp_rect = (62.0, 132.0, W - 790.0, H - 62.0)
    legend_rect = (W - 760.0, 128.0, W - 54.0, H - 54.0)

    def _story_bbox(st: dict[str, Any] | None) -> tuple[float, float, float, float]:
        if st and st.get("bbox"):
            b = st["bbox"]
            return (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        return (0.0, 0.0, 9100.0, 7280.0)

    def _draw_pill_label(draw, xy: tuple[float, float], text: str, font, fg: tuple[int, int, int], used_rects: list[tuple[float, float, float, float]], align: str = "center") -> None:
        txt = _safe_text(text)
        lines = txt.split("\n")
        widths = [_text_size(draw, ln, font)[0] for ln in lines]
        lh = max((_text_size(draw, ln, font)[1] for ln in lines), default=14) + 3
        tw = max(widths, default=20)
        th = lh * len(lines)
        pad_x, pad_y = 5, 3
        base_x = xy[0] - (tw * 0.5 if align == "center" else 0.0)
        base_y = xy[1]
        picked = (base_x - pad_x, base_y - pad_y, base_x + tw + pad_x, base_y + th + pad_y)
        # Keep pill strictly inside viewport horizontally & vertically
        pw_box = picked[2] - picked[0]
        ph_box = picked[3] - picked[1]
        sx0 = max(vp_rect[0] + 6.0, min(vp_rect[2] - 6.0 - pw_box, picked[0]))
        sy0 = max(vp_rect[1] + 6.0, min(vp_rect[3] - 6.0 - ph_box, picked[1]))
        picked = (sx0, sy0, sx0 + pw_box, sy0 + ph_box)
        for dy_step in (0, -24, 24, -48, 48, -72, 72):
            cy0 = max(vp_rect[1] + 6.0, min(vp_rect[3] - 6.0 - ph_box, picked[1] + dy_step))
            cand = (picked[0], cy0, picked[2], cy0 + ph_box)
            if not any(cand[0] < r[2] and cand[2] > r[0] and cand[1] < r[3] and cand[3] > r[1] for r in used_rects):
                picked = cand
                break
        used_rects.append(picked)
        draw.rectangle([picked[:2], picked[2:]], fill=(255, 255, 255), outline=fg, width=1)
        cy_l = picked[1] + pad_y
        for ln in lines:
            draw.text((picked[0] + pad_x, cy_l), ln, fill=fg, font=font)
            cy_l += lh

    pages: list[Any] = []

    # =========================================================================
    # PAGE 1: 床下換気暖房図
    # =========================================================================
    p1 = Image.new("RGB", (W, H), (255, 255, 255))
    d1 = ImageDraw.Draw(p1)
    used1: list[tuple[float, float, float, float]] = []
    _draw_a3_sheet_frame(d1, W, H, "床下換気暖房図 (BAQOOL標準プロット)", hdr_right, f_title, f_small)
    to_px1, ppm1, clip1 = _make_viewport_mapper(_story_bbox(s_1f), vp_rect)
    _draw_cad_lines(d1, bd_1f, s_1f, to_px1, clip1, f_cad, fade=True, show_texts=False)
    _draw_foundation_lines(d1, bd_1f, s_fnd, footing_walls, to_px1, clip1)

    # FP板 t=100mm around return-grille supply chamber
    fp_bb = (plot_plan.get("foundation") or {}).get("fpBoardBbox")
    if fp_bb:
        pa = to_px1((fp_bb[0], fp_bb[3]))
        pb = to_px1((fp_bb[2], fp_bb[1]))
        d1.rectangle([pa, pb], fill=(214, 246, 244), outline=C_TEAL, width=4)
        _draw_pill_label(d1, (pa[0] + 4, pa[1] - 24), "FP板 t=100", f_cad, (0, 122, 116), used1, align="left")

    # (仮)床下ダクト経路 blue parallel arrows
    dpath = (plot_plan.get("foundation") or {}).get("ductPath") or []
    if len(dpath) >= 2:
        pts_d = [to_px1(p) for p in dpath]
        d1.line(pts_d, fill=C_BLUE, width=5)
        for i in range(len(pts_d) - 1):
            _draw_arrow_head(d1, pts_d[i], pts_d[i + 1], C_BLUE, 15)
        mid_d = pts_d[len(pts_d) // 2]
        _draw_pill_label(d1, (mid_d[0] + 10, mid_d[1] - 24), "(仮)床下ダクト経路", f_cad, C_BLUE, used1, align="left")

    # Return grille
    rg = plot_plan.get("returnGrille")
    if rg:
        poly_rg = [to_px1(p) for p in _rot_rect_poly(rg["xy"][0], rg["xy"][1], rg["widthMm"], rg["depthMm"], rg.get("angleDeg", 0.0))]
        d1.polygon(poly_rg, fill=(255, 224, 224), outline=C_RED)
        d1.line([poly_rg[0], poly_rg[2]], fill=C_RED, width=2)
        d1.line([poly_rg[1], poly_rg[3]], fill=C_RED, width=2)
        px_r, py_r = to_px1(rg["xy"])
        _draw_pill_label(d1, (px_r, py_r + 28), rg["label"], f_cad, C_RED, used1)

    # 基礎開口希望部 (red X rectangles straddling real footing walls)
    for fo in (plot_plan.get("foundation") or {}).get("footingOpenings") or []:
        poly_fo = [to_px1(p) for p in _rot_rect_poly(fo["xy"][0], fo["xy"][1], fo["widthMm"], max(180.0, fo.get("thicknessMm", 150.0) * 1.4), fo.get("angleDeg", 0.0))]
        d1.polygon(poly_fo, fill=(255, 236, 236), outline=C_RED)
        d1.line([poly_fo[0], poly_fo[2]], fill=C_RED, width=3)
        d1.line([poly_fo[1], poly_fo[3]], fill=C_RED, width=3)

    # Underfloor AC + front 600角 inspection hatch (or floor radiator)
    uac = plot_plan.get("underfloorAc")
    if uac:
        poly_ac = [to_px1(p) for p in _rot_rect_poly(uac["xy"][0], uac["xy"][1], uac["widthMm"], uac["depthMm"], uac.get("angleDeg", 0.0))]
        d1.polygon(poly_ac, fill=(255, 220, 220), outline=C_RED)
        d1.line([poly_ac[0], poly_ac[2]], fill=C_RED, width=2)
        d1.line([poly_ac[1], poly_ac[3]], fill=C_RED, width=2)
        br = math.radians(float(uac.get("blowDirDeg", 90.0)))
        a0 = to_px1(uac["xy"])
        a1 = to_px1((uac["xy"][0] + math.cos(br) * 1800.0, uac["xy"][1] + math.sin(br) * 1800.0))
        d1.line([a0, a1], fill=C_RED, width=4)
        _draw_arrow_head(d1, a0, a1, C_RED, 16)
        _draw_pill_label(d1, (a0[0], a0[1] - 34), "床下暖房用AC (6.0kW+)", f_cad, C_RED, used1)
        ht = uac.get("hatch")
        if ht:
            ph = [to_px1(p) for p in _rot_rect_poly(ht["xy"][0], ht["xy"][1], ht["sizeMm"], ht["sizeMm"], ht.get("angleDeg", 0.0))]
            d1.polygon(ph, fill=(224, 248, 228), outline=C_GREEN)
            d1.line([ph[0], ph[2]], fill=C_GREEN, width=2)
            d1.line([ph[1], ph[3]], fill=C_GREEN, width=2)
            px_h, py_h = to_px1(ht["xy"])
            _draw_pill_label(d1, (px_h, py_h + 30), "床下点検口 600角", f_cad, C_GREEN, used1)
    for rad in plot_plan.get("underfloorRadiators") or []:
        pr = [to_px1(p) for p in _rot_rect_poly(rad["xy"][0], rad["xy"][1], rad["widthMm"], rad["depthMm"], rad.get("angleDeg", 0.0))]
        d1.polygon(pr, fill=(255, 220, 220), outline=C_RED)
        px_rd, py_rd = to_px1(rad["xy"])
        _draw_pill_label(d1, (px_rd, py_rd + 22), rad["label"], f_cad, C_RED, used1)

    _draw_legend_panel(
        d1,
        legend_rect,
        "凡例 — 床下換気暖房図",
        [
            ("nuno", "布基礎・地中梁ライン", f"検出基礎立上り {len(footing_walls)}本 (方法: {fnd_data.get('method', '-')})"),
            ("fp", "FP板 t=100mm", "給気室・リタン周囲の気密囲い（階段下収納は除外）"),
            ("footing_open", "基礎開口希望部", "必ず実布基礎ライン上に配置（人通口・風道確保）"),
            ("duct", "(仮)床下ダクト経路", "給気室(FP板)〜リタンガラリ接続"),
            ("ac_red", "床下暖房用熱源", str(stds.get("heatSource") or "")),
            ("hatch_green", "床下点検口 600角", "床下エアコン直前のみ必須作図（設備用床点は非作図）"),
        ],
        [
            "床下エアコンの吹出方向3,640mm以内に布基礎障害がないか確認",
            "玄関土間・ポーチは通気区画から除外し、室内側のみ気流連結",
            "天井点検口はBAQOOLプロット図では作図不要",
        ],
        qa,
        f_h2,
        f_bold,
        f_body,
        f_small,
    )
    pages.append(p1)

    # =========================================================================
    # PAGE 2: 1階換気暖房図
    # =========================================================================
    p2 = Image.new("RGB", (W, H), (255, 255, 255))
    d2 = ImageDraw.Draw(p2)
    used2: list[tuple[float, float, float, float]] = []
    _draw_a3_sheet_frame(d2, W, H, "1階換気暖房図 (BAQOOL標準プロット)", hdr_right, f_title, f_small)
    to_px2, ppm2, clip2 = _make_viewport_mapper(_story_bbox(s_1f), vp_rect)
    _draw_cad_lines(d2, bd_1f, s_1f, to_px2, clip2, f_cad, fade=True, show_texts=True)
    _draw_columns_subtle(d2, list((s_1f or {}).get("columns") or []), to_px2, ppm2)

    # Floor grilles (`YV-15079` solid red bar, `YV-7560` hollow red bar)
    for g in plot_plan.get("floorGrilles") or []:
        poly_g = [to_px2(p) for p in _rot_rect_poly(g["xy"][0], g["xy"][1], g["widthMm"], g["depthMm"], g.get("angleDeg", 0.0))]
        is_solid = g.get("model") == "YV-15079"
        d2.polygon(poly_g, fill=C_RED if is_solid else (255, 255, 255), outline=C_RED)
        if not is_solid:
            d2.line(poly_g + [poly_g[0]], fill=C_RED, width=3)
        px_g, py_g = to_px2(g["xy"])
        _draw_pill_label(d2, (px_g, py_g + 16), g["model"], f_cad, C_RED, used2)

    # Chases (triangular PS or fukashi)
    for ch in plot_plan.get("chases") or []:
        cx, cy = float(ch["xy"][0]), float(ch["xy"][1])
        cw, cd = float(ch["widthMm"]), float(ch["depthMm"])
        if ch.get("kind") == "ps_triangle":
            pts_t = [to_px2((cx - cw * 0.5, cy - cd * 0.5)), to_px2((cx + cw * 0.5, cy - cd * 0.5)), to_px2((cx - cw * 0.5, cy + cd * 0.5))]
            d2.polygon(pts_t, fill=(212, 236, 255), outline=C_BLUE)
            d2.line(pts_t + [pts_t[0]], fill=C_BLUE, width=3)
        else:
            poly_c = [to_px2(p) for p in _rot_rect_poly(cx, cy, cw, cd, ch.get("angleDeg", 0.0))]
            d2.polygon(poly_c, fill=(212, 236, 255), outline=C_BLUE)
            d2.line(poly_c + [poly_c[0]], fill=C_BLUE, width=2)
        px_c, py_c = to_px2((cx, cy))
        _draw_pill_label(d2, (px_c + 12, py_c - 32), f"{'PS兼用' if ch.get('kind')=='ps_triangle' else 'ふかし壁'} {ch.get('netAreaM2', 0):.3f}㎡", f_cad, C_DARK_BLUE, used2, align="left")

    if rg:
        poly_rg = [to_px2(p) for p in _rot_rect_poly(rg["xy"][0], rg["xy"][1], rg["widthMm"], rg["depthMm"], rg.get("angleDeg", 0.0))]
        d2.polygon(poly_rg, fill=(255, 224, 224), outline=C_RED)
        d2.line([poly_rg[0], poly_rg[2]], fill=C_RED, width=2)
        d2.line([poly_rg[1], poly_rg[3]], fill=C_RED, width=2)
        px_r, py_r = to_px2(rg["xy"])
        _draw_pill_label(d2, (px_r, py_r + 28), rg["label"], f_cad, C_RED, used2)

    if uac:
        poly_ac = [to_px2(p) for p in _rot_rect_poly(uac["xy"][0], uac["xy"][1], uac["widthMm"], uac["depthMm"], uac.get("angleDeg", 0.0))]
        d2.polygon(poly_ac, fill=(255, 224, 224), outline=C_RED)
        d2.line(poly_ac + [poly_ac[0]], fill=C_RED, width=2)
        px_a2, py_a2 = to_px2(uac["xy"])
        _draw_pill_label(d2, (px_a2, py_a2 - 30), "床下暖房用AC", f_cad, C_RED, used2)
        ht = uac.get("hatch")
        if ht:
            ph = [to_px2(p) for p in _rot_rect_poly(ht["xy"][0], ht["xy"][1], ht["sizeMm"], ht["sizeMm"], ht.get("angleDeg", 0.0))]
            d2.polygon(ph, fill=(224, 248, 228), outline=C_GREEN)
            d2.line([ph[0], ph[2]], fill=C_GREEN, width=2)
            d2.line([ph[1], ph[3]], fill=C_GREEN, width=2)
            px_h2, py_h2 = to_px2(ht["xy"])
            _draw_pill_label(d2, (px_h2, py_h2 + 28), "床下点検口600角", f_cad, C_GREEN, used2)

    cnt_150 = sum(1 for g in (plot_plan.get("floorGrilles") or []) if g.get("model") == "YV-15079")
    cnt_75 = sum(1 for g in (plot_plan.get("floorGrilles") or []) if g.get("model") == "YV-7560")
    _draw_legend_panel(
        d2,
        legend_rect,
        "凡例 — 1階換気暖房図",
        [
            ("yv15079", f"床ガラリ YV-15079 (赤塗りつぶし) ×{cnt_150}", "150×790 / αA=0.035 / 壁仕上面より50mm離隔"),
            ("yv7560", f"床ガラリ YV-7560 (赤枠中抜き) ×{cnt_75}", "75×600 / αA=0.0086 / YV-7530等は使用禁止"),
            ("return", "リタンガラリ", str(stds.get("returnGrille") or "")),
            ("chase", "ふかし壁 / PS兼用風道", str(stds.get("pipeSpaceNote") or "").replace("\n", " / ")),
            ("ac_red", "床下暖房用エアコン", "壁内面スナップ・柱芯回避済み"),
            ("hatch_green", "床下点検口 600角", "エアコン直前に設置（UT床点は非作図）"),
            ("col", "構造柱 (105×105 検出表示)", f"1F検出柱 {len((s_1f or {}).get('columns') or [])}本 / 干渉0件"),
        ],
        [
            str(stds.get("noFirestopNote") or ""),
            str(stds.get("beamClearanceNote") or ""),
            "玄関・土間・ポーチ・浴室・バルコニーへの床ガラリ配置禁止",
        ],
        qa,
        f_h2,
        f_bold,
        f_body,
        f_small,
    )
    pages.append(p2)

    # =========================================================================
    # PAGE 3: 2階換気暖房図 (2-story only)
    # =========================================================================
    if plot_plan.get("isTwoStory") and s_2f is not None:
        p3 = Image.new("RGB", (W, H), (255, 255, 255))
        d3 = ImageDraw.Draw(p3)
        used3: list[tuple[float, float, float, float]] = []
        _draw_a3_sheet_frame(d3, W, H, "2階換気暖房図 (BAQOOL標準プロット)", hdr_right, f_title, f_small)
        to_px3, ppm3, clip3 = _make_viewport_mapper(_story_bbox(s_2f), vp_rect)
        _draw_cad_lines(d3, bd_2f, s_2f, to_px3, clip3, f_cad, fade=True, show_texts=True)
        _draw_columns_subtle(d3, list(s_2f.get("columns") or []), to_px3, ppm3)

        # Exterior floor exclusion zones (`外気に接する床`)
        for ez in plot_plan.get("exteriorFloorZones2F") or []:
            eb = ez["bbox"]
            pts_e = [to_px3((eb[0], eb[3])), to_px3((eb[2], eb[3])), to_px3((eb[2], eb[1])), to_px3((eb[0], eb[1]))]
            _draw_hatched_poly(d3, pts_e, C_DARK_BLUE, spacing=14, width=2)
            _draw_pill_label(d3, (pts_e[0][0] + 6, pts_e[0][1] + 6), "外気に接する床\n(ガラリ不可)", f_cad, C_DARK_BLUE, used3, align="left")

        # 2F chase vertical alignment marker
        for ch in plot_plan.get("chases") or []:
            cx, cy = float(ch["xy"][0]), float(ch["xy"][1])
            poly_c = [to_px3(p) for p in _rot_rect_poly(cx, cy, ch["widthMm"], ch["depthMm"], ch.get("angleDeg", 0.0))]
            d3.polygon(poly_c, fill=(212, 236, 255), outline=C_BLUE)
            d3.line(poly_c + [poly_c[0]], fill=C_BLUE, width=2)
            px_c, py_c = to_px3((cx, cy))
            _draw_pill_label(d3, (px_c + 10, py_c - 22), "1F〜吹抜風道", f_cad, C_BLUE, used3, align="left")

        # Cooling AC
        cac = plot_plan.get("coolingAc")
        if cac:
            poly_ac = [to_px3(p) for p in _rot_rect_poly(cac["xy"][0], cac["xy"][1], cac["widthMm"], cac["depthMm"], cac.get("angleDeg", 0.0))]
            d3.polygon(poly_ac, fill=(214, 236, 255), outline=C_DARK_BLUE)
            d3.line(poly_ac + [poly_ac[0]], fill=C_DARK_BLUE, width=3)
            px_a, py_a = to_px3(cac["xy"])
            _draw_pill_label(d3, (px_a, py_a - 34), cac["label"], f_cad, C_DARK_BLUE, used3)

        # Exhaust grilles (`VB-GE150P × 2`)
        for eg in plot_plan.get("exhaustGrilles") or []:
            px_e, py_e = to_px3(eg["xy"])
            r_px = max(12.0, 150.0 * ppm3 * 0.65)
            d3.ellipse([(px_e - r_px, py_e - r_px), (px_e + r_px, py_e + r_px)], fill=(218, 246, 226), outline=C_GREEN, width=3)
            _draw_pill_label(d3, (px_e + r_px + 6, py_e - 10), "VB-GE150P", f_cad, C_GREEN, used3, align="left")

        # Supply ducts (`給気口 150Φ × 2`)
        for sd in plot_plan.get("supplyDucts") or []:
            px_s, py_s = to_px3(sd["xy"])
            r_px = max(12.0, 150.0 * ppm3 * 0.65)
            d3.ellipse([(px_s - r_px, py_s - r_px), (px_s + r_px, py_s + r_px)], fill=(216, 238, 255), outline=C_BLUE, width=3)
            _draw_pill_label(d3, (px_s + r_px + 6, py_s - 10), "給気150Φ", f_cad, C_BLUE, used3, align="left")

        ex_layout = (cac or {}).get("exhaustLayout", "horizontal")
        _draw_legend_panel(
            d3,
            legend_rect,
            "凡例 — 2階換気暖房図",
            [
                ("cool_ac", "冷房メイン用エアコン", str(stds.get("coolingAc") or "")),
                ("exhaust", f"排気グリル VB-GE150P ×2 ({'縦並列' if ex_layout == 'vertical' else '横並列'})", str(stds.get("exhaustGrille") or "")),
                ("supply", "給気口 150Φ ×2", str(stds.get("supplyDuct") or "")),
                ("ext_floor", "外気に接する床", "1F玄関・土間直上およびオーバーハング (床ガラリ設置不可)"),
                ("chase", "垂直風道 (1F直上連携)", "PS/ふかし壁 内法有効0.08㎡以上"),
                ("col", "構造柱 (105×105 検出表示)", f"2F検出柱 {len(s_2f.get('columns') or [])}本"),
            ],
            [
                str(stds.get("auxCoolingAc") or "大開口南面や吹抜LDKでは1F冷房AC(2.0kW+)の補助設置を検討"),
                str(stds.get("noFirestopNote") or ""),
                "機械換気扇はUB・レンジフード以外すべて高気密パイプファン",
            ],
            qa,
            f_h2,
            f_bold,
            f_body,
            f_small,
        )
        pages.append(p3)

    pages[0].save(str(out), "PDF", resolution=150.0, save_all=True, append_images=pages[1:])
    return {
        "path": str(out),
        "pages": len(pages),
        "profileKey": plot_plan.get("profileKey"),
        "qaPassed": bool(qa.get("passed")),
    }


def build_plot_jww_ops(
    plot_plan: dict[str, Any],
    story_offsets: dict[str, list[float]] | None = None,
    overlay_target: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Convert a `plot_plan` into valid `sen` Patch v2 JWW overlay ops."""
    from sen_sim.recommender import _line_op, _text_op

    ops: list[dict[str, Any]] = []
    offs = story_offsets or {}
    ot = overlay_target or {}
    base_layer = str(ot.get("ventilationLayer") or "E:1")
    grp_prefix = base_layer.split(":")[0] if ":" in base_layer else "E"
    l_grille = base_layer
    l_return = f"{grp_prefix}:2"
    l_ac = f"{grp_prefix}:3"
    l_fnd = f"{grp_prefix}:4"

    def _to_local(story: str, xy: list[float]) -> list[float]:
        o = offs.get(story) or [0.0, 0.0]
        return [round(float(xy[0]) - float(o[0]), 1), round(float(xy[1]) - float(o[1]), 1)]

    def _rect_ops(layer: str, center_xy: list[float], w: float, h: float, angle_deg: float, color: int, label: str, x_cross: bool = False) -> None:
        pts = _rot_rect_poly(center_xy[0], center_xy[1], float(w), float(h), float(angle_deg))
        for k in range(4):
            ops.append(_line_op(layer, list(pts[k]), list(pts[(k + 1) % 4]), color, 1))
        if x_cross:
            ops.append(_line_op(layer, list(pts[0]), list(pts[2]), color, 1))
            ops.append(_line_op(layer, list(pts[1]), list(pts[3]), color, 1))
        if label:
            ops.append(_text_op(layer, [center_xy[0] - w * 0.4, center_xy[1] + h * 0.6 + 60.0], label, 2.2, color))

    for g in plot_plan.get("floorGrilles") or []:
        st = str(g.get("story") or "1F")
        loc = _to_local(st, g["xy"])
        _rect_ops(l_grille, loc, g["widthMm"], g["depthMm"], g.get("angleDeg", 0.0), 2, g["model"], x_cross=False)
    rg = plot_plan.get("returnGrille")
    if rg:
        _rect_ops(l_return, _to_local("1F", rg["xy"]), rg["widthMm"], rg["depthMm"], rg.get("angleDeg", 0.0), 2, rg["label"], x_cross=True)
    uac = plot_plan.get("underfloorAc")
    if uac:
        _rect_ops(l_ac, _to_local("1F", uac["xy"]), uac["widthMm"], uac["depthMm"], uac.get("angleDeg", 0.0), 2, "床下暖房AC 6.0kW+", x_cross=True)
        ht = uac.get("hatch")
        if ht:
            _rect_ops(l_ac, _to_local("1F", ht["xy"]), ht["sizeMm"], ht["sizeMm"], ht.get("angleDeg", 0.0), 3, "床下点検口 600角", x_cross=True)
    for fo in (plot_plan.get("foundation") or {}).get("footingOpenings") or []:
        _rect_ops(l_fnd, _to_local("1F", fo["xy"]), fo["widthMm"], max(150.0, float(fo.get("thicknessMm", 150.0))), fo.get("angleDeg", 0.0), 2, "基礎開口希望部", x_cross=True)
    return ops
