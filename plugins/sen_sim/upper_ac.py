"""Empirical Upper-Floor / Wall-Mounted Cooling AC Detector & Physical Auditor.

Detects real CAD upper/cooling AC callouts (`冷房メインAC`, `冷房メイン用AC`,
`エアコン予定位置`, `冷房サブAC`, `エアコン取付(仮)`, bungalow `エアコン取付位置`),
decodes rated cooling capacity & model codes (e.g. `CS-K285D-W` -> 2.8kW,
`定格冷房能力2.8kW以上`), maps each unit to its exact 柱芯 room block, snaps to the
mounting wall, and ray-casts unobstructed blow clearance against CAD walls.
"""
from __future__ import annotations

import math
import os
import re
import unicodedata
from typing import Any


_SKIP_POS_TOKENS = (
    "室外機",
    "ダクト150",
    "給気ダクト",
    "換気ダクト",
    "ダクト経路",
    "スノーダクト",
    "ダクトレス",
    "配管",
    "リモコン",
    "サーモ",
    "維持管理",
    "設置しない",
    "施工例",
    "余長",
    "凡例",
    "床下エアコン",
    "床下AC",
    "床下暖房",
    "床下空間",
    "お客様には",
    "空間全体で",
    "構造計算",
)

# Model number patterns for Japanese wall-mounted room ACs (Panasonic CS-, Mitsubishi MSZ-, Daikin S/AN-, Hitachi RAS-, etc.)
_MODEL_KW_RE = re.compile(
    r"(?<![A-Z0-9])(?:CS|MSZ|RAS|AS|AY|AN)-[A-Z0-9\-]{0,5}?(22|25|28|36|40|56|63|71)\d[A-Z0-9\-]*",
    re.IGNORECASE,
)
_RATED_COOL_KW_RE = re.compile(r"(?:定格)?冷房能力\s*(\d+(?:\.\d+)?)\s*KW", re.IGNORECASE)
_ANY_KW_RE = re.compile(r"(\d+(?:\.\d+)?)\s*KW", re.IGNORECASE)

_CLASS_TO_KW = {
    "22": 2.2,
    "25": 2.5,
    "28": 2.8,
    "36": 3.6,
    "40": 4.0,
    "56": 5.6,
    "63": 6.3,
    "71": 7.1,
}


def _pt_in_poly(px: float, py: float, poly: list[list[float]]) -> bool:
    if len(poly) < 3:
        return False
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _dist_pt_to_bbox(px: float, py: float, bb: list[float]) -> float:
    dx = max(float(bb[0]) - px, 0.0, px - float(bb[2]))
    dy = max(float(bb[1]) - py, 0.0, py - float(bb[3]))
    return math.hypot(dx, dy)


def _story_inner_bbox(st_meta: dict[str, Any] | None) -> list[float] | None:
    if not st_meta:
        return None
    bbs: list[list[float]] = []
    for rm in (st_meta.get("rooms") or []):
        if str(rm.get("zoneKind") or "") == "exterior":
            continue
        nms = "".join(str(x) for x in (rm.get("names") or []))
        if any(k in nms for k in ("ポーチ", "バルコニー", "ベランダ", "テラス")) and not any(
            k in nms for k in ("玄関", "LDK", "L・D・K", "洋室", "和室", "ホール")
        ):
            continue
        bb = rm.get("bbox")
        if bb and len(bb) == 4:
            bbs.append([float(v) for v in bb])
    if not bbs:
        bb_s = st_meta.get("bbox")
        if bb_s and len(bb_s) == 4:
            return [float(v) for v in bb_s]
        return None
    return [
        min(b[0] for b in bbs),
        min(b[1] for b in bbs),
        max(b[2] for b in bbs),
        max(b[3] for b in bbs),
    ]


