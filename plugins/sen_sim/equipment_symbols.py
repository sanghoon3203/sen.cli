"""12-Category BAQOOL & Architectural Legend Symbol Extractor + Pre-Flight Extraction Proposal Engine.

Extracts all BAQOOL plot & architectural MEP symbols across `.jww`, `.jwc`, and `.pdf` drawings
(separating margin Legend-Table definitions from In-Plan installed symbol coordinates) and builds
a structured `baqool-extraction-proposal/1` payload for interactive designer / chat confirmation.
"""
from __future__ import annotations

import math
import os
import re
from typing import Any
import unicodedata

from .physics import BuildingModel, RoomZone
from .placement_advisor import map_text_to_story, story_inner_bbox

EQUIPMENT_CATEGORIES: list[tuple[str, str, str]] = [
    ("local_exhaust_fan", "PF", "局所換気扇・パイプファン"),
    ("supply_port", "OA", "給気口 (150Φ×2)"),
    ("exhaust_grille", "EA", "排気グリル (VB-GE150P)"),
    ("underfloor_heating_ac", "UF-AC", "床下暖房AC・放熱器"),
    ("cooling_ac", "CL-AC", "上部冷房AC・補助AC"),
    ("outdoor_unit", "ODU", "室外機・エコキュート"),
    ("floor_grille", "FG", "床ガラリ (YV-15079/7560)"),
    ("return_grille", "RG", "リタンガラリ (600角)"),
    ("ceiling_grille", "CG", "天井通気ガラリ (60×910)"),
    ("inter_room_opening", "OP", "室間開口・建具通気"),
    ("fukashi_chase", "PS/FK", "ふかし壁・PS通気経路"),
    ("inspection_and_jintsuko", "hat/JT", "床下点検口・基礎人通口"),
]

_CAT_META = {cid: (short, ja) for cid, short, ja in EQUIPMENT_CATEGORIES}

# Keyword rules ordered from most specific to general
_TEXT_SYMBOL_RULES: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
    (
        "ceiling_grille",
        ("天井通気ガラリ", "天井面通気ガラリ", "天井面 通気ガラリ", "天井ガラリ", "IM-BSS-90", "LN-90-FD"),
        ("対象外となります", "設けられず天井"),
    ),
    (
        "return_grille",
        ("リタンガラリ", "リターンガラリ", "リタン600", "実開口面積1800"),
        (),
    ),
    (
        "floor_grille",
        ("床ガラリ", "YV-15079", "YV-7560", "YV-150170"),
        ("設置不可範囲", "床ガラリ位置を決定", "床ガラリが連動", "床ガラリ上部の空間", "設置をしておりません"),
    ),
    (
        "inspection_and_jintsuko",
        ("床下点検口", "基礎開口希望部", "基礎人通口", "人通口", "天端点検口"),
        ("連動して変更", "絶対条件となります"),
    ),
    (
        "inter_room_opening",
        ("室間開口", "W750×H50", "W750xH50", "アンダーカット"),
        (),
    ),
    (
        "fukashi_chase",
        ("ふかし壁", "フカシ壁", "通気用フカシ", "通気用ふかし", "意匠フカシ", "意匠ふかし", "PSを空気経路", "スタンパイプ"),
        ("干渉しないように", "設けられないため", "設けられるように"),
    ),
    (
        "exhaust_grille",
        ("排気グリル", "VB-GE150P", "P-18GL6"),
        (),
    ),
    (
        "supply_port",
        ("給気口", "給気150", "給気経路"),
        ("入りますでしょうか",),
    ),
    (
        "local_exhaust_fan",
        ("パイプファン", "局所換気", "24h換気", "とじピタ", "換気扇", "レンジフード", "排気"),
        ("排気グリル", "排気フードのダクトが"),
    ),
    (
        "underfloor_heating_ac",
        ("床下暖房用エアコン", "床下エアコン", "床下暖房用AC", "床下AC", "床下放熱器", "UFN-200", "UFN-130"),
        ("床下AC位置や", "床下ACの配置が", "ダクト経路"),
    ),
    (
        "outdoor_unit",
        ("室外機", "エコキュート", "貯湯ユニット"),
        ("希望位置です",),
    ),
    (
        "cooling_ac",
        ("冷房メイン用エアコン", "冷房AC", "2Fエアコン", "1Fエアコン", "冷房用エアコン"),
        ("必要な場合の",),
    ),
]


