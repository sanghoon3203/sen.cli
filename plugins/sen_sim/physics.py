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
import unicodedata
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
    virtual_open_peers: list[str] = field(default_factory=list)
    sub_entries: list[dict[str, Any]] = field(default_factory=list)
    origin_ref: str = ""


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


def _is_room_note_token(s: str) -> bool:
    t = unicodedata.normalize("NFKC", str(s)).strip()
    if not t:
        return True
    if t.startswith(("(", "（", "※", "*", "＊")):
        return True
    if t.endswith("へ") and len(t) >= 3:
        return True
    bad_phrases = (
        "用途に供しない", "使用しない", "対象外", "設置不可", "火災警報器",
        "消防法", "検定品", "平面図", "凡例", "換気量",
    )
    return any(bp in t for bp in bad_phrases)


def _pick_primary_room_name(names: list[Any], area_m2: float) -> str:
    """Prefer lived-in names (LDK > 洋室/主寝室 > 書斎 > 洗面/UT > 浴室 > トイレ > 玄関・ホール) over notes & storage labels."""
    raw_nonempty = [str(n).strip() for n in names if str(n).strip()]
    cleaned = [n for n in raw_nonempty if not _is_room_note_token(n)]
    if not cleaned:
        cleaned = [n for n in raw_nonempty if not n.startswith(("(", "（"))] or ["Room"]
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
        (("WIC", "WCL", "FCL", "ウォークインクローゼット"), "WIC"),
        (("パントリー", "食品庫", "クローゼット", "CL", "土間収納", "SCL", "SIC", "収納", "物入", "押入", "納戸"), None),
        (("吹抜", "吹き抜け"), "吹抜"),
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
    if any(k in up for k in ("LDK", "リビング", "ダイニング", "洋室", "和室", "主寝室", "寝室", "書斎", "洗面", "脱衣", "ユーティリティ", "浴室", "UB", "トイレ", "WC", "玄関", "ホール", "廊下", "階段", "WIC", "WCL", "ウォークイン")):
        if not any(k in s for k in ("玄関収納", "埋込収納", "階段下収納", "洗面収納", "トイレ収納")):
            return False
    if any(k in s for k in ("埋込収納", "階段下収納", "玄関収納")):
        return area_m2 < 4.5
    if any(k in s for k in ("パントリー", "食品庫")):
        return area_m2 < 3.0
    if any(k in s for k in ("土間収納",)) or any(k in up for k in ("SCL", "SIC")):
        return area_m2 < 4.0
    # Door-enclosed rooms like 納戸 / WIC / WCL / 書斎 / トイレ must remain standalone blocks;
    # only built-in reach-in storage (収納 / 物入 / 押入 / クローゼット / CL) is absorbed.
    if "納戸" in s or "トイレ" in s or "WC" in up:
        return False
    if any(k in s for k in ("収納", "物入", "押入")):
        return area_m2 < 4.5
    if "クローゼット" in s or up == "CL":
        return area_m2 < 5.5
    return False


def _poly_area_mm2(poly: list[list[float]]) -> float:
    if len(poly) < 3:
        return 0.0
    s = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0 = float(poly[i][0]), float(poly[i][1])
        x1, y1 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        s += x0 * y1 - x1 * y0
    return abs(s) * 0.5


def _poly_bbox(poly: list[list[float]]) -> list[float]:
    xs = [float(p[0]) for p in poly]
    ys = [float(p[1]) for p in poly]
    return [min(xs), min(ys), max(xs), max(ys)]


def _point_in_poly(pt: tuple[float, float], poly: list[list[float]]) -> bool:
    if len(poly) < 3:
        return False
    x, y = float(pt[0]), float(pt[1])
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if (yi > y) != (yj > y):
            x_int = (xj - xi) * (y - yi) / ((yj - yi) if abs(yj - yi) > 1e-12 else 1e-12) + xi
            if x < x_int:
                inside = not inside
        j = i
    return inside


def _poly_interior_point(poly: list[list[float]], bb: list[float]) -> tuple[float, float]:
    cx_bb = (bb[0] + bb[2]) * 0.5
    cy_bb = (bb[1] + bb[3]) * 0.5
    if len(poly) < 3:
        return (cx_bb, cy_bb)
    n = len(poly)
    a2 = 0.0
    sx = 0.0
    sy = 0.0
    for i in range(n):
        x0, y0 = float(poly[i][0]), float(poly[i][1])
        x1, y1 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        cross = x0 * y1 - x1 * y0
        a2 += cross
        sx += (x0 + x1) * cross
        sy += (y0 + y1) * cross
    if abs(a2) > 1e-6:
        pc = (sx / (3.0 * a2), sy / (3.0 * a2))
        if _point_in_poly(pc, poly):
            return pc
    # Fallback: longest horizontal interior chord across representative scanlines
    best_len = -1.0
    best_pt = (cx_bb, cy_bb)
    h = bb[3] - bb[1]
    for frac in (0.5, 0.35, 0.65, 0.2, 0.8):
        yv = bb[1] + h * frac
        xs_hit: list[float] = []
        for i in range(n):
            x0, y0 = float(poly[i][0]), float(poly[i][1])
            x1, y1 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
            if (y0 <= yv < y1) or (y1 <= yv < y0):
                t = (yv - y0) / ((y1 - y0) if abs(y1 - y0) > 1e-12 else 1e-12)
                xs_hit.append(x0 + t * (x1 - x0))
        xs_hit.sort()
        for k in range(0, len(xs_hit) - 1, 2):
            seg_len = xs_hit[k + 1] - xs_hit[k]
            if seg_len > best_len:
                mid_x = (xs_hit[k] + xs_hit[k + 1]) * 0.5
                if _point_in_poly((mid_x, yv), poly):
                    best_len = seg_len
                    best_pt = (mid_x, yv)
    return best_pt


def _rect_poly_from_bb(bb: list[float]) -> list[list[float]]:
    return [[bb[0], bb[1]], [bb[2], bb[1]], [bb[2], bb[3]], [bb[0], bb[3]]]


def _clean_poly(poly: list[list[float]]) -> list[list[float]]:
    dedup: list[list[float]] = []
    for p in poly:
        px, py = float(p[0]), float(p[1])
        if not dedup or math.hypot(px - dedup[-1][0], py - dedup[-1][1]) >= 1.0:
            dedup.append([px, py])
    if len(dedup) >= 2 and math.hypot(dedup[0][0] - dedup[-1][0], dedup[0][1] - dedup[-1][1]) < 1.0:
        dedup.pop()
    if len(dedup) < 3:
        return []
    out: list[list[float]] = []
    n = len(dedup)
    for i in range(n):
        prev_p = dedup[(i - 1) % n]
        cur_p = dedup[i]
        next_p = dedup[(i + 1) % n]
        dx1, dy1 = cur_p[0] - prev_p[0], cur_p[1] - prev_p[1]
        dx2, dy2 = next_p[0] - cur_p[0], next_p[1] - cur_p[1]
        cross = abs(dx1 * dy2 - dy1 * dx2)
        scale = max(math.hypot(dx1, dy1) * math.hypot(dx2, dy2), 1.0)
        if cross / scale > 1e-4:
            out.append(cur_p)
    return out if len(out) >= 3 else dedup


def _clip_poly_halfplane(
    poly: list[list[float]],
    bb: list[float],
    axis: int,
    val: float,
    keep_le: bool,
) -> list[list[float]]:
    src = [[float(p[0]), float(p[1])] for p in (poly if len(poly) >= 3 else _rect_poly_from_bb(bb))]
    if len(src) < 3:
        return []

    def _inside(p: list[float]) -> bool:
        return p[axis] <= val + 1e-6 if keep_le else p[axis] >= val - 1e-6

    out: list[list[float]] = []
    n = len(src)
    for i in range(n):
        s = src[i]
        e = src[(i + 1) % n]
        s_in = _inside(s)
        e_in = _inside(e)
        if e_in:
            if not s_in:
                dv = e[axis] - s[axis]
                t = (val - s[axis]) / dv if abs(dv) > 1e-12 else 0.0
                t = max(0.0, min(1.0, t))
                out.append([s[0] + t * (e[0] - s[0]), s[1] + t * (e[1] - s[1])])
            out.append(e)
        elif s_in:
            dv = e[axis] - s[axis]
            t = (val - s[axis]) / dv if abs(dv) > 1e-12 else 0.0
            t = max(0.0, min(1.0, t))
            out.append([s[0] + t * (e[0] - s[0]), s[1] + t * (e[1] - s[1])])
    return _clean_poly(out)


