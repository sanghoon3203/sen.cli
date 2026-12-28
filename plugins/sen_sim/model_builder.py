"""Unified BAQOOL v2 Model Builder & Closed-Loop Comfort Optimizer.

Compiles `sen-building-ir/1` + `uvalue.py` + `physics.BuildingModel` into a faithful
multi-block `house_spec` (closed loop `給気口 + リタン(階段1~5段) -> ①給気室 -> LDK下 ②熱源室 -> ③~k床下 -> 1F/2F`),
optimizes `床ガラリ` (JOTO YV) and `ふかし壁/PS` (`A_net >= 0.08 m2`, non-exposed priority),
couples macro BAQOOL temperatures/flows into 2.5D `solve_room_subzones`, and computes
required heat-source temperature guidance when default `30.0C` cannot reach `23.0C`.
"""
from __future__ import annotations

import math
import os
import re
import unicodedata
from typing import Any

from .baqool_solver import (
    GRILLE_ALPHA_MAP,
    solve_house_spec,
    solve_required_heat_source_temp,
)
from .block_zuke_auditor import audit_block_zuke
from .hashira_grid import build_hashira_grid_zoning, nuno_jintsuko_for_span_m
from .physics import BuildingModel, RoomZone, solve_room_subzones
from .placement_advisor import (
    apply_physical_chase_constraints,
    map_text_to_story,
    story_inner_bbox,
)

GRILLE_LADDER: list[tuple[str, int, str, float]] = [
    ("yv-7560", 1, "YV-7560", 0.0086),
    ("yv-15079", 1, "YV-15079", 0.0350),
    ("yv-15079", 2, "YV-15079×2", 0.0700),
    ("yv-150170", 1, "YV-150170", 0.0750),
    ("yv-150170", 2, "YV-150170×2", 0.1500),
]

EXCLUDED_GRILLE_KW = ("玄関", "土間", "ポーチ", "バルコニー", "ベランダ")

HIDDEN_PRIORITY = {"cupboard": 0, "ps": 1, "closet": 2, "exposed": 3}


def _bbox_overlap_m2(a: list[float], b: list[float]) -> float:
    ox = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    oy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return (ox * oy) / 1.0e6


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _poly_shared_edge_len(p1: list[list[float]], p2: list[list[float]], tol: float = 320.0) -> float:
    """Measure parallel overlapping wall boundary length (m) between two room polygons."""
    if len(p1) < 3 or len(p2) < 3:
        return 0.0
    total_mm = 0.0
    n1, n2 = len(p1), len(p2)
    for i in range(n1):
        ax, ay = float(p1[i][0]), float(p1[i][1])
        bx, by = float(p1[(i + 1) % n1][0]), float(p1[(i + 1) % n1][1])
        la = math.hypot(bx - ax, by - ay)
        if la < 350.0:
            continue
        ux, uy = (bx - ax) / la, (by - ay) / la
        for j in range(n2):
            cx, cy = float(p2[j][0]), float(p2[j][1])
            dx, dy = float(p2[(j + 1) % n2][0]), float(p2[(j + 1) % n2][1])
            lb = math.hypot(dx - cx, dy - cy)
            if lb < 350.0:
                continue
            vx, vy = (dx - cx) / lb, (dy - cy) / lb
            if abs(ux * vx + uy * vy) < 0.96:
                continue
            if abs((cx - ax) * (-uy) + (cy - ay) * ux) > tol:
                continue
            t0 = (cx - ax) * ux + (cy - ay) * uy
            t1 = (dx - ax) * ux + (dy - ay) * uy
            ov = min(la, max(t0, t1)) - max(0.0, min(t0, t1))
            if ov >= 350.0:
                total_mm += ov
    return total_mm / 1000.0


def _room_edge_touch(
    b1: list[float],
    b2: list[float],
    tol: float = 350.0,
    poly1: list[list[float]] | None = None,
    poly2: list[list[float]] | None = None,
    sub_polys1: list[list[list[float]]] | None = None,
    sub_polys2: list[list[list[float]]] | None = None,
    sub_bbs1: list[list[float]] | None = None,
    sub_bbs2: list[list[float]] | None = None,
) -> float | None:
    polys_a = [p for p in (sub_polys1 or ([poly1] if poly1 else [])) if p and len(p) >= 3]
    polys_b = [p for p in (sub_polys2 or ([poly2] if poly2 else [])) if p and len(p) >= 3]
    if polys_a and polys_b:
        best_poly = 0.0
        for pa in polys_a:
            for pb in polys_b:
                plen = _poly_shared_edge_len(pa, pb, tol=tol)
                if plen > best_poly:
                    best_poly = plen
        if best_poly >= 0.40:
            return round(best_poly, 3)
    bbs_a = sub_bbs1 or [b1]
    bbs_b = sub_bbs2 or [b2]
    best_bb = 0.0
    for ba in bbs_a:
        for bb_ in bbs_b:
            x_ov = min(ba[2], bb_[2]) - max(ba[0], bb_[0])
            y_ov = min(ba[3], bb_[3]) - max(ba[1], bb_[1])
            if x_ov >= 400.0 and (abs(ba[3] - bb_[1]) <= tol or abs(ba[1] - bb_[3]) <= tol):
                best_bb = max(best_bb, x_ov / 1000.0)
            if y_ov >= 400.0 and (abs(ba[2] - bb_[0]) <= tol or abs(ba[0] - bb_[2]) <= tol):
                best_bb = max(best_bb, y_ov / 1000.0)
    if best_bb >= 0.40:
        return round(best_bb, 3)
    x_ov = min(b1[2], b2[2]) - max(b1[0], b2[0])
    y_ov = min(b1[3], b2[3]) - max(b1[1], b2[1])
    if x_ov >= 400.0:
        for ya in (b1[1], b1[3]):
            for yb in (b2[1], b2[3]):
                if abs(ya - yb) <= tol:
                    return x_ov / 1000.0
    if y_ov >= 400.0:
        for xa in (b1[0], b1[2]):
            for xb in (b2[0], b2[2]):
                if abs(xa - xb) <= tol:
                    return y_ov / 1000.0
    return None


def _pick_initial_grille_idx(rz: RoomZone, outdoor_c: float) -> int:
    q_w = (rz.ua_out_wk + rz.ua_gnd_wk) * max(12.0, 23.0 - outdoor_c)
    if "トイレ" in rz.name or "WC" in rz.name.upper() or rz.area_m2 < 2.5:
        return 0  # YV-7560
    if rz.zone_kind != "habitable" and rz.area_m2 < 6.5:
        return 0  # YV-7560
    if rz.area_m2 < 10.0 and q_w < 300.0:
        return 1  # YV-15079
    if rz.area_m2 < 20.0:
        return 2  # YV-15079 x 2
    return 3      # YV-150170


def _build_fukashi_specs(width_mm: float, depth_mm: float, *, kind: str = "fukashi", stud_pitch_mm: float = 910.0) -> dict[str, Any]:
    w_m = width_mm / 1000.0
    d_m = depth_mm / 1000.0
    studs = 0 if kind == "ps" else int(max(0, math.floor(width_mm / stud_pitch_mm)))
    pipe_ded = 0.0143 if kind == "ps" else 0.0
    a_net = max(0.005, round(w_m * d_m - 0.045 * d_m * studs - pipe_ded, 4))
    return {
        "kind": kind,
        "duct_code": "PS" if kind == "ps" else f"D{int(depth_mm)}",
        "width_mm": width_mm,
        "depth_mm": depth_mm,
        "stud_count": studs,
        "pipe_deduction_m2": pipe_ded,
        "net_area_m2": a_net,
        "pass008": a_net >= 0.08,
    }


def _rank_chase_candidates_for_2f_room(
    r2: RoomZone,
    r1_rooms: list[RoomZone],
    cad_chases: list[dict[str, Any]],
) -> dict[str, Any]:
    """Select best ふかし壁/PS candidate prioritizing ① hidden zone, ② straight vertical, ③ >=0.08m2."""
    # 1. Check CAD-extracted chases aligned with r2
    matching_cad = []
    for ch in cad_chases:
        cx, cy = (ch.get("at") or [0.0, 0.0])[:2]
        bb = r2.bbox_mm
        inside = bb[0] - 450.0 <= cx <= bb[2] + 450.0 and bb[1] - 450.0 <= cy <= bb[3] + 450.0
        d = _dist((cx, cy), r2.centroid_mm)
        if inside or d <= 2200.0:
            hid = str(ch.get("hiddenZoneKind") or "exposed")
            straight = bool(ch.get("straightVertical", inside))
            pass008 = bool(ch.get("pass008", float(ch.get("netAreaM2", 0.0)) >= 0.08))
            ext = bool(ch.get("touchesExterior", False))
            score = (
                (0 if pass008 else 100)
                + HIDDEN_PRIORITY.get(hid, 3) * 10
                + (0 if straight else 8)
                + (5 if ext else 0)
                + d / 1000.0
            )
            matching_cad.append((score, ch))

    if matching_cad:
        matching_cad.sort(key=lambda x: x[0])
        best = matching_cad[0][1]
        straight = bool(best.get("straightVertical", True))
        return {
            "source": "cad_extracted",
            "ref": best.get("ref"),
            "kind": best.get("kind", "fukashi"),
            "duct_code": "PS" if best.get("kind") == "ps" else f"D{int(best.get('depthMm', 105))}",
            "width_mm": float(best.get("widthMm", 910.0)),
            "depth_mm": float(best.get("depthMm", 105.0)),
            "stud_count": int(best.get("studCount", 1)),
            "pipe_deduction_m2": float(best.get("pipeDeductionM2", 0.0)),
            "net_area_m2": float(best.get("netAreaM2", 0.09)),
            "pass008": bool(best.get("pass008", True)),
            "hidden_zone": str(best.get("hiddenZoneKind") or "exposed"),
            "straight_vertical": straight,
            "loss_factor": 0.7 if straight else 0.5,
            "touches_exterior": bool(best.get("touchesExterior", False)),
            "at": best.get("at") or list(r2.centroid_mm),
            "r1_room_ref": None,
        }

    # 2. Synthesize prioritized candidate from aligned 1F rooms (hidden zones > straight > interior)
    cands: list[tuple[float, dict[str, Any]]] = []
    for r1 in r1_rooms:
        if r1.zone_kind == "bath":
            continue
        ov = _bbox_overlap_m2(r1.bbox_mm, r2.bbox_mm)
        d = _dist(r1.centroid_mm, r2.centroid_mm)
        rn = r1.name.upper()
        if any(k in r1.name for k in ("キッチン", "食器", "カップ", "パントリー")):
            hid = "cupboard"
        elif "PS" in rn or "パイプ" in r1.name:
            hid = "ps"
        elif any(k in rn for k in ("CL", "WIC", "SCL", "SIC")) or any(k in r1.name for k in ("収納", "押入", "物入", "納戸", "クローゼット")):
            hid = "closet"
        else:
            hid = "exposed"

        straight = ov >= 0.45
        loss_f = 0.7 if straight else 0.5
        ext = bool(r1.has_exterior and r2.has_exterior and not straight)
        score = HIDDEN_PRIORITY[hid] * 12 + (0 if straight else 9) + (4 if ext else 0) + d / 1500.0
        dim_spec = _build_fukashi_specs(910.0, 105.0, kind="fukashi")
        cands.append((
            score,
            {
                "source": "auto_recommended",
                "ref": None,
                **dim_spec,
                "hidden_zone": hid,
                "straight_vertical": straight,
                "loss_factor": loss_f,
                "touches_exterior": ext,
                "at": [
                    round((r1.centroid_mm[0] + r2.centroid_mm[0]) * 0.5, 1),
                    round((r1.centroid_mm[1] + r2.centroid_mm[1]) * 0.5, 1),
                ],
                "r1_room_ref": r1.ref,
            },
        ))

    if cands:
        cands.sort(key=lambda x: x[0])
        return cands[0][1]

    dim_spec = _build_fukashi_specs(910.0, 105.0, kind="fukashi")
    return {
        "source": "auto_recommended",
        "ref": None,
        **dim_spec,
        "hidden_zone": "exposed",
        "straight_vertical": False,
        "loss_factor": 0.5,
        "touches_exterior": r2.has_exterior,
        "at": list(r2.centroid_mm),
        "r1_room_ref": None,
    }


