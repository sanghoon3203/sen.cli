"""柱芯 (Hashira / Column-Centerline) Grid Block-Zoning Engine for BAQOOL.

Implements the authentic Japanese BAQOOL `ブロック付け` methodology:
1. Extract structural column centerlines (`柱芯` / `通り芯`, typically 910mm / 455mm shaku module)
   from `assembly.stories[*].columns` and wall centerlines across 1F & 2F.
2. Tile the entire conditioned envelope of `床下(B)`, `1F`, and `2F` onto the **exact same
   shared 柱芯 cellular grid** — guaranteeing 0mm wall-thickness gaps, 0mm overlaps, and
   sum(block areas) == true architectural floor area.
3. Crawlspace (`床下`) rules matching official BAQOOL office plots:
   - Exclude ONLY `玄関 土間コンクリート` / `土間収納` / `ポーチ` (NEVER exclude `浴室`, `脱衣室`, `UT`!).
   - Place `① 給気室` at stair return (`910×910` ~ `1060×1820`) and `② 熱源室` as a generous
     rectangular plenum (`22% ~ 38%` of crawlspace, ~`12 ~ 24 m²`) anchored at the real
     `床下AC` / `床下エアコン位置` callout (including exterior leader-line notes!).
   - Partition remaining crawlspace cells cleanly along structural 柱芯 / foundation girder
     lines into compact rectangular/L-shaped bays (`③..k`), keeping every bay 1–2 hops from ②.
4. Derive exact 柱芯 outer boundary polygons, exact `B↔1F` and `1F↔2F` inter-story overlap
   areas, and exact full-contact `B↔B` / `1F↔1F` / `2F↔2F` shared boundary lengths directly
   from the shared cell grid (zero missing pairs, zero orphan blocks).
"""
from __future__ import annotations

import math
from collections import defaultdict, deque
from typing import Any

from .physics import RoomZone


def _cluster_coords(
    weighted_vals: list[tuple[float, float]],
    tol_mm: float = 160.0,
    min_gap_mm: float = 300.0,
) -> list[float]:
    """Cluster 1D coordinates into clean structural 柱芯 gridlines."""
    if not weighted_vals:
        return []
    pts = sorted(weighted_vals, key=lambda x: x[0])
    clusters: list[list[tuple[float, float]]] = [[pts[0]]]
    for v, w in pts[1:]:
        # Compare to running weighted mean of current cluster
        c_sum = sum(x * wt for x, wt in clusters[-1])
        w_sum = sum(wt for _, wt in clusters[-1])
        mean_v = c_sum / max(w_sum, 1e-6)
        if abs(v - mean_v) <= tol_mm:
            clusters[-1].append((v, w))
        else:
            clusters.append([(v, w)])

    # Compute weighted center of each cluster, preferring actual column hits (w >= 2.0)
    raw_lines: list[tuple[float, float]] = []
    for cl in clusters:
        col_hits = [(x, w) for x, w in cl if w >= 2.0]
        use = col_hits if col_hits else cl
        w_tot = sum(w for _, w in use)
        center = sum(x * w for x, w in use) / max(w_tot, 1e-6)
        raw_lines.append((round(center, 1), sum(w for _, w in cl)))

    # Merge gridlines closer than min_gap_mm (keeping stronger-supported line)
    merged: list[tuple[float, float]] = []
    for pos, w in raw_lines:
        if merged and (pos - merged[-1][0]) < min_gap_mm:
            if w > merged[-1][1]:
                merged[-1] = (pos, w)
        else:
            merged.append((pos, w))
    return [p for p, _ in merged]


def _bbox_ov_m2(a: list[float], b: list[float]) -> float:
    ox = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    oy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return (ox * oy) / 1.0e6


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


def _room_cell_overlap_m2(cell_bb: list[float], rz: RoomZone) -> float:
    """Overlap area (m²) between a 柱芯 grid cell and a RoomZone (using sub-polygons/sub-bboxes)."""
    cx = (cell_bb[0] + cell_bb[2]) * 0.5
    cy = (cell_bb[1] + cell_bb[3]) * 0.5
    cell_a = max(1e-6, (cell_bb[2] - cell_bb[0]) * (cell_bb[3] - cell_bb[1]) / 1e6)
    polys = [p for p in (rz.sub_polygons_mm or ([rz.polygon_mm] if rz.polygon_mm else [])) if p and len(p) >= 3]
    if polys:
        # 3x3 sub-grid sampling inside the cell for accurate non-convex polygon overlap
        hits = 0
        dx = (cell_bb[2] - cell_bb[0]) / 3.0
        dy = (cell_bb[3] - cell_bb[1]) / 3.0
        for sx in range(3):
            px = cell_bb[0] + (sx + 0.5) * dx
            for sy in range(3):
                py = cell_bb[1] + (sy + 0.5) * dy
                if any(_pt_in_poly(px, py, p) for p in polys):
                    hits += 1
        if hits > 0:
            return cell_a * (hits / 9.0)
        # Fallback if thin inner-wall gap keeps sample points just outside
        sbs = rz.sub_bboxes_mm or [rz.bbox_mm]
        return min(cell_a, sum(_bbox_ov_m2(cell_bb, sb) for sb in sbs)) * 0.65
    sbs = rz.sub_bboxes_mm or [rz.bbox_mm]
    return min(cell_a, sum(_bbox_ov_m2(cell_bb, sb) for sb in sbs))


def _cells_to_outer_polygons(
    cells: set[tuple[int, int]],
    xs: list[float],
    ys: list[float],
) -> list[list[list[float]]]:
    """Trace exact orthogonal 柱芯 outer boundary polygon(s) for a set of grid cells."""
    if not cells:
        return []
    # Build directed boundary edges (CCW around filled cells)
    adj: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for ix, iy in cells:
        if (ix, iy - 1) not in cells:  # bottom edge: left -> right
            adj[(ix, iy)].append((ix + 1, iy))
        if (ix + 1, iy) not in cells:  # right edge: bottom -> top
            adj[(ix + 1, iy)].append((ix + 1, iy + 1))
        if (ix, iy + 1) not in cells:  # top edge: right -> left
            adj[(ix + 1, iy + 1)].append((ix, iy + 1))
        if (ix - 1, iy) not in cells:  # left edge: top -> bottom
            adj[(ix, iy + 1)].append((ix, iy))

    visited: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    loops: list[list[list[float]]] = []

    for start_u, outs in list(adj.items()):
        for start_v in outs:
            if (start_u, start_v) in visited:
                continue
            loop_idx: list[tuple[int, int]] = [start_u]
            u, v = start_u, start_v
            visited.add((u, v))
            steps = 0
            while v != start_u and steps < 5000:
                steps += 1
                loop_idx.append(v)
                cands = [w for w in adj.get(v, []) if (v, w) not in visited]
                if not cands:
                    break
                if len(cands) == 1:
                    nxt = cands[0]
                else:
                    # Prefer turning right (smallest interior loop / non-self-crossing at pinch vertices)
                    dx, dy = v[0] - u[0], v[1] - u[1]
                    right_dir = (dy, -dx)
                    nxt = next((w for w in cands if (w[0] - v[0], w[1] - v[1]) == right_dir), cands[0])
                visited.add((v, nxt))
                u, v = v, nxt
            # Remove collinear intermediate vertices along straight 柱芯 lines
            clean: list[tuple[int, int]] = []
            m = len(loop_idx)
            for k in range(m):
                p_prev = loop_idx[(k - 1) % m]
                p_cur = loop_idx[k]
                p_next = loop_idx[(k + 1) % m]
                if (p_cur[0] - p_prev[0]) * (p_next[1] - p_cur[1]) != (p_cur[1] - p_prev[1]) * (p_next[0] - p_cur[0]):
                    clean.append(p_cur)
            if len(clean) >= 3:
                poly_mm = [[round(xs[px], 1), round(ys[py], 1)] for px, py in clean]
                # Compute signed area; keep positive (outer) contours first
                s_area = 0.0
                for k in range(len(poly_mm)):
                    x0, y0 = poly_mm[k]
                    x1, y1 = poly_mm[(k + 1) % len(poly_mm)]
                    s_area += x0 * y1 - x1 * y0
                if s_area > 0.0:
                    loops.append(poly_mm)

    if not loops:
        ix0 = min(c[0] for c in cells)
        iy0 = min(c[1] for c in cells)
        ix1 = max(c[0] for c in cells) + 1
        iy1 = max(c[1] for c in cells) + 1
        return [[[xs[ix0], ys[iy0]], [xs[ix1], ys[iy0]], [xs[ix1], ys[iy1]], [xs[ix0], ys[iy1]]]]

    # Largest outer contour first
    def _abs_area(p: list[list[float]]) -> float:
        return abs(sum(p[k][0] * p[(k + 1) % len(p)][1] - p[(k + 1) % len(p)][0] * p[k][1] for k in range(len(p)))) * 0.5

    loops.sort(key=_abs_area, reverse=True)
    return loops


def _cells_bbox(cells: set[tuple[int, int]], xs: list[float], ys: list[float]) -> list[float]:
    ix0 = min(c[0] for c in cells)
    iy0 = min(c[1] for c in cells)
    ix1 = max(c[0] for c in cells) + 1
    iy1 = max(c[1] for c in cells) + 1
    return [round(xs[ix0], 1), round(ys[iy0], 1), round(xs[ix1], 1), round(ys[iy1], 1)]


def _cells_area_m2(cells: set[tuple[int, int]], xs: list[float], ys: list[float]) -> float:
    return sum((xs[ix + 1] - xs[ix]) * (ys[iy + 1] - ys[iy]) for ix, iy in cells) / 1.0e6


