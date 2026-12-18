"""BAQOOL v2 Extraction Proof PDF (`図面抽出検算シート`, A3 Landscape).

Renders visual verification overlays showing exactly what CAD vectors `sen.cli` extracted
before/alongside simulation:
- Foundation bay zones, `ベタ/布基礎` classification, `人通口` widths, AC 3,640 mm clearance cone
- 1F / 2F plans: North compass, 1:1 spatial sash matches (`code | ori | U`), `ふかし壁/PS` `A_net >= 0.08 m2`
- Right engineering sidebar: 6-item `InputManifest`, `基礎A(新)` vs `基礎B(旧)`, true heights, chase table.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

from .pdf_report import (
    COLORS,
    DPI,
    PAGE_H,
    PAGE_W,
    _OccupancyTracker,
    _draw_a3_sheet_frame,
    _draw_cad_backdrop_in_viewport,
    _find_font,
    _safe_text,
    _text_size,
)


def _draw_badge(draw, xy: tuple[float, float], text: str, bg, border, fg, font) -> None:
    tx = _safe_text(text)
    tw, th = _text_size(draw, tx, font)
    x0 = xy[0] - tw * 0.5 - 6
    y0 = xy[1] - th * 0.5 - 4
    x1 = xy[0] + tw * 0.5 + 6
    y1 = xy[1] + th * 0.5 + 4
    draw.rectangle([(x0, y0), (x1, y1)], fill=bg, outline=border, width=2)
    draw.text((x0 + 6, y0 + 3), tx, fill=fg, font=font)


def _fallback_proof_pdf(out_path: Path, fname: str, manifest: dict[str, Any], uval: dict[str, Any]) -> None:
    lines = [
        f"BAQOOL v2 Extraction Proof - {fname}",
        f"Status={manifest.get('status')} | UA={uval.get('uaValueWM2K')} W/m2K | Grade={uval.get('insulationGrade')}",
    ]
    for chk in manifest.get("checks") or []:
        lines.append(f"[{'OK' if chk.get('ok') else 'MISSING'}] {chk.get('key')}: {chk.get('detail')}")
    stream_ops = ["BT", "/F1 11 Tf", "50 780 Td"]
    for ln in lines:
        safe = ln.encode("ascii", "replace").decode("ascii").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream_ops.append(f"({safe}) Tj")
        stream_ops.append("0 -16 Td")
    stream_ops.append("ET")
    sb = "\n".join(stream_ops).encode("latin1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(sb)} >>\nstream\n".encode("ascii") + sb + b"\nendstream\nendobj\n",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offs = [0]
    for o in objs:
        offs.append(len(pdf))
        pdf.extend(o)
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offs)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offs[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer << /Size {len(offs)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    out_path.write_bytes(bytes(pdf))


def generate_extraction_proof_pdf(
    pdf_path: str,
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    manifest: dict[str, Any],
    foundation_audit: dict[str, Any] | None = None,
    chase_audit: list[dict[str, Any]] | None = None,
    winter_res: dict[str, Any] | None = None,
) -> str:
    """Render A3 Landscape BAQOOL v2 Extraction Proof (`図面抽出検算シート`)."""
    out = Path(pdf_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    fname = str(building_ir.get("fileName") or "drawing.jww")

    try:
        from PIL import Image, ImageDraw
    except Exception:
        _fallback_proof_pdf(out, fname, manifest, uval)
        return str(out)

    W, H = PAGE_W, PAGE_H
    img = Image.new("RGB", (W, H), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    f_title = _find_font(36, bold=True)
    f_h2 = _find_font(22, bold=True)
    f_bold = _find_font(18, bold=True)
    f_body = _find_font(17, bold=False)
    f_small = _find_font(15, bold=False)
    f_cad = _find_font(12, bold=False)

    status = str(manifest.get("status") or "VERIFIED_COMPLETE")
    hdr_note = f"{fname} | {uval.get('city', '東京')}(R{uval.get('region', 6)}) | 状態: {status}"
    _draw_a3_sheet_frame(draw, W, H, "BAQOOL v2 図面抽出検算シート (Extraction Proof)", hdr_note, f_title, f_small)

    # Header strip watermark badge if PREVIEW or INPUT_INCOMPLETE
    if status == "PREVIEW_ESTIMATED":
        _draw_badge(draw, (1380, 74), "PREVIEW — 仮計算(未確認図面含む)", (255, 238, 236), COLORS["red"], COLORS["red"], f_bold)
    elif status == "INPUT_INCOMPLETE":
        _draw_badge(draw, (1380, 74), "INPUT INCOMPLETE — 入力不足中断", (255, 232, 232), COLORS["red"], COLORS["red"], f_bold)

    asm = building_ir.get("assembly") or {}
    stories = asm.get("stories") or [] if isinstance(asm, dict) else []
    fnd_asm = asm.get("foundation") if isinstance(asm, dict) else None
    sec_sum = asm.get("sectionSummary") or {} if isinstance(asm, dict) else {}

    backdrops_by_file: dict[str, dict[str, Any]] = {}
    for bd in building_ir.get("cadBackdrops") or []:
        bf = os.path.basename(str(bd.get("fileName") or ""))
        if bf:
            backdrops_by_file[bf] = bd

    # Left area: 2 columns x 2 rows viewports (1F, 2F, Foundation, Legend/Heights) or 1F+2F+FND
    left_x0, left_w = 56, 1780
    top_y0, body_h = 126, H - 180
    vp_slots: list[tuple[str, str, int, int, int, int]] = []
    half_w = (left_w - 24) // 2
    half_h = (body_h - 24) // 2

    floor_1 = next((s for s in stories if s.get("id") == "1F"), stories[0] if stories else None)
    floor_2 = next((s for s in stories if s.get("id") == "2F"), None)
    fnd_st = next((s for s in stories if s.get("kind") == "foundation"), None)

    occ = _OccupancyTracker(W, H)

    def _draw_story_vp(title_txt: str, st: dict[str, Any] | None, rx: int, ry: int, rw: int, rh: int, kind: str) -> None:
        draw.rectangle([(rx, ry), (rx + rw, ry + rh)], fill=(252, 253, 255), outline=(150, 162, 178), width=2)
        draw.rectangle([(rx, ry), (rx + rw, ry + 38)], fill=(235, 242, 250), outline=(150, 162, 178), width=1)
        draw.text((rx + 14, ry + 7), _safe_text(title_txt), fill=COLORS["black"], font=f_bold)

        if st is None and kind == "fnd" and not fnd_asm:
            _draw_badge(draw, (rx + rw * 0.5, ry + rh * 0.5), "基礎伏図 未入力 (Preview補完)", (255, 240, 240), COLORS["red"], COLORS["red"], f_h2)
            return
        if st is None:
            _draw_badge(draw, (rx + rw * 0.5, ry + rh * 0.5), "対象図面なし", (245, 247, 250), COLORS["gray"], COLORS["gray"], f_bold)
            return

        rooms = st.get("rooms") or []
        bb_src = rooms if rooms else [{"bbox": st.get("bbox") or [0, 0, 8000, 8000]}]
        bx0 = min(float(r["bbox"][0]) for r in bb_src) - 900.0
        by0 = min(float(r["bbox"][1]) for r in bb_src) - 900.0
        bx1 = max(float(r["bbox"][2]) for r in bb_src) + 900.0
        by1 = max(float(r["bbox"][3]) for r in bb_src) + 900.0
        cw, ch = rw - 40, rh - 60
        sc = min(cw / max(bx1 - bx0, 1.0), ch / max(by1 - by0, 1.0))
        ox = rx + 20 + (cw - (bx1 - bx0) * sc) * 0.5
        oy = ry + 48 + (ch - (by1 - by0) * sc) * 0.5

        def mpt(p: tuple[float, float] | list[float]) -> tuple[float, float]:
            return (ox + (float(p[0]) - bx0) * sc, oy + (by1 - float(p[1])) * sc)

        sfile = os.path.basename(str(st.get("sourceFile") or ""))
        bd = backdrops_by_file.get(sfile) or (next(iter(backdrops_by_file.values()), None))
        if bd:
            _draw_cad_backdrop_in_viewport(draw, bd, st, mpt, (bx0, by0, bx1, by1), occ, f_cad)
        else:
            for w_seg in st.get("walls") or []:
                col = (55, 65, 82) if w_seg.get("exterior") else (120, 130, 145)
                draw.line([mpt(w_seg["a"]), mpt(w_seg["b"])], fill=col, width=3 if w_seg.get("exterior") else 2)

        if kind == "fnd" and fnd_asm:
            for z in fnd_asm.get("zones") or []:
                zb = z["bbox"]
                zc = mpt(((zb[0] + zb[2]) * 0.5, (zb[1] + zb[3]) * 0.5))
                _draw_badge(draw, zc, f"{z['no']}:{z['name']}", (255, 248, 240), COLORS["slate"], COLORS["black"], f_small)
            for cp in fnd_asm.get("columnPosts") or []:
                cx, cy = mpt(cp["at"])
                rp = max(6.0, float(cp["radiusMm"]) * sc)
                draw.ellipse([(cx - rp, cy - rp), (cx + rp, cy + rp)], outline=COLORS["blue"], width=2)
            for fo in fnd_asm.get("openings") or []:
                fx, fy = mpt(fo["at"])
                _draw_badge(draw, (fx, fy), f"F={int(fo['netWidthMm'])} J={fo['jFactor']}", (236, 252, 240), COLORS["green"], COLORS["green"], f_small)
            ac = fnd_asm.get("acPlacement")
            if ac:
                ax, ay = mpt(ac["at"])
                rad = math.radians(float(ac.get("blowDirDeg", 0.0)))
                ex = ac["at"][0] + 3640.0 * math.cos(rad)
                ey = ac["at"][1] + 3640.0 * math.sin(rad)
                p_end = mpt((ex, ey))
                ac_col = COLORS["green"] if ac.get("clearance3640Ok") else COLORS["red"]
                draw.line([(ax, ay), p_end], fill=ac_col, width=4)
                _draw_badge(draw, (ax, ay), "AC 3640mm" + (" OK" if ac.get("clearance3640Ok") else " NG!"), (255, 242, 242), ac_col, ac_col, f_small)
            for sj in (fnd_asm.get("connectivity") or {}).get("suggestedJintsuko") or []:
                sx, sy = mpt(sj["at"])
                _draw_badge(draw, (sx, sy), f"提案人通口 W={int(sj['suggestedWidthMm'])}", (255, 244, 224), (218, 120, 0), (180, 90, 0), f_small)
        else:
            # 1F / 2F: North arrow, matched windows, chases, stairs
            n_deg = st.get("northAngleDeg")
            n_rad = math.radians(90.0 if n_deg is None else float(n_deg))
            cx_n, cy_n = rx + rw - 48, ry + 84
            draw.ellipse([(cx_n - 20, cy_n - 20), (cx_n + 20, cy_n + 20)], outline=COLORS["slate"], width=2)
            draw.line([(cx_n, cy_n), (cx_n + 18 * math.cos(n_rad), cy_n - 18 * math.sin(n_rad))], fill=COLORS["red"], width=3)
            draw.text((cx_n - 5, cy_n - 34), "N", fill=COLORS["red"], font=f_small)

            for r in rooms:
                rb = r["bbox"]
                rc = mpt(((rb[0] + rb[2]) * 0.5, (rb[1] + rb[3]) * 0.5))
                rname = (r.get("names") or ["Room"])[0]
                draw.text((rc[0] - 24, rc[1] - 8), _safe_text(f"{rname}({r.get('areaM2', 0):.1f}㎡)"), fill=COLORS["slate"], font=f_small)

            for op in st.get("openings") or []:
                if not op.get("exterior") or not op.get("sashCode"):
                    continue
                oxp, oyp = mpt(op["at"])
                _draw_badge(draw, (oxp, oyp), f"{op['sashCode']}({op.get('orientation', '?')})", (238, 246, 255), COLORS["blue"], COLORS["blue"], f_cad)

            for ch in (chase_audit or []):
                if (kind == "1f" and ch.get("source") == "cad_extracted") or (kind == "2f"):
                    cp = mpt(ch.get("at") or ((bx0 + bx1) * 0.5, (by0 + by1) * 0.5))
                    ok_col = COLORS["green"] if ch.get("pass008") else COLORS["red"]
                    _draw_badge(draw, cp, f"{ch.get('ductCode', 'D105')} {float(ch.get('netAreaM2', 0)):.3f}㎡({'OK' if ch.get('pass008') else 'NG'})", (240, 255, 244), ok_col, ok_col, f_cad)

    _draw_story_vp("1F 平面・開口・風道抽出", floor_1, left_x0, top_y0, half_w, half_h, "1f")
    _draw_story_vp("2F 平面・吹抜・風道受取", floor_2, left_x0 + half_w + 24, top_y0, half_w, half_h, "2f")
    _draw_story_vp("基礎伏図・AC3640mm・人通口接続", fnd_st, left_x0, top_y0 + half_h + 24, half_w, half_h, "fnd")

    # Bottom-middle card: Envelope heights & slope summary
    hx0, hy0, hw, hh = left_x0 + half_w + 24, top_y0 + half_h + 24, half_w, half_h
    draw.rectangle([(hx0, hy0), (hx0 + hw, hy0 + hh)], fill=(250, 252, 255), outline=(150, 162, 178), width=2)
    draw.rectangle([(hx0, hy0), (hx0 + hw, hy0 + 38)], fill=(235, 242, 250), outline=(150, 162, 178), width=1)
    draw.text((hx0 + 14, hy0 + 7), _safe_text("外皮高さ・基礎A/B・断熱比較サマリー"), fill=COLORS["black"], font=f_bold)

    sy = hy0 + 52
    h1_m = next((float(s.get("wallHeightM", 2.4)) for s in stories if s.get("id") == "1F"), 2.4)
    h2_m = next((float(s.get("wallHeightM", 2.4)) for s in stories if s.get("id") == "2F"), 0.0)
    fnd_c = uval.get("foundationComparison") or {}
    fa = fnd_c.get("foundationA") or {}
    fb = fnd_c.get("foundationB") or {}
    sum_lines = [
        f"1F 外壁算定高さ: {h1_m:.3f} m (土台 {float(sec_sum.get('sillHeightMm') or 145):.0f}mm + CH + 階間)",
        f"2F 外壁算定高さ: {h2_m:.3f} m | 屋根勾配補正: ×{(asm.get('envelope') or {}).get('roofSlopeFactor', 1.0):.3f}",
        f"排気塔高さ O3: {sec_sum.get('exhaustTowerM') or '-'} m | 軒の出: {sec_sum.get('eaveOverhangMm') or 450:.0f} mm (fC={uval.get('eaveShading', {}).get('fC', '-')})",
        f"基礎A(新): ψA={fa.get('psiWMK', '-')} W/mK, QA={fa.get('qWK', '-')} W/K",
        f"基礎B(旧): KL={fb.get('klWMK', '-')}, KF={fb.get('kfWM2K', '-')}, QB={fb.get('qWK', '-')} W/K (差 {fnd_c.get('diffPctBvsA', 0):+.1f}%)",
        f"採用基礎式: 基礎{fnd_c.get('selectedMethod', 'A')} — {fnd_c.get('reason', '')}",
        f"外皮性能: UA={uval.get('uaValueWM2K', '-')} ({uval.get('insulationGrade', '-')}) | Q={uval.get('qValueWM2K', '-')} | ηAC={uval.get('etaAC', '-')} / ηAH={uval.get('etaAH', '-')}",
    ]
    for ln in sum_lines:
        draw.text((hx0 + 18, sy), _safe_text(ln), fill=COLORS["black"], font=f_small)
        sy += 34

    # Right audit sidebar
    sb_x0, sb_w = left_x0 + left_w + 26, W - (left_x0 + left_w + 26) - 56
    draw.rectangle([(sb_x0, top_y0), (sb_x0 + sb_w, top_y0 + body_h)], fill=(252, 253, 255), outline=(140, 152, 168), width=2)
    draw.text((sb_x0 + 18, top_y0 + 14), _safe_text("1. 必須入力・図面完全性チェック (6項目)"), fill=COLORS["black"], font=f_h2)

    ry = top_y0 + 54
    for chk in manifest.get("checks") or []:
        ok = bool(chk.get("ok"))
        col = COLORS["green"] if ok else COLORS["red"]
        bg = (242, 252, 245) if ok else (255, 240, 240)
        draw.rectangle([(sb_x0 + 16, ry), (sb_x0 + sb_w - 16, ry + 54)], fill=bg, outline=col, width=1)
        draw.text((sb_x0 + 26, ry + 6), _safe_text(f"[{'OK' if ok else 'MISSING'}] {chk.get('label', '')}"), fill=col, font=f_bold)
        draw.text((sb_x0 + 26, ry + 30), _safe_text(str(chk.get("detail", ""))[:72]), fill=COLORS["black"], font=f_small)
        ry += 62

    ry += 14
    draw.text((sb_x0 + 18, ry), _safe_text("2. 基礎AC 3,640mm & 接続性監査"), fill=COLORS["black"], font=f_h2)
    ry += 34
    fa_aud = foundation_audit or fnd_asm or {}
    ac_aud = fa_aud.get("acPlacement") or {}
    conn_aud = fa_aud.get("connectivity") or {}
    draw.text((sb_x0 + 22, ry), _safe_text(f"基礎方式: {fa_aud.get('method', '未判定')} | 接続区画: {conn_aud.get('connectedZones', [])} | 孤立: {conn_aud.get('isolatedZones', [])}"), fill=COLORS["black"], font=f_small)
    ry += 28
    ac_ok = ac_aud.get("clearance3640Ok", True)
    draw.text((sb_x0 + 22, ry), _safe_text(f"AC前3640mm: {'OK' if ac_ok else '障害壁あり!'} (距離 {ac_aud.get('clearDistMm', 3640)}mm, 推奨方向={ac_aud.get('recommendedDirDeg', '-')})"), fill=COLORS["green"] if ac_ok else COLORS["red"], font=f_small)
    ry += 40

    draw.text((sb_x0 + 18, ry), _safe_text("3. ふかし壁(D60/D105)・PS 有効面積 (>=0.08㎡)"), fill=COLORS["black"], font=f_h2)
    ry += 34
    if chase_audit:
        for ch in chase_audit[:6]:
            ok = bool(ch.get("pass008"))
            col = COLORS["green"] if ok else COLORS["red"]
            ln = f"{ch.get('toRoomName', '?')} | {ch.get('ductCode', 'D105')} {int(ch.get('widthMm', 910))}mm | A_net={float(ch.get('netAreaM2', 0)):.4f}㎡ ({'PASS' if ok else 'NG'}) | {ch.get('hiddenZone', '-')}"
            draw.text((sb_x0 + 22, ry), _safe_text(ln), fill=col, font=f_small)
            ry += 28
    else:
        draw.text((sb_x0 + 22, ry), _safe_text("2F風道なし (平屋モデル)"), fill=COLORS["gray"], font=f_small)
        ry += 28

    if winter_res and winter_res.get("heatSourceGuidance"):
        g = winter_res["heatSourceGuidance"]
        ry += 16
        draw.rectangle([(sb_x0 + 16, ry), (sb_x0 + sb_w - 16, ry + 78)], fill=(255, 248, 236), outline=(210, 110, 0), width=2)
        draw.text((sb_x0 + 26, ry + 8), _safe_text(f"熱源ガイド: 26℃では {winter_res.get('habitableMinMacroC')}℃ (<23℃)"), fill=(170, 75, 0), font=f_bold)
        draw.text((sb_x0 + 26, ry + 38), _safe_text(f"必要熱源設定={g.get('requiredHeatSourceTempC')}℃ / 負荷={g.get('heatingLoadW')}W ({g.get('suggestedAcCapacity')})"), fill=COLORS["black"], font=f_small)

    img.convert("RGB").save(str(out), "PDF", resolution=DPI)
    return str(out)
