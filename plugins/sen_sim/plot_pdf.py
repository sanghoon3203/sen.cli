"""Authentic A3 1:50 BAQOOL `換気暖房プロット図` PDF renderer & Patch v2 JWW ops builder.

Matches the official BAQOOL plot drawing layout (full-bleed CAD plan, compact
bottom-left legend, bottom-center boxed title, outer-margin red/blue leader
callout boxes, soft translucent green `布基礎` highlight, zero dashboard sidebar,
and zero fake customer names or cartoon zone boxes):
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
    _find_font,
    _safe_text,
    _text_size,
)

# Official BAQOOL plot palette (RGB)
C_RED = (224, 20, 24)
C_BLUE = (0, 118, 224)
C_DARK_BLUE = (0, 86, 194)
C_GREEN = (0, 156, 48)
C_NEON_GREEN = (57, 218, 80)
C_TEAL = (0, 168, 178)
C_BLACK = (24, 26, 30)
C_MUTED = (96, 104, 116)
C_BORDER = (190, 198, 208)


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
    pad_mm: float = 900.0,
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


def _draw_arrow_head(draw, p0: tuple[float, float], p1: tuple[float, float], color: tuple[int, int, int], size: float = 14.0) -> None:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    L = math.hypot(dx, dy)
    if L < 1e-3:
        return
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux
    tip = p1
    base1 = (p1[0] - ux * size + nx * size * 0.42, p1[1] - uy * size + ny * size * 0.42)
    base2 = (p1[0] - ux * size - nx * size * 0.42, p1[1] - uy * size - ny * size * 0.42)
    draw.polygon([tip, base1, base2], fill=color)


def _draw_hatched_rect(
    draw,
    pts_px: list[tuple[float, float]],
    color: tuple[int, int, int],
    spacing: int = 14,
    width: int = 2,
    fill_rgba: tuple[int, int, int, int] | None = None,
) -> None:
    if len(pts_px) < 3:
        return
    if fill_rgba is not None:
        draw.polygon(pts_px, fill=fill_rgba[:3] if len(fill_rgba) == 4 else fill_rgba)
    xs = [p[0] for p in pts_px]
    ys = [p[1] for p in pts_px]
    x0, x1 = int(min(xs)), int(max(xs))
    y0, y1 = int(min(ys)), int(max(ys))
    span = (x1 - x0) + (y1 - y0)
    for d in range(0, span + 1, max(6, spacing)):
        pa_x = x0 + d
        pa_y = y0
        pb_x = x0
        pb_y = y0 + d
        s0x, s0y = (pa_x, pa_y) if pa_x <= x1 else (x1, y0 + (pa_x - x1))
        s1x, s1y = (pb_x, pb_y) if pb_y <= y1 else (x0 + (pb_y - y1), y1)
        if s0x >= x0 - 1 and s0y <= y1 + 1 and s1x <= x1 + 1 and s1y >= y0 - 1:
            draw.line([(s0x, s0y), (s1x, s1y)], fill=color, width=width)
    draw.line(pts_px + [pts_px[0]], fill=color, width=max(2, width))


def _draw_cad_lines(
    draw,
    backdrop: dict[str, Any] | None,
    story_meta: dict[str, Any] | None,
    to_px,
    clip_mm: tuple[float, float, float, float],
    font_cad,
    fade_factor: float = 0.22,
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
        base = JWW_CAD_RGB.get(col_id, (68, 74, 82))
        rgb = tuple(int(c + (255 - c) * fade_factor) for c in base)
        p0, p1 = to_px(b0), to_px(b1)
        if sty >= 2:
            lx, ly = p1[0] - p0[0], p1[1] - p0[1]
            L = math.hypot(lx, ly)
            if L > 12.0:
                step = 10.0
                steps = min(80, int(L / step))
                for k in range(0, steps, 2):
                    t0, t1 = k / steps, min(1.0, (k + 1) / steps)
                    draw.line([(p0[0] + lx * t0, p0[1] + ly * t0), (p0[0] + lx * t1, p0[1] + ly * t1)], fill=rgb, width=1)
                continue
        draw.line([p0, p1], fill=rgb, width=1)

    for arc in backdrop.get("arcs") or []:
        if len(arc) < 6:
            continue
        bc = to_bld(float(arc[0]), float(arc[1]))
        if bc[0] < cx0 or bc[0] > cx1 or bc[1] < cy0 or bc[1] > cy1:
            continue
        r_b = float(arc[2]) * sc
        start, sweep = float(arc[3]), float(arc[4])
        base = JWW_CAD_RGB.get(int(arc[5]), (96, 102, 112))
        rgb = tuple(int(c + (255 - c) * (fade_factor + 0.06)) for c in base)
        steps = max(6, min(28, int(abs(sweep) / (math.pi / 12)) + 1))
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
            if not txt or len(txt) > 18:
                continue
            px, py = to_px(bt)
            draw.text((px, py - 7), txt, fill=(64, 70, 80), font=font_cad)


def _draw_callout_box(
    draw,
    box_rect: tuple[float, float, float, float],
    text: str,
    font,
    color: tuple[int, int, int],
    target_pt: tuple[float, float] | None = None,
    line_w: int = 3,
    line_gap: int = 8,
) -> None:
    """Draw an authentic outer-margin BAQOOL callout box with optional leader arrow."""
    x0, y0, x1, y1 = box_rect
    draw.rectangle([(x0, y0), (x1, y1)], fill=(255, 255, 255), outline=color, width=line_w)
    lines = [_safe_text(ln) for ln in str(text).split("\n") if ln.strip()]
    cy = y0 + 12
    for ln in lines:
        draw.text((x0 + 14, cy), ln, fill=color, font=font)
        _, lh = _text_size(draw, ln, font)
        cy += lh + line_gap
    if target_pt is not None:
        # Attach leader from the nearest midpoint of the box edge
        anchors = [
            (x0, (y0 + y1) * 0.5),
            (x1, (y0 + y1) * 0.5),
            ((x0 + x1) * 0.5, y0),
            ((x0 + x1) * 0.5, y1),
        ]
        src = min(anchors, key=lambda a: math.hypot(a[0] - target_pt[0], a[1] - target_pt[1]))
        draw.line([src, target_pt], fill=color, width=3)
        _draw_arrow_head(draw, src, target_pt, color, 15.0)


def _draw_bottom_title_and_stamp(
    draw,
    W: int,
    H: int,
    title_box: str,
    meta_line: str,
    qa: dict[str, Any],
    f_title,
    f_small,
    f_badge,
) -> None:
    # Subtle top-right metadata line (filename / UA / area) — zero banner clutter
    mw, _ = _text_size(draw, _safe_text(meta_line), f_small)
    draw.text((W - 56 - mw, 28), _safe_text(meta_line), fill=C_MUTED, font=f_small)

    # Bottom-center boxed CAD sheet title (matches `1階平面詳細図 S=1/50`)
    tw, th = _text_size(draw, _safe_text(title_box), f_title)
    bw, bh = tw + 68, th + 26
    bx0 = (W - bw) * 0.5
    by0 = H - bh - 38
    draw.rectangle([(bx0, by0), (bx0 + bw, by0 + bh)], fill=(255, 255, 255), outline=C_BLACK, width=3)
    draw.text((bx0 + 34, by0 + 12), _safe_text(title_box), fill=C_BLACK, font=f_title)

    # Compact bottom-right QA stamp (NO fake customer/company name)
    qa_ok = bool(qa.get("passed"))
    st_color = C_GREEN if qa_ok else C_RED
    st_txt = (
        f"幾何検証 PASS  柱干渉{qa.get('columnCollisions', 0)} / 壁誤差{qa.get('wallSnapMaxErrMm', 0)}mm / 基礎開口芯ずれ{qa.get('footingOpeningOffWallCount', 0)}"
        if qa_ok
        else f"幾何検証 要確認  {', '.join(qa.get('reasons') or [])[:48]}"
    )
    sw, sh = _text_size(draw, _safe_text(st_txt), f_badge)
    sx0 = W - sw - 80
    sy0 = H - sh - 54
    draw.rectangle([(sx0, sy0), (W - 44, H - 30)], fill=(255, 255, 255), outline=st_color, width=3)
    draw.text((sx0 + 18, sy0 + 12), _safe_text(st_txt), fill=st_color, font=f_badge)


def _draw_p1_compact_legend(draw, x: float, y_bottom: float, entries: list[tuple[str, str]], f_leg) -> None:
    """Authentic bottom-left 5-row symbol legend matching BAQOOL `床下換気暖房図`."""
    row_h = 34
    y0 = y_bottom - len(entries) * row_h
    for idx, (sym, label) in enumerate(entries):
        sy = y0 + idx * row_h
        sx = x
        if sym == "duct":
            draw.line([(sx, sy + 10), (sx + 48, sy + 10)], fill=C_BLUE, width=2)
            draw.line([(sx, sy + 17), (sx + 48, sy + 17)], fill=C_BLUE, width=2)
        elif sym == "fp":
            draw.rectangle([(sx, sy + 5), (sx + 48, sy + 22)], fill=(214, 244, 248), outline=C_TEAL, width=2)
            draw.line([(sx, sy + 22), (sx + 18, sy + 5)], fill=C_TEAL, width=1)
            draw.line([(sx + 18, sy + 22), (sx + 36, sy + 5)], fill=C_TEAL, width=1)
        elif sym == "footing_open":
            draw.rectangle([(sx, sy + 5), (sx + 48, sy + 22)], outline=C_RED, width=2)
            draw.line([(sx, sy + 5), (sx + 48, sy + 22)], fill=C_RED, width=2)
            draw.line([(sx, sy + 22), (sx + 48, sy + 5)], fill=C_RED, width=2)
        elif sym == "ac_red":
            draw.rectangle([(sx, sy + 4), (sx + 48, sy + 23)], fill=(255, 255, 255), outline=C_RED, width=2)
            draw.line([(sx, sy + 4), (sx + 48, sy + 23)], fill=C_RED, width=2)
        elif sym == "hatch_green":
            draw.rectangle([(sx + 6, sy + 1), (sx + 42, sy + 27)], fill=(255, 255, 255), outline=C_GREEN, width=2)
            draw.line([(sx + 6, sy + 1), (sx + 42, sy + 27)], fill=C_GREEN, width=2)
            draw.line([(sx + 6, sy + 27), (sx + 42, sy + 1)], fill=C_GREEN, width=2)
        elif sym == "nuno":
            draw.line([(sx, sy + 13), (sx + 48, sy + 13)], fill=C_NEON_GREEN, width=7)
        draw.text((sx + 66, sy + 3), _safe_text(label), fill=C_BLUE if sym in ("duct", "fp") else (C_GREEN if sym == "hatch_green" else C_RED), font=f_leg)


def _draw_inline_symbol_key(draw, x: float, y: float, items: list[tuple[str, str]], f_leg, max_x: float = 960.0) -> None:
    """Compact horizontal (wrapping cleanly to 2 rows if needed) symbol key for Pages 2 & 3."""
    cx = x
    cy = y
    for sym, label in items:
        tw, _ = _text_size(draw, _safe_text(label), f_leg)
        cw = 40 if sym in ("yv15079", "yv7560", "fukashi", "cool_ac") else 32
        if cx > x and (cx + cw + tw) > max_x:
            cx = x
            cy += 28
        if sym == "yv15079":
            draw.rectangle([(cx, cy + 4), (cx + 32, cy + 16)], fill=C_RED, outline=C_RED, width=2)
        elif sym == "yv7560":
            draw.rectangle([(cx, cy + 5), (cx + 32, cy + 15)], fill=(255, 255, 255), outline=C_RED, width=2)
        elif sym == "fukashi":
            draw.rectangle([(cx, cy + 4), (cx + 32, cy + 16)], fill=C_BLUE, outline=C_BLUE, width=2)
        elif sym == "ps":
            draw.polygon([(cx, cy + 18), (cx + 24, cy + 18), (cx, cy + 2)], fill=C_BLUE, outline=C_BLUE)
        elif sym == "supply":
            draw.ellipse([(cx + 4, cy + 1), (cx + 24, cy + 21)], fill=(214, 238, 255), outline=C_BLUE, width=2)
        elif sym == "exhaust":
            draw.rectangle([(cx + 2, cy + 1), (cx + 22, cy + 21)], fill=(255, 255, 255), outline=C_GREEN, width=2)
            draw.ellipse([(cx + 5, cy + 4), (cx + 19, cy + 18)], fill=(255, 255, 255), outline=C_GREEN, width=2)
        elif sym == "pipefan":
            draw.ellipse([(cx + 2, cy + 1), (cx + 22, cy + 21)], fill=(255, 255, 255), outline=C_GREEN, width=2)
            draw.ellipse([(cx + 7, cy + 6), (cx + 17, cy + 16)], outline=C_GREEN, width=2)
        elif sym == "cool_ac":
            draw.rectangle([(cx, cy + 4), (cx + 32, cy + 16)], fill=(218, 238, 255), outline=C_DARK_BLUE, width=2)
        draw.text((cx + cw, cy + 1), _safe_text(label), fill=C_BLACK, font=f_leg)
        cx += cw + tw + 18


def _draw_pipe_fan_symbol(draw, center: tuple[float, float], r_px: float) -> None:
    px, py = center
    draw.ellipse([(px - r_px, py - r_px), (px + r_px, py + r_px)], fill=(255, 255, 255), outline=C_GREEN, width=3)
    ri = r_px * 0.55
    draw.ellipse([(px - ri, py - ri), (px + ri, py + ri)], fill=(218, 248, 228), outline=C_GREEN, width=2)


def generate_plot_pdf(
    out_path: str | Path,
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    plot_plan: dict[str, Any],
) -> dict[str, Any]:
    """Render authentic full-bleed A3 1:50 BAQOOL `換気暖房プロット図` PDF (3p 2F, 2p 平屋)."""
    from PIL import Image, ImageDraw

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    W, H = PAGE_W, PAGE_H
    f_title = _find_font(30, bold=True)
    f_callout = _find_font(22, bold=True)
    f_num = _find_font(24, bold=True)
    f_leg = _find_font(18, bold=True)
    f_small = _find_font(16, bold=False)
    f_badge = _find_font(16, bold=True)
    f_cad = _find_font(12, bold=False)

    asm = building_ir.get("assembly") or {}
    stories_map = {str(s.get("id")): s for s in (asm.get("stories") or [])}
    s_1f = stories_map.get("1F") or next((s for s in (asm.get("stories") or []) if s.get("kind") == "floor"), None)
    s_2f = stories_map.get("2F")
    fnd_data = asm.get("foundation") or {}
    plan_fnd_walls = (plot_plan.get("foundation") or {}).get("footingWalls")
    footing_walls = list(plan_fnd_walls if plan_fnd_walls is not None else (fnd_data.get("footingWalls") or []))
    bd_1f = _match_backdrop(building_ir, s_1f)
    bd_2f = _match_backdrop(building_ir, s_2f)

    fname = os.path.basename(str(building_ir.get("fileName") or "drawing.jww"))
    ua = uval.get("uaValueWM2K", 0.0)
    grade = uval.get("insulationGrade", "-")
    profile_lbl = plot_plan.get("profileLabel", "床下エアコン用")
    qa = plot_plan.get("qa") or {}
    stds = plot_plan.get("standards") or {}
    meta_line = f"{fname}  |  {profile_lbl}  |  UA={ua} ({grade})  |  延床 {plot_plan.get('totalAreaM2', 0)}㎡  |  基礎立上り {len(footing_walls)}本"

    # Full-bleed viewport leaving clean outer margins for callout boxes & bottom title/legend
    vp_p1 = (200.0, 90.0, W - 200.0, H - 220.0)
    vp_p2 = (380.0, 145.0, W - 260.0, H - 175.0)
    vp_p3 = (320.0, 150.0, W - 340.0, H - 165.0)

    def _story_bbox(st: dict[str, Any] | None) -> tuple[float, float, float, float]:
        if st and st.get("bbox"):
            b = st["bbox"]
            return (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        return (0.0, 0.0, 9100.0, 7280.0)

    pages: list[Any] = []
    rg = plot_plan.get("returnGrille")
    uac = plot_plan.get("underfloorAc")
    aux_ac = plot_plan.get("auxCoolingAc1F")
    chases = list(plot_plan.get("chases") or [])
    grilles_all = list(plot_plan.get("floorGrilles") or [])
    grilles_1f = [g for g in grilles_all if str(g.get("story") or "1F") == "1F"]
    grilles_2f = [g for g in grilles_all if str(g.get("story") or "1F") == "2F"]
    supply_ducts = list(plot_plan.get("supplyDucts") or [])
    pipe_fans = list(plot_plan.get("pipeFans") or [])
    fp_bboxes = list((plot_plan.get("foundation") or {}).get("fpBoardBboxes") or [])
    if not fp_bboxes and (plot_plan.get("foundation") or {}).get("fpBoardBbox"):
        fp_bboxes = [(plot_plan.get("foundation") or {})["fpBoardBbox"]]

    # =========================================================================
    # PAGE 1: 床下換気暖房図 (full-bleed 1:50 + translucent neon-green 布基礎)
    # =========================================================================
    p1_base = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    d1_base = ImageDraw.Draw(p1_base)
    to_px1, ppm1, clip1 = _make_viewport_mapper(_story_bbox(s_1f), vp_p1)
    _draw_cad_lines(d1_base, bd_1f, s_1f, to_px1, clip1, f_cad, fade_factor=0.18, show_texts=True)

    # Translucent neon-green highlighter ONLY on structured footingWalls (matches `ref_p1.png`)
    hl_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d_hl = ImageDraw.Draw(hl_layer)
    for fw in footing_walls or []:
        p0, p1 = to_px1(fw["a"]), to_px1(fw["b"])
        w_px = max(10, int(150.0 * ppm1 * 1.15)) if fw.get("isExterior") else max(8, int(130.0 * ppm1 * 1.0))
        d_hl.line([p0, p1], fill=(57, 224, 80, 108), width=w_px)
    # Translucent cyan-teal `FP板 t=100mm` enclosing return chamber + supply-duct channel
    for fbb in fp_bboxes:
        pa = to_px1((fbb[0], fbb[3]))
        pb = to_px1((fbb[2], fbb[1]))
        x0, x1 = min(pa[0], pb[0]), max(pa[0], pb[0])
        y0, y1 = min(pa[1], pb[1]), max(pa[1], pb[1])
        d_hl.rectangle([(x0, y0), (x1, y1)], fill=(0, 180, 196, 86), outline=(0, 148, 172, 235), width=3)
    p1_rgba = Image.alpha_composite(p1_base, hl_layer)
    p1 = p1_rgba.convert("RGB")
    d1 = ImageDraw.Draw(p1)

    # `(仮)床下ダクト経路`: blue double-line arrows from `1F` exterior `給気口` -> `リタンガラリ 600角`
    dpath = (plot_plan.get("foundation") or {}).get("ductPath") or []
    if len(dpath) >= 2:
        pts_d = [to_px1(p) for p in dpath]
        for i in range(len(pts_d) - 1):
            a, b = pts_d[i], pts_d[i + 1]
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 4.0:
                continue
            nx, ny = -dy / L * 7.0, dx / L * 7.0
            d1.line([(a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny)], fill=C_BLUE, width=4)
            d1.line([(a[0] - nx, a[1] - ny), (b[0] - nx, b[1] - ny)], fill=C_BLUE, width=4)
            mid_m = ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5)
            if L > 60.0:
                _draw_arrow_head(d1, a, mid_m, C_BLUE, 14.0)

    # 1F exterior `給気口 150Φ×2` anchor circles on Page 1 too (shows where duct enters foundation)
    for sd in supply_ducts:
        px_s, py_s = to_px1(sd["xy"])
        r_s = max(9.0, 150.0 * ppm1 * 0.55)
        d1.ellipse([(px_s - r_s, py_s - r_s), (px_s + r_s, py_s + r_s)], fill=(216, 238, 255), outline=C_BLUE, width=3)

    # `基礎開口希望部` (red X boxes across EVERY interior footing-wall bay divider)
    for fo in (plot_plan.get("foundation") or {}).get("footingOpenings") or []:
        poly_fo = [to_px1(p) for p in _rot_rect_poly(fo["xy"][0], fo["xy"][1], fo["widthMm"], max(180.0, fo.get("thicknessMm", 150.0) * 1.4), fo.get("angleDeg", 0.0))]
        d1.polygon(poly_fo, fill=(255, 255, 255), outline=C_RED)
        d1.line(poly_fo + [poly_fo[0]], fill=C_RED, width=3)
        d1.line([poly_fo[0], poly_fo[2]], fill=C_RED, width=2)
        d1.line([poly_fo[1], poly_fo[3]], fill=C_RED, width=2)

    # Return grille
    if rg:
        poly_rg = [to_px1(p) for p in _rot_rect_poly(rg["xy"][0], rg["xy"][1], rg["widthMm"], rg["depthMm"], rg.get("angleDeg", 0.0))]
        d1.polygon(poly_rg, fill=(255, 255, 255), outline=C_RED)
        d1.line(poly_rg + [poly_rg[0]], fill=C_RED, width=4)
        d1.line([poly_rg[0], poly_rg[2]], fill=C_RED, width=3)
        d1.line([poly_rg[1], poly_rg[3]], fill=C_RED, width=3)

    # Underfloor AC (red diagonal rect) + green-X `床下点検口 600角`
    if uac:
        poly_ac = [to_px1(p) for p in _rot_rect_poly(uac["xy"][0], uac["xy"][1], uac["widthMm"], uac["depthMm"], uac.get("angleDeg", 0.0))]
        d1.polygon(poly_ac, fill=(255, 255, 255), outline=C_RED)
        d1.line(poly_ac + [poly_ac[0]], fill=C_RED, width=4)
        d1.line([poly_ac[0], poly_ac[2]], fill=C_RED, width=3)
        ht = uac.get("hatch")
        if ht:
            ph = [to_px1(p) for p in _rot_rect_poly(ht["xy"][0], ht["xy"][1], ht["sizeMm"], ht["sizeMm"], ht.get("angleDeg", 0.0))]
            d1.polygon(ph, fill=(255, 255, 255), outline=C_GREEN)
            d1.line(ph + [ph[0]], fill=C_GREEN, width=3)
            d1.line([ph[0], ph[2]], fill=C_GREEN, width=2)
            d1.line([ph[1], ph[3]], fill=C_GREEN, width=2)
    for rad in plot_plan.get("underfloorRadiators") or []:
        pr = [to_px1(p) for p in _rot_rect_poly(rad["xy"][0], rad["xy"][1], rad["widthMm"], rad["depthMm"], rad.get("angleDeg", 0.0))]
        d1.polygon(pr, fill=(255, 224, 224), outline=C_RED)
        d1.line(pr + [pr[0]], fill=C_RED, width=3)

    _draw_p1_compact_legend(
        d1,
        64.0,
        H - 36.0,
        [
            ("duct", "(仮)床下ダクト経路"),
            ("fp", "FP板 t=100mm (給気室気密囲い)"),
            ("footing_open", f"基礎開口希望部 ({len((plot_plan.get('foundation') or {}).get('footingOpenings') or [])}ヶ所)"),
            ("ac_red", "床下暖房用エアコン(床下完全隠蔽・6.0kW以上・三菱製・寒冷地用)" if plot_plan.get("isFloorAc") else "床下放熱器 (UFN-200 / UFN-130)"),
            ("hatch_green", "床下点検口 600角"),
        ],
        f_leg,
    )
    _draw_bottom_title_and_stamp(d1, W, H, "1階平面詳細図 S=1/50 (床下換気暖房図)", meta_line, qa, f_title, f_small, f_badge)
    pages.append(p1)

    # =========================================================================
    # PAGE 2: 1階換気暖房図 (full-bleed 1:50 + outer-margin callout boxes)
    # =========================================================================
    p2 = Image.new("RGB", (W, H), (255, 255, 255))
    d2 = ImageDraw.Draw(p2)
    to_px2, ppm2, clip2 = _make_viewport_mapper(_story_bbox(s_1f), vp_p2)
    _draw_cad_lines(d2, bd_1f, s_1f, to_px2, clip2, f_cad, fade_factor=0.22, show_texts=True)

    # Floor grilles (`YV-15079` solid red, `YV-7560` hollow red) — NO pills inside rooms!
    for g in grilles_1f:
        poly_g = [to_px2(p) for p in _rot_rect_poly(g["xy"][0], g["xy"][1], g["widthMm"], g["depthMm"], g.get("angleDeg", 0.0))]
        is_solid = g.get("model") == "YV-15079"
        d2.polygon(poly_g, fill=C_RED if is_solid else (255, 255, 255), outline=C_RED)
        if not is_solid:
            d2.line(poly_g + [poly_g[0]], fill=C_RED, width=4)

    # Return grille
    if rg:
        poly_rg = [to_px2(p) for p in _rot_rect_poly(rg["xy"][0], rg["xy"][1], rg["widthMm"], rg["depthMm"], rg.get("angleDeg", 0.0))]
        d2.polygon(poly_rg, fill=(255, 255, 255), outline=C_RED)
        d2.line(poly_rg + [poly_rg[0]], fill=C_RED, width=4)
        d2.line([poly_rg[0], poly_rg[2]], fill=C_RED, width=3)
        d2.line([poly_rg[1], poly_rg[3]], fill=C_RED, width=3)

    # Chases: solid blue triangular `PS` or solid blue `ふかし壁` with bold blue `105` / `120`
    ps_target_px: tuple[float, float] | None = None
    fukashi_target_px: tuple[float, float] | None = None
    for ch in chases:
        cx, cy = float(ch["xy"][0]), float(ch["xy"][1])
        cw, cd = float(ch["widthMm"]), float(ch["depthMm"])
        px_c, py_c = to_px2((cx, cy))
        if ch.get("kind") == "ps_triangle":
            pts_t = [to_px2((cx - cw * 0.5, cy - cd * 0.5)), to_px2((cx + cw * 0.5, cy - cd * 0.5)), to_px2((cx - cw * 0.5, cy + cd * 0.5))]
            d2.polygon(pts_t, fill=C_BLUE, outline=C_DARK_BLUE)
            ps_target_px = (px_c, py_c)
        else:
            poly_c = [to_px2(p) for p in _rot_rect_poly(cx, cy, cw, max(cd, 105.0), ch.get("angleDeg", 0.0))]
            d2.polygon(poly_c, fill=C_BLUE, outline=C_DARK_BLUE)
            lbl_num = str(int(round(cd)))
            d2.text((px_c + 34, py_c - 18), lbl_num, fill=C_BLUE, font=f_num)
            if fukashi_target_px is None:
                fukashi_target_px = (px_c, py_c)

    # Red firestop oval on primary interior chase (or PS if no fukashi)
    fs_target = fukashi_target_px or ps_target_px
    if fs_target is not None:
        fx, fy = fs_target
        d2.ellipse([(fx - 26, fy - 42), (fx + 26, fy + 42)], outline=C_RED, width=4)
        _draw_callout_box(
            d2,
            (W * 0.34, 42.0, W * 0.34 + 455.0, 128.0),
            str(stds.get("noFirestopNote") or "こちらにファイヤーストップ材を\n入れないでください"),
            f_callout,
            C_RED,
            target_pt=(fx, fy - 42),
        )

    # PS 0.08㎡ 4-line blue callout box in outer bottom-left margin
    if ps_target_px is not None:
        _draw_callout_box(
            d2,
            (58.0, H - 305.0, 390.0, H - 150.0),
            str(stds.get("pipeSpaceNote") or "PSを空気経路と兼用\n配管・木下地を除いて\n内法有効面積0.08㎡確保\n床・天井貼りなし"),
            f_callout,
            C_DARK_BLUE,
            target_pt=ps_target_px,
        )

    # 1F exterior `給気口 150Φ×2` (blue double circles)
    for sd in supply_ducts:
        px_s, py_s = to_px2(sd["xy"])
        r_s = max(11.0, 150.0 * ppm2 * 0.6)
        d2.ellipse([(px_s - r_s, py_s - r_s), (px_s + r_s, py_s + r_s)], fill=(214, 238, 255), outline=C_BLUE, width=3)
        d2.ellipse([(px_s - r_s * 0.5, py_s - r_s * 0.5), (px_s + r_s * 0.5, py_s + r_s * 0.5)], outline=C_BLUE, width=2)

    # 1F `床下暖房用AC` (red outline) + green-X `床下点検口 600角`
    if uac:
        poly_ac = [to_px2(p) for p in _rot_rect_poly(uac["xy"][0], uac["xy"][1], uac["widthMm"], uac["depthMm"], uac.get("angleDeg", 0.0))]
        d2.polygon(poly_ac, fill=(255, 255, 255), outline=C_RED)
        d2.line(poly_ac + [poly_ac[0]], fill=C_RED, width=4)
        d2.line([poly_ac[0], poly_ac[2]], fill=C_RED, width=2)
        ht = uac.get("hatch")
        if ht:
            ph = [to_px2(p) for p in _rot_rect_poly(ht["xy"][0], ht["xy"][1], ht["sizeMm"], ht["sizeMm"], ht.get("angleDeg", 0.0))]
            d2.polygon(ph, fill=(255, 255, 255), outline=C_GREEN)
            d2.line(ph + [ph[0]], fill=C_GREEN, width=3)
            d2.line([ph[0], ph[2]], fill=C_GREEN, width=2)
            d2.line([ph[1], ph[3]], fill=C_GREEN, width=2)

    # 1F `補助冷房AC` (blue outline + nearest outer-margin blue callout box)
    if aux_ac:
        poly_aux = [to_px2(p) for p in _rot_rect_poly(aux_ac["xy"][0], aux_ac["xy"][1], aux_ac["widthMm"], aux_ac["depthMm"], aux_ac.get("angleDeg", 0.0))]
        d2.polygon(poly_aux, fill=(255, 255, 255), outline=C_DARK_BLUE)
        d2.line(poly_aux + [poly_aux[0]], fill=C_DARK_BLUE, width=4)
        px_aux, py_aux = to_px2(aux_ac["xy"])
        if px_aux < W * 0.5:
            box_aux = (58.0, H * 0.34, 372.0, H * 0.34 + 126.0)
        else:
            box_aux = (W - 372.0, H * 0.34, W - 58.0, H * 0.34 + 126.0)
        _draw_callout_box(
            d2,
            box_aux,
            str(aux_ac.get("label") or "冷房AC追加お願いします\n定格冷房能力2.0kW以上\nメーカー任意"),
            f_callout,
            C_DARK_BLUE,
            target_pt=(px_aux, py_aux),
        )

    # 1F `高気密パイプファン`
    for pf in [p for p in pipe_fans if p.get("story") == "1F"]:
        _draw_pipe_fan_symbol(d2, to_px2(pf["xy"]), max(10.0, 120.0 * ppm2 * 0.7))

    cnt_150_1f = sum(1 for g in grilles_1f if g.get("model") == "YV-15079")
    cnt_75_1f = sum(1 for g in grilles_1f if g.get("model") == "YV-7560")
    _draw_inline_symbol_key(
        d2,
        64.0,
        H - 108.0,
        [
            ("yv15079", f"YV-15079×{cnt_150_1f}"),
            ("yv7560", f"YV-7560×{cnt_75_1f}"),
            ("fukashi", "ふかし壁(105/外壁120)"),
            ("ps", "PS兼用(0.08㎡)"),
            ("supply", f"給気口150Φ×{len(supply_ducts)}"),
            ("pipefan", "高気密パイプファン"),
        ],
        f_small,
        max_x=W * 0.38,
    )
    _draw_bottom_title_and_stamp(d2, W, H, "1階平面詳細図 S=1/50 (1階換気暖房図)", meta_line, qa, f_title, f_small, f_badge)
    pages.append(p2)

    # =========================================================================
    # PAGE 3: 2階換気暖房図 (2-story only)
    # =========================================================================
    if plot_plan.get("isTwoStory") and s_2f is not None:
        p3 = Image.new("RGB", (W, H), (255, 255, 255))
        d3 = ImageDraw.Draw(p3)
        to_px3, ppm3, clip3 = _make_viewport_mapper(_story_bbox(s_2f), vp_p3)
        _draw_cad_lines(d3, bd_2f, s_2f, to_px3, clip3, f_cad, fade_factor=0.22, show_texts=True)

        # `外気に接する床` (blue diagonal hatch + bottom-right outer-margin callout)
        ext_zones = list(plot_plan.get("exteriorFloorZones2F") or [])
        for ez in ext_zones:
            eb = ez["bbox"]
            pts_e = [to_px3((eb[0], eb[3])), to_px3((eb[2], eb[3])), to_px3((eb[2], eb[1])), to_px3((eb[0], eb[1]))]
            _draw_hatched_rect(d3, pts_e, C_DARK_BLUE, spacing=13, width=2, fill_rgba=(216, 234, 255, 255))
        if ext_zones:
            eb0 = ext_zones[0]["bbox"]
            ez_tgt = to_px3(((eb0[0] + eb0[2]) * 0.5, (eb0[1] + eb0[3]) * 0.5))
            _draw_callout_box(
                d3,
                (W - 380.0, H - 310.0, W - 56.0, H - 210.0),
                str(stds.get("exteriorFloorNote") or "外気に接する床\n(床ガラリ設置不可範囲)"),
                f_callout,
                C_DARK_BLUE,
                target_pt=ez_tgt,
            )

        # Vertical chase alignment + red `梁下100mm` oval & top callout box
        beam_tgt_px: tuple[float, float] | None = None
        for ch in chases:
            cx, cy = float(ch["xy"][0]), float(ch["xy"][1])
            px_c, py_c = to_px3((cx, cy))
            if beam_tgt_px is None:
                beam_tgt_px = (px_c, py_c)
            if ch.get("kind") == "ps_triangle":
                pts_t = [to_px3((cx - ch["widthMm"] * 0.4, cy - ch["depthMm"] * 0.4)), to_px3((cx + ch["widthMm"] * 0.4, cy - ch["depthMm"] * 0.4)), to_px3((cx - ch["widthMm"] * 0.4, cy + ch["depthMm"] * 0.4))]
                d3.polygon(pts_t, fill=(214, 236, 255), outline=C_BLUE)
            else:
                poly_c = [to_px3(p) for p in _rot_rect_poly(cx, cy, ch["widthMm"], max(ch["depthMm"], 105.0), ch.get("angleDeg", 0.0))]
                d3.polygon(poly_c, fill=(214, 236, 255), outline=C_BLUE)
                d3.line(poly_c + [poly_c[0]], fill=C_BLUE, width=2)
        if beam_tgt_px is not None:
            bx, by = beam_tgt_px
            d3.ellipse([(bx - 28, by - 58), (bx + 28, by + 58)], outline=C_RED, width=4)
            _draw_callout_box(
                d3,
                (W * 0.36, 42.0, W * 0.36 + 440.0, 128.0),
                str(stds.get("beamClearanceNote") or "梁下空間は天井下地を除いて\n100mm以上確保をお願いします"),
                f_callout,
                C_RED,
                target_pt=(bx, by - 58),
            )

        # `2F 床ガラリ` (`YV-15079` solid red, `YV-7560` hollow red)
        for g in grilles_2f:
            poly_g = [to_px3(p) for p in _rot_rect_poly(g["xy"][0], g["xy"][1], g["widthMm"], g["depthMm"], g.get("angleDeg", 0.0))]
            is_solid = g.get("model") == "YV-15079"
            d3.polygon(poly_g, fill=C_RED if is_solid else (255, 255, 255), outline=C_RED)
            if not is_solid:
                d3.line(poly_g + [poly_g[0]], fill=C_RED, width=4)

        # `2F冷房AC` (blue rect)
        cac = plot_plan.get("coolingAc")
        if cac:
            poly_ac = [to_px3(p) for p in _rot_rect_poly(cac["xy"][0], cac["xy"][1], cac["widthMm"], cac["depthMm"], cac.get("angleDeg", 0.0))]
            d3.polygon(poly_ac, fill=(216, 238, 255), outline=C_DARK_BLUE)
            d3.line(poly_ac + [poly_ac[0]], fill=C_DARK_BLUE, width=4)

        # `VB-GE150P × 2` (green circle-in-square) + green exhaust duct arrows extending outside exterior wall!
        for eg in plot_plan.get("exhaustGrilles") or []:
            px_e, py_e = to_px3(eg["xy"])
            r_px = max(12.0, 150.0 * ppm3 * 0.65)
            d3.rectangle([(px_e - r_px, py_e - r_px), (px_e + r_px, py_e + r_px)], fill=(255, 255, 255), outline=C_GREEN, width=3)
            d3.ellipse([(px_e - r_px * 0.72, py_e - r_px * 0.72), (px_e + r_px * 0.72, py_e + r_px * 0.72)], fill=(255, 255, 255), outline=C_GREEN, width=3)
            exit_pt = eg.get("exhaustDuctExit")
            if exit_pt:
                p_out = to_px3(exit_pt)
                d3.line([(px_e, py_e), p_out], fill=C_GREEN, width=3)
                _draw_arrow_head(d3, (px_e, py_e), p_out, C_GREEN, 14.0)

        # 2F `高気密パイプファン`
        for pf in [p for p in pipe_fans if p.get("story") == "2F"]:
            _draw_pipe_fan_symbol(d3, to_px3(pf["xy"]), max(11.0, 125.0 * ppm3 * 0.7))

        # Top-left red `パラペット/軒の出` box when extracted
        p_notes = list(plot_plan.get("parapetNotes") or [])
        if p_notes:
            _draw_callout_box(
                d3,
                (58.0, 42.0, 340.0, 56.0 + max(1, len(p_notes)) * 34.0),
                "\n".join(p_notes[:4]),
                f_callout,
                C_RED,
                target_pt=None,
            )

        cnt_150_2f = sum(1 for g in grilles_2f if g.get("model") == "YV-15079")
        cnt_75_2f = sum(1 for g in grilles_2f if g.get("model") == "YV-7560")
        ex_layout = (cac or {}).get("exhaustLayout", "horizontal")
        _draw_inline_symbol_key(
            d3,
            64.0,
            H - 96.0,
            [
                ("yv15079", f"2F YV-15079×{cnt_150_2f}"),
                ("yv7560", f"2F YV-7560×{cnt_75_2f}"),
                ("cool_ac", f"冷房AC({(cac or {}).get('minKw', 2.8):.1f}kW+)"),
                ("exhaust", f"VB-GE150P×2({'縦並列' if ex_layout == 'vertical' else '横並列'})"),
                ("pipefan", "高気密パイプファン"),
            ],
            f_small,
        )
        _draw_bottom_title_and_stamp(d3, W, H, "2階平面詳細図 S=1/50 (2階換気暖房図)", meta_line, qa, f_title, f_small, f_badge)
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