def scan_existing_baqool_annotations(
    building_ir: dict[str, Any],
    story_1f: dict[str, Any] | None = None,
    story_2f: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Scan in-envelope CAD texts for architect/BAQOOL equipment hints (excludes legends & off-building notes)."""
    out: dict[str, Any] = {
        "underfloorAcPts": [],
        "radiatorPts": [],
        "returnPts": [],
        "upPts": [],
        "fukashiPts": [],
        "grillePts": [],
    }
    raw_texts = list(building_ir.get("texts") or [])
    s1_src = os.path.basename(str((story_1f or {}).get("sourceFile") or "")) if story_1f else ""
    s2_src = os.path.basename(str((story_2f or {}).get("sourceFile") or "")) if story_2f else ""
    s1_off = ((story_1f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
    s2_off = ((story_2f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]

    def _story_inner_bb(st_meta: dict[str, Any] | None) -> list[float] | None:
        if not st_meta:
            return None
        bbs: list[list[float]] = []
        for rm in (st_meta.get("rooms") or []):
            if str(rm.get("zoneKind") or "") == "exterior":
                continue
            nms = "".join(str(x) for x in (rm.get("names") or []))
            if any(k in nms for k in ("ポーチ", "バルコニー", "ベランダ", "テラス")) and not any(k in nms for k in ("玄関", "LDK", "L・D・K", "洋室", "和室")):
                continue
            bb = rm.get("bbox")
            if bb and len(bb) == 4:
                bbs.append([float(v) for v in bb])
        if not bbs:
            return None
        return [
            min(b[0] for b in bbs) - 250.0,
            min(b[1] for b in bbs) - 250.0,
            max(b[2] for b in bbs) + 250.0,
            max(b[3] for b in bbs) + 250.0,
        ]

    f1_inner_bb = story_inner_bbox(story_1f)
    f2_inner_bb = story_inner_bbox(story_2f)
    if f1_inner_bb:
        f1_inner_bb = [f1_inner_bb[0] - 350.0, f1_inner_bb[1] - 350.0, f1_inner_bb[2] + 350.0, f1_inner_bb[3] + 350.0]
    if f2_inner_bb:
        f2_inner_bb = [f2_inner_bb[0] - 350.0, f2_inner_bb[1] - 350.0, f2_inner_bb[2] + 350.0, f2_inner_bb[3] + 350.0]
    skip_tokens = (
        ":", "：", "室外機", "リモコン", "サーモ", "設置しない",
        "城東テクノ", "1箇所", "木製", "FRP", "FRR", "施工例", "余長", "ダクト経路",
    )

    for tv in raw_texts:
        txt = unicodedata.normalize("NFKC", str(tv.get("text") or "")).strip()
        if not txt or len(txt) > 58:
            continue
        if any(bad in txt for bad in skip_tokens):
            continue
        up = txt.upper()
        is_uf_ac_txt = ("床下エアコン" in txt or "床下AC" in up or "床下暖房用AC" in up)
        pad_allow = 2600.0 if is_uf_ac_txt else 1600.0
        mapped = map_text_to_story(tv, story_1f, story_2f, f1_inner_bb, f2_inner_bb, max_pad_mm=pad_allow)
        if not mapped:
            continue
        st_id, pt_t, _ = mapped
        pt = [round(pt_t[0], 1), round(pt_t[1], 1)]
        inner_bb = f2_inner_bb if st_id == "2F" else f1_inner_bb
        box_pad = 2500.0 if is_uf_ac_txt else 900.0
        if inner_bb is not None:
            if not (inner_bb[0] - box_pad <= pt[0] <= inner_bb[2] + box_pad and inner_bb[1] - box_pad <= pt[1] <= inner_bb[3] + box_pad):
                continue

        if up == "UP":
            out["upPts"].append({"text": txt, "xy": pt, "story": st_id})
        elif (
            "床下エアコン" in txt
            or "床下AC" in up
            or "床下暖房用AC" in up
            or ("エアコン取付位置" in txt and st_id == "1F")
        ):
            out["underfloorAcPts"].append({"text": txt, "xy": pt, "story": st_id})
        elif any(k in txt for k in ("床下放熱器", "UFN-", "ファンコンベクター", "ファンコン", "FR-5501", "FR-3601")):
            out["radiatorPts"].append({"text": txt, "xy": pt, "story": st_id})
        elif any(k in txt for k in ("スリット蹴込", "スリッド蹴込", "オープン蹴込", "リタンガラリ", "リターンガラリ", "リターン開口")):
            out["returnPts"].append({"text": txt, "xy": pt, "story": st_id})
        elif any(k in txt for k in ("通気用壁フカシ", "ふかし壁", "フカシ壁", "内法有効面積0.08", "0.08m2確保")):
            out["fukashiPts"].append({"text": txt, "xy": pt, "story": st_id})
        elif any(k in txt for k in ("床ガラリ", "15079", "7560")):
            out["grillePts"].append({"text": txt, "xy": pt, "story": st_id})
    return out


def _build_baqool_crawlspace_blocks(
    fnd_src: dict[str, Any] | None,
    r1_rooms: list[RoomZone],
    ldk_room: RoomZone,
    stair_or_hall_1f: RoomZone,
    total_fnd_perim: float,
    cad_hints: dict[str, Any],
    *,
    has_2f: bool,
    story_1f: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Build true BAQOOL crawlspace blocks: ① 給気室 (910×910 FP板), ② 熱源室 (localized 4.8~8.5m²), ③..k 床下 bays."""
    def _is_excl_1f(rz: RoomZone) -> bool:
        return (
            rz.zone_kind in ("bath", "exterior")
            or rz.name in ("玄関", "浴室", "UB")
            or any(k in rz.name for k in ("ポーチ", "土間"))
        )

    excl_1f_bbs = [list(r.bbox_mm) for r in r1_rooms if _is_excl_1f(r)]
    # Also exclude pure 玄関 raw sub-polygons even when merged into `玄関・ホール`
    for rm in ((story_1f or {}).get("rooms") or []):
        nms = [str(x) for x in (rm.get("names") or [])]
        has_gk = any("玄関" in x and "玄関収納" not in x for x in nms)
        has_hl = any("ホール" in x for x in nms)
        if has_gk and not has_hl and rm.get("bbox"):
            excl_1f_bbs.append([float(v) for v in rm["bbox"]])

    non_excl_1f = [r for r in r1_rooms if not _is_excl_1f(r)] or r1_rooms
    if non_excl_1f:
        heated_1f_bb = [
            min(r.bbox_mm[0] for r in non_excl_1f) + 100.0,
            min(r.bbox_mm[1] for r in non_excl_1f) + 100.0,
            max(r.bbox_mm[2] for r in non_excl_1f) - 100.0,
            max(r.bbox_mm[3] for r in non_excl_1f) - 100.0,
        ]
    else:
        heated_1f_bb = list(ldk_room.bbox_mm)

    def _bb_ov_m2(b1: list[float], b2: list[float]) -> float:
        return _bbox_overlap_m2(b1, b2)

    def _bb_edge_len(b1: list[float], b2: list[float], tol: float = 450.0) -> float:
        x_ov = min(b1[2], b2[2]) - max(b1[0], b2[0])
        y_ov = min(b1[3], b2[3]) - max(b1[1], b2[1])
        best = 0.0
        if x_ov >= 250.0:
            for ya in (b1[1], b1[3]):
                for yb in (b2[1], b2[3]):
                    if abs(ya - yb) <= tol:
                        best = max(best, x_ov)
        if y_ov >= 250.0:
            for xa in (b1[0], b1[2]):
                for xb in (b2[0], b2[2]):
                    if abs(xa - xb) <= tol:
                        best = max(best, y_ov)
        return best

    def _bb_cen(bb: list[float]) -> tuple[float, float]:
        return ((bb[0] + bb[2]) * 0.5, (bb[1] + bb[3]) * 0.5)

    def _pt_in_bb(pt: tuple[float, float], bb: list[float], pad: float = 0.0) -> bool:
        return (bb[0] - pad <= pt[0] <= bb[2] + pad) and (bb[1] - pad <= pt[1] <= bb[3] + pad)

    # Anchor ② 熱源室 at explicit CAD `床下AC` hint (inside LDK) or LDK exterior edge farthest from 玄関
    lbb = ldk_room.bbox_mm
    ent_pts = [_bb_cen(eb) for eb in excl_1f_bbs]
    hs_anchor = (
        max(
            (
                (lbb[0] + 910.0, lbb[1] + 910.0),
                (lbb[2] - 910.0, lbb[1] + 910.0),
                (lbb[0] + 910.0, lbb[3] - 910.0),
                (lbb[2] - 910.0, lbb[3] - 910.0),
            ),
            key=lambda p: min((_dist(p, ep) for ep in ent_pts), default=0.0),
        )
        if (lbb[2] - lbb[0] >= 1820.0 and lbb[3] - lbb[1] >= 1820.0)
        else ldk_room.centroid_mm
    )
    for ap_item in (cad_hints.get("underfloorAcPts") or []):
        if ap_item.get("story") != "1F":
            continue
        ap = (float(ap_item["xy"][0]), float(ap_item["xy"][1]))
        if _pt_in_bb(ap, lbb, pad=1200.0):
            hs_anchor = ap
            break

    # Anchor ① 給気室 (exact 910×910mm = 0.83 m² FP板 chamber)
    sup_half = 455.0
    sup_area_std = 0.83
    sup_anchor: tuple[float, float] | None = None
    ret_1f = [it for it in (cad_hints.get("returnPts") or []) if it.get("story") == "1F"]
    up_1f = [it for it in (cad_hints.get("upPts") or []) if it.get("story") == "1F"]
    stairs_1f = list((story_1f or {}).get("stairs") or [])

    if has_2f:
        if ret_1f:
            sup_anchor = (float(ret_1f[0]["xy"][0]), float(ret_1f[0]["xy"][1]))
        elif up_1f:
            sup_anchor = (float(up_1f[0]["xy"][0]), float(up_1f[0]["xy"][1]))
        elif stairs_1f and stairs_1f[0].get("bbox"):
            sbb = [float(v) for v in stairs_1f[0]["bbox"]]
            scx, scy = _bb_cen(sbb)
            if (sbb[2] - sbb[0]) >= (sbb[3] - sbb[1]):
                cands_s = [(sbb[0] + 455.0, scy), (sbb[2] - 455.0, scy)]
            else:
                cands_s = [(scx, sbb[1] + 455.0), (scx, sbb[3] - 455.0)]
            ent_c = _bb_cen(excl_1f_bbs[0]) if excl_1f_bbs else ldk_room.centroid_mm
            sup_anchor = min(cands_s, key=lambda p: _dist(p, ent_c))
        else:
            st_room = next((r for r in r1_rooms if r.zone_kind == "stair" or "階段" in r.name), None)
            if st_room is not None:
                sup_anchor = st_room.centroid_mm
            else:
                # Shared boundary between hall and LDK, nudged 455mm into LDK/hall interior
                hbb = stair_or_hall_1f.bbox_mm
                hcx, hcy = _bb_cen(hbb)
                lcx, lcy = ldk_room.centroid_mm
                sup_anchor = (
                    max(lbb[0] + sup_half, min(lbb[2] - sup_half, (hcx + lcx) * 0.5)),
                    max(lbb[1] + sup_half, min(lbb[3] - sup_half, (hcy + lcy) * 0.5)),
                )
    else:
        # 平屋: anchor ① 給気室 flush to LDK interior wall facing hall / house center (>= 1365mm from AC)
        if ret_1f:
            sup_anchor = (float(ret_1f[0]["xy"][0]), float(ret_1f[0]["xy"][1]))
        else:
            house_cx = (heated_1f_bb[0] + heated_1f_bb[2]) * 0.5
            house_cy = (heated_1f_bb[1] + heated_1f_bb[3]) * 0.5
            lcx, lcy = ldk_room.centroid_mm
            edge_cands = [
                (lbb[0] + sup_half, lcy),
                (lbb[2] - sup_half, lcy),
                (lcx, lbb[1] + sup_half),
                (lcx, lbb[3] - sup_half),
                (lbb[0] + sup_half, lbb[3] - sup_half),
                (lbb[0] + sup_half, lbb[1] + sup_half),
                (lbb[2] - sup_half, lbb[3] - sup_half),
                (lbb[2] - sup_half, lbb[1] + sup_half),
            ]
            far_cands = [p for p in edge_cands if _dist(p, hs_anchor) >= 1365.0] or edge_cands
            sup_anchor = min(far_cands, key=lambda p: _dist(p, (house_cx, house_cy)))

    # Clamp ① 給気室 inside heated_1f_bb and nudge outside any excluded 玄関/浴室 bbox
    sx = max(heated_1f_bb[0] + sup_half, min(heated_1f_bb[2] - sup_half, sup_anchor[0]))
    sy = max(heated_1f_bb[1] + sup_half, min(heated_1f_bb[3] - sup_half, sup_anchor[1]))
    for eb in excl_1f_bbs:
        if (eb[0] - 50.0 <= sx <= eb[2] + 50.0) and (eb[1] - 50.0 <= sy <= eb[3] + 50.0):
            # Push toward nearest side outside eb in the direction of ldk centroid
            lcx, lcy = ldk_room.centroid_mm
            push_cands = [
                (eb[0] - sup_half - 50.0, sy),
                (eb[2] + sup_half + 50.0, sy),
                (sx, eb[1] - sup_half - 50.0),
                (sx, eb[3] + sup_half + 50.0),
            ]
            in_h = [
                p for p in push_cands
                if heated_1f_bb[0] + sup_half <= p[0] <= heated_1f_bb[2] - sup_half
                and heated_1f_bb[1] + sup_half <= p[1] <= heated_1f_bb[3] - sup_half
            ] or push_cands
            sx, sy = min(in_h, key=lambda p: _dist(p, (lcx, lcy)))
    bb_sup_raw = [round(sx - sup_half, 1), round(sy - sup_half, 1), round(sx + sup_half, 1), round(sy + sup_half, 1)]

    def _subdivide_heat_source(z_hs: dict[str, Any], anchor: tuple[float, float], next_orig_no: int) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[int, int, float]]]:
        """Subdivide oversized ② 熱源室 (> 14.0 m² or > 4.0 m span) on 910mm/455mm module grid around `anchor`."""
        cur = dict(z_hs)
        cur["bbox"] = list(z_hs["bbox"])
        cur["orig_nos"] = list(z_hs["orig_nos"])
        cur["overlap_1f"] = list(z_hs.get("overlap_1f") or [])
        extras: list[dict[str, Any]] = []
        cuts: list[tuple[int, int, float]] = []
        for _ in range(2):
            zb = cur["bbox"]
            dx, dy = zb[2] - zb[0], zb[3] - zb[1]
            if dx <= 4000.0 and dy <= 4000.0 and cur["area_m2"] <= 14.0:
                break
            axis = 0 if dx >= dy else 1
            span = zb[2 + axis] - zb[axis]
            if span <= 4000.0:
                axis = 1 - axis
                span = zb[2 + axis] - zb[axis]
                if span <= 4000.0:
                    break
            # Target 3.0~3.5 modules (2730 ~ 3185 mm) centered near `anchor`, keeping remainder >= 1365 mm
            target_len = 2730.0 if span <= 5000.0 else 3185.0
            a_coord = anchor[axis]
            if a_coord <= (zb[axis] + zb[2 + axis]) * 0.5:
                # Keep lower side as ② 熱源室
                raw_cut = zb[axis] + target_len
                cut = zb[axis] + round((raw_cut - zb[axis]) / 455.0) * 455.0
                cut = max(zb[axis] + 1820.0, min(zb[2 + axis] - 1365.0, cut))
                frac = (cut - zb[axis]) / max(span, 1.0)
                rem_bb = list(zb)
                if axis == 0:
                    cur["bbox"] = [zb[0], zb[1], cut, zb[3]]
                    rem_bb = [cut, zb[1], zb[2], zb[3]]
                    cut_len_m = (zb[3] - zb[1]) / 1000.0
                else:
                    cur["bbox"] = [zb[0], zb[1], zb[2], cut]
                    rem_bb = [zb[0], cut, zb[2], zb[3]]
                    cut_len_m = (zb[2] - zb[0]) / 1000.0
            else:
                # Keep upper side as ② 熱源室
                raw_cut = zb[2 + axis] - target_len
                cut = zb[axis] + round((raw_cut - zb[axis]) / 455.0) * 455.0
                cut = max(zb[axis] + 1365.0, min(zb[2 + axis] - 1820.0, cut))
                frac = (zb[2 + axis] - cut) / max(span, 1.0)
                rem_bb = list(zb)
                if axis == 0:
                    cur["bbox"] = [cut, zb[1], zb[2], zb[3]]
                    rem_bb = [zb[0], zb[1], cut, zb[3]]
                    cut_len_m = (zb[3] - zb[1]) / 1000.0
                else:
                    cur["bbox"] = [zb[0], cut, zb[2], zb[3]]
                    rem_bb = [zb[0], zb[0 + 1], zb[2], cut]
                    cut_len_m = (zb[2] - zb[0]) / 1000.0
            if not (0.20 <= frac <= 0.80):
                break
            tot_a = cur["area_m2"]
            tot_p = cur["perim_m"]
            cur["area_m2"] = round(tot_a * frac, 2)
            cur["perim_m"] = round(tot_p * frac, 3)
            rem_orig = next_orig_no + len(extras)
            extras.append({
                "orig_no": rem_orig,
                "orig_nos": [rem_orig],
                "role": "crawlspace",
                "name": f"床下sub{rem_orig}",
                "bbox": rem_bb,
                "area_m2": round(max(1.5, tot_a * (1.0 - frac)), 2),
                "perim_m": round(tot_p * (1.0 - frac), 3),
                "overlap_1f": [],
            })
            cuts.append((cur["orig_no"], rem_orig, round(max(0.91, min(3.2, cut_len_m * 0.75)), 2)))
        return cur, extras, cuts

    def _crop_enclosing_bboxes(zones: list[dict[str, Any]]) -> None:
        """Trim large C-shaped enclosing foundation bboxes away from smaller inner bays."""
        for zi, z in enumerate(zones):
            if z["area_m2"] < 8.0:
                continue
            zb = z["bbox"]
            zw, zh = zb[2] - zb[0], zb[3] - zb[1]
            if zw < 2000.0 or zh < 2000.0:
                continue
            for sj, s in enumerate(zones):
                if zi == sj or s["area_m2"] >= z["area_m2"] * 0.65:
                    continue
                sb = s["bbox"]
                s_area = max(0.05, (sb[2] - sb[0]) * (sb[3] - sb[1]) / 1e6)
                if _bb_ov_m2(zb, sb) / s_area < 0.70:
                    continue
                # Pick largest non-overlapping crop rectangle from left / right / bottom / top of sb
                cand_crops = [
                    [zb[0], zb[1], sb[0], zb[3]],
                    [sb[2], zb[1], zb[2], zb[3]],
                    [zb[0], zb[1], zb[2], sb[1]],
                    [zb[0], sb[3], zb[2], zb[3]],
                ]
                valid = [
                    c for c in cand_crops
                    if (c[2] - c[0]) >= 1200.0 and (c[3] - c[1]) >= 1200.0
                    and ((c[2] - c[0]) * (c[3] - c[1]) / 1e6) >= 5.0
                ]
                if valid:
                    z["bbox"] = max(valid, key=lambda c: (c[2] - c[0]) * (c[3] - c[1]))
                    zb = z["bbox"]

    # Collect non-excluded CAD foundation zones inside 1F envelope
    if fnd_src and (fnd_src.get("zones") or []):
        f1_env_bb = [
            min(r.bbox_mm[0] for r in r1_rooms) - 350.0,
            min(r.bbox_mm[1] for r in r1_rooms) - 350.0,
            max(r.bbox_mm[2] for r in r1_rooms) + 350.0,
            max(r.bbox_mm[3] for r in r1_rooms) + 350.0,
        ] if r1_rooms else None

        work_zones: list[dict[str, Any]] = []
        for z in fnd_src["zones"]:
            if z.get("role") == "entrance_excluded":
                continue
            zb = [float(v) for v in z["bbox"]]
            zc = _bb_cen(zb)
            if f1_env_bb and not (f1_env_bb[0] <= zc[0] <= f1_env_bb[2] and f1_env_bb[1] <= zc[1] <= f1_env_bb[3]):
                continue
            za = max(0.3, float(z.get("areaM2", 4.0)))
            z_box_a = max(0.1, (zb[2] - zb[0]) * (zb[3] - zb[1]) / 1e6)
            if any(_bb_ov_m2(zb, eb) / z_box_a >= 0.45 for eb in excl_1f_bbs):
                continue
            work_zones.append({
                "orig_no": int(z["no"]),
                "orig_nos": [int(z["no"])],
                "role": z.get("role", "crawlspace"),
                "name": str(z.get("name") or f"床下{z['no']}"),
                "bbox": zb,
                "area_m2": za,
                "perim_m": float(z.get("outerPerimeterM", 0.0)),
                "overlap_1f": list(z.get("overlap1FRooms") or []),
            })

        # Consolidate tiny slivers (< 3.5 m²) and over-fragmented crawlspace bays into BAQOOL 4~6 bay standard
        f1_footprint_m2 = sum(r.area_m2 for r in r1_rooms) if r1_rooms else 65.0
        target_max_work = 4 if f1_footprint_m2 <= 65.0 else (5 if f1_footprint_m2 <= 105.0 else 6)
        while len(work_zones) > 2:
            small_cands = [
                i for i, wz in enumerate(work_zones)
                if wz["role"] not in ("supply", "heat_source") and wz["area_m2"] < 3.5
            ]
            if small_cands:
                sliver_i = min(small_cands, key=lambda i: work_zones[i]["area_m2"])
            elif len(work_zones) > target_max_work:
                non_core = [i for i, wz in enumerate(work_zones) if wz["role"] not in ("supply", "heat_source")]
                sliver_i = min(non_core, key=lambda i: work_zones[i]["area_m2"]) if non_core else None
            else:
                sliver_i = None
            if sliver_i is None:
                break
            sl = work_zones[sliver_i]
            best_j = max(
                (j for j in range(len(work_zones)) if j != sliver_i and work_zones[j]["role"] != "supply"),
                key=lambda j: (_bb_edge_len(sl["bbox"], work_zones[j]["bbox"]), -_dist(_bb_cen(sl["bbox"]), _bb_cen(work_zones[j]["bbox"]))),
                default=None,
            )
            if best_j is None:
                break
            tgt = work_zones[best_j]
            tb, sb = tgt["bbox"], sl["bbox"]
            tgt["bbox"] = [min(tb[0], sb[0]), min(tb[1], sb[1]), max(tb[2], sb[2]), max(tb[3], sb[3])]
            tgt["area_m2"] = round(tgt["area_m2"] + sl["area_m2"], 2)
            tgt["perim_m"] = round(tgt["perim_m"] + sl["perim_m"], 3)
            tgt["orig_nos"].extend(sl["orig_nos"])
            tgt["overlap_1f"].extend(sl["overlap_1f"])
            work_zones.pop(sliver_i)

        if work_zones:
            _crop_enclosing_bboxes(work_zones)
            explicit_sup = next((z for z in work_zones if z["role"] == "supply"), None)
            hs_pool = [z for z in work_zones if z is not explicit_sup] or work_zones
            hs_src = next(
                (z for z in work_zones if z["role"] == "heat_source"),
                min(
                    hs_pool,
                    key=lambda z: (
                        0 if _pt_in_bb(hs_anchor, z["bbox"], pad=100.0) else 1,
                        _dist(_bb_cen(z["bbox"]), hs_anchor) - _bb_ov_m2(z["bbox"], ldk_room.bbox_mm) * 80.0,
                    ),
                ),
            )
            next_ono = max(max(z["orig_nos"]) for z in work_zones) + 100
            hs_sub, hs_extras, hs_cuts = _subdivide_heat_source(hs_src, hs_anchor, next_ono)
            work_zones = [(hs_sub if z is hs_src else z) for z in work_zones] + hs_extras
            hs_src = hs_sub

            crawl_blocks: list[dict[str, Any]] = []
            orig_to_new: dict[int, int] = {}
            if explicit_sup is not None and explicit_sup is not hs_src:
                ordered = [explicit_sup, hs_src] + [z for z in work_zones if z is not explicit_sup and z is not hs_src]
                for new_no, z in enumerate(ordered[:8], start=1):
                    for ono in z["orig_nos"]:
                        orig_to_new[ono] = new_no
                    nm = "給気室" if new_no == 1 else ("熱源室" if new_no == 2 else f"床下{new_no}")
                    crawl_blocks.append({
                        "no": new_no,
                        "name": nm,
                        "floor": "B",
                        "zone_kind": "supply" if new_no == 1 else ("heat_source" if new_no == 2 else "crawlspace"),
                        "bbox": z["bbox"],
                        "area_m2": round(z["area_m2"], 2),
                        "perim_m": 0.0 if new_no == 1 else z["perim_m"],
                        "overlap_1f": z["overlap_1f"],
                    })
                for z in ordered[8:]:
                    for ono in z["orig_nos"]:
                        orig_to_new[ono] = len(crawl_blocks)
            else:
                # Carve exact 910×910 mm (`0.83 m²`) ① 給気室 at stair return / FP板 location
                crawl_blocks.append({
                    "no": 1,
                    "name": "給気室",
                    "floor": "B",
                    "zone_kind": "supply",
                    "bbox": bb_sup_raw,
                    "area_m2": sup_area_std,
                    "perim_m": 0.0,
                    "overlap_1f": [],
                })
                ordered_rest = [hs_src] + [z for z in work_zones if z is not hs_src]
                for new_no, z in enumerate(ordered_rest[:7], start=2):
                    for ono in z["orig_nos"]:
                        orig_to_new[ono] = new_no
                    a_adj = max(1.5, z["area_m2"] - (_bb_ov_m2(z["bbox"], bb_sup_raw) if _bb_ov_m2(z["bbox"], bb_sup_raw) >= 0.2 else 0.0))
                    nm = "熱源室" if new_no == 2 else f"床下{new_no}"
                    crawl_blocks.append({
                        "no": new_no,
                        "name": nm,
                        "floor": "B",
                        "zone_kind": "heat_source" if new_no == 2 else "crawlspace",
                        "bbox": z["bbox"],
                        "area_m2": round(a_adj, 2),
                        "perim_m": z["perim_m"],
                        "overlap_1f": z["overlap_1f"],
                    })
                for z in ordered_rest[7:]:
                    for ono in z["orig_nos"]:
                        orig_to_new[ono] = len(crawl_blocks)

            raw_perim_sum = sum(b["perim_m"] for b in crawl_blocks if int(b["no"]) >= 2)
            if raw_perim_sum > 0.5:
                p_fac = total_fnd_perim / raw_perim_sum
                for b in crawl_blocks:
                    b["perim_m"] = 0.0 if int(b["no"]) == 1 else round(b["perim_m"] * p_fac, 3)
            else:
                tot_w = sum(max(1.0, math.sqrt(b["area_m2"])) for b in crawl_blocks if int(b["no"]) >= 2)
                for b in crawl_blocks:
                    b["perim_m"] = 0.0 if int(b["no"]) == 1 else round(total_fnd_perim * (max(1.0, math.sqrt(b["area_m2"])) / max(tot_w, 1e-6)), 3)

            # ① 給気室 connects ONLY to ② 熱源室 so outdoor+return air is conditioned before distribution!
            sup_room_op = {"from": 1, "to": 2, "width": 0.65, "height": 0.2, "ratio": 0.7}
            fnd_openings_spec: list[dict[str, Any]] = []
            seen_fp: set[tuple[int, int]] = set()
            for u_ono, v_ono, w_cut in hs_cuts:
                ua = orig_to_new.get(u_ono)
                va = orig_to_new.get(v_ono)
                if ua and va and ua != va and 1 not in (ua, va):
                    key_c = (min(ua, va), max(ua, va))
                    if key_c not in seen_fp:
                        seen_fp.add(key_c)
                        wc_m, jb_c = nuno_jintsuko_for_span_m(w_cut)
                        fnd_openings_spec.append({"from": ua, "to": va, "width": wc_m, "height": 0.2, "ratio": 0.7, "jintsukoBoxesMm": jb_c, "thicknessMm": 150})
            b_by_no = {int(b["no"]): b for b in crawl_blocks if int(b["no"]) >= 2}
            for fo in fnd_src.get("openings") or []:
                fa_no = orig_to_new.get(int(fo["fromZone"]))
                tb_no = orig_to_new.get(int(fo["toZone"]))
                if fa_no is None or tb_no is None or fa_no == tb_no:
                    continue
                if 1 in (fa_no, tb_no):
                    continue
                key = (min(fa_no, tb_no), max(fa_no, tb_no))
                if key in seen_fp:
                    continue
                seen_fp.add(key)
                raw_w_m = float(fo.get("netWidthMm", 910.0)) / 1000.0
                shared_mm = (
                    _bb_edge_len(b_by_no[fa_no]["bbox"], b_by_no[tb_no]["bbox"], tol=650.0)
                    if (fa_no in b_by_no and tb_no in b_by_no)
                    else 0.0
                )
                span_ref_m = (shared_mm / 1000.0) if shared_mm >= 650.0 else max(0.91, raw_w_m)
                eff_w_m, jb_fo = nuno_jintsuko_for_span_m(span_ref_m)
                fnd_openings_spec.append({
                    "from": fa_no,
                    "to": tb_no,
                    "width": eff_w_m,
                    "height": 0.2,
                    "ratio": 0.7,
                    "jintsukoBoxesMm": jb_fo,
                    "thicknessMm": 150,
                })

            bay_nos = sorted(b_by_no.keys())
            for ii in range(len(bay_nos)):
                for jj in range(ii + 1, len(bay_nos)):
                    u_no, v_no = bay_nos[ii], bay_nos[jj]
                    key_uv = (min(u_no, v_no), max(u_no, v_no))
                    if key_uv in seen_fp:
                        continue
                    shared_mm = _bb_edge_len(b_by_no[u_no]["bbox"], b_by_no[v_no]["bbox"], tol=650.0)
                    if shared_mm >= 650.0:
                        seen_fp.add(key_uv)
                        ew_m, jb_uv = nuno_jintsuko_for_span_m(shared_mm / 1000.0)
                        fnd_openings_spec.append({
                            "from": u_no,
                            "to": v_no,
                            "width": ew_m,
                            "height": 0.2,
                            "ratio": 0.7,
                            "jintsukoBoxesMm": jb_uv,
                            "thicknessMm": 150,
                        })

            # Ensure all crawlspace bays ③..k connect transitively to ② 熱源室 via BFS (never bypassing through ①!)
            adj_fnd: dict[int, set[int]] = {int(b["no"]): set() for b in crawl_blocks if int(b["no"]) >= 2}
            for ed in fnd_openings_spec:
                u, v = int(ed["from"]), int(ed["to"])
                if u in adj_fnd and v in adj_fnd and u != v:
                    adj_fnd[u].add(v)
                    adj_fnd[v].add(u)
            visited: set[int] = {2}
            queue = [2]
            while queue:
                cur = queue.pop(0)
                for nb in adj_fnd.get(cur, ()):
                    if nb not in visited:
                        visited.add(nb)
                        queue.append(nb)
            auto_bridged_cnt = 0
            while len(visited) < len(b_by_no):
                unvis = [no for no in b_by_no if no not in visited]
                _, u_conn, v_iso = min(
                    ((_dist(_bb_cen(b_by_no[u]["bbox"]), _bb_cen(b_by_no[v]["bbox"])), u, v) for u in visited for v in unvis),
                    key=lambda x: x[0],
                )
                fnd_openings_spec.append({"from": u_conn, "to": v_iso, "width": 0.91, "height": 0.2, "ratio": 0.7, "jintsukoBoxesMm": [910], "thicknessMm": 150, "autoBridged": True})
                seen_fp.add((min(u_conn, v_iso), max(u_conn, v_iso)))
                adj_fnd[u_conn].add(v_iso)
                adj_fnd[v_iso].add(u_conn)
                visited.add(v_iso)
                q2 = [v_iso]
                while q2:
                    cur = q2.pop(0)
                    for nb in adj_fnd.get(cur, ()):
                        if nb not in visited:
                            visited.add(nb)
                            q2.append(nb)
                auto_bridged_cnt += 1

            # Ring-mesh guard: if any peripheral bay has only degree 1 (dead-end thermal pocket), link to 2nd closest bay
            if len(b_by_no) >= 4:
                for b_leaf in sorted(b_by_no.keys()):
                    if b_leaf == 2 or len(adj_fnd.get(b_leaf, ())) >= 2:
                        continue
                    cands_ring = [
                        other for other in b_by_no
                        if other != b_leaf and (min(b_leaf, other), max(b_leaf, other)) not in seen_fp
                    ]
                    if cands_ring:
                        peer_r = min(
                            cands_ring,
                            key=lambda o: _dist(_bb_cen(b_by_no[b_leaf]["bbox"]), _bb_cen(b_by_no[o]["bbox"])),
                        )
                        key_r = (min(b_leaf, peer_r), max(b_leaf, peer_r))
                        seen_fp.add(key_r)
                        fnd_openings_spec.append({"from": b_leaf, "to": peer_r, "width": 0.91, "height": 0.2, "ratio": 0.7, "jintsukoBoxesMm": [910], "thicknessMm": 150, "autoBridged": True})
                        adj_fnd[b_leaf].add(peer_r)
                        adj_fnd[peer_r].add(b_leaf)
                        auto_bridged_cnt += 1

            # BFS Hop-Depth Guard: prevent 3+ hop serial thermal starvation chains away from ② 熱源室
            def _bfs_hops_from_2() -> dict[int, int]:
                hops_m = {2: 0}
                q_h = [2]
                while q_h:
                    c_no = q_h.pop(0)
                    for nb_no in adj_fnd.get(c_no, ()):
                        if nb_no not in hops_m:
                            hops_m[nb_no] = hops_m[c_no] + 1
                            q_h.append(nb_no)
                return hops_m

            init_hops = _bfs_hops_from_2()
            far_bays = sorted(
                [no for no, h_val in init_hops.items() if no != 2 and h_val >= 3],
                key=lambda no: -init_hops[no],
            )
            for far_no in far_bays:
                key_2f = (2, far_no)
                if key_2f not in seen_fp:
                    fnd_openings_spec.append({"from": 2, "to": far_no, "width": 0.91, "height": 0.2, "ratio": 0.7, "jintsukoBoxesMm": [910], "thicknessMm": 150, "autoBridged": True})
                    seen_fp.add(key_2f)
                    adj_fnd[2].add(far_no)
                    adj_fnd[far_no].add(2)
                    auto_bridged_cnt += 1

            foundation_audit = {
                "source": "cad_foundation",
                "method": fnd_src.get("method", "nuno"),
                "acPlacement": fnd_src.get("acPlacement"),
                "connectivity": fnd_src.get("connectivity") or {"allConnected": True},
                "zoneCount": len(crawl_blocks),
                "openingCount": len(fnd_openings_spec) + 1,
                "autoBridgedOpenings": auto_bridged_cnt,
            }
            return crawl_blocks, fnd_openings_spec, sup_room_op, foundation_audit

    # Synthesized fallback when no CAD foundation zones exist: ① 910×910 給気室, ② localized ~6.8m² 熱源室, ③..⑤ 床下
    hs_x0 = max(lbb[0], min(lbb[2] - 2730.0, hs_anchor[0] - 1365.0)) if (lbb[2] - lbb[0] > 2730.0) else lbb[0]
    hs_y0 = max(lbb[1], min(lbb[3] - 2500.0, hs_anchor[1] - 1250.0)) if (lbb[3] - lbb[1] > 2500.0) else lbb[1]
    bb_hs = [round(hs_x0, 1), round(hs_y0, 1), round(min(lbb[2], hs_x0 + 2730.0), 1), round(min(lbb[3], hs_y0 + 2500.0), 1)]
    hs_area = round(max(4.5, min(7.8, (bb_hs[2] - bb_hs[0]) * (bb_hs[3] - bb_hs[1]) / 1e6)), 2)
    other_1f = [r for r in r1_rooms if r is not ldk_room and not _is_excl_1f(r)]
    crawl_blocks = [
        {"no": 1, "name": "給気室", "floor": "B", "zone_kind": "supply", "bbox": bb_sup_raw, "area_m2": sup_area_std, "perim_m": 0.0, "overlap_1f": []},
        {"no": 2, "name": "熱源室", "floor": "B", "zone_kind": "heat_source", "bbox": bb_hs, "area_m2": hs_area, "perim_m": 0.0, "overlap_1f": []},
    ]
    fnd_openings_spec = []
    if ldk_room.area_m2 > hs_area + 2.5:
        crawl_blocks.append({
            "no": 3,
            "name": "床下3",
            "floor": "B",
            "zone_kind": "crawlspace",
            "bbox": list(lbb),
            "area_m2": round(ldk_room.area_m2 - hs_area, 2),
            "perim_m": 0.0,
            "overlap_1f": [ldk_room.ref],
        })
        sp3_m = max((bb_hs[2] - bb_hs[0]) / 1000.0, (bb_hs[3] - bb_hs[1]) / 1000.0)
        w3_m, jb3 = nuno_jintsuko_for_span_m(sp3_m)
        fnd_openings_spec.append({"from": 2, "to": 3, "width": w3_m, "height": 0.2, "ratio": 0.7, "jintsukoBoxesMm": jb3, "thicknessMm": 150})
    if other_1f:
        start_no = len(crawl_blocks) + 1
        cx_mid = sum(r.centroid_mm[0] for r in other_1f) / len(other_1f)
        cy_mid = sum(r.centroid_mm[1] for r in other_1f) / len(other_1f)
        buckets: dict[int, list[RoomZone]] = {}
        for r in other_1f:
            q = (0 if r.centroid_mm[0] <= cx_mid else 1) + (0 if r.centroid_mm[1] <= cy_mid else 2)
            buckets.setdefault(q, []).append(r)
        for b_idx, (_, grp) in enumerate(sorted(buckets.items())[:2], start=start_no):
            g_bb = [min(r.bbox_mm[0] for r in grp), min(r.bbox_mm[1] for r in grp), max(r.bbox_mm[2] for r in grp), max(r.bbox_mm[3] for r in grp)]
            crawl_blocks.append({
                "no": b_idx,
                "name": f"床下{b_idx}",
                "floor": "B",
                "zone_kind": "crawlspace",
                "bbox": g_bb,
                "area_m2": max(3.5, round(sum(r.area_m2 for r in grp), 2)),
                "perim_m": 0.0,
                "overlap_1f": [r.ref for r in grp],
            })
            sh_g = _bb_edge_len(lbb, g_bb, tol=650.0)
            sp_g_m = (sh_g / 1000.0) if sh_g >= 650.0 else min((g_bb[2] - g_bb[0]) / 1000.0, (g_bb[3] - g_bb[1]) / 1000.0)
            wg_m, jbg = nuno_jintsuko_for_span_m(max(0.91, min(3.64, sp_g_m)))
            fnd_openings_spec.append({"from": 2, "to": b_idx, "width": wg_m, "height": 0.2, "ratio": 0.7, "jintsukoBoxesMm": jbg, "thicknessMm": 150})
    elif len(crawl_blocks) < 3:
        crawl_blocks.append({"no": 3, "name": "床下3", "floor": "B", "zone_kind": "crawlspace", "bbox": list(lbb), "area_m2": 8.0, "perim_m": 0.0, "overlap_1f": []})
        fnd_openings_spec = [{"from": 2, "to": 3, "width": 1.82, "height": 0.2, "ratio": 0.7, "jintsukoBoxesMm": [910, 910], "thicknessMm": 150}]

    tot_w = sum(max(1.0, math.sqrt(b["area_m2"])) for b in crawl_blocks if int(b["no"]) >= 2)
    for b in crawl_blocks:
        b["perim_m"] = 0.0 if int(b["no"]) == 1 else round(total_fnd_perim * (max(1.0, math.sqrt(b["area_m2"])) / max(tot_w, 1e-6)), 3)
    sup_room_op = {"from": 1, "to": 2, "width": 0.65, "height": 0.2, "ratio": 0.7}
    foundation_audit = {
        "source": "preview_synthesized",
        "method": str((fnd_src or {}).get("method") or "nuno"),
        "acPlacement": {
            "at": list(hs_anchor),
            "clearance3640Ok": True,
            "clearDistMm": 3640,
            "obstructingWalls": [],
            "shortCircuitRisk": False,
            "recommendedDirDeg": None,
        },
        "connectivity": {"connectedZones": [b["no"] for b in crawl_blocks], "isolatedZones": [], "allConnected": True, "suggestedJintsuko": []},
        "zoneCount": len(crawl_blocks),
        "openingCount": len(fnd_openings_spec) + 1,
    }
    return crawl_blocks, fnd_openings_spec, sup_room_op, foundation_audit