def _cells_centroid(cells: set[tuple[int, int]], xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Return an interior-guaranteed label point (center of cell closest to area-weighted centroid)."""
    tot_a = 0.0
    sx = 0.0
    sy = 0.0
    for ix, iy in cells:
        a = (xs[ix + 1] - xs[ix]) * (ys[iy + 1] - ys[iy])
        cx = (xs[ix] + xs[ix + 1]) * 0.5
        cy = (ys[iy] + ys[iy + 1]) * 0.5
        sx += cx * a
        sy += cy * a
        tot_a += a
    if tot_a <= 1e-6:
        return (0.0, 0.0)
    gx, gy = sx / tot_a, sy / tot_a
    # Snap to the cell containing (gx, gy) or nearest cell center so label always sits INSIDE L-shaped blocks
    best = min(
        cells,
        key=lambda c: math.hypot((xs[c[0]] + xs[c[0] + 1]) * 0.5 - gx, (ys[c[1]] + ys[c[1] + 1]) * 0.5 - gy),
    )
    if xs[best[0]] <= gx <= xs[best[0] + 1] and ys[best[1]] <= gy <= ys[best[1] + 1]:
        return (round(gx, 1), round(gy, 1))
    return (round((xs[best[0]] + xs[best[0] + 1]) * 0.5, 1), round((ys[best[1]] + ys[best[1] + 1]) * 0.5, 1))


def _shared_boundary_m(
    cells_a: set[tuple[int, int]],
    cells_b: set[tuple[int, int]],
    xs: list[float],
    ys: list[float],
) -> float:
    """Exact total length (m) of shared 柱芯 edges between two disjoint cell sets."""
    total_mm = 0.0
    for ix, iy in cells_a:
        if (ix + 1, iy) in cells_b:
            total_mm += ys[iy + 1] - ys[iy]
        if (ix - 1, iy) in cells_b:
            total_mm += ys[iy + 1] - ys[iy]
        if (ix, iy + 1) in cells_b:
            total_mm += xs[ix + 1] - xs[ix]
        if (ix, iy - 1) in cells_b:
            total_mm += xs[ix + 1] - xs[ix]
    return round(total_mm / 1000.0, 3)


def _outer_exposed_perim_m(
    block_cells: set[tuple[int, int]],
    all_floor_cells: set[tuple[int, int]],
    xs: list[float],
    ys: list[float],
) -> float:
    """Exact exposed exterior perimeter (m) of a block along the outer boundary of `all_floor_cells`."""
    total_mm = 0.0
    for ix, iy in block_cells:
        if (ix + 1, iy) not in all_floor_cells:
            total_mm += ys[iy + 1] - ys[iy]
        if (ix - 1, iy) not in all_floor_cells:
            total_mm += ys[iy + 1] - ys[iy]
        if (ix, iy + 1) not in all_floor_cells:
            total_mm += xs[ix + 1] - xs[ix]
        if (ix, iy - 1) not in all_floor_cells:
            total_mm += xs[ix + 1] - xs[ix]
    return round(total_mm / 1000.0, 3)


def _connected_components(cells: set[tuple[int, int]]) -> list[set[tuple[int, int]]]:
    rem = set(cells)
    comps: list[set[tuple[int, int]]] = []
    while rem:
        seed = next(iter(rem))
        comp: set[tuple[int, int]] = {seed}
        rem.remove(seed)
        q = deque([seed])
        while q:
            ix, iy = q.popleft()
            for nb in ((ix + 1, iy), (ix - 1, iy), (ix, iy + 1), (ix, iy - 1)):
                if nb in rem:
                    rem.remove(nb)
                    comp.add(nb)
                    q.append(nb)
        comps.append(comp)
    comps.sort(key=len, reverse=True)
    return comps


def build_hashira_grid_zoning(
    building_ir: dict[str, Any],
    r1_rooms: list[RoomZone],
    r2_rooms: list[RoomZone],
    ldk_room: RoomZone,
    stair_or_hall_1f: RoomZone,
    cad_hints: dict[str, Any],
    total_fnd_perim: float,
    *,
    has_2f: bool,
    story_1f: dict[str, Any] | None = None,
    story_2f: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build exact shared 柱芯 grid zoning for `床下(B)`, `1F`, and `2F`.

    Returns None only if fewer than 2 gridlines exist on either axis (synthetic tiny unit tests).
    """
    if not r1_rooms:
        return None

    # 1. Collect structural column centerlines (柱芯) + wall centerlines + room outer extents
    x_samples: list[tuple[float, float]] = []
    y_samples: list[tuple[float, float]] = []

    all_rooms = r1_rooms + r2_rooms
    env_x0 = min(r.bbox_mm[0] for r in all_rooms) - 250.0
    env_y0 = min(r.bbox_mm[1] for r in all_rooms) - 250.0
    env_x1 = max(r.bbox_mm[2] for r in all_rooms) + 250.0
    env_y1 = max(r.bbox_mm[3] for r in all_rooms) + 250.0

    for st in (story_1f, story_2f):
        if not st:
            continue
        for col in st.get("columns") or []:
            at = col.get("at") or []
            if len(at) < 2:
                continue
            cx, cy = float(at[0]), float(at[1])
            if env_x0 <= cx <= env_x1 and env_y0 <= cy <= env_y1:
                w_col = 4.0 if col.get("isThrough") else 3.0
                x_samples.append((cx, w_col))
                y_samples.append((cy, w_col))
        for wl in st.get("walls") or []:
            a, b = wl.get("a") or [], wl.get("b") or []
            if len(a) < 2 or len(b) < 2:
                continue
            ax, ay, bx, by = float(a[0]), float(a[1]), float(b[0]), float(b[1])
            if not (env_x0 <= ax <= env_x1 and env_y0 <= ay <= env_y1 and env_x0 <= bx <= env_x1 and env_y0 <= by <= env_y1):
                continue
            if abs(ax - bx) <= 40.0 and abs(ay - by) >= 400.0:
                x_samples.append(((ax + bx) * 0.5, 1.5))
            if abs(ay - by) <= 40.0 and abs(ax - bx) >= 400.0:
                y_samples.append(((ay + by) * 0.5, 1.5))

    # Add room bounding edges expanded outward by half wall thickness (~65mm) as weak support
    half_wall = 65.0
    for rz in all_rooms:
        for sb in (rz.sub_bboxes_mm or [rz.bbox_mm]):
            x_samples.append((float(sb[0]) - half_wall, 0.7))
            x_samples.append((float(sb[2]) + half_wall, 0.7))
            y_samples.append((float(sb[1]) - half_wall, 0.7))
            y_samples.append((float(sb[3]) + half_wall, 0.7))

    xs = _cluster_coords(x_samples, tol_mm=160.0, min_gap_mm=340.0)
    ys = _cluster_coords(y_samples, tol_mm=160.0, min_gap_mm=340.0)
    if len(xs) < 2 or len(ys) < 2:
        return None

    nx = len(xs) - 1
    ny = len(ys) - 1

    def _assign_story_cells(
        rooms: list[RoomZone],
        st_meta: dict[str, Any] | None,
        *,
        is_upper_story: bool = False,
        stair_bbs: list[list[float]] | None = None,
        hall_points: list[tuple[float, float]] | None = None,
    ) -> dict[str, set[tuple[int, int]]]:
        """Assign every conditioned 柱芯 cell on a story to a single RoomZone (0mm gap, 0mm overlap)."""
        if not rooms:
            return {}
        # Collect explicit exterior/porch/balcony polygons to never bleed into
        excl_bbs: list[list[float]] = []
        for rm in (st_meta.get("rooms") or []) if st_meta else []:
            nms = "".join(str(x) for x in (rm.get("names") or []))
            if str(rm.get("zoneKind") or "") == "exterior" or (
                any(k in nms for k in ("ポーチ", "バルコニー", "ベランダ", "テラス"))
                and not any(k in nms for k in ("玄関", "LDK", "洋室", "和室", "ホール"))
            ):
                bb = rm.get("bbox")
                if bb and len(bb) == 4:
                    excl_bbs.append([float(v) for v in bb])

        # Identify 2F Hall/Stair block ref so stairwell & enclosed corridor cells belong seamlessly to it
        hall_ref = next(
            (rz.ref for rz in rooms if any(k in rz.name for k in ("階段・ホール", "ホール", "廊下", "階段"))),
            None,
        )
        toilet_refs = {rz.ref for rz in rooms if any(k in rz.name.upper() for k in ("トイレ", "WC"))}

        cell_owner: dict[tuple[int, int], str] = {}
        for ix in range(nx):
            for iy in range(ny):
                cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
                # Skip cells dominated by exterior porch/balcony
                if any(_bbox_ov_m2(cbb, eb) / ca >= 0.55 for eb in excl_bbs):
                    continue
                best_ref = None
                best_ov = 0.0
                for rz in rooms:
                    ov = _room_cell_overlap_m2(cbb, rz)
                    # Protect standalone トイレ from losing its dedicated cell to a larger adjacent hall
                    eff_ov = ov * (1.25 if rz.ref in toilet_refs else 1.0)
                    if eff_ov > best_ov:
                        best_ov = eff_ov
                        best_ref = rz.ref
                raw_best = _room_cell_overlap_m2(cbb, next(r for r in rooms if r.ref == best_ref)) if best_ref else 0.0
                if best_ref is not None and (raw_best / ca) >= 0.18:
                    cell_owner[(ix, iy)] = best_ref

        # 4-Ray + Column-Wall Interior Enclosure Flood (BOTH 1F and 2F!):
        # Fills interior stairwells, hallways, and mechanical alcoves (e.g. エコキュート, 階段下収納, PS)
        # flush with the building's exterior column wall while NEVER bleeding into exterior porches or 下屋 notches.
        if cell_owner:
            col_pts_st = [
                (float(c["at"][0]), float(c["at"][1]))
                for c in ((st_meta.get("columns") or []) if st_meta else [])
                if len(c.get("at") or []) >= 2
            ]
            f_ix0 = min(c[0] for c in cell_owner)
            f_ix1 = max(c[0] for c in cell_owner)
            f_iy0 = min(c[1] for c in cell_owner)
            f_iy1 = max(c[1] for c in cell_owner)

            # On 2F, first unconditionally claim stair & DN/ホール cells into `2F 階段・ホール`
            if is_upper_story and hall_ref is not None:
                for ix in range(f_ix0, f_ix1 + 1):
                    for iy in range(f_iy0, f_iy1 + 1):
                        if (ix, iy) in cell_owner:
                            continue
                        cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                        ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
                        if any(_bbox_ov_m2(cbb, eb) / ca >= 0.45 for eb in excl_bbs):
                            continue
                        hit_stair = any(_bbox_ov_m2(cbb, sb) / ca >= 0.22 for sb in (stair_bbs or []))
                        hit_hpt = any(cbb[0] - 120.0 <= px <= cbb[2] + 120.0 and cbb[1] - 120.0 <= py <= cbb[3] + 120.0 for px, py in (hall_points or []))
                        if hit_stair or hit_hpt:
                            cell_owner[(ix, iy)] = hall_ref

            def _has_col_on_edge(x_a: float, x_b: float, y_line: float) -> bool:
                return any(x_a - 240.0 <= cx <= x_b + 240.0 and abs(cy - y_line) <= 240.0 for cx, cy in col_pts_st)

            def _has_col_on_vert(x_line: float, y_a: float, y_b: float) -> bool:
                return any(abs(cx - x_line) <= 240.0 and y_a - 240.0 <= cy <= y_b + 240.0 for cx, cy in col_pts_st)

            enclosed_pocket: set[tuple[int, int]] = set()
            for _ in range(6):
                newly_found: set[tuple[int, int]] = set()
                active = set(cell_owner.keys()) | enclosed_pocket
                for ix in range(f_ix0, f_ix1 + 1):
                    for iy in range(f_iy0, f_iy1 + 1):
                        if (ix, iy) in active:
                            continue
                        cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                        ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
                        if any(_bbox_ov_m2(cbb, eb) / ca >= 0.45 for eb in excl_bbs):
                            continue
                        has_l = any((kx, iy) in active for kx in range(f_ix0, ix))
                        has_r = any((kx, iy) in active for kx in range(ix + 1, f_ix1 + 1))
                        has_d = any((ix, ky) in active for ky in range(f_iy0, iy))
                        has_u = any((ix, ky) in active for ky in range(iy + 1, f_iy1 + 1))
                        horiz_ok = (has_l and has_r) or (
                            (has_l and _has_col_on_vert(xs[ix + 1], ys[iy], ys[iy + 1]))
                            or (has_r and _has_col_on_vert(xs[ix], ys[iy], ys[iy + 1]))
                        )
                        vert_ok = (has_d and has_u) or (
                            (has_d and _has_col_on_edge(xs[ix], xs[ix + 1], ys[iy + 1]))
                            or (has_u and _has_col_on_edge(xs[ix], xs[ix + 1], ys[iy]))
                        )
                        if not any(nb in active for nb in ((ix - 1, iy), (ix + 1, iy), (ix, iy - 1), (ix, iy + 1))):
                            continue
                        if (has_l and has_r and vert_ok) or (has_d and has_u and horiz_ok):
                            newly_found.add((ix, iy))
                if not newly_found:
                    break
                enclosed_pocket |= newly_found

            if enclosed_pocket:
                wet_refs = {
                    rz.ref for rz in rooms
                    if any(k in rz.name for k in ("浴室", "脱衣", "ユーティ", "ランドリー", "洗面", "家事"))
                }
                for comp in _connected_components(enclosed_pocket):
                    edge_votes: dict[str, float] = defaultdict(float)
                    for ix, iy in comp:
                        for nb, el in (
                            ((ix - 1, iy), ys[iy + 1] - ys[iy]),
                            ((ix + 1, iy), ys[iy + 1] - ys[iy]),
                            ((ix, iy - 1), xs[ix + 1] - xs[ix]),
                            ((ix, iy + 1), xs[ix + 1] - xs[ix]),
                        ):
                            if nb in cell_owner:
                                edge_votes[cell_owner[nb]] += el
                    if not edge_votes:
                        continue
                    if is_upper_story and hall_ref is not None and (hall_ref in edge_votes or len(edge_votes) >= 2):
                        chosen = hall_ref
                    else:
                        # Assign the entire contiguous alcove (e.g. エコキュート / 階段下収納) to ONE clean adjacent room
                        # so 455mm half-module lines never slice a mechanical closet into jagged steps.
                        chosen = max(
                            edge_votes.items(),
                            key=lambda kv: kv[1] * (0.15 if kv[0] in toilet_refs else (1.12 if kv[0] in wet_refs else 1.0)),
                        )[0]
                    for c in comp:
                        cell_owner[c] = chosen

        # Fill enclosed interior voids (wall-thickness slits, stair cores, hidden chases surrounded on >=3 sides or opposite sides)
        for _ in range(3):
            added: dict[tuple[int, int], str] = {}
            for ix in range(nx):
                for iy in range(ny):
                    if (ix, iy) in cell_owner:
                        continue
                    cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                    ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
                    if any(_bbox_ov_m2(cbb, eb) / ca >= 0.45 for eb in excl_bbs):
                        continue
                    l_own = cell_owner.get((ix - 1, iy))
                    r_own = cell_owner.get((ix + 1, iy))
                    d_own = cell_owner.get((ix, iy - 1))
                    u_own = cell_owner.get((ix, iy + 1))
                    nbs = [x for x in (l_own, r_own, d_own, u_own) if x is not None]
                    if len(nbs) >= 3 or (l_own is not None and r_own is not None) or (d_own is not None and u_own is not None):
                        if is_upper_story and hall_ref and hall_ref in nbs:
                            added[(ix, iy)] = hall_ref
                            continue
                        edge_votes: dict[str, float] = defaultdict(float)
                        if l_own:
                            edge_votes[l_own] += ys[iy + 1] - ys[iy]
                        if r_own:
                            edge_votes[r_own] += ys[iy + 1] - ys[iy]
                        if d_own:
                            edge_votes[d_own] += xs[ix + 1] - xs[ix]
                        if u_own:
                            edge_votes[u_own] += xs[ix + 1] - xs[ix]
                        added[(ix, iy)] = max(edge_votes.items(), key=lambda kv: kv[1])[0]
            if not added:
                break
            cell_owner.update(added)

        by_ref: dict[str, set[tuple[int, int]]] = {rz.ref: set() for rz in rooms}
        for c, rf in cell_owner.items():
            by_ref[rf].add(c)

        # Ensure every RoomZone owns at least 1 cell (nearest cell to its centroid)
        for rz in rooms:
            if by_ref[rz.ref]:
                continue
            rcx, rcy = rz.centroid_mm
            best_c = min(
                ((ix, iy) for ix in range(nx) for iy in range(ny)),
                key=lambda c: math.hypot((xs[c[0]] + xs[c[0] + 1]) * 0.5 - rcx, (ys[c[1]] + ys[c[1] + 1]) * 0.5 - rcy),
            )
            by_ref[rz.ref].add(best_c)
        return by_ref

    # Collect stair bboxes (1F + 2F stairs & 階段 rooms) and 2F hall/DN markers for gap-free 2F 階段・ホール
    stair_bbs_all: list[list[float]] = []
    for st in (story_1f, story_2f):
        if not st:
            continue
        for st_obj in st.get("stairs") or []:
            sbb = st_obj.get("bbox")
            if sbb and len(sbb) == 4:
                stair_bbs_all.append([float(v) for v in sbb])
        for rm in st.get("rooms") or []:
            nms = "".join(str(x) for x in (rm.get("names") or []))
            if rm.get("zoneKind") == "stair" or "階段" in nms:
                rbb = rm.get("bbox")
                if rbb and len(rbb) == 4:
                    stair_bbs_all.append([float(v) for v in rbb])
    hall_pts_2f: list[tuple[float, float]] = []
    if story_2f:
        s2_off = ((story_2f.get("registration") or {}).get("offset")) or [0.0, 0.0]
        s2_src = str(story_2f.get("sourceFile") or "")
        for tv in (building_ir.get("texts") or []):
            t = str(tv.get("text") or "").strip()
            tu = t.upper()
            if not (tu in ("DN", "UP") or tu.startswith("DN ") or "階段" in t or t in ("ホール", "ホールB", "廊下")):
                continue
            sf = str(tv.get("sourceFile") or "")
            if s2_src and sf and sf.split("/")[-1] != s2_src.split("/")[-1]:
                continue
            at = tv.get("at") or []
            if len(at) >= 2:
                hall_pts_2f.append((float(at[0]) + float(s2_off[0]), float(at[1]) + float(s2_off[1])))

    f1_cells_by_ref = _assign_story_cells(r1_rooms, story_1f, is_upper_story=False)
    f2_cells_by_ref = (
        _assign_story_cells(r2_rooms, story_2f, is_upper_story=True, stair_bbs=stair_bbs_all, hall_points=hall_pts_2f)
        if r2_rooms
        else {}
    )
    hall_2f_ref = next(
        (rz.ref for rz in r2_rooms if any(k in rz.name for k in ("階段・ホール", "ホール", "廊下", "階段"))),
        None,
    ) if r2_rooms else None
    all_1f_cells: set[tuple[int, int]] = set().union(*f1_cells_by_ref.values()) if f1_cells_by_ref else set()
    all_2f_cells: set[tuple[int, int]] = set().union(*f2_cells_by_ref.values()) if f2_cells_by_ref else set()
    if not all_1f_cells:
        return None

    # 2. Identify ONLY `玄関 土間コンクリート` / `土間収納` cells to exclude from crawlspace
    #    (NEVER exclude `浴室`, `脱衣室`, `UT`, `トイレ`, `パントリー` — matching official BAQOOL rules!)
    genkan_bbs: list[list[float]] = []
    for rm in ((story_1f or {}).get("rooms") or []):
        nms = [str(x) for x in (rm.get("names") or [])]
        has_doma = any(k in x for x in nms for k in ("土間", "土間収納", "SCL", "SIC", "ポーチ"))
        has_gk = any("玄関" in x and "玄関収納" not in x for x in nms)
        has_hl = any("ホール" in x for x in nms)
        bb = rm.get("bbox")
        if not bb or len(bb) != 4:
            continue
        if has_doma or (has_gk and not has_hl):
            genkan_bbs.append([float(v) for v in bb])
        elif has_gk and has_hl:
            # Combined `玄関・ホール`: exclude only the exterior-door half (cells touching exterior near entrance door/porch)
            # Find porch or entrance door text near this bbox
            gk_pts = []
            for tv in (building_ir.get("texts") or []):
                t = str(tv.get("text") or "").strip()
                if t in ("玄関", "※床タイル", "※タイル貼", "D01") or "玄関" == t:
                    at = tv.get("at") or []
                    if len(at) >= 2:
                        off = ((story_1f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
                        px, py = float(at[0]) + float(off[0]), float(at[1]) + float(off[1])
                        if float(bb[0]) - 600 <= px <= float(bb[2]) + 600 and float(bb[1]) - 600 <= py <= float(bb[3]) + 600:
                            gk_pts.append((px, py))
            if gk_pts:
                gx0 = min(p[0] for p in gk_pts) - 700.0
                gy0 = min(p[1] for p in gk_pts) - 700.0
                gx1 = max(p[0] for p in gk_pts) + 700.0
                gy1 = max(p[1] for p in gk_pts) + 700.0
                genkan_bbs.append([max(float(bb[0]), gx0), max(float(bb[1]), gy0), min(float(bb[2]), gx1), min(float(bb[3]), gy1)])

    crawl_pool: set[tuple[int, int]] = set()
    excluded_genkan_cells: set[tuple[int, int]] = set()
    for ix, iy in all_1f_cells:
        cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
        ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
        if any(_bbox_ov_m2(cbb, gb) / ca >= 0.45 for gb in genkan_bbs):
            excluded_genkan_cells.add((ix, iy))
        else:
            crawl_pool.add((ix, iy))
    # Safety: never exclude more than 22% of 1F cells
    if len(crawl_pool) < max(3, int(len(all_1f_cells) * 0.72)):
        crawl_pool = set(all_1f_cells)
        excluded_genkan_cells = set()

    # Keep largest connected component of crawlspace (merge any stray disconnected single cell back into crawl_pool)
    comps_c = _connected_components(crawl_pool)
    if len(comps_c) > 1:
        crawl_pool = set(all_1f_cells) - excluded_genkan_cells

    # 3. Locate `① 給気室` (stair 1~5 steps / return grille) and `② 熱源室` (REAL `床下AC` callout, even outside perimeter!)
    f1_bb = _cells_bbox(all_1f_cells, xs, ys)
    s1_off = ((story_1f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
    s1_src = str((story_1f or {}).get("sourceFile") or "")

    # Scan ALL 1F texts (including exterior margin leader notes up to 3.5m outside building!) for explicit 床下AC
    ac_anchor: tuple[float, float] | None = None
    best_ac_pri = 99
    for tv in (building_ir.get("texts") or []):
        if tv.get("onPaper") is False:
            continue
        txt = str(tv.get("text") or "").strip()
        if not txt or len(txt) > 45:
            continue
        if any(bad in txt for bad in ("室外機", "リモコン", "サーモ", "設置しない", "施工例", "凡例", "ダクト経路", ":")):
            continue
        up = txt.upper()
        is_ac_pos = (
            "床下エアコン位置" in txt
            or "床下暖房用AC" in up
            or "床下エアコン" in txt
            or "床下AC" in up
        )
        if not is_ac_pos:
            continue
        sf = str(tv.get("sourceFile") or "")
        if s1_src and sf and (sf.split("/")[-1] != s1_src.split("/")[-1]):
            continue
        at = tv.get("at") or []
        if len(at) < 2:
            continue
        px, py = float(at[0]) + float(s1_off[0]), float(at[1]) + float(s1_off[1])
        # Allow exterior leader-line notes up to 3.2m outside the 1F envelope (clamp onto nearest 1F edge!)
        if not (f1_bb[0] - 3200.0 <= px <= f1_bb[2] + 3200.0 and f1_bb[1] - 3200.0 <= py <= f1_bb[3] + 3200.0):
            continue
        pri = 0 if ("床下エアコン位置" in txt or "床下暖房用AC" in up) else (1 if ("床下エアコン" in txt or "床下AC" in up) else 2)
        # Project exterior callout point onto the nearest interior wall edge of 1F
        clamped_x = max(f1_bb[0] + 455.0, min(f1_bb[2] - 455.0, px))
        clamped_y = max(f1_bb[1] + 455.0, min(f1_bb[3] - 455.0, py))
        if pri < best_ac_pri:
            best_ac_pri = pri
            ac_anchor = (clamped_x, clamped_y)

    if ac_anchor is None:
        ac_cands = [it for it in (cad_hints.get("underfloorAcPts") or []) if it.get("story") == "1F"]
        if ac_cands:
            def _ac_hint_pri(it: dict[str, Any]) -> int:
                t = str(it.get("text") or "")
                u = t.upper()
                if "床下エアコン位置" in t or "床下暖房用AC" in u:
                    return 0
                if "床下エアコン" in t or "床下AC" in u:
                    return 1
                return 2
            ac_cands.sort(key=_ac_hint_pri)
            ax0, ay0 = float(ac_cands[0]["xy"][0]), float(ac_cands[0]["xy"][1])
            ac_anchor = (
                max(f1_bb[0] + 455.0, min(f1_bb[2] - 455.0, ax0)),
                max(f1_bb[1] + 455.0, min(f1_bb[3] - 455.0, ay0)),
            )
    if ac_anchor is None:
        ac_anchor = _cells_centroid(f1_cells_by_ref.get(ldk_room.ref, crawl_pool), xs, ys)

    # Anchor ① 給気室 at stair return / UP / リタン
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
            sup_anchor = ((sbb[0] + sbb[2]) * 0.5, (sbb[1] + sbb[3]) * 0.5)
        else:
            st_r = next((r for r in r1_rooms if r.zone_kind == "stair" or "階段" in r.name), stair_or_hall_1f)
            sup_anchor = st_r.centroid_mm
    else:
        if ret_1f:
            sup_anchor = (float(ret_1f[0]["xy"][0]), float(ret_1f[0]["xy"][1]))
        else:
            # 平屋: pick interior crawlspace cell near house center, >= 1.4m from AC
            hcx, hcy = _cells_centroid(crawl_pool, xs, ys)
            sup_anchor = (hcx, hcy)

    def _cell_cen(c: tuple[int, int]) -> tuple[float, float]:
        return ((xs[c[0]] + xs[c[0] + 1]) * 0.5, (ys[c[1]] + ys[c[1] + 1]) * 0.5)

    def _cell_a(c: tuple[int, int]) -> float:
        return (xs[c[0] + 1] - xs[c[0]]) * (ys[c[1] + 1] - ys[c[1]]) / 1.0e6

    def _rect_cells(a0: int, a1: int, b0: int, b1: int) -> set[tuple[int, int]]:
        return {(x, y) for x in range(a0, a1 + 1) for y in range(b0, b1 + 1)}

    # 3b. Extract & register REAL `布基礎` (`07.基礎伏図`) compartments onto `crawl_pool`!
    asm_fnd = (building_ir.get("assembly") or {}).get("foundation") or {}
    fnd_method = str(asm_fnd.get("method") or "beta").lower()
    fnd_st = next((s for s in ((building_ir.get("assembly") or {}).get("stories") or []) if s.get("kind") == "foundation"), None)
    fnd_compartments: list[set[tuple[int, int]]] = []
    cell_fnd_zid: dict[tuple[int, int], int] = {}

    if fnd_st and story_1f and (asm_fnd.get("zones") or []):
        raw_fzones = []
        for zf in asm_fnd.get("zones") or []:
            zbb = zf.get("bbox")
            zar = float(zf.get("areaM2") or 0.0)
            if not zbb or len(zbb) != 4 or zar < 0.6:
                continue
            zbba = (float(zbb[2]) - float(zbb[0])) * (float(zbb[3]) - float(zbb[1])) / 1.0e6
            # Drop thin outer perimeter frame rings (bb area >> actual area)
            if zbba > max(zar * 3.2, zar + 15.0):
                continue
            raw_fzones.append(zf)
        # Cluster valid zones by bbox proximity (<= 900mm) and keep dominant building cluster (drops title-block tables)
        f_clusters: list[list[dict[str, Any]]] = []
        rem_fz = list(raw_fzones)
        while rem_fz:
            cl = [rem_fz.pop(0)]
            changed = True
            while changed:
                changed = False
                for zf in list(rem_fz):
                    zb = zf["bbox"]
                    if any(
                        not (
                            float(zb[2]) + 900.0 < float(c["bbox"][0])
                            or float(zb[0]) - 900.0 > float(c["bbox"][2])
                            or float(zb[3]) + 900.0 < float(c["bbox"][1])
                            or float(zb[1]) - 900.0 > float(c["bbox"][3])
                        )
                        for c in cl
                    ):
                        cl.append(zf)
                        rem_fz.remove(zf)
                        changed = True
            f_clusters.append(cl)
        main_fz = max(f_clusters, key=lambda cl: sum(float(z.get("areaM2") or 0.0) for z in cl)) if f_clusters else []
        if len(main_fz) >= 3:
            f_reg = fnd_st.get("registration") or {}
            f_off = f_reg.get("offset") or [0.0, 0.0]
            s1_o = (story_1f.get("registration") or {}).get("offset") or [0.0, 0.0]
            dx_f = float(s1_o[0]) - float(f_off[0])
            dy_f = float(s1_o[1]) - float(f_off[1])
            # Refine residual Y/X offset if FND used inferred axes rather than exact same-file-origin
            if str(f_reg.get("method") or "") != "same-file-origin":
                fe = [
                    min(float(z["bbox"][0]) for z in main_fz) - 75.0,
                    min(float(z["bbox"][1]) for z in main_fz) - 75.0,
                    max(float(z["bbox"][2]) for z in main_fz) + 75.0,
                    max(float(z["bbox"][3]) for z in main_fz) + 75.0,
                ]
                f1_h = f1_bb[3] - f1_bb[1]
                fe_h = fe[3] - fe[1]
                if abs(fe_h - f1_h) <= 380.0 and abs(f1_bb[3] - (fe[3] + dy_f)) <= 420.0:
                    dy_f = 0.5 * ((f1_bb[3] - fe[3]) + (f1_bb[1] - fe[1]))
                f1_w = f1_bb[2] - f1_bb[0]
                fe_w = fe[2] - fe[0]
                if abs(fe_w - f1_w) <= 450.0 and abs(f1_bb[2] - (fe[2] + dx_f)) <= 420.0:
                    dx_f = f1_bb[2] - fe[2]

            # Snap each valid 布基礎 zone bbox (±75mm half stem-wall) to 柱芯 xs/ys and map crawl_pool cells
            snapped_fzs: list[tuple[int, float, tuple[int, int, int, int]]] = []
            for zidx, zf in enumerate(main_fz):
                zb = [float(v) for v in zf["bbox"]]
                rx0_m = zb[0] + dx_f - 75.0
                ry0_m = zb[1] + dy_f - 75.0
                rx1_m = zb[2] + dx_f + 75.0
                ry1_m = zb[3] + dy_f + 75.0
                ix0 = min(range(len(xs)), key=lambda k: abs(xs[k] - rx0_m))
                ix1 = min(range(len(xs)), key=lambda k: abs(xs[k] - rx1_m))
                iy0 = min(range(len(ys)), key=lambda k: abs(ys[k] - ry0_m))
                iy1 = min(range(len(ys)), key=lambda k: abs(ys[k] - ry1_m))
                if ix1 > ix0 and iy1 > iy0:
                    za = (xs[ix1] - xs[ix0]) * (ys[iy1] - ys[iy0]) / 1.0e6
                    snapped_fzs.append((zidx, za, (ix0, iy0, ix1, iy1)))
            # Assign each cell to smallest containing 布基礎 zone (so small boxes like エコキュート / パントリー stay distinct!)
            snapped_fzs.sort(key=lambda item: item[1])
            for c in crawl_pool:
                for zidx, _za, (ix0, iy0, ix1, iy1) in snapped_fzs:
                    if ix0 <= c[0] < ix1 and iy0 <= c[1] < iy1:
                        cell_fnd_zid[c] = zidx
                        break
            # Fill any unassigned wall-thickness boundary cell from longest shared neighbor
            for _ in range(6):
                unassigned_c = [c for c in crawl_pool if c not in cell_fnd_zid]
                if not unassigned_c:
                    break
                added_fz: dict[tuple[int, int], int] = {}
                for ix, iy in unassigned_c:
                    votes: dict[int, float] = defaultdict(float)
                    for nb, el in (
                        ((ix - 1, iy), ys[iy + 1] - ys[iy]),
                        ((ix + 1, iy), ys[iy + 1] - ys[iy]),
                        ((ix, iy - 1), xs[ix + 1] - xs[ix]),
                        ((ix, iy + 1), xs[ix + 1] - xs[ix]),
                    ):
                        if nb in cell_fnd_zid:
                            votes[cell_fnd_zid[nb]] += el
                    if votes:
                        added_fz[(ix, iy)] = max(votes.items(), key=lambda kv: kv[1])[0]
                if not added_fz:
                    break
                cell_fnd_zid.update(added_fz)

            # Group into connected 布基礎 compartments; also split 浴室 vs 脱衣室 if a stem-wall opening merged them
            by_fz: dict[int, set[tuple[int, int]]] = defaultdict(set)
            for c, zid in cell_fnd_zid.items():
                by_fz[zid].add(c)
            # Detect raw 浴室 CAD bbox on 1F (before 浴室・脱衣室 merge) so 浴室 foundation box stays faithful
            raw_bath_bbs = [
                [float(v) for v in rm["bbox"]]
                for rm in ((story_1f or {}).get("rooms") or [])
                if rm.get("bbox") and (
                    str(rm.get("zoneKind") or "") == "bath"
                    or any("浴室" in str(n) or "UB" in str(n).upper() for n in (rm.get("names") or []))
                )
            ]
            bath_cells_raw: set[tuple[int, int]] = set()
            for ix, iy in crawl_pool:
                cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
                if any(_bbox_ov_m2(cbb, bbb) / ca >= 0.45 for bbb in raw_bath_bbs):
                    bath_cells_raw.add((ix, iy))
            for _zid, zcs in by_fz.items():
                for comp in _connected_components(zcs):
                    b_in = comp & bath_cells_raw
                    b_out = comp - bath_cells_raw
                    if b_in and b_out and _cells_area_m2(b_in, xs, ys) >= 2.0 and _cells_area_m2(b_out, xs, ys) >= 1.5:
                        fnd_compartments.extend(_connected_components(b_in))
                        fnd_compartments.extend(_connected_components(b_out))
                    else:
                        fnd_compartments.append(comp)
            # Re-index cell_fnd_zid to match final fnd_compartments
            cell_fnd_zid = {}
            for ci, comp in enumerate(fnd_compartments):
                for c in comp:
                    cell_fnd_zid[c] = ci

    has_real_fnd_comps = len(fnd_compartments) >= 3
    if not has_real_fnd_comps:
        fnd_compartments = _connected_components(crawl_pool)
        cell_fnd_zid = {}
        for ci, comp in enumerate(fnd_compartments):
            for c in comp:
                cell_fnd_zid[c] = ci

    # 4. Identify target compartment `comp_hs` around `ac_anchor` FIRST so `① 給気室` can align cleanly with it!
    def _comp_dist_to_pt(comp: set[tuple[int, int]], pt: tuple[float, float]) -> float:
        return min(math.hypot(_cell_cen(c)[0] - pt[0], _cell_cen(c)[1] - pt[1]) for c in comp)

    ldk_cells = f1_cells_by_ref.get(ldk_room.ref, set())
    hs_comp_cands = [i for i, comp in enumerate(fnd_compartments) if _cells_area_m2(comp, xs, ys) >= 5.0]
    if not hs_comp_cands:
        hs_comp_cands = list(range(len(fnd_compartments)))
    comp_hs_idx = min(
        hs_comp_cands,
        key=lambda i: (
            _comp_dist_to_pt(fnd_compartments[i], ac_anchor)
            - (1200.0 if (fnd_compartments[i] & ldk_cells) else 0.0)
        ),
    )
    comp_hs_orig = set(fnd_compartments[comp_hs_idx])

    # 5. Place `① 給気室` as a 100% INDEPENDENT COMPARTMENT (`독립된 개체`, NEVER floating inside another room!)
    def _is_crawl_connected_without(cells_out: set[tuple[int, int]]) -> bool:
        rem_t = crawl_pool - cells_out
        return bool(rem_t) and len(_connected_components(rem_t)) == 1

    # Prefer a narrow 布基礎 corridor/bay near `sup_anchor` (like 階段下 corridor!) or edge/corner flush against a wall
    comp_sup_idx = min(
        range(len(fnd_compartments)),
        key=lambda i: (
            _comp_dist_to_pt(fnd_compartments[i], sup_anchor)
            - (600.0 if min(
                (_cells_bbox(fnd_compartments[i], xs, ys)[2] - _cells_bbox(fnd_compartments[i], xs, ys)[0]) / 1000.0,
                (_cells_bbox(fnd_compartments[i], xs, ys)[3] - _cells_bbox(fnd_compartments[i], xs, ys)[1]) / 1000.0,
            ) <= 1.95 else 0.0)
        ),
    )
    comp_sup = set(fnd_compartments[comp_sup_idx])
    cs_ix0 = min(c[0] for c in comp_sup)
    cs_ix1 = max(c[0] for c in comp_sup)
    cs_iy0 = min(c[1] for c in comp_sup)
    cs_iy1 = max(c[1] for c in comp_sup)
    cs_w_m = (xs[cs_ix1 + 1] - xs[cs_ix0]) / 1000.0
    cs_d_m = (ys[cs_iy1 + 1] - ys[cs_iy0]) / 1000.0

    sup_cells: set[tuple[int, int]] = set()
    # Generate clean wall-to-wall / edge-flush rectangular candidates for ① 給気室 inside comp_sup
    sup_rect_cands: list[tuple[float, set[tuple[int, int]]]] = []
    # Case A: Narrow corridor (depth <= 1.95m -> span full Y depth!)
    if cs_d_m <= 1.95:
        for ax0 in range(cs_ix0, cs_ix1 + 1):
            for ax1 in range(ax0, cs_ix1 + 1):
                rc = {(x, y) for x in range(ax0, ax1 + 1) for y in range(cs_iy0, cs_iy1 + 1)} & comp_sup
                if not rc:
                    continue
                ra = _cells_area_m2(rc, xs, ys)
                if not (0.72 <= ra <= 2.35):
                    continue
                if not _is_crawl_connected_without(rc):
                    continue
                rcen = _cells_centroid(rc, xs, ys)
                touches_hs = _shared_boundary_m(rc, comp_hs_orig - rc, xs, ys) > 0.30
                on_end = (ax0 == cs_ix0 or ax1 == cs_ix1)
                sc = (
                    math.hypot(rcen[0] - sup_anchor[0], rcen[1] - sup_anchor[1])
                    + abs(ra - 1.35) * 650.0
                    - (2200.0 if touches_hs else 0.0)
                    - (800.0 if on_end else 0.0)
                )
                sup_rect_cands.append((sc, rc))
    # Case B: Narrow vertical corridor (width <= 1.95m -> span full X width!)
    if cs_w_m <= 1.95:
        for ay0 in range(cs_iy0, cs_iy1 + 1):
            for ay1 in range(ay0, cs_iy1 + 1):
                rc = {(x, y) for x in range(cs_ix0, cs_ix1 + 1) for y in range(ay0, ay1 + 1)} & comp_sup
                if not rc:
                    continue
                ra = _cells_area_m2(rc, xs, ys)
                if not (0.72 <= ra <= 2.35):
                    continue
                if not _is_crawl_connected_without(rc):
                    continue
                rcen = _cells_centroid(rc, xs, ys)
                touches_hs = _shared_boundary_m(rc, comp_hs_orig - rc, xs, ys) > 0.30
                on_end = (ay0 == cs_iy0 or ay1 == cs_iy1)
                sc = (
                    math.hypot(rcen[0] - sup_anchor[0], rcen[1] - sup_anchor[1])
                    + abs(ra - 1.35) * 650.0
                    - (2200.0 if touches_hs else 0.0)
                    - (800.0 if on_end else 0.0)
                )
                sup_rect_cands.append((sc, rc))
    # Case C: Wide bay -> flush against at least 2 boundary walls of comp_sup (corner or edge, NEVER interior island!)
    if not sup_rect_cands:
        for ax0 in range(cs_ix0, cs_ix1 + 1):
            for ax1 in range(ax0, min(cs_ix1 + 1, ax0 + 4)):
                if (xs[ax1 + 1] - xs[ax0]) > 1950.0:
                    continue
                for ay0 in range(cs_iy0, cs_iy1 + 1):
                    for ay1 in range(ay0, min(cs_iy1 + 1, ay0 + 4)):
                        if (ys[ay1 + 1] - ys[ay0]) > 1950.0:
                            continue
                        # Must touch at least one outer edge of comp_sup (prefer corner = 2 edges)
                        edges_touched = int(ax0 == cs_ix0) + int(ax1 == cs_ix1) + int(ay0 == cs_iy0) + int(ay1 == cs_iy1)
                        if edges_touched < 1:
                            continue
                        rc = _rect_cells(ax0, ax1, ay0, ay1)
                        if not rc.issubset(comp_sup):
                            continue
                        ra = _cells_area_m2(rc, xs, ys)
                        if not (0.72 <= ra <= 2.10):
                            continue
                        if not _is_crawl_connected_without(rc):
                            continue
                        rcen = _cells_centroid(rc, xs, ys)
                        touches_hs = _shared_boundary_m(rc, comp_hs_orig - rc, xs, ys) > 0.30
                        sc = (
                            math.hypot(rcen[0] - sup_anchor[0], rcen[1] - sup_anchor[1])
                            + abs(ra - 1.15) * 650.0
                            - edges_touched * 1100.0
                            - (1800.0 if touches_hs else 0.0)
                        )
                        sup_rect_cands.append((sc, rc))

    if sup_rect_cands:
        sup_rect_cands.sort(key=lambda item: item[0])
        sup_cells = sup_rect_cands[0][1]
    else:
        # Fallback: single cell on boundary closest to sup_anchor
        sup_cands = sorted(
            crawl_pool,
            key=lambda c: (
                (100000.0 if not _is_crawl_connected_without({c}) else 0.0)
                + math.hypot(_cell_cen(c)[0] - sup_anchor[0], _cell_cen(c)[1] - sup_anchor[1])
                + abs(_cell_a(c) - 1.0) * 400.0
            ),
        )
        sup_cells = {sup_cands[0]}
        if _cells_area_m2(sup_cells, xs, ys) < 0.70:
            sc0 = sup_cands[0]
            adj_sup = [
                nb for nb in ((sc0[0] + 1, sc0[1]), (sc0[0] - 1, sc0[1]), (sc0[0], sc0[1] + 1), (sc0[0], sc0[1] - 1))
                if nb in crawl_pool and _is_crawl_connected_without(sup_cells | {nb})
            ]
            if adj_sup:
                pair_c = min(adj_sup, key=lambda nb: abs(_cells_area_m2(sup_cells | {nb}, xs, ys) - 0.90))
                if _cells_area_m2(sup_cells | {pair_c}, xs, ys) <= 1.9:
                    sup_cells.add(pair_c)

    rem_crawl = crawl_pool - sup_cells
    tot_crawl_a = _cells_area_m2(rem_crawl, xs, ys)

    # Helper to cleanly slice any compartment along ① 給気室's extended wall line so NO block ever L/C-wraps ①!
    s_ix0 = min(c[0] for c in sup_cells)
    s_ix1 = max(c[0] for c in sup_cells)
    s_iy0 = min(c[1] for c in sup_cells)
    s_iy1 = max(c[1] for c in sup_cells)

    def _split_l_wrap_around_sup(bay: set[tuple[int, int]]) -> list[set[tuple[int, int]]]:
        """If `bay` touches `sup_cells` on >=2 orthogonal sides (L/C-wrapping ①), slice cleanly along ①'s straight edge."""
        t_left = any((s_ix0 - 1, y) in bay for y in range(s_iy0, s_iy1 + 1))
        t_right = any((s_ix1 + 1, y) in bay for y in range(s_iy0, s_iy1 + 1))
        t_bot = any((x, s_iy0 - 1) in bay for x in range(s_ix0, s_ix1 + 1))
        t_top = any((x, s_iy1 + 1) in bay for x in range(s_ix0, s_ix1 + 1))
        if not ((t_left or t_right) and (t_bot or t_top)):
            return [bay]
        # Try clean straight cuts along ①'s 4 grid lines; pick the cut that yields the most rectangular pieces
        cuts = []
        for cx_k in (s_ix0, s_ix1 + 1):
            p1 = {c for c in bay if c[0] < cx_k}
            p2 = bay - p1
            if p1 and p2:
                cuts.append((p1, p2))
        for cy_k in (s_iy0, s_iy1 + 1):
            p1 = {c for c in bay if c[1] < cy_k}
            p2 = bay - p1
            if p1 and p2:
                cuts.append((p1, p2))
        if not cuts:
            return [bay]
        def _rect_fill(cs: set[tuple[int, int]]) -> float:
            bb = _cells_bbox(cs, xs, ys)
            bba = max(0.05, (bb[2] - bb[0]) * (bb[3] - bb[1]) / 1.0e6)
            return _cells_area_m2(cs, xs, ys) / bba
        best_p1, best_p2 = max(
            cuts,
            key=lambda pr: (
                min(_rect_fill(pr[0]), _rect_fill(pr[1]))
                + 0.25 * (min(_cells_area_m2(pr[0], xs, ys), _cells_area_m2(pr[1], xs, ys)) >= 1.2)
            ),
        )
        out: list[set[tuple[int, int]]] = []
        for pt in (best_p1, best_p2):
            for cc in _connected_components(pt):
                out.append(cc)
        return out

    # Remove `sup_cells` from `fnd_compartments` and immediately eliminate any L-wrap around ①!
    clean_comps: list[set[tuple[int, int]]] = []
    for comp in fnd_compartments:
        rem_c = comp - sup_cells
        if not rem_c:
            continue
        for cc in _connected_components(rem_c):
            clean_comps.extend(_split_l_wrap_around_sup(cc))

    # 6. Grow COMPACT `② 熱源室` (`7.0 ~ 13.5 m²`, ~15~22% of crawlspace) STRICTLY INSIDE its `布基礎` compartment!
    #    NEVER smash across a concrete `布基礎` wall!
    target_hs_a = max(7.0, min(13.5, tot_crawl_a * 0.20))
    hs_cands_clean = [i for i, comp in enumerate(clean_comps) if _cells_area_m2(comp, xs, ys) >= 4.5]
    if not hs_cands_clean:
        hs_cands_clean = list(range(len(clean_comps)))
    hs_ci = min(
        hs_cands_clean,
        key=lambda i: (
            _comp_dist_to_pt(clean_comps[i], ac_anchor)
            - (1200.0 if (clean_comps[i] & ldk_cells) else 0.0)
            - (900.0 if _shared_boundary_m(clean_comps[i], sup_cells, xs, ys) > 0.30 else 0.0)
        ),
    )
    comp_hs = clean_comps.pop(hs_ci)
    comp_hs_a = _cells_area_m2(comp_hs, xs, ys)

    hs_cells: set[tuple[int, int]] = set()
    hs_leftover: list[set[tuple[int, int]]] = []
    # When real `07.基礎伏図` compartments exist, obey the exact `布基礎` compartment 1-to-1 (NEVER invent fake cuts inside it!).
    if (has_real_fnd_comps and comp_hs_a <= 24.5) or comp_hs_a <= 14.5:
        hs_cells = set(comp_hs)
    else:
        # Large open bay (> 14.5 m²): carve a crisp FULL-WIDTH rectangle (7.0 ~ 13.5 m²) strictly inside `comp_hs`
        # so BOTH ② 熱源室 and the leftover of `comp_hs` are 100% straight rectangles!
        ch_ix0 = min(c[0] for c in comp_hs)
        ch_ix1 = max(c[0] for c in comp_hs)
        ch_iy0 = min(c[1] for c in comp_hs)
        ch_iy1 = max(c[1] for c in comp_hs)
        hs_slice_cands: list[tuple[float, set[tuple[int, int]]]] = []
        # Try full-width Y-slices (horizontal cuts) and full-height X-slices (vertical cuts)
        for ay0 in range(ch_iy0, ch_iy1 + 1):
            for ay1 in range(ay0, ch_iy1 + 1):
                rc = {c for c in comp_hs if ay0 <= c[1] <= ay1}
                ra = _cells_area_m2(rc, xs, ys)
                if not (6.5 <= ra <= 14.2):
                    continue
                rem_h = comp_hs - rc
                if rem_h and _cells_area_m2(rem_h, xs, ys) < 2.5:
                    continue
                if rem_h and len(_connected_components(rem_h)) > 1:
                    continue
                w_m = (xs[ch_ix1 + 1] - xs[ch_ix0]) / 1000.0
                d_m = (ys[ay1 + 1] - ys[ay0]) / 1000.0
                asp = max(w_m, d_m) / max(min(w_m, d_m), 0.3)
                d_ac = _comp_dist_to_pt(rc, ac_anchor)
                t_sup = 1.0 if _shared_boundary_m(rc, sup_cells, xs, ys) > 0.30 else 0.0
                sc = -abs(ra - target_hs_a) * 0.45 - d_ac / 1000.0 * 1.4 - asp * 0.6 + t_sup * 3.5
                hs_slice_cands.append((sc, rc))
        for ax0 in range(ch_ix0, ch_ix1 + 1):
            for ax1 in range(ax0, ch_ix1 + 1):
                rc = {c for c in comp_hs if ax0 <= c[0] <= ax1}
                ra = _cells_area_m2(rc, xs, ys)
                if not (6.5 <= ra <= 14.2):
                    continue
                rem_h = comp_hs - rc
                if rem_h and _cells_area_m2(rem_h, xs, ys) < 2.5:
                    continue
                if rem_h and len(_connected_components(rem_h)) > 1:
                    continue
                w_m = (xs[ax1 + 1] - xs[ax0]) / 1000.0
                d_m = (ys[ch_iy1 + 1] - ys[ch_iy0]) / 1000.0
                asp = max(w_m, d_m) / max(min(w_m, d_m), 0.3)
                d_ac = _comp_dist_to_pt(rc, ac_anchor)
                t_sup = 1.0 if _shared_boundary_m(rc, sup_cells, xs, ys) > 0.30 else 0.0
                sc = -abs(ra - target_hs_a) * 0.45 - d_ac / 1000.0 * 1.4 - asp * 0.6 + t_sup * 3.5
                hs_slice_cands.append((sc, rc))
        if hs_slice_cands:
            hs_slice_cands.sort(key=lambda item: -item[0])
            hs_cells = hs_slice_cands[0][1]
            rem_h = comp_hs - hs_cells
            if rem_h:
                hs_leftover.extend(_connected_components(rem_h))
        else:
            # Fallback: grow compact rectangle strictly inside comp_hs
            seed_hs = min(comp_hs, key=lambda c: math.hypot(_cell_cen(c)[0] - ac_anchor[0], _cell_cen(c)[1] - ac_anchor[1]))
            rx0, rx1, ry0, ry1 = seed_hs[0], seed_hs[0], seed_hs[1], seed_hs[1]
            for _ in range(25):
                cur_c = _rect_cells(rx0, rx1, ry0, ry1)
                if _cells_area_m2(cur_c, xs, ys) >= target_hs_a:
                    break
                exps = []
                for cand in ((rx0 - 1, rx1, ry0, ry1), (rx0, rx1 + 1, ry0, ry1), (rx0, rx1, ry0 - 1, ry1), (rx0, rx1, ry0, ry1 + 1)):
                    a0, a1, b0, b1 = cand
                    if a0 < 0 or a1 >= nx or b0 < 0 or b1 >= ny:
                        continue
                    rc = _rect_cells(a0, a1, b0, b1)
                    if not rc.issubset(comp_hs) or _cells_area_m2(rc, xs, ys) > 14.2:
                        continue
                    t_s = 1.0 if _shared_boundary_m(rc, sup_cells, xs, ys) > 0.3 else 0.0
                    exps.append((t_s * 2.0 - abs(_cells_area_m2(rc, xs, ys) - target_hs_a) * 0.1, cand))
                if not exps:
                    break
                exps.sort(key=lambda x: -x[0])
                rx0, rx1, ry0, ry1 = exps[0][1]
            hs_cells = _rect_cells(rx0, rx1, ry0, ry1)
            rem_h = comp_hs - hs_cells
            if rem_h:
                hs_leftover.extend(_connected_components(rem_h))

    # 7. Assemble remaining `布基礎` bays (`③..k`): keep real small compartments faithful, split oversized bays (>10.5 m²)!
    fnd_x_scores: dict[int, float] = defaultdict(float)
    fnd_y_scores: dict[int, float] = defaultdict(float)
    for rz in r1_rooms:
        cs_r = f1_cells_by_ref.get(rz.ref) or set()
        for ix, iy in cs_r:
            if (ix + 1, iy) not in cs_r and (ix + 1, iy) in all_1f_cells:
                fnd_x_scores[ix + 1] += (ys[iy + 1] - ys[iy]) / 1000.0
            if (ix, iy + 1) not in cs_r and (ix, iy + 1) in all_1f_cells:
                fnd_y_scores[iy + 1] += (xs[ix + 1] - xs[ix]) / 1000.0

    bays: list[set[tuple[int, int]]] = list(clean_comps) + hs_leftover
    # First merge thin wall-alignment slivers (< 1.0 m² OR width/depth < 0.70m and area < 2.2 m²) before splitting large bays
    def _is_thin_sliver(b: set[tuple[int, int]]) -> bool:
        a_b = _cells_area_m2(b, xs, ys)
        if a_b < 1.0:
            return True
        if a_b < 2.2:
            bb_t = _cells_bbox(b, xs, ys)
            if min(bb_t[2] - bb_t[0], bb_t[3] - bb_t[1]) < 700.0:
                return True
        return False

    while len(bays) > 1:
        tiny_i = next((i for i, b in enumerate(bays) if _is_thin_sliver(b)), None)
        if tiny_i is None:
            break
        tiny = bays[tiny_i]
        best_j = max(
            (j for j in range(len(bays)) if j != tiny_i),
            key=lambda j: (_shared_boundary_m(tiny, bays[j], xs, ys), -_cells_area_m2(bays[j], xs, ys)),
        )
        if _shared_boundary_m(tiny, bays[best_j], xs, ys) > 0.0:
            bays[best_j] |= tiny
            bays.pop(tiny_i)
        else:
            break

    # When real `07.基礎伏図` compartments exist, preserve EVERY `布基礎` compartment 1-to-1 (never invent fake walls!).
    # Only subdivide an undivided mega-slab (> 24.5 m²), or subdivide to ~10.5 m² when NO foundation drawing was provided.
    bay_split_thresh = 24.5 if has_real_fnd_comps else 10.5
    min_periph = 0 if has_real_fnd_comps else (5 if tot_crawl_a <= 52.0 else (6 if tot_crawl_a <= 75.0 else 7))
    max_bays = 11  # Total crawlspace blocks <= 13 (① + ② + up to 11 peripheral = fits standard 25-room BAQOOL sheet!)
    while len(bays) < max_bays:
        oversized = [(i, b) for i, b in enumerate(bays) if _cells_area_m2(b, xs, ys) > bay_split_thresh and len(b) >= 2]
        if oversized:
            idx_big, big = max(oversized, key=lambda ib: _cells_area_m2(ib[1], xs, ys))
        elif len(bays) < min_periph:
            splittable = [(i, b) for i, b in enumerate(bays) if _cells_area_m2(b, xs, ys) >= 6.8 and len(b) >= 2]
            if not splittable:
                break
            idx_big, big = max(splittable, key=lambda ib: _cells_area_m2(ib[1], xs, ys))
        else:
            break
        bb_b = _cells_bbox(big, xs, ys)
        dx_b, dy_b = bb_b[2] - bb_b[0], bb_b[3] - bb_b[1]
        split_x = dx_b >= dy_b
        uniq_coords = sorted({c[0] if split_x else c[1] for c in big})
        if len(uniq_coords) < 2:
            split_x = not split_x
            uniq_coords = sorted({c[0] if split_x else c[1] for c in big})
        if len(uniq_coords) < 2:
            break
        tot_b_a = _cells_area_m2(big, xs, ys)
        best_split = None
        best_cost = 1e9
        line_scores = fnd_x_scores if split_x else fnd_y_scores
        for cut_k in uniq_coords[1:]:
            part1 = {c for c in big if (c[0] if split_x else c[1]) < cut_k}
            part2 = big - part1
            if not part1 or not part2:
                continue
            a1 = _cells_area_m2(part1, xs, ys)
            a2 = _cells_area_m2(part2, xs, ys)
            if min(a1, a2) < 2.6:
                continue
            girder_bonus = min(4.5, line_scores.get(cut_k, 0.0) * 0.55)
            cost = abs(a1 - tot_b_a * 0.5) - girder_bonus
            if cost < best_cost:
                best_cost = cost
                best_split = (part1, part2)
        if best_split is None:
            break
        bays.pop(idx_big)
        for pt in best_split:
            bays.extend(_connected_components(pt))

    # Merge ONLY tiny sub-1.0 m² or thin (<0.70m) wall-thickness slivers (NEVER destroy real 1.2~3.5 m² 布基礎 boxes!)
    while len(bays) > 1:
        tiny_i = next((i for i, b in enumerate(bays) if _is_thin_sliver(b)), None)
        if tiny_i is None:
            break
        tiny = bays[tiny_i]
        best_j = max(
            (j for j in range(len(bays)) if j != tiny_i),
            key=lambda j: (_shared_boundary_m(tiny, bays[j], xs, ys), -_cells_area_m2(bays[j], xs, ys)),
        )
        if _shared_boundary_m(tiny, bays[best_j], xs, ys) > 0.0:
            bays[best_j] |= tiny
            bays.pop(tiny_i)
        else:
            break

    # Cap total peripheral bays at max_bays (<= 11 -> total crawlspace <= 13) by merging only the smallest adjacent pair
    while len(bays) > max_bays:
        best_pair = None
        best_pair_a = 1e9
        for i in range(len(bays)):
            for j in range(i + 1, len(bays)):
                if _shared_boundary_m(bays[i], bays[j], xs, ys) >= 0.35:
                    comb_a = _cells_area_m2(bays[i], xs, ys) + _cells_area_m2(bays[j], xs, ys)
                    if comb_a < best_pair_a:
                        best_pair_a = comb_a
                        best_pair = (i, j)
        if best_pair is None:
            break
        i, j = best_pair
        bays[i] |= bays[j]
        bays.pop(j)

    # Order peripheral bays clockwise around house center for clean human-readable ③..k numbering
    h_cx, h_cy = _cells_centroid(crawl_pool, xs, ys)
    bays.sort(key=lambda b: math.atan2(_cells_centroid(b, xs, ys)[1] - h_cy, _cells_centroid(b, xs, ys)[0] - h_cx))

    # 8. Assemble exact 柱芯 crawlspace blocks (`1..k`)
    crawl_cells_by_no: dict[int, set[tuple[int, int]]] = {1: sup_cells, 2: hs_cells}
    for b_idx, b_cells in enumerate(bays, start=3):
        crawl_cells_by_no[b_idx] = b_cells

    # Compute exact exterior foundation perimeters from 柱芯 outer exposed edges
    raw_perims = {
        bno: (0.0 if bno == 1 else _outer_exposed_perim_m(cs, crawl_pool, xs, ys))
        for bno, cs in crawl_cells_by_no.items()
    }
    raw_p_sum = sum(raw_perims.values())
    target_perim = total_fnd_perim if (raw_p_sum > 0.5 and 0.85 * raw_p_sum <= total_fnd_perim <= 1.25 * raw_p_sum) else raw_p_sum
    p_scale = (target_perim / raw_p_sum) if raw_p_sum > 0.5 else 1.0

    crawl_blocks: list[dict[str, Any]] = []
    for bno in sorted(crawl_cells_by_no.keys()):
        cs = crawl_cells_by_no[bno]
        polys = _cells_to_outer_polygons(cs, xs, ys)
        bb = _cells_bbox(cs, xs, ys)
        cen = _cells_centroid(cs, xs, ys)
        ov_1f = [
            rz.ref for rz in r1_rooms
            if (cs & f1_cells_by_ref.get(rz.ref, set()))
        ]
        crawl_blocks.append({
            "no": bno,
            "name": "給気室" if bno == 1 else ("熱源室" if bno == 2 else f"床下{bno}"),
            "floor": "B",
            "zone_kind": "supply" if bno == 1 else ("heat_source" if bno == 2 else "crawlspace"),
            "bbox": bb,
            "polygon": polys[0],
            "sub_polygons": polys,
            "centroid": list(cen),
            "area_m2": round(_cells_area_m2(cs, xs, ys), 2),
            "perim_m": 0.0 if bno == 1 else round(raw_perims[bno] * p_scale, 3),
            "overlap_1f": ov_1f,
        })

    # 9. Build PHYSICALLY HONEST `B ↔ B` crawlspace foundation openings (real adjacent walls ONLY; no fake teleport edges!)
    # ① 給気室 ALWAYS discharges directly into ② 熱源室 (never dumping sub-zero outdoor air into an unheated peripheral bay!)
    sup_room_op = {"from": 1, "to": 2, "width": 0.65, "height": 0.2, "ratio": 0.7}

    def _dom_fnd_zid(cs: set[tuple[int, int]]) -> int:
        cnt: dict[int, int] = defaultdict(int)
        for c in cs:
            cnt[cell_fnd_zid.get(c, -1)] += 1
        return max(cnt.items(), key=lambda kv: kv[1])[0] if cnt else -1

    dom_zid_by_no = {bno: _dom_fnd_zid(cs) for bno, cs in crawl_cells_by_no.items()}
    fnd_openings_spec: list[dict[str, Any]] = []
    b_nos_warm = [bno for bno in sorted(crawl_cells_by_no.keys()) if bno >= 2]
    adj_b: dict[int, set[int]] = {bno: set() for bno in b_nos_warm}
    b_shared_edges: dict[tuple[int, int], float] = {}
    for i in range(len(b_nos_warm)):
        for j in range(i + 1, len(b_nos_warm)):
            u, v = b_nos_warm[i], b_nos_warm[j]
            slen = _shared_boundary_m(crawl_cells_by_no[u], crawl_cells_by_no[v], xs, ys)
            if slen >= 0.35:
                b_shared_edges[(u, v)] = slen
                # Distinguish solid 布基礎 stem wall (between different fnd zones) vs open span inside same bay
                crosses_nuno_wall = (
                    has_real_fnd_comps
                    and fnd_method in ("nuno", "mixed")
                    and dom_zid_by_no.get(u, -1) != dom_zid_by_no.get(v, -2)
                )
                if crosses_nuno_wall:
                    # Realistic 布基礎 基礎開口希望部 / 人通口 (0.65 ~ 1.80 m, J=0.7)
                    op_w = round(min(1.80, max(0.65, slen * 0.50)), 2)
                    op_r = 0.7
                else:
                    # Open span / ベタ基礎 / 地中梁 (85% of shared 柱芯 edge, up to 3.6 m, J=0.8)
                    op_w = round(min(3.60, max(1.20, slen * 0.85)), 2)
                    op_r = 0.8
                fnd_openings_spec.append({
                    "from": u,
                    "to": v,
                    "width": op_w,
                    "height": 0.2,
                    "ratio": op_r,
                })
                adj_b[u].add(v)
                adj_b[v].add(u)

    # True connectivity rescue ONLY (connect any isolated island to its nearest reachable warm bay; NO fake teleport edges!)
    seen_f = {(min(int(f["from"]), int(f["to"])), max(int(f["from"]), int(f["to"]))) for f in fnd_openings_spec}

    def _bfs_b() -> dict[int, int]:
        h = {2: 0}
        q = deque([2])
        while q:
            c = q.popleft()
            for nb in adj_b.get(c, ()):
                if nb not in h:
                    h[nb] = h[c] + 1
                    q.append(nb)
        return h

    hops = _bfs_b()
    for bno in b_nos_warm:
        if bno in hops:
            continue
        reachable = [r for r in b_nos_warm if r in hops]
        if reachable:
            peer_r = min(
                reachable,
                key=lambda o: math.hypot(
                    _cells_centroid(crawl_cells_by_no[bno], xs, ys)[0] - _cells_centroid(crawl_cells_by_no[o], xs, ys)[0],
                    _cells_centroid(crawl_cells_by_no[bno], xs, ys)[1] - _cells_centroid(crawl_cells_by_no[o], xs, ys)[1],
                ),
            )
            kr = (min(bno, peer_r), max(bno, peer_r))
            if kr not in seen_f:
                fnd_openings_spec.append({"from": bno, "to": peer_r, "width": 0.90, "height": 0.2, "ratio": 0.7, "autoBridged": True})
                seen_f.add(kr)
                adj_b[bno].add(peer_r)
                adj_b[peer_r].add(bno)
                hops = _bfs_b()

    # 8. Compute exact 柱芯 room geometries (updated polygons, bboxes, centroids, areas) + exact full-contact heat_pairs!
    room_geom_by_ref: dict[str, dict[str, Any]] = {}
    for rz in r1_rooms:
        cs = f1_cells_by_ref[rz.ref]
        polys = _cells_to_outer_polygons(cs, xs, ys)
        room_geom_by_ref[rz.ref] = {
            "bbox": _cells_bbox(cs, xs, ys),
            "polygon": polys[0],
            "sub_polygons": polys,
            "centroid": _cells_centroid(cs, xs, ys),
            "area_m2": round(_cells_area_m2(cs, xs, ys), 2),
        }
    for rz in r2_rooms:
        cs = f2_cells_by_ref[rz.ref]
        polys = _cells_to_outer_polygons(cs, xs, ys)
        room_geom_by_ref[rz.ref] = {
            "bbox": _cells_bbox(cs, xs, ys),
            "polygon": polys[0],
            "sub_polygons": polys,
            "centroid": _cells_centroid(cs, xs, ys),
            "area_m2": round(_cells_area_m2(cs, xs, ys), 2),
        }

    # Exact geometric overlaps & full-contact shared edges on the shared 柱芯 grid
    b_1f_overlaps: list[tuple[int, str, float]] = []
    for bno, b_cs in crawl_cells_by_no.items():
        for rz in r1_rooms:
            ov_cs = b_cs & f1_cells_by_ref[rz.ref]
            if ov_cs:
                ov_a = round(_cells_area_m2(ov_cs, xs, ys), 2)
                if ov_a >= 0.25:
                    b_1f_overlaps.append((bno, rz.ref, ov_a))

    f1_2f_overlaps: list[tuple[str, str, float]] = []
    for r1 in r1_rooms:
        c1 = f1_cells_by_ref[r1.ref]
        for r2 in r2_rooms:
            ov_cs = c1 & f2_cells_by_ref[r2.ref]
            if ov_cs:
                ov_a = round(_cells_area_m2(ov_cs, xs, ys), 2)
                if ov_a >= 0.25:
                    f1_2f_overlaps.append((r1.ref, r2.ref, ov_a))

    f1_shared: list[tuple[str, str, float]] = []
    for i in range(len(r1_rooms)):
        for j in range(i + 1, len(r1_rooms)):
            slen = _shared_boundary_m(f1_cells_by_ref[r1_rooms[i].ref], f1_cells_by_ref[r1_rooms[j].ref], xs, ys)
            if slen >= 0.30:
                f1_shared.append((r1_rooms[i].ref, r1_rooms[j].ref, slen))

    f2_shared: list[tuple[str, str, float]] = []
    for i in range(len(r2_rooms)):
        for j in range(i + 1, len(r2_rooms)):
            slen = _shared_boundary_m(f2_cells_by_ref[r2_rooms[i].ref], f2_cells_by_ref[r2_rooms[j].ref], xs, ys)
            if slen >= 0.30:
                f2_shared.append((r2_rooms[i].ref, r2_rooms[j].ref, slen))

    excluded_polys = _cells_to_outer_polygons(excluded_genkan_cells, xs, ys) if excluded_genkan_cells else []

    # Build human-readable crawlspace block decision trace for designer review
    r1_name_by_ref = {rz.ref: rz.name for rz in r1_rooms}
    crawlspace_decisions: list[dict[str, Any]] = []
    for cb in crawl_blocks:
        bno = int(cb["no"])
        bb = cb["bbox"]
        w_m = round((bb[2] - bb[0]) / 1000.0, 2)
        d_m = round((bb[3] - bb[1]) / 1000.0, 2)
        above = [
            f"{r1_name_by_ref.get(rref, rref)}({ov_a:.1f}m²)"
            for b_i, rref, ov_a in b_1f_overlaps
            if b_i == bno
        ]
        fops_b = [
            f"↔床下{int(f['to']) if int(f['from']) == bno else int(f['from'])}({f['width']}m)"
            for f in fnd_openings_spec
            if bno in (int(f["from"]), int(f["to"]))
        ]
        if bno == 1:
            rationale = "階段リタン(1〜5段)直下に910mmモジュールFP板気密囲いとして配置し、②熱源室のみへ接続"
        elif bno == 2:
            rationale = f"図面の床下AC位置({round(ac_anchor[0])},{round(ac_anchor[1])})を起点に、LDK直下の柱芯グリッドに沿って床下全体の約{round(cb['area_m2']/max(tot_crawl_a,1)*100)}%を確保"
        else:
            rationale = "基礎立上り・1F主要間仕切りの柱芯ラインに沿って玄関土間以外の全床下を隙間なく分割（浴室・脱衣室下も包含）"
        crawlspace_decisions.append({
            "no": bno,
            "name": cb["name"],
            "span_m": f"{w_m}×{d_m}m",
            "area_m2": cb["area_m2"],
            "outer_perim_m": cb["perim_m"],
            "above_1f_rooms": above,
            "openings": (["↔②熱源室(0.65m)"] if bno == 1 else fops_b),
            "rationale": rationale,
        })

    return {
        "xs": xs,
        "ys": ys,
        "crawl_blocks": crawl_blocks,
        "crawlspace_decisions": crawlspace_decisions,
        "fnd_openings": fnd_openings_spec,
        "sup_room_op": sup_room_op,
        "b_shared_edges": b_shared_edges,
        "b_1f_overlaps": b_1f_overlaps,
        "f1_2f_overlaps": f1_2f_overlaps,
        "f1_shared": f1_shared,
        "f2_shared": f2_shared,
        "room_geom_by_ref": room_geom_by_ref,
        "hall_2f_ref": hall_2f_ref,
        "excluded_genkan_polys": excluded_polys,
        "excluded_genkan_area_m2": round(_cells_area_m2(excluded_genkan_cells, xs, ys), 2),
        "ac_anchor": list(ac_anchor),
        "total_1f_grid_area_m2": round(_cells_area_m2(all_1f_cells, xs, ys), 2),
        "total_2f_grid_area_m2": round(_cells_area_m2(all_2f_cells, xs, ys), 2),
        "total_crawl_perim_m": round(raw_p_sum, 2),
    }