def _norm_txt(raw: str) -> str:
    return unicodedata.normalize("NFKC", str(raw or "")).strip()


def _pt_in_poly(px: float, py: float, poly: list[list[float]]) -> bool:
    n = len(poly)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _locate_room_for_point(
    story: str,
    px: float,
    py: float,
    rooms: list[RoomZone],
    room_geom_by_ref: dict[str, dict[str, Any]] | None = None,
    max_dist_mm: float = 1650.0,
) -> tuple[str | None, str | None]:
    s_rooms = [r for r in rooms if r.story == story]
    if not s_rooms:
        return (None, None)
    for r in s_rooms:
        hg = (room_geom_by_ref or {}).get(r.ref) or {}
        polys = hg.get("sub_polygons") or r.sub_polygons_mm or ([r.polygon_mm] if r.polygon_mm else [])
        for pl in polys:
            if len(pl) >= 3 and _pt_in_poly(px, py, pl):
                return (r.ref, r.name)
    best_r: RoomZone | None = None
    best_d = 1e12
    for r in s_rooms:
        hg = (room_geom_by_ref or {}).get(r.ref) or {}
        bb = hg.get("bbox") or r.bbox_mm
        dx = max(0.0, max(float(bb[0]) - px, px - float(bb[2])))
        dy = max(0.0, max(float(bb[1]) - py, py - float(bb[3])))
        d = math.hypot(dx, dy)
        if d < best_d:
            best_d = d
            best_r = r
    if best_r is not None and best_d <= max_dist_mm:
        return (best_r.ref, best_r.name)
    return (None, None)


def _dedup_symbols(items: list[dict[str, Any]], radius_mm: float = 420.0) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for it in items:
        cat = it["category"]
        st = it.get("story") or "1F"
        xy = it.get("xyMm")
        if not xy or len(xy) < 2:
            kept.append(it)
            continue
        x, y = float(xy[0]), float(xy[1])
        dup = False
        for prev in kept:
            if prev["category"] == cat and (prev.get("story") or "1F") == st and prev.get("xyMm"):
                px, py = float(prev["xyMm"][0]), float(prev["xyMm"][1])
                if math.hypot(x - px, y - py) <= radius_mm:
                    dup = True
                    break
        if not dup:
            kept.append(it)
    return kept


