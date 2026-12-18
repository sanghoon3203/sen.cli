"""2.5D Sub-Zone Coupled Heating + Cooling + Airflow Physics Solver (pure Python stdlib).

Couples:
1. Macro multi-zone pressure-buoyancy airflow network (Newton-Raphson, power-law orifice +
   stack effect across 1F<->2F void/stair shafts + 0.5 ACH continuous ventilation).
2. Macro zone energy balance (heating with underfloor plenum & cooling with summer solar gain,
   SHF sensible capacity clamp, and BAQOOL underfloor cooling condensation guard).
3. Per-room 2.5D Sub-Zone decomposition (`Perimeter`, `Core-Lower`, `Core-Upper`) driven by
   actual `床ガラリ` (x, y) coordinates: exit short-circuit alpha_sc(d_exit) and window
   cold-downdraft thermal curtain beta_curtain(d_win).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

CP_AIR_J_KGK = 1006.0
RHO_AIR_20C = 1.205
HEAT_CAPACITY_M3H_WK = 0.34  # rho * cp / 3600 [W/(m3/h * K)]
SOLAR_PEAK_W_M2 = {"N": 90.0, "E": 260.0, "S": 320.0, "W": 380.0}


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
    floor_gnd_m2: float = 0.0
    ua_out_wk: float = 0.0
    ua_gnd_wk: float = 0.0
    solar_win_w_factor: float = 0.0
    internal_gain_w: float = 0.0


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
    u_fnd: float
    eta_c: float
    winter_outdoor_c: float
    summer_outdoor_c: float


def _room_overlap_edge(b1: list[float], b2: list[float], tol: float = 350.0) -> tuple[float, tuple[float, float]] | None:
    """Return `(shared_len_mm, midpoint_mm)` if two same-story room bboxes share a wall boundary."""
    x_ov = min(b1[2], b2[2]) - max(b1[0], b2[0])
    y_ov = min(b1[3], b2[3]) - max(b1[1], b2[1])
    # Horizontal boundary (top/bottom)
    if x_ov >= 400.0:
        for y_a in (b1[1], b1[3]):
            for y_b in (b2[1], b2[3]):
                if abs(y_a - y_b) <= tol:
                    xm = (max(b1[0], b2[0]) + min(b1[2], b2[2])) / 2.0
                    return (x_ov, (xm, (y_a + y_b) / 2.0))
    # Vertical boundary (left/right)
    if y_ov >= 400.0:
        for x_a in (b1[0], b1[2]):
            for x_b in (b2[0], b2[2]):
                if abs(x_a - x_b) <= tol:
                    ym = (max(b1[1], b2[1]) + min(b1[3], b2[3])) / 2.0
                    return (y_ov, ((x_a + x_b) / 2.0, ym))
    return None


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
    u_fnd = float((comp.get("foundation") or {}).get("u", 0.34))

    winter_out = float(uvalue_res.get("winterOutdoorC", 3.9))
    summer_out = float(uvalue_res.get("summerOutdoorC", 34.8))

    asm = building_ir.get("assembly") or {}
    stories = asm.get("stories") if isinstance(asm, dict) else None
    raw_stories: list[dict[str, Any]] = []
    if stories:
        raw_stories = [s for s in stories if s.get("kind") in ("floor", "attic")]
    if not raw_stories:
        # Clean fallback from single-view IR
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

    floor_ids = [s.get("id", "1F") for s in raw_stories]
    top_story_id = floor_ids[-1] if floor_ids else "1F"
    bottom_story_id = floor_ids[0] if floor_ids else "1F"

    rooms: list[RoomZone] = []
    story_rooms_map: dict[str, list[RoomZone]] = {}
    conduction_links: list[ConductionLink] = []
    base_openings: list[AirOpening] = []

    node_counter = 1
    for st in raw_stories:
        sid = str(st.get("id", "1F"))
        z_floor = float(st.get("elevationFlMm") or 500.0) / 1000.0
        ch_m = float(st.get("ceilingHeightMm") or 2400.0) / 1000.0
        s_bbox = st.get("bbox") or [0.0, 0.0, 7280.0, 3640.0]
        ext_walls = [w for w in (st.get("walls") or []) if w.get("exterior")]

        # Approximate story exterior boundary if wall flags are missing
        scx = (s_bbox[0] + s_bbox[2]) / 2.0
        scy = (s_bbox[1] + s_bbox[3]) / 2.0

        s_list: list[RoomZone] = []
        for r in st.get("rooms") or []:
            zk = str(r.get("zoneKind", "habitable"))
            if zk in ("void", "exterior"):
                continue
            bb = [float(x) for x in (r.get("bbox") or [0.0, 0.0, 3640.0, 3640.0])]
            area = max(float(r.get("areaM2") or r.get("area") or 6.0), 1.0)
            cx = (bb[0] + bb[2]) / 2.0
            cy = (bb[1] + bb[3]) / 2.0
            names = r.get("names") or ["Room"]
            rname = str(names[0])

            # Check which outer sides touch story exterior faces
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
            # Pick South if available, else longest exterior face for window_pt
            primary_ori = None
            win_pt = (cx, bb[1] + 200.0)
            best_win_rank = -1.0
            for ori, (l_m, pt) in ext_sides.items():
                gross = l_m * ch_m
                win_ratio = 0.22 if ori == "S" else (0.14 if ori in ("E", "W") else 0.08)
                win_a = round(gross * win_ratio, 3)
                ext_wall_m2_by_ori[ori] = round(gross - win_a, 3)
                win_m2_by_ori[ori] = win_a
                rank = win_a * (1.4 if ori == "S" else 1.0)
                if rank > best_win_rank:
                    best_win_rank = rank
                    primary_ori = ori
                    win_pt = pt

            # Exit point default: opposite side toward story center / interior corridor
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

            roof_m2 = area if sid == top_story_id else 0.0
            fnd_m2 = area if sid == bottom_story_id else 0.0
            ua_out = (
                sum(ext_wall_m2_by_ori.values()) * u_wall
                + sum(win_m2_by_ori.values()) * u_win
                + roof_m2 * u_roof
            )
            solar_fac = sum(win_m2_by_ori.get(o, 0.0) * SOLAR_PEAK_W_M2[o] * eta_c for o in ("N", "E", "S", "W"))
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
                floor_gnd_m2=fnd_m2,
                ua_out_wk=round(ua_out, 3),
                ua_gnd_wk=0.0,
                solar_win_w_factor=round(solar_fac, 2),
                internal_gain_w=gain_w,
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
                # Hall/stair/LDK circulation doorways have wider flow area than closed bedroom door undercuts
                both_open = (
                    (ra.zone_kind in ("stair", "non-habitable") and rb.zone_kind in ("stair", "non-habitable"))
                    or ("階段" in ra.name or "階段" in rb.name or "ホール" in ra.name or "ホール" in rb.name or "廊下" in ra.name or "廊下" in rb.name)
                )
                open_a = 0.45 if both_open else 0.025  # m2 effective undercut/doorway
                base_openings.append(
                    AirOpening(ra.idx, rb.idx, open_a, (ra.z_mid_m + rb.z_mid_m) / 2.0, 2.0, f"{ra.ref}<->{rb.ref}")
                )
                if rb.zone_kind in ("stair", "non-habitable") or "階段" in rb.name or "ホール" in rb.name:
                    ra.exit_pt_mm = mid_pt
                if ra.zone_kind in ("stair", "non-habitable") or "階段" in ra.name or "ホール" in ra.name:
                    rb.exit_pt_mm = mid_pt

        # Ensure every room has small outdoor crack leakage so airflow matrix is non-singular
        for r in s_list:
            crack_a = max(0.0012, 0.0002 * r.area_m2)
            base_openings.append(AirOpening(0, r.idx, crack_a, r.z_mid_m, 1.5, f"ext_crack_{r.ref}"))

    # Vertical links between stories (吹抜 void shafts, 階段 stairs, floor-ceiling slabs)
    room_by_ref = {r.ref: r for r in rooms}
    for vl in (asm.get("verticalLinks") or []) if isinstance(asm, dict) else []:
        vkind = vl.get("kind")
        ov_area = float(vl.get("overlapAreaM2") or 0.0)
        if ov_area <= 0.0:
            continue
        low_refs = [rf for rf in (vl.get("lowerRooms") or []) if rf in room_by_ref]
        high_refs = [rf for rf in (vl.get("upperRooms") or []) if rf in room_by_ref]
        low_sid = vl.get("lowerStory", "1F")
        high_sid = vl.get("upperStory", "2F")

        if vkind == "void":
            # Double-height void couples 1F living room(s) strongly to 2F corridor/bedrooms
            src_low = low_refs or [r.ref for r in story_rooms_map.get(low_sid, [])[:1]]
            src_high = [r.ref for r in story_rooms_map.get(high_sid, [])]
            if src_low and src_high:
                r1 = room_by_ref[src_low[0]]
                # Pick nearest upper conditioned room (e.g. hall/bedroom adjacent to 吹抜)
                r2 = min(
                    [room_by_ref[h] for h in src_high],
                    key=lambda ru: _dist(ru.centroid_mm, r1.centroid_mm),
                )
                shaft_a = min(max(ov_area * 0.45, 0.35), 2.5)
                base_openings.append(AirOpening(r1.idx, r2.idx, shaft_a, (r1.z_mid_m + r2.z_mid_m) / 2.0, 2.0, "void_shaft"))
                conduction_links.append(ConductionLink(r1.idx, r2.idx, 3.0 * ov_area))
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
                conduction_links.append(ConductionLink(r1.idx, r2.idx, 1.8 * ov_area))
        elif vkind == "floor-ceiling":
            for lr in low_refs:
                for hr in high_refs:
                    r1, r2 = room_by_ref[lr], room_by_ref[hr]
                    conduction_links.append(ConductionLink(r1.idx, r2.idx, 1.15 * ov_area / max(len(low_refs) * len(high_refs), 1)))

    # Underfloor plenum ("床下") for 1F passive/underfloor heating + floor grille paths
    has_underfloor = bool(params.get("underfloorHeating", True)) and bool(story_rooms_map.get(bottom_story_id))
    underfloor_idx: int | None = None
    underfloor_gnd_ua_wk = 0.0
    underfloor_1f_cond: list[tuple[int, float]] = []

    if has_underfloor:
        underfloor_idx = node_counter
        node_counter += 1
        # Underfloor small crack to outside
        base_openings.append(AirOpening(0, underfloor_idx, 0.0025, 0.2, 1.5, "underfloor_crack"))
        for r in story_rooms_map.get(bottom_story_id, []):
            underfloor_gnd_ua_wk += r.floor_gnd_m2 * u_fnd
            underfloor_1f_cond.append((r.idx, 2.4 * r.area_m2))
    else:
        for r in story_rooms_map.get(bottom_story_id, []):
            r.ua_gnd_wk = round(r.floor_gnd_m2 * u_fnd, 3)

    return BuildingModel(
        rooms=rooms,
        has_underfloor=has_underfloor,
        underfloor_idx=underfloor_idx,
        total_nodes=node_counter - 1,
        base_openings=base_openings,
        conduction_links=conduction_links,
        underfloor_gnd_ua_wk=round(underfloor_gnd_ua_wk, 3),
        underfloor_1f_cond=underfloor_1f_cond,
        u_wall=u_wall,
        u_win=u_win,
        u_roof=u_roof,
        u_fnd=u_fnd,
        eta_c=eta_c,
        winter_outdoor_c=winter_out,
        summer_outdoor_c=summer_out,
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
            # Buoyancy pressure head referenced to opening elevation z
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
    n = model.total_nodes
    T_out = model.winter_outdoor_c if mode == "heating" else model.summer_outdoor_c
    T_g = float(hvac_cfg.get("groundTempC", 13.0 if mode == "heating" else 22.0))

    # Build conductance + airflow advection matrix K (for nodes 1..n in theta = T - T_out)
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
        solar_w = r.solar_win_w_factor * 0.72 if mode == "cooling" else r.solar_win_w_factor * 0.10
        b_base[i] -= r.ua_gnd_wk * (T_g - T_out) + r.internal_gain_w + solar_w

    if model.underfloor_idx is not None:
        ui = model.underfloor_idx - 1
        K[ui][ui] -= model.underfloor_gnd_ua_wk
        b_base[ui] -= model.underfloor_gnd_ua_wk * (T_g - T_out)

    # Advection (upwind enthalpy transport): +c*Q_ji*theta_j - (sum_k c*Q_ik)*theta_i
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

    # Choose HVAC primary source zone & BAQOOL condensation guard
    setpoint_c = float(hvac_cfg.get("heatingSetpointC" if mode == "heating" else "coolingSetpointC", 22.0 if mode == "heating" else 26.0))
    if mode == "heating":
        if model.has_underfloor and model.underfloor_idx is not None:
            src_node = model.underfloor_idx
            target_set = setpoint_c + 2.5  # plenum supply warmer than target 1F room temp
        else:
            src_node = model.rooms[0].idx if model.rooms else 1
            target_set = setpoint_c
        cap_w = float(hvac_cfg.get("heatingCapacityW", 6500.0))
        sign_limit = cap_w
        guard_blocked = False
    else:
        # Cooling mode: BAQOOL guard blocks underfloor cooling! Place AC on upper story main room (or 1F if single story)
        upper_rooms = [r for r in model.rooms if r.story != "1F" and r.zone_kind == "habitable"]
        pool = upper_rooms or [r for r in model.rooms if r.zone_kind == "habitable"] or model.rooms
        ac_room = max(pool, key=lambda r: r.area_m2) if pool else model.rooms[0]
        src_node = ac_room.idx
        target_set = setpoint_c
        cool_total_w = float(hvac_cfg.get("coolingCapacityW", 3600.0))
        shf = float(hvac_cfg.get("coolingSHF", 0.78))
        sign_limit = -(cool_total_w * shf)  # negative = cooling extraction
        guard_blocked = model.has_underfloor and str(hvac_cfg.get("coolingZone", "")).lower() == "underfloor"
        # Circulation coupling from AC to other rooms on non-adjacent paths (doorways open in summer)
        for r in model.rooms:
            if r.idx != src_node:
                d_m = _dist(r.centroid_mm, ac_room.centroid_mm) / 1000.0 + (2.0 if r.story != ac_room.story else 0.0)
                mix_ua = 18.0 * math.exp(-d_m / 7.5)
                add_cond(src_node, r.idx, mix_ua)

    if guard_blocked:
        # Condenser guard forced cooling off
        theta = _solve_linear(K, b_base)
        temps = [T_out] + [T_out + th for th in theta]
        return temps, {i: 0.0 for i in range(1, n + 1)}, 0.0

    # First solve with exact setpoint at src_node (unknowns = theta[1..n], Q_ac)
    A_sp = [row + [0.0] for row in K]
    A_sp[src_node - 1][n] = 1.0  # + Q_ac in energy equation
    set_row = [0.0] * (n + 1)
    set_row[src_node - 1] = 1.0
    A_sp.append(set_row)
    b_sp = list(b_base) + [target_set - T_out]
    sol = _solve_linear(A_sp, b_sp)
    q_ac = sol[n]

    # Clamp to physical rated capacity (no cooling in heating mode, no heating in cooling mode)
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

    temps = [T_out] + [T_out + th for th in theta]
    return temps, {src_node: round(q_ac, 1)}, round(q_ac, 1)


def solve_room_subzones(
    room: RoomZone,
    macro_temp_c: float,
    outdoor_temp_c: float,
    grille_xy_mm: tuple[float, float],
    supply_air_m3h: float,
    supply_temp_c: float,
    mode: str,
    model: BuildingModel,
) -> dict[str, Any]:
    """Solve 3-node 2.5D Sub-Zone balance (`Perimeter`, `Core-Lower`, `Core-Upper`) sensitive to grille XY."""
    d_exit_m = _dist(grille_xy_mm, room.exit_pt_mm) / 1000.0
    d_win_m = _dist(grille_xy_mm, room.window_pt_mm) / 1000.0

    # Short-circuit fraction: air supplied near the doorway/exit bypasses straight to upper/exit layer
    has_active_supply = supply_air_m3h > 1.0 or (room.story == "1F" and model.has_underfloor)
    if has_active_supply:
        alpha_sc = min(0.58, max(0.04, 0.58 * math.exp(-d_exit_m / 1.15)))
    else:
        alpha_sc = 0.12

    # Window thermal-curtain factor: floor grille near window disrupts cold window downdraft
    beta_curtain = math.exp(-d_win_m / 1.05) if room.has_exterior else 0.0

    win_a = sum(room.win_m2_by_ori.values())
    ext_wall_a = sum(room.ext_wall_m2_by_ori.values())
    ua_win_eff = win_a * model.u_win
    # Cold-draft perimeter sink scales with window height & area, canceled up to 70% by curtain plume
    draft_factor = 1.0 - (0.70 * beta_curtain if mode == "heating" else 0.35 * beta_curtain)
    ua_perim_loss = (
        ua_win_eff * (1.0 + 0.85 * draft_factor)
        + 0.70 * ext_wall_a * model.u_wall
        + 0.35 * room.roof_m2 * model.u_roof
    )
    ua_core_low_loss = 0.15 * ext_wall_a * model.u_wall
    ua_core_up_loss = 0.15 * ext_wall_a * model.u_wall + 0.65 * room.roof_m2 * model.u_roof

    # Convective mixing conductances inside the room [W/K]
    k_pc = max(3.0 * room.area_m2, 12.0)  # Perimeter <-> Core-Lower horizontal
    k_pu = max(1.6 * room.area_m2, 6.0)   # Perimeter <-> Core-Upper
    k_lu = max((2.6 if mode == "heating" else 2.2) * room.area_m2, 10.0)  # Core-Lower <-> Core-Upper

    # Effective supply thermal stream into sub-zones [W/K]
    w_sup = max(supply_air_m3h * HEAT_CAPACITY_M3H_WK, 22.0 if (room.story == "1F" and model.has_underfloor) else 8.0)
    f_perim = (1.0 - alpha_sc) * (0.45 * beta_curtain)
    f_low = (1.0 - alpha_sc) * (1.0 - 0.45 * beta_curtain)
    f_up = alpha_sc

    # Stabilizing coupling to room's macro/adjacent enthalpy so sum stays consistent with macro energy
    k_adj = max(8.0, room.area_m2 * 1.1)
    q_gain = room.internal_gain_w
    q_sol = room.solar_win_w_factor * 0.72 if mode == "cooling" else room.solar_win_w_factor * 0.10

    # 3 unknowns: [T_p, T_l, T_u]
    A = [
        [
            -(ua_perim_loss + k_pc + k_pu + k_adj + w_sup * f_perim),
            k_pc,
            k_pu,
        ],
        [
            k_pc,
            -(ua_core_low_loss + k_pc + k_lu + k_adj + w_sup * f_low),
            k_lu,
        ],
        [
            k_pu,
            k_lu,
            -(ua_core_up_loss + k_pu + k_lu + k_adj + w_sup * f_up),
        ],
    ]
    b = [
        -(ua_perim_loss * outdoor_temp_c + k_adj * macro_temp_c + w_sup * f_perim * supply_temp_c + 0.70 * q_sol + 0.15 * q_gain),
        -(ua_core_low_loss * outdoor_temp_c + k_adj * macro_temp_c + w_sup * f_low * supply_temp_c + 0.20 * q_sol + 0.65 * q_gain),
        -(ua_core_up_loss * outdoor_temp_c + k_adj * macro_temp_c + w_sup * f_up * supply_temp_c + 0.10 * q_sol + 0.20 * q_gain),
    ]
    t_p, t_l, t_u = _solve_linear(A, b)

    vert_dt = abs(t_u - t_l)
    cold_draft = max(0.0, t_l - t_p) if mode == "heating" else max(0.0, t_p - t_l)
    if mode == "heating":
        pen_target = abs(22.0 - t_l) * 10.0 + max(0.0, 20.0 - t_p) * 8.0 + vert_dt * 4.5 + alpha_sc * 22.0
    else:
        pen_target = max(0.0, t_l - 26.5) * 10.0 + max(0.0, t_p - 28.0) * 6.0 + vert_dt * 3.0 + alpha_sc * 18.0
    score = round(max(0.0, min(100.0, 100.0 - pen_target)), 1)

    return {
        "grilleXY": [round(grille_xy_mm[0], 1), round(grille_xy_mm[1], 1)],
        "dExitM": round(d_exit_m, 2),
        "dWindowM": round(d_win_m, 2),
        "shortCircuitPct": round(alpha_sc * 100.0, 1),
        "curtainFactor": round(beta_curtain, 3),
        "perimeterTempC": round(t_p, 2),
        "coreLowerTempC": round(t_l, 2),
        "coreUpperTempC": round(t_u, 2),
        "verticalDeltaTC": round(t_u - t_l, 2),
        "coldDraftC": round(cold_draft, 2),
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
    n = model.total_nodes
    T_out = model.winter_outdoor_c if mode == "heating" else model.summer_outdoor_c

    # Combine base openings + floor grilles from underfloor plenum into 1F rooms
    openings = list(model.base_openings)
    grille_area_m2 = float(hvac_cfg.get("grilleAreaCm2", 200.0)) / 10000.0
    if model.has_underfloor and model.underfloor_idx is not None:
        for r in model.rooms:
            if r.story == "1F" and r.zone_kind != "bath":
                openings.append(
                    AirOpening(model.underfloor_idx, r.idx, grille_area_m2, r.z_floor_m, 2.0, f"grille_{r.ref}")
                )

    # 0.5 ACH continuous mechanical exhaust on conditioned zones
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

    # Resolve 2.5D Sub-Zones per room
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
                # Direct AC discharge stream temperature estimate
                sup_m3h = max(r.volume_m3 * 3.0, 90.0)
                sup_t = temps[r.idx] + loads[r.idx] / (sup_m3h * HEAT_CAPACITY_M3H_WK)

        sub = solve_room_subzones(r, temps[r.idx], T_out, gxy, sup_m3h, sup_t, mode, model)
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

    # Convert node indices in flows to readable room refs
    idx_to_ref = {r.idx: r.ref for r in model.rooms}
    if model.underfloor_idx is not None:
        idx_to_ref[model.underfloor_idx] = "underfloor"
    named_flows = []
    for f in flows_out:
        named_flows.append({
            "from": idx_to_ref.get(f["from"], str(f["from"])),
            "to": idx_to_ref.get(f["to"], str(f["to"])),
            "name": f["name"],
            "m3h": f["m3h"],
        })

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
