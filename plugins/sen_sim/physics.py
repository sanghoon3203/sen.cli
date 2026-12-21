"""2.5D Sub-Zone Coupled Heating + Cooling + Airflow Physics Solver (pure Python stdlib).

Couples:
1. Macro multi-zone pressure-buoyancy airflow network (Newton-Raphson, power-law orifice +
   stack effect across 1F<->2F void/stair shafts + 0.5 ACH continuous ventilation).
2. Macro zone energy balance with exact envelope-to-room UA reconciliation, underfloor
   thermostat control targeting 1F habitable comfort, summer shading & open-circulation
   coupling, SHF sensible capacity clamp, and BAQOOL underfloor cooling condensation guard.
3. Strictly energy-conserving per-room horizontal 3-zone equal spatial split (`西/中央/東`
   or `南/中央/北`, area `A/3` each) with symmetric adjacent mixing (`0 <-> 1 <-> 2`) and
   arithmetic-mean reporting (`(T0 + T1 + T2) / 3`). Driven by actual `床ガラリ` (x, y)
   coordinates and exit short-circuit fraction `alpha_sc(d_exit)`.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

CP_AIR_J_KGK = 1006.0
RHO_AIR_20C = 1.205
HEAT_CAPACITY_M3H_WK = 0.34  # rho * cp / 3600 [W/(m3/h * K)]
SOLAR_PEAK_W_M2 = {
    "N": 90.0,
    "NE": 185.0,
    "E": 260.0,
    "SE": 300.0,
    "S": 320.0,
    "SW": 365.0,
    "W": 380.0,
    "NW": 210.0,
}


def _solve_linear(A: list[list[float]], b: list[float]) -> list[float]:
    """Dense Gaussian elimination with partial pivoting (stdlib, zero numpy dependency)."""
    n = len(b)
    if n == 0:
        return []
    M = [list(map(float, row)) + [float(b[i])] for i, row in enumerate(A)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            M[col][col] = 1e-12
        else:
            M[col], M[piv] = M[piv], M[col]
        div = M[col][col]
        for j in range(col, n + 1):
            M[col][j] /= div
        for r in range(n):
            if r != col and abs(M[r][col]) > 1e-15:
                fac = M[r][col]
                for j in range(col, n + 1):
                    M[r][j] -= fac * M[col][j]
    return [M[i][n] for i in range(n)]


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _bbox_overlap_area_m2(b1: list[float], b2: list[float]) -> float:
    ox = max(0.0, min(b1[2], b2[2]) - max(b1[0], b2[0]))
    oy = max(0.0, min(b1[3], b2[3]) - max(b1[1], b2[1]))
    return (ox * oy) / 1.0e6


@dataclass
class RoomZone:
    idx: int
    ref: str
    name: str
    story: str
    zone_kind: str
    area_m2: float
    volume_m3: float
    ch_m: float
    z_floor_m: float
    z_mid_m: float
    bbox_mm: list[float]
    polygon_mm: list[list[float]]
    centroid_mm: tuple[float, float]
    ext_wall_m2_by_ori: dict[str, float]
    win_m2_by_ori: dict[str, float]
    has_exterior: bool
    primary_ext_ori: str | None
    window_pt_mm: tuple[float, float]
    exit_pt_mm: tuple[float, float]
    roof_m2: float = 0.0
    overhang_m2: float = 0.0
    floor_gnd_m2: float = 0.0
    ua_out_wk: float = 0.0
    ua_gnd_wk: float = 0.0
    solar_win_w_factor: float = 0.0
    internal_gain_w: float = 0.0
    sub_polygons_mm: list[list[list[float]]] = field(default_factory=list)
    sub_bboxes_mm: list[list[float]] = field(default_factory=list)


@dataclass
class AirOpening:
    from_idx: int  # 0 = outdoor
    to_idx: int
    area_m2: float
    z_m: float
    n_law: float = 2.0
    name: str = ""


@dataclass
class ConductionLink:
    a_idx: int
    b_idx: int
    ua_wk: float


@dataclass
class BuildingModel:
    rooms: list[RoomZone]  # 1-indexed inside solver (rooms[0] -> node 1)
    has_underfloor: bool
    underfloor_idx: int | None  # 1-based node index if present
    total_nodes: int
    base_openings: list[AirOpening]
    conduction_links: list[ConductionLink]
    underfloor_gnd_ua_wk: float
    underfloor_1f_cond: list[tuple[int, float]]  # (room_node_idx, ua_wk)
    u_wall: float
    u_win: float
    u_roof: float
    u_overhang: float
    u_fnd: float
    eta_c: float
    winter_outdoor_c: float
    summer_outdoor_c: float
    void_area_m2: float = 0.0
    void_pairs: list[tuple[int, int, float]] = field(default_factory=list)


def _room_overlap_edge(b1: list[float], b2: list[float], tol: float = 350.0) -> tuple[float, tuple[float, float]] | None:
    """Return `(shared_len_mm, midpoint_mm)` if two same-story room bboxes share a wall boundary."""
    x_ov = min(b1[2], b2[2]) - max(b1[0], b2[0])
    y_ov = min(b1[3], b2[3]) - max(b1[1], b2[1])
    if x_ov >= 400.0:
        for y_a in (b1[1], b1[3]):
            for y_b in (b2[1], b2[3]):
                if abs(y_a - y_b) <= tol:
                    xm = (max(b1[0], b2[0]) + min(b1[2], b2[2])) / 2.0
                    return (x_ov, (xm, (y_a + y_b) / 2.0))
    if y_ov >= 400.0:
        for x_a in (b1[0], b1[2]):
            for x_b in (b2[0], b2[2]):
                if abs(x_a - x_b) <= tol:
                    ym = (max(b1[1], b2[1]) + min(b1[3], b2[3])) / 2.0
                    return (y_ov, ((x_a + x_b) / 2.0, ym))
    return None


def _strip_mid_dots(s: str) -> str:
    return re.sub(r"[・･.\s　]+", "", str(s))


def _pick_primary_room_name(names: list[Any], area_m2: float) -> str:
    """Prefer lived-in names (LDK > 洋室/主寝室 > 洗面/UT > 浴室 > トイレ > 玄関・ホール) over storage labels."""
    cleaned = [str(n).strip() for n in names if str(n).strip() and not str(n).strip().startswith("(")]
    if not cleaned:
        return "Room"
    has_ldk_any = any("LDK" in _strip_mid_dots(n).upper() for n in cleaned)
    if not has_ldk_any:
        has_genkan = any("玄関" in n and "玄関収納" not in n for n in cleaned)
        has_hall = any("ホール" in n for n in cleaned)
        if has_genkan and has_hall:
            return "玄関・ホール"
    priority_groups: list[tuple[tuple[str, ...], str | None]] = [
        (("LDK", "ＬＤＫ", "リビングダイニングキッチン"), "LDK"),
        (("LD", "ＬＤ", "DK", "ＤＫ", "リビング", "ダイニング", "キッチン", "台所"), None),
        (("主寝室", "寝室", "洋室", "和室", "子供室", "子供部屋"), None),
        (("書斎", "フリースペース", "ファミリールーム", "サンルーム"), None),
        (("洗面脱衣", "洗面所", "洗面室", "洗面スペース", "洗面", "脱衣室", "脱衣所", "脱衣", "ユーティリティー", "ユーティリティ", "ランドリー", "UT"), None),
        (("浴室", "UB"), None),
        (("トイレ", "WC", "ＷＣ", "便所"), None),
        (("玄関・ホール", "玄関ホール", "ホール", "廊下", "玄関"), None),
        (("階段",), None),
        (("WIC", "WCL", "FCL"), None),
        (("パントリー", "食品庫", "クローゼット", "CL", "土間収納", "SCL", "SIC", "収納", "物入", "押入", "納戸"), None),
    ]
    for kws, canonical in priority_groups:
        for n in cleaned:
            comp = _strip_mid_dots(n).upper()
            for kw in kws:
                kw_u = kw.upper()
                if kw_u == "UT":
                    if comp == "UT" or comp.startswith("UT(") or comp.startswith("UT（"):
                        return canonical or n
                elif kw_u in comp or kw in n:
                    if canonical == "LDK" and area_m2 >= 6.0:
                        return "LDK"
                    return canonical or n
    return cleaned[0]


def _is_small_absorbable_storage(name: str, area_m2: float) -> bool:
    s = _strip_mid_dots(name)
    up = s.upper()
    if any(k in up for k in ("LDK", "リビング", "ダイニング", "洋室", "和室", "主寝室", "寝室", "書斎", "洗面", "脱衣", "ユーティリティ", "浴室", "UB", "トイレ", "WC", "玄関", "ホール", "廊下", "階段", "WIC", "WCL")):
        if not any(k in s for k in ("玄関収納", "埋込収納", "階段下収納", "洗面収納", "トイレ収納")):
            return False
    if any(k in s for k in ("埋込収納", "階段下収納", "玄関収納")):
        return area_m2 < 4.5
    if any(k in s for k in ("パントリー", "食品庫")):
        return area_m2 < 4.5
    if any(k in s for k in ("土間収納",)) or any(k in up for k in ("SCL", "SIC")):
        return area_m2 < 4.0
    if any(k in s for k in ("収納", "物入", "押入", "納戸")):
        return area_m2 < 4.0
    if "クローゼット" in s or up == "CL":
        return area_m2 < 3.5
    return False


def _shared_edge_len_bbox(b1: list[float], b2: list[float], tol: float = 380.0) -> float:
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


def _consolidate_story_rooms(
    raw_rooms: list[dict[str, Any]],
    open_boundaries: list[dict[str, Any]],
    story_texts: list[dict[str, Any]],
    story_id: str,
) -> list[dict[str, Any]]:
    """Apply BAQOOL '1 lived-in space = 1 block number' rules without mutating non-overlapping synthetic tests."""
    items: list[dict[str, Any]] = []
    for r in raw_rooms:
        zk = str(r.get("zoneKind", "habitable"))
        if zk in ("void", "exterior"):
            continue
        bb = [float(x) for x in (r.get("bbox") or [0.0, 0.0, 3640.0, 3640.0])]
        area = max(float(r.get("areaM2") or r.get("area") or 6.0), 0.3)
        names = [str(n).strip() for n in (r.get("names") or ["Room"]) if str(n).strip()]
        items.append({
            **r,
            "ref": str(r.get("ref", f"{story_id}:room:{len(items) + 1}")),
            "names": names,
            "primaryName": _pick_primary_room_name(names, area),
            "zoneKind": zk,
            "areaM2": area,
            "bbox": bb,
            "polygon": list(r.get("polygon") or []),
            "subPolygons": [list(r.get("polygon") or [])] if len(r.get("polygon") or []) >= 3 else [],
            "subBboxes": [list(bb)],
            "openRefs": set(),
        })
    if not items:
        return items

    by_ref = {it["ref"]: it for it in items}
    for ob in open_boundaries or []:
        ra, rb = str(ob.get("roomARef") or ""), str(ob.get("roomBRef") or "")
        if ra in by_ref and rb in by_ref and ra != rb:
            by_ref[ra]["openRefs"].add(rb)
            by_ref[rb]["openRefs"].add(ra)

    # 1. Split multi-bedroom merged polygons (e.g. `['洋室B', '洋室C']` in 2F plans)
    # Never split a polygon containing `LDK` / `L・D・K`, and ignore parenthetical notes like `(寝室として使用しない)`
    split_out: list[dict[str, Any]] = []
    for it in items:
        has_ldk_label = it["primaryName"] == "LDK" or any(
            "LDK" in _strip_mid_dots(nm).upper() for nm in it["names"]
        )
        bed_labels: list[str] = []
        seen_b: set[str] = set()
        if not has_ldk_label:
            for nm in it["names"]:
                ns = nm.strip()
                if ns.startswith(("(", "（")) or "使用しない" in ns or "寝室として" in ns:
                    continue
                if any(k in ns for k in ("洋室", "主寝室", "寝室", "和室")) and ns not in seen_b:
                    seen_b.add(ns)
                    bed_labels.append(ns)
        if len(bed_labels) >= 2 and it["areaM2"] >= 9.0:
            bb = it["bbox"]
            # Locate label centroids inside bbox from story_texts
            pts: list[tuple[str, float, float]] = []
            for lbl in bed_labels[:2]:
                hit_pt = None
                for tv in story_texts:
                    tt = str(tv.get("text") or "").strip()
                    at = tv.get("at") or [0.0, 0.0]
                    tx, ty = float(at[0]), float(at[1])
                    if (lbl in tt or tt == lbl) and (bb[0] - 400.0 <= tx <= bb[2] + 400.0) and (bb[1] - 400.0 <= ty <= bb[3] + 400.0):
                        hit_pt = (lbl, tx, ty)
                        break
                if hit_pt is not None:
                    pts.append(hit_pt)
            dx_b, dy_b = bb[2] - bb[0], bb[3] - bb[1]
            split_axis = "X" if dx_b >= dy_b else "Y"
            if len(pts) == 2 and math.hypot(pts[0][1] - pts[1][1], pts[0][2] - pts[1][2]) >= 1200.0:
                if abs(pts[0][1] - pts[1][1]) >= abs(pts[0][2] - pts[1][2]):
                    split_axis = "X"
                    raw_mid = (pts[0][1] + pts[1][1]) * 0.5
                    lo_first = pts[0][0] if pts[0][1] <= pts[1][1] else pts[1][0]
                    hi_first = pts[1][0] if pts[0][1] <= pts[1][1] else pts[0][0]
                else:
                    split_axis = "Y"
                    raw_mid = (pts[0][2] + pts[1][2]) * 0.5
                    lo_first = pts[0][0] if pts[0][2] <= pts[1][2] else pts[1][0]
                    hi_first = pts[1][0] if pts[0][2] <= pts[1][2] else pts[0][0]
            else:
                raw_mid = (bb[0] + bb[2]) * 0.5 if split_axis == "X" else (bb[1] + bb[3]) * 0.5
                lo_first, hi_first = bed_labels[0], bed_labels[1]
            if split_axis == "X":
                cut = bb[0] + round((raw_mid - bb[0]) / 455.0) * 455.0
                cut = max(bb[0] + 910.0, min(bb[2] - 910.0, cut))
                frac = (cut - bb[0]) / max(dx_b, 1.0)
                bb_a, bb_b = [bb[0], bb[1], cut, bb[3]], [cut, bb[1], bb[2], bb[3]]
            else:
                cut = bb[1] + round((raw_mid - bb[1]) / 455.0) * 455.0
                cut = max(bb[1] + 910.0, min(bb[3] - 910.0, cut))
                frac = (cut - bb[1]) / max(dy_b, 1.0)
                bb_a, bb_b = [bb[0], bb[1], bb[2], cut], [bb[0], cut, bb[2], bb[3]]
            if 0.25 <= frac <= 0.75:
                split_out.append({
                    **it,
                    "ref": f"{it['ref']}_a",
                    "names": [lo_first],
                    "primaryName": lo_first,
                    "zoneKind": "habitable",
                    "areaM2": round(it["areaM2"] * frac, 2),
                    "bbox": bb_a,
                    "polygon": [[bb_a[0], bb_a[1]], [bb_a[2], bb_a[1]], [bb_a[2], bb_a[3]], [bb_a[0], bb_a[3]]],
                    "subPolygons": [[[bb_a[0], bb_a[1]], [bb_a[2], bb_a[1]], [bb_a[2], bb_a[3]], [bb_a[0], bb_a[3]]]],
                    "subBboxes": [list(bb_a)],
                })
                split_out.append({
                    **it,
                    "ref": f"{it['ref']}_b",
                    "names": [hi_first],
                    "primaryName": hi_first,
                    "zoneKind": "habitable",
                    "areaM2": round(it["areaM2"] * (1.0 - frac), 2),
                    "bbox": bb_b,
                    "polygon": [[bb_b[0], bb_b[1]], [bb_b[2], bb_b[1]], [bb_b[2], bb_b[3]], [bb_b[0], bb_b[3]]],
                    "subPolygons": [[[bb_b[0], bb_b[1]], [bb_b[2], bb_b[1]], [bb_b[2], bb_b[3]], [bb_b[0], bb_b[3]]]],
                    "subBboxes": [list(bb_b)],
                })
                continue
        split_out.append(it)
    items = split_out

    # 2. Absorb small storage / closet / pantry alcoves into best adjacent lived-in room
    def _merge_into(parent: dict[str, Any], child: dict[str, Any], new_name: str | None = None) -> None:
        pb, cb = parent["bbox"], child["bbox"]
        parent["bbox"] = [min(pb[0], cb[0]), min(pb[1], cb[1]), max(pb[2], cb[2]), max(pb[3], cb[3])]
        parent["areaM2"] = round(parent["areaM2"] + child["areaM2"], 2)
        parent["names"] = list(dict.fromkeys(parent["names"] + child["names"]))
        parent["openRefs"] = (parent["openRefs"] | child["openRefs"]) - {parent["ref"], child["ref"]}
        parent["subPolygons"] = list(parent.get("subPolygons") or []) + list(child.get("subPolygons") or [])
        parent["subBboxes"] = list(parent.get("subBboxes") or [list(pb)]) + list(child.get("subBboxes") or [list(cb)])
        # Drop stale concave polygon when merged with a rectangle so PDF tint stays clean & full
        parent["polygon"] = []
        if new_name:
            parent["primaryName"] = new_name

    changed = True
    while changed and len(items) > 1:
        changed = False
        small_idx = next(
            (i for i, it in enumerate(items) if _is_small_absorbable_storage(it["primaryName"], it["areaM2"])),
            None,
        )
        if small_idx is None:
            break
        child = items[small_idx]
        cn = child["primaryName"]
        best_j = None
        best_score = (-1, -1, -1.0)
        for j, cand in enumerate(items):
            if j == small_idx:
                continue
            elen = _shared_edge_len_bbox(child["bbox"], cand["bbox"])
            is_open = cand["ref"] in child["openRefs"] or child["ref"] in cand["openRefs"]
            if not is_open and elen < 250.0:
                continue
            # Never absorb into another tiny storage room if a lived-in room touches
            cand_live = 0 if _is_small_absorbable_storage(cand["primaryName"], cand["areaM2"]) else 1
            pref = 0
            c_name = cand["primaryName"]
            if any(k in cn for k in ("パントリー", "食品庫")) and "LDK" in c_name:
                pref = 4
            elif any(k in cn for k in ("土間収納", "SCL", "SIC", "玄関収納")) and ("玄関" in c_name or "ホール" in c_name):
                pref = 4
            elif ("クローゼット" in cn or cn.upper() == "CL") and cand["zoneKind"] == "habitable":
                pref = 3
            elif "階段下" in cn and ("ホール" in c_name or "階段" in c_name):
                pref = 3
            elif "埋込収納" in cn and any(k in c_name for k in ("トイレ", "WC", "洗面", "UT", "ユーティリティ")):
                pref = 4
            elif cand["zoneKind"] == "habitable":
                pref = 2
            score = (1 if is_open else 0, cand_live * 10 + pref, elen)
            if score > best_score:
                best_score = score
                best_j = j
        if best_j is not None:
            _merge_into(items[best_j], child)
            items.pop(small_idx)
            changed = True
        else:
            break

    # 3. Merge open 1F `玄関` + small `ホール` (< 5.0 m²) into `玄関・ホール`
    if story_id == "1F" and len(items) > 1:
        ent_i = next((i for i, it in enumerate(items) if it["primaryName"] == "玄関"), None)
        hall_i = next(
            (i for i, it in enumerate(items) if it["primaryName"] in ("ホール", "ホールA") and it["areaM2"] < 6.5),
            None,
        )
        if ent_i is not None and hall_i is not None and ent_i != hall_i:
            ent_r, hall_r = items[ent_i], items[hall_i]
            elen = _shared_edge_len_bbox(ent_r["bbox"], hall_r["bbox"])
            is_open = hall_r["ref"] in ent_r["openRefs"] or ent_r["ref"] in hall_r["openRefs"]
            if is_open or elen >= 750.0:
                _merge_into(ent_r, hall_r, new_name="玄関・ホール")
                ent_r["zoneKind"] = "non-habitable"
                items.pop(hall_i)

    # Re-ensure primaryName -> zoneKind consistency (e.g. merged `L・D・K` becomes habitable!)
    for it in items:
        pn = it["primaryName"]
        if any(k in pn for k in ("LDK", "リビング", "ダイニング", "キッチン", "洋室", "和室", "主寝室", "寝室", "書斎", "フリースペース")):
            it["zoneKind"] = "habitable"
        elif any(k in pn for k in ("浴室", "UB")):
            it["zoneKind"] = "bath"
        elif "階段" in pn:
            it["zoneKind"] = "stair"
    return items


def extract_building_model(
    building_ir: dict[str, Any],
    uvalue_res: dict[str, Any],
    params: dict[str, Any] | None = None,
) -> BuildingModel:
    """Build unified 3D multi-story thermal/airflow zone model from L3 Building IR."""
    params = params or {}
    comp = uvalue_res.get("components") or {}
    u_wall = float((comp.get("wall") or {}).get("u", 0.26))
    u_win = float((comp.get("window") or {}).get("u", 1.15))
    eta_c = float((comp.get("window") or {}).get("etaC", 0.45))
    u_roof = float((comp.get("roof") or {}).get("u", 0.18))
    u_overhang = float((comp.get("overhangFloor") or {}).get("u", 0.24))
    u_fnd = float((comp.get("foundation") or {}).get("u", 0.34))

    winter_out = float(uvalue_res.get("winterOutdoorC", 3.9))
    summer_out = float(uvalue_res.get("summerOutdoorC", 34.8))

    asm = building_ir.get("assembly") or {}
    stories = asm.get("stories") if isinstance(asm, dict) else None
    raw_stories: list[dict[str, Any]] = []
    if stories:
        raw_stories = [s for s in stories if s.get("kind") in ("floor", "attic")]
    if not raw_stories:
        for vi, v in enumerate(building_ir.get("views") or []):
            el = v.get("elements") or {}
            if el.get("rooms"):
                raw_stories.append({
                    "id": f"{vi + 1}F",
                    "kind": "floor",
                    "elevationFlMm": 500.0 + vi * 2850.0,
                    "ceilingHeightMm": 2400.0,
                    "bbox": v.get("bbox") or [0.0, 0.0, 7280.0, 3640.0],
                    "rooms": [
                        {
                            "ref": f"{vi + 1}F:{r.get('ref', 'room')}",
                            "names": r.get("names") or ["Room"],
                            "zoneKind": r.get("zoneKind", "habitable"),
                            "areaM2": r.get("area", 10.0),
                            "bbox": r.get("bbox") or [0.0, 0.0, 3640.0, 3640.0],
                            "polygon": r.get("polygon") or [],
                        }
                        for r in el.get("rooms") or []
                    ],
                    "walls": [
                        {
                            "a": w.get("a") or [0.0, 0.0],
                            "b": w.get("b") or [0.0, 0.0],
                            "exterior": bool(w.get("exterior")),
                        }
                        for w in el.get("walls") or []
                    ],
                })

    floor_ids = [str(s.get("id", "1F")) for s in raw_stories]
    top_story_id = floor_ids[-1] if floor_ids else "1F"
    bottom_story_id = floor_ids[0] if floor_ids else "1F"

    # Precompute story footprints (including voids/stairs) to determine 1F lower roof (下屋) & 2F overhang
    story_all_bboxes: dict[str, list[list[float]]] = {}
    for st in raw_stories:
        sid = str(st.get("id", "1F"))
        bbs = [
            [float(x) for x in (r.get("bbox") or [0.0, 0.0, 3640.0, 3640.0])]
            for r in (st.get("rooms") or [])
            if str(r.get("zoneKind", "habitable")) != "exterior"
        ]
        story_all_bboxes[sid] = bbs

    rooms: list[RoomZone] = []
    story_rooms_map: dict[str, list[RoomZone]] = {}
    conduction_links: list[ConductionLink] = []
    base_openings: list[AirOpening] = []

    node_counter = 1
    for st_pos, st in enumerate(raw_stories):
        sid = str(st.get("id", "1F"))
        z_floor = float(st.get("elevationFlMm") or 500.0) / 1000.0
        ch_m = float(st.get("ceilingHeightMm") or 2400.0) / 1000.0
        s_bbox = st.get("bbox") or [0.0, 0.0, 7280.0, 3640.0]
        ext_walls = [w for w in (st.get("walls") or []) if w.get("exterior")]

        upper_bbs: list[list[float]] = []
        for ust in raw_stories[st_pos + 1 :]:
            upper_bbs.extend(story_all_bboxes.get(str(ust.get("id", "")), []))
        lower_bbs: list[list[float]] = []
        if st_pos > 0:
            lower_bbs = story_all_bboxes.get(str(raw_stories[st_pos - 1].get("id", "")), [])

        scx = (s_bbox[0] + s_bbox[2]) / 2.0
        scy = (s_bbox[1] + s_bbox[3]) / 2.0

        s_list: list[RoomZone] = []
        raw_texts_ir = list(building_ir.get("texts") or [])
        s_src_base = str(st.get("sourceFile") or "")
        s_off = (st.get("registration") or {}).get("offset") or [0.0, 0.0]
        s_texts_reg: list[dict[str, Any]] = []
        for tv in raw_texts_ir:
            if s_src_base and tv.get("sourceFile") and not str(tv["sourceFile"]).endswith(s_src_base.split("/")[-1]):
                continue
            at = tv.get("at") or [0.0, 0.0]
            s_texts_reg.append({"text": tv.get("text") or "", "at": [float(at[0]) + float(s_off[0]), float(at[1]) + float(s_off[1])]})
        consolidated_rooms = _consolidate_story_rooms(
            list(st.get("rooms") or []),
            list(st.get("openBoundaries") or []),
            s_texts_reg,
            sid,
        )
        # Keep consolidated lived-in rooms visible to downstream planner/PDF/XLSX when `building_ir` has assembly
        if isinstance(st, dict) and consolidated_rooms and params.get("consolidateRooms", True):
            st["consolidatedRooms"] = [
                {
                    "ref": cr["ref"],
                    "names": [cr["primaryName"]],
                    "rawNames": cr["names"],
                    "zoneKind": cr["zoneKind"],
                    "areaM2": cr["areaM2"],
                    "bbox": cr["bbox"],
                    "polygon": cr["polygon"],
                }
                for cr in consolidated_rooms
            ]
        for r in consolidated_rooms:
            zk = str(r.get("zoneKind", "habitable"))
            if zk in ("void", "exterior"):
                continue
            bb = [float(x) for x in (r.get("bbox") or [0.0, 0.0, 3640.0, 3640.0])]
            area = max(float(r.get("areaM2") or r.get("area") or 6.0), 1.0)
            cx = (bb[0] + bb[2]) / 2.0
            cy = (bb[1] + bb[3]) / 2.0
            names = r.get("names") or ["Room"]
            rname = str(r.get("primaryName") or _pick_primary_room_name(names, area))

            ext_sides: dict[str, tuple[float, tuple[float, float]]] = {}
            tol_edge = 350.0
            if abs(bb[3] - s_bbox[3]) <= tol_edge or any(
                abs(((w["a"][1] + w["b"][1]) / 2.0) - bb[3]) <= tol_edge
                and min(bb[2], max(w["a"][0], w["b"][0])) - max(bb[0], min(w["a"][0], w["b"][0])) >= 400.0
                for w in ext_walls
            ):
                ext_sides["N"] = ((bb[2] - bb[0]) / 1000.0, (cx, max(bb[1] + 200.0, bb[3] - 180.0)))
            if abs(bb[1] - s_bbox[1]) <= tol_edge or any(
                abs(((w["a"][1] + w["b"][1]) / 2.0) - bb[1]) <= tol_edge
                and min(bb[2], max(w["a"][0], w["b"][0])) - max(bb[0], min(w["a"][0], w["b"][0])) >= 400.0
                for w in ext_walls
            ):
                ext_sides["S"] = ((bb[2] - bb[0]) / 1000.0, (cx, min(bb[3] - 200.0, bb[1] + 180.0)))
            if abs(bb[2] - s_bbox[2]) <= tol_edge or any(
                abs(((w["a"][0] + w["b"][0]) / 2.0) - bb[2]) <= tol_edge
                and min(bb[3], max(w["a"][1], w["b"][1])) - max(bb[1], min(w["a"][1], w["b"][1])) >= 400.0
                for w in ext_walls
            ):
                ext_sides["E"] = ((bb[3] - bb[1]) / 1000.0, (max(bb[0] + 200.0, bb[2] - 180.0), cy))
            if abs(bb[0] - s_bbox[0]) <= tol_edge or any(
                abs(((w["a"][0] + w["b"][0]) / 2.0) - bb[0]) <= tol_edge
                and min(bb[3], max(w["a"][1], w["b"][1])) - max(bb[1], min(w["a"][1], w["b"][1])) >= 400.0
                for w in ext_walls
            ):
                ext_sides["W"] = ((bb[3] - bb[1]) / 1000.0, (min(bb[2] - 200.0, bb[0] + 180.0), cy))

            ext_wall_m2_by_ori: dict[str, float] = {}
            win_m2_by_ori: dict[str, float] = {}
            has_ext = bool(ext_sides)
            primary_ori = None
            win_pt = (cx, bb[1] + 200.0)
            best_win_rank = -1.0
            for ori, (l_m, pt) in ext_sides.items():
                gross = l_m * ch_m
                win_ratio = 0.22 if ori == "S" else (0.14 if ori in ("E", "W") else 0.08)
                win_a = gross * win_ratio
                ext_wall_m2_by_ori[ori] = max(0.0, gross - win_a)
                win_m2_by_ori[ori] = win_a
                rank = win_a * (1.4 if ori == "S" else 1.0)
                if rank > best_win_rank:
                    best_win_rank = rank
                    primary_ori = ori
                    win_pt = pt

            if primary_ori == "S":
                exit_pt = (cx, max(bb[1] + 250.0, bb[3] - 200.0))
            elif primary_ori == "N":
                exit_pt = (cx, min(bb[3] - 250.0, bb[1] + 200.0))
            elif primary_ori == "E":
                exit_pt = (min(bb[2] - 250.0, bb[0] + 200.0), cy)
            elif primary_ori == "W":
                exit_pt = (max(bb[0] + 250.0, bb[2] - 200.0), cy)
            else:
                exit_pt = (bb[0] + 250.0 if cx >= scx else bb[2] - 250.0, cy)

            if sid == top_story_id:
                roof_m2 = area
            else:
                cov_above = min(area, sum(_bbox_overlap_area_m2(bb, ubb) for ubb in upper_bbs))
                roof_m2 = max(0.0, area - cov_above)

            if st_pos > 0:
                cov_below = min(area, sum(_bbox_overlap_area_m2(bb, lbb) for lbb in lower_bbs))
                overhang_m2 = max(0.0, area - cov_below)
            else:
                overhang_m2 = 0.0

            fnd_m2 = area if sid == bottom_story_id else 0.0
            gain_w = 120.0 if zk == "habitable" else 25.0

            rz = RoomZone(
                idx=node_counter,
                ref=str(r.get("ref", f"{sid}:room:{node_counter}")),
                name=rname,
                story=sid,
                zone_kind=zk,
                area_m2=area,
                volume_m3=round(area * ch_m, 2),
                ch_m=ch_m,
                z_floor_m=z_floor,
                z_mid_m=z_floor + ch_m * 0.5,
                bbox_mm=bb,
                polygon_mm=r.get("polygon") or [],
                centroid_mm=(cx, cy),
                ext_wall_m2_by_ori=ext_wall_m2_by_ori,
                win_m2_by_ori=win_m2_by_ori,
                has_exterior=has_ext,
                primary_ext_ori=primary_ori,
                window_pt_mm=win_pt,
                exit_pt_mm=exit_pt,
                roof_m2=roof_m2,
                overhang_m2=overhang_m2,
                floor_gnd_m2=fnd_m2,
                ua_out_wk=0.0,
                ua_gnd_wk=0.0,
                solar_win_w_factor=0.0,
                internal_gain_w=gain_w,
                sub_polygons_mm=list(r.get("subPolygons") or []),
                sub_bboxes_mm=list(r.get("subBboxes") or [bb]),
            )
            rooms.append(rz)
            s_list.append(rz)
            node_counter += 1

        story_rooms_map[sid] = s_list

        # Same-story adjacent room conduction & doorway airflow + refine exit_pt toward corridor/stair/hall
        for i in range(len(s_list)):
            for j in range(i + 1, len(s_list)):
                ra, rb = s_list[i], s_list[j]
                ov = _room_overlap_edge(ra.bbox_mm, rb.bbox_mm)
                if ov is None:
                    continue
                slen_mm, mid_pt = ov
                ua_part = 2.0 * (slen_mm / 1000.0) * ra.ch_m
                conduction_links.append(ConductionLink(ra.idx, rb.idx, ua_part))
                both_open = (
                    (ra.zone_kind in ("stair", "non-habitable") and rb.zone_kind in ("stair", "non-habitable"))
                    or ("階段" in ra.name or "階段" in rb.name or "ホール" in ra.name or "ホール" in rb.name or "廊下" in ra.name or "廊下" in rb.name)
                )
                open_a = 0.45 if both_open else 0.035
                base_openings.append(
                    AirOpening(ra.idx, rb.idx, open_a, (ra.z_mid_m + rb.z_mid_m) / 2.0, 2.0, f"{ra.ref}<->{rb.ref}")
                )
                if rb.zone_kind in ("stair", "non-habitable") or "階段" in rb.name or "ホール" in rb.name:
                    ra.exit_pt_mm = mid_pt
                if ra.zone_kind in ("stair", "non-habitable") or "階段" in ra.name or "ホール" in ra.name:
                    rb.exit_pt_mm = mid_pt

        for r in s_list:
            crack_a = max(0.0012, 0.0002 * r.area_m2)
            base_openings.append(AirOpening(0, r.idx, crack_a, r.z_mid_m, 1.5, f"ext_crack_{r.ref}"))

    # Reconcile room-level wall, window, roof, overhang, and foundation areas with L3 envelope UA
    if rooms:
        target_wall = float((comp.get("wall") or {}).get("areaM2", 0.0))
        target_win = float((comp.get("window") or {}).get("areaM2", 0.0))
        target_roof = float((comp.get("roof") or {}).get("areaM2", 0.0))
        target_overhang = float((comp.get("overhangFloor") or {}).get("areaM2", 0.0))
        target_fnd = float((comp.get("foundation") or {}).get("areaM2", 0.0))

        raw_wall_sum = sum(sum(r.ext_wall_m2_by_ori.values()) for r in rooms)
        if raw_wall_sum > 0.0 and target_wall > 0.0:
            w_scale = target_wall / raw_wall_sum
            for r in rooms:
                for ori in list(r.ext_wall_m2_by_ori.keys()):
                    r.ext_wall_m2_by_ori[ori] = round(r.ext_wall_m2_by_ori[ori] * w_scale, 3)

        raw_win_sum = sum(sum(r.win_m2_by_ori.values()) for r in rooms)
        if raw_win_sum > 0.0 and target_win > 0.0:
            g_scale = target_win / raw_win_sum
            for r in rooms:
                for ori in list(r.win_m2_by_ori.keys()):
                    r.win_m2_by_ori[ori] = round(r.win_m2_by_ori[ori] * g_scale, 3)

        raw_roof_sum = sum(r.roof_m2 for r in rooms)
        if raw_roof_sum > 0.0 and target_roof > 0.0:
            rf_scale = target_roof / raw_roof_sum
            for r in rooms:
                r.roof_m2 = round(r.roof_m2 * rf_scale, 3)
        elif target_roof > 0.0:
            top_rooms = [r for r in rooms if r.story == top_story_id] or rooms
            top_a = sum(r.area_m2 for r in top_rooms)
            for r in top_rooms:
                r.roof_m2 = round(target_roof * (r.area_m2 / max(top_a, 1e-6)), 3)

        raw_oh_sum = sum(r.overhang_m2 for r in rooms)
        if raw_oh_sum > 0.0 and target_overhang > 0.0:
            oh_scale = target_overhang / raw_oh_sum
            for r in rooms:
                r.overhang_m2 = round(r.overhang_m2 * oh_scale, 3)
        elif target_overhang <= 0.0:
            for r in rooms:
                r.overhang_m2 = 0.0

        bot_rooms = story_rooms_map.get(bottom_story_id, [])
        raw_fnd_sum = sum(r.floor_gnd_m2 for r in bot_rooms)
        if raw_fnd_sum > 0.0 and target_fnd > 0.0:
            f_scale = target_fnd / raw_fnd_sum
            for r in bot_rooms:
                r.floor_gnd_m2 = round(r.floor_gnd_m2 * f_scale, 3)

        for r in rooms:
            ua_out = (
                sum(r.ext_wall_m2_by_ori.values()) * u_wall
                + sum(r.win_m2_by_ori.values()) * u_win
                + r.roof_m2 * u_roof
                + r.overhang_m2 * u_overhang
            )
            r.ua_out_wk = round(ua_out, 4)
            r.solar_win_w_factor = round(
                sum(
                    r.win_m2_by_ori.get(o, 0.0) * SOLAR_PEAK_W_M2.get(o, 260.0) * eta_c
                    for o in r.win_m2_by_ori
                ),
                2,
            )

    # Vertical links between stories (吹抜 void shafts, 階段 stairs, floor-ceiling slabs)
    room_by_ref = {r.ref: r for r in rooms}
    explicit_fc_pairs: set[tuple[int, int]] = set()
    void_area_total = 0.0
    void_pairs: list[tuple[int, int, float]] = []

    for vl in (asm.get("verticalLinks") or []) if isinstance(asm, dict) else []:
        vkind = vl.get("kind")
        ov_area = float(vl.get("overlapAreaM2") or 0.0)
        if ov_area <= 0.0:
            continue
        low_refs = [rf for rf in (vl.get("lowerRooms") or []) if rf in room_by_ref]
        high_refs = [rf for rf in (vl.get("upperRooms") or []) if rf in room_by_ref]
        low_sid = str(vl.get("lowerStory", "1F"))
        high_sid = str(vl.get("upperStory", "2F"))

        if vkind == "void":
            src_low = low_refs or [r.ref for r in story_rooms_map.get(low_sid, [])[:1]]
            src_high = [r.ref for r in story_rooms_map.get(high_sid, [])]
            if src_low and src_high:
                r1 = room_by_ref[src_low[0]]
                r2 = min(
                    [room_by_ref[h] for h in src_high],
                    key=lambda ru: _dist(ru.centroid_mm, r1.centroid_mm),
                )
                shaft_a = min(max(ov_area * 0.45, 0.35), 2.5)
                base_openings.append(AirOpening(r1.idx, r2.idx, shaft_a, (r1.z_mid_m + r2.z_mid_m) / 2.0, 2.0, "void_shaft"))
                # Natural buoyancy two-way counterflow exchange across open 吹抜 shaft
                conduction_links.append(ConductionLink(r1.idx, r2.idx, 25.0 * ov_area))
                explicit_fc_pairs.add((r1.idx, r2.idx))
                void_area_total += ov_area
                void_pairs.append((r1.idx, r2.idx, ov_area))
        elif vkind == "stair":
            src_low = [r for r in story_rooms_map.get(low_sid, []) if r.zone_kind == "stair" or "階段" in r.name]
            src_high = [r for r in story_rooms_map.get(high_sid, []) if r.zone_kind == "stair" or "階段" in r.name]
            if not src_low:
                src_low = story_rooms_map.get(low_sid, [])[:1]
            if not src_high:
                src_high = story_rooms_map.get(high_sid, [])[:1]
            if src_low and src_high:
                r1, r2 = src_low[0], src_high[0]
                base_openings.append(AirOpening(r1.idx, r2.idx, 0.90, (r1.z_mid_m + r2.z_mid_m) / 2.0, 2.0, "stair_shaft"))
                conduction_links.append(ConductionLink(r1.idx, r2.idx, 16.0 * ov_area))
                explicit_fc_pairs.add((r1.idx, r2.idx))
        elif vkind == "floor-ceiling":
            for lr in low_refs:
                for hr in high_refs:
                    r1, r2 = room_by_ref[lr], room_by_ref[hr]
                    conduction_links.append(ConductionLink(r1.idx, r2.idx, 1.15 * ov_area / max(len(low_refs) * len(high_refs), 1)))
                    explicit_fc_pairs.add((r1.idx, r2.idx))

    # Automatic floor-ceiling slab conduction for overlapping story bboxes not yet linked
    for k in range(len(raw_stories) - 1):
        s_low = story_rooms_map.get(str(raw_stories[k].get("id", "")), [])
        s_high = story_rooms_map.get(str(raw_stories[k + 1].get("id", "")), [])
        for r1 in s_low:
            for r2 in s_high:
                if (r1.idx, r2.idx) in explicit_fc_pairs:
                    continue
                ov_m2 = _bbox_overlap_area_m2(r1.bbox_mm, r2.bbox_mm)
                if ov_m2 > 0.2:
                    conduction_links.append(ConductionLink(r1.idx, r2.idx, 1.15 * ov_m2))

    # Underfloor plenum ("床下") for 1F passive/underfloor heating + floor grille paths
    has_underfloor = bool(params.get("underfloorHeating", True)) and bool(story_rooms_map.get(bottom_story_id))
    underfloor_idx: int | None = None
    underfloor_gnd_ua_wk = 0.0
    underfloor_1f_cond: list[tuple[int, float]] = []

    if has_underfloor:
        underfloor_idx = node_counter
        node_counter += 1
        base_openings.append(AirOpening(0, underfloor_idx, 0.0025, 0.2, 1.5, "underfloor_crack"))
        for r in story_rooms_map.get(bottom_story_id, []):
            underfloor_gnd_ua_wk += r.floor_gnd_m2 * u_fnd
            fan_grille_ua = 14.0 if r.zone_kind != "bath" else 0.0
            underfloor_1f_cond.append((r.idx, 4.2 * r.area_m2 + fan_grille_ua))
    else:
        for r in story_rooms_map.get(bottom_story_id, []):
            r.ua_gnd_wk = round(r.floor_gnd_m2 * u_fnd, 4)

    return BuildingModel(
        rooms=rooms,
        has_underfloor=has_underfloor,
        underfloor_idx=underfloor_idx,
        total_nodes=node_counter - 1,
        base_openings=base_openings,
        conduction_links=conduction_links,
        underfloor_gnd_ua_wk=round(underfloor_gnd_ua_wk, 4),
        underfloor_1f_cond=underfloor_1f_cond,
        u_wall=u_wall,
        u_win=u_win,
        u_roof=u_roof,
        u_overhang=u_overhang,
        u_fnd=u_fnd,
        eta_c=eta_c,
        winter_outdoor_c=winter_out,
        summer_outdoor_c=summer_out,
        void_area_m2=round(void_area_total, 2),
        void_pairs=void_pairs,
    )


def _solve_airflow(
    n: int,
    openings: list[AirOpening],
    temps: list[float],  # length n+1, index 0 = outdoor
    mech_exhaust_m3h: list[float],  # positive = exhaust from zone -> outdoor
) -> tuple[list[list[float]], list[dict[str, Any]]]:
    """Solve coupled pressure & stack-effect airflow network via damped Newton-Raphson."""
    p = [0.0] * (n + 1)
    T_out_K = temps[0] + 273.15
    q_edge = [0.0] * len(openings)

    for _it in range(60):
        qx = [0.0] * (n + 1)
        J = [[0.0] * n for _ in range(n)]
        rhs = [0.0] * n
        for k, op in enumerate(openings):
            i, j = op.to_idx, op.from_idx
            pt_j = 353.25 * op.z_m * (1.0 / T_out_K - 1.0 / (temps[j] + 273.15)) if j > 0 else 0.0
            pt_i = 353.25 * op.z_m * (1.0 / T_out_K - 1.0 / (temps[i] + 273.15)) if i > 0 else 0.0
            dp = (p[j] + pt_j) - (p[i] + pt_i)
            sgn = 1.0 if dp >= 0.0 else -1.0
            adp = max(abs(dp), 1e-6)
            flow_rate = 3600.0 * 4.0 * op.area_m2 * sgn * (adp ** (1.0 / op.n_law))
            deriv = 3600.0 * 4.0 * op.area_m2 / op.n_law * (adp ** (1.0 / op.n_law - 1.0))
            q_edge[k] = flow_rate
            if i > 0:
                qx[i] += flow_rate
                rhs[i - 1] -= flow_rate
                J[i - 1][i - 1] += deriv
                if j > 0:
                    J[i - 1][j - 1] -= deriv
            if j > 0:
                qx[j] -= flow_rate
                rhs[j - 1] += flow_rate
                J[j - 1][j - 1] += deriv
                if i > 0:
                    J[j - 1][i - 1] -= deriv

        for z in range(1, n + 1):
            qx[z] -= mech_exhaust_m3h[z]
            rhs[z - 1] += mech_exhaust_m3h[z]
            J[z - 1][z - 1] += 1e-4

        if all(abs(qx[z]) < 0.15 for z in range(1, n + 1)):
            break
        dp_vec = _solve_linear(J, rhs)
        for z in range(1, n + 1):
            p[z] -= 0.55 * dp_vec[z - 1]

    qr = [[0.0] * (n + 1) for _ in range(n + 1)]
    flows_out: list[dict[str, Any]] = []
    for k, op in enumerate(openings):
        q = q_edge[k]
        src, dst = (op.from_idx, op.to_idx) if q >= 0.0 else (op.to_idx, op.from_idx)
        mag = abs(q)
        qr[src][dst] += mag
        if op.from_idx != 0 and op.to_idx != 0 and mag >= 0.5:
            flows_out.append({"from": src, "to": dst, "name": op.name, "m3h": round(mag, 1)})
    return qr, flows_out


def _solve_energy(
    model: BuildingModel,
    mode: str,
    qr: list[list[float]],
    mech_exhaust_m3h: list[float],
    hvac_cfg: dict[str, Any],
) -> tuple[list[float], dict[int, float], float]:
    """Solve linear steady energy balance with heating/cooling capacity clamp & BAQOOL guards."""
    # Support both flat `hvac_cfg` and nested `hvac_cfg["hvac"]` keys seamlessly
    if isinstance(hvac_cfg.get("hvac"), dict):
        merged_cfg = dict(hvac_cfg["hvac"])
        for k, v in hvac_cfg.items():
            if k != "hvac":
                merged_cfg[k] = v
        hvac_cfg = merged_cfg
    n = model.total_nodes
    T_out = model.winter_outdoor_c if mode == "heating" else model.summer_outdoor_c
    T_g = float(hvac_cfg.get("groundTempC", 13.0 if mode == "heating" else 22.0))
    shading = float(hvac_cfg.get("solarShadingFactor", 0.45 if mode == "cooling" else 0.12))

    K = [[0.0] * n for _ in range(n)]
    b_base = [0.0] * n

    def add_cond(a: int, b: int, ua: float) -> None:
        K[a - 1][a - 1] -= ua
        K[b - 1][b - 1] -= ua
        K[a - 1][b - 1] += ua
        K[b - 1][a - 1] += ua

    for cl in model.conduction_links:
        add_cond(cl.a_idx, cl.b_idx, cl.ua_wk)
    for r_idx, ua in model.underfloor_1f_cond:
        if model.underfloor_idx is not None:
            add_cond(model.underfloor_idx, r_idx, ua)

    for r in model.rooms:
        i = r.idx - 1
        K[i][i] -= (r.ua_out_wk + r.ua_gnd_wk)
        solar_w = r.solar_win_w_factor * shading
        b_base[i] -= r.ua_gnd_wk * (T_g - T_out) + r.internal_gain_w + solar_w

    if model.underfloor_idx is not None:
        ui = model.underfloor_idx - 1
        K[ui][ui] -= model.underfloor_gnd_ua_wk
        b_base[ui] -= model.underfloor_gnd_ua_wk * (T_g - T_out)

    # Advection (upwind enthalpy transport)
    for src in range(0, n + 1):
        for dst in range(0, n + 1):
            if src == dst:
                continue
            c_m3h = HEAT_CAPACITY_M3H_WK * qr[src][dst]
            if c_m3h <= 0.0:
                continue
            if dst > 0:
                K[dst - 1][dst - 1] -= c_m3h
                if src > 0:
                    K[dst - 1][src - 1] += c_m3h
        if src > 0 and mech_exhaust_m3h[src] > 0.0:
            K[src - 1][src - 1] -= HEAT_CAPACITY_M3H_WK * mech_exhaust_m3h[src]

    setpoint_c = float(hvac_cfg.get("heatingSetpointC" if mode == "heating" else "coolingSetpointC", 22.0 if mode == "heating" else 26.0))
    if mode == "heating":
        hab_1f = [r for r in model.rooms if r.story == "1F" and r.zone_kind == "habitable"]
        hab_any = [r for r in model.rooms if r.zone_kind == "habitable"]
        if model.has_underfloor and model.underfloor_idx is not None:
            src_node = model.underfloor_idx
            ctrl_room = max(hab_1f, key=lambda r: r.area_m2) if hab_1f else (hab_any[0] if hab_any else None)
            ctrl_node = ctrl_room.idx if ctrl_room else src_node
            target_set = setpoint_c
        else:
            ctrl_room = max(hab_1f or hab_any or model.rooms, key=lambda r: r.area_m2)
            src_node = ctrl_room.idx
            ctrl_node = src_node
            target_set = setpoint_c

        # Passive whole-house indoor air mixing across open interior doorways
        for i in range(len(model.rooms)):
            for j in range(i + 1, len(model.rooms)):
                ra, rb = model.rooms[i], model.rooms[j]
                d_m = _dist(ra.centroid_mm, rb.centroid_mm) / 1000.0 + (1.8 if ra.story != rb.story else 0.0)
                add_cond(ra.idx, rb.idx, 12.0 * math.exp(-d_m / 8.0))

        cap_w = float(hvac_cfg.get("heatingCapacityW", 6500.0))
        sign_limit = cap_w
        guard_blocked = False
    else:
        upper_hall = [
            r for r in model.rooms
            if r.story != "1F" and (r.zone_kind == "stair" or any(k in r.name for k in ("ホール", "廊下", "階段")))
        ]
        upper_rooms = [r for r in model.rooms if r.story != "1F" and r.zone_kind == "habitable"]
        pool = upper_hall or upper_rooms or [r for r in model.rooms if r.zone_kind == "habitable"] or model.rooms
        ac_room = max(pool, key=lambda r: r.area_m2) if pool else model.rooms[0]
        src_node = ac_room.idx
        ctrl_node = src_node
        target_set = setpoint_c
        cool_total_w = float(hvac_cfg.get("coolingCapacityW", 4500.0))
        shf = float(hvac_cfg.get("coolingSHF", 0.78))
        sign_limit = -(cool_total_w * shf)
        aux_1f_w = float(hvac_cfg.get("auxCooling1FW", 0.0) or 0.0)
        aux_node: int | None = None
        aux_cap_w = 0.0
        if aux_1f_w > 0.0:
            hab_1f = [r for r in model.rooms if r.story == "1F" and r.zone_kind == "habitable"]
            if hab_1f:
                ldk_aux = max(hab_1f, key=lambda r: r.area_m2)
                aux_node = ldk_aux.idx
                aux_cap_w = aux_1f_w * shf
        guard_blocked = model.has_underfloor and str(hvac_cfg.get("coolingZone", "")).lower() == "underfloor"
        # Summer circulation + downward cold-air sinking across 吹抜 / open doorways
        for r in model.rooms:
            if r.idx != src_node:
                d_m = _dist(r.centroid_mm, ac_room.centroid_mm) / 1000.0 + (1.6 if r.story != ac_room.story else 0.0)
                mix_ua = 35.0 * math.exp(-d_m / 9.0)
                add_cond(src_node, r.idx, mix_ua)
        for r1_idx, r2_idx, va in model.void_pairs:
            add_cond(r1_idx, r2_idx, 22.0 * va)

    if guard_blocked:
        theta = _solve_linear(K, b_base)
        temps = [T_out] + [T_out + th for th in theta]
        return temps, {i: 0.0 for i in range(1, n + 1)}, 0.0

    def solve_controlled(c_node: int, c_temp: float) -> list[float]:
        A_sp = [row + [0.0] for row in K]
        A_sp[src_node - 1][n] = 1.0  # + Q_ac in src_node energy balance
        set_row = [0.0] * (n + 1)
        set_row[c_node - 1] = 1.0
        A_sp.append(set_row)
        b_sp = list(b_base) + [c_temp - T_out]
        return _solve_linear(A_sp, b_sp)

    # For cooling with 1F auxiliary AC: apply proportional/clamped thermostat control toward `setpoint_c`
    q_aux_final = 0.0
    aux_proportional_active = False
    g_tstat = 450.0  # W/K proportional thermostat gain for 1F LDK aux AC
    t_set_th = setpoint_c - T_out
    if mode == "cooling" and not guard_blocked and aux_node is not None and aux_cap_w > 0.0:
        # First check baseline LDK temp with aux AC off
        sol_no_aux = solve_controlled(ctrl_node, target_set)
        q_main_0 = max(sign_limit, min(0.0, sol_no_aux[n]))
        b_test = list(b_base)
        b_test[src_node - 1] -= q_main_0
        th_no_aux = _solve_linear(K, b_test)
        t_ldk_0 = T_out + th_no_aux[aux_node - 1]
        if t_ldk_0 > setpoint_c:
            # Solve coupled with proportional thermostat `Q_aux = g_tstat * (T_ldk - setpoint_c)`
            K_save = K[aux_node - 1][aux_node - 1]
            b_save = b_base[aux_node - 1]
            K[aux_node - 1][aux_node - 1] -= g_tstat
            b_base[aux_node - 1] -= g_tstat * t_set_th
            sol_p = solve_controlled(ctrl_node, target_set)
            q_m_p = max(sign_limit, min(0.0, sol_p[n]))
            b_p = list(b_base)
            b_p[src_node - 1] -= q_m_p
            th_p = _solve_linear(K, b_p)
            q_aux_p = g_tstat * (th_p[aux_node - 1] - t_set_th)
            if q_aux_p > aux_cap_w:
                # Saturated at rated aux capacity
                K[aux_node - 1][aux_node - 1] = K_save
                b_base[aux_node - 1] = b_save + aux_cap_w
                q_aux_final = aux_cap_w
            elif q_aux_p <= 0.0:
                K[aux_node - 1][aux_node - 1] = K_save
                b_base[aux_node - 1] = b_save
                q_aux_final = 0.0
            else:
                q_aux_final = q_aux_p
                aux_proportional_active = True

    sol = solve_controlled(ctrl_node, target_set)
    q_ac = sol[n]

    # Safety cap on underfloor supply plenum temperature (<= 38.0C)
    max_uf_c = float(hvac_cfg.get("maxUnderfloorTempC", 38.0))
    if mode == "heating" and model.has_underfloor and model.underfloor_idx == src_node and ctrl_node != src_node:
        t_uf = T_out + sol[src_node - 1]
        if t_uf > max_uf_c and q_ac <= sign_limit:
            sol = solve_controlled(src_node, max_uf_c)
            q_ac = sol[n]

    clamped = False
    if mode == "heating":
        if q_ac < 0.0:
            q_ac = 0.0
            clamped = True
        elif q_ac > sign_limit:
            q_ac = sign_limit
            clamped = True
    else:
        if q_ac > 0.0:
            q_ac = 0.0
            clamped = True
        elif q_ac < sign_limit:
            q_ac = sign_limit
            clamped = True

    if clamped:
        b_cl = list(b_base)
        b_cl[src_node - 1] -= q_ac
        theta = _solve_linear(K, b_cl)
    else:
        theta = sol[:n]

    if aux_proportional_active and aux_node is not None:
        q_aux_final = max(0.0, g_tstat * (theta[aux_node - 1] - t_set_th))

    temps = [T_out] + [T_out + th for th in theta]
    ac_map = {src_node: round(q_ac, 1)}
    if mode == "cooling" and aux_node is not None and q_aux_final > 0.0:
        ac_map[aux_node] = round(-q_aux_final, 1)
    return temps, ac_map, round(q_ac - q_aux_final, 1)


def solve_room_subzones(
    room: RoomZone,
    macro_temp_c: float,
    outdoor_temp_c: float,
    grille_xy_mm: tuple[float, float],
    supply_air_m3h: float,
    supply_temp_c: float,
    mode: str,
    model: BuildingModel,
    solar_shading: float | None = None,
) -> dict[str, Any]:
    """Solve strictly energy-conserving horizontal 3-zone equal spatial split + arithmetic mean."""
    x0, y0, x1, y1 = float(room.bbox_mm[0]), float(room.bbox_mm[1]), float(room.bbox_mm[2]), float(room.bbox_mm[3])
    dx = max(1.0, x1 - x0)
    dy = max(1.0, y1 - y0)
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    aspect = max(dx, dy) / min(dx, dy)

    win_exit_dx = abs(room.window_pt_mm[0] - room.exit_pt_mm[0])
    win_exit_dy = abs(room.window_pt_mm[1] - room.exit_pt_mm[1])
    if aspect <= 1.65 and win_exit_dy > win_exit_dx + 100.0:
        split_axis = "Y"
    elif aspect <= 1.65 and win_exit_dx > win_exit_dy + 100.0:
        split_axis = "X"
    else:
        split_axis = "X" if dx >= dy else "Y"

    if split_axis == "X":
        labels = ["西", "中央", "東"]
        span_m = dx / 1000.0
        cross_w_m = dy / 1000.0
        centers = [(x0 + dx / 6.0, cy), (x0 + dx * 0.5, cy), (x0 + 5.0 * dx / 6.0, cy)]
        band0_oris = {"W", "NW", "SW"}
        band2_oris = {"E", "NE", "SE"}
    else:
        labels = ["南", "中央", "北"]
        span_m = dy / 1000.0
        cross_w_m = dx / 1000.0
        centers = [(cx, y0 + dy / 6.0), (cx, y0 + dy * 0.5), (cx, y0 + 5.0 * dy / 6.0)]
        band0_oris = {"S", "SE", "SW"}
        band2_oris = {"N", "NE", "NW"}

    d_exit_m = _dist(grille_xy_mm, room.exit_pt_mm) / 1000.0
    d_win_m = _dist(grille_xy_mm, room.window_pt_mm) / 1000.0
    has_active_supply = supply_air_m3h > 1.0 or (room.story == "1F" and model.has_underfloor)
    if has_active_supply:
        alpha_sc = min(0.55, max(0.05, 0.55 * math.exp(-d_exit_m / 1.15)))
    else:
        alpha_sc = 0.12

    # Partition macro envelope UA strictly so sum(ua_i) == ua_tot
    ua_tot = max(room.ua_out_wk, 0.0)
    ua_roof = min(ua_tot, room.roof_m2 * model.u_roof)
    ua_wall_win = max(0.0, ua_tot - ua_roof)

    dir_w = [0.0, 0.0, 0.0]
    for ori, area in (room.ext_wall_m2_by_ori or {}).items():
        w = max(0.0, float(area)) * max(model.u_wall, 0.05)
        if ori in band0_oris:
            dir_w[0] += w
        elif ori in band2_oris:
            dir_w[2] += w
        else:
            dir_w[0] += w / 3.0
            dir_w[1] += w / 3.0
            dir_w[2] += w / 3.0
    for ori, area in (room.win_m2_by_ori or {}).items():
        w = max(0.0, float(area)) * max(model.u_win, 0.2)
        if ori in band0_oris:
            dir_w[0] += w
        elif ori in band2_oris:
            dir_w[2] += w
        else:
            dir_w[0] += w / 3.0
            dir_w[1] += w / 3.0
            dir_w[2] += w / 3.0
    dw_sum = sum(dir_w)
    if dw_sum > 1e-9:
        env_frac = [v / dw_sum for v in dir_w]
    else:
        env_frac = [1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0]

    ua_band = [ua_roof / 3.0 + ua_wall_win * env_frac[i] for i in range(3)]
    ua_gnd = max(room.ua_gnd_wk, 0.0)
    ua_gnd_band = [ua_gnd / 3.0] * 3

    # Distribute solar gain by directional window exposure (fallback 1/3 each)
    sol_w = [0.0, 0.0, 0.0]
    for ori, area in (room.win_m2_by_ori or {}).items():
        w = max(0.0, float(area)) * SOLAR_PEAK_W_M2.get(ori, 200.0)
        if ori in band0_oris:
            sol_w[0] += w
        elif ori in band2_oris:
            sol_w[2] += w
        else:
            sol_w[0] += w / 3.0
            sol_w[1] += w / 3.0
            sol_w[2] += w / 3.0
    sw_sum = sum(sol_w)
    sol_frac = [v / sw_sum for v in sol_w] if sw_sum > 1e-9 else [1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0]

    T_g = 13.0 if mode == "heating" else 22.0
    q_gain = room.internal_gain_w
    shading = float(solar_shading) if solar_shading is not None else (0.45 if mode == "cooling" else 0.12)
    q_sol = room.solar_win_w_factor * shading

    # Exact net thermal supply entering this room from macro network
    q_net_supply = ua_tot * (macro_temp_c - outdoor_temp_c) + ua_gnd * (macro_temp_c - T_g) - q_sol - q_gain

    # Horizontal supply distribution from floor grille distance + exit short-circuit fraction (sum == 1.0)
    L_band = max(0.7, span_m / 3.0)
    raw_sup = [math.exp(-(_dist(grille_xy_mm, centers[i]) / 1000.0) / L_band) for i in range(3)]
    rs_sum = sum(raw_sup)
    w_sup = [v / rs_sum for v in raw_sup] if rs_sum > 1e-9 else [1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0]
    exit_idx = min(range(3), key=lambda i: _dist(room.exit_pt_mm, centers[i]))
    f_sup = [(1.0 - alpha_sc) * w_sup[i] + (alpha_sc if i == exit_idx else 0.0) for i in range(3)]

    # Equal macro enthalpy coupling and symmetric tridiagonal horizontal mixing (`0 <-> 1 <-> 2`)
    g_i = max(14.0, room.area_m2 * 1.35) / 3.0
    k_adj = max(2.0 * cross_w_m * room.ch_m, 5.0)

    d0 = ua_band[0] + ua_gnd_band[0] + g_i + k_adj
    d1 = ua_band[1] + ua_gnd_band[1] + g_i + 2.0 * k_adj
    d2 = ua_band[2] + ua_gnd_band[2] + g_i + k_adj
    A = [
        [-d0, k_adj, 0.0],
        [k_adj, -d1, k_adj],
        [0.0, k_adj, -d2],
    ]
    b = [
        -(ua_band[i] * outdoor_temp_c + ua_gnd_band[i] * T_g + g_i * macro_temp_c + sol_frac[i] * q_sol + (q_gain / 3.0) + f_sup[i] * q_net_supply)
        for i in range(3)
    ]
    t0, t1, t2 = _solve_linear(A, b)
    ts = (t0, t1, t2)
    t_avg = (t0 + t1 + t2) / 3.0
    t_min = min(ts)
    t_max = max(ts)
    horiz_dt = t_max - t_min

    # Energy conservation residual weight check: sum w_i * (T_i - T_macro) == 0
    residual_w = sum((ua_band[i] + ua_gnd_band[i] + g_i) * (ts[i] - macro_temp_c) for i in range(3))

    cold_draft = max(0.0, t_avg - t_min) if mode == "heating" else max(0.0, t_max - t_avg)
    if mode == "heating":
        pen_target = abs(22.0 - t_avg) * 10.0 + max(0.0, 20.0 - t_min) * 8.0 + horiz_dt * 6.0 + alpha_sc * 22.0
    else:
        pen_target = max(0.0, t_avg - 26.5) * 10.0 + max(0.0, t_max - 28.0) * 6.0 + horiz_dt * 4.5 + alpha_sc * 18.0
    score = round(max(0.0, min(100.0, 100.0 - pen_target)), 1)

    return {
        "subzoneModel": "horizontal_3split",
        "splitAxis": split_axis,
        "horizontalZoneLabels": labels,
        "horizontalZoneTempsC": [round(t0, 2), round(t1, 2), round(t2, 2)],
        "horizontalMeanTempC": round(t_avg, 2),
        "horizontalMinTempC": round(t_min, 2),
        "horizontalMaxTempC": round(t_max, 2),
        "horizontalSpreadC": round(horiz_dt, 2),
        "grilleXY": [round(grille_xy_mm[0], 1), round(grille_xy_mm[1], 1)],
        "dExitM": round(d_exit_m, 2),
        "dWindowM": round(d_win_m, 2),
        "shortCircuitPct": round(alpha_sc * 100.0, 1),
        "curtainFactor": round(1.0 / (1.0 + horiz_dt), 3),
        "perimeterTempC": round(t_min if mode == "heating" else t_max, 2),
        "coreLowerTempC": round(t_avg, 2),
        "coreUpperTempC": round(t_max if mode == "heating" else t_min, 2),
        "verticalDeltaTC": 0.0,
        "coldDraftC": round(cold_draft, 2),
        "netSupplyW": round(q_net_supply, 1),
        "conservationResidualW": round(residual_w, 6),
        "comfortScore": score,
    }


def solve_scenario(
    model: BuildingModel,
    mode: str,
    grilles_xy: dict[str, tuple[float, float]] | None = None,
    hvac_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run full coupled macro airflow <-> thermal balance + 2.5D per-room sub-zone solve."""
    hvac_cfg = hvac_cfg or {}
    grilles_xy = grilles_xy or {}
    # Support both flat `hvac_cfg` and nested `hvac_cfg["hvac"]` keys seamlessly
    if isinstance(hvac_cfg.get("hvac"), dict):
        merged_cfg = dict(hvac_cfg["hvac"])
        for k, v in hvac_cfg.items():
            if k != "hvac":
                merged_cfg[k] = v
        hvac_cfg = merged_cfg
    n = model.total_nodes
    T_out = model.winter_outdoor_c if mode == "heating" else model.summer_outdoor_c

    openings = list(model.base_openings)
    grille_area_m2 = float(hvac_cfg.get("grilleAreaCm2", 200.0)) / 10000.0
    if model.has_underfloor and model.underfloor_idx is not None:
        for r in model.rooms:
            if r.story == "1F" and r.zone_kind != "bath":
                openings.append(
                    AirOpening(model.underfloor_idx, r.idx, grille_area_m2, r.z_floor_m, 2.0, f"grille_{r.ref}")
                )

    mech_exhaust = [0.0] * (n + 1)
    ach = float(hvac_cfg.get("ventilationACH", 0.5))
    for r in model.rooms:
        mech_exhaust[r.idx] = round(r.volume_m3 * ach, 2)

    temps = [T_out] + [20.0 if mode == "heating" else 26.0] * n
    qr = [[0.0] * (n + 1) for _ in range(n + 1)]
    flows_out: list[dict[str, Any]] = []
    loads: dict[int, float] = {}
    total_load_w = 0.0

    for _pass in range(25):
        prev_t = list(temps)
        qr, flows_out = _solve_airflow(n, openings, temps, mech_exhaust)
        temps_new, loads, total_load_w = _solve_energy(model, mode, qr, mech_exhaust, hvac_cfg)
        temps = [T_out] + [0.65 * tn + 0.35 * tp for tn, tp in zip(temps_new[1:], prev_t[1:])]
        if max(abs(a - b) for a, b in zip(temps[1:], prev_t[1:])) < 0.02:
            temps = temps_new
            break

    shading = float(hvac_cfg.get("solarShadingFactor", 0.45 if mode == "cooling" else 0.12))
    rooms_out: list[dict[str, Any]] = []
    for r in model.rooms:
        gxy = grilles_xy.get(r.ref, r.centroid_mm)
        sup_m3h = 0.0
        sup_t = temps[r.idx]
        if model.underfloor_idx is not None and qr[model.underfloor_idx][r.idx] > 0.0:
            sup_m3h = qr[model.underfloor_idx][r.idx]
            sup_t = temps[model.underfloor_idx]
        else:
            in_flows = [(src, qr[src][r.idx]) for src in range(1, n + 1) if src != r.idx and qr[src][r.idx] > 0.5]
            if in_flows:
                tot_f = sum(q for _, q in in_flows)
                sup_m3h = tot_f
                sup_t = sum(temps[s] * q for s, q in in_flows) / tot_f
            elif r.idx in loads:
                sup_m3h = max(r.volume_m3 * 3.0, 90.0)
                sup_t = temps[r.idx] + loads[r.idx] / (sup_m3h * HEAT_CAPACITY_M3H_WK)

        sub = solve_room_subzones(r, temps[r.idx], T_out, gxy, sup_m3h, sup_t, mode, model, solar_shading=shading)
        rooms_out.append({
            "ref": r.ref,
            "name": r.name,
            "story": r.story,
            "zoneKind": r.zone_kind,
            "areaM2": round(r.area_m2, 2),
            "macroTempC": round(temps[r.idx], 2),
            "loadW": round(loads.get(r.idx, 0.0), 1),
            "bbox": r.bbox_mm,
            **sub,
        })

    idx_to_ref = {r.idx: r.ref for r in model.rooms}
    if model.underfloor_idx is not None:
        idx_to_ref[model.underfloor_idx] = "underfloor"
    named_flows = [
        {
            "from": idx_to_ref.get(f["from"], str(f["from"])),
            "to": idx_to_ref.get(f["to"], str(f["to"])),
            "name": f["name"],
            "m3h": f["m3h"],
        }
        for f in flows_out
    ]

    hab_core = [r["coreLowerTempC"] for r in rooms_out if r["zoneKind"] == "habitable"]
    min_hab = min(hab_core) if hab_core else 0.0
    max_hab = max(hab_core) if hab_core else 0.0

    return {
        "mode": mode,
        "outdoorTempC": T_out,
        "underfloorTempC": round(temps[model.underfloor_idx], 2) if model.underfloor_idx else None,
        "totalLoadW": round(total_load_w, 1),
        "habitableMinCoreC": round(min_hab, 2),
        "habitableMaxCoreC": round(max_hab, 2),
        "habitableSpreadC": round(max_hab - min_hab, 2),
        "rooms": rooms_out,
        "flows": named_flows,
    }