def _extract_model_and_kw(building_ir: dict[str, Any]) -> tuple[str | None, float | None, bool]:
    """Scan all on-paper texts (including legends & exterior notes) for cooling AC model, rated kW, and cold-region aux-heating spec."""
    model_code: str | None = None
    rated_kw: float | None = None
    cold_region_aux_heat = False

    for tv in (building_ir.get("texts") or []):
        txt = unicodedata.normalize("NFKC", str(tv.get("text") or "")).strip()
        if not txt or len(txt) > 90:
            continue
        up = txt.upper()
        if "補助暖房" in txt or "寒冷地用AC" in up:
            cold_region_aux_heat = True
        # Skip underfloor heating AC model/capacity lines
        if any(u in txt or u in up for u in ("床下エアコン", "床下AC", "床下暖房", "定格暖房能力")):
            continue
        m_kw = _RATED_COOL_KW_RE.search(up)
        if m_kw:
            try:
                val = float(m_kw.group(1))
                if 1.8 <= val <= 8.0:
                    rated_kw = val
            except ValueError:
                pass
        if ("エアコン" in txt or "冷房" in txt or "AC" in up) and model_code is None:
            m_mod = _MODEL_KW_RE.search(up)
            if m_mod:
                model_code = m_mod.group(0)
                if rated_kw is None:
                    rated_kw = _CLASS_TO_KW.get(m_mod.group(1))
    return model_code, rated_kw, cold_region_aux_heat


