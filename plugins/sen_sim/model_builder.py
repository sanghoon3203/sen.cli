"""Unified BAQOOL v2 Model Builder & Closed-Loop Comfort Optimizer.

Compiles `sen-building-ir/1` + `uvalue.py` + `physics.BuildingModel` into a faithful
multi-block `house_spec` (closed loop `給気口 + リタン(階段1~5段) -> ①給気室 -> LDK下 ②熱源室 -> ③~k床下 -> 1F/2F`),
optimizes `床ガラリ` (JOTO YV) and `ふかし壁/PS` (`A_net >= 0.08 m2`, non-exposed priority),
couples macro BAQOOL temperatures/flows into 2.5D `solve_room_subzones`, and computes
required heat-source temperature guidance when default `26.0C` cannot reach `23.0C`.
"""
from __future__ import annotations

import math
from typing import Any

from .baqool_solver import (
    GRILLE_ALPHA_MAP,
    solve_house_spec,
    solve_required_heat_source_temp,
)
from .physics import BuildingModel, RoomZone, solve_room_subzones

GRILLE_LADDER: list[tuple[str, int, str, float]] = [
    ("yv-7560", 1, "YV-7560", 0.0086),
    ("yv-15079", 1, "YV-15079", 0.0350),
    ("yv-15079", 2, "YV-15079×2", 0.0700),
    ("yv-150170", 1, "YV-150170", 0.0750),
    ("yv-150170", 2, "YV-150170×2", 0.1500),
]

