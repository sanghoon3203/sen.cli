"""Automatic Multi-Page PDF Simulation & Recommendation Report Generator.

Generates a clean 2-page A3 Landscape PDF (`2480 x 1754` px @ 150 DPI via Pillow with
NFC-normalized cross-platform CJK font support, or pure-Python %PDF-1.4 vector fallback):
- Page 1: Story plans (1F / 2F) with 2.5D Sub-Zone temperature shading (Perimeter vs Core-Lower),
          window/door ticks, pill-badged airflow arrows (m3/h), collision-free room info cards,
          Option A/B/C grille markers, and temperature colorbar.
- Page 2: Envelope UA / etaAC / Insulation Grade breakdown, Winter & Summer Sub-Zone room tables
          with delivered thermal supply (W), Floor Grille Option A/B/C vs Near-Door comparison,
          and Design Review Gate summary.
"""
from __future__ import annotations

import math
import os
import unicodedata
from pathlib import Path
from typing import Any

from .physics import BuildingModel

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
    "hiragino sans gb.ttc",
    "applesdgothicneo.ttc",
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


def _discover_font_path(bold: bool = False) -> str | None:
    """Scan OS font folders using NFC normalization so macOS NFD Japanese filenames match."""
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
    for target in prefs:
        if target in found:
            return found[target]
    for k, fp in found.items():
        if "hiragino" in k or "noto" in k or "gothic" in k or "meiryo" in k or "ヒラギノ" in k:
            return fp
    return None