def _measure_mounting_wall_and_blow(
    pt: tuple[float, float],
    story_meta: dict[str, Any] | None,
    room_bb: list[float] | None,
) -> dict[str, Any]:
    """Snap AC point to nearest structural wall and ray-cast unobstructed cold-air throw distance."""
    px, py = float(pt[0]), float(pt[1])
    walls = list((story_meta or {}).get("walls") or [])
    # Collect orthogonal wall segments (length >= 450mm)
    h_walls: list[tuple[float, float, float]] = []  # (y, x0, x1)
    v_walls: list[tuple[float, float, float]] = []  # (x, y0, y1)
    for w in walls:
        a = w.get("a") or w.get("start")
        b = w.get("b") or w.get("end")
        if not a or not b or len(a) < 2 or len(b) < 2:
            continue
        ax, ay, bx, by = float(a[0]), float(a[1]), float(b[0]), float(b[1])
        if abs(ay - by) <= 45.0 and abs(ax - bx) >= 450.0:
            h_walls.append(((ay + by) * 0.5, min(ax, bx), max(ax, bx)))
        elif abs(ax - bx) <= 45.0 and abs(ay - by) >= 450.0:
            v_walls.append(((ax + bx) * 0.5, min(ay, by), max(ay, by)))

    # Fallback to room bbox edges if CAD wall vector list is sparse
    if not h_walls and not v_walls and room_bb:
        x0, y0, x1, y1 = [float(v) for v in room_bb]
        h_walls = [(y0, x0, x1), (y1, x0, x1)]
        v_walls = [(x0, y0, y1), (x1, y0, y1)]

    # Determine room center to decide which direction is INWARD from the mounting wall
    if room_bb:
        rcx = (float(room_bb[0]) + float(room_bb[2])) * 0.5
        rcy = (float(room_bb[1]) + float(room_bb[3])) * 0.5
    else:
        s_bb = _story_inner_bbox(story_meta) or [px - 2000.0, py - 2000.0, px + 2000.0, py + 2000.0]
        rcx = (s_bb[0] + s_bb[2]) * 0.5
        rcy = (s_bb[1] + s_bb[3]) * 0.5

    # Find nearest wall segment within 950mm
    best_dist = 1e9
    wall_side = "N"
    blow_dir = "S"
    snapped = (px, py)

    for wy, wx0, wx1 in h_walls:
        if wx0 - 350.0 <= px <= wx1 + 350.0:
            d = abs(py - wy)
            if d < best_dist:
                best_dist = d
                snapped = (max(wx0 + 200.0, min(wx1 - 200.0, px)) if (wx1 - wx0) > 450.0 else px, wy)
                if rcy >= wy:
                    wall_side, blow_dir = "S", "N"
                else:
                    wall_side, blow_dir = "N", "S"
    for wx, wy0, wy1 in v_walls:
        if wy0 - 350.0 <= py <= wy1 + 350.0:
            d = abs(px - wx)
            if d < best_dist:
                best_dist = d
                snapped = (wx, max(wy0 + 200.0, min(wy1 - 200.0, py)) if (wy1 - wy0) > 450.0 else py)
                if rcx >= wx:
                    wall_side, blow_dir = "W", "E"
                else:
                    wall_side, blow_dir = "E", "W"

    if best_dist > 950.0 and room_bb:
        x0, y0, x1, y1 = [float(v) for v in room_bb]
        sides = [
            (abs(py - y1), "N", "S", (px, y1)),
            (abs(py - y0), "S", "N", (px, y0)),
            (abs(px - x0), "W", "E", (x0, py)),
            (abs(px - x1), "E", "W", (x1, py)),
        ]
        sides.sort(key=lambda s: s[0])
        best_dist, wall_side, blow_dir, snapped = sides[0]

    # Ray-cast from snapped point in `blow_dir` to measure unobstructed throw distance (ignore mounting wall < 300mm)
    sx, sy = snapped
    s_bb = _story_inner_bbox(story_meta) or (room_bb or [sx - 4000.0, sy - 4000.0, sx + 4000.0, sy + 4000.0])
    max_throw = 6000.0
    if blow_dir == "S":
        hits = [sy - wy for wy, wx0, wx1 in h_walls if wx0 - 150.0 <= sx <= wx1 + 150.0 and sy - wy >= 350.0]
        hits.append(max(350.0, sy - float(s_bb[1])))
        throw_mm = min(hits) if hits else max_throw
    elif blow_dir == "N":
        hits = [wy - sy for wy, wx0, wx1 in h_walls if wx0 - 150.0 <= sx <= wx1 + 150.0 and wy - sy >= 350.0]
        hits.append(max(350.0, float(s_bb[3]) - sy))
        throw_mm = min(hits) if hits else max_throw
    elif blow_dir == "W":
        hits = [sx - wx for wx, wy0, wy1 in v_walls if wy0 - 150.0 <= sy <= wy1 + 150.0 and sx - wx >= 350.0]
        hits.append(max(350.0, sx - float(s_bb[0])))
        throw_mm = min(hits) if hits else max_throw
    else:  # E
        hits = [wx - sx for wx, wy0, wy1 in v_walls if wy0 - 150.0 <= sy <= wy1 + 150.0 and wx - sx >= 350.0]
        hits.append(max(350.0, float(s_bb[2]) - sx))
        throw_mm = min(hits) if hits else max_throw

    # Offset visual indoor-unit center slightly inward (140mm) from the mounting wall face
    inward = {"N": (0.0, -140.0), "S": (0.0, 140.0), "E": (-140.0, 0.0), "W": (140.0, 0.0)}[wall_side]
    unit_xy = [round(sx + inward[0], 1), round(sy + inward[1], 1)]

    return {
        "wallSide": wall_side,
        "blowDir": blow_dir,
        "snappedWallXy": [round(sx, 1), round(sy, 1)],
        "unitXy": unit_xy,
        "snapDistMm": round(best_dist, 1),
        "unobstructedBlowMm": round(min(throw_mm, max_throw), 0),
    }