EXCLUDED_GRILLE_KW = ("玄関", "土間", "ポーチ", "バルコニー", "ベランダ", "浴室", "UB")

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
) -> float | None:
    if poly1 and poly2 and len(poly1) >= 3 and len(poly2) >= 3:
        plen = _poly_shared_edge_len(poly1, poly2, tol=tol)
        if plen >= 0.40:
            return round(plen, 3)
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
        r2_rooms = other_rooms
    has_2f = len(r2_rooms) > 0

    ldk_room = next(
        (r for r in r1_rooms if any(k in r.name.upper() for k in ("LDK", "リビング", "DK", "居間"))),
        next((r for r in r1_rooms if r.zone_kind == "habitable"), r1_rooms[0] if r1_rooms else model.rooms[0]),
    )
    stair_or_hall_1f = next(
        (r for r in r1_rooms if r.zone_kind == "stair" or any(k in r.name for k in ("階段", "ホール", "廊下"))),
        ldk_room,
    )
    exhaust_room = (
        next(
            (r for r in r2_rooms if r.zone_kind == "stair" or any(k in r.name for k in ("階段", "ホール", "廊下"))),
            r2_rooms[0],
        )
        if has_2f
        else stair_or_hall_1f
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

    exhaust_tower_m = float(
        params.get("exhaustTowerM")
        or sec_sum.get("exhaustTowerM")
        or ((fl2_m + ch2_m + 0.4) if has_2f else (fl1_m + ch1_m + 0.8))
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

    # --- 1. Crawlspace blocks (1=給気室, 2=熱源室(LDK下), 3..k=床下) ---
    fnd_comp = uval.get("foundationComparison") or {}
    total_fnd_perim = float(fnd_comp.get("outerPerimeterM") or 36.0)
    crawl_blocks: list[dict[str, Any]] = []
    fnd_openings_spec: list[dict[str, Any]] = []
    foundation_audit: dict[str, Any]

    fnd_param = params.get("foundationSpec") if isinstance(params.get("foundationSpec"), dict) else None
    fnd_src = fnd_param if (fnd_param and fnd_param.get("zones")) else (fnd_asm if (fnd_asm and fnd_asm.get("zones")) else None)

    if fnd_src and (fnd_src.get("zones") or []):
        raw_zones = [z for z in fnd_src["zones"] if z.get("role") != "entrance_excluded"]
        sup_src = next((z for z in raw_zones if z.get("role") == "supply"), None)
        hs_src = next(
            (z for z in raw_zones if z.get("role") == "heat_source"),
            min(
                [z for z in raw_zones if z is not sup_src],
                key=lambda z: _dist(
                    ((z["bbox"][0] + z["bbox"][2]) / 2.0, (z["bbox"][1] + z["bbox"][3]) / 2.0),
                    ldk_room.centroid_mm,
                ),
                default=raw_zones[0],
            ),
        )
        if sup_src is None:
            sup_src = min(
                [z for z in raw_zones if z is not hs_src] or [raw_zones[0]],
                key=lambda z: _dist(
                    ((z["bbox"][0] + z["bbox"][2]) / 2.0, (z["bbox"][1] + z["bbox"][3]) / 2.0),
                    stair_or_hall_1f.centroid_mm,
                ),
            )
        ordered = [sup_src]
        if hs_src is not sup_src:
            ordered.append(hs_src)
        for z in raw_zones:
            if z is not sup_src and z is not hs_src:
                ordered.append(z)

        orig_to_new: dict[int, int] = {}
        for new_no, z in enumerate(ordered, start=1):
            orig_to_new[int(z["no"])] = new_no
            nm = "給気室" if new_no == 1 else ("熱源室" if new_no == 2 else f"床下({z.get('name', new_no)})")
            crawl_blocks.append({
                "no": new_no,
                "name": nm,
                "floor": "B",
                "zone_kind": "supply" if new_no == 1 else ("heat_source" if new_no == 2 else "crawlspace"),
                "bbox": z["bbox"],
                "area_m2": float(z.get("areaM2", 12.0)),
                "perim_m": float(z.get("outerPerimeterM", 0.0)),
                "overlap_1f": z.get("overlap1FRooms") or [],
            })

        # Ensure at least Room 2 exists even if 1-zone foundation was drawn
        if len(crawl_blocks) == 1:
            b1 = crawl_blocks[0]
            crawl_blocks.append({
                "no": 2,
                "name": "熱源室",
                "floor": "B",
                "zone_kind": "heat_source",
                "bbox": b1["bbox"],
                "area_m2": max(4.0, b1["area_m2"] * 0.5),
                "perim_m": b1["perim_m"] * 0.5,
                "overlap_1f": [],
            })
            b1["area_m2"] *= 0.5
            b1["perim_m"] *= 0.5

        raw_perim_sum = sum(b["perim_m"] for b in crawl_blocks)
        if raw_perim_sum > 0.5:
            p_fac = total_fnd_perim / raw_perim_sum
            for b in crawl_blocks:
                b["perim_m"] = round(b["perim_m"] * p_fac, 3)
        else:
            tot_ca = max(sum(b["area_m2"] for b in crawl_blocks), 1.0)
            for b in crawl_blocks:
                b["perim_m"] = round(total_fnd_perim * (b["area_m2"] / tot_ca), 3)

        sup_room_op = {"from": 1, "to": 2, "width": 0.5, "height": 0.2, "ratio": 0.7}
        for fo in fnd_src.get("openings") or []:
            fa_no = orig_to_new.get(int(fo["fromZone"]))
            tb_no = orig_to_new.get(int(fo["toZone"]))
            if fa_no is None or tb_no is None or fa_no == tb_no:
                continue
            w_m = max(0.3, float(fo.get("netWidthMm", 750.0)) / 1000.0)
            j_fac = float(fo.get("jFactor", 0.7))
            if {fa_no, tb_no} == {1, 2}:
                sup_room_op = {"from": 1, "to": 2, "width": w_m, "height": 0.2, "ratio": j_fac, "top_only": bool(fo.get("topOnly", False))}
            else:
                fnd_openings_spec.append({
                    "from": fa_no,
                    "to": tb_no,
                    "width": w_m,
                    "height": 0.2,
                    "ratio": j_fac,
                    "top_only": bool(fo.get("topOnly", False)),
                })

        # Bridge any isolated布基礎 zones in preview/auto-repair with suggested 750mm 人通口 so graph solves cleanly
        conn = fnd_src.get("connectivity") or {}
        for sj in conn.get("suggestedJintsuko") or []:
            za = orig_to_new.get(int(sj["zoneA"]))
            zb = orig_to_new.get(int(sj["zoneB"]))
            if za and zb and za != zb:
                fnd_openings_spec.append({
                    "from": za,
                    "to": zb,
                    "width": round(float(sj.get("suggestedWidthMm", 750.0)) / 1000.0, 3),
                    "height": 0.2,
                    "ratio": float(sj.get("jFactor", 0.7)),
                    "suggested": True,
                })

        # Ensure full transitive crawlspace connectivity via BFS (auto-bridge disconnected multi-zone pockets)
        adj_fnd: dict[int, set[int]] = {int(b["no"]): set() for b in crawl_blocks}
        all_edges = [sup_room_op] + fnd_openings_spec
        for ed in all_edges:
            u, v = int(ed["from"]), int(ed["to"])
            if u in adj_fnd and v in adj_fnd and u != v:
                adj_fnd[u].add(v)
                adj_fnd[v].add(u)
        visited: set[int] = {1}
        queue = [1]
        while queue:
            cur = queue.pop(0)
            for nb in adj_fnd.get(cur, ()):
                if nb not in visited:
                    visited.add(nb)
                    queue.append(nb)
        b_by_no = {int(b["no"]): b for b in crawl_blocks}
        auto_bridged_cnt = 0
        while len(visited) < len(crawl_blocks):
            unvis = [no for no in b_by_no if no not in visited]
            def _bcen(no: int) -> tuple[float, float]:
                bb = b_by_no[no]["bbox"]
                return ((bb[0] + bb[2]) * 0.5, (bb[1] + bb[3]) * 0.5)
            best_pair = min(
                (( _dist(_bcen(u), _bcen(v)), u, v) for u in visited for v in unvis),
                key=lambda x: x[0],
            )
            _, u_conn, v_iso = best_pair
            fnd_openings_spec.append({
                "from": u_conn,
                "to": v_iso,
                "width": 0.75,
                "height": 0.2,
                "ratio": 0.7,
                "autoBridged": True,
            })
            adj_fnd[u_conn].add(v_iso)
            adj_fnd[v_iso].add(u_conn)
            q2 = [v_iso]
            visited.add(v_iso)
            while q2:
                cur = q2.pop(0)
                for nb in adj_fnd.get(cur, ()):
                    if nb not in visited:
                        visited.add(nb)
                        q2.append(nb)
            auto_bridged_cnt += 1

        foundation_audit = {
            "source": "param_foundation_spec" if fnd_src is fnd_param else "cad_foundation",
            "method": fnd_src.get("method", "nuno"),
            "acPlacement": fnd_src.get("acPlacement"),
            "connectivity": conn,
            "zoneCount": len(crawl_blocks),
            "openingCount": len(fnd_openings_spec),
            "autoBridgedOpenings": auto_bridged_cnt,
        }
    else:
        # Preview fallback: multi-bay crawlspace anchored to 1F structural layout (#1 給気室, #2 熱源室(LDK下), #3..#k 床下)
        tot_1f_area = max(sum(r.area_m2 for r in r1_rooms), 20.0)
        bb_hs = ldk_room.bbox_mm
        if stair_or_hall_1f is ldk_room:
            bb_sup = [
                bb_hs[0],
                bb_hs[1],
                min(bb_hs[2], bb_hs[0] + 1820.0),
                min(bb_hs[3], bb_hs[1] + 1820.0),
            ]
        else:
            bb_sup = stair_or_hall_1f.bbox_mm
        other_1f = [
            r for r in r1_rooms
            if r not in (stair_or_hall_1f, ldk_room) and "玄関" not in r.name and "ポーチ" not in r.name
        ]
        sup_area = max(3.0, round(stair_or_hall_1f.area_m2 * 0.65, 2))
        hs_area = max(10.0, round(ldk_room.area_m2 * 0.85, 2))
        crawl_blocks = [
            {"no": 1, "name": "給気室", "floor": "B", "zone_kind": "supply", "bbox": bb_sup, "area_m2": sup_area, "perim_m": 0.0, "overlap_1f": []},
            {"no": 2, "name": "熱源室(LDK下)", "floor": "B", "zone_kind": "heat_source", "bbox": bb_hs, "area_m2": hs_area, "perim_m": 0.0, "overlap_1f": []},
        ]
        fnd_openings_spec = []
        if other_1f:
            cx_mid = sum(r.centroid_mm[0] for r in other_1f) / len(other_1f)
            cy_mid = sum(r.centroid_mm[1] for r in other_1f) / len(other_1f)
            buckets: dict[int, list[RoomZone]] = {}
            for r in other_1f:
                q = (0 if r.centroid_mm[0] <= cx_mid else 1) + (0 if r.centroid_mm[1] <= cy_mid else 2)
                buckets.setdefault(q, []).append(r)
            for b_idx, (_, grp) in enumerate(sorted(buckets.items())[:3], start=3):
                gx0 = min(r.bbox_mm[0] for r in grp)
                gy0 = min(r.bbox_mm[1] for r in grp)
                gx1 = max(r.bbox_mm[2] for r in grp)
                gy1 = max(r.bbox_mm[3] for r in grp)
                crawl_blocks.append({
                    "no": b_idx,
                    "name": f"床下{b_idx}",
                    "floor": "B",
                    "zone_kind": "crawlspace",
                    "bbox": [gx0, gy0, gx1, gy1],
                    "area_m2": max(4.0, round(sum(r.area_m2 for r in grp), 2)),
                    "perim_m": 0.0,
                    "overlap_1f": [r.ref for r in grp],
                })
                fnd_openings_spec.append({"from": 2, "to": b_idx, "width": 2.10, "height": 0.2, "ratio": 0.8})
            fnd_openings_spec.append({"from": 1, "to": 3, "width": 0.75, "height": 0.2, "ratio": 0.8})
        else:
            rest_area = max(8.0, round(tot_1f_area - sup_area - hs_area, 2))
            crawl_blocks.append({"no": 3, "name": "床下3", "floor": "B", "zone_kind": "crawlspace", "bbox": bb_hs, "area_m2": rest_area, "perim_m": 0.0, "overlap_1f": []})
            fnd_openings_spec = [
                {"from": 2, "to": 3, "width": 2.40, "height": 0.2, "ratio": 0.8},
                {"from": 1, "to": 3, "width": 0.75, "height": 0.2, "ratio": 0.8},
            ]
        tot_w = sum((0.25 if b["no"] == 1 else max(1.0, math.sqrt(b["area_m2"]))) for b in crawl_blocks)
        for b in crawl_blocks:
            wt = 0.25 if b["no"] == 1 else max(1.0, math.sqrt(b["area_m2"]))
            b["perim_m"] = round(total_fnd_perim * (wt / max(tot_w, 1e-6)), 3)
        sup_room_op = {"from": 1, "to": 2, "width": 0.65, "height": 0.2, "ratio": 0.7}
        foundation_audit = {
            "source": "preview_synthesized",
            "method": str((uval.get("detectedSpecs") or {}).get("foundation_type") or "beta"),
            "acPlacement": {
                "at": list(ldk_room.centroid_mm),
                "clearance3640Ok": True,
                "clearDistMm": 3640,
                "obstructingWalls": [],
                "shortCircuitRisk": False,
                "recommendedDirDeg": None,
            },
            "connectivity": {"connectedZones": [b["no"] for b in crawl_blocks], "isolatedZones": [], "allConnected": True, "suggestedJintsuko": []},
            "zoneCount": len(crawl_blocks),
            "openingCount": len(fnd_openings_spec),
        }

    # --- 2. Room Registry (`1..k = B`, `k+1.. = 1F/2F`) ---
    rooms_spec: list[dict[str, Any]] = []
    room_no_by_ref: dict[str, int] = {}

    for b in crawl_blocks:
        rooms_spec.append({
            "no": b["no"],
            "name": b["name"],
            "floor": "B",
            "zone_kind": b["zone_kind"],
            "at": [round((b["bbox"][0] + b["bbox"][2]) * 0.5, 1), round((b["bbox"][1] + b["bbox"][3]) * 0.5, 1)],
        })

    cur_no = len(crawl_blocks) + 1
    for rz in r1_rooms + r2_rooms:
        room_no_by_ref[rz.ref] = cur_no
        rooms_spec.append({
            "no": cur_no,
            "name": rz.name,
            "floor": rz.story,
            "zone_kind": rz.zone_kind,
            "ref": rz.ref,
            "at": [round(rz.centroid_mm[0], 1), round(rz.centroid_mm[1], 1)],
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

    # Index spatial sashes from `uval["sashes"]` by ownerRoomRef when available
    sashes_by_room: dict[str, list[dict[str, Any]]] = {}
    fallback_sashes = [s for s in (uval.get("sashes") or []) if s.get("u_W_m2K") is not None]
    for s in uval.get("sashes") or []:
        orr = s.get("ownerRoomRef")
        if orr:
            sashes_by_room.setdefault(str(orr), []).append(s)

    heat_ext: dict[str, Any] = {}
    for b in crawl_blocks:
        heat_ext[str(b["no"])] = {
            "foundation": [b["perim_m"], 1.0],
            "sill": [b["perim_m"], sill_m],
        }

    # Pre-match each 1F room to its underlying crawlspace block (conductive floor)
    # and its warm-air supply block (`no != 1`, never 給気室) for floor grilles & 2F ducts
    warm_blocks = [b for b in crawl_blocks if int(b["no"]) != 1] or crawl_blocks
    block_for_1f: dict[str, int] = {}
    warm_block_for_1f: dict[str, int] = {}
    heat_pairs: list[dict[str, Any]] = []
    # Pair crawlspace blocks with overlapping 1F rooms
    for rz in r1_rooms:
        rno = room_no_by_ref[rz.ref]
        best_b = max(
            crawl_blocks,
            key=lambda b: (_bbox_overlap_m2(b["bbox"], rz.bbox_mm), -_dist(((b["bbox"][0] + b["bbox"][2]) * 0.5, (b["bbox"][1] + b["bbox"][3]) * 0.5), rz.centroid_mm)),
        )
        best_warm = max(
            warm_blocks,
            key=lambda b: (_bbox_overlap_m2(b["bbox"], rz.bbox_mm), -_dist(((b["bbox"][0] + b["bbox"][2]) * 0.5, (b["bbox"][1] + b["bbox"][3]) * 0.5), rz.centroid_mm)),
        )
        block_for_1f[rz.ref] = int(best_b["no"])
        warm_block_for_1f[rz.ref] = int(best_warm["no"])
        heat_pairs.append({"a": int(best_b["no"]), "b": rno, "e": round(rz.area_m2, 2), "g": 1.0, "u": 2.0})
    mapped_crawl_nos = set(block_for_1f.values())
    for b in crawl_blocks:
        bno = int(b["no"])
        if bno in mapped_crawl_nos:
            continue
        bcen = ((b["bbox"][0] + b["bbox"][2]) * 0.5, (b["bbox"][1] + b["bbox"][3]) * 0.5)
        ovs = [(rz, _bbox_overlap_m2(b["bbox"], rz.bbox_mm)) for rz in r1_rooms]
        ovs = [(rz, oa) for rz, oa in ovs if oa >= 0.3]
        if ovs:
            for rz, oa in ovs:
                heat_pairs.append({"a": bno, "b": room_no_by_ref[rz.ref], "e": round(oa, 2), "g": 1.0, "u": 2.0})
        elif r1_rooms:
            rz_near = min(r1_rooms, key=lambda rz: _dist(bcen, rz.centroid_mm))
            heat_pairs.append({"a": bno, "b": room_no_by_ref[rz_near.ref], "e": round(max(0.5, float(b["area_m2"]) * 0.5), 2), "g": 1.0, "u": 2.0})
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

    for rz in r1_rooms + r2_rooms:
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

        has_door = rz.story == "1F" and ("玄関" in rz.name) and float((comp.get("door") or {}).get("areaM2", 0.0)) > 0.0
        door_area_room = float(comp["door"]["areaM2"]) if has_door else 0.0
        sum_win_ua = sum(float(w["area"]) * float(w.get("u") or u_win_avg) for w in win_items)
        ext_entry: dict[str, Any] = {
            "wall": [round(wall_tot_a + sum_win_ua + door_area_room, 3), 1.0],
            "windows": win_items,
        }
        if rz.roof_m2 > 0.01:
            ext_entry["ceiling"] = [round(rz.roof_m2, 3), 1.0]
        if rz.overhang_m2 > 0.01:
            ext_entry["ext_floor"] = [round(rz.overhang_m2, 3), 1.0]
        if has_door:
            ext_entry["door"] = [door_area_room, 1.0]
        heat_ext[str(rno)] = ext_entry

    # Inter-room partition walls
    all_rooms = r1_rooms + r2_rooms
    for i in range(len(all_rooms)):
        for j in range(i + 1, len(all_rooms)):
            ra, rb = all_rooms[i], all_rooms[j]
            if ra.story != rb.story:
                continue
            slen = _room_edge_touch(ra.bbox_mm, rb.bbox_mm, poly1=ra.polygon_mm, poly2=rb.polygon_mm)
            if slen and slen > 0.3:
                heat_pairs.append({
                    "a": room_no_by_ref[ra.ref],
                    "b": room_no_by_ref[rb.ref],
                    "e": round(slen, 2),
                    "g": round(ra.ch_m, 2),
                    "u": 2.0,
                })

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

        for op_cad in st.get("openings") or []:
            if op_cad.get("exterior"):
                continue
            # Handled via room adjacency if rooms aren't attached to opening directly
        # Connect adjacent rooms cleanly according to bath / open / standard swing-sliding
        s_rooms = [r for r in all_rooms if r.story == sid]
        for i in range(len(s_rooms)):
            for j in range(i + 1, len(s_rooms)):
                ra, rb = s_rooms[i], s_rooms[j]
                slen = _room_edge_touch(ra.bbox_mm, rb.bbox_mm, poly1=ra.polygon_mm, poly2=rb.polygon_mm)
                if not slen:
                    continue
                na, nb = room_no_by_ref[ra.ref], room_no_by_ref[rb.ref]
                key = (min(na, nb), max(na, nb))
                if key in seen_pair_ops:
                    continue
                seen_pair_ops.add(key)
                if ra.zone_kind == "bath" or rb.zone_kind == "bath":
                    other_ops.append({"name": "浴室気密戸(上)", "from": na, "to": nb, "alpha_a": 0.001, "z": round(z_base + 1.9, 2)})
                    other_ops.append({"name": "浴室気密戸(下)", "from": na, "to": nb, "alpha_a": 0.001, "z": z_base})
                elif (ra.zone_kind == "stair" or rb.zone_kind == "stair") and any(
                    k in ra.name or k in rb.name for k in ("ホール", "廊下", "LDK")
                ):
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
                    target_list = inter_1f if is_r1_sid else inter_2f
                    target_list.append({"from": na, "to": nb, "h_type": "h50", "h_count": 1, "uc_count": 1})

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
    outdoor_c = float(uval.get("winterOutdoorC", -10.0))
    grille_state: dict[int, int] = {}  # room_no -> index in GRILLE_LADDER
    floor_grilles_spec: list[dict[str, Any]] = []
    for rz in r1_rooms:
        if (
            rz.zone_kind in ("bath", "stair")
            or any(k in rz.name for k in EXCLUDED_GRILLE_KW)
            or rz.overhang_m2 >= rz.area_m2 * 0.65
            or rz.area_m2 < 1.2
        ):
            continue
        rno = room_no_by_ref[rz.ref]
        g_idx = _pick_initial_grille_idx(rz, outdoor_c)
        grille_state[rno] = g_idx
        gtype, cnt, _, _ = GRILLE_LADDER[g_idx]
        floor_grilles_spec.append({
            "from": warm_block_for_1f[rz.ref],
            "to": rno,
            "type": gtype,
            "count": cnt,
            "room_ref": rz.ref,
            "room_no": rno,
        })

    cad_chases_all: list[dict[str, Any]] = [
        ch for st in stories for ch in (st.get("chases") or [])
    ]
    ducts_spec: list[dict[str, Any]] = []
    chase_audit: list[dict[str, Any]] = []
    for r2 in r2_rooms:
        if r2.zone_kind != "habitable":
            continue
        r2_no = room_no_by_ref[r2.ref]
        cand = _rank_chase_candidates_for_2f_room(r2, r1_rooms, cad_chases_all)
        src_b = warm_block_for_1f.get(cand["r1_room_ref"], 2) if cand.get("r1_room_ref") else 2
        if not cand.get("r1_room_ref"):
            best_b = max(warm_blocks, key=lambda b: _bbox_overlap_m2(b["bbox"], r2.bbox_mm))
            src_b = int(best_b["no"])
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
            "grille_type": "yv-15079",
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
    return_openings_spec = (
        [
            {
                "kind": "floor_grille",
                "name": "リタンガラリ600角",
                "from": 1,
                "to": room_no_by_ref[stair_or_hall_1f.ref],
                "width": 0.60,
                "height": 0.60,
                "opening_ratio": 0.5,
                "eff_ratio": 0.7,
                "z": fl1_m,
            },
            {
                "kind": "stair_risers",
                "from": 1,
                "to": room_no_by_ref[stair_or_hall_1f.ref],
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
                "to": room_no_by_ref[stair_or_hall_1f.ref],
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
                peers = [b["no"] for b in crawl_blocks if b["no"] != rno and (b["no"] in reach or rno not in reach)]
                if not peers:
                    peers = [b["no"] for b in crawl_blocks if b["no"] != rno]
                if peers:
                    fnd_openings_spec.append({"from": peers[0], "to": rno, "width": 0.75, "height": 0.2, "ratio": 0.7})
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

    cond_p = params.get("conditions") if isinstance(params.get("conditions"), dict) else {}
    heat_source_c = float(
        params["heatSourceTempC"]
        if params.get("heatSourceTempC") is not None
        else (
            cond_p["heat_source_temp"]
            if cond_p.get("heat_source_temp") is not None
            else ((uval.get("detectedSpecs") or {}).get("recommended_heat_source_temp") or 26.0)
        )
    )
    grille_filter = bool(
        params["grilleFilter"]
        if params.get("grilleFilter") is not None
        else cond_p.get("grille_filter", False)
    )
    internal_gains = (
        dict(cond_p["internal_gains"])
        if cond_p.get("internal_gains") is not None
        else {
            str(room_no_by_ref[rz.ref]): (120.0 if rz.zone_kind == "habitable" else 20.0)
            for rz in all_rooms
        }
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

    audit = {
        "foundationAudit": foundation_audit,
        "chaseAudit": chase_audit,
        "roomNoByRef": room_no_by_ref,
        "grilleState": grille_state,
    }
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
    preview = bool(params.get("preview", False))
    target_hab = float(params.get("targetHabitableMinC", 23.0))
    target_nonhab = float(params.get("targetNonHabitableMinC", 20.0))
    target_spread = float(params.get("targetMaxSpreadC", 3.5))

    spec, audit = build_baqool_spec_from_ir(building_ir, uval, model, params)
    room_no_by_ref: dict[str, int] = audit["roomNoByRef"]
    grille_state: dict[int, int] = audit["grilleState"]
    grille_filter = bool((spec.get("conditions") or {}).get("grille_filter", False))

    opt_log: list[dict[str, Any]] = []
    sim_res: dict[str, Any] = {}
    sim_meta: dict[str, Any] = {}

    for step in range(1, 9):
        sim_res, sim_meta = solve_house_spec(spec, allow_average_window_u=preview)
        temp_by_no = {int(r["no"]): float(r["temp"]) for r in sim_res["rooms"]}
        hab_vals = [temp_by_no[room_no_by_ref[rz.ref]] for rz in model.rooms if rz.zone_kind == "habitable"]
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

        # Upgrade coldest 1F room grille or coldest 2F chase
        upgraded = False
        cold_rooms = sorted(
            [rz for rz in model.rooms if rz.zone_kind != "bath" and "玄関" not in rz.name],
            key=lambda rz: temp_by_no.get(room_no_by_ref[rz.ref], 99.0),
        )
        for rz in cold_rooms:
            rno = room_no_by_ref[rz.ref]
            t_cur = temp_by_no.get(rno, 25.0)
            req = target_hab if rz.zone_kind == "habitable" else target_nonhab
            if t_cur >= req and spread <= target_spread:
                continue
            if rz.story == "1F" and rno in grille_state:
                cur_idx = grille_state[rno]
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
                        d["grille_type"] = "yv-150170"
                        opt_log[-1]["action"] = f"widen_2f_chase:{rz.name}->A_net={d['net_area_m2']}"
                        upgraded = True
                        break
                if upgraded:
                    break
        if not upgraded:
            opt_log[-1]["action"] = "layout_saturated"
            break

    # Respect explicit heatingCapacityW clamp if heater capacity limits heat-source output
    cap_w = params.get("heatingCapacityW")
    if cap_w is not None and float(sim_res.get("heatingLoad", 0.0)) > float(cap_w):
        cap_f = float(cap_w)
        base_gains = dict((spec.get("conditions") or {}).get("internal_gains") or {})
        base_gains["2"] = cap_f
        sim_res, sim_meta = solve_house_spec(
            spec,
            {"heat_source_temp": 0.0, "internal_gains": base_gains},
            allow_average_window_u=preview,
        )
        sim_res["heatingLoad"] = round(cap_f, 1)

    # Compute heat-source guidance if default 26C cannot satisfy 23C target
    temp_by_no = {int(r["no"]): float(r["temp"]) for r in sim_res["rooms"]}
    hab_vals_fin = [temp_by_no[room_no_by_ref[rz.ref]] for rz in model.rooms if rz.zone_kind == "habitable"]
    hab_min_fin = min(hab_vals_fin) if hab_vals_fin else 0.0
    cur_hs = float((spec.get("conditions") or {}).get("heat_source_temp", 26.0))
    guidance = None
    if hab_min_fin < target_hab and cap_w is None:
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
        rooms_out.append({
            "ref": rz.ref,
            "name": rz.name,
            "story": rz.story,
            "zoneKind": rz.zone_kind,
            "areaM2": round(rz.area_m2, 2),
            "macroTempC": round(macro_t, 2),
            "loadW": 0.0,
            "bbox": rz.bbox_mm,
            "grilleSpec": g_spec_label,
            **sub,
        })

    hab_macro = [r["macroTempC"] for r in rooms_out if r["zoneKind"] == "habitable"]
    hab_core = [r["coreLowerTempC"] for r in rooms_out if r["zoneKind"] == "habitable"]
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
        "nonHabitableMinMacroC": round(min_nh_mac, 2),
        "rooms": rooms_out,
        "flows": named_flows,
        "baqoolSpec": spec,
        "baqoolRawResult": sim_res,
        "ductAudit": sim_meta.get("duct_audit", audit["chaseAudit"]),
        "foundationAudit": audit["foundationAudit"],
        "chaseAudit": audit["chaseAudit"],
        "optimizationLog": opt_log,
        "heatSourceGuidance": guidance,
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
        rooms_out.append({
            "ref": rz.ref,
            "name": rz.name,
            "story": rz.story,
            "zoneKind": rz.zone_kind,
            "areaM2": round(rz.area_m2, 2),
            "macroTempC": round(macro_t, 2),
            "loadW": 0.0,
            "bbox": rz.bbox_mm,
            "grilleSpec": None,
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
        "nonHabitableMinMacroC": round(min_nh_mac, 2),
        "rooms": rooms_out,
        "flows": named_flows,
        "baqoolSpec": spec,
        "baqoolRawResult": sim_res,
        "ductAudit": sim_meta.get("duct_audit", []),
        "foundationAudit": {"source": "type_b_block_plot", "zoneCount": sum(1 for r in spec["rooms"] if r["floor"] == "B"), "openingCount": len((spec.get("openings") or {}).get("foundation") or [])},
        "chaseAudit": sim_meta.get("duct_audit", []),
        "optimizationLog": [],
        "heatSourceGuidance": None,
    }