def _find_font(size: int, bold: bool = False):
    from PIL import ImageFont

    fp = _discover_font_path(bold=bold)
    if fp:
        try:
            return ImageFont.truetype(fp, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _safe_text(text: str, font) -> str:
    """Normalize symbols that often render as missing-glyph tofu boxes on CJK fonts."""
    out = (
        str(text)
        .replace("㎡", "m2")
        .replace("²", "2")
        .replace("³", "3")
        .replace("✕", "×")
        .replace("·", "・")
    )
    return out


def _temp_color(t_c: float, t_min: float, t_max: float) -> tuple[int, int, int]:
    """Smooth Blue -> Cyan -> Emerald -> Amber -> Coral colormap."""
    if t_max <= t_min:
        return (200, 225, 240)
    u = max(0.0, min(1.0, (t_c - t_min) / (t_max - t_min)))
    stops = [
        (0.00, (92, 148, 224)),
        (0.30, (124, 206, 226)),
        (0.55, (158, 224, 168)),
        (0.80, (246, 208, 120)),
        (1.00, (234, 126, 104)),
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


def _draw_arrow(draw, x0: float, y0: float, x1: float, y1: float, color: tuple[int, int, int], width: int = 3) -> None:
    dx, dy = x1 - x0, y1 - y0
    L = math.hypot(dx, dy)
    if L < 8.0:
        return
    ux, uy = dx / L, dy / L
    sx0, sy0 = x0 + 0.18 * dx, y0 + 0.18 * dy
    sx1, sy1 = x0 + 0.82 * dx, y0 + 0.82 * dy
    draw.line([(sx0, sy0), (sx1, sy1)], fill=color, width=width)
    head = min(14.0, L * 0.16)
    hx, hy = sx1 - ux * head, sy1 - uy * head
    nx, ny = -uy * head * 0.55, ux * head * 0.55
    draw.polygon([(sx1, sy1), (hx + nx, hy + ny), (hx - nx, hy - ny)], fill=color)


def _text_size(draw, text: str, font) -> tuple[int, int]:
    bb = draw.textbbox((0, 0), text, font=font)
    return (bb[2] - bb[0], bb[3] - bb[1])


def _draw_pill_label(draw, cx: float, cy: float, text: str, font, text_fill: tuple[int, int, int], bg_fill=(255, 255, 255), border=(160, 185, 215)) -> None:
    txt = _safe_text(text, font)
    tw, th = _text_size(draw, txt, font)
    pad_x, pad_y = 8, 4
    x0, y0 = cx - tw / 2.0 - pad_x, cy - th / 2.0 - pad_y
    x1, y1 = cx + tw / 2.0 + pad_x, cy + th / 2.0 + pad_y
    draw.rounded_rectangle([(x0, y0), (x1, y1)], radius=6, fill=bg_fill, outline=border, width=1)
    draw.text((cx - tw / 2.0, cy - th / 2.0 - 1), txt, fill=text_fill, font=font)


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
) -> None:
    from PIL import Image, ImageDraw

    W, H = 2480, 1754  # A3 Landscape @ 150 DPI
    f_title = _find_font(34, bold=True)
    f_h2 = _find_font(23, bold=True)
    f_body_bold = _find_font(19, bold=True)
    f_body = _find_font(19, bold=False)
    f_small = _find_font(16, bold=False)
    f_tiny = _find_font(14, bold=False)

    p1 = Image.new("RGB", (W, H), (249, 250, 252))
    d1 = ImageDraw.Draw(p1)

    # Header banner
    d1.rectangle([(0, 0), (W, 108)], fill=(24, 42, 68))
    fname = building_ir.get("fileName") or "drawing.jww"
    ua = uvalue_res.get("uaValueWM2K", 0.0)
    eta = uvalue_res.get("etaAC", 0.0)
    grade = uvalue_res.get("insulationGrade", "-")
    city = uvalue_res.get("city", "東京")
    d1.text((48, 20), _safe_text(f"sen.cli  L3 温熱・換気・床ガラリ配置解析レポート  [{fname}]", f_title), fill=(255, 255, 255), font=f_title)
    d1.text(
        (48, 68),
        _safe_text(f"地域: {city} (R{uvalue_res.get('region', 6)})  |  UA={ua} W/(m2・K) ({grade})  |  冷房期 ηAC={eta}%  |  フェーズ: {stage}", f_body),
        fill=(196, 222, 248),
        font=f_body,
    )
    gate_col = (46, 160, 92) if review_gate.get("passed") else (218, 68, 55)
    d1.rounded_rectangle([(W - 340, 24), (W - 44, 84)], radius=8, fill=gate_col)
    gtxt = _safe_text(f"GATE: {'PASS' if review_gate.get('passed') else '要確認 (REVIEW)'}", f_body_bold)
    gw, gh = _text_size(d1, gtxt, f_body_bold)
    d1.text((W - 192 - gw / 2.0, 54 - gh / 2.0 - 1), gtxt, fill=(255, 255, 255), font=f_body_bold)

    stories_order: list[str] = []
    for r in model.rooms:
        if r.story not in stories_order:
            stories_order.append(r.story)
    if not stories_order:
        stories_order = ["1F"]

    primary_sim = winter_res or summer_res or {"mode": "heating", "rooms": [], "flows": []}
    sim_by_ref = {r["ref"]: r for r in primary_sim.get("rooms", [])}
    recs_by_ref = {r["roomRef"]: r for r in recs.get("rooms", [])}

    t_min, t_max = (16.0, 25.0) if primary_sim.get("mode") == "heating" else (24.0, 31.0)
    panel_count = min(len(stories_order), 2)
    margin_x, top_y, bottom_y = 48, 134, H - 150
    panel_gap = 40
    panel_w = (W - 2 * margin_x - panel_gap * (panel_count - 1)) // max(panel_count, 1)
    panel_h = bottom_y - top_y

    for pi, sid in enumerate(stories_order[:2]):
        px0 = margin_x + pi * (panel_w + panel_gap)
        py0 = top_y
        d1.rectangle([(px0, py0), (px0 + panel_w, py0 + panel_h)], fill=(255, 255, 255), outline=(200, 210, 224), width=2)
        d1.rectangle([(px0, py0), (px0 + panel_w, py0 + 48)], fill=(236, 241, 248), outline=(200, 210, 224), width=1)
        d1.text((px0 + 18, py0 + 11), _safe_text(f"{sid}  2.5D サブゾーン温度分布 (ペリメーター帯 / 居住域コア) & 気流", f_h2), fill=(28, 44, 68), font=f_h2)

        s_rooms = [r for r in model.rooms if r.story == sid]
        if not s_rooms:
            continue
        bx0 = min(r.bbox_mm[0] for r in s_rooms) - 600.0
        by0 = min(r.bbox_mm[1] for r in s_rooms) - 600.0
        bx1 = max(r.bbox_mm[2] for r in s_rooms) + 600.0
        by1 = max(r.bbox_mm[3] for r in s_rooms) + 600.0
        cw = panel_w - 80
        ch = panel_h - 140
        scale = min(cw / max(bx1 - bx0, 1.0), ch / max(by1 - by0, 1.0))
        ox = px0 + 40 + (cw - (bx1 - bx0) * scale) / 2.0
        oy = py0 + 70 + (ch - (by1 - by0) * scale) / 2.0

        def map_pt(pt: tuple[float, float] | list[float]) -> tuple[float, float]:
            return (ox + (pt[0] - bx0) * scale, oy + (by1 - pt[1]) * scale)

        # Pass 1: Draw room fills, Core inset, window/doorway architectural ticks
        room_geom_px: dict[str, tuple[tuple[float, float], tuple[float, float], list[tuple[float, float]]]] = {}
        for r in s_rooms:
            sr = sim_by_ref.get(r.ref, {})
            t_perim = float(sr.get("perimeterTempC", 20.0))
            t_core = float(sr.get("coreLowerTempC", 21.0))
            c_perim = _temp_color(t_perim, t_min, t_max)
            c_core = _temp_color(t_core, t_min, t_max)

            p_tl = map_pt((r.bbox_mm[0], r.bbox_mm[3]))
            p_br = map_pt((r.bbox_mm[2], r.bbox_mm[1]))
            if len(r.polygon_mm) >= 3:
                poly_px = [map_pt(pt) for pt in r.polygon_mm]
                d1.polygon(poly_px, fill=c_perim, outline=(36, 48, 66), width=3)
            else:
                d1.rectangle([p_tl, p_br], fill=c_perim, outline=(36, 48, 66), width=3)

            rw_px = p_br[0] - p_tl[0]
            rh_px = p_br[1] - p_tl[1]
            ins_x = min(rw_px * 0.16, 480.0 * scale)
            ins_y = min(rh_px * 0.16, 480.0 * scale)
            if rw_px > 2.4 * ins_x and rh_px > 2.4 * ins_y:
                d1.rectangle(
                    [(p_tl[0] + ins_x, p_tl[1] + ins_y), (p_br[0] - ins_x, p_br[1] - ins_y)],
                    fill=c_core,
                    outline=(120, 140, 165),
                    width=1,
                )

            # Exterior window bar indicator
            if r.has_exterior:
                wx, wy = map_pt(r.window_pt_mm)
                if r.primary_ext_ori in ("N", "S"):
                    bar_w = min(rw_px * 0.36, 55.0)
                    d1.rectangle([(wx - bar_w / 2.0, wy - 4), (wx + bar_w / 2.0, wy + 4)], fill=(230, 248, 255), outline=(14, 124, 188), width=2)
                else:
                    bar_h = min(rh_px * 0.36, 55.0)
                    d1.rectangle([(wx - 4, wy - bar_h / 2.0), (wx + 4, wy + bar_h / 2.0)], fill=(230, 248, 255), outline=(14, 124, 188), width=2)

            # Doorway / exit tick
            ex_x, ex_y = map_pt(r.exit_pt_mm)
            d1.rectangle([(ex_x - 6, ex_y - 6), (ex_x + 6, ex_y + 6)], fill=(246, 178, 72), outline=(168, 98, 12), width=2)

            # Draw grille Option A/B/C markers and record pixel coords for collision avoidance
            pts_px: list[tuple[float, float]] = []
            rec = recs_by_ref.get(r.ref)
            if rec:
                opt_cols = {"A": (205, 38, 38), "B": (24, 108, 196), "C": (88, 102, 120)}
                for opt in rec.get("options", []):
                    gx, gy = map_pt(opt["xy"])
                    pts_px.append((gx, gy))
                    rad = 14 if opt["option"] == "A" else 11
                    col = opt_cols.get(opt["option"], (90, 90, 90))
                    d1.ellipse([(gx - rad, gy - rad), (gx + rad, gy + rad)], fill=col, outline=(255, 255, 255), width=2)
                    d1.text((gx + rad + 5, gy - 10), f"{opt['option']}", fill=col, font=f_body_bold)
            room_geom_px[r.ref] = (p_tl, p_br, pts_px)

        # Pass 2: Same-story airflow arrows with white pill labels
        r_by_ref = {r.ref: r for r in s_rooms}
        inter_story_notes: list[str] = []
        for fl in primary_sim.get("flows", []):
            ra = r_by_ref.get(fl["from"])
            rb = r_by_ref.get(fl["to"])
            if ra and rb:
                pa = map_pt(ra.centroid_mm)
                pb = map_pt(rb.centroid_mm)
                _draw_arrow(d1, pa[0], pa[1], pb[0], pb[1], (12, 92, 178), 3)
                mx, my = (pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0
                _draw_pill_label(d1, mx, my, f"{fl['m3h']:.0f} m3/h", f_tiny, (12, 72, 152))
            elif ra is not None or rb is not None:
                inter_story_notes.append(f"{fl['from']} -> {fl['to']}: {fl['m3h']:.0f} m3/h")

        # Pass 3: Collision-free rounded room summary cards placed away from A/B/C dots
        for r in s_rooms:
            sr = sim_by_ref.get(r.ref, {})
            t_perim = float(sr.get("perimeterTempC", 20.0))
            t_core = float(sr.get("coreLowerTempC", 21.0))
            p_tl, p_br, marker_pts = room_geom_px[r.ref]
            line1 = _safe_text(f"{r.name} ({r.area_m2:.1f}m2)", f_body_bold)
            line2 = _safe_text(f"居住:{t_core:.1f}℃  窓際:{t_perim:.1f}℃", f_small)
            line3 = _safe_text(f"上下差:{sr.get('verticalDeltaTC', 0.0):+.1f}℃  SC:{sr.get('shortCircuitPct', 0.0):.0f}%", f_tiny)
            w1, h1 = _text_size(d1, line1, f_body_bold)
            w2, h2 = _text_size(d1, line2, f_small)
            w3, h3 = _text_size(d1, line3, f_tiny)
            card_w = max(w1, w2, w3) + 24
            card_h = h1 + h2 + h3 + 22

            rw_px = p_br[0] - p_tl[0]
            rh_px = p_br[1] - p_tl[1]
            cx = (p_tl[0] + p_br[0]) / 2.0
            # Candidate card vertical centers: upper third, middle, lower third
            cy_mid = (p_tl[1] + p_br[1]) / 2.0
            pad_edge = max(card_h / 2.0 + 14.0, rh_px * 0.14)
            cands_y = [cy_mid]
            if rh_px > card_h + 60.0:
                cands_y = [p_tl[1] + pad_edge, cy_mid - rh_px * 0.16, cy_mid, cy_mid + rh_px * 0.16, p_br[1] - pad_edge]

            def slot_clearance(test_cy: float) -> float:
                x0, y0 = cx - card_w / 2.0, test_cy - card_h / 2.0
                x1, y1 = cx + card_w / 2.0, test_cy + card_h / 2.0
                if y0 < p_tl[1] + 8.0 or y1 > p_br[1] - 8.0:
                    return -1e6
                if not marker_pts:
                    return -abs(test_cy - cy_mid) * 0.01
                min_d = min(
                    math.hypot(max(x0 - mx, 0.0, mx - x1), max(y0 - my, 0.0, my - y1))
                    for mx, my in marker_pts
                )
                return min_d - abs(test_cy - cy_mid) * 0.02

            best_cy = max(cands_y, key=slot_clearance)
            c_x0 = cx - card_w / 2.0
            c_y0 = best_cy - card_h / 2.0
            d1.rounded_rectangle([(c_x0, c_y0), (c_x0 + card_w, c_y0 + card_h)], radius=8, fill=(252, 253, 255), outline=(170, 184, 204), width=1)
            d1.text((cx - w1 / 2.0, c_y0 + 7), line1, fill=(18, 28, 42), font=f_body_bold)
            d1.text((cx - w2 / 2.0, c_y0 + 7 + h1 + 4), line2, fill=(20, 34, 56), font=f_small)
            d1.text((cx - w3 / 2.0, c_y0 + 7 + h1 + h2 + 8), line3, fill=(68, 78, 96), font=f_tiny)

        if inter_story_notes:
            note_txt = _safe_text("階間・床下換気気流: " + "  |  ".join(inter_story_notes[:3]), f_tiny)
            d1.text((px0 + 18, py0 + panel_h - 32), note_txt, fill=(46, 68, 96), font=f_tiny)

    # Bottom colorbar & legend strip
    ly = H - 122
    d1.rectangle([(48, ly), (W - 48, H - 30)], fill=(255, 255, 255), outline=(200, 210, 224), width=2)
    d1.text((70, ly + 18), _safe_text(f"温度スケール ({t_min:.0f}℃ ~ {t_max:.0f}℃):", f_body_bold), fill=(30, 40, 56), font=f_body_bold)
    for k in range(100):
        tx = 365 + k * 5
        tc = t_min + (t_max - t_min) * (k / 99.0)
        d1.rectangle([(tx, ly + 18), (tx + 5, ly + 46)], fill=_temp_color(tc, t_min, t_max))
    d1.text((360, ly + 52), f"{t_min:.0f}℃", fill=(60, 70, 88), font=f_small)
    d1.text((850, ly + 52), f"{t_max:.0f}℃", fill=(60, 70, 88), font=f_small)
    d1.text(
        (955, ly + 22),
        _safe_text("凡例: 外枠=窓際温度 / 内枠=居住域コア  |  水色帯=窓  橙角=出入口  |  ●A:第1推奨 ●B:第2 ●C:第3  |  → 気流 [m3/h]", f_small),
        fill=(32, 46, 68),
        font=f_small,
    )

    # Page 2: Quantitative Engineering Tables
    p2 = Image.new("RGB", (W, H), (249, 250, 252))
    d2 = ImageDraw.Draw(p2)
    d2.rectangle([(0, 0), (W, 92)], fill=(24, 42, 68))
    d2.text((48, 26), _safe_text(f"sen.cli  外皮性能 (UA・ηAC) ・ 2.5D室別温熱負荷 ・ 床ガラリ推奨比較表  [{fname}]", f_title), fill=(255, 255, 255), font=f_title)

    # Block 1: Envelope table
    y = 118
    d2.text((48, y), _safe_text("1. 外皮熱性能サマリー (UA値・冷房期ηAC値・断熱等級)", f_h2), fill=(24, 42, 68), font=f_h2)
    y += 38
    d2.rectangle([(48, y), (W - 48, y + 148)], fill=(255, 255, 255), outline=(195, 206, 220), width=2)
    comp = uvalue_res.get("components") or {}
    d2.text(
        (72, y + 18),
        _safe_text(f"外皮平均熱貫流率 UA = {ua} W/(m2・K)   |   断熱等性能等級 (地域{uvalue_res.get('region', 6)}): {grade}   |   冷房期平均日射熱取得率 ηAC = {eta}%", f_h2),
        fill=(18, 86, 152),
        font=f_h2,
    )
    row_txt = _safe_text(
        f"外壁 U={comp.get('wall', {}).get('u', '-')} ({comp.get('wall', {}).get('areaM2', 0)}m2)   "
        f"開口部 U={comp.get('window', {}).get('u', '-')} ({comp.get('window', {}).get('areaM2', 0)}m2)   "
        f"屋根・天井 U={comp.get('roof', {}).get('u', '-')} (上階{comp.get('roof', {}).get('upperM2', 0)} + 下屋{comp.get('roof', {}).get('lowerM2', 0)}m2)   "
        f"外気床 U={comp.get('overhangFloor', {}).get('u', '-')} ({comp.get('overhangFloor', {}).get('areaM2', 0)}m2)   "
        f"基礎 Ueq={comp.get('foundation', {}).get('u', '-')} ({comp.get('foundation', {}).get('areaM2', 0)}m2)",
        f_body,
    )
    d2.text((72, y + 66), row_txt, fill=(40, 52, 68), font=f_body)
    d2.text(
        (72, y + 104),
        _safe_text(f"延床断熱対象面積: {uvalue_res.get('floorAreaM2', 0)} m2   |   外皮総面積: {uvalue_res.get('envelopeAreaM2', 0)} m2   |   総熱損失係数 Σ(UA): {uvalue_res.get('totalHeatLossWK', 0)} W/K", f_small),
        fill=(70, 82, 98),
        font=f_small,
    )

    # Block 2: Heating & Cooling Sub-Zone table
    y += 174
    w_tot = f"{winter_res['totalLoadW']:+.0f}W (床下{winter_res.get('underfloorTempC', '-')}℃)" if winter_res else "-"
    c_tot = f"{summer_res['totalLoadW']:+.0f}W" if summer_res else "-"
    d2.text(
        (48, y),
        _safe_text(f"2. 冬季暖房・夏季冷房 2.5Dサブゾーン計算結果   [暖房総負荷: {w_tot}  |  冷房総負荷: {c_tot}]", f_h2),
        fill=(24, 42, 68),
        font=f_h2,
    )
    y += 38
    w_by_ref = {r["ref"]: r for r in (winter_res or {}).get("rooms", [])}
    c_by_ref = {r["ref"]: r for r in (summer_res or {}).get("rooms", [])}
    cols_x = [64, 280, 385, 535, 705, 875, 1065, 1245, 1435, 1625, 1815]
    headers = ["室名 (階)", "面積m2", "種別", "冬 居住域", "冬 窓際", "冬 上下差", "冬 SC%", "夏 居住域", "夏 窓際", "快適スコア", "室別供給熱量(W)"]
    d2.rectangle([(48, y), (W - 48, y + 40)], fill=(232, 238, 246), outline=(195, 206, 220))
    for cx, htxt in zip(cols_x, headers):
        d2.text((cx, y + 9), _safe_text(htxt, f_small), fill=(24, 42, 68), font=f_small)
    y += 40
    for r in model.rooms[:10]:
        wr = w_by_ref.get(r.ref, {})
        cr = c_by_ref.get(r.ref, {})
        d2.rectangle([(48, y), (W - 48, y + 38)], fill=(255, 255, 255), outline=(222, 228, 236))
        w_sup = wr.get("netSupplyW", wr.get("loadW", 0.0)) if wr else 0.0
        c_sup = cr.get("netSupplyW", cr.get("loadW", 0.0)) if cr else 0.0
        vals = [
            f"{r.name} ({r.story})",
            f"{r.area_m2:.1f}",
            r.zone_kind,
            f"{wr.get('coreLowerTempC', 0):.1f}℃" if wr else "-",
            f"{wr.get('perimeterTempC', 0):.1f}℃" if wr else "-",
            f"{wr.get('verticalDeltaTC', 0):+.1f}℃" if wr else "-",
            f"{wr.get('shortCircuitPct', 0):.1f}%" if wr else "-",
            f"{cr.get('coreLowerTempC', 0):.1f}℃" if cr else "-",
            f"{cr.get('perimeterTempC', 0):.1f}℃" if cr else "-",
            f"{wr.get('comfortScore', cr.get('comfortScore', '-'))}",
            f"暖{w_sup:+.0f} / 冷{c_sup:+.0f}",
        ]
        for cx, val in zip(cols_x, vals):
            d2.text((cx, y + 9), _safe_text(str(val), f_small), fill=(32, 42, 58), font=f_small)
        y += 38

    # Block 3: Floor Grille Recommendation A/B/C Comparison
    y += 28
    d2.text((48, y), _safe_text("3. 床ガラリ推奨配置 (Option A / B / C vs 出入口付近・非推奨) 感度比較", f_h2), fill=(24, 42, 68), font=f_h2)
    y += 38
    for rrec in recs.get("rooms", [])[:4]:
        d2.rectangle([(48, y), (W - 48, y + 136)], fill=(255, 255, 255), outline=(195, 206, 220), width=1)
        d2.text((66, y + 8), _safe_text(f"■ {rrec['roomName']} ({rrec['story']}) [{rrec['roomRef']}]", f_body_bold), fill=(24, 42, 68), font=f_body_bold)
        ry = y + 36
        for opt in rrec.get("options", []):
            ow = opt["winter"]
            d2.text(
                (84, ry),
                _safe_text(
                    f"案{opt['option']} [{opt['label']}] xy=({opt['xy'][0]:.0f},{opt['xy'][1]:.0f})  ->  居住:{ow['coreLowerTempC']:.1f}℃  窓際:{ow['perimeterTempC']:.1f}℃  SC:{ow['shortCircuitPct']}%  Score:{opt['score']}  ({opt['reason']})",
                    f_small,
                ),
                fill=(36, 48, 66),
                font=f_small,
            )
            ry += 23
        av = rrec.get("avoidNearDoor")
        if av:
            aw = av["winter"]
            dv = av["deltaVsOptionA"]
            d2.text(
                (84, ry),
                _safe_text(
                    f"× 非推奨 [出入口付近] xy=({av['xy'][0]:.0f},{av['xy'][1]:.0f})  ->  居住:{aw['coreLowerTempC']:.1f}℃  窓際:{aw['perimeterTempC']:.1f}℃  SC:{aw['shortCircuitPct']}%  (案A比: 居住{dv['coreLowerTempC']:+.2f}℃, 窓際{dv['perimeterTempC']:+.2f}℃)",
                    f_small,
                ),
                fill=(188, 48, 42),
                font=f_small,
            )
        y += 144

    p1.convert("RGB").save(str(out_path), "PDF", resolution=150.0, save_all=True, append_images=[p2.convert("RGB")])


def _generate_minimal_ascii_pdf(
    out_path: Path,
    building_ir: dict[str, Any],
    uvalue_res: dict[str, Any],
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
) -> None:
    """Dependency-free fallback `%PDF-1.4` writer if Pillow is unavailable."""
    lines = [
        f"sen.cli Report - {building_ir.get('fileName') or 'drawing.jww'}",
        f"UA={uvalue_res.get('uaValueWM2K')} W/m2K | etaAC={uvalue_res.get('etaAC')}% | Grade={uvalue_res.get('insulationGrade')}",
    ]
    if winter_res:
        lines.append(f"Heating (Tout={winter_res['outdoorTempC']}C): minCore={winter_res['habitableMinCoreC']}C Load={winter_res['totalLoadW']}W")
        for r in winter_res.get("rooms", [])[:12]:
            lines.append(f"  {r['ref']}: core={r['coreLowerTempC']}C perim={r['perimeterTempC']}C SC={r['shortCircuitPct']}%")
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
) -> str:
    """Write multi-page PDF simulation & recommendation report and return resolved path."""
    out = Path(pdf_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        import PIL  # noqa: F401
        _generate_pil_pdf(out, building_ir, uvalue_res, model, winter_res, summer_res, recs, stage, review_gate)
    except Exception:
        _generate_minimal_ascii_pdf(out, building_ir, uvalue_res, winter_res, summer_res)
    return str(out)