def _match_room_for_point(
    pt: tuple[float, float],
    story_id: str,
    model_rooms: list[Any],
    room_geom_by_ref: dict[str, dict[str, Any]] | None = None,
) -> tuple[Any | None, list[float] | None]:
    """Match a detected AC point to its containing (or nearest within 750mm) room on `story_id`."""
    px, py = float(pt[0]), float(pt[1])
    cands = [r for r in model_rooms if getattr(r, "story", None) == story_id]
    if not cands:
        return None, None
    _EXCL_AC_ROOM_KWS = (
        "トイレ", "WC", "浴室", "UB", "シューズクローク", "SCL", "SIC",
        "パントリー", "食品庫", "収納", "物入", "押入", "クローゼット",
    )
    eligible = [
        r for r in cands
        if not any(k in str(getattr(r, "name", "")) or k in str(getattr(r, "name", "")).upper() for k in _EXCL_AC_ROOM_KWS)
    ]
    use_cands = eligible or cands
    # 1. Exact polygon containment first (prefer 柱芯 geometry if available)
    for r in use_cands:
        rg = (room_geom_by_ref or {}).get(r.ref)
        polys = (
            (rg.get("sub_polygons") or ([rg["polygon"]] if rg.get("polygon") else []))
            if rg
            else (getattr(r, "sub_polygons_mm", None) or ([r.polygon_mm] if getattr(r, "polygon_mm", None) else []))
        )
        if any(_pt_in_poly(px, py, p) for p in polys if len(p) >= 3):
            bb = rg["bbox"] if (rg and rg.get("bbox")) else list(r.bbox_mm)
            return r, bb
    # 2. Nearest room bbox (preferring 階段・ホール / LDK on ties for wall-mounted labels right on 吹抜/stair beam)
    def _rank(r: Any) -> tuple[float, int]:
        rg = (room_geom_by_ref or {}).get(r.ref)
        bb = rg["bbox"] if (rg and rg.get("bbox")) else list(r.bbox_mm)
        d = _dist_pt_to_bbox(px, py, bb)
        is_pref = 0 if any(k in str(r.name) for k in ("階段", "ホール", "LDK", "リビング", "ダイニング")) else 1
        return (round(d / 200.0) * 200.0, is_pref)

    best_r = min(use_cands, key=_rank)
    rg_b = (room_geom_by_ref or {}).get(best_r.ref)
    bb_b = rg_b["bbox"] if (rg_b and rg_b.get("bbox")) else list(best_r.bbox_mm)
    return best_r, bb_b