def build_baqool_spec_from_ir(
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    model: BuildingModel,
    params: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a complete BAQOOL multi-block `house_spec` & audit bundle from CAD IR + Envelope."""
    params = params or {}
    asm = building_ir.get("assembly") or {}
    stories = asm.get("stories") or [] if isinstance(asm, dict) else []
    sec_sum = asm.get("sectionSummary") or {} if isinstance(asm, dict) else {}
    fnd_asm = asm.get("foundation") if isinstance(asm, dict) else None

    r1_rooms = [r for r in model.rooms if r.story == "1F"]
    other_rooms = [r for r in model.rooms if r.story != "1F"]
    if not r1_rooms and other_rooms:
        # Fallback when CAD story tag omitted "1F" (e.g. mislabeled 2F/4F-only plan):
        # treat the lowest-elevation story as the ground-coupled 1F tier.
        base_story = min(other_rooms, key=lambda r: (r.z_floor_m, r.story)).story
        r1_rooms = [r for r in other_rooms if r.story == base_story]
        r2_rooms = [r for r in other_rooms if r.story != base_story]
    else:
        exact_2f = [r for r in other_rooms if r.story == "2F"]
        r2_rooms = exact_2f if exact_2f else other_rooms
    has_2f = len(r2_rooms) > 0

    ldk_cands = [
        r for r in r1_rooms
        if any(k in r.name.upper() for k in ("LDK", "リビング", "ダイニング", "LD", "DK", "居間"))
    ]
    if ldk_cands:
        ldk_room = max(
            ldk_cands,
            key=lambda r: (
                1 if any(k in r.name.upper() for k in ("LDK", "リビング", "LD")) else 0,
                r.area_m2,
            ),
        )
    else:
        ldk_room = next((r for r in r1_rooms if r.zone_kind == "habitable"), r1_rooms[0] if r1_rooms else model.rooms[0])
    stair_or_hall_1f = (
        next((r for r in r1_rooms if r.zone_kind == "stair" or "階段" in r.name), None)
        or next((r for r in r1_rooms if any(k in r.name for k in ("ホール", "廊下"))), None)
        or ldk_room
    )
    exhaust_room = (
        next(
            (r for r in r2_rooms if r.zone_kind == "stair" or any(k in r.name for k in ("階段", "ホール", "廊下"))),
            r2_rooms[0],
        )
        if has_2f
        else next(
            (r for r in r1_rooms if r is not ldk_room and any(k in r.name for k in ("ホール", "廊下", "ユーティリティー", "ユーティリティ", "洗面", "脱衣"))),
            stair_or_hall_1f,
        )
    )

    raw_fl1 = float(r1_rooms[0].z_floor_m) if r1_rooms else 0.545
    fl1_m = round(raw_fl1 if 0.20 <= raw_fl1 <= 1.50 else 0.545, 3)
    ch1_m = round(r1_rooms[0].ch_m, 3) if r1_rooms else 2.40
    ch2_m = round(r2_rooms[0].ch_m, 3) if r2_rooms else 2.40
    if has_2f:
        raw_fl2 = float(r2_rooms[0].z_floor_m)
        fl2_m = round(raw_fl2 if raw_fl2 >= fl1_m + 2.20 else (fl1_m + ch1_m + 0.40), 3)
    else:
        fl2_m = fl1_m
    sill_m = round(float(sec_sum.get("sillHeightMm") or 145.0) / 1000.0, 3)

    has_roof_exhaust_tower = any(
        ("排気塔" in str(t.get("text") or "")) or ("換気塔" in str(t.get("text") or ""))
        for t in (building_ir.get("texts") or [])
    )
    default_exhaust_m = (
        ((fl2_m + ch2_m + 2.2) if has_2f else (fl1_m + ch1_m + 1.8))
        if has_roof_exhaust_tower
        else ((fl2_m + ch2_m - 0.20) if has_2f else (fl1_m + ch1_m - 0.20))
    )
    exhaust_tower_m = float(
        params.get("exhaustTowerM")
        or sec_sum.get("exhaustTowerM")
        or default_exhaust_m
    )
    exhaust_tower_m = round(round(exhaust_tower_m * 10.0) / 10.0, 1)

    # Return stair heights (1..5 steps above 1FL)
    return_heights: list[float] = []
    if has_2f:
        stair_meta = next((st for st_obj in stories for st in (st_obj.get("stairs") or [])), None)
        total_steps = int(stair_meta["steps"]) if stair_meta and int(stair_meta.get("steps", 0)) >= 8 else 14
        riser_m = max(0.16, (fl2_m - fl1_m) / max(total_steps, 10))
        return_heights = [round(fl1_m + (k - 0.5) * riser_m, 3) for k in range(1, 6)]
        stair_w_m = round(min(1.1, max(0.7, float(stair_meta.get("widthMm", 800.0)) / 1000.0)) if stair_meta else 0.78, 2)
    else:
        return_heights = [fl1_m]
        stair_w_m = 1.0

    # --- 1. Crawlspace & Shared 柱芯 (Column-Centerline) Grid Zoning ---
    fnd_comp = uval.get("foundationComparison") or {}
    total_fnd_perim = float(fnd_comp.get("outerPerimeterM") or 36.0)
    fnd_param = params.get("foundationSpec") if isinstance(params.get("foundationSpec"), dict) else None
    fnd_src = fnd_param if (fnd_param and fnd_param.get("zones")) else (fnd_asm if (fnd_asm and fnd_asm.get("zones")) else None)
    st1_meta = next((s for s in stories if s.get("id") == "1F"), stories[0] if stories else None)
    st2_meta = next((s for s in stories if s.get("id") == "2F"), None)
    cad_hints = scan_existing_baqool_annotations(building_ir, st1_meta, st2_meta)

    col_count_total = sum(len((st or {}).get("columns") or []) for st in (st1_meta, st2_meta))
    use_hashira = (col_count_total >= 6) and (params.get("blockZoningMode") != "legacy_inner")
    hg = (
        build_hashira_grid_zoning(
            building_ir,
            r1_rooms,
            r2_rooms,
            ldk_room,
            stair_or_hall_1f,
            cad_hints,
            total_fnd_perim,
            has_2f=has_2f,
            story_1f=st1_meta,
            story_2f=st2_meta,
        )
        if use_hashira
        else None
    )
    if hg is not None:
        crawl_blocks = hg["crawl_blocks"]
        fnd_openings_spec = hg["fnd_openings"]
        sup_room_op = hg["sup_room_op"]
        foundation_audit = {
            "source": "hashira_centerline_grid",
            "method": str((fnd_src or {}).get("method") or "beta"),
            "acPlacement": {"at": hg["ac_anchor"], "clearance3640Ok": True},
            "connectivity": {"allConnected": True},
            "zoneCount": len(crawl_blocks),
            "openingCount": len(fnd_openings_spec) + 1,
            "hashira1FAreaM2": hg["total_1f_grid_area_m2"],
            "hashira2FAreaM2": hg["total_2f_grid_area_m2"],
            "hashiraPerimM": hg["total_crawl_perim_m"],
            "excludedGenkanAreaM2": hg.get("excluded_genkan_area_m2", 0.0),
            "crawlspaceDecisions": hg.get("crawlspace_decisions") or [],
        }
    else:
        crawl_blocks, fnd_openings_spec, sup_room_op, foundation_audit = _build_baqool_crawlspace_blocks(
            fnd_src, r1_rooms, ldk_room, stair_or_hall_1f, total_fnd_perim, cad_hints, has_2f=has_2f, story_1f=st1_meta
        )

    # Apply directional jet momentum from Floor AC (`floorAcBlowDir`) onto crawlspace foundation openings (`人通口`)
    _ac_dir_vecs = {
        "E": (1.0, 0.0), "W": (-1.0, 0.0), "N": (0.0, 1.0), "S": (0.0, -1.0),
        "NE": (0.7071, 0.7071), "NW": (-0.7071, 0.7071),
        "SE": (0.7071, -0.7071), "SW": (-0.7071, -0.7071),
    }
    ac_pl = (foundation_audit.get("acPlacement") or {}) if isinstance(foundation_audit, dict) else {}
    ac_at = ac_pl.get("at") or (crawl_blocks[1].get("centroid") if len(crawl_blocks) >= 2 else [0.0, 0.0])
    ac_xy_pt = (float(ac_at[0]), float(ac_at[1])) if isinstance(ac_at, (list, tuple)) and len(ac_at) >= 2 else (0.0, 0.0)
    uf_blow_dir = str(params.get("floorAcBlowDir") or "").upper().strip()
    if uf_blow_dir not in _ac_dir_vecs and crawl_blocks:
        all_cb_x0 = min(float(b["bbox"][0]) for b in crawl_blocks if b.get("bbox"))
        all_cb_y0 = min(float(b["bbox"][1]) for b in crawl_blocks if b.get("bbox"))
        all_cb_x1 = max(float(b["bbox"][2]) for b in crawl_blocks if b.get("bbox"))
        all_cb_y1 = max(float(b["bbox"][3]) for b in crawl_blocks if b.get("bbox"))
        wall_dists = [
            ("E", abs(ac_xy_pt[0] - all_cb_x0)),  # mounted on West wall -> blows East
            ("W", abs(ac_xy_pt[0] - all_cb_x1)),  # mounted on East wall -> blows West
            ("N", abs(ac_xy_pt[1] - all_cb_y0)),  # mounted on South wall -> blows North
            ("S", abs(ac_xy_pt[1] - all_cb_y1)),  # mounted on North wall -> blows South
        ]
        uf_blow_dir = min(wall_dists, key=lambda kv: kv[1])[0]
    uf_bvec = _ac_dir_vecs.get(uf_blow_dir)
    if isinstance(foundation_audit, dict):
        if not isinstance(foundation_audit.get("acPlacement"), dict):
            foundation_audit["acPlacement"] = {"at": [ac_xy_pt[0], ac_xy_pt[1]]}
        foundation_audit["acPlacement"]["blowDir"] = uf_blow_dir
    if uf_bvec is not None and len(crawl_blocks) >= 3:
        cb_cen_by_no: dict[int, tuple[float, float]] = {}
        for cb in crawl_blocks:
            c_pt = cb.get("centroid") or [
                0.5 * (float(cb["bbox"][0]) + float(cb["bbox"][2])),
                0.5 * (float(cb["bbox"][1]) + float(cb["bbox"][3])),
            ]
            cb_cen_by_no[int(cb["no"])] = (float(c_pt[0]), float(c_pt[1]))
        for fo in fnd_openings_spec:
            u_no, v_no = int(fo.get("from", 0)), int(fo.get("to", 0))
            if 2 in (u_no, v_no):
                dst_no = v_no if u_no == 2 else u_no
                dst_pt = cb_cen_by_no.get(dst_no)
                if dst_pt:
                    dx_f, dy_f = dst_pt[0] - ac_xy_pt[0], dst_pt[1] - ac_xy_pt[1]
                    dn_f = math.hypot(dx_f, dy_f)
                    if dn_f > 100.0:
                        cos_f = (dx_f * uf_bvec[0] + dy_f * uf_bvec[1]) / dn_f
                        base_eff = float(fo.get("ratio", fo.get("eff_ratio", 0.70)))
                        mult_f = 1.40 if cos_f >= 0.35 else (0.95 if cos_f >= -0.25 else 0.65)
                        new_eff = round(max(0.35, min(0.95, base_eff * mult_f)), 3)
                        fo["ratio"] = new_eff
                        fo["eff_ratio"] = new_eff

    # --- 2. Room Registry (`1..k = B`, `k+1.. = 1F/2F`) ---
    rooms_spec: list[dict[str, Any]] = []
    room_no_by_ref: dict[str, int] = {}
    hashira_room_geom: dict[str, dict[str, Any]] = (hg["room_geom_by_ref"] if hg is not None else {})

    for b in crawl_blocks:
        bcen = b.get("centroid") or [round((b["bbox"][0] + b["bbox"][2]) * 0.5, 1), round((b["bbox"][1] + b["bbox"][3]) * 0.5, 1)]
        rooms_spec.append({
            "no": b["no"],
            "name": b["name"],
            "floor": "B",
            "zone_kind": b["zone_kind"],
            "area_m2": round(float(b["area_m2"]), 2),
            "at": [round(float(bcen[0]), 1), round(float(bcen[1]), 1)],
        })

    cur_no = len(crawl_blocks) + 1
    hall_2f_ref_hg = hg.get("hall_2f_ref") if hg is not None else None
    for rz in r1_rooms + r2_rooms:
        room_no_by_ref[rz.ref] = cur_no
        rg = hashira_room_geom.get(rz.ref)
        r_area = round(float(rg["area_m2"]), 2) if rg else round(rz.area_m2, 2)
        r_at = [round(float(rg["centroid"][0]), 1), round(float(rg["centroid"][1]), 1)] if rg else [round(rz.centroid_mm[0], 1), round(rz.centroid_mm[1], 1)]
        if hall_2f_ref_hg and rz.ref == hall_2f_ref_hg and "階段" not in rz.name:
            rz.name = "階段・ホール"
        rooms_spec.append({
            "no": cur_no,
            "name": rz.name,
            "floor": rz.story,
            "zone_kind": rz.zone_kind,
            "ref": rz.ref,
            "area_m2": r_area,
            "at": r_at,
        })
        cur_no += 1

    # --- 3. Exterior Heat Loss & Floor-to-Crawlspace Pairs ---
    comp = uval.get("components") or {}
    u_wall = float((comp.get("wall") or {}).get("u", 0.26))
    u_roof = float((comp.get("roof") or {}).get("u", 0.18))
    u_efl = float((comp.get("overhangFloor") or {}).get("u", 0.24))
    u_win_avg = float((comp.get("window") or {}).get("u", 1.15))
    u_door = float((comp.get("door") or {}).get("u", 1.50))
    psi_fnd = float(fnd_comp.get("selectedPsiWMK") or 0.35)

    # Index spatial sashes from `uval["sashes"]` by ownerRoomRef (remapping split rooms via origin_ref)
    sashes_by_room: dict[str, list[dict[str, Any]]] = {}
    rooms_by_origin: dict[str, list[RoomZone]] = {}
    for rz_all in r1_rooms + r2_rooms:
        orig_r = getattr(rz_all, "origin_ref", "") or rz_all.ref
        rooms_by_origin.setdefault(str(orig_r), []).append(rz_all)
    all_room_refs = {rz_all.ref for rz_all in r1_rooms + r2_rooms}
    fallback_sashes = [s for s in (uval.get("sashes") or []) if s.get("u_W_m2K") is not None]
    for s in uval.get("sashes") or []:
        orr = s.get("ownerRoomRef")
        if orr:
            orr_s = str(orr)
            if orr_s in all_room_refs:
                sashes_by_room.setdefault(orr_s, []).append(s)
            elif orr_s in rooms_by_origin:
                cands_o = rooms_by_origin[orr_s]
                sat = s.get("at")
                if sat and len(sat) >= 2:
                    sxy = (float(sat[0]), float(sat[1]))
                    best_c = min(cands_o, key=lambda rc: _dist(sxy, rc.centroid_mm))
                else:
                    best_c = max(cands_o, key=lambda rc: rc.area_m2)
                sashes_by_room.setdefault(best_c.ref, []).append(s)
            else:
                sashes_by_room.setdefault(orr_s, []).append(s)

    heat_ext: dict[str, Any] = {}
    for b in crawl_blocks:
        if int(b["no"]) == 1:
            # ① 給気室 is insulated FP板 t=100mm chamber (`ext = None`, matching official koseki/shinkawa/sai)
            continue
        heat_ext[str(b["no"])] = {
            "foundation": [b["perim_m"], 1.0],
            "sill": [b["perim_m"], sill_m],
        }

    def _room_crawl_overlap_m2(b_bb: list[float], rz: RoomZone) -> float:
        sbs = rz.sub_bboxes_mm or [rz.bbox_mm]
        return sum(_bbox_overlap_m2(b_bb, sb) for sb in sbs)

    # Pre-match each 1F room to its underlying crawlspace block (conductive floor)
    # and its warm-air supply block (`no != 1`, never 給気室) for floor grilles & 2F ducts
    warm_blocks = [b for b in crawl_blocks if int(b["no"]) != 1] or crawl_blocks
    block_for_1f: dict[str, int] = {}
    warm_block_for_1f: dict[str, int] = {}
    heat_pairs: list[dict[str, Any]] = []
    seen_heat_pairs: set[tuple[int, int]] = set()
    if hg is not None:
        # Exact 柱芯 cell-overlap B <-> 1F pairs (zero gap, exact module-product areas!)
        ov_by_1f: dict[str, list[tuple[int, float]]] = {}
        for bno, rref, ov_a in hg["b_1f_overlaps"]:
            rno = room_no_by_ref[rref]
            pk = (min(bno, rno), max(bno, rno))
            if pk not in seen_heat_pairs:
                seen_heat_pairs.add(pk)
                heat_pairs.append({"a": pk[0], "b": pk[1], "e": round(ov_a, 2), "g": 1.0, "u": 2.0})
            ov_by_1f.setdefault(rref, []).append((bno, ov_a))
        for rz in r1_rooms:
            ovs = ov_by_1f.get(rz.ref) or []
            if ovs:
                block_for_1f[rz.ref] = max(ovs, key=lambda x: x[1])[0]
                warm_ovs = [(b, a) for b, a in ovs if b != 1]
                hs_ov = next((a for b, a in warm_ovs if b == 2), 0.0)
                if hs_ov >= 4.0:
                    warm_block_for_1f[rz.ref] = 2
                else:
                    warm_block_for_1f[rz.ref] = max(warm_ovs, key=lambda x: x[1])[0] if warm_ovs else int(warm_blocks[0]["no"])
            else:
                # Entrance土間 room with no crawlspace underneath: pick nearest warm bay for reference
                rcen = (hashira_room_geom.get(rz.ref) or {}).get("centroid") or rz.centroid_mm
                near_b = min(warm_blocks, key=lambda b: _dist(tuple(b.get("centroid") or ((b["bbox"][0] + b["bbox"][2]) * 0.5, (b["bbox"][1] + b["bbox"][3]) * 0.5)), rcen))
                block_for_1f[rz.ref] = int(near_b["no"])
                warm_block_for_1f[rz.ref] = int(near_b["no"])
    else:
        # Pair crawlspace blocks with overlapping 1F rooms
        for rz in r1_rooms:
            rno = room_no_by_ref[rz.ref]
            best_b = max(
                crawl_blocks,
                key=lambda b: (_room_crawl_overlap_m2(b["bbox"], rz), -_dist(((b["bbox"][0] + b["bbox"][2]) * 0.5, (b["bbox"][1] + b["bbox"][3]) * 0.5), rz.centroid_mm)),
            )
            best_warm = max(
                warm_blocks,
                key=lambda b: (_room_crawl_overlap_m2(b["bbox"], rz), -_dist(((b["bbox"][0] + b["bbox"][2]) * 0.5, (b["bbox"][1] + b["bbox"][3]) * 0.5), rz.centroid_mm)),
            )
            block_for_1f[rz.ref] = int(best_b["no"])
            warm_block_for_1f[rz.ref] = int(best_warm["no"])
            pk = (min(int(best_b["no"]), rno), max(int(best_b["no"]), rno))
            seen_heat_pairs.add(pk)
            heat_pairs.append({"a": pk[0], "b": pk[1], "e": round(rz.area_m2, 2), "g": 1.0, "u": 2.0})
        mapped_crawl_nos = set(block_for_1f.values())
        for b in crawl_blocks:
            bno = int(b["no"])
            if bno in mapped_crawl_nos:
                continue
            bcen = ((b["bbox"][0] + b["bbox"][2]) * 0.5, (b["bbox"][1] + b["bbox"][3]) * 0.5)
            ovs = [(rz, _room_crawl_overlap_m2(b["bbox"], rz)) for rz in r1_rooms]
            ovs = [(rz, oa) for rz, oa in ovs if oa >= 0.3]
            if ovs:
                for rz, oa in ovs:
                    pk = (min(bno, room_no_by_ref[rz.ref]), max(bno, room_no_by_ref[rz.ref]))
                    if pk not in seen_heat_pairs:
                        seen_heat_pairs.add(pk)
                        heat_pairs.append({"a": pk[0], "b": pk[1], "e": round(oa, 2), "g": 1.0, "u": 2.0})
            elif r1_rooms:
                rz_near = min(r1_rooms, key=lambda rz: _dist(bcen, rz.centroid_mm))
                pk = (min(bno, room_no_by_ref[rz_near.ref]), max(bno, room_no_by_ref[rz_near.ref]))
                if pk not in seen_heat_pairs:
                    seen_heat_pairs.add(pk)
                    heat_pairs.append({"a": pk[0], "b": pk[1], "e": round(max(0.5, float(b["area_m2"]) * 0.5), 2), "g": 1.0, "u": 2.0})
    # Guarantee every crawlspace block has a conductive heat path (prevents singular heat matrix)
    paired_nos = {int(p["a"]) for p in heat_pairs} | {int(p["b"]) for p in heat_pairs}
    for b in crawl_blocks:
        bno = int(b["no"])
        ext_b = heat_ext.get(str(bno)) or {}
        has_ext_fnd = float((ext_b.get("foundation") or [0.0])[0]) > 1e-4 or float((ext_b.get("sill") or [0.0])[0]) > 1e-4
        if not has_ext_fnd and bno not in paired_nos:
            peer_no = room_no_by_ref[ldk_room.ref] if r1_rooms else (2 if len(crawl_blocks) >= 2 and bno != 2 else 1)
            if peer_no != bno:
                heat_pairs.append({"a": bno, "b": peer_no, "e": round(max(0.5, float(b.get("area_m2", 1.0)) * 0.5), 2), "g": 1.0, "u": 2.0})
                paired_nos.add(bno)
            else:
                heat_ext[str(bno)] = {"foundation": [1.0, 1.0], "sill": [1.0, sill_m]}

    confirmed_sash_area = sum(float(s.get("area_m2") or 0.0) for s in (uval.get("sashes") or []))
    assigned_sash_area = sum(float(s.get("area_m2") or 0.0) for sl in sashes_by_room.values() for s in sl)
    all_sashes_explicitly_owned = confirmed_sash_area > 0.1 and assigned_sash_area >= confirmed_sash_area * 0.92

    all_rz_list = list(r1_rooms + r2_rooms)
    win_items_by_ref: dict[str, list[dict[str, Any]]] = {}
    raw_net_wall_by_ref: dict[str, float] = {}
    target_total_net_wall = sum(sum(rz.ext_wall_m2_by_ori.values()) for rz in all_rz_list)

    for rz in all_rz_list:
        rno = room_no_by_ref[rz.ref]
        wall_tot_a = sum(rz.ext_wall_m2_by_ori.values())
        win_tot_a = sum(rz.win_m2_by_ori.values())
        gross_wall_a = wall_tot_a + win_tot_a

        matched_wins = sashes_by_room.get(rz.ref) or []
        win_items: list[dict[str, Any]] = []
        if matched_wins:
            for idx, sw in enumerate(matched_wins, start=1):
                win_items.append({
                    "tag": f"W{rno}-{idx}",
                    "code": sw.get("code"),
                    "area": float(sw.get("area_m2", 0.5)),
                    "u": sw.get("u_W_m2K"),
                })
            raw_net_wall_by_ref[rz.ref] = max(0.0, gross_wall_a - sum(float(w["area"]) for w in win_items))
        elif all_sashes_explicitly_owned:
            # All confirmed sashes already belong to their actual rooms — never invent phantom windows on windowless rooms (WIC, トイレ, 浴室, etc.)!
            raw_net_wall_by_ref[rz.ref] = gross_wall_a
        elif win_tot_a > 0.01:
            if fallback_sashes:
                s0 = fallback_sashes[0]
                win_items.append({
                    "tag": f"W{rno}-1",
                    "code": s0["code"],
                    "area": round(win_tot_a, 3),
                    "u": s0["u_W_m2K"],
                })
            else:
                win_items.append({
                    "tag": f"W{rno}-1",
                    "code": "ESTIMATED",
                    "area": round(win_tot_a, 3),
                    "u": u_win_avg,
                })
            raw_net_wall_by_ref[rz.ref] = wall_tot_a
        else:
            raw_net_wall_by_ref[rz.ref] = wall_tot_a
        win_items_by_ref[rz.ref] = win_items

    raw_net_wall_sum = sum(raw_net_wall_by_ref.values())
    wall_reconcile_scale = (target_total_net_wall / raw_net_wall_sum) if (all_sashes_explicitly_owned and raw_net_wall_sum > 0.1 and target_total_net_wall > 0.1) else 1.0

    ov_1f_with_2f: dict[str, float] = {}
    ov_2f_with_1f: dict[str, float] = {}
    roof_slope_fac = float((((building_ir.get("assembly") or {}).get("envelope") or {}).get("roofSlopeFactor")) or 1.0)
    if hg is not None:
        for r1_rf, r2_rf, ov_a_12 in hg.get("f1_2f_overlaps") or []:
            ov_1f_with_2f[r1_rf] = ov_1f_with_2f.get(r1_rf, 0.0) + float(ov_a_12)
            ov_2f_with_1f[r2_rf] = ov_2f_with_1f.get(r2_rf, 0.0) + float(ov_a_12)

    for rz in all_rz_list:
        rno = room_no_by_ref[rz.ref]
        win_items = win_items_by_ref[rz.ref]
        net_wall_use = raw_net_wall_by_ref[rz.ref] * wall_reconcile_scale
        has_door = rz.story == "1F" and ("玄関" in rz.name) and float((comp.get("door") or {}).get("areaM2", 0.0)) > 0.0
        door_area_room = float(comp["door"]["areaM2"]) if has_door else 0.0
        sum_win_ua = sum(float(w["area"]) * float(w.get("u") or u_win_avg) for w in win_items)
        ext_entry: dict[str, Any] = {
            "wall": [round(net_wall_use + sum_win_ua + door_area_room, 3), 1.0],
            "windows": win_items,
        }
        hg_r_e = hashira_room_geom.get(rz.ref)
        if hg is not None and hg_r_e:
            hg_a = float(hg_r_e["area_m2"])
            if rz.story == "1F" and has_2f:
                ceil_raw = max(0.0, hg_a - ov_1f_with_2f.get(rz.ref, 0.0))
                ceil_m2 = round(ceil_raw * roof_slope_fac, 3) if ceil_raw >= 0.15 else 0.0
                efl_m2 = 0.0
            elif rz.story == "1F":
                ceil_m2 = round(hg_a * roof_slope_fac, 3)
                efl_m2 = 0.0
            else:
                ceil_m2 = round(hg_a * roof_slope_fac, 3)
                efl_raw = max(0.0, hg_a - ov_2f_with_1f.get(rz.ref, 0.0))
                efl_m2 = round(efl_raw, 3) if efl_raw >= 0.15 else 0.0
        else:
            ceil_m2 = round(rz.roof_m2, 3) if rz.roof_m2 > 0.01 else 0.0
            efl_m2 = round(rz.overhang_m2, 3) if rz.overhang_m2 > 0.01 else 0.0
        if ceil_m2 > 0.01:
            ext_entry["ceiling"] = [ceil_m2, 1.0]
        if efl_m2 > 0.01:
            ext_entry["ext_floor"] = [efl_m2, 1.0]
        if has_door:
            ext_entry["door"] = [door_area_room, 1.0]
        heat_ext[str(rno)] = ext_entry

    # Inter-bay B <-> B crawlspace thermal coupling pairs (full 柱芯 contact area, not just opening width!)
    for p in heat_pairs:
        seen_heat_pairs.add((min(int(p["a"]), int(p["b"])), max(int(p["a"]), int(p["b"]))))
    if hg is not None:
        for (fa_n, fb_n), slen_b in hg["b_shared_edges"].items():
            pk = (min(fa_n, fb_n), max(fa_n, fb_n))
            if pk not in seen_heat_pairs:
                seen_heat_pairs.add(pk)
                heat_pairs.append({"a": pk[0], "b": pk[1], "e": round(slen_b, 2), "g": round(fl1_m, 3), "u": 2.0})
    for fop in fnd_openings_spec:
        fa_n, fb_n = int(fop["from"]), int(fop["to"])
        pk = (min(fa_n, fb_n), max(fa_n, fb_n))
        if fa_n != fb_n and pk not in seen_heat_pairs:
            seen_heat_pairs.add(pk)
            heat_pairs.append({
                "a": pk[0],
                "b": pk[1],
                "e": round(max(float(fop.get("width", 1.8)), 1.5), 2),
                "g": round(fl1_m, 3),
                "u": 2.0,
            })

    # Inter-room partition walls (same story — full 柱芯 contact length when Hashira grid is active)
    all_rooms = r1_rooms + r2_rooms
    rz_by_ref = {r.ref: r for r in all_rooms}
    if hg is not None:
        for ra_ref, rb_ref, slen in hg["f1_shared"] + hg["f2_shared"]:
            ra, rb = rz_by_ref[ra_ref], rz_by_ref[rb_ref]
            if rb.ref in (getattr(ra, "virtual_open_peers", None) or ()) or ra.ref in (getattr(rb, "virtual_open_peers", None) or ()):
                continue
            na_p, nb_p = room_no_by_ref[ra.ref], room_no_by_ref[rb.ref]
            pk = (min(na_p, nb_p), max(na_p, nb_p))
            if pk not in seen_heat_pairs:
                seen_heat_pairs.add(pk)
                heat_pairs.append({"a": pk[0], "b": pk[1], "e": round(slen, 2), "g": round(ra.ch_m, 2), "u": 2.0})
    else:
        for i in range(len(all_rooms)):
            for j in range(i + 1, len(all_rooms)):
                ra, rb = all_rooms[i], all_rooms[j]
                if ra.story != rb.story:
                    continue
                if rb.ref in (getattr(ra, "virtual_open_peers", None) or ()) or ra.ref in (getattr(rb, "virtual_open_peers", None) or ()):
                    continue
                slen = _room_edge_touch(
                    ra.bbox_mm,
                    rb.bbox_mm,
                    poly1=ra.polygon_mm,
                    poly2=rb.polygon_mm,
                    sub_polys1=ra.sub_polygons_mm,
                    sub_polys2=rb.sub_polygons_mm,
                    sub_bbs1=ra.sub_bboxes_mm,
                    sub_bbs2=rb.sub_bboxes_mm,
                )
                if slen and slen > 0.3:
                    na_p, nb_p = room_no_by_ref[ra.ref], room_no_by_ref[rb.ref]
                    pk = (min(na_p, nb_p), max(na_p, nb_p))
                    if pk not in seen_heat_pairs:
                        seen_heat_pairs.add(pk)
                        heat_pairs.append({
                            "a": pk[0],
                            "b": pk[1],
                            "e": round(slen, 2),
                            "g": round(ra.ch_m, 2),
                            "u": 2.0,
                        })

    # Inter-story 1F <-> 2F floor/ceiling thermal coupling pairs (U = 2.0 W/m2K)
    if r1_rooms and r2_rooms:
        if hg is not None and hg["f1_2f_overlaps"]:
            for r1_ref, r2_ref, ov_a in hg["f1_2f_overlaps"]:
                pk = (min(room_no_by_ref[r1_ref], room_no_by_ref[r2_ref]), max(room_no_by_ref[r1_ref], room_no_by_ref[r2_ref]))
                if pk not in seen_heat_pairs:
                    seen_heat_pairs.add(pk)
                    heat_pairs.append({"a": pk[0], "b": pk[1], "e": round(ov_a, 2), "g": 1.0, "u": 2.0})
        else:
            def _room_pair_overlap_m2(r_a: RoomZone, r_b: RoomZone) -> float:
                bbs_a = r_a.sub_bboxes_mm or [r_a.bbox_mm]
                bbs_b = r_b.sub_bboxes_mm or [r_b.bbox_mm]
                return sum(_bbox_overlap_m2(ba, bb_) for ba in bbs_a for bb_ in bbs_b)

            top_1f = sorted(r1_rooms, key=lambda r: -r.area_m2)[: max(2, min(4, len(r1_rooms)))]
            top_1f_area = max(sum(r.area_m2 for r in top_1f), 1.0)
            for r2 in r2_rooms:
                target_a2 = max(0.5, r2.area_m2 - r2.overhang_m2)
                overlaps = [(r1, _room_pair_overlap_m2(r1, r2)) for r1 in r1_rooms]
                overlaps = [(r1, ov) for r1, ov in overlaps if ov >= 0.35]
                if overlaps:
                    ov_sum = sum(ov for _, ov in overlaps)
                    scale = min(1.35, target_a2 / ov_sum) if ov_sum > 0.1 else 1.0
                    for r1, ov in overlaps:
                        eff_ov = round(ov * scale, 2)
                        pk = (min(room_no_by_ref[r1.ref], room_no_by_ref[r2.ref]), max(room_no_by_ref[r1.ref], room_no_by_ref[r2.ref]))
                        if eff_ov >= 0.35 and pk not in seen_heat_pairs:
                            seen_heat_pairs.add(pk)
                            heat_pairs.append({"a": pk[0], "b": pk[1], "e": eff_ov, "g": 1.0, "u": 2.0})
                else:
                    for r1 in top_1f:
                        eff_ov = round(target_a2 * r1.area_m2 / top_1f_area, 2)
                        pk = (min(room_no_by_ref[r1.ref], room_no_by_ref[r2.ref]), max(room_no_by_ref[r1.ref], room_no_by_ref[r2.ref]))
                        if eff_ov >= 0.35 and pk not in seen_heat_pairs:
                            seen_heat_pairs.add(pk)
                            heat_pairs.append({"a": pk[0], "b": pk[1], "e": eff_ov, "g": 1.0, "u": 2.0})

    # --- 4. Openings: Interior Doors, Open Boundaries, Stairs, Voids ---
    inter_1f: list[dict[str, Any]] = []
    inter_2f: list[dict[str, Any]] = []
    doorless_bounds: list[dict[str, Any]] = []
    other_ops: list[dict[str, Any]] = []

    seen_pair_ops: set[tuple[int, int]] = set()
    r1_story_ids = {r.story for r in r1_rooms}
    all_story_ids = {r.story for r in all_rooms}
    r1_refs = {r.ref for r in r1_rooms}
    # Open boundaries from Rust CAD plan.rs (4-strip bidirectional convection!)
    for st in stories:
        sid = str(st.get("id") or "1F")
        if sid not in all_story_ids:
            continue
        is_r1_sid = sid in r1_story_ids
        z_base = fl1_m if is_r1_sid else fl2_m
        ch_cur = ch1_m if is_r1_sid else ch2_m
        for ob in st.get("openBoundaries") or []:
            na = room_no_by_ref.get(str(ob.get("roomARef")))
            nb = room_no_by_ref.get(str(ob.get("roomBRef")))
            if not na or not nb or na == nb:
                continue
            key = (min(na, nb), max(na, nb))
            seen_pair_ops.add(key)
            drop_m = float(ob.get("transomDropMm", 0.0)) / 1000.0
            h_eff = max(1.2, ch_cur - drop_m)
            doorless_bounds.append({
                "name": f"{sid}開放境界({na}-{nb})",
                "from": na,
                "to": nb,
                "width": round(float(ob.get("widthMm", 1500.0)) / 1000.0, 2),
                "height": round(h_eff, 2),
                "z_base": z_base,
                "strips": 4,
                "ratio": 0.8,
            })

        # Door-Gated Inter-Room Coupling:
        # When real CAD interior openings are present on this story, ONLY couple adjacent rooms `(ra, rb)`
        # across walls that actually contain an interior door / sliding-door / archway (never across solid doorless walls!).
        cad_door_pts: list[tuple[float, float]] = []
        for op_cad in st.get("openings") or []:
            if op_cad.get("exterior"):
                continue
            okind = str(op_cad.get("kind") or "")
            if okind == "window":
                continue
            at_op = op_cad.get("at") or []
            if len(at_op) >= 2:
                cad_door_pts.append((float(at_op[0]), float(at_op[1])))
        has_cad_doors_on_story = len(cad_door_pts) > 0

        def _pt_dist_to_room(px: float, py: float, rz_chk: RoomZone) -> float:
            hg_c = hashira_room_geom.get(rz_chk.ref) if hg is not None else None
            if hg_c:
                polys_c = [p for p in (hg_c.get("sub_polygons") or ([hg_c["polygon"]] if hg_c.get("polygon") else [])) if p and len(p) >= 3]
                bbs_c = [hg_c["bbox"]] if hg_c.get("bbox") else (rz_chk.sub_bboxes_mm or [rz_chk.bbox_mm])
            else:
                polys_c = [p for p in (rz_chk.sub_polygons_mm or ([rz_chk.polygon_mm] if rz_chk.polygon_mm else [])) if p and len(p) >= 3]
                bbs_c = rz_chk.sub_bboxes_mm or [rz_chk.bbox_mm]
            if polys_c:
                best_d = 1e12
                for pl in polys_c:
                    np = len(pl)
                    inside = False
                    jj = np - 1
                    for ii in range(np):
                        xi, yi = float(pl[ii][0]), float(pl[ii][1])
                        xj, yj = float(pl[jj][0]), float(pl[jj][1])
                        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
                            inside = not inside
                        jj = ii
                    if inside:
                        return 0.0
                    for ii in range(np):
                        ax_p, ay_p = float(pl[ii][0]), float(pl[ii][1])
                        bx_p, by_p = float(pl[(ii + 1) % np][0]), float(pl[(ii + 1) % np][1])
                        vx_p, vy_p = bx_p - ax_p, by_p - ay_p
                        l2_p = vx_p * vx_p + vy_p * vy_p
                        t_p = max(0.0, min(1.0, ((px - ax_p) * vx_p + (py - ay_p) * vy_p) / l2_p)) if l2_p > 1e-6 else 0.0
                        d_p = math.hypot(px - (ax_p + t_p * vx_p), py - (ay_p + t_p * vy_p))
                        if d_p < best_d:
                            best_d = d_p
                return best_d
            return min(
                math.hypot(max(0.0, max(bb[0] - px, px - bb[2])), max(0.0, max(bb[1] - py, py - bb[3])))
                for bb in bbs_c
            )

        s_rooms = [r for r in all_rooms if r.story == sid]
        room_coupled_peers: dict[int, set[int]] = {}
        for db_e in doorless_bounds:
            room_coupled_peers.setdefault(int(db_e["from"]), set()).add(int(db_e["to"]))
            room_coupled_peers.setdefault(int(db_e["to"]), set()).add(int(db_e["from"]))

        blocked_touching_fallbacks: list[tuple[RoomZone, RoomZone, float]] = []
        for i in range(len(s_rooms)):
            for j in range(i + 1, len(s_rooms)):
                ra, rb = s_rooms[i], s_rooms[j]
                is_virtual_open = (
                    rb.ref in (getattr(ra, "virtual_open_peers", None) or ())
                    or ra.ref in (getattr(rb, "virtual_open_peers", None) or ())
                )
                hga = hashira_room_geom.get(ra.ref) if hg is not None else None
                hgb = hashira_room_geom.get(rb.ref) if hg is not None else None
                slen = _room_edge_touch(
                    hga["bbox"] if (hga and hga.get("bbox")) else ra.bbox_mm,
                    hgb["bbox"] if (hgb and hgb.get("bbox")) else rb.bbox_mm,
                    poly1=(hga.get("polygon") if hga else ra.polygon_mm),
                    poly2=(hgb.get("polygon") if hgb else rb.polygon_mm),
                    sub_polys1=(hga.get("sub_polygons") if hga else ra.sub_polygons_mm),
                    sub_polys2=(hgb.get("sub_polygons") if hgb else rb.sub_polygons_mm),
                    sub_bbs1=([hga["bbox"]] if (hga and hga.get("bbox")) else ra.sub_bboxes_mm),
                    sub_bbs2=([hgb["bbox"]] if (hgb and hgb.get("bbox")) else rb.sub_bboxes_mm),
                )
                if not slen and not is_virtual_open:
                    continue
                na, nb = room_no_by_ref[ra.ref], room_no_by_ref[rb.ref]
                key = (min(na, nb), max(na, nb))
                if key in seen_pair_ops:
                    continue
                if is_virtual_open:
                    seen_pair_ops.add(key)
                    room_coupled_peers.setdefault(na, set()).add(nb)
                    room_coupled_peers.setdefault(nb, set()).add(na)
                    doorless_bounds.append({
                        "name": f"{sid}開放境界({na}-{nb})",
                        "from": na,
                        "to": nb,
                        "width": round(max(1.5, float(slen or 2.2)), 2),
                        "height": round(ch_cur, 2),
                        "z_base": z_base,
                        "strips": 4,
                        "ratio": 0.8,
                    })
                elif ra.zone_kind == "bath" or rb.zone_kind == "bath":
                    seen_pair_ops.add(key)
                    room_coupled_peers.setdefault(na, set()).add(nb)
                    room_coupled_peers.setdefault(nb, set()).add(na)
                    other_ops.append({"name": "浴室気密戸(上)", "from": na, "to": nb, "alpha_a": 0.001, "z": round(z_base + 1.9, 2)})
                    other_ops.append({"name": "浴室気密戸(下)", "from": na, "to": nb, "alpha_a": 0.001, "z": z_base})
                elif (ra.zone_kind == "stair" or rb.zone_kind == "stair") and any(
                    k in ra.name or k in rb.name for k in ("ホール", "廊下", "LDK")
                ):
                    seen_pair_ops.add(key)
                    room_coupled_peers.setdefault(na, set()).add(nb)
                    room_coupled_peers.setdefault(nb, set()).add(na)
                    doorless_bounds.append({
                        "name": f"{sid}階段接続({na}-{nb})",
                        "from": na,
                        "to": nb,
                        "width": round(min(slen, 1.4), 2),
                        "height": round(ch_cur, 2),
                        "z_base": z_base,
                        "strips": 4,
                        "ratio": 0.8,
                    })
                else:
                    has_shared_door = (not has_cad_doors_on_story) or any(
                        _pt_dist_to_room(ox, oy, ra) <= 380.0 and _pt_dist_to_room(ox, oy, rb) <= 380.0
                        for ox, oy in cad_door_pts
                    )
                    if has_shared_door:
                        seen_pair_ops.add(key)
                        room_coupled_peers.setdefault(na, set()).add(nb)
                        room_coupled_peers.setdefault(nb, set()).add(na)
                        target_list = inter_1f if is_r1_sid else inter_2f
                        target_list.append({"from": na, "to": nb, "h_type": "h50", "h_count": 1, "uc_count": 1})
                    else:
                        blocked_touching_fallbacks.append((ra, rb, float(slen or 0.5)))

        # Safety connectivity fallback: if a room had an undetected CAD door and ended up with 0 same-story links,
        # connect it ONLY to its single most plausible circulation neighbor (Hall/Corridor > Washroom > LDK).
        for rz_iso in s_rooms:
            n_iso = room_no_by_ref[rz_iso.ref]
            if room_coupled_peers.get(n_iso):
                continue
            cands_iso = []
            for ra_f, rb_f, sl_f in blocked_touching_fallbacks:
                peer_r = rb_f if ra_f.ref == rz_iso.ref else (ra_f if rb_f.ref == rz_iso.ref else None)
                if peer_r is None:
                    continue
                is_hall_p = 2 if any(k in peer_r.name for k in ("ホール", "廊下", "階段")) else (1 if "洗面" in peer_r.name else 0)
                cands_iso.append((is_hall_p, sl_f, peer_r))
            if cands_iso:
                cands_iso.sort(key=lambda x: (x[0], x[1]), reverse=True)
                best_peer = cands_iso[0][2]
                np_best = room_no_by_ref[best_peer.ref]
                key_iso = (min(n_iso, np_best), max(n_iso, np_best))
                if key_iso not in seen_pair_ops:
                    seen_pair_ops.add(key_iso)
                    room_coupled_peers.setdefault(n_iso, set()).add(np_best)
                    room_coupled_peers.setdefault(np_best, set()).add(n_iso)
                    target_list = inter_1f if is_r1_sid else inter_2f
                    target_list.append({"from": n_iso, "to": np_best, "h_type": "h50", "h_count": 1, "uc_count": 1})

    if r1_rooms and ldk_room.ref in room_no_by_ref and stair_or_hall_1f.ref in room_no_by_ref:
        n_ldk = room_no_by_ref[ldk_room.ref]
        n_hall = room_no_by_ref[stair_or_hall_1f.ref]
        if n_ldk != n_hall:
            kh = (min(n_ldk, n_hall), max(n_ldk, n_hall))
            if kh not in seen_pair_ops:
                seen_pair_ops.add(kh)
                inter_1f.append({"from": n_ldk, "to": n_hall, "h_type": "h50", "h_count": 1, "uc_count": 1})

    # Vertical 1F <-> 2F links (stairs & void)
    for vl in (asm.get("verticalLinks") or []) if isinstance(asm, dict) else []:
        vk = vl.get("kind")
        if vk not in ("stair", "void"):
            continue
        low_refs = [rf for rf in (vl.get("lowerRooms") or []) if rf in room_no_by_ref]
        high_refs = [rf for rf in (vl.get("upperRooms") or []) if rf in room_no_by_ref]
        n_low = room_no_by_ref[low_refs[0]] if low_refs else room_no_by_ref[stair_or_hall_1f.ref]
        n_high = room_no_by_ref[high_refs[0]] if high_refs else room_no_by_ref[exhaust_room.ref]
        ov_a = max(0.8, float(vl.get("overlapAreaM2", 1.8)))
        if n_low == n_high:
            continue
        if vk == "stair":
            other_ops.append({"name": "階段開口", "from": n_low, "to": n_high, "alpha_a": round(ov_a * 0.7, 4), "z": fl2_m})
        else:
            other_ops.append({"name": "吹抜(上)", "from": n_low, "to": n_high, "alpha_a": round(ov_a * 0.275, 4), "z": round(fl2_m + 0.4, 2)})
            other_ops.append({"name": "吹抜(下)", "from": n_low, "to": n_high, "alpha_a": round(ov_a * 0.275, 4), "z": round(fl2_m - 0.4, 2)})
    if has_2f and not any(o["name"].startswith(("階段", "吹抜")) for o in other_ops):
        n_st_lo = room_no_by_ref[stair_or_hall_1f.ref]
        n_st_hi = room_no_by_ref[exhaust_room.ref]
        if n_st_lo != n_st_hi:
            other_ops.append({
                "name": "階段開口",
                "from": n_st_lo,
                "to": n_st_hi,
                "alpha_a": 1.4,
                "z": fl2_m,
            })

    # --- 5. Initial 1F Grilles & 2F ふかし壁/PS Chases ---
    def _warm_block_under_pt(pt_xy: list[float] | tuple[float, float] | None, fallback_bb: list[float]) -> int:
        if pt_xy and len(pt_xy) >= 2:
            px_c, py_c = float(pt_xy[0]), float(pt_xy[1])
            best_wb = min(
                warm_blocks,
                key=lambda b: math.hypot(
                    max(0.0, float(b["bbox"][0]) - px_c, px_c - float(b["bbox"][2])),
                    max(0.0, float(b["bbox"][1]) - py_c, py_c - float(b["bbox"][3])),
                ),
            )
            return int(best_wb["no"])
        best_b = max(warm_blocks, key=lambda b: _bbox_overlap_m2(b["bbox"], fallback_bb))
        return int(best_b["no"])

    outdoor_c = float(uval.get("winterOutdoorC", -10.0))
    grille_state: dict[int, int] = {}  # room_no -> index in GRILLE_LADDER
    floor_grilles_spec: list[dict[str, Any]] = []
    det_g1 = list((st1_meta.get("detectedGrilles") if isinstance(st1_meta, dict) else None) or [])
    rg_pts_1f = [it for it in (cad_hints.get("returnPts") or []) if isinstance(it, dict) and it.get("xy")] if isinstance(cad_hints, dict) else []
    rg_anchor_xy = (float(rg_pts_1f[0]["xy"][0]), float(rg_pts_1f[0]["xy"][1])) if rg_pts_1f else None

    if len(det_g1) >= 2:
        # Honor actual vector red floor grilles extracted directly from the designer's drawing!
        grouped_det: dict[tuple[int, str], dict[str, Any]] = {}
        for dg in det_g1:
            dat = dg.get("at") or []
            if len(dat) < 2:
                continue
            gx, gy = float(dat[0]), float(dat[1])
            if rg_anchor_xy and has_2f and math.hypot(gx - rg_anchor_xy[0], gy - rg_anchor_xy[1]) < 900.0:
                continue
            mdl_raw = str(dg.get("model") or "YV-15079").lower()
            gtype_d = "yv-7560" if "7560" in mdl_raw else "yv-15079"
            # Assign to containing/nearest eligible 1F room
            cand_r1 = [
                rz for rz in r1_rooms
                if not any(k in rz.name for k in EXCLUDED_GRILLE_KW)
                and rz.name not in ("浴室", "UB")
            ] or list(r1_rooms)

            def _dg_dist(rz_c: RoomZone) -> float:
                bb_c = rz_c.bbox_mm
                dx_c = max(0.0, bb_c[0] - gx, gx - bb_c[2])
                dy_c = max(0.0, bb_c[1] - gy, gy - bb_c[3])
                return math.hypot(dx_c, dy_c) + (600.0 if (has_2f and rz_c.ref == stair_or_hall_1f.ref) else 0.0)

            rz_hit = min(cand_r1, key=_dg_dist)
            if has_2f and rz_hit.ref == stair_or_hall_1f.ref and _dg_dist(rz_hit) > 150.0:
                continue
            rno_d = room_no_by_ref[rz_hit.ref]
            from_b_d = _warm_block_under_pt((gx, gy), rz_hit.bbox_mm)
            k_g = (from_b_d, rno_d, gtype_d)
            if k_g not in grouped_det:
                grouped_det[k_g] = {
                    "from": from_b_d,
                    "to": rno_d,
                    "type": gtype_d,
                    "count": 0,
                    "room_ref": rz_hit.ref,
                    "room_no": rno_d,
                }
            grouped_det[k_g]["count"] += 1

        for (_, _, gtype_d), entry_d in grouped_det.items():
            cnt_d = int(entry_d["count"])
            rno_d = int(entry_d["to"])
            floor_grilles_spec.append(entry_d)
            if gtype_d == "yv-7560":
                grille_state.setdefault(rno_d, 0)
            elif cnt_d >= 3:
                grille_state[rno_d] = max(grille_state.get(rno_d, 0), 3)
            elif cnt_d == 2:
                grille_state[rno_d] = max(grille_state.get(rno_d, 0), 2)
            else:
                grille_state[rno_d] = max(grille_state.get(rno_d, 0), 1)

    if not floor_grilles_spec:
        _STORAGE_NO_GRILLE = ("食品庫", "パントリー", "納戸", "収納", "物入", "クローゼット")
        for rz in r1_rooms:
            if (
                rz.zone_kind in ("bath", "stair")
                or rz.name in ("浴室", "UB")
                or any(k in rz.name for k in EXCLUDED_GRILLE_KW)
                or any(k in rz.name for k in _STORAGE_NO_GRILLE)
                or (has_2f and (rz.ref == stair_or_hall_1f.ref or any(k in rz.name for k in ("ホール", "廊下"))))
                or rz.overhang_m2 >= rz.area_m2 * 0.65
                or rz.area_m2 < 1.2
            ):
                continue
            rno = room_no_by_ref[rz.ref]
            if "浴室" in rz.name and any(k in rz.name for k in ("UT", "洗面", "脱衣", "ユーティリティ")):
                g_idx = 0  # Cap merged 浴室・UT wet-room supply grille to YV-7560 × 1
            else:
                g_idx = _pick_initial_grille_idx(rz, outdoor_c)
            grille_state[rno] = g_idx
            gtype, cnt, _, _ = GRILLE_LADDER[g_idx]
            split_ldk_done = False
            if hg is not None and rz.ref == ldk_room.ref and g_idx >= 2:
                ldk_ovs = sorted(
                    [(bno, ov_a) for bno, ov_a in (ov_by_1f.get(rz.ref) or []) if bno != 1],
                    key=lambda x: -x[1],
                )
                ov_hs = next((ov_a for bno, ov_a in ldk_ovs if bno == 2), 0.0)
                alt_b = next(((bno, ov_a) for bno, ov_a in ldk_ovs if bno != 2 and ov_a >= 6.0), None)
                if ov_hs >= 3.0 and alt_b is not None:
                    if cnt >= 2:
                        floor_grilles_spec.append({
                            "from": 2,
                            "to": rno,
                            "type": gtype,
                            "count": 1,
                            "room_ref": rz.ref,
                            "room_no": rno,
                        })
                        floor_grilles_spec.append({
                            "from": int(alt_b[0]),
                            "to": rno,
                            "type": gtype,
                            "count": cnt - 1,
                            "room_ref": rz.ref,
                            "room_no": rno,
                        })
                    else:
                        floor_grilles_spec.append({
                            "from": 2,
                            "to": rno,
                            "type": "yv-15079",
                            "count": 1,
                            "room_ref": rz.ref,
                            "room_no": rno,
                        })
                        floor_grilles_spec.append({
                            "from": int(alt_b[0]),
                            "to": rno,
                            "type": "yv-15079",
                            "count": 1,
                            "room_ref": rz.ref,
                            "room_no": rno,
                        })
                    split_ldk_done = True
            if not split_ldk_done:
                floor_grilles_spec.append({
                    "from": warm_block_for_1f[rz.ref],
                    "to": rno,
                    "type": gtype,
                    "count": cnt,
                    "room_ref": rz.ref,
                    "room_no": rno,
                })

    # Detect explicit `BAQOOL範囲対象外` / `外気に接する床` 2F rooms from yellow PDF zones or room flags
    excl_2f_bbs = list((st2_meta.get("baqoolExcludedBboxes") if isinstance(st2_meta, dict) else None) or [])
    flagged_2f_refs: set[str] = set()
    if isinstance(st2_meta, dict):
        for rr_2 in list(st2_meta.get("consolidatedRooms") or []) + list(st2_meta.get("rooms") or []):
            if rr_2.get("baqoolOutOfScope"):
                flagged_2f_refs.add(str(rr_2.get("ref") or ""))
    out_of_scope_2f_refs: set[str] = set()
    manual_excluded_2f: list[dict[str, Any]] = []
    for r2_chk in r2_rooms:
        cx2, cy2 = r2_chk.centroid_mm
        in_yellow = any(
            float(yb[0]) - 80.0 <= cx2 <= float(yb[2]) + 80.0 and float(yb[1]) - 80.0 <= cy2 <= float(yb[3]) + 80.0
            for yb in excl_2f_bbs
        )
        orig2 = getattr(r2_chk, "origin_ref", "") or r2_chk.ref
        if in_yellow or (r2_chk.ref in flagged_2f_refs) or (orig2 in flagged_2f_refs):
            out_of_scope_2f_refs.add(r2_chk.ref)

    cad_chases_all: list[dict[str, Any]] = [
        ch for st in stories for ch in (st.get("chases") or [])
    ]
    ducts_spec: list[dict[str, Any]] = []
    chase_audit: list[dict[str, Any]] = []
    hab_2f_nos = {room_no_by_ref[r.ref] for r in r2_rooms if r.zone_kind == "habitable"}
    open_2f_peers: dict[int, set[int]] = {}
    for db in doorless_bounds:
        da, db_n = int(db["from"]), int(db["to"])
        open_2f_peers.setdefault(da, set()).add(db_n)
        open_2f_peers.setdefault(db_n, set()).add(da)

    hab_2f_cnt = len(hab_2f_nos)
    claimed_cad_chase_pts: list[tuple[float, float]] = []
    # Pass 1: Habitable 2F rooms; Pass 2: Non-habitable 2F rooms (e.g. WIC, 納戸) that have an UNCLAIMED explicit 1F chase directly beneath them!
    ordered_r2_for_chases = [r for r in r2_rooms if r.zone_kind == "habitable"] + [
        r for r in r2_rooms
        if r.zone_kind != "habitable" and not any(k in r.name or k in r.name.upper() for k in ("階段", "ホール", "廊下", "浴室", "UB", "トイレ", "WC"))
    ]
    for r2 in ordered_r2_for_chases:
        r2_no = room_no_by_ref[r2.ref]
        if r2.ref in out_of_scope_2f_refs:
            r1_below = (
                max(r1_rooms, key=lambda r1: (_bbox_overlap_m2(r2.bbox_mm, r1.bbox_mm), -_dist(r1.centroid_mm, r2.centroid_mm)))
                if r1_rooms
                else None
            )
            if r1_below is not None:
                n_1f_b = room_no_by_ref[r1_below.ref]
                other_ops.append({
                    "name": f"天井通気ガラリ({r2.name})",
                    "from": n_1f_b,
                    "to": r2_no,
                    "alpha_a": 0.0086,
                    "z": fl2_m,
                })
            manual_excluded_2f.append({
                "roomRef": r2.ref,
                "roomNo": r2_no,
                "roomName": r2.name,
                "story": r2.story,
                "kind": "baqool_out_of_scope_yellow",
                "reason": "図面明記: 外気に接する床・1Fふかし壁不可 (天井通気ガラリ/BAQOOL対象外)",
            })
            continue
        if r2.zone_kind == "habitable":
            # Only skip a tiny (<3m2) 2F study/den if it already shares a doorless open boundary with another 2F habitable room
            if r2.area_m2 < 3.0 and hab_2f_cnt >= 2 and bool(open_2f_peers.get(r2_no, set()) & (hab_2f_nos - {r2_no})):
                continue
            avail_cad = [
                ch for ch in cad_chases_all
                if not any(math.hypot(float((ch.get("at") or [0, 0])[0]) - px, float((ch.get("at") or [0, 0])[1]) - py) <= 250.0 for px, py in claimed_cad_chase_pts)
            ]
            cand = _rank_chase_candidates_for_2f_room(r2, r1_rooms, avail_cad or cad_chases_all)
            g_type_2f = "yv-15079"
        else:
            # Non-habitable 2F room (e.g. WIC): connect ONLY if an unclaimed explicit CAD chase sits directly underneath `r2.bbox_mm`!
            bb2 = r2.bbox_mm
            direct_cad = [
                ch for ch in cad_chases_all
                if (
                    bb2[0] - 240.0 <= float((ch.get("at") or [0, 0])[0]) <= bb2[2] + 240.0
                    and bb2[1] - 240.0 <= float((ch.get("at") or [0, 0])[1]) <= bb2[3] + 240.0
                    and not any(math.hypot(float((ch.get("at") or [0, 0])[0]) - px, float((ch.get("at") or [0, 0])[1]) - py) <= 250.0 for px, py in claimed_cad_chase_pts)
                )
            ]
            if not direct_cad:
                continue
            cand = _rank_chase_candidates_for_2f_room(r2, r1_rooms, direct_cad)
            g_type_2f = "yv-7560"

        if cand.get("source") == "cad_extracted" and cand.get("at"):
            claimed_cad_chase_pts.append((float(cand["at"][0]), float(cand["at"][1])))
        src_b = (
            warm_block_for_1f.get(cand["r1_room_ref"], 2)
            if cand.get("r1_room_ref")
            else _warm_block_under_pt(cand.get("at"), r2.bbox_mm)
        )
        throat_warning = (
            "外壁面ふかし壁は内断熱t50干渉によりD105→有効45mmとなる恐れあり。D120(有効60mm以上)を推奨(PPTX Slide 74)"
            if (cand["touches_exterior"] and float(cand["depth_mm"]) < 120.0)
            else None
        )
        ducts_spec.append({
            "from": src_b,
            "to": r2_no,
            "duct_code": cand["duct_code"],
            "net_area_m2": cand["net_area_m2"],
            "fukashi_width_m": cand["width_mm"] / 1000.0,
            "fukashi_depth_m": cand["depth_mm"] / 1000.0,
            "stud_count": cand["stud_count"],
            "pipe_deduction_m2": cand["pipe_deduction_m2"],
            "grille_type": g_type_2f,
            "loss_factor": cand["loss_factor"],
            "room_ref": r2.ref,
            "room_name": r2.name,
            "hidden_zone": cand["hidden_zone"],
            "straight_vertical": cand["straight_vertical"],
            "source": cand["source"],
            "at": cand["at"],
        })
        chase_audit.append({
            "toRoomRef": r2.ref,
            "toRoomName": r2.name,
            "source": cand["source"],
            "kind": cand["kind"],
            "ductCode": cand["duct_code"],
            "widthMm": cand["width_mm"],
            "depthMm": cand["depth_mm"],
            "studCount": cand["stud_count"],
            "pipeDeductionM2": cand["pipe_deduction_m2"],
            "netAreaM2": cand["net_area_m2"],
            "pass008": cand["pass008"],
            "hiddenZone": cand["hidden_zone"],
            "straightVertical": cand["straight_vertical"],
            "lossFactor": cand["loss_factor"],
            "touchesExterior": cand["touches_exterior"],
            "throatWarning": throat_warning,
            "at": cand["at"],
        })

    # Return openings (closed loop -> Room 1 給気室)
    # 2F: リタンガラリ 600角 (1,800cm²) + 階段1〜4段蹴込オープン (>= 1,500cm²)
    return_room_1f = stair_or_hall_1f
    if has_2f and crawl_blocks and crawl_blocks[0].get("bbox"):
        sup_bb = crawl_blocks[0]["bbox"]
        ret_cands = [
            r for r in r1_rooms
            if r.zone_kind == "stair" or any(k in r.name for k in ("階段", "ホール", "廊下"))
        ] or [stair_or_hall_1f]

        def _ret_dist(rm_c: RoomZone) -> float:
            hg_rc = hashira_room_geom.get(rm_c.ref)
            rb_c = (hg_rc.get("bbox") if (hg_rc and hg_rc.get("bbox")) else rm_c.bbox_mm)
            dx_c = max(0.0, float(sup_bb[0]) - float(rb_c[2]), float(rb_c[0]) - float(sup_bb[2]))
            dy_c = max(0.0, float(sup_bb[1]) - float(rb_c[3]), float(rb_c[1]) - float(sup_bb[3]))
            return math.hypot(dx_c, dy_c)

        min_ret_d = min(_ret_dist(rc) for rc in ret_cands)
        close_ret = [rc for rc in ret_cands if _ret_dist(rc) <= min_ret_d + 150.0]
        return_room_1f = min(
            close_ret,
            key=lambda rc: (0 if (rc.zone_kind == "stair" or "階段" in rc.name) else 1, _ret_dist(rc)),
        )

    return_openings_spec = (
        [
            {
                "kind": "floor_grille",
                "name": "リタンガラリ600角",
                "from": 1,
                "to": room_no_by_ref[return_room_1f.ref],
                "width": 0.60,
                "height": 0.60,
                "opening_ratio": 0.5,
                "eff_ratio": 0.7,
                "z": fl1_m,
            },
            {
                "kind": "stair_risers",
                "from": 1,
                "to": room_no_by_ref[return_room_1f.ref],
                "width": stair_w_m,
                "height": 0.10,
                "opening_ratio": 0.5,
                "eff_ratio": 0.7,
                "heights_m": return_heights[:4],
            },
        ]
        if has_2f
        else [
            {
                "kind": "floor_grille",
                "name": "リタンガラリ(300×1200)",
                "from": 1,
                "to": room_no_by_ref[ldk_room.ref],
                "width": 1.2,
                "height": 0.30,
                "opening_ratio": 0.5,
                "eff_ratio": 0.6,
                "z": fl1_m,
            }
        ]
    )

    # Ensure every indoor room is connected to the main outdoor-anchored airflow graph with >= 2 distinct-Z paths
    rz_by_no = {room_no_by_ref[rz.ref]: rz for rz in all_rooms}
    ex_no = room_no_by_ref[exhaust_room.ref]

    def _degree_and_reach() -> tuple[dict[int, int], set[int]]:
        adj: dict[int, list[int]] = {int(r["no"]): [] for r in rooms_spec}
        deg: dict[int, int] = {int(r["no"]): 0 for r in rooms_spec}
        def _add(a: int, b: int, weight: int = 1) -> None:
            if a in adj and b in adj and a != b:
                adj[a].append(b)
                adj[b].append(a)
                deg[a] += weight
                deg[b] += weight
        _add(int(sup_room_op["from"]), int(sup_room_op["to"]), 2)
        for fo in fnd_openings_spec:
            _add(int(fo["from"]), int(fo["to"]), 1 if fo.get("top_only") else 2)
        for fg in floor_grilles_spec:
            _add(int(fg["from"]), int(fg["to"]), 1)
        for d in ducts_spec:
            _add(int(d["from"]), int(d["to"]), 1)
        for it in inter_1f + inter_2f:
            _add(int(it["from"]), int(it["to"]), 2)
        for db in doorless_bounds:
            _add(int(db["from"]), int(db["to"]), 4)
        for oo in other_ops:
            _add(int(oo["from"]), int(oo["to"]), 1)
        for ro in return_openings_spec:
            _add(int(ro["from"]), int(ro["to"]), max(1, len(ro.get("heights_m") or [1])))
        # BFS from outdoor boundary seeds (Room 1 supply + exhaust room)
        seen = {1, ex_no}
        q = [1, ex_no]
        while q:
            cur = q.pop(0)
            for nb in adj.get(cur, []):
                if nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        return deg, seen

    for _ in range(len(rooms_spec) * 2 + 4):
        deg, reach = _degree_and_reach()
        need = sorted(
            [int(r["no"]) for r in rooms_spec if int(r["no"]) not in reach or deg.get(int(r["no"]), 0) < 2],
            key=lambda no: (0 if no not in reach else 1, no),
        )
        if not need:
            break
        progressed = False
        for rno in need:
            if rno <= len(crawl_blocks):
                peers = [b["no"] for b in crawl_blocks if b["no"] not in (1, rno) and (b["no"] in reach or rno not in reach)]
                if not peers:
                    peers = [b["no"] for b in crawl_blocks if b["no"] not in (1, rno)]
                if peers:
                    fnd_openings_spec.append({"from": peers[0], "to": rno, "width": 0.75, "height": 0.2, "ratio": 0.8})
                    progressed = True
                    break
            rz = rz_by_no.get(rno)
            if rz:
                if rno not in reach:
                    same_story_reach = [
                        other for other in all_rooms
                        if other.story == rz.story and room_no_by_ref[other.ref] != rno and room_no_by_ref[other.ref] in reach
                    ]
                    any_reach = [
                        other for other in all_rooms
                        if room_no_by_ref[other.ref] != rno and room_no_by_ref[other.ref] in reach
                    ]
                    pool = same_story_reach or any_reach
                    if pool:
                        peer = min(pool, key=lambda o: _dist(o.centroid_mm, rz.centroid_mm))
                        nb_no = room_no_by_ref[peer.ref]
                        if peer.story == rz.story:
                            target_list = inter_1f if rz.ref in r1_refs else inter_2f
                            target_list.append({"from": nb_no, "to": rno, "h_type": "h50", "h_count": 1, "uc_count": 1})
                        else:
                            other_ops.append({"name": f"階段連通({rno})", "from": nb_no, "to": rno, "alpha_a": 0.5, "z": fl2_m})
                    else:
                        wb_no = warm_block_for_1f.get(rz.ref, min(2, len(crawl_blocks)))
                        other_ops.append({"name": f"床下連通({rno})", "from": wb_no, "to": rno, "alpha_a": 0.05, "z": fl1_m})
                    progressed = True
                    break
                else:
                    same_story_peers = [
                        other for other in all_rooms
                        if other.story == rz.story and room_no_by_ref[other.ref] != rno
                    ]
                    any_peers = [
                        other for other in all_rooms
                        if room_no_by_ref[other.ref] != rno
                    ]
                    pool = same_story_peers or any_peers
                    if pool:
                        peer = min(pool, key=lambda o: _dist(o.centroid_mm, rz.centroid_mm))
                        nb_no = room_no_by_ref[peer.ref]
                        if peer.story == rz.story:
                            target_list = inter_1f if rz.ref in r1_refs else inter_2f
                            target_list.append({"from": nb_no, "to": rno, "h_type": "h50", "h_count": 1, "uc_count": 1})
                        else:
                            other_ops.append({"name": f"階段連通({rno})", "from": nb_no, "to": rno, "alpha_a": 0.5, "z": fl2_m})
                    else:
                        wb_no = warm_block_for_1f.get(rz.ref, min(2, len(crawl_blocks)))
                        other_ops.append({"name": f"床下連通({rno})", "from": wb_no, "to": rno, "alpha_a": 0.02, "z": fl1_m})
                    progressed = True
                    break
        if not progressed:
            break

    # Guarantee every interior-door-connected pair has a partition heat pair and no 1F/2F block is thermally orphaned
    story_by_no = {room_no_by_ref[rz.ref]: rz.story for rz in all_rooms}
    same_floor_heat_cnt: dict[int, int] = {room_no_by_ref[rz.ref]: 0 for rz in all_rooms}
    for hp in heat_pairs:
        ha, hb = int(hp["a"]), int(hp["b"])
        if ha in story_by_no and hb in story_by_no and story_by_no[ha] == story_by_no[hb]:
            same_floor_heat_cnt[ha] += 1
            same_floor_heat_cnt[hb] += 1
    for it_d in inter_1f + inter_2f:
        da, db_n = int(it_d["from"]), int(it_d["to"])
        pk = (min(da, db_n), max(da, db_n))
        if da in story_by_no and db_n in story_by_no and story_by_no[da] == story_by_no[db_n] and pk not in seen_heat_pairs:
            seen_heat_pairs.add(pk)
            ch_val = round(rz_by_no[da].ch_m, 2) if da in rz_by_no else 2.4
            heat_pairs.append({"a": pk[0], "b": pk[1], "e": 2.4, "g": ch_val, "u": 2.0})
            same_floor_heat_cnt[da] += 1
            same_floor_heat_cnt[db_n] += 1
    for rz in all_rooms:
        rno = room_no_by_ref[rz.ref]
        if same_floor_heat_cnt.get(rno, 0) > 0:
            continue
        same_story_others = [o for o in all_rooms if o.story == rz.story and o.ref != rz.ref]
        if not same_story_others:
            continue
        peer = min(same_story_others, key=lambda o: _dist(o.centroid_mm, rz.centroid_mm))
        pno = room_no_by_ref[peer.ref]
        pk = (min(rno, pno), max(rno, pno))
        if pk not in seen_heat_pairs:
            seen_heat_pairs.add(pk)
            est_len = round(min(4.5, max(1.8, math.sqrt(max(rz.area_m2, 1.0)))), 2)
            heat_pairs.append({"a": pk[0], "b": pk[1], "e": est_len, "g": round(rz.ch_m, 2), "u": 2.0})
            same_floor_heat_cnt[rno] += 1
            same_floor_heat_cnt[pno] += 1

    cond_p = params.get("conditions") if isinstance(params.get("conditions"), dict) else {}
    heat_source_c = float(
        params["heatSourceTempC"]
        if params.get("heatSourceTempC") is not None
        else (
            cond_p["heat_source_temp"]
            if cond_p.get("heat_source_temp") is not None
            else ((uval.get("detectedSpecs") or {}).get("recommended_heat_source_temp") or 30.0)
        )
    )
    grille_filter = bool(
        params["grilleFilter"]
        if params.get("grilleFilter") is not None
        else cond_p.get("grille_filter", False)
    )
    inc_gains = bool(params.get("includeInternalGains", False))
    internal_gains = (
        dict(cond_p["internal_gains"])
        if cond_p.get("internal_gains") is not None
        else (
            {
                str(room_no_by_ref[rz.ref]): (
                    round(min(120.0, max(25.0, rz.area_m2 * 12.0)), 1)
                    if rz.zone_kind == "habitable"
                    else 20.0
                )
                for rz in all_rooms
            }
            if inc_gains
            else {}
        )
    )

    spec: dict[str, Any] = {
        "schema": "baqool-house-spec/2",
        "project_name": str(building_ir.get("fileName") or "sen_sim_v2"),
        "conditions": {
            "outdoor_temp": outdoor_c,
            "heat_source_temp": heat_source_c,
            "internal_gains": internal_gains,
            "grille_filter": grille_filter,
        },
        "u_values": {
            "window_mode": "individual",
            "table": {
                "基礎": round(psi_fnd, 4),
                "土台": round(u_wall * 1.1, 4),
                "外壁": round(u_wall, 4),
                "階間": 0.0,
                "サッシュ": round(u_win_avg, 3),
                "玄関ドア": round(u_door, 3),
                "外気床": round(u_efl, 4),
                "天井": round(u_roof, 4),
            },
        },
        "levels": {
            "has_2f": has_2f,
            "exhaust_tower_m": exhaust_tower_m,
            "fl1_m": fl1_m,
            "fl2_m": fl2_m,
            "inter_1f_m": round(fl1_m + 2.2, 3),
            "inter_2f_m": round(fl2_m + 2.2, 3),
            "return_heights_m": return_heights,
        },
        "rooms": rooms_spec,
        "openings": {
            "supply": {"from": 1, "alpha_a": round(0.0104 * (1.5 if float(uval.get("floorAreaM2") or 0.0) > 132.0 else 1.0), 4)},
            "exhaust": {"from": room_no_by_ref[exhaust_room.ref], "alpha_a": round(0.0111 * (1.5 if float(uval.get("floorAreaM2") or 0.0) > 132.0 else 1.0), 4)},
            "supply_room_opening": sup_room_op,
            "foundation": fnd_openings_spec,
            "floor_grilles": floor_grilles_spec,
            "inter_room_1f": inter_1f,
            "inter_room_2f": inter_2f,
            "ducts": ducts_spec,
            "doorless_boundaries": doorless_bounds,
            "other": other_ops,
            "return_openings": return_openings_spec,
        },
        "heat": {"exterior": heat_ext, "pairs": heat_pairs},
    }

    bz_audit = (
        audit_block_zuke(
            building_ir,
            hg,
            r1_rooms,
            r2_rooms,
            st1_meta,
            st2_meta,
            f1_cells_by_ref=hg.get("f1_cells_by_ref"),
            f2_cells_by_ref=hg.get("f2_cells_by_ref"),
        )
        if hg is not None
        else None
    )
    audit = {
        "foundationAudit": foundation_audit,
        "chaseAudit": chase_audit,
        "roomNoByRef": room_no_by_ref,
        "grilleState": grille_state,
        "crawlspaceBlocks": crawl_blocks,
        "existingCadHints": cad_hints,
        "hashiraRoomGeom": hashira_room_geom,
        "excludedGenkanPolys": (hg["excluded_genkan_polys"] if hg is not None else []),
        "hashiraGrid": ({"xs": hg["xs"], "ys": hg["ys"], "total1FM2": hg["total_1f_grid_area_m2"], "total2FM2": hg["total_2f_grid_area_m2"]} if hg is not None else None),
        "blockZukeAudit": bz_audit,
        "repairsApplied": (hg.get("repairs_applied") or []) if hg is not None else [],
    }
    excluded_2f = apply_physical_chase_constraints(building_ir, model, spec, audit)
    merged_excl_refs = {e.get("roomRef") for e in manual_excluded_2f}
    for ex_a in excluded_2f:
        if ex_a.get("roomRef") not in merged_excl_refs:
            manual_excluded_2f.append(ex_a)
            merged_excl_refs.add(ex_a.get("roomRef"))
    audit["excluded2FChases"] = manual_excluded_2f
    audit["outOfScope2FRefs"] = sorted(out_of_scope_2f_refs | {str(e.get("roomRef")) for e in manual_excluded_2f if e.get("roomRef")})
    return spec, audit


def optimize_baqool_v2(
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    model: BuildingModel,
    params: dict[str, Any] | None = None,
    grilles_xy: dict[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Run coupled BAQOOL solver with automatic grille/ふかし壁 optimization and 2.5D mapping."""
    params = params or {}
    grilles_xy = grilles_xy or {}
    preview = bool(params.get("preview", False) or params.get("preliminary", False) or params.get("provisional", False))
    target_hab = float(params.get("targetHabitableMinC", 20.0 if params.get("preliminary") else 23.0))
    target_nonhab = float(params.get("targetNonHabitableMinC", 18.0 if params.get("preliminary") else 20.0))
    target_spread = float(params.get("targetMaxSpreadC", 3.5))

    spec, audit = build_baqool_spec_from_ir(building_ir, uval, model, params)
    room_no_by_ref: dict[str, int] = audit["roomNoByRef"]
    grille_state: dict[int, int] = audit["grilleState"]
    grille_filter = bool((spec.get("conditions") or {}).get("grille_filter", False))

    opt_log: list[dict[str, Any]] = []
    sim_res: dict[str, Any] = {}
    sim_meta: dict[str, Any] = {}

    oos_2f_refs: set[str] = set(audit.get("outOfScope2FRefs") or [])
    for step in range(1, 9):
        sim_res, sim_meta = solve_house_spec(spec, allow_average_window_u=preview)
        temp_by_no = {int(r["no"]): float(r["temp"]) for r in sim_res["rooms"]}
        hab_vals = [
            temp_by_no[room_no_by_ref[rz.ref]]
            for rz in model.rooms
            if rz.zone_kind == "habitable" and rz.ref not in oos_2f_refs
        ] or [temp_by_no[room_no_by_ref[rz.ref]] for rz in model.rooms if rz.zone_kind == "habitable"]
        nonhab_vals = [
            temp_by_no[room_no_by_ref[rz.ref]]
            for rz in model.rooms
            if rz.zone_kind != "habitable" and rz.zone_kind != "bath"
        ]
        hab_min = min(hab_vals) if hab_vals else 0.0
        hab_max = max(hab_vals) if hab_vals else 0.0
        spread = hab_max - hab_min
        nonhab_min = min(nonhab_vals) if nonhab_vals else hab_min

        opt_log.append({
            "step": step,
            "habitableMinC": round(hab_min, 2),
            "habitableSpreadC": round(spread, 2),
            "nonHabitableMinC": round(nonhab_min, 2),
            "heatingLoadW": sim_res["heatingLoad"],
            "action": "evaluated",
        })

        if hab_min >= target_hab and spread <= target_spread and nonhab_min >= target_nonhab:
            opt_log[-1]["action"] = "target_met"
            break

        # Upgrade coldest 1F room grille or coldest 2F chase (avoiding non-habitable oversizing & backflow grilles)
        upgraded = False
        # Detect rooms whose 1F floor grille currently flows backward (downward into crawlspace)
        backflow_1f: set[int] = set()
        for fl_o in sim_res.get("openings") or []:
            if "床ガラリ" in str(fl_o.get("name", "")) and float(fl_o.get("m3h", 0.0)) > 1.0:
                if int(fl_o.get("from", 0)) > len(audit["crawlspaceBlocks"]) and int(fl_o.get("to", 0)) <= len(audit["crawlspaceBlocks"]):
                    backflow_1f.add(int(fl_o["from"]))

        # If spread is excessive because a hot room directly above ② 熱源室 short-circuits warm air, throttle it first
        if spread > target_spread:
            hot_hab_1f = sorted(
                [rz for rz in model.rooms if rz.story == "1F" and rz.zone_kind == "habitable" and room_no_by_ref[rz.ref] in grille_state],
                key=lambda rz: -temp_by_no.get(room_no_by_ref[rz.ref], 0.0),
            )
            if hot_hab_1f:
                h_rz = hot_hab_1f[0]
                h_no = room_no_by_ref[h_rz.ref]
                if temp_by_no.get(h_no, 0.0) >= hab_min + target_spread and grille_state[h_no] >= 2:
                    nxt = grille_state[h_no] - 1
                    grille_state[h_no] = nxt
                    gtype, cnt, label, _ = GRILLE_LADDER[nxt]
                    for fg in spec["openings"]["floor_grilles"]:
                        if fg["room_no"] == h_no:
                            fg["type"] = gtype
                            fg["count"] = cnt
                    opt_log[-1]["action"] = f"balance_throttle_hot_1f:{h_rz.name}->{label}"
                    upgraded = True

        cold_rooms = sorted(
            [rz for rz in model.rooms if rz.zone_kind != "bath" and "玄関" not in rz.name],
            key=lambda rz: temp_by_no.get(room_no_by_ref[rz.ref], 99.0),
        )
        for rz in cold_rooms:
            if upgraded:
                break
            rno = room_no_by_ref[rz.ref]
            t_cur = temp_by_no.get(rno, 25.0)
            req = target_hab if rz.zone_kind == "habitable" else target_nonhab
            if t_cur >= req and spread <= target_spread:
                continue
            if rz.story == "1F" and rno in grille_state:
                if rno in backflow_1f:
                    # Do not enlarge a grille currently draining room air downward into the crawlspace
                    continue
                cur_idx = grille_state[rno]
                if "トイレ" in rz.name or "WC" in rz.name.upper() or rz.area_m2 < 2.5:
                    max_idx = 0
                elif rz.zone_kind != "habitable":
                    max_idx = 1  # Keep utility / UT / corridor grilles <= YV-15079 so they never starve bedrooms
                else:
                    max_idx = 2 if rz.area_m2 < 6.0 else (4 if rz.area_m2 < 18.0 else len(GRILLE_LADDER) - 1)
                if cur_idx < max_idx:
                    nxt = cur_idx + 1
                    grille_state[rno] = nxt
                    gtype, cnt, label, _ = GRILLE_LADDER[nxt]
                    for fg in spec["openings"]["floor_grilles"]:
                        if fg["room_no"] == rno:
                            fg["type"] = gtype
                            fg["count"] = cnt
                    opt_log[-1]["action"] = f"upgrade_1f_grille:{rz.name}->{label}"
                    upgraded = True
                    break
            elif rz.story != "1F":
                for d in spec["openings"]["ducts"]:
                    if int(d["to"]) == rno and float(d.get("net_area_m2", 0.08)) < 0.145:
                        d["net_area_m2"] = round(min(0.15, float(d.get("net_area_m2", 0.09)) + 0.03), 4)
                        d["grille_type"] = "yv-15079"
                        opt_log[-1]["action"] = f"widen_2f_chase:{rz.name}->A_net={d['net_area_m2']}"
                        upgraded = True
                        break
                if upgraded:
                    break
        if not upgraded:
            opt_log[-1]["action"] = "layout_saturated"
            break

    # Honest cold-climate Floor AC capacity extraction & outdoor-temp derating clamp (`定格暖房能力6.0kW` etc.)
    t_out_eval = float((spec.get("conditions") or {}).get("outdoor_temp", -5.0))
    is_radiator = str(params.get("heatSource") or (uval.get("detectedSpecs") or {}).get("heating_source") or "").lower() in ("floor_radiator", "radiator", "ufn")
    rated_heat_kw: float | None = float(params["heatingRatedKw"]) if params.get("heatingRatedKw") is not None else None
    if rated_heat_kw is None and not is_radiator:
        for tx_o in (building_ir.get("texts") or []):
            ts_o = str(tx_o.get("text") or "")
            if "暖房" in ts_o or "床下" in ts_o:
                m_hk = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*k\s*w", ts_o, re.IGNORECASE)
                if m_hk:
                    v_hk = float(m_hk.group(1))
                    if 2.2 <= v_hk <= 14.0:
                        rated_heat_kw = v_hk
                        break
        if rated_heat_kw is None:
            rated_heat_kw = 6.0

    # Cold-climate heat pump continuous sensible factor (defrost duty cycle + low-ambient derating)
    derate_factor = 1.0 if is_radiator else min(1.0, max(0.58, 0.92 + 0.014 * t_out_eval))
    cap_w = params.get("heatingCapacityW")
    if cap_w is None and rated_heat_kw is not None and not is_radiator:
        cap_w = round(rated_heat_kw * 1000.0 * derate_factor, 1)

    raw_load_w = float(sim_res.get("heatingLoad", 0.0))
    cap_clamped = False
    if cap_w is not None and raw_load_w > float(cap_w):
        cap_f = float(cap_w)
        cap_clamped = True
        base_gains = dict((spec.get("conditions") or {}).get("internal_gains") or {})
        base_gains["2"] = cap_f
        sim_res, sim_meta = solve_house_spec(
            spec,
            {"heat_source_temp": 0.0, "internal_gains": base_gains},
            allow_average_window_u=preview,
        )
        sim_res["heatingLoad"] = round(cap_f, 1)

    heating_capacity_audit = {
        "heatSourceKind": "floor_radiator" if is_radiator else "cold_climate_floor_ac",
        "ratedHeatingKw": rated_heat_kw,
        "outdoorDerateFactor": round(derate_factor, 3),
        "effectiveMaxCapacityW": round(float(cap_w), 1) if cap_w is not None else None,
        "requiredLoadW": round(raw_load_w, 1),
        "actualOutputW": round(float(sim_res.get("heatingLoad", 0.0)), 1),
        "utilizationPct": round(float(sim_res.get("heatingLoad", 0.0)) / max(float(cap_w or 1.0), 1.0) * 100.0, 1) if cap_w else None,
        "capacityClamped": cap_clamped,
    }

    # 2F Vertical Duct Downward Backflow Self-Healing (run FIRST so 2F re-routing
    # finishes before 1F floor-grille backflow healing stabilizes crawlspace pressures):
    # Prune backflowing non-habitable chases or re-route habitable chases to a higher-pressure warm bay (e.g. ② 熱源室).
    n_crawl = len(audit.get("crawlspaceBlocks") or [])
    r2_hab_nos = {room_no_by_ref[rz.ref] for rz in model.rooms if rz.story != "1F" and rz.zone_kind == "habitable"}
    for _dbf_pass in range(3):
        ducts_cur = list((spec.get("openings") or {}).get("ducts") or [])
        if not ducts_cur:
            break
        bf_ducts: dict[tuple[int, int], float] = {}
        for fl_bf in sim_res.get("openings") or []:
            if "風道" in str(fl_bf.get("name", "")) and float(fl_bf.get("m3h", 0.0)) > 1.0:
                s_bf, d_bf = int(fl_bf.get("from", 0)), int(fl_bf.get("to", 0))
                if s_bf > n_crawl and 1 <= d_bf <= n_crawl:
                    bf_ducts[(s_bf, d_bf)] = max(bf_ducts.get((s_bf, d_bf), 0.0), float(fl_bf["m3h"]))
        if not bf_ducts:
            break
        kept_ducts_bf: list[dict[str, Any]] = []
        changed_dbf = False
        temp_now = {int(r["no"]): float(r["temp"]) for r in sim_res.get("rooms") or []}
        warm_bay_order = sorted(
            [int(b["no"]) for b in (audit.get("crawlspaceBlocks") or []) if int(b["no"]) >= 2],
            key=lambda bno: (0 if bno == 2 else 1, -temp_now.get(bno, 0.0)),
        )
        for d_c in ducts_cur:
            u_b, v_r = int(d_c.get("from", 0)), int(d_c.get("to", 0))
            if (v_r, u_b) in bf_ducts:
                if v_r not in r2_hab_nos:
                    changed_dbf = True
                    continue
                alt_b = next((bno for bno in warm_bay_order if bno != u_b), None)
                if alt_b is not None:
                    d_c["from"] = alt_b
                    changed_dbf = True
            kept_ducts_bf.append(d_c)
        if not changed_dbf:
            break
        spec["openings"]["ducts"] = kept_ducts_bf
        override_dbf = {"heat_source_temp": 0.0, "internal_gains": {**dict((spec.get("conditions") or {}).get("internal_gains") or {}), "2": float(cap_w)}} if cap_clamped and cap_w is not None else None
        sim_res, sim_meta = solve_house_spec(spec, override_dbf, allow_average_window_u=preview)
        if cap_clamped and cap_w is not None:
            sim_res["heatingLoad"] = round(float(cap_w), 1)
        heating_capacity_audit["actualOutputW"] = round(float(sim_res.get("heatingLoad", 0.0)), 1)

    # Balance starved 2F habitable chases (e.g. a room overlapping ② 熱源室 stranded on a cooler secondary bay with <15 m³/h)
    temp_2f_now = {int(r["no"]): float(r["temp"]) for r in sim_res.get("rooms") or []}
    duct_flow_now = {
        (int(o.get("from", 0)), int(o.get("to", 0))): float(o.get("m3h", 0.0))
        for o in (sim_res.get("openings") or [])
        if "風道" in str(o.get("name", ""))
    }
    hs_bb = next((b.get("bbox") for b in (audit.get("crawlspaceBlocks") or []) if int(b.get("no", 0)) == 2), None)
    rz_by_no_opt = {room_no_by_ref[rz.ref]: rz for rz in model.rooms}
    starved_fixed = False
    for d_s in spec["openings"]["ducts"]:
        to_n = int(d_s.get("to", 0))
        fr_n = int(d_s.get("from", 0))
        if (
            to_n in r2_hab_nos
            and fr_n != 2
            and temp_2f_now.get(to_n, 25.0) < target_hab
            and duct_flow_now.get((fr_n, to_n), 0.0) < 15.0
        ):
            rz_t = rz_by_no_opt.get(to_n)
            ov_hs_2f = (_bbox_overlap_m2(hs_bb, rz_t.bbox_mm) if (hs_bb and rz_t and rz_t.bbox_mm) else 0.0)
            if ov_hs_2f >= 1.5 or any(int(od.get("from", 0)) == 2 for od in spec["openings"]["ducts"]):
                d_s["from"] = 2
                starved_fixed = True
    if starved_fixed:
        override_sf = {"heat_source_temp": 0.0, "internal_gains": {**dict((spec.get("conditions") or {}).get("internal_gains") or {}), "2": float(cap_w)}} if cap_clamped and cap_w is not None else None
        sim_res, sim_meta = solve_house_spec(spec, override_sf, allow_average_window_u=preview)
        if cap_clamped and cap_w is not None:
            sim_res["heatingLoad"] = round(float(cap_w), 1)
        heating_capacity_audit["actualOutputW"] = round(float(sim_res.get("heatingLoad", 0.0)), 1)

    # Active 1F Floor-Grille Downward Backflow (`逆流`) Self-Healing:
    # Match by `(room_no, crawl_bno)` so a dual-bay room (e.g. LDK on ② and ④) keeps
    # its upward supply from ② while re-routing or pruning ONLY the backflowing bay!
    backflow_pruned_grilles: list[dict[str, Any]] = []
    hp_pair_set = {(min(int(p["a"]), int(p["b"])), max(int(p["a"]), int(p["b"]))) for p in (spec.get("heat") or {}).get("pairs") or []}
    for _bf_pass in range(6):
        fgs_cur = list((spec.get("openings") or {}).get("floor_grilles") or [])
        if len(fgs_cur) <= 1 and not (spec.get("openings") or {}).get("ducts"):
            break
        bf_pairs: dict[tuple[int, int], float] = {}
        for fl_bf in sim_res.get("openings") or []:
            if "床ガラリ" in str(fl_bf.get("name", "")) and float(fl_bf.get("m3h", 0.0)) > 1.0:
                s_bf, d_bf = int(fl_bf.get("from", 0)), int(fl_bf.get("to", 0))
                if s_bf > n_crawl and 1 <= d_bf <= n_crawl:
                    bf_pairs[(s_bf, d_bf)] = max(bf_pairs.get((s_bf, d_bf), 0.0), float(fl_bf["m3h"]))
        if not bf_pairs:
            break
        existing_from_by_room: dict[int, set[int]] = {}
        for fg_e in fgs_cur:
            rn_e = int(fg_e.get("room_no", fg_e.get("to", 0)))
            fb_e = int(fg_e.get("from", 0))
            existing_from_by_room.setdefault(rn_e, set()).add(fb_e)
        kept_fgs: list[dict[str, Any]] = []
        changed_bf = False
        merge_counts_to_2: dict[int, int] = {}
        for fg_c in fgs_cur:
            rno_c = int(fg_c.get("room_no", fg_c.get("to", 0)))
            fb_c = int(fg_c.get("from", 0))
            if (rno_c, fb_c) in bf_pairs:
                if fb_c != 2 and (2, rno_c) in hp_pair_set:
                    if 2 not in existing_from_by_room.get(rno_c, set()):
                        fg_rerouted = dict(fg_c)
                        fg_rerouted["from"] = 2
                        kept_fgs.append(fg_rerouted)
                        existing_from_by_room.setdefault(rno_c, set()).add(2)
                        changed_bf = True
                        continue
                    else:
                        merge_counts_to_2[rno_c] = merge_counts_to_2.get(rno_c, 0) + int(fg_c.get("count", 1))
                        changed_bf = True
                        continue
                if len(kept_fgs) >= 1 or len(fgs_cur) > len(bf_pairs) or bool((spec.get("openings") or {}).get("ducts")):
                    if len(kept_fgs) == 0 and len(fgs_cur) - 1 == 0 and not (spec.get("openings") or {}).get("ducts"):
                        kept_fgs.append(fg_c)
                        continue
                    rm_nm_bf = spec["rooms"][rno_c - 1]["name"] if 1 <= rno_c <= len(spec["rooms"]) else str(rno_c)
                    backflow_pruned_grilles.append({
                        "roomNo": rno_c,
                        "roomRef": fg_c.get("room_ref"),
                        "roomName": rm_nm_bf,
                        "fromBlock": fb_c,
                        "grilleType": fg_c.get("type"),
                        "downwardM3h": round(bf_pairs[(rno_c, fb_c)], 1),
                    })
                    changed_bf = True
                    continue
            kept_fgs.append(fg_c)
        if merge_counts_to_2:
            for fg_m in kept_fgs:
                rn_m = int(fg_m.get("room_no", fg_m.get("to", 0)))
                if int(fg_m.get("from", 0)) == 2 and rn_m in merge_counts_to_2:
                    fg_m["count"] = min(3, int(fg_m.get("count", 1)) + merge_counts_to_2[rn_m])
        if not changed_bf or (not kept_fgs and not (spec.get("openings") or {}).get("ducts")):
            break
        remaining_nos = {int(fg_k.get("room_no", fg_k.get("to", 0))) for fg_k in kept_fgs}
        for rn_drop in list(grille_state.keys()):
            if rn_drop not in remaining_nos:
                grille_state.pop(rn_drop, None)
        spec["openings"]["floor_grilles"] = kept_fgs
        override_bf = {"heat_source_temp": 0.0, "internal_gains": {**dict((spec.get("conditions") or {}).get("internal_gains") or {}), "2": float(cap_w)}} if cap_clamped and cap_w is not None else None
        sim_res, sim_meta = solve_house_spec(spec, override_bf, allow_average_window_u=preview)
        if cap_clamped and cap_w is not None:
            sim_res["heatingLoad"] = round(float(cap_w), 1)
        heating_capacity_audit["actualOutputW"] = round(float(sim_res.get("heatingLoad", 0.0)), 1)

    # Compute heat-source guidance if default 30C cannot satisfy target
    temp_by_no = {int(r["no"]): float(r["temp"]) for r in sim_res["rooms"]}
    hab_vals_fin = [
        temp_by_no[room_no_by_ref[rz.ref]]
        for rz in model.rooms
        if rz.zone_kind == "habitable" and rz.ref not in oos_2f_refs
    ] or [temp_by_no[room_no_by_ref[rz.ref]] for rz in model.rooms if rz.zone_kind == "habitable"]
    hab_min_fin = min(hab_vals_fin) if hab_vals_fin else 0.0
    cur_hs = float((spec.get("conditions") or {}).get("heat_source_temp", 30.0))
    guidance = None
    if hab_min_fin < target_hab and not cap_clamped:
        guidance = solve_required_heat_source_temp(
            spec,
            target_habitable_c=target_hab,
            target_nonhab_c=target_nonhab,
            min_c=cur_hs,
            max_c=38.0,
            allow_average_window_u=preview,
        )

    # Map BAQOOL macro flow/temps into 2.5D subzone comfort model
    inflow_by_no: dict[int, list[tuple[int, float]]] = {}
    for fl in sim_res.get("openings") or []:
        m3h = float(fl.get("m3h") or 0.0)
        dst = int(fl.get("to", 0))
        src = int(fl.get("from", 0))
        if m3h > 0.1 and 1 <= dst <= len(spec["rooms"]):
            inflow_by_no.setdefault(dst, []).append((src, m3h))

    t_out = float(spec["conditions"]["outdoor_temp"])
    uf_temp = temp_by_no.get(2, cur_hs)
    aoa_info = _compute_baqool_age_of_air_and_grille_flows(spec, sim_res, model, room_no_by_ref)
    aoa_by_no = aoa_info["byRoomNo"]
    hg_geom = audit.get("hashiraRoomGeom") or {}
    rooms_out: list[dict[str, Any]] = []
    for rz in model.rooms:
        rno = room_no_by_ref[rz.ref]
        macro_t = temp_by_no.get(rno, 20.0)
        inflows = inflow_by_no.get(rno, [])
        tot_m3h = sum(q for _, q in inflows)
        if tot_m3h > 0.5:
            sup_t = sum(temp_by_no.get(s, macro_t) * q for s, q in inflows) / tot_m3h
        else:
            tot_m3h = 20.0 if rz.story == "1F" else 12.0
            sup_t = uf_temp if rz.story == "1F" else macro_t + 1.0
        gxy = grilles_xy.get(rz.ref, rz.centroid_mm)
        sub = solve_room_subzones(rz, macro_t, t_out, gxy, tot_m3h, sup_t, "heating", model, solar_shading=0.12)
        g_spec_label = None
        if rno in grille_state:
            g_spec_label = GRILLE_LADDER[grille_state[rno]][2]
            if grille_filter:
                g_spec_label += " (フィルター有×0.47)"
        aoa_r = aoa_by_no.get(rno, {"airAgeHours": 2.5, "ventRateAch": 0.40, "supplyUpM3h": 0.0, "returnDownM3h": 0.0})
        hg_r = hg_geom.get(rz.ref) or {}
        poly_use = hg_r.get("polygon") or rz.polygon_mm
        sub_polys_use = hg_r.get("sub_polygons") or rz.sub_polygons_mm
        cent_use = hg_r.get("centroid") or [round(rz.centroid_mm[0], 1), round(rz.centroid_mm[1], 1)]
        rooms_out.append({
            "ref": rz.ref,
            "name": rz.name,
            "story": rz.story,
            "zoneKind": rz.zone_kind,
            "areaM2": round(float(hg_r.get("area_m2") or rz.area_m2), 2),
            "macroTempC": round(macro_t, 2),
            "loadW": 0.0,
            "bbox": hg_r.get("bbox") or rz.bbox_mm,
            "polygon": poly_use,
            "subPolygons": sub_polys_use,
            "centroid": list(cent_use),
            "grilleXy": [round(float(gxy[0]), 1), round(float(gxy[1]), 1)],
            "grilleSpec": g_spec_label,
            **aoa_r,
            **sub,
        })

    hab_macro = [r["macroTempC"] for r in rooms_out if r["zoneKind"] == "habitable" and r["ref"] not in oos_2f_refs] or [r["macroTempC"] for r in rooms_out if r["zoneKind"] == "habitable"]
    hab_core = [r["coreLowerTempC"] for r in rooms_out if r["zoneKind"] == "habitable" and r["ref"] not in oos_2f_refs] or [r["coreLowerTempC"] for r in rooms_out if r["zoneKind"] == "habitable"]
    nonhab_macro = [
        r["macroTempC"] for r in rooms_out if r["zoneKind"] not in ("habitable", "bath") and "玄関" not in r["name"]
    ]
    min_h_c = min(hab_core) if hab_core else 0.0
    max_h_c = max(hab_core) if hab_core else 0.0
    min_h_mac = min(hab_macro) if hab_macro else 0.0
    max_h_mac = max(hab_macro) if hab_macro else 0.0
    min_nh_mac = min(nonhab_macro) if nonhab_macro else min_h_mac

    # Re-index flows using room refs where applicable
    ref_by_no = {v: k for k, v in room_no_by_ref.items()}
    named_flows = []
    for fl in sim_res.get("openings") or []:
        f_no, t_no = int(fl["from"]), int(fl["to"])
        named_flows.append({
            "from": ref_by_no.get(f_no, spec["rooms"][f_no - 1]["name"] if 1 <= f_no <= len(spec["rooms"]) else "屋外"),
            "to": ref_by_no.get(t_no, spec["rooms"][t_no - 1]["name"] if 1 <= t_no <= len(spec["rooms"]) else "屋外"),
            "name": fl["name"],
            "m3h": fl["m3h"],
        })

    return {
        "mode": "heating",
        "engine": "baqool_v2_coupled",
        "outdoorTempC": t_out,
        "heatSourceTempC": cur_hs,
        "underfloorTempC": round(uf_temp, 2),
        "totalLoadW": float(sim_res.get("heatingLoad", 0.0)),
        "habitableMinCoreC": round(min_h_c, 2),
        "habitableMaxCoreC": round(max_h_c, 2),
        "habitableSpreadC": round(max_h_c - min_h_c, 2),
        "habitableMinMacroC": round(min_h_mac, 2),
        "habitableMaxMacroC": round(max_h_mac, 2),
        "habitableSpreadMacroC": round(max_h_mac - min_h_mac, 2),
        "habitableMeanMacroC": round(sum(hab_macro) / len(hab_macro), 2) if hab_macro else 0.0,
        "nonHabitableMinMacroC": round(min_nh_mac, 2),
        "outdoorIntakeM3h": aoa_info["outdoorIntakeM3h"],
        "codeHalfAchM3h": aoa_info["codeHalfAchM3h"],
        "houseVolumeM3": aoa_info["houseVolumeM3"],
        "converged": bool(sim_res.get("converged", True)),
        "rooms": rooms_out,
        "flows": named_flows,
        "baqoolSpec": spec,
        "baqoolRawResult": sim_res,
        "crawlspaceBlocks": audit.get("crawlspaceBlocks") or [],
        "hashiraRoomGeom": audit.get("hashiraRoomGeom") or {},
        "excludedGenkanPolys": audit.get("excludedGenkanPolys") or [],
        "hashiraGrid": audit.get("hashiraGrid"),
        "blockZukeAudit": audit.get("blockZukeAudit"),
        "repairsApplied": audit.get("repairsApplied") or [],
        "globalNoByRef": room_no_by_ref,
        "existingCadHints": audit.get("existingCadHints") or {},
        "excluded2FChases": audit.get("excluded2FChases") or [],
        "outOfScope2FRefs": sorted(oos_2f_refs),
        "backflowPrunedGrilles": backflow_pruned_grilles,
        "ductAudit": sim_meta.get("duct_audit", audit["chaseAudit"]),
        "foundationAudit": audit["foundationAudit"],
        "chaseAudit": audit["chaseAudit"],
        "optimizationLog": opt_log,
        "heatSourceGuidance": guidance,
        "heatingCapacityAudit": heating_capacity_audit,
        "levels": spec.get("levels"),
    }


def _compute_baqool_age_of_air_and_grille_flows(
    spec: dict[str, Any],
    sim_res: dict[str, Any],
    model: BuildingModel,
    room_no_by_ref: dict[str, int],
) -> dict[str, Any]:
    """Solve exact Sandberg (1981) nodal Local Mean Age-of-Air (`τ_i` [h] -> `1/τ_i` [回/h]) & vertical grille flows."""
    from .physics import _solve_linear

    spec_rooms = list(spec.get("rooms") or [])
    base_n = len(spec_rooms)
    chase_n = len(sim_res.get("chaseNodes") or [])
    total_n = max(base_n + chase_n, max((int(r.get("no", 0)) for r in (sim_res.get("rooms") or [])), default=0))
    if total_n <= 0:
        return {"byRoomNo": {}, "outdoorIntakeM3h": 0.0, "codeHalfAchM3h": 0.0, "houseVolumeM3": 0.0}

    vol_by_no: dict[int, float] = {}
    crawl_nos: set[int] = set()
    for idx_s, sr in enumerate(spec_rooms, start=1):
        fl_s = str(sr.get("floor") or "")
        a_s = max(0.5, float(sr.get("area") or 1.0))
        if fl_s in ("B", "床下"):
            crawl_nos.add(idx_s)
            vol_by_no[idx_s] = a_s * 0.50
        else:
            ch_s = float(sr.get("ch") or 2.4)
            vol_by_no[idx_s] = a_s * max(1.8, ch_s)
    for rz in model.rooms:
        rno = room_no_by_ref.get(rz.ref)
        if rno:
            vol_by_no[rno] = max(1.2, float(rz.volume_m3))
    for c_no in range(base_n + 1, total_n + 1):
        crawl_nos.add(c_no)
        vol_by_no[c_no] = 0.25

    q_mat = [[0.0] * (total_n + 1) for _ in range(total_n + 1)]
    out_in = [0.0] * (total_n + 1)
    out_ex = [0.0] * (total_n + 1)
    up_by_no: dict[int, float] = {}
    dn_by_no: dict[int, float] = {}

    for fl in sim_res.get("openings") or []:
        qv = max(0.0, float(fl.get("m3h") or 0.0))
        if qv <= 1e-6:
            continue
        s_no = int(fl.get("from", 0))
        d_no = int(fl.get("to", 0))
        nm_f = str(fl.get("name") or "")
        if s_no == 0 and 1 <= d_no <= total_n:
            out_in[d_no] += qv
        elif d_no == 0 and 1 <= s_no <= total_n:
            out_ex[s_no] += qv
        elif 1 <= s_no <= total_n and 1 <= d_no <= total_n and s_no != d_no:
            q_mat[s_no][d_no] += qv
            is_vert_link = (s_no in crawl_nos) != (d_no in crawl_nos) or any(
                k in nm_f for k in ("床ガラリ", "風道", "リタン")
            )
            if is_vert_link:
                if s_no in crawl_nos and d_no not in crawl_nos:
                    up_by_no[d_no] = up_by_no.get(d_no, 0.0) + qv
                elif d_no in crawl_nos and s_no not in crawl_nos:
                    dn_by_no[s_no] = dn_by_no.get(s_no, 0.0) + qv

    # Sandberg steady-state age-of-air matrix: D_i * tau_i - sum_{j!=i} Q_{j->i} * tau_j = V_i
    # Include airtight envelope natural infiltration baseline (0.05 ACH, C≈0.5 cm²/m²) for numerical stability
    A_sys = [[0.0] * total_n for _ in range(total_n)]
    b_sys = [0.0] * total_n
    for i in range(total_n):
        no_i = i + 1
        vi = vol_by_no.get(no_i, 4.0)
        q_inf = 0.05 * vi
        q_in_tot = out_in[no_i] + q_inf + sum(q_mat[j + 1][no_i] for j in range(total_n) if j != i)
        q_out_tot = out_ex[no_i] + q_inf + sum(q_mat[no_i][k + 1] for k in range(total_n) if k != i)
        A_sys[i][i] = max(q_in_tot, q_out_tot, 0.05)
        for j in range(total_n):
            if j != i and q_mat[j + 1][no_i] > 0.0:
                A_sys[i][j] = -q_mat[j + 1][no_i]
        b_sys[i] = vi

    try:
        tau_vec = _solve_linear(A_sys, b_sys)
    except Exception:
        tau_vec = [2.5] * total_n

    by_no: dict[int, dict[str, float]] = {}
    for i in range(total_n):
        no_i = i + 1
        tau_h = max(0.20, min(20.0, float(tau_vec[i]) if math.isfinite(tau_vec[i]) else 2.5))
        by_no[no_i] = {
            "airAgeHours": round(tau_h, 2),
            "ventRateAch": round(1.0 / tau_h, 2),
            "supplyUpM3h": round(up_by_no.get(no_i, 0.0), 1),
            "returnDownM3h": round(dn_by_no.get(no_i, 0.0), 1),
        }

    house_vol_m3 = sum(max(1.0, float(rz.volume_m3)) for rz in model.rooms if "玄関" not in rz.name or rz.area_m2 > 0)
    outdoor_intake = sum(out_in[1:])
    return {
        "byRoomNo": by_no,
        "outdoorIntakeM3h": round(outdoor_intake, 1),
        "codeHalfAchM3h": round(0.5 * house_vol_m3, 1),
        "houseVolumeM3": round(house_vol_m3, 1),
    }


def run_baqool_block_mode(
    block_bundle: dict[str, Any],
    model: BuildingModel,
    params: dict[str, Any] | None = None,
    grilles_xy: dict[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Solve a Type B extracted BAQOOL ventilation plot faithfully (no silent grille mutation)."""
    params = params or {}
    grilles_xy = grilles_xy or {}
    spec = block_bundle["spec"]
    allow_avg = (spec.get("u_values") or {}).get("window_mode", "average") != "individual" or bool(params.get("preview", False))
    sim_res, sim_meta = solve_house_spec(spec, allow_average_window_u=allow_avg)

    temp_by_no = {int(r["no"]): float(r["temp"]) for r in sim_res["rooms"]}
    inflow_by_no: dict[int, list[tuple[int, float]]] = {}
    for fl in sim_res.get("openings") or []:
        m3h = float(fl.get("m3h") or 0.0)
        dst, src = int(fl.get("to", 0)), int(fl.get("from", 0))
        if m3h > 0.1 and 1 <= dst <= len(spec["rooms"]):
            inflow_by_no.setdefault(dst, []).append((src, m3h))

    t_out = float(spec["conditions"]["outdoor_temp"])
    cur_hs = float(spec["conditions"]["heat_source_temp"])
    uf_temp = temp_by_no.get(2, cur_hs)
    room_no_by_ref = {f"{r['floor']}:block:{r['no']}": int(r["no"]) for r in spec["rooms"] if r["floor"] != "B"}
    aoa_info = _compute_baqool_age_of_air_and_grille_flows(spec, sim_res, model, room_no_by_ref)
    aoa_by_no_b = aoa_info["byRoomNo"]

    rooms_out: list[dict[str, Any]] = []
    for rz in model.rooms:
        rno = room_no_by_ref.get(rz.ref, 0)
        macro_t = temp_by_no.get(rno, 20.0)
        inflows = inflow_by_no.get(rno, [])
        tot_m3h = sum(q for _, q in inflows)
        if tot_m3h > 0.5:
            sup_t = sum(temp_by_no.get(s, macro_t) * q for s, q in inflows) / tot_m3h
        else:
            tot_m3h = 20.0 if rz.story == "1F" else 12.0
            sup_t = uf_temp if rz.story == "1F" else macro_t + 1.0
        gxy = grilles_xy.get(rz.ref, rz.centroid_mm)
        sub = solve_room_subzones(rz, macro_t, t_out, gxy, tot_m3h, sup_t, "heating", model, solar_shading=0.12)
        aoa_rb = aoa_by_no_b.get(rno, {"airAgeHours": 2.5, "ventRateAch": 0.40, "supplyUpM3h": 0.0, "returnDownM3h": 0.0})
        rooms_out.append({
            "ref": rz.ref,
            "name": rz.name,
            "story": rz.story,
            "zoneKind": rz.zone_kind,
            "areaM2": round(rz.area_m2, 2),
            "macroTempC": round(macro_t, 2),
            "loadW": 0.0,
            "bbox": rz.bbox_mm,
            "polygon": rz.polygon_mm,
            "subPolygons": rz.sub_polygons_mm,
            "centroid": [round(rz.centroid_mm[0], 1), round(rz.centroid_mm[1], 1)],
            "grilleXy": [round(float(gxy[0]), 1), round(float(gxy[1]), 1)],
            "grilleSpec": None,
            **aoa_rb,
            **sub,
        })

    hab_macro = [r["macroTempC"] for r in rooms_out if r["zoneKind"] == "habitable"]
    hab_core = [r["coreLowerTempC"] for r in rooms_out if r["zoneKind"] == "habitable"]
    nonhab_macro = [r["macroTempC"] for r in rooms_out if r["zoneKind"] not in ("habitable", "bath") and "玄関" not in r["name"]]
    min_h_c = min(hab_core) if hab_core else 0.0
    max_h_c = max(hab_core) if hab_core else 0.0
    min_h_mac = min(hab_macro) if hab_macro else 0.0
    max_h_mac = max(hab_macro) if hab_macro else 0.0
    min_nh_mac = min(nonhab_macro) if nonhab_macro else min_h_mac

    ref_by_no = {v: k for k, v in room_no_by_ref.items()}
    named_flows = [
        {
            "from": ref_by_no.get(int(fl["from"]), spec["rooms"][int(fl["from"]) - 1]["name"] if 1 <= int(fl["from"]) <= len(spec["rooms"]) else "屋外"),
            "to": ref_by_no.get(int(fl["to"]), spec["rooms"][int(fl["to"]) - 1]["name"] if 1 <= int(fl["to"]) <= len(spec["rooms"]) else "屋外"),
            "name": fl["name"],
            "m3h": fl["m3h"],
        }
        for fl in sim_res.get("openings") or []
    ]

    return {
        "mode": "heating",
        "engine": "baqool_v2_block_plot",
        "blockMeta": block_bundle.get("meta"),
        "outdoorTempC": t_out,
        "heatSourceTempC": cur_hs,
        "underfloorTempC": round(uf_temp, 2),
        "totalLoadW": float(sim_res.get("heatingLoad", 0.0)),
        "habitableMinCoreC": round(min_h_c, 2),
        "habitableMaxCoreC": round(max_h_c, 2),
        "habitableSpreadC": round(max_h_c - min_h_c, 2),
        "habitableMinMacroC": round(min_h_mac, 2),
        "habitableMaxMacroC": round(max_h_mac, 2),
        "habitableSpreadMacroC": round(max_h_mac - min_h_mac, 2),
        "habitableMeanMacroC": round(sum(hab_macro) / len(hab_macro), 2) if hab_macro else 0.0,
        "nonHabitableMinMacroC": round(min_nh_mac, 2),
        "outdoorIntakeM3h": aoa_info["outdoorIntakeM3h"],
        "codeHalfAchM3h": aoa_info["codeHalfAchM3h"],
        "houseVolumeM3": aoa_info["houseVolumeM3"],
        "converged": bool(sim_res.get("converged", True)),
        "rooms": rooms_out,
        "flows": named_flows,
        "baqoolSpec": spec,
        "baqoolRawResult": sim_res,
        "crawlspaceBlocks": [r for r in spec["rooms"] if r["floor"] == "B"],
        "globalNoByRef": room_no_by_ref,
        "ductAudit": sim_meta.get("duct_audit", []),
        "foundationAudit": {"source": "type_b_block_plot", "zoneCount": sum(1 for r in spec["rooms"] if r["floor"] == "B"), "openingCount": len((spec.get("openings") or {}).get("foundation") or [])},
        "chaseAudit": sim_meta.get("duct_audit", []),
        "optimizationLog": [],
        "heatSourceGuidance": None,
    }