def extract_equipment_and_proposal(
    building_ir: dict[str, Any],
    model: BuildingModel,
    uvalue_res: dict[str, Any],
    winter_res: dict[str, Any] | None = None,
    summer_res: dict[str, Any] | None = None,
    upper_ac_audit: dict[str, Any] | None = None,
    recs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract all 12 BAQOOL & architectural legend symbols and assemble `baqool-extraction-proposal/1`."""
    asm = building_ir.get("assembly") or {}
    stories = asm.get("stories") or [] if isinstance(asm, dict) else []
    story_1f = next((s for s in stories if s.get("id") == "1F"), stories[0] if stories else None)
    story_2f = next((s for s in stories if s.get("id") == "2F"), None)
    s1_inner = story_inner_bbox(story_1f)
    s2_inner = story_inner_bbox(story_2f)
    room_geom = dict((winter_res or {}).get("hashiraRoomGeom") or {})

    installed_symbols: list[dict[str, Any]] = []
    legend_defs: list[dict[str, Any]] = []
    seen_legend_cats: set[str] = set()

    # -------------------------------------------------------------------------
    # 1. Text-anchored CAD symbol & legend extraction (`building_ir["texts"]`)
    # -------------------------------------------------------------------------
    for tv in building_ir.get("texts") or []:
        t = _norm_txt(tv.get("text") or "")
        if not t or len(t) > 90:
            continue
        matched_cat: str | None = None
        for cat_id, pos_kws, neg_kws in _TEXT_SYMBOL_RULES:
            if any(nk in t for nk in neg_kws):
                continue
            if any(pk in t for pk in pos_kws):
                matched_cat = cat_id
                break
        # Standalone short "AC" or "PS" marker inside floorplan
        if matched_cat is None:
            t_up = t.upper()
            if t_up in ("AC", "エアコン"):
                matched_cat = "cooling_ac"
            elif t_up == "PS":
                matched_cat = "fukashi_chase"
            elif t_up in ("PF", "換気扇"):
                matched_cat = "local_exhaust_fan"
        if matched_cat is None:
            continue

        # Distinguish long margin legend-explanation rows vs in-plan symbol callouts
        is_legend_text = (
            len(t) >= 20
            or "定格" in t
            or "メーカー" in t
            or "同等品" in t
            or "基準とし" in t
            or "希望箇所" in t
            or "保温t" in t
        )
        mp = map_text_to_story(tv, story_1f, story_2f, s1_inner, s2_inner, max_pad_mm=2400.0)
        if mp is not None and not is_legend_text:
            st_id = str(mp[0])
            px, py = float(mp[1][0]), float(mp[1][1])
            r_ref, r_name = _locate_room_for_point(st_id, px, py, model.rooms, room_geom, max_dist_mm=2200.0)
            short_c, ja_lbl = _CAT_META[matched_cat]
            installed_symbols.append({
                "category": matched_cat,
                "code": short_c,
                "categoryLabel": ja_lbl,
                "rawText": t[:36],
                "story": st_id,
                "roomRef": r_ref,
                "roomName": r_name or ("床下/外周" if st_id == "1F" else "2F外周"),
                "xyMm": [round(px, 1), round(py, 1)],
                "source": "cad_text",
                "confidence": 0.92 if r_ref else 0.80,
            })
        else:
            if matched_cat not in seen_legend_cats:
                seen_legend_cats.add(matched_cat)
                short_c, ja_lbl = _CAT_META[matched_cat]
                legend_defs.append({
                    "category": matched_cat,
                    "code": short_c,
                    "categoryLabel": ja_lbl,
                    "legendText": t[:64],
                })

    # -------------------------------------------------------------------------
    # 2. Geometric Vector Symbol Extraction (Circles, Colored Boxes, Chases, ACs, Doors)
    # -------------------------------------------------------------------------
    # 2a. CAD Chases (`ふかし壁` / `PS`)
    for st in stories:
        sid = str(st.get("id") or "1F")
        if sid not in ("1F", "2F"):
            continue
        for ch in st.get("chases") or []:
            at = ch.get("at") or []
            if len(at) < 2:
                continue
            cx, cy = float(at[0]), float(at[1])
            r_ref, r_name = _locate_room_for_point(sid, cx, cy, model.rooms, room_geom)
            kind_s = "PS兼用" if str(ch.get("kind") or "").lower() == "ps" else f"ふかし壁 D{int(float(ch.get('depthMm') or 105))}"
            short_c, ja_lbl = _CAT_META["fukashi_chase"]
            installed_symbols.append({
                "category": "fukashi_chase",
                "code": short_c,
                "categoryLabel": ja_lbl,
                "rawText": kind_s,
                "story": sid,
                "roomRef": r_ref,
                "roomName": r_name or sid,
                "xyMm": [round(cx, 1), round(cy, 1)],
                "source": "cad_geometry",
                "confidence": 0.94,
            })

        # 2b. Verified Interior CAD Doors / Archways (`inter_room_opening`)
        for op in st.get("openings") or []:
            if op.get("exterior") or str(op.get("kind") or "") == "window":
                continue
            at = op.get("at") or []
            if len(at) < 2:
                continue
            ox, oy = float(at[0]), float(at[1])
            r_ref, r_name = _locate_room_for_point(sid, ox, oy, model.rooms, room_geom, max_dist_mm=800.0)
            if not r_ref:
                continue
            short_c, ja_lbl = _CAT_META["inter_room_opening"]
            installed_symbols.append({
                "category": "inter_room_opening",
                "code": short_c,
                "categoryLabel": ja_lbl,
                "rawText": f"{op.get('kind', 'door')} W{int(float(op.get('width') or 780))}",
                "story": sid,
                "roomRef": r_ref,
                "roomName": r_name or sid,
                "xyMm": [round(ox, 1), round(oy, 1)],
                "source": "cad_opening",
                "confidence": 0.95,
            })

    # 2c. Upper Cooling ACs (`upper_ac_audit`)
    if upper_ac_audit:
        for u_key, label_p in (("mainCoolingAc", "冷房メインAC"), ("auxCoolingAc1F", "1F補助冷房AC")):
            ac_it = upper_ac_audit.get(u_key)
            if ac_it and ac_it.get("detected") and ac_it.get("xy"):
                xy = ac_it["xy"]
                sid_a = str(ac_it.get("story") or "2F")
                short_c, ja_lbl = _CAT_META["cooling_ac"]
                installed_symbols.append({
                    "category": "cooling_ac",
                    "code": short_c,
                    "categoryLabel": ja_lbl,
                    "rawText": f"{label_p} {ac_it.get('ratedCoolingKw', 2.8)}kW",
                    "story": sid_a,
                    "roomRef": ac_it.get("roomRef"),
                    "roomName": ac_it.get("roomName") or sid_a,
                    "xyMm": [round(float(xy[0]), 1), round(float(xy[1]), 1)],
                    "source": "cad_symbol",
                    "confidence": 0.96,
                })

    # 2d. Geometric Circle Symbols from `cadBackdrops` (Exhaust Twin-Circles `○○` & Pipe-Fan Circles `⊕` near exterior walls)
    backdrops_by_file = {
        os.path.basename(str(bd.get("fileName") or "")): bd
        for bd in (building_ir.get("cadBackdrops") or [])
        if bd.get("fileName")
    }
    for st in stories:
        sid = str(st.get("id") or "")
        if sid not in ("1F", "2F"):
            continue
        inner_bb = s1_inner if sid == "1F" else s2_inner
        if not inner_bb:
            continue
        sf_b = os.path.basename(str(st.get("sourceFile") or building_ir.get("fileName") or ""))
        bd = backdrops_by_file.get(sf_b) or (next(iter(backdrops_by_file.values()), None) if len(stories) == 1 else None)
        if not bd:
            continue
        reg = (st.get("registration") or {}).get("offset") or [0.0, 0.0]
        dx_b, dy_b = float(reg[0]), float(reg[1])
        sc = float(st.get("scale") or bd.get("scale") or 100.0)
        full_circles: list[tuple[float, float, float, int]] = []
        for arc in bd.get("arcs") or []:
            if len(arc) < 6:
                continue
            sweep = abs(float(arc[4]))
            if sweep < 5.9:
                continue
            r_mm = float(arc[2]) * sc
            if not (55.0 <= r_mm <= 220.0):
                continue
            cx = float(arc[0]) * sc + dx_b
            cy = float(arc[1]) * sc + dy_b
            if not (inner_bb[0] - 450.0 <= cx <= inner_bb[2] + 450.0 and inner_bb[1] - 450.0 <= cy <= inner_bb[3] + 450.0):
                continue
            col_id = int(arc[5])
            full_circles.append((cx, cy, r_mm, col_id))

        # Detect paired green/blue twin circles (`排気グリル VB-GE150P` 150Φ×2: two r=70..190mm circles 140..460mm apart!)
        used_c: set[int] = set()
        for i in range(len(full_circles)):
            if i in used_c:
                continue
            cx1, cy1, r1, c1 = full_circles[i]
            if c1 not in (3, 6, 103, 104, 117):
                continue
            for j in range(i + 1, len(full_circles)):
                if j in used_c:
                    continue
                cx2, cy2, r2, c2 = full_circles[j]
                if c2 == c1 and abs(r1 - r2) <= 35.0 and 120.0 <= math.hypot(cx1 - cx2, cy1 - cy2) <= 480.0:
                    used_c.add(i)
                    used_c.add(j)
                    mx, my = 0.5 * (cx1 + cx2), 0.5 * (cy1 + cy2)
                    r_ref, r_name = _locate_room_for_point(sid, mx, my, model.rooms, room_geom, max_dist_mm=900.0)
                    short_c, ja_lbl = _CAT_META["exhaust_grille"]
                    installed_symbols.append({
                        "category": "exhaust_grille",
                        "code": short_c,
                        "categoryLabel": ja_lbl,
                        "rawText": "排気グリル 150Φ×2(図面記号)",
                        "story": sid,
                        "roomRef": r_ref,
                        "roomName": r_name or sid,
                        "xyMm": [round(mx, 1), round(my, 1)],
                        "source": "cad_symbol",
                        "confidence": 0.91,
                    })
                    break

        # Detect single colored ventilation fan circles (`パイプファン / 局所換気扇` green/blue circle near outer wall)
        for i, (cx1, cy1, r1, c1) in enumerate(full_circles):
            if i in used_c or c1 not in (3, 103, 117):
                continue
            near_outer = (
                min(abs(cx1 - inner_bb[0]), abs(cx1 - inner_bb[2]), abs(cy1 - inner_bb[1]), abs(cy1 - inner_bb[3])) <= 550.0
            )
            if not near_outer:
                continue
            r_ref, r_name = _locate_room_for_point(sid, cx1, cy1, model.rooms, room_geom, max_dist_mm=750.0)
            if r_ref:
                short_c, ja_lbl = _CAT_META["local_exhaust_fan"]
                installed_symbols.append({
                    "category": "local_exhaust_fan",
                    "code": short_c,
                    "categoryLabel": ja_lbl,
                    "rawText": "パイプファン記号",
                    "story": sid,
                    "roomRef": r_ref,
                    "roomName": r_name or sid,
                    "xyMm": [round(cx1, 1), round(cy1, 1)],
                    "source": "cad_symbol",
                    "confidence": 0.86,
                })

        # 2e. Colored Geometric Symbol Clustering (`床ガラリ`, `リタン600角`, `点検口600角`, `基礎人通口`, `床下AC`, `冷房AC`, `室間開口`, `給気口`)
        colored_segs_by_col: dict[str, list[tuple[float, float, float, float]]] = {"red": [], "green": [], "blue": []}
        for seg in bd.get("lines") or []:
            if len(seg) < 5:
                continue
            cid_s = int(seg[4])
            bucket = "red" if cid_s in (8, 102) else ("green" if cid_s in (3, 103, 117) else ("blue" if cid_s in (6, 104) else None))
            if bucket is None:
                continue
            x0 = float(seg[0]) * sc + dx_b
            y0 = float(seg[1]) * sc + dy_b
            x1 = float(seg[2]) * sc + dx_b
            y1 = float(seg[3]) * sc + dy_b
            L_s = math.hypot(x1 - x0, y1 - y0)
            # Filter out long block-zuke lines (> 2100mm) and tiny noise (< 30mm), keep strictly inside floorplan ± 750mm
            if not (30.0 <= L_s <= 2100.0):
                continue
            mx_s, my_s = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            if not (inner_bb[0] - 750.0 <= mx_s <= inner_bb[2] + 750.0 and inner_bb[1] - 750.0 <= my_s <= inner_bb[3] + 750.0):
                continue
            colored_segs_by_col[bucket].append((x0, y0, x1, y1))

        for b_kind, seg_list in colored_segs_by_col.items():
            # Cluster touching/nearby segments (within 95mm) into individual equipment symbols
            rem_s = list(seg_list)
            while rem_s:
                cl_s = [rem_s.pop(0)]
                cb = [
                    min(cl_s[0][0], cl_s[0][2]),
                    min(cl_s[0][1], cl_s[0][3]),
                    max(cl_s[0][0], cl_s[0][2]),
                    max(cl_s[0][1], cl_s[0][3]),
                ]
                grew_s = True
                while grew_s:
                    grew_s = False
                    for cand_s in list(rem_s):
                        sx0, sy0 = min(cand_s[0], cand_s[2]), min(cand_s[1], cand_s[3])
                        sx1, sy1 = max(cand_s[0], cand_s[2]), max(cand_s[1], cand_s[3])
                        if not (sx1 + 95.0 < cb[0] or sx0 - 95.0 > cb[2] or sy1 + 95.0 < cb[1] or sy0 - 95.0 > cb[3]):
                            cl_s.append(cand_s)
                            rem_s.remove(cand_s)
                            cb = [min(cb[0], sx0), min(cb[1], sy0), max(cb[2], sx1), max(cb[3], sy1)]
                            grew_s = True
                w_sym = cb[2] - cb[0]
                h_sym = cb[3] - cb[1]
                long_d = max(w_sym, h_sym)
                short_d = min(w_sym, h_sym)
                if long_d > 2150.0 or long_d < 220.0:
                    continue
                diag_cnt = sum(
                    1 for ax, ay, bx, by in cl_s
                    if abs(bx - ax) >= 60.0 and abs(by - ay) >= 60.0 and 0.28 <= abs(by - ay) / max(abs(bx - ax), 1.0) <= 3.5
                )
                ortho_cnt = sum(1 for ax, ay, bx, by in cl_s if abs(bx - ax) <= 22.0 or abs(by - ay) <= 22.0)
                cx_m, cy_m = 0.5 * (cb[0] + cb[2]), 0.5 * (cb[1] + cb[3])
                det_cat: str | None = None
                det_lbl = ""

                if b_kind == "red":
                    if 480.0 <= w_sym <= 740.0 and 480.0 <= h_sym <= 740.0 and diag_cnt >= 2 and ortho_cnt >= 3:
                        det_cat, det_lbl = "return_grille", "リタンガラリ600角(記号)"
                    elif 740.0 <= long_d <= 1550.0 and 330.0 <= short_d <= 720.0 and diag_cnt >= 1 and ortho_cnt >= 3:
                        det_cat, det_lbl = "underfloor_heating_ac", "床下暖房AC(記号)"
                    elif 480.0 <= long_d <= 1350.0 and 80.0 <= short_d <= 325.0 and diag_cnt >= 2 and ortho_cnt >= 2:
                        det_cat, det_lbl = "inspection_and_jintsuko", "基礎人通口(記号)"
                    elif 320.0 <= long_d <= 1850.0 and 32.0 <= short_d <= 235.0 and (long_d / max(short_d, 1.0)) >= 2.8 and ortho_cnt >= 3 and diag_cnt == 0:
                        det_cat, det_lbl = "floor_grille", "床ガラリ(記号)"
                    elif 260.0 <= long_d <= 850.0 and diag_cnt >= 1 and ortho_cnt <= 4 and len(cl_s) <= 7:
                        det_cat, det_lbl = "inter_room_opening", "室間開口(矢印記号)"
                elif b_kind == "green":
                    if 480.0 <= w_sym <= 740.0 and 480.0 <= h_sym <= 740.0 and diag_cnt >= 2 and ortho_cnt >= 3:
                        det_cat, det_lbl = "inspection_and_jintsuko", "床下点検口600角(記号)"
                elif b_kind == "blue":
                    if 680.0 <= long_d <= 1350.0 and 180.0 <= short_d <= 420.0 and diag_cnt >= 1 and ortho_cnt >= 3:
                        det_cat, det_lbl = "cooling_ac", "冷房メインAC(記号)"
                    elif 420.0 <= long_d <= 2100.0 and 40.0 <= short_d <= 240.0 and (long_d / max(short_d, 1.0)) >= 2.8 and ortho_cnt >= 3 and diag_cnt == 0:
                        det_cat, det_lbl = "fukashi_chase", "ふかし壁(記号)"
                    elif 350.0 <= long_d <= 1800.0 and 90.0 <= short_d <= 380.0 and ortho_cnt >= 2 and diag_cnt == 0:
                        near_ext = min(abs(cx_m - inner_bb[0]), abs(cx_m - inner_bb[2]), abs(cy_m - inner_bb[1]), abs(cy_m - inner_bb[3])) <= 700.0
                        if near_ext:
                            det_cat, det_lbl = "supply_port", "給気口150Φ×2(記号)"

                if det_cat is not None:
                    r_ref, r_name = _locate_room_for_point(sid, cx_m, cy_m, model.rooms, room_geom, max_dist_mm=1100.0)
                    short_c, ja_lbl = _CAT_META[det_cat]
                    installed_symbols.append({
                        "category": det_cat,
                        "code": short_c,
                        "categoryLabel": ja_lbl,
                        "rawText": det_lbl,
                        "story": sid,
                        "roomRef": r_ref,
                        "roomName": r_name or sid,
                        "xyMm": [round(cx_m, 1), round(cy_m, 1)],
                        "source": "cad_symbol",
                        "confidence": 0.90,
                    })

    installed_symbols = _dedup_symbols(installed_symbols, radius_mm=420.0)

    # -------------------------------------------------------------------------
    # 3. Solver-Recommended BAQOOL Equipment Overlay (Tagged Transparently as `sim_recommended`)
    # -------------------------------------------------------------------------
    recommended_symbols: list[dict[str, Any]] = []
    if recs:
        for rrec in recs.get("rooms") or []:
            opts = rrec.get("options") or []
            if opts:
                short_c, ja_lbl = _CAT_META["floor_grille"]
                recommended_symbols.append({
                    "category": "floor_grille",
                    "code": short_c,
                    "categoryLabel": ja_lbl,
                    "rawText": f"推奨 {rrec.get('grilleSpec', 'YV-15079')}",
                    "story": rrec.get("story", "1F"),
                    "roomRef": rrec.get("roomRef"),
                    "roomName": rrec.get("roomName", ""),
                    "xyMm": [round(float(opts[0]["xy"][0]), 1), round(float(opts[0]["xy"][1]), 1)],
                    "source": "sim_recommended",
                    "confidence": 0.95,
                })
    adv = (winter_res or {}).get("placementAdvisor") or (summer_res or {}).get("placementAdvisor") or {}
    uf_rec = (adv.get("underfloorAcPlacement") or {}).get("recommended")
    if uf_rec and uf_rec.get("xy"):
        short_c, ja_lbl = _CAT_META["underfloor_heating_ac"]
        recommended_symbols.append({
            "category": "underfloor_heating_ac",
            "code": short_c,
            "categoryLabel": ja_lbl,
            "rawText": "推奨 床下暖房AC 6.0kW",
            "story": "B",
            "roomRef": "B:2",
            "roomName": "熱源室",
            "xyMm": [round(float(uf_rec["xy"][0]), 1), round(float(uf_rec["xy"][1]), 1)],
            "source": "sim_recommended",
            "confidence": 0.94,
        })
    for jt in (adv.get("recommendedJintsuko") or [])[:8]:
        if jt.get("xy"):
            short_c, ja_lbl = _CAT_META["inspection_and_jintsuko"]
            recommended_symbols.append({
                "category": "inspection_and_jintsuko",
                "code": short_c,
                "categoryLabel": ja_lbl,
                "rawText": "推奨 基礎人通口",
                "story": "B",
                "roomRef": None,
                "roomName": "基礎立上り",
                "xyMm": [round(float(jt["xy"][0]), 1), round(float(jt["xy"][1]), 1)],
                "source": "sim_recommended",
                "confidence": 0.90,
            })

    counts_by_category: list[dict[str, Any]] = []
    for cid, short_c, ja_lbl in EQUIPMENT_CATEGORIES:
        cad_n = sum(1 for s in installed_symbols if s["category"] == cid)
        rec_n = sum(1 for s in recommended_symbols if s["category"] == cid)
        in_leg = any(ld["category"] == cid for ld in legend_defs)
        counts_by_category.append({
            "category": cid,
            "code": short_c,
            "label": ja_lbl,
            "cadDetected": cad_n,
            "simRecommended": rec_n,
            "inLegendTable": in_leg,
        })

    # -------------------------------------------------------------------------
    # 4. Assemble Pre-Flight `ExtractionProposal` (`抽出提案`)
    # -------------------------------------------------------------------------
    w_by_ref = {r["ref"]: r for r in ((winter_res or {}).get("rooms") or [])}
    c_by_ref = {r["ref"]: r for r in ((summer_res or {}).get("rooms") or [])}
    crawl_blocks = list((winter_res or {}).get("crawlspaceBlocks") or [])
    global_no = {str(k): int(v) for k, v in ((winter_res or {}).get("globalNoByRef") or {}).items()}
    raw_res = (winter_res or {}).get("baqoolRawResult") or {}
    raw_t_no = {int(r["no"]): float(r["temp"]) for r in (raw_res.get("rooms") or [])}

    proposed_blocks: list[dict[str, Any]] = []
    merged_wet_cores: list[dict[str, Any]] = []
    standalone_door_rooms: list[dict[str, Any]] = []

    for cb in crawl_blocks:
        bno = int(cb["no"])
        proposed_blocks.append({
            "no": bno,
            "story": "B",
            "name": cb.get("name", f"床下{bno}"),
            "areaM2": round(float(cb.get("area_m2", 0.0)), 2),
            "zoneKind": "crawlspace",
            "winterTempC": round(raw_t_no.get(bno, 20.0), 1),
            "summerTempC": None,
            "confidence": 0.96 if bno in (1, 2) else 0.93,
        })

    for idx, rz in enumerate(model.rooms, start=1):
        gno = global_no.get(rz.ref, idx + len(crawl_blocks))
        wr = w_by_ref.get(rz.ref) or {}
        cr = c_by_ref.get(rz.ref) or {}
        wt = wr.get("macroTempC", wr.get("coreLowerTempC"))
        ct = cr.get("coreLowerTempC", cr.get("macroTempC"))
        hg = room_geom.get(rz.ref) or {}
        area_use = float(hg.get("area_m2") or rz.area_m2)
        raw_nms = list(getattr(rz, "raw_names", None) or getattr(rz, "names", None) or [rz.name])
        proposed_blocks.append({
            "no": gno,
            "story": rz.story,
            "name": rz.name,
            "rawNames": raw_nms,
            "areaM2": round(area_use, 2),
            "zoneKind": rz.zone_kind,
            "winterTempC": round(float(wt), 1) if wt is not None else None,
            "summerTempC": round(float(ct), 1) if ct is not None else None,
            "confidence": 0.97 if hg else 0.88,
        })
        if rz.name.startswith("浴室・") or "・浴室" in rz.name:
            merged_wet_cores.append({
                "no": gno,
                "story": rz.story,
                "mergedName": rz.name,
                "members": raw_nms,
                "areaM2": round(area_use, 2),
                "reasonJa": "浴室と隣接脱衣・UTを単一水回りブロックとして統合（浴室の個別番号を省略）",
                "reasonKo": "욕실(UB)과 인접 탈의실/UT를 단일 수공간 블록으로 통합 (욕실 별도 번호 생략)",
            })
        if any(k in rz.name for k in ("食品庫", "パントリー", "納戸", "書斎", "トイレ")):
            standalone_door_rooms.append({
                "no": gno,
                "story": rz.story,
                "name": rz.name,
                "areaM2": round(area_use, 2),
                "reasonJa": "建具（ドア・引戸）および壁体で区画された独立室として単独ブロック維持",
                "reasonKo": "문(도어·미닫이)과 벽체로 구획된 독립 실로서 단독 블록 유지",
            })

    # Active doorway links from solved openings (`inter_1f`/`inter_2f` / `開放境界`)
    active_door_links: list[dict[str, Any]] = []
    for op in (raw_res.get("openings") or []):
        onm = str(op.get("name") or "")
        if any(k in onm for k in ("室内ドア", "開放境界", "階段開口", "階段接続")):
            active_door_links.append({
                "kind": onm,
                "fromNo": op.get("from"),
                "fromName": op.get("fromName"),
                "toNo": op.get("to"),
                "toName": op.get("toName"),
                "winterFlowM3h": round(float(op.get("m3h") or 0.0), 1),
            })

    bz_audit = (winter_res or {}).get("blockZukeAudit") or {}
    bz_score = float(bz_audit.get("score_0_100") or (96.0 if room_geom else 88.0))
    fname = str(building_ir.get("fileName") or "drawing.jww")
    ext = os.path.splitext(fname)[1].lower().lstrip(".") or "jww"

    confirmation_prompts: list[dict[str, str]] = []
    for mw in merged_wet_cores:
        confirmation_prompts.append({
            "kind": "wet_core_merge",
            "ja": f"{mw['story']} {'＋'.join(mw['members'][:2])} を「{mw['mergedName']}」(No.{mw['no']}, {mw['areaM2']}m²) として1ブロックに統合しました。",
            "ko": f"{mw['story']} {' + '.join(mw['members'][:2])} 공간을 '{mw['mergedName']}'(No.{mw['no']}, {mw['areaM2']}m²) 단일 블록으로 통합했습니다.",
        })
    for sr in standalone_door_rooms:
        if any(k in sr["name"] for k in ("食品庫", "パントリー", "書斎")):
            confirmation_prompts.append({
                "kind": "door_room_kept",
                "ja": f"{sr['story']} {sr['name']}(No.{sr['no']}, {sr['areaM2']}m²) は建具付きの独立室として単独ブロック化しました。",
                "ko": f"{sr['story']} {sr['name']}(No.{sr['no']}, {sr['areaM2']}m²)는 문이 있는 독립 실로 감지하여 단독 블록으로 분리했습니다.",
            })
    dz = adv.get("deadZones") or {}
    for ex2 in (dz.get("excluded2FRooms") or []):
        confirmation_prompts.append({
            "kind": "chase_warning",
            "ja": f"2F {ex2['roomName']} は直下1Fの壁・土間制約によりふかし壁経路の再確認が必要です。",
            "ko": f"2F {ex2['roomName']} 실은 직하 1F 벽체/토간 제약으로 후카시벽(ふかし壁) 경로 확인이 필요합니다.",
        })

    return {
        "schema": "baqool-extraction-proposal/1",
        "sourceFile": fname,
        "sourceFormat": ext,
        "confidenceScore": round(bz_score, 1),
        "summary": {
            "crawlspaceBlockCount": len(crawl_blocks),
            "roomBlockCount": len(model.rooms),
            "cadSymbolsDetected": len(installed_symbols),
            "legendCategoriesInSheet": len(legend_defs),
            "simRecommendedEquipment": len(recommended_symbols),
        },
        "proposedBlocks": proposed_blocks,
        "topologicalDecisions": {
            "mergedWetCores": merged_wet_cores,
            "standaloneDoorRooms": standalone_door_rooms,
            "activeDoorLinks": active_door_links,
        },
        "equipmentLegend": {
            "countsByCategory": counts_by_category,
            "legendDefinitions": legend_defs,
            "installedSymbols": installed_symbols,
            "recommendedSymbols": recommended_symbols,
        },
        "confirmationPrompts": confirmation_prompts,
    }