def detect_upper_cooling_acs(
    building_ir: dict[str, Any],
    model: Any,
    uval: dict[str, Any] | None = None,
    *,
    room_geom_by_ref: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Empirically detect and audit upper-floor main cooling AC and 1F auxiliary cooling AC from CAD IR."""
    asm = building_ir.get("assembly") or {}
    stories = asm.get("stories") or [] if isinstance(asm, dict) else []
    story_1f = next((s for s in stories if s.get("id") == "1F"), stories[0] if stories else None)
    story_2f = next((s for s in stories if s.get("id") == "2F"), None)
    has_2f = any(getattr(r, "story", None) == "2F" for r in getattr(model, "rooms", []))
    region = int((uval or {}).get("region") or 2)
    rec_min_kw = 2.8 if region <= 3 else 4.0

    s1_src = os.path.basename(str((story_1f or {}).get("sourceFile") or ""))
    s2_src = os.path.basename(str((story_2f or {}).get("sourceFile") or ""))
    s1_off = ((story_1f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
    s2_off = ((story_2f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
    bb_1f = _story_inner_bbox(story_1f)
    bb_2f = _story_inner_bbox(story_2f)

    # Extract cooling AC model / rated kW metadata across all sheets (including 凡例 / exterior notes)
    model_code, rated_kw, cold_region_aux_heat = _extract_model_and_kw(building_ir)

    # Check void (吹抜) and stair bboxes on 2F/1F to evaluate cold-air sinking effectiveness
    void_bbs_2f: list[list[float]] = []
    for rm in ((story_2f or {}).get("rooms") or []):
        nms = "".join(str(x) for x in (rm.get("names") or []))
        if ("吹抜" in nms or "吹き抜" in nms) and rm.get("bbox"):
            void_bbs_2f.append([float(v) for v in rm["bbox"]])
    stair_bbs_all: list[list[float]] = []
    for st in (story_1f, story_2f):
        for sb in ((st or {}).get("stairs") or []):
            if sb.get("bbox"):
                stair_bbs_all.append([float(v) for v in sb["bbox"]])
        for rm in ((st or {}).get("rooms") or []):
            nms = "".join(str(x) for x in (rm.get("names") or []))
            if (str(rm.get("zoneKind") or "") == "stair" or "階段" in nms) and rm.get("bbox"):
                stair_bbs_all.append([float(v) for v in rm["bbox"]])

    main_cands: list[tuple[int, float, dict[str, Any]]] = []
    aux_1f_cands: list[tuple[int, float, dict[str, Any]]] = []

    for tv in (building_ir.get("texts") or []):
        sf = os.path.basename(str(tv.get("sourceFile") or ""))
        # Never take placement coordinates from legend or site-plan or foundation sheets
        if any(k in sf for k in ("凡例", "配置", "基礎", "立面", "断面")):
            continue
        txt = unicodedata.normalize("NFKC", str(tv.get("text") or "")).strip()
        if not txt or len(txt) > 36:
            continue
        up = txt.upper()
        if any(bad in txt or bad in up for bad in _SKIP_POS_TOKENS):
            continue
        # Reject bare 2-char "AC" (often outdoor unit symbols outside north wall)
        if up == "AC":
            continue
        if not any(k in txt or k in up for k in ("冷房メイン", "冷房サブ", "冷房AC", "冷房用AC", "補助冷房", "エアコン予定", "エアコン取付", "エアコン位置", "2Fエアコン", "2階エアコン", "エアコン室内機", "エアコン(室内機)")):
            continue

        at = tv.get("at") or []
        if len(at) < 2:
            continue
        rx, ry = float(at[0]), float(at[1])
        st_hits: list[tuple[float, str, tuple[float, float], list[float] | None]] = []
        if story_1f is not None and (not s1_src or not sf or sf == s1_src):
            p1 = (rx + float(s1_off[0]), ry + float(s1_off[1]))
            d1 = _dist_pt_to_bbox(p1[0], p1[1], bb_1f) if bb_1f else 0.0
            if d1 <= 2600.0:
                st_hits.append((d1, "1F", p1, bb_1f))
        if story_2f is not None and (not s2_src or not sf or sf == s2_src):
            p2 = (rx + float(s2_off[0]), ry + float(s2_off[1]))
            d2 = _dist_pt_to_bbox(p2[0], p2[1], bb_2f) if bb_2f else 0.0
            if d2 <= 2600.0:
                if s1_src and s2_src and s1_src != s2_src and sf == s2_src:
                    st_hits = [(d2, "2F", p2, bb_2f)]
                else:
                    st_hits.append((d2, "2F", p2, bb_2f))
        if not st_hits:
            continue
        st_hits.sort(key=lambda x: x[0])
        dist_out, st_id, (px, py), st_bb = st_hits[0]
        in_env = dist_out <= 650.0
        clamped_pt = (
            max(st_bb[0] + 250.0, min(st_bb[2] - 250.0, px)),
            max(st_bb[1] + 250.0, min(st_bb[3] - 250.0, py)),
        ) if (st_bb and not in_env) else (px, py)

        cand_info = {
            "story": st_id,
            "rawText": txt,
            "rawXy": [round(px, 1), round(py, 1)],
            "xy": [round(clamped_pt[0], 1), round(clamped_pt[1], 1)],
            "inEnvelope": in_env,
            "source": "cad_in_envelope" if in_env else "cad_exterior_leader",
        }

        is_sub_kw = any(k in txt or k in up for k in ("冷房サブ", "補助冷房", "エアコン取付(仮)", "冷房AC追加"))
        is_main_kw = any(k in txt or k in up for k in ("冷房メイン", "冷房用AC", "冷房AC", "2Fエアコン", "2階エアコン"))
        is_generic_pos = any(k in txt for k in ("エアコン予定", "エアコン取付位置", "エアコン位置"))

        if has_2f:
            if st_id == "2F":
                if is_main_kw and in_env:
                    main_cands.append((0, dist_out, cand_info))
                elif is_generic_pos and in_env:
                    main_cands.append((1, dist_out, cand_info))
                elif is_main_kw and not in_env:
                    main_cands.append((2, dist_out, cand_info))
            elif st_id == "1F" and in_env:
                if is_sub_kw:
                    aux_1f_cands.append((0, dist_out, cand_info))
                elif is_generic_pos:
                    aux_1f_cands.append((1, dist_out, cand_info))
        else:
            # 平屋 (1-story): main cooling AC is on 1F (distinct from 床下エアコン which was already excluded)
            if st_id == "1F":
                if is_main_kw and in_env:
                    main_cands.append((0, dist_out, cand_info))
                elif (is_generic_pos or is_sub_kw) and in_env:
                    main_cands.append((1, dist_out, cand_info))
                elif is_main_kw and not in_env:
                    main_cands.append((2, dist_out, cand_info))

    def _finalize_unit(
        cand: dict[str, Any] | None,
        role: str,
        default_story: str,
        default_kw: float,
    ) -> dict[str, Any] | None:
        if cand is None:
            return None
        st_id = str(cand["story"])
        st_meta = story_2f if st_id == "2F" else story_1f
        pt = (float(cand["xy"][0]), float(cand["xy"][1]))
        rm, rbb = _match_room_for_point(pt, st_id, getattr(model, "rooms", []), room_geom_by_ref)
        geom = _measure_mounting_wall_and_blow(pt, st_meta, rbb)
        near_void = any(_dist_pt_to_bbox(pt[0], pt[1], vb) <= 900.0 for vb in void_bbs_2f) if st_id == "2F" else False
        near_stair = any(_dist_pt_to_bbox(pt[0], pt[1], sb) <= 1400.0 for sb in stair_bbs_all)
        rname = str(getattr(rm, "name", "") or "")
        is_hall_or_stair = any(k in rname for k in ("階段", "ホール", "廊下"))
        is_ldk = any(k in rname.upper() for k in ("LDK", "リビング", "ダイニング", "LD", "DK"))

        # Placement quality audit (empirical BAQOOL standard)
        min_throw_req = 1600.0 if (st_id == "2F" and is_hall_or_stair) else 2200.0
        blow_ok = float(geom["unobstructedBlowMm"]) >= min_throw_req
        if role == "main_cooling" and has_2f:
            if near_void:
                placement_grade = "optimal_void_edge"
            elif is_hall_or_stair or near_stair:
                placement_grade = "optimal_stair_hall"
            else:
                placement_grade = "warning_closed_room"
        elif is_ldk:
            placement_grade = "optimal_ldk"
        else:
            placement_grade = "ok_general"

        eff_kw = rated_kw if (role == "main_cooling" and rated_kw is not None) else default_kw
        cap_ok = (eff_kw >= rec_min_kw) if role == "main_cooling" else (eff_kw >= 2.0)

        return {
            "role": role,
            "detected": True,
            "story": st_id,
            "source": cand["source"],
            "rawText": cand["rawText"],
            "rawXy": cand["rawXy"],
            "xy": geom["unitXy"],
            "snappedWallXy": geom["snappedWallXy"],
            "wallSide": geom["wallSide"],
            "blowDir": geom["blowDir"],
            "snapDistMm": geom["snapDistMm"],
            "unobstructedBlowMm": geom["unobstructedBlowMm"],
            "blowClearanceOk": blow_ok,
            "roomRef": getattr(rm, "ref", None),
            "roomName": rname or None,
            "overVoid": near_void,
            "overStair": near_stair or is_hall_or_stair,
            "placementGrade": placement_grade,
            "modelCode": model_code if role == "main_cooling" else None,
            "ratedCoolingKw": eff_kw,
            "recommendedMinKw": rec_min_kw if role == "main_cooling" else 2.0,
            "capacityOk": cap_ok,
            "coldRegionAuxHeating": cold_region_aux_heat if role == "main_cooling" else False,
        }

    main_cands.sort(key=lambda x: (x[0], x[1]))
    aux_1f_cands.sort(key=lambda x: (x[0], x[1]))

    main_unit = _finalize_unit(main_cands[0][2] if main_cands else None, "main_cooling", "2F" if has_2f else "1F", rec_min_kw)
    aux_1f_unit = _finalize_unit(aux_1f_cands[0][2] if aux_1f_cands else None, "aux_cooling_1f", "1F", 2.2)

    # If no explicit main cooling AC callout was found in CAD, provide a transparent recommended fallback (detected=False)
    if main_unit is None:
        st_fb = "2F" if has_2f else "1F"
        st_meta_fb = story_2f if has_2f else story_1f
        pool_fb = [
            r for r in getattr(model, "rooms", [])
            if getattr(r, "story", None) == st_fb
            and (
                any(k in str(r.name) for k in ("階段", "ホール", "廊下"))
                if has_2f
                else any(k in str(r.name).upper() for k in ("LDK", "リビング", "LD"))
            )
        ] or [r for r in getattr(model, "rooms", []) if getattr(r, "story", None) == st_fb]
        if pool_fb:
            rm_fb = max(pool_fb, key=lambda r: float(getattr(r, "area_m2", 0.0)))
            rg_fb = (room_geom_by_ref or {}).get(rm_fb.ref)
            rbb_fb = rg_fb["bbox"] if (rg_fb and rg_fb.get("bbox")) else list(rm_fb.bbox_mm)
            pt_fb = ((float(rbb_fb[0]) + float(rbb_fb[2])) * 0.5, float(rbb_fb[3]) - 150.0)
            geom_fb = _measure_mounting_wall_and_blow(pt_fb, st_meta_fb, rbb_fb)
            main_unit = {
                "role": "main_cooling",
                "detected": False,
                "story": st_fb,
                "source": "auto_recommended",
                "rawText": None,
                "rawXy": None,
                "xy": geom_fb["unitXy"],
                "snappedWallXy": geom_fb["snappedWallXy"],
                "wallSide": geom_fb["wallSide"],
                "blowDir": geom_fb["blowDir"],
                "snapDistMm": geom_fb["snapDistMm"],
                "unobstructedBlowMm": geom_fb["unobstructedBlowMm"],
                "blowClearanceOk": float(geom_fb["unobstructedBlowMm"]) >= 1600.0,
                "roomRef": rm_fb.ref,
                "roomName": rm_fb.name,
                "overVoid": False,
                "overStair": any(k in str(rm_fb.name) for k in ("階段", "ホール")),
                "placementGrade": "auto_recommended",
                "modelCode": model_code,
                "ratedCoolingKw": rated_kw or rec_min_kw,
                "recommendedMinKw": rec_min_kw,
                "capacityOk": (rated_kw or rec_min_kw) >= rec_min_kw,
                "coldRegionAuxHeating": cold_region_aux_heat,
            }

    warnings: list[str] = []
    if main_unit:
        if not main_unit["detected"]:
            warnings.append(f"{main_unit['story']}冷房メインAC記載未検出のため推奨位置({main_unit['roomName']})を仮設定")
        if main_unit["placementGrade"] == "warning_closed_room":
            warnings.append(f"2F冷房ACが個室({main_unit['roomName']})内に配置 — 階段・ホールまたは吹抜付近への移設推奨")
        if not main_unit["blowClearanceOk"]:
            warnings.append(f"上階冷房AC前方吹出距離 {int(main_unit['unobstructedBlowMm'])}mm (推奨 >=1600mm)")
        if not main_unit["capacityOk"]:
            warnings.append(f"上階冷房AC能力 {main_unit['ratedCoolingKw']}kW < 地域推奨 {main_unit['recommendedMinKw']}kW")

    return {
        "mainCoolingAc": main_unit,
        "auxCoolingAc1F": aux_1f_unit,
        "detectedCount": int(bool(main_unit and main_unit.get("detected"))) + int(bool(aux_1f_unit and aux_1f_unit.get("detected"))),
        "modelCode": model_code,
        "ratedCoolingKw": rated_kw,
        "coldRegionAuxHeating": cold_region_aux_heat,
        "warnings": warnings,
    }
