"""Automatic Multi-Page PDF Simulation & Recommendation Report Generator.

Generates a clean 2-page A3 Landscape PDF (`2480 x 1754` px @ 150 DPI via Pillow with
cross-platform CJK font support, or pure-Python %PDF-1.4 vector/text fallback if PIL is absent):
- Page 1: Story plans (1F / 2F) with 2.5D Sub-Zone temperature shading (Perimeter vs Core-Lower),
          airflow arrows (m3/h), Option A/B/C grille markers (or committed grilles), and colorbar.
- Page 2: Envelope UA / etaAC / Insulation Grade breakdown, Winter & Summer Sub-Zone room tables,
          Floor Grille Option A/B/C vs Near-Door comparison table, and Design Review Gate summary.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

from .physics import BuildingModel

FONT_CANDIDATES = [
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "C:/Windows/Fonts/meiryo.ttc",
    "C:/Windows/Fonts/msgothic.ttc",
    "C:/Windows/Fonts/YuGothM.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
]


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


def _find_font(size: int):
    from PIL import ImageFont

    for fp in FONT_CANDIDATES:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _draw_arrow(draw, x0: float, y0: float, x1: float, y1: float, color: tuple[int, int, int], width: int = 3) -> None:
    dx, dy = x1 - x0, y1 - y0
    L = math.hypot(dx, dy)
    if L < 8.0:
        return
    ux, uy = dx / L, dy / L
    sx0, sy0 = x0 + 0.22 * dx, y0 + 0.22 * dy
    sx1, sy1 = x0 + 0.78 * dx, y0 + 0.78 * dy
    draw.line([(sx0, sy0), (sx1, sy1)], fill=color, width=width)
    head = min(14.0, L * 0.16)
    hx, hy = sx1 - ux * head, sy1 - uy * head
    nx, ny = -uy * head * 0.55, ux * head * 0.55
    draw.polygon([(sx1, sy1), (hx + nx, hy + ny), (hx - nx, hy - ny)], fill=color)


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
    f_title = _find_font(34)
    f_h2 = _find_font(24)
    f_body = _find_font(19)
    f_small = _find_font(16)
    f_tiny = _find_font(14)

    p1 = Image.new("RGB", (W, H), (249, 250, 252))
    d1 = ImageDraw.Draw(p1)

    # Header banner
    d1.rectangle([(0, 0), (W, 108)], fill=(24, 42, 68))
    fname = building_ir.get("fileName") or "drawing.jww"
    ua = uvalue_res.get("uaValueWM2K", 0.0)
    eta = uvalue_res.get("etaAC", 0.0)
    grade = uvalue_res.get("insulationGrade", "-")
    city = uvalue_res.get("city", "東京")
    d1.text((48, 20), f"sen.cli  L3 温熱・換気・床ガラリ配置解析レポート  [{fname}]", fill=(255, 255, 255), font=f_title)
    d1.text(
        (48, 68),
        f"地域: {city} (R{uvalue_res.get('region', 6)})  |  UA={ua} W/m²K ({grade})  |  冷房期 ηAC={eta}%  |  フェーズ: {stage}",
        fill=(196, 222, 248),
        font=f_body,
    )
    gate_col = (46, 160, 92) if review_gate.get("passed") else (218, 68, 55)
    d1.rectangle([(W - 340, 24), (W - 44, 84)], fill=gate_col)
    d1.text((W - 318, 40), f"GATE: {'PASS' if review_gate.get('passed') else '要確認 (REVIEW)'}", fill=(255, 255, 255), font=f_body)

    # Group stories by floor id
    stories_order = []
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
        d1.rectangle([(px0, py0), (px0 + panel_w, py0 + 46)], fill=(236, 241, 248), outline=(200, 210, 224), width=1)
        d1.text((px0 + 18, py0 + 10), f"{sid}  2.5D サブゾーン温度分布 (ペリメーター帯 / 居住域コア) & 気流", fill=(28, 44, 68), font=f_h2)

        s_rooms = [r for r in model.rooms if r.story == sid]
        if not s_rooms:
            continue
        bx0 = min(r.bbox_mm[0] for r in s_rooms) - 600.0
        by0 = min(r.bbox_mm[1] for r in s_rooms) - 600.0
        bx1 = max(r.bbox_mm[2] for r in s_rooms) + 600.0
        by1 = max(r.bbox_mm[3] for r in s_rooms) + 600.0
        cw = panel_w - 80
        ch = panel_h - 110
        scale = min(cw / max(bx1 - bx0, 1.0), ch / max(by1 - by0, 1.0))
        ox = px0 + 40 + (cw - (bx1 - bx0) * scale) / 2.0
        oy = py0 + 70 + (ch - (by1 - by0) * scale) / 2.0

        def map_pt(pt: tuple[float, float] | list[float]) -> tuple[float, float]:
            # CAD Y+ up -> Image Y+ down
            return (ox + (pt[0] - bx0) * scale, oy + (by1 - pt[1]) * scale)

        # Draw rooms (Outer Perimeter zone + Inner Core-Lower zone)
        for r in s_rooms:
            sr = sim_by_ref.get(r.ref, {})
            t_perim = float(sr.get("perimeterTempC", 20.0))
            t_core = float(sr.get("coreLowerTempC", 21.0))
            c_perim = _temp_color(t_perim, t_min, t_max)
            c_core = _temp_color(t_core, t_min, t_max)

            p_tl = map_pt((r.bbox_mm[0], r.bbox_mm[3]))
            p_br = map_pt((r.bbox_mm[2], r.bbox_mm[1]))
            d1.rectangle([p_tl, p_br], fill=c_perim, outline=(36, 48, 66), width=3)

            rw_px = p_br[0] - p_tl[0]
            rh_px = p_br[1] - p_tl[1]
            ins_x = min(rw_px * 0.18, 520.0 * scale)
            ins_y = min(rh_px * 0.18, 520.0 * scale)
            if rw_px > 2.4 * ins_x and rh_px > 2.4 * ins_y:
                d1.rectangle(
                    [(p_tl[0] + ins_x, p_tl[1] + ins_y), (p_br[0] - ins_x, p_br[1] - ins_y)],
                    fill=c_core,
                    outline=(120, 140, 165),
                    width=1,
                )

            cx, cy = map_pt(r.centroid_mm)
            d1.text((cx - 56, cy - 32), f"{r.name} ({r.area_m2:.1f}m²)", fill=(18, 28, 42), font=f_body)
            d1.text((cx - 72, cy - 4), f"居住:{t_core:.1f}℃  窓際:{t_perim:.1f}℃", fill=(20, 34, 56), font=f_small)
            d1.text((cx - 58, cy + 20), f"上下差:{sr.get('verticalDeltaTC', 0.0):+.1f}℃ SC:{sr.get('shortCircuitPct', 0.0):.0f}%", fill=(68, 78, 96), font=f_tiny)

            # Recommendation markers A / B / C
            rec = recs_by_ref.get(r.ref)
            if rec:
                opt_cols = {"A": (205, 38, 38), "B": (24, 108, 196), "C": (88, 102, 120)}
                for opt in rec.get("options", []):
                    gx, gy = map_pt(opt["xy"])
                    rad = 15 if opt["option"] == "A" else 11
                    col = opt_cols.get(opt["option"], (90, 90, 90))
                    d1.ellipse([(gx - rad, gy - rad), (gx + rad, gy + rad)], fill=col, outline=(255, 255, 255), width=2)
                    d1.text((gx + rad + 4, gy - 10), f"{opt['option']}", fill=col, font=f_body)

        # Airflow arrows between same-story rooms
        r_by_ref = {r.ref: r for r in s_rooms}
        for fl in primary_sim.get("flows", []):
            ra = r_by_ref.get(fl["from"])
            rb = r_by_ref.get(fl["to"])
            if ra and rb:
                pa = map_pt(ra.centroid_mm)
                pb = map_pt(rb.centroid_mm)
                _draw_arrow(d1, pa[0], pa[1], pb[0], pb[1], (12, 92, 178), 3)
                mx, my = (pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0
                d1.text((mx - 30, my - 18), f"{fl['m3h']:.0f} m³/h", fill=(12, 72, 152), font=f_tiny)

    # Bottom colorbar & legend strip
    ly = H - 122
    d1.rectangle([(48, ly), (W - 48, H - 30)], fill=(255, 255, 255), outline=(200, 210, 224), width=2)
    d1.text((70, ly + 18), f"温度スケール ({t_min:.0f}℃ ~ {t_max:.0f}℃):", fill=(30, 40, 56), font=f_body)
    for k in range(100):
        tx = 360 + k * 6
        tc = t_min + (t_max - t_min) * (k / 99.0)
        d1.rectangle([(tx, ly + 18), (tx + 6, ly + 46)], fill=_temp_color(tc, t_min, t_max))
    d1.text((356, ly + 52), f"{t_min:.0f}℃", fill=(60, 70, 88), font=f_small)
    d1.text((942, ly + 52), f"{t_max:.0f}℃", fill=(60, 70, 88), font=f_small)
    d1.text(
        (1060, ly + 22),
        "凡例: 外周枠=窓際ペリメーター温度 / 内枠=居住域コア温度  |  ●A: 第1推奨  ●B: 第2推奨  ●C: 第3推奨  |  → 換気・循環気流 [m³/h]",
        fill=(32, 46, 68),
        font=f_small,
    )

    # Page 2: Quantitative Engineering Tables
    p2 = Image.new("RGB", (W, H), (249, 250, 252))
    d2 = ImageDraw.Draw(p2)
    d2.rectangle([(0, 0), (W, 92)], fill=(24, 42, 68))
    d2.text((48, 26), f"sen.cli  外皮性能 (UA・ηAC) ・ 2.5D室別温熱負荷 ・ 床ガラリ推奨比較表  [{fname}]", fill=(255, 255, 255), font=f_title)

    # Block 1: Envelope table
    y = 122
    d2.text((48, y), "1. 外皮熱性能サマリー (UA値・冷房期ηAC値・断熱等級)", fill=(24, 42, 68), font=f_h2)
    y += 38
    d2.rectangle([(48, y), (W - 48, y + 150)], fill=(255, 255, 255), outline=(195, 206, 220), width=2)
    comp = uvalue_res.get("components") or {}
    d2.text(
        (72, y + 18),
        f"外皮平均熱貫流率 UA = {ua} W/(m²·K)   |   断熱等性能等級 (地域{uvalue_res.get('region', 6)}): {grade}   |   冷房期平均日射熱取得率 ηAC = {eta}%",
        fill=(18, 86, 152),
        font=f_h2,
    )
    row_txt = (
        f"外壁 U={comp.get('wall', {}).get('u', '-')} ({comp.get('wall', {}).get('areaM2', 0)}m²)   "
        f"開口部 U={comp.get('window', {}).get('u', '-')} ({comp.get('window', {}).get('areaM2', 0)}m²)   "
        f"屋根・天井 U={comp.get('roof', {}).get('u', '-')} (上階{comp.get('roof', {}).get('upperM2', 0)} + 下屋{comp.get('roof', {}).get('lowerM2', 0)}m²)   "
        f"外気床 U={comp.get('overhangFloor', {}).get('u', '-')} ({comp.get('overhangFloor', {}).get('areaM2', 0)}m²)   "
        f"基礎 Ueq={comp.get('foundation', {}).get('u', '-')} ({comp.get('foundation', {}).get('areaM2', 0)}m²)"
    )
    d2.text((72, y + 66), row_txt, fill=(40, 52, 68), font=f_body)
    d2.text(
        (72, y + 104),
        f"延床断熱対象面積: {uvalue_res.get('floorAreaM2', 0)} m²   |   外皮総面積: {uvalue_res.get('envelopeAreaM2', 0)} m²   |   総熱損失係数 Σ(UA): {uvalue_res.get('totalHeatLossWK', 0)} W/K",
        fill=(70, 82, 98),
        font=f_small,
    )

    # Block 2: Heating & Cooling Sub-Zone table
    y += 180
    d2.text((48, y), "2. 冬季暖房・夏季冷房 2.5Dサブゾーン計算結果", fill=(24, 42, 68), font=f_h2)
    y += 38
    w_by_ref = {r["ref"]: r for r in (winter_res or {}).get("rooms", [])}
    c_by_ref = {r["ref"]: r for r in (summer_res or {}).get("rooms", [])}
    cols_x = [64, 290, 400, 540, 740, 940, 1140, 1340, 1580, 1820, 2060]
    headers = ["室名 (階)", "面積m²", "種別", "冬 居住域", "冬 窓際", "冬 上下差", "冬 SC%", "夏 居住域", "夏 窓際", "快適スコア", "負荷(W)"]
    d2.rectangle([(48, y), (W - 48, y + 40)], fill=(232, 238, 246), outline=(195, 206, 220))
    for cx, htxt in zip(cols_x, headers):
        d2.text((cx, y + 8), htxt, fill=(24, 42, 68), font=f_small)
    y += 40
    for r in model.rooms[:10]:
        wr = w_by_ref.get(r.ref, {})
        cr = c_by_ref.get(r.ref, {})
        d2.rectangle([(48, y), (W - 48, y + 38)], fill=(255, 255, 255), outline=(222, 228, 236))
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
            f"暖{wr.get('loadW', 0):.0f} / 冷{cr.get('loadW', 0):.0f}",
        ]
        for cx, val in zip(cols_x, vals):
            d2.text((cx, y + 9), str(val), fill=(32, 42, 58), font=f_small)
        y += 38

    # Block 3: Floor Grille Recommendation A/B/C Comparison
    y += 30
    d2.text((48, y), "3. 床ガラリ推奨配置 (Option A / B / C vs 出入口付近・非推奨) 感度比較", fill=(24, 42, 68), font=f_h2)
    y += 38
    for rrec in recs.get("rooms", [])[:4]:
        d2.rectangle([(48, y), (W - 48, y + 132)], fill=(255, 255, 255), outline=(195, 206, 220), width=1)
        d2.text((66, y + 8), f"■ {rrec['roomName']} ({rrec['story']}) [{rrec['roomRef']}]", fill=(24, 42, 68), font=f_body)
        ry = y + 36
        for opt in rrec.get("options", []):
            ow = opt["winter"]
            d2.text(
                (84, ry),
                f"案{opt['option']} [{opt['label']}] xy=({opt['xy'][0]:.0f},{opt['xy'][1]:.0f})  ->  居住:{ow['coreLowerTempC']:.1f}℃  窓際:{ow['perimeterTempC']:.1f}℃  SC:{ow['shortCircuitPct']}%  Score:{opt['score']}  ({opt['reason']})",
                fill=(36, 48, 66),
                font=f_small,
            )
            ry += 22
        av = rrec.get("avoidNearDoor")
        if av:
            aw = av["winter"]
            dv = av["deltaVsOptionA"]
            d2.text(
                (84, ry),
                f"✕ 非推奨 [出入口付近] xy=({av['xy'][0]:.0f},{av['xy'][1]:.0f})  ->  居住:{aw['coreLowerTempC']:.1f}℃  窓際:{aw['perimeterTempC']:.1f}℃  SC:{aw['shortCircuitPct']}%  (案A比: 居住{dv['coreLowerTempC']:+.2f}℃, 窓際{dv['perimeterTempC']:+.2f}℃)",
                fill=(188, 48, 42),
                font=f_small,
            )
        y += 142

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