def _merge_intervals_len_and_mid(intervals: list[tuple[float, float]]) -> tuple[float, float]:
    if not intervals:
        return (0.0, 0.0)
    ordered = sorted((min(a, b), max(a, b)) for a, b in intervals if max(a, b) > min(a, b))
    if not ordered:
        return (0.0, 0.0)
    merged: list[list[float]] = [[ordered[0][0], ordered[0][1]]]
    for a, b in ordered[1:]:
        if a <= merged[-1][1] + 50.0:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    total = sum(b - a for a, b in merged)
    best_seg = max(merged, key=lambda seg: seg[1] - seg[0])
    return (total, (best_seg[0] + best_seg[1]) * 0.5)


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
    story_stairs: list[dict[str, Any]] | None = None,
    story_walls: list[dict[str, Any]] | None = None,
    story_openings: list[dict[str, Any]] | None = None,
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
        pname = _pick_primary_room_name(names, area)
        p_comp = _strip_mid_dots(pname)
        if any(
            k in p_comp
            for k in (
                "吹抜", "吹き抜け", "風除室", "ポーチ", "バルコニー", "ベランダ",
                "フラットルーフ", "陸屋根", "ルーフバルコニー", "インナーバルコニー",
                "テラス", "ロジア", "ウッドデッキ", "アルコーブ", "FRP防水",
            )
        ):
            continue
        ref_id = str(r.get("ref", f"{story_id}:room:{len(items) + 1}"))
        poly_raw = [[float(p[0]), float(p[1])] for p in (r.get("polygon") or []) if len(p) >= 2]
        poly_use = poly_raw if len(poly_raw) >= 3 else _rect_poly_from_bb(bb)
        items.append({
            **r,
            "ref": ref_id,
            "originRef": ref_id,
            "names": names,
            "primaryName": pname,
            "zoneKind": zk,
            "areaM2": area,
            "bbox": bb,
            "polygon": poly_raw,
            "subPolygons": [poly_use],
            "subBboxes": [list(bb)],
            "subEntries": [{
                "name": pname,
                "names": list(names),
                "bbox": list(bb),
                "polygon": poly_use,
                "areaM2": area,
                "zoneKind": zk,
            }],
            "virtualOpenPeers": [],
            "openRefs": set(),
        })
    if not items:
        return items

    # Drop tiny (< 2.2 m²) detached margin legend boxes (e.g. fire-alarm / stair symbol legend > 1.2 m outside house)
    core_items = [it for it in items if it["areaM2"] >= 2.5 or it["zoneKind"] in ("habitable", "bath")]
    if len(core_items) >= 2 and len(items) > len(core_items):
        cx0 = min(it["bbox"][0] for it in core_items)
        cy0 = min(it["bbox"][1] for it in core_items)
        cx1 = max(it["bbox"][2] for it in core_items)
        cy1 = max(it["bbox"][3] for it in core_items)
        filtered_items: list[dict[str, Any]] = []
        for it in items:
            if it["areaM2"] < 2.2:
                b = it["bbox"]
                dx_out = max(cx0 - b[2], 0.0, b[0] - cx1)
                dy_out = max(cy0 - b[3], 0.0, b[1] - cy1)
                if math.hypot(dx_out, dy_out) > 1200.0:
                    continue
            filtered_items.append(it)
        if filtered_items:
            items = filtered_items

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
            poly_src_bed = it["polygon"] if len(it["polygon"]) >= 3 else _rect_poly_from_bb(bb)
            if split_axis == "X":
                cut = bb[0] + round((raw_mid - bb[0]) / 455.0) * 455.0
                if len(poly_src_bed) >= 6:
                    near_vx = [float(p[0]) for p in poly_src_bed if bb[0] + 910.0 <= float(p[0]) <= bb[2] - 910.0 and abs(float(p[0]) - raw_mid) <= 280.0]
                    if near_vx:
                        cut = min(near_vx, key=lambda vx: abs(vx - raw_mid))
                cut = max(bb[0] + 910.0, min(bb[2] - 910.0, cut))
                poly_a = _clip_poly_halfplane(poly_src_bed, bb, 0, cut, keep_le=True)
                poly_b = _clip_poly_halfplane(poly_src_bed, bb, 0, cut, keep_le=False)
            else:
                cut = bb[1] + round((raw_mid - bb[1]) / 455.0) * 455.0
                if len(poly_src_bed) >= 6:
                    near_vy = [float(p[1]) for p in poly_src_bed if bb[1] + 910.0 <= float(p[1]) <= bb[3] - 910.0 and abs(float(p[1]) - raw_mid) <= 280.0]
                    if near_vy:
                        cut = min(near_vy, key=lambda vy: abs(vy - raw_mid))
                cut = max(bb[1] + 910.0, min(bb[3] - 910.0, cut))
                poly_a = _clip_poly_halfplane(poly_src_bed, bb, 1, cut, keep_le=True)
                poly_b = _clip_poly_halfplane(poly_src_bed, bb, 1, cut, keep_le=False)
            if len(poly_a) >= 3 and len(poly_b) >= 3:
                raw_aa = _poly_area_mm2(poly_a) / 1e6
                raw_ab = _poly_area_mm2(poly_b) / 1e6
                tot_ab = max(raw_aa + raw_ab, 1e-6)
                frac = raw_aa / tot_ab
            else:
                frac = 0.0
            if 0.22 <= frac <= 0.78:
                bb_a = _poly_bbox(poly_a)
                bb_b = _poly_bbox(poly_b)
                area_a = round(it["areaM2"] * frac, 2)
                area_b = round(it["areaM2"] * (1.0 - frac), 2)
                split_out.append({
                    **it,
                    "ref": f"{it['ref']}_a",
                    "originRef": it.get("originRef", it["ref"]),
                    "names": [lo_first],
                    "primaryName": lo_first,
                    "zoneKind": "habitable",
                    "areaM2": area_a,
                    "bbox": bb_a,
                    "polygon": poly_a,
                    "subPolygons": [poly_a],
                    "subBboxes": [list(bb_a)],
                    "subEntries": [{"name": lo_first, "names": [lo_first], "bbox": list(bb_a), "polygon": poly_a, "areaM2": area_a, "zoneKind": "habitable"}],
                    "virtualOpenPeers": list(it.get("virtualOpenPeers") or []),
                })
                split_out.append({
                    **it,
                    "ref": f"{it['ref']}_b",
                    "originRef": it.get("originRef", it["ref"]),
                    "names": [hi_first],
                    "primaryName": hi_first,
                    "zoneKind": "habitable",
                    "areaM2": area_b,
                    "bbox": bb_b,
                    "polygon": poly_b,
                    "subPolygons": [poly_b],
                    "subBboxes": [list(bb_b)],
                    "subEntries": [{"name": hi_first, "names": [hi_first], "bbox": list(bb_b), "polygon": poly_b, "areaM2": area_b, "zoneKind": "habitable"}],
                    "virtualOpenPeers": list(it.get("virtualOpenPeers") or []),
                })
                continue
        split_out.append(it)
    items = split_out

    def _make_split_child(
        parent: dict[str, Any],
        new_ref: str,
        name: str,
        raw_names: list[str],
        poly: list[list[float]],
        area_m2: float,
        peer_ref: str,
    ) -> dict[str, Any]:
        cbb = _poly_bbox(poly)
        peers = list(dict.fromkeys(list(parent.get("virtualOpenPeers") or []) + [peer_ref]))
        return {
            **parent,
            "ref": new_ref,
            "originRef": parent.get("originRef", parent["ref"]),
            "names": raw_names,
            "primaryName": name,
            "zoneKind": "habitable",
            "areaM2": round(area_m2, 2),
            "bbox": cbb,
            "polygon": poly,
            "subPolygons": [poly],
            "subBboxes": [list(cbb)],
            "subEntries": [{
                "name": name,
                "names": list(raw_names),
                "bbox": list(cbb),
                "polygon": poly,
                "areaM2": round(area_m2, 2),
                "zoneKind": "habitable",
            }],
            "virtualOpenPeers": peers,
            "openRefs": set(parent.get("openRefs") or ()),
        }

    def _texts_in_bb(bb: list[float], pad: float = 350.0) -> list[tuple[str, float, float]]:
        out_t: list[tuple[str, float, float]] = []
        for tv in story_texts:
            tt = str(tv.get("text") or "").strip()
            if not tt:
                continue
            at = tv.get("at") or [0.0, 0.0]
            tx, ty = float(at[0]), float(at[1])
            if (bb[0] - pad <= tx <= bb[2] + pad) and (bb[1] - pad <= ty <= bb[3] + pad):
                out_t.append((tt, tx, ty))
        return out_t

    # 1b-i. Split `LDK` merged with a distinct non-parenthetical room (e.g. `洋室A`, `和室`, `書斎`, `畳コーナー`)
    def _rewrite_peer_refs(pool: list[dict[str, Any]], old_ref: str, new_refs: list[str]) -> None:
        for obj in pool:
            peers = list(obj.get("virtualOpenPeers") or [])
            if old_ref in peers:
                updated = [p for p in peers if p != old_ref]
                for nr in new_refs:
                    if nr != obj["ref"] and nr not in updated:
                        updated.append(nr)
                obj["virtualOpenPeers"] = updated

    if story_id == "1F":
        pending_ldk_sep = list(items)
        items = []
        sep_iters = 0
        while pending_ldk_sep and sep_iters < 24:
            sep_iters += 1
            it = pending_ldk_sep.pop(0)
            bb = it["bbox"]
            poly_src = it["polygon"] if len(it["polygon"]) >= 3 else _rect_poly_from_bb(bb)
            did_sep = False
            if it["primaryName"] == "LDK" and it["areaM2"] >= 20.0:
                sep_labels: list[str] = []
                util_kws = ("ランドリースペース", "ランドリー", "ユーティリティー", "ユーティリティ")
                for nm in it["names"]:
                    ns = nm.strip()
                    if ns.startswith(("(", "（")) or "使用しない" in ns or "寝室として" in ns:
                        continue
                    if any(k in ns for k in ("洋室", "和室", "主寝室", "寝室", "書斎", "畳コーナー") + util_kws) and ns not in sep_labels:
                        sep_labels.append(ns)
                if sep_labels:
                    sep_lbl = sep_labels[0]
                    is_util_sep = any(k in sep_lbl for k in util_kws)
                    min_sep_a = 2.0 if is_util_sep else 4.5
                    target_sep_a = 3.5 if is_util_sep else 7.5
                    in_texts = [(unicodedata.normalize("NFKC", tt), tx, ty) for tt, tx, ty in _texts_in_bb(bb)]
                    sep_lbl_n = unicodedata.normalize("NFKC", sep_lbl)
                    sep_pts = [(tx, ty) for tt, tx, ty in in_texts if sep_lbl_n in tt or tt == sep_lbl_n]
                    # Also include nearby 帖 cue for sep room; keep LDK/kitchen/吹抜/staircase cues strictly separate!
                    ldk_pts = [
                        (tx, ty) for tt, tx, ty in in_texts
                        if any(k in _strip_mid_dots(tt).upper() for k in ("LDK", "リビング", "ダイニング", "キッチン", "食品庫", "パントリー", "上部吹抜", "吹抜", "階段"))
                        or tt.strip().upper() == "UP"
                        or ("帖" in tt and sep_pts and math.hypot(tx - sep_pts[0][0], ty - sep_pts[0][1]) > 1400.0)
                    ]
                    for st_o in story_stairs or []:
                        sbb_o = st_o.get("bbox")
                        if sbb_o and len(sbb_o) == 4 and not (int(st_o.get("steps") or 0) <= 5 and float(st_o.get("pitchMm") or 0.0) >= 275.0):
                            scx_o = 0.5 * (float(sbb_o[0]) + float(sbb_o[2]))
                            scy_o = 0.5 * (float(sbb_o[1]) + float(sbb_o[3]))
                            if bb[0] - 200.0 <= scx_o <= bb[2] + 200.0 and bb[1] - 200.0 <= scy_o <= bb[3] + 200.0:
                                ldk_pts.append((scx_o, scy_o))
                    if sep_pts and ldk_pts:
                        sx = sum(p[0] for p in sep_pts) / len(sep_pts)
                        sy = sum(p[1] for p in sep_pts) / len(sep_pts)
                        # Pick best single orthogonal cut (preferring reflex vertex coords) that isolates sep_pts
                        # from ALL ldk_pts without bundling a kitchen/other cue into the sep room half!
                        best_sep = None
                        best_sep_score = -1e9
                        for axis in (0, 1):
                            lo_b, hi_b = bb[axis], bb[2 + axis]
                            s_c = sx if axis == 0 else sy
                            cands_s: set[float] = set()
                            if len(poly_src) >= 6:
                                for pt_v in poly_src:
                                    v = float(pt_v[axis])
                                    if lo_b + 1200.0 <= v <= hi_b - 1200.0:
                                        cands_s.add(round(v, 1))
                            g = lo_b + 1365.0
                            while g <= hi_b - 1365.0:
                                cands_s.add(round(g, 1))
                                g += 455.0
                            for cut in sorted(cands_s):
                                sep_is_lo = s_c <= cut
                                ldk_wrong = sum(1 for p in ldk_pts if (p[axis] <= cut) == sep_is_lo)
                                if ldk_wrong > 0:
                                    continue
                                p_lo = _clip_poly_halfplane(poly_src, bb, axis, cut, keep_le=True)
                                p_hi = _clip_poly_halfplane(poly_src, bb, axis, cut, keep_le=False)
                                if len(p_lo) < 3 or len(p_hi) < 3:
                                    continue
                                a_lo = _poly_area_mm2(p_lo) / 1e6
                                a_hi = _poly_area_mm2(p_hi) / 1e6
                                tot_p = a_lo + a_hi
                                a_sep = a_lo if sep_is_lo else a_hi
                                a_ldk = a_hi if sep_is_lo else a_lo
                                if a_sep < min_sep_a or (is_util_sep and a_sep > 6.5) or a_ldk < 9.0 or tot_p < 1.0:
                                    continue
                                # Prefer the tightest valid rectangle around sep_lbl
                                b_sep = _poly_bbox(p_lo if sep_is_lo else p_hi)
                                comp_sep = a_sep / max((b_sep[2] - b_sep[0]) * (b_sep[3] - b_sep[1]) / 1e6, 0.1)
                                dist_bonus = min(abs(s_c - cut), 1800.0) / 1800.0 * 0.25
                                tight_bonus = -abs(a_sep - target_sep_a) * 0.04
                                sc = comp_sep + dist_bonus + tight_bonus
                                if sc > best_sep_score:
                                    best_sep_score = sc
                                    best_sep = (axis, cut, sep_is_lo, p_lo, p_hi, a_lo, a_hi)
                        # Corner-box peel for door-enclosed utility/laundry OR corner bedroom (e.g. 洋室A tucked in corner beside 上部吹抜/stair!)
                        if best_sep is None:
                            # Build candidate 2-cut corner box around (sx, sy) snapped to reflex vertices / 455mm module
                            vx_cands = sorted({round(float(pt[0]), 1) for pt in poly_src} | {round(bb[0] + k * 455.0, 1) for k in range(int((bb[2] - bb[0]) / 455.0) + 1)})
                            vy_cands = sorted({round(float(pt[1]), 1) for pt in poly_src} | {round(bb[1] + k * 455.0, 1) for k in range(int((bb[3] - bb[1]) / 455.0) + 1)})
                            max_span_c = 2200.0 if is_util_sep else 3500.0
                            min_a_c = 2.0 if is_util_sep else 4.2
                            max_a_c = 6.5 if is_util_sep else 11.5
                            tgt_a_c = 3.3 if is_util_sep else 7.2
                            best_box = None
                            best_box_sc = -1e9
                            for cx_cut in vx_cands:
                                if not (bb[0] + 900.0 <= cx_cut <= bb[2] - 900.0):
                                    continue
                                x_le = sx <= cx_cut
                                if abs(sx - cx_cut) > max_span_c:
                                    continue
                                for cy_cut in vy_cands:
                                    if not (bb[1] + 900.0 <= cy_cut <= bb[3] - 900.0):
                                        continue
                                    y_le = sy <= cy_cut
                                    if abs(sy - cy_cut) > max_span_c:
                                        continue
                                    # Ensure no LDK/kitchen/吹抜/stair cue lies inside this corner box
                                    if any(((px <= cx_cut) == x_le) and ((py <= cy_cut) == y_le) for px, py in ldk_pts):
                                        continue
                                    p_sub = _clip_poly_halfplane(poly_src, bb, 0, cx_cut, keep_le=x_le)
                                    if len(p_sub) < 3:
                                        continue
                                    p_sub = _clip_poly_halfplane(p_sub, _poly_bbox(p_sub), 1, cy_cut, keep_le=y_le)
                                    if len(p_sub) < 3:
                                        continue
                                    a_sub = _poly_area_mm2(p_sub) / 1e6
                                    if not (min_a_c <= a_sub <= max_a_c):
                                        continue
                                    b_sub = _poly_bbox(p_sub)
                                    w_s, h_s = (b_sub[2] - b_sub[0]) / 1000.0, (b_sub[3] - b_sub[1]) / 1000.0
                                    if min(w_s, h_s) < (1.1 if is_util_sep else 1.75):
                                        continue
                                    comp_s = a_sub / max(w_s * h_s, 0.1)
                                    sc_b = comp_s - abs(a_sub - tgt_a_c) * 0.10 - abs(w_s - h_s) * 0.06
                                    if sc_b > best_box_sc:
                                        best_box_sc = sc_b
                                        best_box = (cx_cut, x_le, cy_cut, y_le, p_sub, a_sub)
                            if best_box is not None:
                                cx_cut, x_le, cy_cut, y_le, p_sub, a_sub = best_box
                                # Partition remainder of LDK into two non-overlapping sub-polygons so LDK never claims corner cells
                                rem_a = _clip_poly_halfplane(poly_src, bb, 1, cy_cut, keep_le=(not y_le))
                                rem_b = _clip_poly_halfplane(
                                    _clip_poly_halfplane(poly_src, bb, 1, cy_cut, keep_le=y_le),
                                    bb, 0, cx_cut, keep_le=(not x_le),
                                )
                                rem_polys = [rp for rp in (rem_a, rem_b) if len(rp) >= 3 and _poly_area_mm2(rp) / 1e6 >= 0.5]
                                if rem_polys:
                                    rem_names = [n for n in it["names"] if n != sep_lbl] or ["LDK"]
                                    ref_u = f"{it['ref']}_u"
                                    ref_m = f"{it['ref']}_m"
                                    c_util = _make_split_child(it, ref_u, sep_lbl, [sep_lbl], p_sub, a_sub, ref_m)
                                    c_util["zoneKind"] = "non-habitable" if is_util_sep else "habitable"
                                    c_main = dict(it)
                                    c_main["ref"] = ref_m
                                    c_main["primaryName"] = "LDK"
                                    c_main["names"] = rem_names
                                    c_main["areaM2"] = max(10.0, it["areaM2"] - a_sub)
                                    c_main["polygon"] = []
                                    c_main["subPolygons"] = rem_polys
                                    c_main["subBboxes"] = [_poly_bbox(rp) for rp in rem_polys]
                                    c_main["bbox"] = [
                                        min(sb[0] for sb in c_main["subBboxes"]),
                                        min(sb[1] for sb in c_main["subBboxes"]),
                                        max(sb[2] for sb in c_main["subBboxes"]),
                                        max(sb[3] for sb in c_main["subBboxes"]),
                                    ]
                                    c_main["subEntries"] = [
                                        {
                                            "name": "LDK",
                                            "names": rem_names,
                                            "bbox": list(_poly_bbox(rp)),
                                            "polygon": rp,
                                            "areaM2": round(_poly_area_mm2(rp) / 1e6, 2),
                                            "zoneKind": "habitable",
                                        }
                                        for rp in rem_polys
                                    ]
                                    c_main["virtualOpenPeers"] = list(dict.fromkeys(list(it.get("virtualOpenPeers") or []) + [ref_u]))
                                    c_main["openRefs"] = set(it.get("openRefs") or ())
                                    _rewrite_peer_refs(items + pending_ldk_sep, it["ref"], [ref_u, ref_m])
                                    items.append(c_util)
                                    items.append(c_main)
                                    did_sep = True
                                    continue
                        # Fallback: if no single cut isolates ALL ldk_pts (e.g. corner alcove with kitchen on north
                        # and living on west), split off the half isolating kitchen cues first, then re-queue!
                        if best_sep is None and not is_util_sep:
                            k_only_pts = [
                                (tx, ty) for tt, tx, ty in in_texts
                                if any(k in tt for k in ("キッチン", "ｷｯﾁﾝ", "ｷｯﾁﾝﾊﾟﾈﾙ", "食品庫", "パントリー", "ﾊﾟﾝﾄﾘｰ"))
                            ]
                            if k_only_pts:
                                for axis in (0, 1):
                                    lo_b, hi_b = bb[axis], bb[2 + axis]
                                    s_c = sx if axis == 0 else sy
                                    cands_k: set[float] = set()
                                    if len(poly_src) >= 6:
                                        for pt_v in poly_src:
                                            v = float(pt_v[axis])
                                            if lo_b + 1200.0 <= v <= hi_b - 1200.0:
                                                cands_k.add(round(v, 1))
                                    for cut in sorted(cands_k):
                                        sep_is_lo = s_c <= cut
                                        k_wrong = sum(1 for p in k_only_pts if (p[axis] <= cut) == sep_is_lo)
                                        if k_wrong > 0:
                                            continue
                                        p_lo = _clip_poly_halfplane(poly_src, bb, axis, cut, keep_le=True)
                                        p_hi = _clip_poly_halfplane(poly_src, bb, axis, cut, keep_le=False)
                                        if len(p_lo) < 3 or len(p_hi) < 3:
                                            continue
                                        a_lo = _poly_area_mm2(p_lo) / 1e6
                                        a_hi = _poly_area_mm2(p_hi) / 1e6
                                        if a_lo < 7.0 or a_hi < 7.0:
                                            continue
                                        b_lo, b_hi = _poly_bbox(p_lo), _poly_bbox(p_hi)
                                        comp = 0.5 * (
                                            a_lo / max((b_lo[2] - b_lo[0]) * (b_lo[3] - b_lo[1]) / 1e6, 0.1)
                                            + a_hi / max((b_hi[2] - b_hi[0]) * (b_hi[3] - b_hi[1]) / 1e6, 0.1)
                                        )
                                        sc = comp + (0.2 if axis == 1 else 0.0)
                                        if sc > best_sep_score:
                                            best_sep_score = sc
                                            best_sep = (axis, cut, sep_is_lo, p_lo, p_hi, a_lo, a_hi, "kitchen_peel")
                        if best_sep is not None:
                            axis, cut, sep_is_lo, p_lo, p_hi, a_lo, a_hi = best_sep[:7]
                            is_peel = len(best_sep) == 8
                            tot_p = a_lo + a_hi
                            sc_lo = it["areaM2"] * (a_lo / tot_p)
                            sc_hi = it["areaM2"] * (a_hi / tot_p)
                            ref_a = f"{it['ref']}_la"
                            ref_b = f"{it['ref']}_lb"
                            if is_peel:
                                dk_nm = "ダイニング・キッチン" if (sc_hi if sep_is_lo else sc_lo) >= 14.0 else "DK"
                                c_lo = _make_split_child(it, ref_a, "LDK" if sep_is_lo else dk_nm, list(it["names"]) if sep_is_lo else [dk_nm], p_lo, sc_lo, ref_b)
                                c_hi = _make_split_child(it, ref_b, dk_nm if sep_is_lo else "LDK", [dk_nm] if sep_is_lo else list(it["names"]), p_hi, sc_hi, ref_a)
                                _rewrite_peer_refs(items + pending_ldk_sep, it["ref"], [ref_a, ref_b])
                                pending_ldk_sep.insert(0, c_hi)
                                pending_ldk_sep.insert(0, c_lo)
                            else:
                                rem_names = [n for n in it["names"] if n != sep_lbl] or ["LDK"]
                                if sep_is_lo:
                                    c_lo = _make_split_child(it, ref_a, sep_lbl, [sep_lbl], p_lo, sc_lo, ref_b)
                                    c_hi = _make_split_child(it, ref_b, "LDK", rem_names, p_hi, sc_hi, ref_a)
                                else:
                                    c_lo = _make_split_child(it, ref_a, "LDK", rem_names, p_lo, sc_lo, ref_b)
                                    c_hi = _make_split_child(it, ref_b, sep_lbl, [sep_lbl], p_hi, sc_hi, ref_a)
                                _rewrite_peer_refs(items + pending_ldk_sep, it["ref"], [ref_a, ref_b])
                                items.append(c_lo)
                                items.append(c_hi)
                            did_sep = True
            if not did_sep:
                items.append(it)

    # 1b-ii. Keep normal open LDK as ONE unified block (matching authentic BAQOOL block-zuke);
    # only split ONCE (LD + K) when truly L-shaped and oversized (>= 38 m², fill_ratio < 0.72) or massive (>= 48 m²).
    if story_id == "1F":
        kitchen_kws = ("キッチン", "ｷｯﾁﾝ", "ｷｯﾁﾝﾊﾟﾈﾙ", "食品庫", "パントリー", "ﾊﾟﾝﾄﾘｰ", "食器棚")
        living_kws = ("リビング", "ﾘﾋﾞﾝｸﾞ", "CH=3000", "天井UP", "吹抜", "上部吹抜", "TV")
        ldk_split_count = 0
        pending_ldk = list(items)
        items = []
        while pending_ldk:
            it = pending_ldk.pop(0)
            bb = it["bbox"]
            bb_area_m2 = max((bb[2] - bb[0]) * (bb[3] - bb[1]) / 1e6, 0.1)
            fill_ratio = it["areaM2"] / bb_area_m2
            is_ldk_zone = it["primaryName"] in ("LDK", "ダイニング・キッチン", "LD")
            should_split = (
                ldk_split_count < 1
                and is_ldk_zone
                and (
                    (it["areaM2"] >= 38.0 and fill_ratio < 0.72)
                    or it["areaM2"] >= 48.0
                )
            )
            if should_split:
                poly_src = it["polygon"] if len(it["polygon"]) >= 3 else _rect_poly_from_bb(bb)
                in_texts = _texts_in_bb(bb)
                k_pts = [(tx, ty) for tt, tx, ty in in_texts if any(k in tt for k in kitchen_kws)]
                l_pts = [(tx, ty) for tt, tx, ty in in_texts if any(k in tt for k in living_kws)]
                best_cand = None
                best_score = -1e9
                for axis in (0, 1):
                    lo_b, hi_b = bb[axis], bb[2 + axis]
                    cands: set[float] = set()
                    if len(poly_src) >= 6:
                        for pt_v in poly_src:
                            v = float(pt_v[axis])
                            if lo_b + 1600.0 <= v <= hi_b - 1600.0:
                                cands.add(round(v, 1))
                                snapped = lo_b + round((v - lo_b) / 455.0) * 455.0
                                if lo_b + 1600.0 <= snapped <= hi_b - 1600.0:
                                    cands.add(round(snapped, 1))
                    g = lo_b + 1820.0
                    while g <= hi_b - 1820.0:
                        cands.add(round(g, 1))
                        g += 455.0
                    for cut in sorted(cands):
                        p_lo = _clip_poly_halfplane(poly_src, bb, axis, cut, keep_le=True)
                        p_hi = _clip_poly_halfplane(poly_src, bb, axis, cut, keep_le=False)
                        if len(p_lo) < 3 or len(p_hi) < 3:
                            continue
                        a_lo = _poly_area_mm2(p_lo) / 1e6
                        a_hi = _poly_area_mm2(p_hi) / 1e6
                        tot_p = a_lo + a_hi
                        if a_lo < 7.5 or a_hi < 7.5 or tot_p < 1.0:
                            continue
                        frac = a_lo / tot_p
                        if not (0.25 <= frac <= 0.75):
                            continue
                        b_lo = _poly_bbox(p_lo)
                        b_hi = _poly_bbox(p_hi)
                        c_lo = a_lo / max((b_lo[2] - b_lo[0]) * (b_lo[3] - b_lo[1]) / 1e6, 0.1)
                        c_hi = a_hi / max((b_hi[2] - b_hi[0]) * (b_hi[3] - b_hi[1]) / 1e6, 0.1)
                        comp = 0.5 * (c_lo + c_hi)
                        k_lo = sum(1 for p in k_pts if p[axis] <= cut)
                        k_hi = sum(1 for p in k_pts if p[axis] > cut)
                        l_lo = sum(1 for p in l_pts if p[axis] <= cut)
                        l_hi = sum(1 for p in l_pts if p[axis] > cut)
                        zone_bonus = 0.0
                        if (k_lo > 0 and k_hi == 0 and l_hi > 0 and l_lo == 0) or (
                            k_hi > 0 and k_lo == 0 and l_lo > 0 and l_hi == 0
                        ):
                            zone_bonus = 0.35
                        elif (k_lo > 0 and k_hi == 0) or (k_hi > 0 and k_lo == 0):
                            zone_bonus = 0.12
                        bal = 0.25 * (1.0 - abs(frac - 0.5) * 2.0)
                        score = comp + zone_bonus + bal
                        if score > best_score:
                            best_score = score
                            best_cand = (axis, cut, p_lo, p_hi, a_lo, a_hi, k_lo, k_hi)
                if best_cand is not None:
                    axis, cut, p_lo, p_hi, a_lo, a_hi, k_lo, k_hi = best_cand
                    tot_p = a_lo + a_hi
                    sc_lo = it["areaM2"] * (a_lo / tot_p)
                    sc_hi = it["areaM2"] * (a_hi / tot_p)
                    if it["primaryName"] == "ダイニング・キッチン":
                        if k_lo > k_hi:
                            nm_lo, nm_hi = "キッチン", "ダイニング"
                        elif k_hi > k_lo:
                            nm_hi, nm_lo = "キッチン", "ダイニング"
                        else:
                            nm_lo, nm_hi = ("ダイニング", "キッチン") if sc_lo >= sc_hi else ("キッチン", "ダイニング")
                    elif k_lo > k_hi:
                        nm_lo = "ダイニング・キッチン" if sc_lo >= 14.0 else "DK"
                        nm_hi = "リビング"
                    elif k_hi > k_lo:
                        nm_hi = "ダイニング・キッチン" if sc_hi >= 14.0 else "DK"
                        nm_lo = "リビング"
                    else:
                        if sc_lo >= sc_hi:
                            nm_lo, nm_hi = "LD", "K"
                        else:
                            nm_lo, nm_hi = "K", "LD"
                    ref_a = f"{it['ref']}_z1"
                    ref_b = f"{it['ref']}_z2"
                    raw_lo = [n for n in it["names"] if ("食品" in n or "パントリー" in n or "ﾊﾟﾝﾄﾘｰ" in n) == (k_lo > k_hi)] or [nm_lo]
                    raw_hi = [n for n in it["names"] if ("食品" in n or "パントリー" in n or "ﾊﾟﾝﾄﾘｰ" in n) == (k_hi > k_lo)] or [nm_hi]
                    if nm_lo not in raw_lo:
                        raw_lo = [nm_lo] + raw_lo
                    if nm_hi not in raw_hi:
                        raw_hi = [nm_hi] + raw_hi
                    c_lo = _make_split_child(it, ref_a, nm_lo, list(dict.fromkeys(raw_lo)), p_lo, sc_lo, ref_b)
                    c_hi = _make_split_child(it, ref_b, nm_hi, list(dict.fromkeys(raw_hi)), p_hi, sc_hi, ref_a)
                    _rewrite_peer_refs(items + pending_ldk, it["ref"], [ref_a, ref_b])
                    ldk_split_count += 1
                    pending_ldk.insert(0, c_hi)
                    pending_ldk.insert(0, c_lo)
                    continue
            items.append(it)

    # 1c. Strict `玄関` vs `ホール` Separation Rule:
    # NEVER leave `1F` `玄関` (unheated 土間) and `ホール` (heated wooden corridor) merged as `玄関・ホール`.
    # If CAD flood-fill or input IR combined them into one polygon, split orthogonally on 455mm grid
    # and connect them via `virtualOpenPeers` (4-strip doorless `開放境界` across `上がり框`).
    if story_id == "1F":
        gk_cue_pts: list[tuple[float, float]] = []
        hl_cue_pts: list[tuple[float, float]] = []
        for op_e in (story_openings or []):
            at_e = op_e.get("at") or []
            if len(at_e) >= 2 and op_e.get("isEntranceDoor"):
                gk_cue_pts.append((float(at_e[0]), float(at_e[1])))
        for st_e in (story_stairs or []):
            sbb_e = st_e.get("bbox") or []
            if len(sbb_e) == 4:
                hl_cue_pts.append((0.5 * (float(sbb_e[0]) + float(sbb_e[2])), 0.5 * (float(sbb_e[1]) + float(sbb_e[3]))))
        story_env_bb = (
            [
                min(float(it_b["bbox"][0]) for it_b in items),
                min(float(it_b["bbox"][1]) for it_b in items),
                max(float(it_b["bbox"][2]) for it_b in items),
                max(float(it_b["bbox"][3]) for it_b in items),
            ]
            if items
            else [0.0, 0.0, 9100.0, 9100.0]
        )
        other_1f_centers = [
            (0.5 * (it_o["bbox"][0] + it_o["bbox"][2]), 0.5 * (it_o["bbox"][1] + it_o["bbox"][3]))
            for it_o in items
            if any(k in it_o["primaryName"] for k in ("LDK", "リビング", "洗面", "トイレ", "洋室", "和室"))
        ]
        doma_neighbor_centers = [
            (0.5 * (it_o["bbox"][0] + it_o["bbox"][2]), 0.5 * (it_o["bbox"][1] + it_o["bbox"][3]))
            for it_o in items
            if any(k in it_o["primaryName"] for k in ("土間", "SCL", "SIC", "シューズ", "ポーチ"))
        ]

        separated_gk_items: list[dict[str, Any]] = []
        for it in items:
            raw_nms = [str(n) for n in (it.get("names") or [])]
            pnm = str(it.get("primaryName") or "")
            has_both_gh = (
                "玄関・ホール" in pnm
                or "玄関ホール" in pnm
                or (
                    any("玄関" in n and "玄関収納" not in n for n in raw_nms)
                    and any("ホール" in n or "廊下" in n for n in raw_nms)
                )
            )
            if has_both_gh and float(it["areaM2"]) >= 1.8:
                bb = it["bbox"]
                poly_src = it["polygon"] if len(it["polygon"]) >= 3 else _rect_poly_from_bb(bb)
                in_txts = _texts_in_bb(bb, pad=350.0)
                loc_gk_pts = list(gk_cue_pts) + list(doma_neighbor_centers) + [
                    (tx, ty) for tt, tx, ty in in_txts
                    if any(k in tt for k in ("玄関", "土間", "タイル", "ポーチ", "シューズ", "SCL", "SIC")) and "ホール" not in tt
                ]
                loc_hl_pts = list(hl_cue_pts) + [
                    (tx, ty) for tt, tx, ty in in_txts
                    if any(k in tt for k in ("ホール", "廊下", "階段", "UP", "リタン")) and "玄関" not in tt
                ]
                best_gh = None
                best_gh_sc = -1e9
                for axis in (0, 1):
                    lo_b, hi_b = bb[axis], bb[2 + axis]
                    span_ax = hi_b - lo_b
                    if span_ax < 1200.0:
                        continue
                    cands_gh: set[float] = {round(0.5 * (lo_b + hi_b), 1)}
                    g_st = math.ceil((lo_b + 650.0) / 455.0) * 455.0
                    while g_st <= hi_b - 650.0:
                        cands_gh.add(round(g_st, 1))
                        g_st += 455.0
                    for pt_v in poly_src:
                        vv = float(pt_v[axis])
                        if lo_b + 650.0 <= vv <= hi_b - 650.0:
                            cands_gh.add(round(vv, 1))
                    for cut in sorted(cands_gh):
                        p_lo = _clip_poly_halfplane(poly_src, bb, axis, cut, keep_le=True)
                        p_hi = _clip_poly_halfplane(poly_src, bb, axis, cut, keep_le=False)
                        if len(p_lo) < 3 or len(p_hi) < 3:
                            continue
                        a_lo = _poly_area_mm2(p_lo) / 1e6
                        a_hi = _poly_area_mm2(p_hi) / 1e6
                        tot_p = a_lo + a_hi
                        if a_lo < 0.85 or a_hi < 0.85 or tot_p < 1.5:
                            continue
                        b_lo, b_hi = _poly_bbox(p_lo), _poly_bbox(p_hi)
                        c_lo_pt = (0.5 * (b_lo[0] + b_lo[2]), 0.5 * (b_lo[1] + b_lo[3]))
                        c_hi_pt = (0.5 * (b_hi[0] + b_hi[2]), 0.5 * (b_hi[1] + b_hi[3]))
                        for gk_is_lo in (True, False):
                            a_gk = a_lo if gk_is_lo else a_hi
                            b_gk = b_lo if gk_is_lo else b_hi
                            b_hl = b_hi if gk_is_lo else b_lo
                            pt_gk = c_lo_pt if gk_is_lo else c_hi_pt
                            pt_hl = c_hi_pt if gk_is_lo else c_lo_pt
                            frac_gk = a_gk / tot_p
                            if not (0.20 <= frac_gk <= 0.62):
                                continue
                            sc = -abs(frac_gk - 0.40) * 1.4
                            # Prefer splitting along the longer axis of the combined room
                            if span_ax >= (bb[3 - axis] - bb[1 - axis]) - 100.0:
                                sc += 0.6
                            # `玄関` touches story exterior perimeter
                            ext_d_gk = min(
                                abs(b_gk[0] - story_env_bb[0]), abs(b_gk[2] - story_env_bb[2]),
                                abs(b_gk[1] - story_env_bb[1]), abs(b_gk[3] - story_env_bb[3]),
                            )
                            ext_d_hl = min(
                                abs(b_hl[0] - story_env_bb[0]), abs(b_hl[2] - story_env_bb[2]),
                                abs(b_hl[1] - story_env_bb[1]), abs(b_hl[3] - story_env_bb[3]),
                            )
                            if ext_d_gk <= 380.0:
                                sc += 1.6
                            if ext_d_gk + 150.0 < ext_d_hl:
                                sc += 0.9
                            for gp in loc_gk_pts:
                                if _dist(gp, pt_gk) + 50.0 < _dist(gp, pt_hl):
                                    sc += 2.6
                            for hp in loc_hl_pts:
                                if _dist(hp, pt_hl) + 50.0 < _dist(hp, pt_gk):
                                    sc += 3.0
                            for ip in other_1f_centers:
                                if _dist(ip, pt_hl) + 50.0 < _dist(ip, pt_gk):
                                    sc += 0.45
                            if sc > best_gh_sc:
                                best_gh_sc = sc
                                best_gh = (
                                    p_lo if gk_is_lo else p_hi,
                                    p_hi if gk_is_lo else p_lo,
                                    a_lo if gk_is_lo else a_hi,
                                    a_hi if gk_is_lo else a_lo,
                                )
                if best_gh is not None:
                    p_gk, p_hl, a_gk, a_hl = best_gh
                    tot_p = a_gk + a_hl
                    sc_gk = float(it["areaM2"]) * (a_gk / tot_p)
                    sc_hl = float(it["areaM2"]) * (a_hl / tot_p)
                    ref_gk = f"{it['ref']}_gk"
                    ref_hl = f"{it['ref']}_hl"
                    c_gk = _make_split_child(it, ref_gk, "玄関", ["玄関"], p_gk, sc_gk, ref_hl)
                    c_hl = _make_split_child(it, ref_hl, "ホール", ["ホール"], p_hl, sc_hl, ref_gk)
                    c_gk["zoneKind"] = "non-habitable"
                    c_hl["zoneKind"] = "non-habitable"
                    for se in c_gk.get("subEntries") or []:
                        se["zoneKind"] = "non-habitable"
                    for se in c_hl.get("subEntries") or []:
                        se["zoneKind"] = "non-habitable"
                    _rewrite_peer_refs(items + separated_gk_items, it["ref"], [ref_gk, ref_hl])
                    separated_gk_items.append(c_gk)
                    separated_gk_items.append(c_hl)
                    continue
            separated_gk_items.append(it)
        items = separated_gk_items

    # 2. Helper to merge sub-rooms preserving exact subPolygons (never union bbox)
    def _merge_into(parent: dict[str, Any], child: dict[str, Any], new_name: str | None = None) -> None:
        pb, cb = parent["bbox"], child["bbox"]
        parent["bbox"] = [min(pb[0], cb[0]), min(pb[1], cb[1]), max(pb[2], cb[2]), max(pb[3], cb[3])]
        parent["areaM2"] = round(parent["areaM2"] + child["areaM2"], 2)
        parent["names"] = list(dict.fromkeys(parent["names"] + child["names"]))
        parent["openRefs"] = (parent["openRefs"] | child["openRefs"]) - {parent["ref"], child["ref"]}
        p_polys = list(parent.get("subPolygons") or ([parent["polygon"]] if parent.get("polygon") else []))
        c_polys = list(child.get("subPolygons") or ([child["polygon"]] if child.get("polygon") else []))
        parent["subPolygons"] = p_polys + c_polys
        parent["subBboxes"] = list(parent.get("subBboxes") or [list(pb)]) + list(child.get("subBboxes") or [list(cb)])
        parent["subEntries"] = list(parent.get("subEntries") or []) + list(child.get("subEntries") or [])
        parent["virtualOpenPeers"] = list(dict.fromkeys(list(parent.get("virtualOpenPeers") or []) + list(child.get("virtualOpenPeers") or [])))
        if parent.get("ceilingHeightMm") or child.get("ceilingHeightMm"):
            p_ch = float(parent.get("ceilingHeightMm") or 0.0)
            c_ch = float(child.get("ceilingHeightMm") or 0.0)
            parent["ceilingHeightMm"] = max(p_ch, c_ch)
        if child.get("baqoolOutOfScope") and parent.get("areaM2", 0.0) <= child.get("areaM2", 0.0) * 1.2:
            parent["baqoolOutOfScope"] = True
        parent["polygon"] = []
        if new_name:
            parent["primaryName"] = new_name

    # 2a. Merge oversized `階段` / back-kitchen `収納` polygon (>= 3.2 m², e.g. open living-stair `スリット階段` or back-kitchen bay) into adjacent `LDK` FIRST
    if story_id == "1F" and len(items) > 1:
        merged_kwing = True
        while merged_kwing and len(items) > 1:
            merged_kwing = False
            ldk_i = next((i for i, it in enumerate(items) if it["primaryName"] in ("LDK", "リビング", "ダイニング・キッチン")), None)
            if ldk_i is None:
                break
            big_st_i = None
            for i, it in enumerate(items):
                if i == ldk_i:
                    continue
                is_stair_wing = (
                    ("階段" in it["primaryName"] or any("階段" in n for n in it["names"]) or it["zoneKind"] == "stair")
                    and it["areaM2"] >= 6.5
                )
                is_adj_kitchen_bay = (
                    it["primaryName"] in ("LDK", "キッチン", "K", "台所")
                    and items[ldk_i]["primaryName"] == "LDK"
                    and (
                        _shared_edge_len_bbox(items[ldk_i]["bbox"], it["bbox"], tol=1050.0) >= 1200.0
                        or _shared_edge_len_bbox(items[ldk_i]["bbox"], it["bbox"]) >= 600.0
                        or it["ref"] in items[ldk_i]["openRefs"]
                    )
                )
                is_kitchen_storage_wing = (
                    any(k in it["primaryName"] for k in ("収納", "物入"))
                    and it["areaM2"] >= 3.2
                    and any(
                        any(kw in unicodedata.normalize("NFKC", tt) for kw in ("キッチン", "IH", "レンジフード", "食器棚", "カップボード", "コンロ"))
                        for tt, _, _ in _texts_in_bb(it["bbox"], pad=120.0)
                    )
                )
                if is_adj_kitchen_bay or ((is_stair_wing or is_kitchen_storage_wing) and (
                    _shared_edge_len_bbox(items[ldk_i]["bbox"], it["bbox"]) >= 600.0 or it["ref"] in items[ldk_i]["openRefs"]
                )):
                    big_st_i = i
                    break
            if big_st_i is not None:
                _merge_into(items[ldk_i], items[big_st_i], new_name="LDK")
                items[ldk_i]["zoneKind"] = "habitable"
                items.pop(big_st_i)
                merged_kwing = True

    # 2b. Merge doorless open-archway (`アキカベ` / `openRefs`) tiny (< 2.5 m²) WIC alcove into its open-connected bedroom;
    # walk-in WICs >= 2.5 m² (e.g. 2〜3帖 WIC with their own floor grille / block) remain standalone blocks coupled via 4-strip 開放境界!
    changed_wic = True
    while changed_wic and len(items) > 1:
        changed_wic = False
        for i_w, it_w in enumerate(items):
            nm_w = _strip_mid_dots(it_w["primaryName"]).upper()
            if not (("WIC" in nm_w or "WCL" in nm_w or "ウォークイン" in nm_w) and it_w["areaM2"] < 2.5 and it_w["openRefs"]):
                continue
            open_beds = [
                j for j, cand in enumerate(items)
                if j != i_w and cand["zoneKind"] == "habitable" and (cand["ref"] in it_w["openRefs"] or it_w["ref"] in cand["openRefs"])
            ]
            if len(open_beds) == 1:
                _merge_into(items[open_beds[0]], it_w)
                items.pop(i_w)
                changed_wic = True
                break

    def _is_solid_wall_between(b1: list[float], b2: list[float]) -> bool:
        """Return True when `story_walls` forms a continuous wall (>=68% coverage) with NO door/opening across the shared edge of `b1` and `b2`."""
        if not story_walls:
            return False
        x_ov = min(b1[2], b2[2]) - max(b1[0], b2[0])
        y_ov = min(b1[3], b2[3]) - max(b1[1], b2[1])
        # Horizontal shared interface
        if x_ov >= 250.0:
            for ya in (b1[1], b1[3]):
                for yb in (b2[1], b2[3]):
                    if abs(ya - yb) <= 320.0:
                        ym = 0.5 * (ya + yb)
                        xa, xb = max(b1[0], b2[0]), min(b1[2], b2[2])
                        has_op = any(
                            len(op.get("at") or []) >= 2
                            and abs(float(op["at"][1]) - ym) <= 260.0
                            and xa - 150.0 <= float(op["at"][0]) <= xb + 150.0
                            for op in (story_openings or [])
                        )
                        if has_op:
                            return False
                        w_cov = sum(
                            max(0.0, min(xb, max(float(w["a"][0]), float(w["b"][0]))) - max(xa, min(float(w["a"][0]), float(w["b"][0]))))
                            for w in story_walls
                            if len(w.get("a") or []) >= 2 and len(w.get("b") or []) >= 2
                            and abs(float(w["a"][1]) - float(w["b"][1])) <= 20.0
                            and abs(0.5 * (float(w["a"][1]) + float(w["b"][1])) - ym) <= 200.0
                        )
                        if w_cov >= (xb - xa) * 0.68:
                            return True
        # Vertical shared interface
        if y_ov >= 250.0:
            for xa in (b1[0], b1[2]):
                for xb in (b2[0], b2[2]):
                    if abs(xa - xb) <= 320.0:
                        xm = 0.5 * (xa + xb)
                        ya, yb = max(b1[1], b2[1]), min(b1[3], b2[3])
                        has_op = any(
                            len(op.get("at") or []) >= 2
                            and abs(float(op["at"][0]) - xm) <= 260.0
                            and ya - 150.0 <= float(op["at"][1]) <= yb + 150.0
                            for op in (story_openings or [])
                        )
                        if has_op:
                            return False
                        w_cov = sum(
                            max(0.0, min(yb, max(float(w["a"][1]), float(w["b"][1]))) - max(ya, min(float(w["a"][1]), float(w["b"][1]))))
                            for w in story_walls
                            if len(w.get("a") or []) >= 2 and len(w.get("b") or []) >= 2
                            and abs(float(w["a"][0]) - float(w["b"][0])) <= 20.0
                            and abs(0.5 * (float(w["a"][0]) + float(w["b"][0])) - xm) <= 200.0
                        )
                        if w_cov >= (yb - ya) * 0.68:
                            return True
        return False

    def _has_closed_door_on_box(bb_chk: list[float]) -> bool:
        """Return True if a physical interior door (not window/open archway) sits on `bb_chk` perimeter."""
        for op in (story_openings or []):
            if op.get("exterior"):
                continue
            okind = str(op.get("kind") or "")
            osub = str(op.get("doorSubtype") or "")
            if okind not in ("door", "sliding-door", "folding-door") or osub in ("window", "open"):
                continue
            at = op.get("at") or []
            if len(at) < 2:
                continue
            ox, oy = float(at[0]), float(at[1])
            on_v = (abs(ox - bb_chk[0]) <= 260.0 or abs(ox - bb_chk[2]) <= 260.0) and (bb_chk[1] - 200.0 <= oy <= bb_chk[3] + 200.0)
            on_h = (abs(oy - bb_chk[1]) <= 260.0 or abs(oy - bb_chk[3]) <= 260.0) and (bb_chk[0] - 200.0 <= ox <= bb_chk[2] + 200.0)
            if on_v or on_h:
                return True
        return False

    # 2c. Absorb small reach-in storage / closet / pantry alcoves ONLY into directly adjacent rooms (never jumping across solid walls!)
    skip_small_refs: set[str] = set()
    for it_p in items:
        if (
            any(k in it_p["primaryName"] for k in ("食品庫", "パントリー"))
            and float(it_p["areaM2"]) >= 2.0
            and not it_p["openRefs"]
            and _has_closed_door_on_box(it_p["bbox"])
        ):
            # Walk-in door-enclosed pantry (>= 2.0 m² with explicit CAD door) stays standalone block
            skip_small_refs.add(it_p["ref"])
    changed = True
    while changed and len(items) > 1:
        changed = False
        small_idx = next(
            (i for i, it in enumerate(items) if it["ref"] not in skip_small_refs and _is_small_absorbable_storage(it["primaryName"], it["areaM2"])),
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
            c_name = cand["primaryName"]
            # Standalone Toilet Rule: NEVER absorb external hallway/bedroom closets into standalone `トイレ` (only built-in `埋込収納`)!
            if ("トイレ" in c_name or c_name.upper() == "WC") and "埋込収納" not in cn:
                continue
            elen = max(
                _shared_edge_len_bbox(child["bbox"], sb_c)
                for sb_c in (cand.get("subBboxes") or [cand["bbox"]])
            )
            is_open = cand["ref"] in child["openRefs"] or child["ref"] in cand["openRefs"]
            if not is_open and elen < 250.0:
                continue
            if story_id != "1F" and not is_open and any(_is_solid_wall_between(child["bbox"], sb_c) for sb_c in (cand.get("subBboxes") or [cand["bbox"]])):
                continue
            cand_live = 0 if _is_small_absorbable_storage(cand["primaryName"], cand["areaM2"]) else 1
            pref = 0
            if any(k in cn for k in ("パントリー", "食品庫")) and any(k in c_name for k in ("LDK", "ダイニング", "キッチン", "DK", "K")):
                pref = 4
            elif any(k in cn for k in ("土間収納", "SCL", "SIC")) and "玄関" in c_name:
                pref = 5
            elif any(k in cn for k in ("土間収納", "SCL", "SIC", "玄関収納")) and ("玄関" in c_name or "ホール" in c_name):
                pref = 3
            elif ("クローゼット" in cn or cn.upper() == "CL") and cand["zoneKind"] == "habitable":
                pref = 3
            elif "階段下" in cn and ("ホール" in c_name or "階段" in c_name):
                pref = 5
            elif "埋込収納" in cn and any(k in c_name for k in ("トイレ", "WC", "洗面", "UT", "ユーティリティ")):
                pref = 4
            elif cand["zoneKind"] == "habitable":
                pref = 2
            score = (1 if is_open else 0, cand_live * 10 + pref, elen)
            if score > best_score:
                best_score = score
                best_j = j
        if best_j is None:
            # Fallback ONLY for direct wall-thickness gap (<= 450mm), OR tiny < 1.0 m² built-in cabinet within 1.4m of LDK!
            cb = child["bbox"]
            ccen = ((cb[0] + cb[2]) * 0.5, (cb[1] + cb[3]) * 0.5)
            near_cands = []
            for j, cand in enumerate(items):
                if j == small_idx or _is_small_absorbable_storage(cand["primaryName"], cand["areaM2"]):
                    continue
                if ("トイレ" in cand["primaryName"] or cand["primaryName"].upper() == "WC") and "埋込収納" not in cn:
                    continue
                if story_id != "1F" and any(_is_solid_wall_between(cb, kb) for kb in (cand.get("subBboxes") or [cand["bbox"]])):
                    continue
                min_gap = min(
                    math.hypot(max(0.0, max(cb[0] - kb[2], kb[0] - cb[2])), max(0.0, max(cb[1] - kb[3], kb[1] - cb[3])))
                    for kb in (cand.get("subBboxes") or [cand["bbox"]])
                )
                child_bb_a = max(0.01, (cb[2] - cb[0]) * (cb[3] - cb[1]) / 1.0e6)
                is_tiny_cab_to_ldk = (
                    (child["areaM2"] < 1.85 or child_bb_a < 1.85)
                    and cand["zoneKind"] == "habitable"
                    and any(k in cand["primaryName"] for k in ("LDK", "キッチン", "ダイニング", "リビング"))
                )
                max_allow_gap = 2500.0 if is_tiny_cab_to_ldk else 450.0
                if min_gap <= max_allow_gap:
                    kb0 = cand["bbox"]
                    kcen = ((kb0[0] + kb0[2]) * 0.5, (kb0[1] + kb0[3]) * 0.5)
                    hab_pri = 0 if cand["zoneKind"] == "habitable" else 1
                    near_cands.append((hab_pri, min_gap, _dist(ccen, kcen), j))
            if near_cands:
                near_cands.sort()
                best_j = near_cands[0][3]
        if best_j is not None:
            _merge_into(items[best_j], child)
            items.pop(small_idx)
            changed = True
        else:
            # If a small (< 1.4 m²) closet opens onto an unlabeled 2F stair landing/corridor (walled off from adjacent bedrooms), merge into `ホール`!
            hall_cand_j = (
                next((j for j, cand in enumerate(items) if j != small_idx and any(k in cand["primaryName"] for k in ("ホール", "廊下", "階段"))), None)
                if story_id != "1F" and child["areaM2"] < 1.4 and story_walls
                else None
            )
            if hall_cand_j is not None:
                _merge_into(items[hall_cand_j], child)
                items.pop(small_idx)
                changed = True
            else:
                skip_small_refs.add(child["ref"])
                changed = True

    # 3. Keep 1F `玄関` and `ホール` strictly SEPARATE blocks, coupled across `上がり框` via `virtualOpenPeers` (4-strip 開放境界)
    if story_id == "1F" and len(items) > 1:
        ent_i = next((i for i, it in enumerate(items) if it["primaryName"] == "玄関"), None)
        hall_i = next(
            (i for i, it in enumerate(items) if it["primaryName"] in ("ホール", "ホールA", "廊下")),
            None,
        )
        if ent_i is not None and hall_i is not None and ent_i != hall_i:
            ent_r, hall_r = items[ent_i], items[hall_i]
            elen = max(
                _shared_edge_len_bbox(sb_e, sb_h)
                for sb_e in (ent_r.get("subBboxes") or [ent_r["bbox"]])
                for sb_h in (hall_r.get("subBboxes") or [hall_r["bbox"]])
            )
            is_open = hall_r["ref"] in ent_r["openRefs"] or ent_r["ref"] in hall_r["openRefs"]
            if is_open or elen >= 400.0:
                ent_r["virtualOpenPeers"] = list(dict.fromkeys(list(ent_r.get("virtualOpenPeers") or []) + [hall_r["ref"]]))
                hall_r["virtualOpenPeers"] = list(dict.fromkeys(list(hall_r.get("virtualOpenPeers") or []) + [ent_r["ref"]]))

    # 3b. Merge adjacent `浴室` (UB) + `脱衣室 / UT / ユーティリティー / 洗面` into ONE wet-core block (no separate 浴室 block number!)
    if len(items) > 1:
        bath_i = next((i for i, it in enumerate(items) if it["zoneKind"] == "bath" or any(k in it["primaryName"] for k in ("浴室", "UB"))), None)
        if bath_i is not None:
            bath_r = items[bath_i]
            wet_cands: list[tuple[int, int, float, int]] = []
            for i, it in enumerate(items):
                if i == bath_i:
                    continue
                pn_w = it["primaryName"]
                pn_up = _strip_mid_dots(pn_w).upper()
                if "トイレ" in pn_w or "WC" in pn_up:
                    continue
                is_datsui = any(k in pn_w for k in ("脱衣", "洗面脱衣", "脱衣洗面"))
                is_ut = any(k in pn_w for k in ("ユーティリ", "ランドリー")) or pn_up == "UT" or pn_up.startswith(("UT(", "UT（"))
                is_senmen = "洗面" in pn_w
                if not (is_datsui or is_ut or is_senmen):
                    continue
                s_len = max(
                    _shared_edge_len_bbox(bath_r["bbox"], sb)
                    for sb in (it.get("subBboxes") or [it["bbox"]])
                )
                is_open_w = it["ref"] in bath_r["openRefs"] or bath_r["ref"] in it["openRefs"]
                if s_len < 400.0 and not is_open_w:
                    continue
                # Prefer the partner room that actually shares the bathroom door (`story_openings`)
                has_bdoor = 0
                for op in (story_openings or []):
                    if op.get("exterior") or str(op.get("kind") or "") == "window":
                        continue
                    at = op.get("at") or []
                    if len(at) < 2:
                        continue
                    ox, oy = float(at[0]), float(at[1])
                    d_b = math.hypot(max(0.0, max(bath_r["bbox"][0] - ox, ox - bath_r["bbox"][2])), max(0.0, max(bath_r["bbox"][1] - oy, oy - bath_r["bbox"][3])))
                    d_w = min(
                        math.hypot(max(0.0, max(sb[0] - ox, ox - sb[2])), max(0.0, max(sb[1] - oy, oy - sb[3])))
                        for sb in (it.get("subBboxes") or [it["bbox"]])
                    )
                    if d_b <= 340.0 and d_w <= 340.0:
                        has_bdoor = 1
                        break
                kw_pri = 2 if is_datsui else (1 if is_ut else 0)
                wet_cands.append((has_bdoor, kw_pri, s_len, i))
            if wet_cands:
                wet_cands.sort(reverse=True)
                datsui_i = wet_cands[0][3]
                partner_r = items[datsui_i]
                p_nm = partner_r["primaryName"]
                if "脱衣" in p_nm:
                    merged_wet_name = "浴室・脱衣室"
                elif any(k in p_nm for k in ("ユーティリ", "ランドリー")) or _strip_mid_dots(p_nm).upper().startswith("UT"):
                    merged_wet_name = "浴室・UT"
                else:
                    merged_wet_name = "浴室・洗面室"
                # Merge bath INTO wet partner so subBboxes[0] remains the washroom/UT floor area (for grille placement!)
                _merge_into(partner_r, bath_r, new_name=merged_wet_name)
                partner_r["zoneKind"] = "non-habitable"
                items.pop(bath_i)

    # 3c. On 2F, always include adjacent `階段` into `2F ホール` -> `階段・ホール` (gap-free stairwell + hall block)
    if story_id != "1F" and len(items) > 1:
        hall2_i = next((i for i, it in enumerate(items) if any(k in it["primaryName"] for k in ("ホール", "廊下"))), None)
        stair2_i = next((i for i, it in enumerate(items) if i != hall2_i and (it["zoneKind"] == "stair" or "階段" in it["primaryName"])), None)
        if hall2_i is not None and stair2_i is not None:
            _merge_into(items[hall2_i], items[stair2_i], new_name="階段・ホール")
            items[hall2_i]["zoneKind"] = "non-habitable"
            items.pop(stair2_i)

    # Re-ensure primaryName -> zoneKind consistency (e.g. merged `L・D・K` becomes habitable; `トイレ` stays standalone non-habitable)
    for it in items:
        pn = it["primaryName"]
        if any(k in pn for k in ("トイレ", "WC")):
            it["zoneKind"] = "non-habitable"
        elif any(k in pn for k in ("LDK", "リビング", "ダイニング", "キッチン", "洋室", "和室", "主寝室", "寝室", "書斎", "フリースペース")):
            it["zoneKind"] = "habitable"
        elif pn.startswith("浴室・") or "・浴室" in pn or "浴室・脱衣室" in pn:
            it["zoneKind"] = "non-habitable"
        elif any(k in pn for k in ("浴室", "UB")):
            it["zoneKind"] = "bath"
        elif "階段" in pn and "ホール" not in pn:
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
        floor_cands = [s for s in stories if s.get("kind") in ("floor", "attic")]
        non_aux = [
            s for s in floor_cands
            if not any(
                k in str(s.get("sourceFile") or "").replace("\\", "/").split("/")[-1]
                for k in ("基礎", "配置", "立面", "断面", "矩計", "凡例", "概要")
            )
        ]
        raw_stories = non_aux if non_aux else floor_cands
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
    story_all_polys: dict[str, list[tuple[list[list[float]], list[float]]]] = {}
    for st in raw_stories:
        sid = str(st.get("id", "1F"))
        bbs: list[list[float]] = []
        pls: list[tuple[list[list[float]], list[float]]] = []
        for r in (st.get("rooms") or []):
            if str(r.get("zoneKind", "habitable")) == "exterior":
                continue
            rbb = [float(x) for x in (r.get("bbox") or [0.0, 0.0, 3640.0, 3640.0])]
            bbs.append(rbb)
            rpl = [[float(p[0]), float(p[1])] for p in (r.get("polygon") or []) if len(p) >= 2]
            pls.append((rpl if len(rpl) >= 3 else _rect_poly_from_bb(rbb), rbb))
        story_all_bboxes[sid] = bbs
        story_all_polys[sid] = pls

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
        upper_polys: list[tuple[list[list[float]], list[float]]] = []
        for ust in raw_stories[st_pos + 1 :]:
            uid_s = str(ust.get("id", ""))
            upper_bbs.extend(story_all_bboxes.get(uid_s, []))
            upper_polys.extend(story_all_polys.get(uid_s, []))
        lower_bbs: list[list[float]] = []
        lower_polys: list[tuple[list[list[float]], list[float]]] = []
        if st_pos > 0:
            lid_s = str(raw_stories[st_pos - 1].get("id", ""))
            lower_bbs = story_all_bboxes.get(lid_s, [])
            lower_polys = story_all_polys.get(lid_s, [])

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
            story_stairs=list(st.get("stairs") or []),
            story_walls=list(st.get("walls") or []),
            story_openings=list(st.get("openings") or []),
        )
        # Keep consolidated lived-in rooms visible to downstream planner/PDF/XLSX when `building_ir` has assembly
        if isinstance(st, dict) and consolidated_rooms and params.get("consolidateRooms", True):
            st["consolidatedRooms"] = [
                {
                    "ref": cr["ref"],
                    "originRef": cr.get("originRef", cr["ref"]),
                    "names": [cr["primaryName"]],
                    "rawNames": cr["names"],
                    "zoneKind": cr["zoneKind"],
                    "areaM2": cr["areaM2"],
                    "bbox": cr["bbox"],
                    "polygon": cr["polygon"],
                    "subPolygons": cr.get("subPolygons") or [],
                    "subBboxes": cr.get("subBboxes") or [cr["bbox"]],
                    "subEntries": cr.get("subEntries") or [],
                    "virtualOpenPeers": cr.get("virtualOpenPeers") or [],
                    **({"ceilingHeightMm": cr["ceilingHeightMm"]} if cr.get("ceilingHeightMm") else {}),
                    **({"baqoolOutOfScope": True} if cr.get("baqoolOutOfScope") else {}),
                }
                for cr in consolidated_rooms
            ]

        # Build same-story indoor room polygons for accurate exterior-edge & setback checks
        cons_polys_by_ref: dict[str, list[tuple[list[list[float]], list[float]]]] = {}
        for cr_p in consolidated_rooms:
            if str(cr_p.get("zoneKind", "habitable")) in ("void", "exterior"):
                continue
            rbb_p = [float(x) for x in (cr_p.get("bbox") or [0.0, 0.0, 3640.0, 3640.0])]
            sp_list = [p for p in (cr_p.get("subPolygons") or []) if p and len(p) >= 3]
            if not sp_list:
                rp_p = cr_p.get("polygon") or []
                sp_list = [rp_p] if len(rp_p) >= 3 else [_rect_poly_from_bb(rbb_p)]
            cons_polys_by_ref[str(cr_p.get("ref", ""))] = [
                ([[float(pt[0]), float(pt[1])] for pt in pl], _poly_bbox(pl))
                for pl in sp_list
            ]

        def _pt_in_other_room(px: float, py: float, self_ref: str) -> bool:
            for ore, olist in cons_polys_by_ref.items():
                if ore == self_ref:
                    continue
                for opl, obb in olist:
                    if obb[0] - 40.0 <= px <= obb[2] + 40.0 and obb[1] - 40.0 <= py <= obb[3] + 40.0:
                        if _point_in_poly((px, py), opl):
                            return True
            return False

        def _poly_cov_fraction(
            src_polys: list[tuple[list[list[float]], list[float]]],
            target_polys: list[tuple[list[list[float]], list[float]]],
        ) -> float:
            if not src_polys or not target_polys:
                return 0.0
            hits = 0
            tot = 0
            for spl, sbb in src_polys:
                dx_g = (sbb[2] - sbb[0]) / 10.0
                dy_g = (sbb[3] - sbb[1]) / 10.0
                if dx_g <= 1.0 or dy_g <= 1.0:
                    continue
                for gx_i in range(10):
                    px = sbb[0] + (gx_i + 0.5) * dx_g
                    for gy_i in range(10):
                        py = sbb[1] + (gy_i + 0.5) * dy_g
                        if not _point_in_poly((px, py), spl):
                            continue
                        tot += 1
                        if any(
                            tbb[0] - 25.0 <= px <= tbb[2] + 25.0
                            and tbb[1] - 25.0 <= py <= tbb[3] + 25.0
                            and _point_in_poly((px, py), tpl)
                            for tpl, tbb in target_polys
                        ):
                            hits += 1
            return (hits / tot) if tot > 0 else 0.0

        for r in consolidated_rooms:
            zk = str(r.get("zoneKind", "habitable"))
            if zk in ("void", "exterior"):
                continue
            bb = [float(x) for x in (r.get("bbox") or [0.0, 0.0, 3640.0, 3640.0])]
            area = max(float(r.get("areaM2") or r.get("area") or 6.0), 1.0)
            r_ref_cur = str(r.get("ref", ""))
            r_ch_m = max(2.0, min(4.0, float(r.get("ceilingHeightMm") or (ch_m * 1000.0)) / 1000.0))
            sub_polys = list(r.get("subPolygons") or [])
            sub_bbs = list(r.get("subBboxes") or [bb])
            # Pick interior point of largest sub-polygon so markers never land in an L-corner notch
            if sub_polys:
                best_sp_idx = max(range(len(sub_polys)), key=lambda idx: _poly_area_mm2(sub_polys[idx]))
                best_sp = sub_polys[best_sp_idx]
                best_sb = _poly_bbox(best_sp) if len(best_sp) >= 3 else (sub_bbs[best_sp_idx] if best_sp_idx < len(sub_bbs) else bb)
                cx, cy = _poly_interior_point(best_sp, best_sb)
            else:
                cx, cy = _poly_interior_point(r.get("polygon") or [], bb)
            names = r.get("names") or ["Room"]
            rname = str(r.get("primaryName") or _pick_primary_room_name(names, area))

            ext_sides: dict[str, tuple[float, tuple[float, float]]] = {}
            tol_edge = 350.0
            ivs_by_ori: dict[str, list[tuple[float, float]]] = {"N": [], "S": [], "E": [], "W": []}
            coord_by_ori: dict[str, list[float]] = {"N": [], "S": [], "E": [], "W": []}

            polys_for_ext = [
                [[float(pt[0]), float(pt[1])] for pt in pl]
                for pl in (sub_polys or ([r.get("polygon")] if len(r.get("polygon") or []) >= 4 else []))
                if pl and len(pl) >= 4
            ]
            if polys_for_ext:
                for pl_e in polys_for_ext:
                    n_v = len(pl_e)
                    for iv_e in range(n_v):
                        ax_e, ay_e = pl_e[iv_e]
                        bx_e, by_e = pl_e[(iv_e + 1) % n_v]
                        if abs(ay_e - by_e) <= 15.0 and abs(bx_e - ax_e) >= 250.0:
                            x0_e, x1_e = min(ax_e, bx_e), max(ax_e, bx_e)
                            ym_e = 0.5 * (ay_e + by_e)
                            mx_e = 0.5 * (x0_e + x1_e)
                            in_up = _point_in_poly((mx_e, ym_e + 40.0), pl_e)
                            in_dn = _point_in_poly((mx_e, ym_e - 40.0), pl_e)
                            if in_up == in_dn:
                                continue
                            ori_h = "S" if in_up else "N"
                            sgn_h = 1.0 if ori_h == "N" else -1.0
                            # Sample 3 points outside edge to exclude internal shared walls while keeping exposed wings
                            edge_len_mm = x1_e - x0_e
                            n_samp = max(1, min(6, int(edge_len_mm / 600.0)))
                            seg_dx = edge_len_mm / n_samp
                            for ks in range(n_samp):
                                sx0 = x0_e + ks * seg_dx
                                sx1 = sx0 + seg_dx
                                smx = 0.5 * (sx0 + sx1)
                                if _pt_in_other_room(smx, ym_e + sgn_h * 120.0, r_ref_cur):
                                    continue
                                hits_outer = abs(ym_e - (s_bbox[3] if ori_h == "N" else s_bbox[1])) <= tol_edge
                                hits_ewall = any(
                                    abs(((w["a"][1] + w["b"][1]) * 0.5) - ym_e) <= tol_edge
                                    and min(sx1, max(w["a"][0], w["b"][0])) - max(sx0, min(w["a"][0], w["b"][0])) >= min(350.0, seg_dx * 0.5)
                                    for w in ext_walls
                                )
                                if hits_outer or hits_ewall:
                                    ivs_by_ori[ori_h].append((sx0, sx1))
                                    coord_by_ori[ori_h].append(ym_e - sgn_h * 180.0)
                        elif abs(ax_e - bx_e) <= 15.0 and abs(by_e - ay_e) >= 250.0:
                            y0_e, y1_e = min(ay_e, by_e), max(ay_e, by_e)
                            xm_e = 0.5 * (ax_e + bx_e)
                            my_e = 0.5 * (y0_e + y1_e)
                            in_rt = _point_in_poly((xm_e + 40.0, my_e), pl_e)
                            in_lt = _point_in_poly((xm_e - 40.0, my_e), pl_e)
                            if in_rt == in_lt:
                                continue
                            ori_v = "W" if in_rt else "E"
                            sgn_v = 1.0 if ori_v == "E" else -1.0
                            edge_len_mm = y1_e - y0_e
                            n_samp = max(1, min(6, int(edge_len_mm / 600.0)))
                            seg_dy = edge_len_mm / n_samp
                            for ks in range(n_samp):
                                sy0 = y0_e + ks * seg_dy
                                sy1 = sy0 + seg_dy
                                smy = 0.5 * (sy0 + sy1)
                                if _pt_in_other_room(xm_e + sgn_v * 120.0, smy, r_ref_cur):
                                    continue
                                hits_outer = abs(xm_e - (s_bbox[2] if ori_v == "E" else s_bbox[0])) <= tol_edge
                                hits_ewall = any(
                                    abs(((w["a"][0] + w["b"][0]) * 0.5) - xm_e) <= tol_edge
                                    and min(sy1, max(w["a"][1], w["b"][1])) - max(sy0, min(w["a"][1], w["b"][1])) >= min(350.0, seg_dy * 0.5)
                                    for w in ext_walls
                                )
                                if hits_outer or hits_ewall:
                                    ivs_by_ori[ori_v].append((sy0, sy1))
                                    coord_by_ori[ori_v].append(xm_e - sgn_v * 180.0)
            else:
                eval_bbs = sub_bbs if len(sub_bbs) > 1 else [bb]
                for sb in eval_bbs:
                    if abs(sb[3] - s_bbox[3]) <= tol_edge or any(
                        abs(((w["a"][1] + w["b"][1]) / 2.0) - sb[3]) <= tol_edge
                        and min(sb[2], max(w["a"][0], w["b"][0])) - max(sb[0], min(w["a"][0], w["b"][0])) >= 400.0
                        for w in ext_walls
                    ):
                        ivs_by_ori["N"].append((sb[0], sb[2]))
                        coord_by_ori["N"].append(max(sb[1] + 200.0, sb[3] - 180.0))
                    if abs(sb[1] - s_bbox[1]) <= tol_edge or any(
                        abs(((w["a"][1] + w["b"][1]) / 2.0) - sb[1]) <= tol_edge
                        and min(sb[2], max(w["a"][0], w["b"][0])) - max(sb[0], min(w["a"][0], w["b"][0])) >= 400.0
                        for w in ext_walls
                    ):
                        ivs_by_ori["S"].append((sb[0], sb[2]))
                        coord_by_ori["S"].append(min(sb[3] - 200.0, sb[1] + 180.0))
                    if abs(sb[2] - s_bbox[2]) <= tol_edge or any(
                        abs(((w["a"][0] + w["b"][0]) / 2.0) - sb[2]) <= tol_edge
                        and min(sb[3], max(w["a"][1], w["b"][1])) - max(sb[1], min(w["a"][1], w["b"][1])) >= 400.0
                        for w in ext_walls
                    ):
                        ivs_by_ori["E"].append((sb[1], sb[3]))
                        coord_by_ori["E"].append(max(sb[0] + 200.0, sb[2] - 180.0))
                    if abs(sb[0] - s_bbox[0]) <= tol_edge or any(
                        abs(((w["a"][0] + w["b"][0]) / 2.0) - sb[0]) <= tol_edge
                        and min(sb[3], max(w["a"][1], w["b"][1])) - max(sb[1], min(w["a"][1], w["b"][1])) >= 400.0
                        for w in ext_walls
                    ):
                        ivs_by_ori["W"].append((sb[1], sb[3]))
                        coord_by_ori["W"].append(min(sb[2] - 200.0, sb[0] + 180.0))
            for ori in ("N", "S", "E", "W"):
                tot_mm, mid_c = _merge_intervals_len_and_mid(ivs_by_ori[ori])
                if tot_mm > 10.0:
                    if ori in ("N", "S"):
                        pt_o = (mid_c, max(coord_by_ori[ori]) if ori == "N" else min(coord_by_ori[ori]))
                    else:
                        pt_o = (max(coord_by_ori[ori]) if ori == "E" else min(coord_by_ori[ori]), mid_c)
                    ext_sides[ori] = (tot_mm / 1000.0, pt_o)

            ext_wall_m2_by_ori: dict[str, float] = {}
            win_m2_by_ori: dict[str, float] = {}
            has_ext = bool(ext_sides)
            primary_ori = None
            win_pt = (cx, bb[1] + 200.0)
            best_win_rank = -1.0
            for ori, (l_m, pt) in ext_sides.items():
                gross = l_m * r_ch_m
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

            src_polys_cur = cons_polys_by_ref.get(r_ref_cur) or [(_rect_poly_from_bb(bb), bb)]
            if sid == top_story_id:
                roof_m2 = area
            elif upper_polys:
                f_cov_up = _poly_cov_fraction(src_polys_cur, upper_polys)
                roof_m2 = round(max(0.0, area * (1.0 - f_cov_up)), 3)
            else:
                cov_above = min(area, sum(_bbox_overlap_area_m2(bb, ubb) for ubb in upper_bbs))
                roof_m2 = max(0.0, area - cov_above)

            if st_pos > 0:
                if lower_polys:
                    f_cov_dn = _poly_cov_fraction(src_polys_cur, lower_polys)
                    overhang_m2 = round(max(0.0, area * (1.0 - f_cov_dn)), 3)
                else:
                    cov_below = min(area, sum(_bbox_overlap_area_m2(bb, lbb) for lbb in lower_bbs))
                    overhang_m2 = max(0.0, area - cov_below)
            else:
                overhang_m2 = 0.0

            fnd_m2 = area if sid == bottom_story_id else 0.0
            inc_gains = bool((params or {}).get("includeInternalGains", False))
            gain_w = (120.0 if zk == "habitable" else 25.0) if inc_gains else 0.0

            rz = RoomZone(
                idx=node_counter,
                ref=str(r.get("ref", f"{sid}:room:{node_counter}")),
                name=rname,
                story=sid,
                zone_kind=zk,
                area_m2=area,
                volume_m3=round(area * r_ch_m, 2),
                ch_m=r_ch_m,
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
                sub_polygons_mm=sub_polys,
                sub_bboxes_mm=sub_bbs,
                virtual_open_peers=list(r.get("virtualOpenPeers") or []),
                sub_entries=list(r.get("subEntries") or []),
                origin_ref=str(r.get("originRef") or r.get("ref", "")),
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


_OPEN_COMMON_ROOM_KW = (
    "LDK", "L・D・K", "リビング", "ダイニング", "キッチン", "居間", "食堂", "台所",
    "ホール", "廊下", "階段", "玄関", "吹抜", "フリー", "ロフト", "ファミリー", "納戸",
    "WIC", "ＷＩＣ", "ウォークイン", "クローゼット", "CL", "収納", "パントリー", "食品庫",
    "洗面", "脱衣", "ユーティリティ", "UT", "浴室", "UB", "トイレ", "WC", "家事",
)
_PRIVATE_BEDROOM_KW = ("主寝室", "寝室", "洋室", "和室", "書斎", "子供", "子ども", "個室", "ゲスト", "BR", "BED")


def _is_closable_private_room(r: RoomZone) -> bool:
    """True strictly for private habitable bedrooms/studies with closable doors (never LDK/Hall/Stair/Open zones)."""
    if r.zone_kind != "habitable":
        return False
    if getattr(r, "virtual_open_peers", None):
        return False
    nm_up = r.name.upper()
    if any(k in r.name or k in nm_up for k in _OPEN_COMMON_ROOM_KW):
        return False
    return any(k in r.name or k in nm_up for k in _PRIVATE_BEDROOM_KW)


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
    # Japanese 省エネ基準 foundation Ueq (Ψ·P/A) is already referenced to outdoor air `T_out`
    # (consistent with winter BAQOOL solver — no artificial underground cooling/heating sink unless explicitly requested).
    T_g = float(hvac_cfg["groundTempC"]) if hvac_cfg.get("groundTempC") is not None else T_out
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
        det_main_ref = hvac_cfg.get("coolingMainRoomRef")
        ac_room = next((r for r in model.rooms if r.ref == det_main_ref), None) if det_main_ref else None
        if ac_room is None:
            ac_room = max(pool, key=lambda r: r.area_m2) if pool else model.rooms[0]
        src_node = ac_room.idx
        ctrl_node = src_node
        target_set = setpoint_c
        cool_total_w = float(hvac_cfg.get("coolingCapacityW", 2800.0))
        shf = float(hvac_cfg.get("coolingSHF", 0.78))
        sign_limit = -(cool_total_w * shf)
        aux_1f_w = float(hvac_cfg.get("auxCooling1FW", 0.0) or 0.0)
        aux_node: int | None = None
        aux_cap_w = 0.0
        if aux_1f_w > 0.0:
            det_aux_ref = hvac_cfg.get("coolingAux1FRoomRef")
            ldk_aux = next((r for r in model.rooms if r.ref == det_aux_ref), None) if det_aux_ref else None
            if ldk_aux is None:
                hab_1f = [r for r in model.rooms if r.story == "1F" and r.zone_kind == "habitable"]
                ldk_aux = max(hab_1f, key=lambda r: r.area_m2) if hab_1f else None
            if ldk_aux is not None and ldk_aux.idx != src_node:
                aux_node = ldk_aux.idx
                aux_cap_w = aux_1f_w * shf
        guard_blocked = model.has_underfloor and str(hvac_cfg.get("coolingZone", "")).lower() == "underfloor"
        closed_room_ac = bool(hvac_cfg.get("closedRoomCooling", False))
        # Directional blow vector of main cooling AC (`N`/`S`/`E`/`W`/`NE`/`NW`/`SE`/`SW`)
        _dir_vecs = {
            "E": (1.0, 0.0), "W": (-1.0, 0.0), "N": (0.0, 1.0), "S": (0.0, -1.0),
            "NE": (0.7071, 0.7071), "NW": (-0.7071, 0.7071),
            "SE": (0.7071, -0.7071), "SW": (-0.7071, -0.7071),
        }
        blow_vec = _dir_vecs.get(str(hvac_cfg.get("coolingMainBlowDir") or "").upper())
        ac_xy_raw = hvac_cfg.get("coolingMainXy")
        ac_origin = (
            (float(ac_xy_raw[0]), float(ac_xy_raw[1]))
            if (isinstance(ac_xy_raw, (list, tuple)) and len(ac_xy_raw) >= 2)
            else ac_room.centroid_mm
        )
        priv_doors_closed = bool(hvac_cfg.get("simulatePrivateDoorsClosed", False))
        # Summer circulation across open bedroom doorways & downward cold-air sinking across 階段 / 吹抜
        # (Disabled when AC is trapped inside a closed individual room!)
        if not closed_room_ac:
            void_sink_mult = 1.30 if hvac_cfg.get("coolingOverVoid") else 1.05
            for r in model.rooms:
                if r.idx == src_node or r.zone_kind == "bath":
                    continue
                same_fl = r.story == ac_room.story
                d_m = _dist(r.centroid_mm, ac_room.centroid_mm) / 1000.0
                dir_mult = 1.0
                if blow_vec is not None:
                    vx_r = r.centroid_mm[0] - ac_origin[0]
                    vy_r = r.centroid_mm[1] - ac_origin[1]
                    v_norm = math.hypot(vx_r, vy_r)
                    if v_norm > 150.0:
                        cos_th = (vx_r * blow_vec[0] + vy_r * blow_vec[1]) / v_norm
                        if cos_th >= 0.35:
                            dir_mult = 1.42
                        elif cos_th >= -0.25:
                            dir_mult = 0.92
                        else:
                            dir_mult = 0.55
                if priv_doors_closed and _is_closable_private_room(r):
                    # Closed private bedroom door: only BAQOOL 室間開口(W750xH50) + UC20 stack buoyancy (~12.7 m3/h ≈ 4.3-5.2 W/K)
                    mix_ua = (5.2 * (0.80 + 0.20 * dir_mult)) if same_fl else 2.6
                elif same_fl:
                    # Open bedroom doors on 2F (per BAQOOL plot note: 生活上ドア開放が基本, ~367 m3/h ≈ 125 W/K)
                    mix_ua = 135.0 * dir_mult * math.exp(-d_m / 8.5)
                else:
                    # Gravity sinking of chilled 2F hall air down open stairwell / 吹抜 into 1F
                    mix_ua = 68.0 * void_sink_mult * (0.85 + 0.15 * dir_mult) * math.exp(-d_m / 9.5)
                add_cond(src_node, r.idx, mix_ua)
        for r1_idx, r2_idx, va in model.void_pairs:
            add_cond(r1_idx, r2_idx, 28.0 * va)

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

    # Adaptive 2F hall cooling setpoint: never overcool below `setpoint_c` on mild days;
    # lower hall setpoint proportionally (down to `setpoint_c - 1.6C`) ONLY when habitable rooms exceed `setpoint_c`.
    if mode == "cooling":
        if hvac_cfg.get("fixedHallTargetC") is not None:
            target_set = float(hvac_cfg["fixedHallTargetC"])
        elif not closed_room_ac and any(k in ac_room.name for k in ("階段", "ホール", "廊下")):
            hab_pool = [
                r for r in model.rooms
                if r.zone_kind == "habitable" and r.idx != src_node and (aux_node is None or r.story == ac_room.story)
            ]
            if not hab_pool:
                hab_pool = [r for r in model.rooms if r.zone_kind == "habitable" and r.idx != src_node]
            if hab_pool:
                a_sum_h = max(1.0, sum(r.area_m2 for r in hab_pool))
                sol_nom = solve_controlled(ctrl_node, setpoint_c)
                t_hab_nom = T_out + sum(sol_nom[r.idx - 1] * r.area_m2 for r in hab_pool) / a_sum_h
                if t_hab_nom <= setpoint_c:
                    target_set = setpoint_c
                else:
                    low_set = max(23.8, setpoint_c - 1.6)
                    sol_low = solve_controlled(ctrl_node, low_set)
                    t_hab_low = T_out + sum(sol_low[r.idx - 1] * r.area_m2 for r in hab_pool) / a_sum_h
                    alpha_b = min(1.0, max(0.0, (t_hab_nom - setpoint_c) / max(1e-4, t_hab_nom - t_hab_low)))
                    target_set = round(setpoint_c - alpha_b * (setpoint_c - low_set), 3)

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
    ground_temp_c: float | None = None,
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

    T_g = float(ground_temp_c) if ground_temp_c is not None else outdoor_temp_c
    q_gain = room.internal_gain_w
    shading = float(solar_shading) if solar_shading is not None else (0.45 if mode == "cooling" else 0.12)
    q_sol = room.solar_win_w_factor * shading

    # Exact net thermal supply from macro network (`sum == q_macro_bal` -> `residual_w == 0`),
    # while directional jet `q_jet` distributes spatial grille effect (`f_sup[i] - 1/3`) with strict sign!
    q_macro_bal = ua_tot * (macro_temp_c - outdoor_temp_c) + ua_gnd * (macro_temp_c - T_g) - q_sol - q_gain
    raw_jet = supply_air_m3h * HEAT_CAPACITY_M3H_WK * (supply_temp_c - macro_temp_c)
    if mode == "heating":
        q_jet = max(q_macro_bal, max(0.0, raw_jet))
    else:
        q_jet = min(q_macro_bal, min(0.0, raw_jet))
    q_net_supply = q_macro_bal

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
        -(
            ua_band[i] * outdoor_temp_c
            + ua_gnd_band[i] * T_g
            + g_i * macro_temp_c
            + sol_frac[i] * q_sol
            + (q_gain / 3.0)
            + f_sup[i] * q_jet
            + (q_macro_bal - q_jet) / 3.0
        )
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
    gnd_override = float(hvac_cfg["groundTempC"]) if hvac_cfg.get("groundTempC") is not None else None

    # Secondary pass in cooling mode: evaluate private bedrooms (`主寝室`, `洋室`, `書斎`, `和室`) when their doors are CLOSED
    # (relying solely on BAQOOL `W750xH50` transom + `UC20` undercut buoyancy ~12.7 m3/h while LDK/Hall/Stairs stay open).
    temps_closed: list[float] | None = None
    priv_room_idxs: set[int] = set()
    if mode == "cooling" and not bool(hvac_cfg.get("closedRoomCooling", False)):
        ac_active_nodes = list(loads.keys())
        main_ac_idx = ac_active_nodes[0] if ac_active_nodes else None
        priv_room_idxs = {r.idx for r in model.rooms if _is_closable_private_room(r) and r.idx != main_ac_idx}
        if priv_room_idxs:
            vol_by_idx = {r.idx: r.volume_m3 for r in model.rooms}
            qr_closed = [list(row) for row in qr]
            for a_i in range(1, n + 1):
                for b_i in range(1, n + 1):
                    if a_i != b_i and (a_i in priv_room_idxs or b_i in priv_room_idxs):
                        p_idx_r = a_i if a_i in priv_room_idxs else b_i
                        cap_q = max(4.0, 0.5 * vol_by_idx.get(p_idx_r, 20.0))
                        qr_closed[a_i][b_i] = min(qr_closed[a_i][b_i], cap_q)
            closed_cfg = dict(hvac_cfg)
            closed_cfg["simulatePrivateDoorsClosed"] = True
            if main_ac_idx is not None:
                closed_cfg["fixedHallTargetC"] = round(temps[main_ac_idx], 3)
            temps_closed, _, _ = _solve_energy(model, "cooling", qr_closed, mech_exhaust, closed_cfg)

    rooms_out: list[dict[str, Any]] = []
    closed_overheat_rooms: list[dict[str, Any]] = []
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

        sub = solve_room_subzones(r, temps[r.idx], T_out, gxy, sup_m3h, sup_t, mode, model, solar_shading=shading, ground_temp_c=gnd_override)
        is_priv = r.idx in priv_room_idxs
        cd_mac: float | None = None
        cd_core: float | None = None
        cd_dt: float | None = None
        cd_hot = False
        if is_priv and temps_closed is not None:
            cd_mac = round(temps_closed[r.idx], 2)
            sub_cd = solve_room_subzones(r, temps_closed[r.idx], T_out, gxy, min(sup_m3h, 12.7), sup_t, mode, model, solar_shading=shading, ground_temp_c=gnd_override)
            cd_core = sub_cd["coreLowerTempC"]
            cd_dt = round(cd_mac - round(temps[r.idx], 2), 2)
            cd_hot = bool(cd_mac > 27.5)
            if cd_hot:
                closed_overheat_rooms.append({
                    "ref": r.ref,
                    "story": r.story,
                    "name": r.name,
                    "openTempC": round(temps[r.idx], 2),
                    "closedTempC": cd_mac,
                })
        rooms_out.append({
            "ref": r.ref,
            "name": r.name,
            "story": r.story,
            "zoneKind": r.zone_kind,
            "areaM2": round(r.area_m2, 2),
            "macroTempC": round(temps[r.idx], 2),
            "loadW": round(loads.get(r.idx, 0.0), 1),
            "bbox": r.bbox_mm,
            "polygon": r.polygon_mm,
            "subPolygons": r.sub_polygons_mm,
            "centroid": [round(r.centroid_mm[0], 1), round(r.centroid_mm[1], 1)],
            "isClosablePrivateRoom": is_priv,
            "closedDoorMacroTempC": cd_mac,
            "closedDoorCoreTempC": cd_core,
            "closedDoorDeltaC": cd_dt,
            "closedDoorOverheat": cd_hot,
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
    cd_vals = [float(r["closedDoorMacroTempC"]) for r in rooms_out if r.get("closedDoorMacroTempC") is not None]

    return {
        "mode": mode,
        "outdoorTempC": T_out,
        "underfloorTempC": round(temps[model.underfloor_idx], 2) if model.underfloor_idx else None,
        "totalLoadW": round(total_load_w, 1),
        "habitableMinCoreC": round(min_hab, 2),
        "habitableMaxCoreC": round(max_hab, 2),
        "habitableSpreadC": round(max_hab - min_hab, 2),
        "closedDoorMaxMacroC": round(max(cd_vals), 2) if cd_vals else None,
        "closedDoorOverheatRooms": closed_overheat_rooms,
        "rooms": rooms_out,
        "flows": named_flows,
    }
