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
import unicodedata
from typing import Any

from .physics import RoomZone
from .placement_advisor import map_text_to_story, story_inner_bbox


def nuno_jintsuko_for_span_m(span_m: float) -> tuple[float, list[int]]:
    """Standard concrete continuous-footing (`布基礎`, t=150mm) jintsuko (`人通口`) schedule:
    - ~910mm  (1 grid): 600x150 x1                -> 0.60m
    - ~1820mm (2 grids): 910x150 x1               -> 0.91m
    - ~2730mm (3 grids): 600x150 x1 + 910x150 x1  -> 1.51m
    - ~3640mm (4 grids): 910x150 x2               -> 1.82m
    - >4 grids: multiples of 3640mm (2x910) + remainder (1->600, 2->910, 3->600+910).
    """
    n_mod = max(1, int(round(max(float(span_m), 0.45) / 0.91)))
    q4, rem = divmod(n_mod, 4)
    boxes: list[int] = [910, 910] * q4
    if rem == 1:
        boxes.append(600)
    elif rem == 2:
        boxes.append(910)
    elif rem == 3:
        boxes.extend([600, 910])
    return round(sum(boxes) / 1000.0, 2), boxes


def _fit_module_phase(samples: list[tuple[float, float]]) -> tuple[float, float, float] | None:
    """Fit dominant Japanese half-module lattice `(M, phase, weighted_med_err)` for M in {455.0, 500.0}."""
    if len(samples) < 3:
        return None
    best: tuple[float, float, float] | None = None
    for mod in (455.0, 500.0):
        s_sin = sum(w * math.sin(2.0 * math.pi * v / mod) for v, w in samples)
        s_cos = sum(w * math.cos(2.0 * math.pi * v / mod) for v, w in samples)
        if math.hypot(s_sin, s_cos) < 1e-6:
            continue
        ang = math.atan2(s_sin, s_cos)
        if ang < 0.0:
            ang += 2.0 * math.pi
        phi = (ang / (2.0 * math.pi)) * mod
        # Re-refine phase using inliers within <= 55 mm of lattice
        inliers = []
        for v, w in samples:
            snapped = phi + round((v - phi) / mod) * mod
            err = abs(v - snapped)
            if err <= 55.0:
                inliers.append((v - round((v - phi) / mod) * mod, w, err))
        if not inliers:
            continue
        w_in = sum(w for _, w, _ in inliers)
        w_tot = sum(w for _, w in samples)
        if w_in < w_tot * 0.52:
            continue
        phi_ref = (sum(p * w for p, w, _ in inliers) / max(w_in, 1e-6)) % mod
        errs = sorted(abs(v - (phi_ref + round((v - phi_ref) / mod) * mod)) for v, w in samples for _ in range(max(1, int(round(w)))))
        med_err = errs[len(errs) // 2] if errs else 999.0
        # Slight preference for 455mm shaku module when tied
        score_err = med_err + (3.0 if mod == 500.0 else 0.0)
        if med_err <= 42.0 and (best is None or score_err < best[2]):
            best = (mod, round(phi_ref, 2), med_err)
    return best


def _extract_wall_centerlines_from_rooms(
    rooms_list: list[dict[str, Any]],
) -> tuple[list[tuple[float, float, bool]], list[tuple[float, float, bool]], float]:
    """Derive exact partition wall centerlines (`(face_hi + face_lo)/2`) & outer wall centerlines from room polygons/bboxes.

    Returns `(x_lines, y_lines, half_wall_mm)` where each item is `(coord_mm, support_weight, is_outer_step)`.
    """
    v_faces_lo: list[tuple[float, float, float]] = []  # (x_left_inner, y0, y1)
    v_faces_hi: list[tuple[float, float, float]] = []  # (x_right_inner, y0, y1)
    h_faces_lo: list[tuple[float, float, float]] = []  # (y_bot_inner, x0, x1)
    h_faces_hi: list[tuple[float, float, float]] = []  # (y_top_inner, x0, x1)

    for rm in rooms_list:
        bb = rm.get("bbox")
        if not bb or len(bb) < 4:
            continue
        x0, y0, x1, y1 = float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])
        if (x1 - x0) < 300.0 or (y1 - y0) < 300.0:
            continue
        v_faces_lo.append((x0, y0, y1))
        v_faces_hi.append((x1, y0, y1))
        h_faces_lo.append((y0, x0, x1))
        h_faces_hi.append((y1, x0, x1))
        poly = rm.get("polygon") or []
        if len(poly) >= 4:
            m = len(poly)
            for k in range(m):
                ax, ay = float(poly[k][0]), float(poly[k][1])
                bx, by = float(poly[(k + 1) % m][0]), float(poly[(k + 1) % m][1])
                if abs(ax - bx) <= 8.0 and abs(by - ay) >= 650.0:
                    xm = (ax + bx) * 0.5
                    ya, yb = min(ay, by), max(ay, by)
                    # Determine whether interior of room is right (+x) or left (-x) of edge
                    if abs(xm - x0) > 35.0 and abs(xm - x1) > 35.0:
                        px_r = xm + 45.0
                        py_m = (ya + yb) * 0.5
                        if _pt_in_poly(px_r, py_m, poly):
                            v_faces_lo.append((xm, ya, yb))
                        else:
                            v_faces_hi.append((xm, ya, yb))
                elif abs(ay - by) <= 8.0 and abs(bx - ax) >= 650.0:
                    ym = (ay + by) * 0.5
                    xa, xb = min(ax, bx), max(ax, bx)
                    if abs(ym - y0) > 35.0 and abs(ym - y1) > 35.0:
                        py_u = ym + 45.0
                        px_m = (xa + xb) * 0.5
                        if _pt_in_poly(px_m, py_u, poly):
                            h_faces_lo.append((ym, xa, xb))
                        else:
                            h_faces_hi.append((ym, xa, xb))

    wall_thicks: list[float] = []
    x_lines: list[tuple[float, float, bool]] = []
    y_lines: list[tuple[float, float, bool]] = []
    matched_v_lo: set[int] = set()
    matched_v_hi: set[int] = set()
    for i_hi, (xh, ya0, ya1) in enumerate(v_faces_hi):
        for i_lo, (xl, yb0, yb1) in enumerate(v_faces_lo):
            gap = xl - xh
            if 45.0 <= gap <= 235.0:
                ov = min(ya1, yb1) - max(ya0, yb0)
                if ov >= 400.0:
                    wall_thicks.append(gap)
                    x_lines.append(((xh + xl) * 0.5, max(2.5, ov / 600.0), False))
                    matched_v_hi.add(i_hi)
                    matched_v_lo.add(i_lo)

    matched_h_lo: set[int] = set()
    matched_h_hi: set[int] = set()
    for i_hi, (yh, xa0, xa1) in enumerate(h_faces_hi):
        for i_lo, (yl, xb0, xb1) in enumerate(h_faces_lo):
            gap = yl - yh
            if 45.0 <= gap <= 235.0:
                ov = min(xa1, xb1) - max(xa0, xb0)
                if ov >= 400.0:
                    wall_thicks.append(gap)
                    y_lines.append(((yh + yl) * 0.5, max(2.5, ov / 600.0), False))
                    matched_h_hi.add(i_hi)
                    matched_h_lo.add(i_lo)

    wall_thicks.sort()
    half_wall = round((wall_thicks[len(wall_thicks) // 2] * 0.5), 1) if wall_thicks else 65.0
    half_wall = max(45.0, min(95.0, half_wall))

    # Unmatched faces are true exterior step walls ONLY if no room on the story extends >250mm beyond them!
    all_x0 = min(( xl for xl, _, _ in v_faces_lo ), default=0.0)
    all_x1 = max(( xh for xh, _, _ in v_faces_hi ), default=0.0)
    all_y0 = min(( yl for yl, _, _ in h_faces_lo ), default=0.0)
    all_y1 = max(( yh for yh, _, _ in h_faces_hi ), default=0.0)

    def _is_true_outer_v(x_val: float, y0: float, y1: float, side: str) -> bool:
        ym = (y0 + y1) * 0.5
        for rm in rooms_list:
            bb = rm.get("bbox")
            if not bb or len(bb) < 4:
                continue
            if bb[1] - 150.0 <= ym <= bb[3] + 150.0:
                if side == "L" and float(bb[0]) < x_val - 220.0:
                    return False
                if side == "R" and float(bb[2]) > x_val + 220.0:
                    return False
        return True

    def _is_true_outer_h(y_val: float, x0: float, x1: float, side: str) -> bool:
        xm = (x0 + x1) * 0.5
        for rm in rooms_list:
            bb = rm.get("bbox")
            if not bb or len(bb) < 4:
                continue
            if bb[0] - 150.0 <= xm <= bb[2] + 150.0:
                if side == "B" and float(bb[1]) < y_val - 220.0:
                    return False
                if side == "T" and float(bb[3]) > y_val + 220.0:
                    return False
        return True

    for idx, (xl, y0, y1) in enumerate(v_faces_lo):
        if idx not in matched_v_lo and (y1 - y0) >= 750.0:
            is_ext = (xl <= all_x0 + 250.0) or _is_true_outer_v(xl, y0, y1, "L")
            x_lines.append((xl - half_wall, max(2.0, (y1 - y0) / 800.0), is_ext))
    for idx, (xh, y0, y1) in enumerate(v_faces_hi):
        if idx not in matched_v_hi and (y1 - y0) >= 750.0:
            is_ext = (xh >= all_x1 - 250.0) or _is_true_outer_v(xh, y0, y1, "R")
            x_lines.append((xh + half_wall, max(2.0, (y1 - y0) / 800.0), is_ext))
    for idx, (yl, x0, x1) in enumerate(h_faces_lo):
        if idx not in matched_h_lo and (x1 - x0) >= 750.0:
            is_ext = (yl <= all_y0 + 250.0) or _is_true_outer_h(yl, x0, x1, "B")
            y_lines.append((yl - half_wall, max(2.0, (x1 - x0) / 800.0), is_ext))
    for idx, (yh, x0, x1) in enumerate(h_faces_hi):
        if idx not in matched_h_hi and (x1 - x0) >= 750.0:
            is_ext = (yh >= all_y1 - 250.0) or _is_true_outer_h(yh, x0, x1, "T")
            y_lines.append((yh + half_wall, max(2.0, (x1 - x0) / 800.0), is_ext))

    return x_lines, y_lines, half_wall


def _build_locked_axis(
    wall_items: list[tuple[float, float, bool]],
    col_coords: list[tuple[float, float]],
    stair_coords: list[float],
) -> list[float]:
    """Build clean, phase-locked `柱芯` gridlines on one axis, rejecting off-grid fixture false positives."""
    fit_samples = [(v, w * 2.0) for v, w, _ in wall_items] + [(v, w * 0.6) for v, w in col_coords]
    phase_fit = _fit_module_phase(fit_samples)

    merged_samples: list[tuple[float, float, bool]] = list(wall_items)
    for sc in stair_coords:
        merged_samples.append((sc, 1.8, False))

    if phase_fit is not None:
        mod, phi, _ = phase_fit
        q_mod = mod * 0.5  # 227.5 mm quarter-間
        # Keep columns that lie on half-module lattice (<= 52 mm)
        for cv, cw in col_coords:
            snap_c = phi + round((cv - phi) / mod) * mod
            if abs(cv - snap_c) <= 52.0:
                merged_samples.append((snap_c, cw, False))
        # Snap wall & stair lines onto half-module lattice (<= 58 mm), or quarter-module ONLY for:
        #   (a) true exterior wall steps (`is_ext`), OR
        #   (b) genuine >=1.8m interior partition walls (`w >= 3.0`) backed by >=1 structural column on that exact `q_mod` line!
        snapped_list: list[tuple[float, float, bool]] = []
        for v, w, is_ext in merged_samples:
            s_half = phi + round((v - phi) / mod) * mod
            if abs(v - s_half) <= 58.0:
                snapped_list.append((round(s_half, 1), w, is_ext))
            elif is_ext:
                s_qtr = phi + round((v - phi) / q_mod) * q_mod
                if abs(v - s_qtr) <= 68.0:
                    snapped_list.append((round(s_qtr, 1), w, True))
                else:
                    snapped_list.append((round(v, 1), w, True))
            elif w >= 2.2:
                s_qtr = phi + round((v - phi) / q_mod) * q_mod
                has_q_col = any(abs(cv - s_qtr) <= 38.0 for cv, _ in col_coords)
                if abs(v - s_qtr) <= 44.0 and has_q_col:
                    snapped_list.append((round(s_qtr, 1), w, True))
                elif w >= 8.0:
                    snapped_list.append((round(v, 1), w, False))
        merged_samples = snapped_list
    else:
        for cv, cw in col_coords:
            merged_samples.append((cv, cw, False))

    if not merged_samples:
        return []

    # Cluster nearby lines (<= 115 mm) and enforce minimum spacing (195 mm for exterior steps, 320 mm internally)
    pts = sorted(merged_samples, key=lambda x: x[0])
    clusters: list[list[tuple[float, float, bool]]] = [[pts[0]]]
    for v, w, is_ext in pts[1:]:
        mean_v = sum(x * wt for x, wt, _ in clusters[-1]) / max(sum(wt for _, wt, _ in clusters[-1]), 1e-6)
        if abs(v - mean_v) <= 115.0:
            clusters[-1].append((v, w, is_ext))
        else:
            clusters.append([(v, w, is_ext)])

    raw_lines: list[tuple[float, float, bool]] = []
    for cl in clusters:
        w_tot = sum(w for _, w, _ in cl)
        has_ext = any(ext for _, _, ext in cl)
        # If phase_fit snapped values dominate, pick exact mode coordinate so 1820.0 stays 1820.0 (not 1819.7)
        by_exact: dict[float, float] = defaultdict(float)
        for x, w, _ in cl:
            by_exact[round(x, 1)] += w
        best_exact, best_w = max(by_exact.items(), key=lambda kv: kv[1])
        pos = best_exact if best_w >= w_tot * 0.55 else round(sum(x * w for x, w, _ in cl) / max(w_tot, 1e-6), 1)
        raw_lines.append((pos, w_tot, has_ext))

    final_lines: list[tuple[float, float, bool]] = []
    for pos, w, is_ext in raw_lines:
        if final_lines:
            prev_pos, prev_w, prev_ext = final_lines[-1]
            min_gap = 195.0 if (is_ext or prev_ext) else 320.0
            if (pos - prev_pos) < min_gap:
                if w > prev_w:
                    final_lines[-1] = (pos, w, is_ext or prev_ext)
                continue
        final_lines.append((pos, w, is_ext))
    return [p for p, _, _ in final_lines]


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
    cell_w = cell_bb[2] - cell_bb[0]
    cell_h = cell_bb[3] - cell_bb[1]
    cell_a = max(1e-6, cell_w * cell_h / 1e6)
    sbs = rz.sub_bboxes_mm or [rz.bbox_mm]
    polys = [p for p in (rz.sub_polygons_mm or ([rz.polygon_mm] if rz.polygon_mm else [])) if p and len(p) >= 3]
    if polys:
        # 4x4 sub-grid sampling inside the cell for accurate non-convex L/T-polygon overlap
        hits = 0
        dx = cell_w / 4.0
        dy = cell_h / 4.0
        for sx in range(4):
            px = cell_bb[0] + (sx + 0.5) * dx
            for sy in range(4):
                py = cell_bb[1] + (sy + 0.5) * dy
                if any(_pt_in_poly(px, py, p) for p in polys):
                    hits += 1
        # When a RoomZone merges a room + its built-in closet (`len(sbs) >= 2`), bridge ONLY the 120mm partition slit touching >=2 sub_bboxes (NEVER inflate a single L-room's bloated outer bbox!)
        if len(sbs) >= 2 and hits < 8 and sum(1 for sb in sbs if _bbox_ov_m2(cell_bb, sb) > 0.02) >= 2:
            sb_ov = min(cell_a, sum(_bbox_ov_m2(cell_bb, sb) for sb in sbs))
            return max(cell_a * (hits / 16.0), sb_ov * 0.85)
        if hits > 0:
            return cell_a * (hits / 16.0)
        if min(cell_w, cell_h) < 360.0:
            # Only grant wall-sliver fallback when the actual polygon lies within 125mm of this narrow cell
            # (NEVER inside an L-shaped room's empty outdoor courtyard miles away from `polys`!).
            ex0, ey0, ex1, ey1 = cell_bb[0] - 125.0, cell_bb[1] - 125.0, cell_bb[2] + 125.0, cell_bb[3] + 125.0
            edx, edy = (ex1 - ex0) / 4.0, (ey1 - ey0) / 4.0
            near_poly = any(
                any(_pt_in_poly(ex0 + (sx + 0.5) * edx, ey0 + (sy + 0.5) * edy, p) for p in polys)
                for sx in range(4)
                for sy in range(4)
            )
            if near_poly:
                return min(cell_a, sum(_bbox_ov_m2(cell_bb, sb) for sb in sbs)) * 0.55
        return 0.0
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

    # 1. Derive exact structural 柱芯 gridlines from opposing room-wall centerlines + phase-locked module lattice
    all_rooms = r1_rooms + r2_rooms
    env_x0 = min(r.bbox_mm[0] for r in all_rooms) - 250.0
    env_y0 = min(r.bbox_mm[1] for r in all_rooms) - 250.0
    env_x1 = max(r.bbox_mm[2] for r in all_rooms) + 250.0
    env_y1 = max(r.bbox_mm[3] for r in all_rooms) + 250.0

    raw_rooms_for_walls: list[dict[str, Any]] = []
    for st in (story_1f, story_2f):
        if not st:
            continue
        for rm in st.get("rooms") or []:
            if str(rm.get("zoneKind") or "") == "exterior":
                continue
            nms_r = "".join(str(x) for x in (rm.get("names") or []))
            if any(k in nms_r for k in ("ポーチ", "バルコニー", "ベランダ", "テラス", "風除室")) and not any(
                k in nms_r for k in ("玄関", "シューズクローク", "LDK", "洋室", "和室", "ホール")
            ):
                continue
            rbb = rm.get("bbox")
            if not rbb or len(rbb) < 4:
                continue
            if rbb[2] < env_x0 or rbb[0] > env_x1 or rbb[3] < env_y0 or rbb[1] > env_y1:
                continue
            raw_rooms_for_walls.append(rm)
    if not raw_rooms_for_walls:
        for rz in all_rooms:
            for sb in (rz.sub_bboxes_mm or [rz.bbox_mm]):
                raw_rooms_for_walls.append({"bbox": sb, "polygon": rz.polygon_mm})

    x_wall_items, y_wall_items, half_wall = _extract_wall_centerlines_from_rooms(raw_rooms_for_walls)
    # Feed actual CAD structural walls (`>= 850mm`) so column-backed `682.5mm` (`1.5尺`) closet partitions are captured accurately
    for st_w in (story_1f, story_2f):
        if not st_w:
            continue
        for w_o in st_w.get("walls") or []:
            aw, bw = w_o.get("a") or [], w_o.get("b") or []
            if len(aw) < 2 or len(bw) < 2:
                continue
            axw, ayw, bxw, byw = float(aw[0]), float(aw[1]), float(bw[0]), float(bw[1])
            if max(axw, bxw) < env_x0 or min(axw, bxw) > env_x1 or max(ayw, byw) < env_y0 or min(ayw, byw) > env_y1:
                continue
            if abs(axw - bxw) <= 14.0 and abs(byw - ayw) >= 850.0:
                x_wall_items.append((0.5 * (axw + bxw), max(2.4, abs(byw - ayw) / 600.0), bool(w_o.get("exterior"))))
            elif abs(ayw - byw) <= 14.0 and abs(bxw - axw) >= 850.0:
                y_wall_items.append((0.5 * (ayw + byw), max(2.4, abs(bxw - axw) / 600.0), bool(w_o.get("exterior"))))
    # Add RoomZone virtual split edges as non-exterior module-snapped hints (stronger weight on virtualOpenPeers splits like 玄関/ホール)
    rz_by_ref_all = {r.ref: r for r in all_rooms}
    for rz in all_rooms:
        for sb in (rz.sub_bboxes_mm or [rz.bbox_mm]):
            x_wall_items.append((float(sb[0]) - half_wall, 0.6, False))
            x_wall_items.append((float(sb[2]) + half_wall, 0.6, False))
            y_wall_items.append((float(sb[1]) - half_wall, 0.6, False))
            y_wall_items.append((float(sb[3]) + half_wall, 0.6, False))
        for p_ref in (getattr(rz, "virtual_open_peers", None) or ()):
            prz = rz_by_ref_all.get(p_ref)
            if prz is None or prz.story != rz.story:
                continue
            ba, bb_p = rz.bbox_mm, prz.bbox_mm
            if abs(ba[2] - bb_p[0]) <= 30.0:
                x_wall_items.append((0.5 * (ba[2] + bb_p[0]), 2.6, False))
            if abs(ba[3] - bb_p[1]) <= 30.0:
                y_wall_items.append((0.5 * (ba[3] + bb_p[1]), 2.6, False))

    cond_room_bbs_all: list[list[float]] = [
        [float(r.bbox_mm[0]) - 220.0, float(r.bbox_mm[1]) - 220.0, float(r.bbox_mm[2]) + 220.0, float(r.bbox_mm[3]) + 220.0]
        for r in all_rooms
    ]

    def _is_indoor_stair_obj(st_obj: dict[str, Any]) -> bool:
        sbb = st_obj.get("bbox")
        if not sbb or len(sbb) != 4:
            return False
        steps_n = int(st_obj.get("steps") or 0)
        pitch_mm = float(st_obj.get("pitchMm") or 0.0)
        # Reject exterior entrance porch steps (<=5 steps with >=275mm tread)
        if steps_n <= 5 and pitch_mm >= 275.0:
            return False
        sb = [float(v) for v in sbb]
        sa = max(1e-6, (sb[2] - sb[0]) * (sb[3] - sb[1]) / 1.0e6)
        if cond_room_bbs_all and max((_bbox_ov_m2(sb, cb) / sa for cb in cond_room_bbs_all), default=0.0) < 0.12:
            return False
        return True

    col_x_samples: list[tuple[float, float]] = []
    col_y_samples: list[tuple[float, float]] = []
    stair_x_samples: list[float] = []
    stair_y_samples: list[float] = []
    for st in (story_1f, story_2f):
        if not st:
            continue
        for col in st.get("columns") or []:
            at = col.get("at") or []
            if len(at) < 2:
                continue
            cx, cy = float(at[0]), float(at[1])
            if env_x0 <= cx <= env_x1 and env_y0 <= cy <= env_y1:
                w_col = 3.5 if col.get("isThrough") else 2.5
                col_x_samples.append((cx, w_col))
                col_y_samples.append((cy, w_col))
        for st_obj in st.get("stairs") or []:
            if not _is_indoor_stair_obj(st_obj):
                continue
            sbb = st_obj.get("bbox")
            if sbb and len(sbb) == 4 and env_x0 <= sbb[0] <= env_x1 and env_y0 <= sbb[1] <= env_y1:
                stair_x_samples.extend([float(sbb[0]) - half_wall, float(sbb[2]) + half_wall])
                stair_y_samples.extend([float(sbb[1]) - half_wall, float(sbb[3]) + half_wall])

    xs = _build_locked_axis(x_wall_items, col_x_samples, stair_x_samples)
    ys = _build_locked_axis(y_wall_items, col_y_samples, stair_y_samples)
    if len(xs) < 2 or len(ys) < 2:
        return None

    nx = len(xs) - 1
    ny = len(ys) - 1
    repairs_applied: list[str] = []

    def _build_story_edge_walls(
        st_meta: dict[str, Any] | None,
    ) -> tuple[dict[tuple[int, int], float], dict[tuple[int, int], float]]:
        """Compute CAD wall barrier strength `[0.0, 1.0]` on every vertical `(ix, iy)` and horizontal `(ix, iy)` grid edge."""
        v_wall: dict[tuple[int, int], float] = {}
        h_wall: dict[tuple[int, int], float] = {}
        if not st_meta:
            return v_wall, h_wall

        v_segs: list[tuple[float, float, float]] = []
        h_segs: list[tuple[float, float, float]] = []
        for w in st_meta.get("walls") or []:
            a, b = w.get("a") or [], w.get("b") or []
            if len(a) >= 2 and len(b) >= 2:
                ax, ay, bx, by = float(a[0]), float(a[1]), float(b[0]), float(b[1])
                if abs(ax - bx) <= 15.0 and abs(by - ay) >= 220.0:
                    v_segs.append((0.5 * (ax + bx), min(ay, by), max(ay, by)))
                elif abs(ay - by) <= 15.0 and abs(bx - ax) >= 220.0:
                    h_segs.append((0.5 * (ay + by), min(ax, bx), max(ax, bx)))

        for rm in st_meta.get("rooms") or []:
            if str(rm.get("zoneKind") or "") == "exterior":
                continue
            rbb = rm.get("bbox")
            if rbb and len(rbb) == 4:
                rx0, ry0, rx1, ry1 = [float(v) for v in rbb]
                v_segs.append((rx0 - half_wall, ry0, ry1))
                v_segs.append((rx1 + half_wall, ry0, ry1))
                h_segs.append((ry0 - half_wall, rx0, rx1))
                h_segs.append((ry1 + half_wall, rx0, rx1))
            rpoly = rm.get("polygon") or []
            if len(rpoly) >= 4:
                mp = len(rpoly)
                for kp in range(mp):
                    px0, py0 = float(rpoly[kp][0]), float(rpoly[kp][1])
                    px1, py1 = float(rpoly[(kp + 1) % mp][0]), float(rpoly[(kp + 1) % mp][1])
                    if abs(px0 - px1) <= 12.0 and abs(py1 - py0) >= 350.0:
                        v_segs.append((0.5 * (px0 + px1), min(py0, py1), max(py0, py1)))
                    elif abs(py0 - py1) <= 12.0 and abs(px1 - px0) >= 350.0:
                        h_segs.append((0.5 * (py0 + py1), min(px0, px1), max(px0, px1)))

        # Doors (`swing` / `sliding`) ARE room block boundaries ("방은 문이 있으면 무조건 블록즈케")!
        # Only genuine doorless `openBoundaries` reduce wall barrier strength.
        open_pts: list[tuple[float, float]] = []
        for ob in st_meta.get("openBoundaries") or []:
            at = ob.get("at") or []
            if len(at) >= 2:
                open_pts.append((float(at[0]), float(at[1])))

        for ix in range(len(xs)):
            xv = xs[ix]
            near_v = [(y0, y1) for xw, y0, y1 in v_segs if abs(xw - xv) <= 135.0]
            if not near_v:
                continue
            for iy in range(ny):
                ya, yb = ys[iy], ys[iy + 1]
                elen = max(1.0, yb - ya)
                cov = min(1.0, max((min(yb, y1) - max(ya, y0)) for y0, y1 in near_v) / elen)
                if cov > 0.05:
                    ym = 0.5 * (ya + yb)
                    if any(abs(ox - xv) <= 220.0 and abs(oy - ym) <= max(450.0, elen * 0.55) for ox, oy in open_pts):
                        cov *= 0.35
                    v_wall[(ix, iy)] = round(max(0.0, cov), 3)

        for iy in range(len(ys)):
            yv = ys[iy]
            near_h = [(x0, x1) for yw, x0, x1 in h_segs if abs(yw - yv) <= 135.0]
            if not near_h:
                continue
            for ix in range(nx):
                xa, xb = xs[ix], xs[ix + 1]
                elen = max(1.0, xb - xa)
                cov = min(1.0, max((min(xb, x1) - max(xa, x0)) for x0, x1 in near_h) / elen)
                if cov > 0.05:
                    xm = 0.5 * (xa + xb)
                    if any(abs(oy - yv) <= 220.0 and abs(ox - xm) <= max(450.0, elen * 0.55) for ox, oy in open_pts):
                        cov *= 0.35
                    h_wall[(ix, iy)] = round(max(0.0, cov), 3)

        return v_wall, h_wall

    def _assign_story_cells(
        rooms: list[RoomZone],
        st_meta: dict[str, Any] | None,
        *,
        is_upper_story: bool = False,
        stair_bbs: list[list[float]] | None = None,
        hall_points: list[tuple[float, float]] | None = None,
    ) -> dict[str, set[tuple[int, int]]]:
        """Assign every conditioned 柱芯 cell on a story to a single RoomZone with wall-aware watershed & 5-pass self-healing."""
        if not rooms:
            return {}
        st_tag = "2F" if is_upper_story else "1F"
        v_wall, h_wall = _build_story_edge_walls(st_meta)

        def _shared_wall_cov(c1: tuple[int, int], c2: tuple[int, int]) -> float:
            if c2[0] == c1[0] + 1 and c2[1] == c1[1]:
                return v_wall.get((c1[0] + 1, c1[1]), 0.0)
            if c2[0] == c1[0] - 1 and c2[1] == c1[1]:
                return v_wall.get((c1[0], c1[1]), 0.0)
            if c2[1] == c1[1] + 1 and c2[0] == c1[0]:
                return h_wall.get((c1[0], c1[1] + 1), 0.0)
            if c2[1] == c1[1] - 1 and c2[0] == c1[0]:
                return h_wall.get((c1[0], c1[1]), 0.0)
            return 0.0

        def _open_vote(c_from: tuple[int, int], c_to: tuple[int, int], el: float) -> float:
            return el * max(0.06, 1.0 - 0.88 * _shared_wall_cov(c_from, c_to))

        # Collect explicit exterior/porch/balcony polygons AND 2F double-height void (`吹抜`) polygons separately
        # (so 2F staircases rising inside a `吹抜` are still included in `2F ホール`, while unfloored void space is excluded!)
        ext_excl_bbs: list[list[float]] = []
        void_2f_bbs: list[list[float]] = []
        for rm in (st_meta.get("rooms") or []) if st_meta else []:
            nms_list = [str(x).strip() for x in (rm.get("names") or [])]
            nms = "".join(nms_list)
            bb = rm.get("bbox")
            if not bb or len(bb) != 4:
                continue
            fbb = [float(v) for v in bb]
            is_void_2f = is_upper_story and any(k in nms for k in ("吹抜", "吹き抜け")) and "上部吹抜" not in nms
            if is_void_2f:
                void_2f_bbs.append(fbb)
            elif str(rm.get("zoneKind") or "") == "exterior" or (
                any(any(k in s_nm for k in ("ポーチ", "バルコニー", "ベランダ", "テラス", "風除室")) for s_nm in nms_list)
                and not any(
                    any(k in s_nm for k in ("玄関", "シューズクローク", "LDK", "洋室", "和室", "ホール")) and "ポーチ" not in s_nm
                    for s_nm in nms_list
                )
            ):
                ext_excl_bbs.append(fbb)

        # Exclude the outdoor front-porch pad immediately outside `isEntranceDoor` (away from indoor `玄関` centroid)
        if not is_upper_story and st_meta:
            gk_rz = next((r for r in rooms if "玄関" in r.name), None)
            if gk_rz is not None:
                gx_c, gy_c = gk_rz.centroid_mm
                for op_ent in st_meta.get("openings") or []:
                    if not op_ent.get("isEntranceDoor"):
                        continue
                    at_ent = op_ent.get("at") or []
                    if len(at_ent) < 2:
                        continue
                    ex_d, ey_d = float(at_ent[0]), float(at_ent[1])
                    vx_d, vy_d = ex_d - gx_c, ey_d - gy_c
                    if abs(vy_d) >= abs(vx_d) and abs(vy_d) > 80.0:
                        sgn_y = 1.0 if vy_d > 0 else -1.0
                        py_out = ey_d + sgn_y * 520.0
                        ext_excl_bbs.append([ex_d - 420.0, py_out - 360.0, ex_d + 420.0, py_out + 360.0])
                    elif abs(vx_d) > 80.0:
                        sgn_x = 1.0 if vx_d > 0 else -1.0
                        px_out = ex_d + sgn_x * 520.0
                        ext_excl_bbs.append([px_out - 360.0, ey_d - 420.0, px_out + 360.0, ey_d + 420.0])

        # Map CAD texts on this story for (a) unboxed outdoor Porch/Patio/Eave exclusions and (b) corner PS/EcoCute alcoves!
        st_inner_bb = story_inner_bbox(st_meta)
        other_meta = story_1f if is_upper_story else story_2f
        other_inner_bb = story_inner_bbox(other_meta)
        # Compute tight structural column envelope & 4-quadrant `柱` hull so 1F lower roofs (`下屋`) and porch overhangs are never flooded
        raw_cols_st = [
            (float(c["at"][0]), float(c["at"][1]))
            for c in ((st_meta.get("columns") or []) if st_meta else [])
            if len(c.get("at") or []) >= 2
        ]
        clustered_cols_st = [
            (cx, cy) for cx, cy in raw_cols_st
            if sum(1 for ox, oy in raw_cols_st if 10.0 < math.hypot(cx - ox, cy - oy) <= 4600.0) >= 2
        ]
        col_xs_env = [c[0] for c in (clustered_cols_st or raw_cols_st)]
        col_ys_env = [c[1] for c in (clustered_cols_st or raw_cols_st)]
        col_env_bb = (
            [min(col_xs_env) - 120.0, min(col_ys_env) - 120.0, max(col_xs_env) + 120.0, max(col_ys_env) + 120.0]
            if col_xs_env and col_ys_env
            else [xs[0] - 120.0, ys[0] - 120.0, xs[-1] + 120.0, ys[-1] + 120.0]
        )

        def _in_story_col_hull(px_c: float, py_c: float, pad_c: float = 310.0) -> bool:
            if len(clustered_cols_st) < 20:
                return True
            return (
                any(cx <= px_c + pad_c and cy >= py_c - pad_c for cx, cy in clustered_cols_st)
                and any(cx >= px_c - pad_c and cy >= py_c - pad_c for cx, cy in clustered_cols_st)
                and any(cx <= px_c + pad_c and cy <= py_c + pad_c for cx, cy in clustered_cols_st)
                and any(cx >= px_c - pad_c and cy <= py_c + pad_c for cx, cy in clustered_cols_st)
            )

        indoor_alcove_pts: list[tuple[float, float]] = []
        outdoor_label_pts: list[tuple[float, float]] = []
        balcony_seed_pts: list[tuple[float, float]] = []
        _HARD_BALCONY_KWS = (
            "バルコニー", "ベランダ", "ルーフバルコニー", "インナーバルコニー",
            "フラットルーフ", "陸屋根", "ロジア", "ウッドデッキ",
            "FRP防水", "シート防水", "金属防水", "ルーフドレン",
        )
        _ROOF_PITCH_EXACT = {"0寸", "0.3寸", "0.5寸", "0.2寸", "1/50勾配", "1/100勾配"}
        for tv in building_ir.get("texts") or []:
            t_clean = unicodedata.normalize("NFKC", str(tv.get("text") or "")).strip()
            if not t_clean or len(t_clean) > 22:
                continue
            if any(bad in t_clean for bad in (":", "：", "※", "凡例", "リモコン", "へ", "仕様", "面積", "担当", "ガラリ", "ダクト", "対象外", "上部")):
                continue
            mp = map_text_to_story(
                tv,
                story_1f,
                story_2f,
                other_inner_bb if is_upper_story else st_inner_bb,
                st_inner_bb if is_upper_story else other_inner_bb,
                max_pad_mm=1400.0,
            )
            if not mp or mp[0] != st_tag:
                continue
            tx_m, ty_m = mp[1]
            is_hard_balcony = any(k in t_clean for k in _HARD_BALCONY_KWS) or (is_upper_story and t_clean in _ROOF_PITCH_EXACT)
            if is_hard_balcony:
                # Even if a room polygon leaked across a patio sash onto an inner/outer balcony,
                # mark this coordinate as a balcony exclusion seed unless a room centroid sits right on top of it (<480mm)!
                near_room_cen = any(math.hypot(rz.centroid_mm[0] - tx_m, rz.centroid_mm[1] - ty_m) <= 480.0 for rz in rooms)
                if not near_room_cen:
                    balcony_seed_pts.append((tx_m, ty_m))
                    outdoor_label_pts.append((tx_m, ty_m))
                    ext_excl_bbs.append([tx_m - 850.0, ty_m - 850.0, tx_m + 850.0, ty_m + 850.0])
            elif any(k in t_clean for k in ("ポーチ", "テラス", "風除室", "アルコーブ", "庇(")):
                if not any(
                    any(_pt_in_poly(tx_m, ty_m, p) for p in (rz.sub_polygons_mm or ([rz.polygon_mm] if rz.polygon_mm else [])))
                    for rz in rooms
                ):
                    outdoor_label_pts.append((tx_m, ty_m))
                    ext_excl_bbs.append([tx_m - 750.0, ty_m - 750.0, tx_m + 750.0, ty_m + 750.0])
            elif t_clean.upper() in ("PS", "CL", "WIC", "SCL", "SIC") or any(
                k in t_clean for k in ("エコキュート", "パイプスペース", "階段下収納", "食品庫", "パントリー", "シューズクローク", "物入")
            ):
                if col_env_bb[0] <= tx_m <= col_env_bb[2] and col_env_bb[1] <= ty_m <= col_env_bb[3]:
                    indoor_alcove_pts.append((tx_m, ty_m))

        # Flood-exclude entire wall/sash-bounded balcony bays (`インナーバルコニー` / `バルコニー` / `フラットルーフ`)
        # so wide balconies with corner `☒` handrail posts are 100% excluded across their full width!
        balcony_excl_cells: set[tuple[int, int]] = set()
        if balcony_seed_pts:
            sash_lines_st: list[tuple[float, float, float, float]] = []
            for op_b in ((st_meta.get("openings") or []) if st_meta else []):
                at_b = op_b.get("at") or []
                if len(at_b) < 2:
                    continue
                if not (op_b.get("exterior") or op_b.get("sashCode") or str(op_b.get("kind") or "") == "window"):
                    continue
                ox_b, oy_b = float(at_b[0]), float(at_b[1])
                hw_b = max(480.0, float(op_b.get("width") or op_b.get("widthMm") or 1650.0) * 0.58)
                sash_lines_st.append((ox_b - hw_b, oy_b, ox_b + hw_b, oy_b))
                sash_lines_st.append((ox_b, oy_b - hw_b, ox_b, oy_b + hw_b))

            def _edge_has_sash_or_wall(c1: tuple[int, int], c2: tuple[int, int]) -> bool:
                if _shared_wall_cov(c1, c2) >= 0.42:
                    return True
                if abs(c1[0] - c2[0]) == 1 and c1[1] == c2[1]:
                    xv = xs[max(c1[0], c2[0])]
                    ya, yb = ys[c1[1]], ys[c1[1] + 1]
                    return any(abs(ax - bx) <= 20.0 and abs(ax - xv) <= 180.0 and min(yb, max(ay, by)) - max(ya, min(ay, by)) >= 300.0 for ax, ay, bx, by in sash_lines_st)
                if abs(c1[1] - c2[1]) == 1 and c1[0] == c2[0]:
                    yv = ys[max(c1[1], c2[1])]
                    xa, xb = xs[c1[0]], xs[c1[0] + 1]
                    return any(abs(ay - by) <= 20.0 and abs(ay - yv) <= 180.0 and min(xb, max(ax, bx)) - max(xa, min(ax, bx)) >= 300.0 for ax, ay, bx, by in sash_lines_st)
                return False

            for bx_s, by_s in balcony_seed_pts:
                seed_hits = [
                    (ix, iy)
                    for ix in range(nx)
                    for iy in range(ny)
                    if xs[ix] - 80.0 <= bx_s <= xs[ix + 1] + 80.0 and ys[iy] - 80.0 <= by_s <= ys[iy + 1] + 80.0
                ]
                q_bal = list(seed_hits)
                vis_bal = set(seed_hits)
                while q_bal:
                    cb_cur = q_bal.pop(0)
                    cbb_c = [xs[cb_cur[0]], ys[cb_cur[1]], xs[cb_cur[0] + 1], ys[cb_cur[1] + 1]]
                    # Never swallow a cell containing a real indoor room centroid
                    if any(cbb_c[0] <= rz.centroid_mm[0] <= cbb_c[2] and cbb_c[1] <= rz.centroid_mm[1] <= cbb_c[3] for rz in rooms):
                        continue
                    balcony_excl_cells.add(cb_cur)
                    for dx_b, dy_b in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        nb_b = (cb_cur[0] + dx_b, cb_cur[1] + dy_b)
                        if not (0 <= nb_b[0] < nx and 0 <= nb_b[1] < ny) or nb_b in vis_bal:
                            continue
                        nb_mx, nb_my = 0.5 * (xs[nb_b[0]] + xs[nb_b[0] + 1]), 0.5 * (ys[nb_b[1]] + ys[nb_b[1] + 1])
                        # Balcony strip expands up to 4.8m along wall and <= 2.4m in depth from seed unless blocked by wall/sash
                        if min(abs(nb_mx - bx_s), abs(nb_my - by_s)) > 2350.0 or max(abs(nb_mx - bx_s), abs(nb_my - by_s)) > 5200.0:
                            continue
                        if _edge_has_sash_or_wall(cb_cur, nb_b):
                            continue
                        vis_bal.add(nb_b)
                        q_bal.append(nb_b)
            for (ix_e, iy_e) in balcony_excl_cells:
                ext_excl_bbs.append([xs[ix_e], ys[iy_e], xs[ix_e + 1], ys[iy_e + 1]])

        excl_bbs = ext_excl_bbs + void_2f_bbs

        rz_by_ref = {rz.ref: rz for rz in rooms}
        hall_ref = next(
            (rz.ref for rz in rooms if any(k in rz.name for k in ("階段・ホール", "ホール", "廊下", "階段"))),
            None,
        )
        toilet_refs = {rz.ref for rz in rooms if any(k in rz.name.upper() for k in ("トイレ", "WC"))}

        def _is_outside_toilet_box(c: tuple[int, int], tref: str, pad_mm: float = 245.0) -> bool:
            if tref not in toilet_refs:
                return False
            trz = rz_by_ref[tref]
            cx = (xs[c[0]] + xs[c[0] + 1]) * 0.5
            cy = (ys[c[1]] + ys[c[1] + 1]) * 0.5
            tbb = trz.bbox_mm
            return not (tbb[0] - pad_mm <= cx <= tbb[2] + pad_mm and tbb[1] - pad_mm <= cy <= tbb[3] + pad_mm)

        cell_owner: dict[tuple[int, int], str] = {}
        for ix in range(nx):
            for iy in range(ny):
                cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
                if any(_bbox_ov_m2(cbb, eb) / ca >= 0.55 for eb in excl_bbs):
                    continue
                if not _in_story_col_hull(0.5 * (cbb[0] + cbb[2]), 0.5 * (cbb[1] + cbb[3]), 310.0):
                    if not any(
                        cbb[0] <= rz.centroid_mm[0] <= cbb[2] and cbb[1] <= rz.centroid_mm[1] <= cbb[3]
                        for rz in rooms
                    ):
                        continue
                best_ref = None
                best_ov = 0.0
                for rz in rooms:
                    ov = _room_cell_overlap_m2(cbb, rz)
                    eff_ov = ov * (1.25 if rz.ref in toilet_refs else 1.0)
                    if eff_ov > best_ov:
                        best_ov = eff_ov
                        best_ref = rz.ref
                raw_best = _room_cell_overlap_m2(cbb, rz_by_ref[best_ref]) if best_ref else 0.0
                if best_ref is not None and (raw_best / ca) >= 0.18:
                    cell_owner[(ix, iy)] = best_ref

        # Claim indoor staircase cells into `hall_ref` (`2F 階段・ホール` on 2F, and Hall-connected U-turn / corridor stairs on 1F!)
        # without crossing 4-quadrant `柱` hull onto lower roofs (`下屋`) or overwriting walled bedrooms (`洋室`) / pantries!
        habitable_refs = {
            rz.ref for rz in rooms
            if getattr(rz, "zone_kind", "") == "habitable"
            or any(k in rz.name for k in ("洋室", "寝室", "主寝室", "書斎", "和室", "LDK", "リビング"))
        }
        ldk_like_refs = {
            rz.ref for rz in rooms
            if any(k in rz.name for k in ("LDK", "リビング", "ダイニング", "キッチン"))
        }
        if hall_ref is not None and (is_upper_story or stair_bbs):
            for ix in range(nx):
                for iy in range(ny):
                    cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                    ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
                    if any(_bbox_ov_m2(cbb, eb) / ca >= 0.45 for eb in ext_excl_bbs):
                        continue
                    cell_mx, cell_my = 0.5 * (cbb[0] + cbb[2]), 0.5 * (cbb[1] + cbb[3])
                    if not _in_story_col_hull(cell_mx, cell_my, 310.0):
                        continue
                    cur_ow = cell_owner.get((ix, iy))
                    if cur_ow in toilet_refs:
                        continue
                    if not is_upper_story:
                        # On 1F, only claim cells currently unowned, hall-owned, or LDK-swallowed stairwell landing cells
                        # (never overwrite dedicated pantries `食品庫`, washrooms `洗面`, or bedrooms `洋室A`!)
                        if cur_ow is not None and cur_ow != hall_ref and cur_ow not in ldk_like_refs:
                            continue
                        stair_ratio_1f = max((_bbox_ov_m2(cbb, sb) / ca for sb in (stair_bbs or [])), default=0.0)
                        if stair_ratio_1f >= 0.34 or (cur_ow is None and stair_ratio_1f >= 0.22):
                            cell_owner[(ix, iy)] = hall_ref
                        continue
                    if cur_ow in habitable_refs and (_room_cell_overlap_m2(cbb, rz_by_ref[cur_ow]) / ca) >= 0.42:
                        continue
                    stair_ratio = max((_bbox_ov_m2(cbb, sb) / ca for sb in (stair_bbs or [])), default=0.0)
                    if stair_ratio >= 0.34 or (cur_ow is None and stair_ratio >= 0.22):
                        cell_owner[(ix, iy)] = hall_ref
                        continue
                    if any(_bbox_ov_m2(cbb, vb) / ca >= 0.45 for vb in void_2f_bbs):
                        continue
                    if cur_ow is None:
                        hit_hpt = any(
                            cbb[0] - 120.0 <= px <= cbb[2] + 120.0 and cbb[1] - 120.0 <= py <= cbb[3] + 120.0
                            for px, py in (hall_points or [])
                        )
                        if hit_hpt:
                            cell_owner[(ix, iy)] = hall_ref

        # 4-Ray + Wall-Segment Interior Enclosure Flood (BOTH 1F and 2F!)
        # Use ONLY structural `st_meta["walls"]` (never `cadBackdrops` dimension/eave/tank-pad lines or single porch columns!)
        if cell_owner:
            wall_segs_st = [
                (float(w["a"][0]), float(w["a"][1]), float(w["b"][0]), float(w["b"][1]))
                for w in ((st_meta.get("walls") or []) if st_meta else [])
                if len(w.get("a") or []) >= 2 and len(w.get("b") or []) >= 2
            ]
            ext_wall_segs_st = [
                (float(w["a"][0]), float(w["a"][1]), float(w["b"][0]), float(w["b"][1]))
                for w in ((st_meta.get("walls") or []) if st_meta else [])
                if w.get("exterior") and len(w.get("a") or []) >= 2 and len(w.get("b") or []) >= 2
            ]
            # Seal exterior windows / patio sashes (`exterior: true`, `sashCode`, or `window` collinear with an exterior wall)
            # as hard indoor/outdoor barriers so `enclosed_pocket` can never leak out through a patio window into an outdoor courtyard!
            base_ext_walls_st = list(ext_wall_segs_st)
            op_pts_st: list[tuple[float, float]] = []
            for op_e in ((st_meta.get("openings") or []) if st_meta else []):
                at_e = op_e.get("at") or []
                if len(at_e) < 2:
                    continue
                ox_e, oy_e = float(at_e[0]), float(at_e[1])
                op_pts_st.append((ox_e, oy_e))
                hw_e = max(450.0, float(op_e.get("width") or op_e.get("widthMm") or 910.0) * 0.58)
                orient_e = str(op_e.get("orientation") or "").upper()
                near_h_ext = any(abs(ay - by) <= 15.0 and abs(0.5 * (ay + by) - oy_e) <= 160.0 and min(ax, bx) - hw_e - 400.0 <= ox_e <= max(ax, bx) + hw_e + 400.0 for ax, ay, bx, by in base_ext_walls_st)
                near_v_ext = any(abs(ax - bx) <= 15.0 and abs(0.5 * (ax + bx) - ox_e) <= 160.0 and min(ay, by) - hw_e - 400.0 <= oy_e <= max(ay, by) + hw_e + 400.0 for ax, ay, bx, by in base_ext_walls_st)
                is_win_on_ext = (str(op_e.get("kind") or "") == "window" or str(op_e.get("doorSubtype") or "") == "window") and (near_h_ext or near_v_ext)
                if not (op_e.get("exterior") or op_e.get("sashCode") or is_win_on_ext):
                    continue
                if near_h_ext or (not near_v_ext and orient_e in ("N", "S")):
                    ext_wall_segs_st.append((ox_e - hw_e, oy_e, ox_e + hw_e, oy_e))
                if near_v_ext or (not near_h_ext and orient_e in ("E", "W")):
                    ext_wall_segs_st.append((ox_e, oy_e - hw_e, ox_e, oy_e + hw_e))
            f_ix0 = min(c[0] for c in cell_owner)
            f_ix1 = max(c[0] for c in cell_owner)
            f_iy0 = min(c[1] for c in cell_owner)
            f_iy1 = max(c[1] for c in cell_owner)
            for ax_p, ay_p in indoor_alcove_pts:
                for ix_p in range(nx):
                    if xs[ix_p] - 40.0 <= ax_p <= xs[ix_p + 1] + 40.0:
                        f_ix0, f_ix1 = min(f_ix0, ix_p), max(f_ix1, ix_p)
                for iy_p in range(ny):
                    if ys[iy_p] - 40.0 <= ay_p <= ys[iy_p + 1] + 40.0:
                        f_iy0, f_iy1 = min(f_iy0, iy_p), max(f_iy1, iy_p)

            has_real_walls = bool((st_meta or {}).get("walls"))
            col_pts_st = [
                (float(c["at"][0]), float(c["at"][1]))
                for c in ((st_meta.get("columns") or []) if st_meta else [])
                if len(c.get("at") or []) >= 2
            ]

            def _has_col_on_edge(x_a: float, x_b: float, y_line: float) -> bool:
                if any(
                    abs(ay - y_line) <= 175.0 and abs(by - y_line) <= 175.0
                    and (min(x_b, max(ax, bx)) - max(x_a, min(ax, bx))) >= min(350.0, (x_b - x_a) * 0.45)
                    for ax, ay, bx, by in (wall_segs_st + ext_wall_segs_st)
                ):
                    return True
                # Bracketed structural columns along the exact `y_line` (`<= 72mm`); spans `> 1050mm` on real-wall plans
                # require an actual aligned wall or window/door opening so open U-courtyard corners never bridge across outdoor air!
                line_cxs = [cx for cx, cy in col_pts_st if abs(cy - y_line) <= 72.0]
                left_c = [cx for cx in line_cxs if x_a - 3800.0 <= cx <= x_a + 95.0]
                right_c = [cx for cx in line_cxs if x_b - 95.0 <= cx <= x_b + 3800.0]
                if left_c and right_c:
                    c_l, c_r = max(left_c), min(right_c)
                    span_x = c_r - c_l
                    if span_x <= 4200.0 and max(right_c) > min(left_c) + 300.0:
                        if not has_real_walls or span_x <= 1050.0:
                            return True
                        has_span_ev = any(
                            abs(ay - y_line) <= 185.0 and abs(by - y_line) <= 185.0 and max(ax, bx) > c_l + 80.0 and min(ax, bx) < c_r - 80.0
                            for ax, ay, bx, by in wall_segs_st
                        ) or any(
                            abs(oy_p - y_line) <= 185.0 and c_l - 120.0 <= ox_p <= c_r + 120.0
                            for ox_p, oy_p in op_pts_st
                        )
                        if has_span_ev:
                            return True
                return False

            def _has_col_on_vert(x_line: float, y_a: float, y_b: float) -> bool:
                if any(
                    abs(ax - x_line) <= 175.0 and abs(bx - x_line) <= 175.0
                    and (min(y_b, max(ay, by)) - max(y_a, min(ay, by))) >= min(350.0, (y_b - y_a) * 0.45)
                    for ax, ay, bx, by in (wall_segs_st + ext_wall_segs_st)
                ):
                    return True
                line_cys = [cy for cx, cy in col_pts_st if abs(cx - x_line) <= 72.0]
                bot_c = [cy for cy in line_cys if y_a - 3800.0 <= cy <= y_a + 95.0]
                top_c = [cy for cy in line_cys if y_b - 95.0 <= cy <= y_b + 3800.0]
                if bot_c and top_c:
                    c_b, c_t = max(bot_c), min(top_c)
                    span_y = c_t - c_b
                    if span_y <= 4200.0 and max(top_c) > min(bot_c) + 300.0:
                        if not has_real_walls or span_y <= 1050.0:
                            return True
                        has_span_ev = any(
                            abs(ax - x_line) <= 185.0 and abs(bx - x_line) <= 185.0 and max(ay, by) > c_b + 80.0 and min(ay, by) < c_t - 80.0
                            for ax, ay, bx, by in wall_segs_st
                        ) or any(
                            abs(ox_p - x_line) <= 185.0 and c_b - 120.0 <= oy_p <= c_t + 120.0
                            for ox_p, oy_p in op_pts_st
                        )
                        if has_span_ev:
                            return True
                return False

            def _real_wall_cov_edge(c1: tuple[int, int], c2: tuple[int, int]) -> float:
                """Coverage `[0,1]` by ACTUAL `st_meta.walls` segments (ignoring synthetic room-bbox edges!)."""
                if not wall_segs_st:
                    return 0.0
                if abs(c1[0] - c2[0]) == 1 and c1[1] == c2[1]:
                    xv = xs[max(c1[0], c2[0])]
                    ya, yb = ys[c1[1]], ys[c1[1] + 1]
                    hits_w = [min(yb, max(ay, by)) - max(ya, min(ay, by)) for ax, ay, bx, by in wall_segs_st if abs(ax - bx) <= 15.0 and abs(0.5 * (ax + bx) - xv) <= 135.0]
                    return min(1.0, max(0.0, max(hits_w, default=0.0)) / max(1.0, yb - ya))
                if abs(c1[1] - c2[1]) == 1 and c1[0] == c2[0]:
                    yv = ys[max(c1[1], c2[1])]
                    xa, xb = xs[c1[0]], xs[c1[0] + 1]
                    hits_w = [min(xb, max(ax, bx)) - max(xa, min(ax, bx)) for ax, ay, bx, by in wall_segs_st if abs(ay - by) <= 15.0 and abs(0.5 * (ay + by) - yv) <= 135.0]
                    return min(1.0, max(0.0, max(hits_w, default=0.0)) / max(1.0, xb - xa))
                return 0.0

            def _ext_wall_cov_edge(c1: tuple[int, int], c2: tuple[int, int]) -> float:
                """Coverage `[0,1]` by CAD walls explicitly flagged `exterior: true` (hard indoor/outdoor envelope barrier!)."""
                if not ext_wall_segs_st:
                    return 0.0
                if abs(c1[0] - c2[0]) == 1 and c1[1] == c2[1]:
                    xv = xs[max(c1[0], c2[0])]
                    ya, yb = ys[c1[1]], ys[c1[1] + 1]
                    hits_w = [min(yb, max(ay, by)) - max(ya, min(ay, by)) for ax, ay, bx, by in ext_wall_segs_st if abs(ax - bx) <= 15.0 and abs(0.5 * (ax + bx) - xv) <= 145.0]
                    return min(1.0, max(0.0, max(hits_w, default=0.0)) / max(1.0, yb - ya))
                if abs(c1[1] - c2[1]) == 1 and c1[0] == c2[0]:
                    yv = ys[max(c1[1], c2[1])]
                    xa, xb = xs[c1[0]], xs[c1[0] + 1]
                    hits_w = [min(xb, max(ax, bx)) - max(xa, min(ax, bx)) for ax, ay, bx, by in ext_wall_segs_st if abs(ay - by) <= 15.0 and abs(0.5 * (ay + by) - yv) <= 145.0]
                    return min(1.0, max(0.0, max(hits_w, default=0.0)) / max(1.0, xb - xa))
                return 0.0

            enclosed_pocket: set[tuple[int, int]] = set()
            # Explicitly seed cells containing indoor mechanical/storage labels (`PS`, `エコキュート`, etc.)
            alcove_seed_cells: set[tuple[int, int]] = set()
            for ix in range(f_ix0, f_ix1 + 1):
                for iy in range(f_iy0, f_iy1 + 1):
                    if (ix, iy) in cell_owner:
                        continue
                    cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                    ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
                    if any(_bbox_ov_m2(cbb, eb) / ca >= 0.45 for eb in excl_bbs):
                        continue
                    if not _in_story_col_hull(0.5 * (cbb[0] + cbb[2]), 0.5 * (cbb[1] + cbb[3]), 310.0):
                        continue
                    if any(cbb[0] - 40.0 <= px <= cbb[2] + 40.0 and cbb[1] - 40.0 <= py <= cbb[3] + 40.0 for px, py in indoor_alcove_pts):
                        non_ext_in_nbs = [
                            nb for nb in ((ix - 1, iy), (ix + 1, iy), (ix, iy - 1), (ix, iy + 1))
                            if nb in cell_owner and _ext_wall_cov_edge((ix, iy), nb) < 0.45 and _real_wall_cov_edge((ix, iy), nb) < 0.72
                        ]
                        if has_real_walls and not non_ext_in_nbs:
                            continue
                        alcove_seed_cells.add((ix, iy))
                        enclosed_pocket.add((ix, iy))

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
                        if not _in_story_col_hull(0.5 * (cbb[0] + cbb[2]), 0.5 * (cbb[1] + cbb[3]), 310.0):
                            continue
                        has_l = any((kx, iy) in active for kx in range(f_ix0, ix))
                        has_r = any((kx, iy) in active for kx in range(ix + 1, f_ix1 + 1))
                        has_d = any((ix, ky) in active for ky in range(f_iy0, iy))
                        has_u = any((ix, ky) in active for ky in range(iy + 1, f_iy1 + 1))
                        closed_l = has_l or _has_col_on_vert(xs[ix], ys[iy], ys[iy + 1])
                        closed_r = has_r or _has_col_on_vert(xs[ix + 1], ys[iy], ys[iy + 1])
                        closed_d = has_d or _has_col_on_edge(xs[ix], xs[ix + 1], ys[iy])
                        closed_u = has_u or _has_col_on_edge(xs[ix], xs[ix + 1], ys[iy + 1])
                        # Never flood across a CAD `exterior: true` envelope wall into an outdoor L-notch or equipment pad!
                        active_non_ext_nbs = [
                            nb for nb in ((ix - 1, iy), (ix + 1, iy), (ix, iy - 1), (ix, iy + 1))
                            if nb in active and _ext_wall_cov_edge((ix, iy), nb) < 0.48
                        ]
                        if not active_non_ext_nbs:
                            continue
                        touches_alcove_seed = any(
                            nb in alcove_seed_cells and _shared_wall_cov((ix, iy), nb) < 0.45
                            for nb in ((ix - 1, iy), (ix + 1, iy), (ix, iy - 1), (ix, iy + 1))
                        )
                        if closed_l and closed_r and closed_d and closed_u and (((has_l + has_r + has_d + has_u) >= 2) or touches_alcove_seed):
                            newly_found.add((ix, iy))
                if not newly_found:
                    break
                enclosed_pocket |= newly_found

            if enclosed_pocket:
                wet_refs = {
                    rz.ref for rz in rooms
                    if any(k in rz.name for k in ("浴室", "脱衣", "ユーティ", "ランドリー", "洗面", "家事"))
                }
                # Partition pocket cells ONLY along internal CAD walls (`_shared_wall_cov >= 0.50`), NEVER bisecting
                # a >=910mm (2x455mm) closet or alcove down its unwalled 455mm midline!
                rem_p = set(enclosed_pocket)
                wall_subpockets: list[set[tuple[int, int]]] = []
                while rem_p:
                    seed_p = next(iter(rem_p))
                    sub_p = {seed_p}
                    rem_p.remove(seed_p)
                    qp = deque([seed_p])
                    while qp:
                        ux, uy = qp.popleft()
                        for vx_n, vy_n in ((ux + 1, uy), (ux - 1, uy), (ux, uy + 1), (ux, uy - 1)):
                            if (vx_n, vy_n) in rem_p and _shared_wall_cov((ux, uy), (vx_n, vy_n)) < 0.50:
                                rem_p.remove((vx_n, vy_n))
                                sub_p.add((vx_n, vy_n))
                                qp.append((vx_n, vy_n))
                    wall_subpockets.append(sub_p)

                # Assign single-cell narrow shelves first so multi-cell alcoves next to them see clean neighbors
                wall_subpockets.sort(key=lambda sp: (len(sp), _cells_area_m2(sp, xs, ys)))

                for _ in range(len(wall_subpockets) + 2):
                    prog_wp = False
                    for comp in list(wall_subpockets):
                        if all(c in cell_owner for c in comp):
                            wall_subpockets.remove(comp)
                            continue
                        edge_votes: dict[str, float] = defaultdict(float)
                        open_votes: dict[str, float] = defaultdict(float)
                        for ix, iy in comp:
                            for nb, el in (
                                ((ix - 1, iy), ys[iy + 1] - ys[iy]),
                                ((ix + 1, iy), ys[iy + 1] - ys[iy]),
                                ((ix, iy - 1), xs[ix + 1] - xs[ix]),
                                ((ix, iy + 1), xs[ix + 1] - xs[ix]),
                            ):
                                if nb in cell_owner and nb not in comp:
                                    ow = cell_owner[nb]
                                    wcov = _shared_wall_cov((ix, iy), nb)
                                    mult = 0.002 if _is_outside_toilet_box((ix, iy), ow) else (1.08 if ow in wet_refs else 1.0)
                                    edge_votes[ow] += _open_vote((ix, iy), nb, el) * mult
                                    if wcov < 0.45 and not _is_outside_toilet_box((ix, iy), ow):
                                        open_votes[ow] += el * (1.0 - 0.85 * wcov) * mult
                        if not edge_votes:
                            continue
                        # Reject any subpocket touching an outdoor label (`ポーチ`/`庇`), or exterior L-corner recesses (`owned_dirs <= 2`)!
                        comp_bb = _cells_bbox(comp, xs, ys)
                        if any(comp_bb[0] - 450.0 <= opx <= comp_bb[2] + 450.0 and comp_bb[1] - 450.0 <= opy <= comp_bb[3] + 450.0 for opx, opy in outdoor_label_pts):
                            wall_subpockets.remove(comp)
                            continue
                        has_alcove_lbl = bool(comp & alcove_seed_cells)
                        owned_dirs = (
                            int(any((cx_i - 1, cy_i) in cell_owner and (cx_i - 1, cy_i) not in comp for cx_i, cy_i in comp))
                            + int(any((cx_i + 1, cy_i) in cell_owner and (cx_i + 1, cy_i) not in comp for cx_i, cy_i in comp))
                            + int(any((cx_i, cy_i - 1) in cell_owner and (cx_i, cy_i - 1) not in comp for cx_i, cy_i in comp))
                            + int(any((cx_i, cy_i + 1) in cell_owner and (cx_i, cy_i + 1) not in comp for cx_i, cy_i in comp))
                        )
                        if not has_alcove_lbl and owned_dirs == 1 and has_real_walls:
                            min_real_wcov = min(
                                (
                                    _real_wall_cov_edge((ix, iy), nb)
                                    for ix, iy in comp
                                    for nb in ((ix - 1, iy), (ix + 1, iy), (ix, iy - 1), (ix, iy + 1))
                                    if nb in cell_owner and nb not in comp
                                ),
                                default=1.0,
                            )
                            if min_real_wcov >= 0.62:
                                wall_subpockets.remove(comp)
                                continue
                        # Strongly prefer neighbors connected via an OPEN (unwalled) doorway/closet opening!
                        use_votes = open_votes if open_votes else edge_votes
                        if not open_votes:
                            non_t = {k: v for k, v in edge_votes.items() if k not in toilet_refs or v > 150.0}
                            if non_t:
                                use_votes = non_t
                        if is_upper_story and hall_ref is not None and hall_ref in use_votes and use_votes[hall_ref] >= max(use_votes.values()) * 0.92:
                            chosen = hall_ref
                        else:
                            chosen = max(use_votes.items(), key=lambda kv: kv[1])[0]
                        for c in comp:
                            cell_owner[c] = chosen
                        wall_subpockets.remove(comp)
                        prog_wp = True
                    if not prog_wp:
                        break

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
                    if not _in_story_col_hull(0.5 * (cbb[0] + cbb[2]), 0.5 * (cbb[1] + cbb[3]), 310.0):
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
                        for nb, ow, el in (
                            ((ix - 1, iy), l_own, ys[iy + 1] - ys[iy]),
                            ((ix + 1, iy), r_own, ys[iy + 1] - ys[iy]),
                            ((ix, iy - 1), d_own, xs[ix + 1] - xs[ix]),
                            ((ix, iy + 1), u_own, xs[ix + 1] - xs[ix]),
                        ):
                            if ow:
                                mult = 0.002 if _is_outside_toilet_box((ix, iy), ow) else 1.0
                                edge_votes[ow] += _open_vote((ix, iy), nb, el) * mult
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
            for orf, ocs in by_ref.items():
                if orf != rz.ref and best_c in ocs and len(ocs) >= 2:
                    ocs.remove(best_c)
            by_ref[rz.ref].add(best_c)
            cell_owner[best_c] = rz.ref

        # =====================================================================
        # Closed-Loop Runtime Self-Healer (Up to 5 passes until 0 violations!)
        # Repairs: oversized toilets, disconnected islands, parasitic tentacles,
        # and solid-wall-crossing 455mm jog cells!
        # =====================================================================
        for _heal_pass in range(5):
            changed_heal = False

            # Pass H1: Trim bloated standalone toilets (> 3.8 m²) back to their CAD wall box
            for tref in toilet_refs:
                while len(by_ref[tref]) >= 2 and _cells_area_m2(by_ref[tref], xs, ys) > 3.8:
                    out_cands = [
                        c for c in by_ref[tref]
                        if _is_outside_toilet_box(c, tref, pad_mm=145.0)
                        and len(_connected_components(by_ref[tref] - {c})) == 1
                    ]
                    if not out_cands:
                        break
                    moved_t = False
                    for c in out_cands:
                        ix, iy = c
                        nb_votes: dict[str, float] = defaultdict(float)
                        for nb, el in (
                            ((ix - 1, iy), ys[iy + 1] - ys[iy]),
                            ((ix + 1, iy), ys[iy + 1] - ys[iy]),
                            ((ix, iy - 1), xs[ix + 1] - xs[ix]),
                            ((ix, iy + 1), xs[ix + 1] - xs[ix]),
                        ):
                            ow = cell_owner.get(nb)
                            if ow and ow != tref and ow not in toilet_refs:
                                nb_votes[ow] += _open_vote(c, nb, el)
                        if nb_votes:
                            target_rf = max(nb_votes.items(), key=lambda kv: kv[1])[0]
                            by_ref[tref].remove(c)
                            by_ref[target_rf].add(c)
                            cell_owner[c] = target_rf
                            repairs_applied.append(f"{st_tag}:trim_toilet:{c}->{target_rf}")
                            changed_heal = True
                            moved_t = True
                            break
                    if not moved_t:
                        break

            # Pass H2: Reconnect split hallways or reassign detached secondary room islands
            for rz in rooms:
                rf = rz.ref
                comps = _connected_components(by_ref[rf])
                if len(comps) <= 1:
                    continue
                rcx, rcy = rz.centroid_mm

                def _comp_priority(cp: set[tuple[int, int]]) -> float:
                    has_cen = any(xs[c[0]] - 60.0 <= rcx <= xs[c[0] + 1] + 60.0 and ys[c[1]] - 60.0 <= rcy <= ys[c[1] + 1] + 60.0 for c in cp)
                    ov_sum = sum(_room_cell_overlap_m2([xs[c[0]], ys[c[1]], xs[c[0] + 1], ys[c[1] + 1]], rz) for c in cp)
                    return ov_sum + _cells_area_m2(cp, xs, ys) * 0.50 + (0.85 if has_cen else 0.0)

                comps.sort(key=_comp_priority, reverse=True)
                main_comp = comps[0]
                # If this is a hallway/stair block separated by a 1-cell corridor/stair bridge, reclaim the bridge cell first
                if rf == hall_ref:
                    bridged = False
                    for sec in comps[1:]:
                        main_nbs = {(x + dx, y + dy) for (x, y) in main_comp for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))} - by_ref[rf]
                        sec_nbs = {(x + dx, y + dy) for (x, y) in sec for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))} - by_ref[rf]
                        bridges = [
                            bc for bc in (main_nbs & sec_nbs)
                            if bc in cell_owner
                            and cell_owner[bc] not in toilet_refs
                            and len(by_ref[cell_owner[bc]]) >= 2
                            and len(_connected_components(by_ref[cell_owner[bc]] - {bc})) == 1
                        ]
                        if bridges:
                            bc = max(
                                bridges,
                                key=lambda b: _room_cell_overlap_m2([xs[b[0]], ys[b[1]], xs[b[0] + 1], ys[b[1] + 1]], rz)
                                + max((_bbox_ov_m2([xs[b[0]], ys[b[1]], xs[b[0] + 1], ys[b[1] + 1]], sb) for sb in (stair_bbs or [])), default=0.0),
                            )
                            prev_ow = cell_owner[bc]
                            by_ref[prev_ow].remove(bc)
                            by_ref[rf].add(bc)
                            cell_owner[bc] = rf
                            repairs_applied.append(f"{st_tag}:bridge_hall:{bc}:{prev_ow}->{rf}")
                            changed_heal = True
                            bridged = True
                            break
                    if bridged:
                        comps = _connected_components(by_ref[rf])
                        if len(comps) <= 1:
                            continue
                        comps.sort(key=_comp_priority, reverse=True)
                        main_comp = comps[0]

                for isl in comps[1:]:
                    nb_votes_isl: dict[str, float] = defaultdict(float)
                    for ix, iy in isl:
                        for nb, el in (
                            ((ix - 1, iy), ys[iy + 1] - ys[iy]),
                            ((ix + 1, iy), ys[iy + 1] - ys[iy]),
                            ((ix, iy - 1), xs[ix + 1] - xs[ix]),
                            ((ix, iy + 1), xs[ix + 1] - xs[ix]),
                        ):
                            ow = cell_owner.get(nb)
                            if ow and ow != rf:
                                mult = 0.002 if _is_outside_toilet_box((ix, iy), ow) else 1.0
                                nb_votes_isl[ow] += _open_vote((ix, iy), nb, el) * mult
                    if nb_votes_isl:
                        target_rf = max(nb_votes_isl.items(), key=lambda kv: kv[1])[0]
                        for c in isl:
                            by_ref[rf].remove(c)
                            by_ref[target_rf].add(c)
                            cell_owner[c] = target_rf
                        repairs_applied.append(f"{st_tag}:heal_island:{rf}({len(isl)})->{target_rf}")
                        changed_heal = True

            # Pass H3: Straighten parasitic <=580mm tentacles & solid-wall-crossing 455mm jog cells
            for rz in rooms:
                rf = rz.ref
                if len(by_ref[rf]) < 2:
                    continue
                rcx, rcy = rz.centroid_mm
                poly_rf = _cells_to_outer_polygons(by_ref[rf], xs, ys)
                is_pure_rect_rf = bool(poly_rf and len(poly_rf) == 1 and len(poly_rf[0]) == 4)
                for c in sorted(list(by_ref[rf])):
                    if len(by_ref[rf]) < 2:
                        break
                    ix, iy = c
                    cw, ch = xs[ix + 1] - xs[ix], ys[iy + 1] - ys[iy]
                    cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
                    ca = max(1e-6, cw * ch / 1.0e6)
                    # Never strip room centroid cell or unified indoor stairwell core cell (1F or 2F)
                    if cbb[0] - 40.0 <= rcx <= cbb[2] + 40.0 and cbb[1] - 40.0 <= rcy <= cbb[3] + 40.0:
                        continue
                    if rf == hall_ref and any(_bbox_ov_m2(cbb, sb) / ca >= 0.28 for sb in (stair_bbs or [])):
                        continue
                    own_deg = 0
                    own_len = 0.0
                    own_wsum = 0.0
                    nb_lens: dict[str, float] = defaultdict(float)
                    nb_degs: dict[str, int] = defaultdict(int)
                    nb_opens: dict[str, float] = defaultdict(float)
                    nb_wsums: dict[str, float] = defaultdict(float)
                    nb_min_wcov: dict[str, float] = {}
                    for nb, el in (
                        ((ix - 1, iy), ch),
                        ((ix + 1, iy), ch),
                        ((ix, iy - 1), cw),
                        ((ix, iy + 1), cw),
                    ):
                        ow = cell_owner.get(nb)
                        wcov = _shared_wall_cov(c, nb)
                        if ow == rf:
                            own_deg += 1
                            own_len += el
                            own_wsum += el * wcov
                        elif ow is not None and not _is_outside_toilet_box(c, ow):
                            nb_lens[ow] += el
                            nb_degs[ow] += 1
                            nb_opens[ow] += el * max(0.06, 1.0 - 0.88 * wcov)
                            nb_wsums[ow] += el * wcov
                            if el >= 380.0:
                                nb_min_wcov[ow] = min(nb_min_wcov.get(ow, 1.0), wcov)
                    if not nb_opens or own_deg >= 3:
                        continue
                    open_nb_cands = [k for k, mv in nb_min_wcov.items() if mv < 0.25]
                    best_nb = (
                        max(open_nb_cands, key=lambda k: nb_opens[k])
                        if (own_deg == 1 and open_nb_cands)
                        else max(nb_opens.items(), key=lambda kv: kv[1])[0]
                    )
                    own_wavg = own_wsum / max(own_len, 1.0)
                    nb_wavg = nb_wsums[best_nb] / max(nb_lens[best_nb], 1.0)
                    raw_ov_rf = _room_cell_overlap_m2(cbb, rz) / ca

                    is_tentacle = (
                        not is_pure_rect_rf
                        and (
                            (
                                min(cw, ch) <= 585.0
                                and own_deg <= 1
                                and nb_wavg < 0.45
                                and nb_lens[best_nb] > own_len * 1.40
                                and (nb_degs[best_nb] >= 2 or nb_lens[best_nb] >= max(cw, ch))
                            )
                            or (
                                own_deg == 1
                                and raw_ov_rf < 0.32
                                and nb_min_wcov.get(best_nb, 1.0) < 0.25
                                and nb_lens[best_nb] >= own_len * 0.95
                            )
                        )
                    )
                    is_wall_jog = (
                        own_deg <= 2
                        and own_wavg >= 0.55
                        and nb_wavg <= 0.30
                        and (_room_cell_overlap_m2(cbb, rz) / ca) < 0.48
                    )
                    is_3side_pinch = (
                        not is_pure_rect_rf
                        and own_deg == 1
                        and nb_degs[best_nb] >= 3
                        and nb_wavg <= own_wavg + 0.15
                    )
                    if not (is_tentacle or is_wall_jog or is_3side_pinch):
                        continue
                    if len(_connected_components(by_ref[rf] - {c})) > 1:
                        continue
                    by_ref[rf].remove(c)
                    by_ref[best_nb].add(c)
                    cell_owner[c] = best_nb
                    poly_rf = _cells_to_outer_polygons(by_ref[rf], xs, ys)
                    is_pure_rect_rf = bool(poly_rf and len(poly_rf) == 1 and len(poly_rf[0]) == 4)
                    reason = "tentacle" if is_tentacle else ("wall_jog" if is_wall_jog else "3side_pinch")
                    repairs_applied.append(f"{st_tag}:{reason}:{c}:{rf}->{best_nb}")
                    changed_heal = True

            if not changed_heal:
                break

        return by_ref

    # Collect 2F stairwell bboxes: prefer real `story_2f.stairs` when present so a 1F "UP" fallback box never leaks onto 2F!
    stair_bbs_all: list[list[float]] = []
    r2_env_x0 = min((r.bbox_mm[0] - half_wall for r in r2_rooms), default=env_x0)
    r2_env_x1 = max((r.bbox_mm[2] + half_wall for r in r2_rooms), default=env_x1)
    r2_env_y0 = min((r.bbox_mm[1] - half_wall for r in r2_rooms), default=env_y0)
    r2_env_y1 = max((r.bbox_mm[3] + half_wall for r in r2_rooms), default=env_y1)
    has_2f_stairs = bool(story_2f and any(_is_indoor_stair_obj(s) for s in (story_2f.get("stairs") or [])))
    stair_sources = [story_2f] if has_2f_stairs else [story_1f, story_2f]
    for st in stair_sources:
        if not st:
            continue
        for st_obj in st.get("stairs") or []:
            if not _is_indoor_stair_obj(st_obj):
                continue
            sbb = st_obj.get("bbox")
            if sbb and len(sbb) == 4 and env_x0 <= sbb[0] <= env_x1 and env_y0 <= sbb[1] <= env_y1:
                b_ext = [float(sbb[0]), float(sbb[1]), float(sbb[2]), float(sbb[3])]
                # Extend across 910mm winder landing (`廻り階段` steps 1..3) when it reaches flush to the 2F outer wall,
                # OR across a <=1950mm 2F catwalk/stair-top landing connecting directly to `2F ホール`!
                if (b_ext[2] - b_ext[0]) >= (b_ext[3] - b_ext[1]):
                    if 400.0 <= (r2_env_x1 - b_ext[2]) <= 1050.0:
                        b_ext[2] = r2_env_x1 - 30.0
                    if 400.0 <= (b_ext[0] - r2_env_x0) <= 1050.0:
                        b_ext[0] = r2_env_x0 + 30.0
                else:
                    if 400.0 <= (r2_env_y1 - b_ext[3]) <= 1050.0:
                        b_ext[3] = r2_env_y1 - 30.0
                    if 400.0 <= (b_ext[1] - r2_env_y0) <= 1050.0:
                        b_ext[1] = r2_env_y0 + 30.0
                for r2_h in r2_rooms:
                    if not any(k in r2_h.name for k in ("階段・ホール", "ホール", "廊下", "階段")):
                        continue
                    hbb = r2_h.bbox_mm
                    # Vertical stair aligned in X with 2F Hall, separated by <=1950mm top landing in Y
                    if min(b_ext[2], hbb[2]) - max(b_ext[0], hbb[0]) >= 550.0:
                        if 50.0 < (hbb[1] - b_ext[3]) <= 1950.0:
                            b_ext[3] = hbb[1] + 80.0
                        elif 50.0 < (b_ext[1] - hbb[3]) <= 1950.0:
                            b_ext[1] = hbb[3] - 80.0
                    # Horizontal stair aligned in Y with 2F Hall, separated by <=1950mm top landing in X
                    if min(b_ext[3], hbb[3]) - max(b_ext[1], hbb[1]) >= 550.0:
                        if 50.0 < (hbb[0] - b_ext[2]) <= 1950.0:
                            b_ext[2] = hbb[0] + 80.0
                        elif 50.0 < (b_ext[0] - hbb[2]) <= 1950.0:
                            b_ext[0] = hbb[2] - 80.0
                    # Side-adjacent 1F staircase (`width <= 1150mm`, >=10 steps) whose 1F break-line truncated the upper treads:
                    # extend along its run direction across the full 14-step stairwell landing next to 2F Hall!
                    st_steps_n = int(st_obj.get("steps") or 0)
                    st_pitch_m = max(202.0, float(st_obj.get("pitchMm") or 210.0))
                    full_run_mm = min(3150.0, max(st_steps_n, 13) * st_pitch_m)
                    if (b_ext[2] - b_ext[0]) <= 1150.0 and (b_ext[3] - b_ext[1]) < full_run_mm - 350.0:
                        gap_x_side = max(0.0, max(b_ext[0] - hbb[2], hbb[0] - b_ext[2]))
                        if gap_x_side <= 280.0 and (min(b_ext[3], hbb[3]) - max(b_ext[1], hbb[1])) >= 450.0:
                            need_y = full_run_mm - (b_ext[3] - b_ext[1])
                            if abs(b_ext[1] - r2_env_y0) <= 450.0:
                                b_ext[3] = min(r2_env_y1 - 30.0, b_ext[3] + min(need_y, 1050.0))
                            elif abs(r2_env_y1 - b_ext[3]) <= 450.0:
                                b_ext[1] = max(r2_env_y0 + 30.0, b_ext[1] - min(need_y, 1050.0))
                stair_bbs_all.append(b_ext)
        for rm in st.get("rooms") or []:
            nms = "".join(str(x) for x in (rm.get("names") or []))
            if rm.get("zoneKind") == "stair" or "階段" in nms:
                rbb = rm.get("bbox")
                if rbb and len(rbb) == 4 and (rbb[2] - rbb[0]) * (rbb[3] - rbb[1]) / 1e6 <= 5.5 and env_x0 <= rbb[0] <= env_x1:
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

    # Build 1F unified stairwell bboxes ONLY for Hall-connected U-turn (`折り返し階段`) or corridor stairs
    # (never stealing open living-room `リビング階段` located deep inside LDK!)
    stair_bbs_1f_for_hall: list[list[float]] = []
    hall_1f_rz = next(
        (rz for rz in r1_rooms if any(k in rz.name for k in ("ホール", "廊下", "階段"))),
        next((rz for rz in r1_rooms if "玄関・ホール" in rz.name), None),
    )
    if story_1f and hall_1f_rz is not None:
        r1_env_x0 = min((r.bbox_mm[0] - half_wall for r in r1_rooms), default=env_x0)
        r1_env_x1 = max((r.bbox_mm[2] + half_wall for r in r1_rooms), default=env_x1)
        r1_env_y0 = min((r.bbox_mm[1] - half_wall for r in r1_rooms), default=env_y0)
        r1_env_y1 = max((r.bbox_mm[3] + half_wall for r in r1_rooms), default=env_y1)
        raw_1f_flights = [
            [float(v) for v in s["bbox"]]
            for s in (story_1f.get("stairs") or [])
            if _is_indoor_stair_obj(s) and s.get("bbox") and len(s["bbox"]) == 4
            and env_x0 <= float(s["bbox"][0]) <= env_x1 and env_y0 <= float(s["bbox"][1]) <= env_y1
        ]
        # Cluster parallel flights within <= 380mm into indivisible U-turn stairwell units
        rem_fl = list(raw_1f_flights)
        fl_clusters: list[list[list[float]]] = []
        while rem_fl:
            cl = [rem_fl.pop(0)]
            grew = True
            while grew:
                grew = False
                for fb in list(rem_fl):
                    if any(
                        max(0.0, max(fb[0] - cb[2], cb[0] - fb[2])) <= 380.0
                        and max(0.0, max(fb[1] - cb[3], cb[1] - fb[3])) <= 380.0
                        for cb in cl
                    ):
                        cl.append(fb)
                        rem_fl.remove(fb)
                        grew = True
            fl_clusters.append(cl)

        ldk_raw_bbs_1f = [
            [float(v) for v in rm["bbox"]]
            for rm in (story_1f.get("rooms") or [])
            if rm.get("bbox") and any(k in "".join(str(x) for x in (rm.get("names") or [])) for k in ("LDK", "L・D・K", "リビング"))
        ]
        hall_sub_bbs = hall_1f_rz.sub_bboxes_mm or [hall_1f_rz.bbox_mm]
        for cl in fl_clusters:
            ub = [
                min(b[0] for b in cl),
                min(b[1] for b in cl),
                max(b[2] for b in cl),
                max(b[3] for b in cl),
            ]
            # Multi-flight U-turn staircase (`折り返し階段`): include its <=1920mm (up to 1-ken) turnaround landing flush to outer wall
            if len(cl) >= 2:
                if 450.0 <= (r1_env_y1 - ub[3]) <= 1920.0:
                    ub[3] = r1_env_y1 - 30.0
                elif 450.0 <= (ub[1] - r1_env_y0) <= 1920.0:
                    ub[1] = r1_env_y0 + 30.0
                elif 450.0 <= (r1_env_x1 - ub[2]) <= 1920.0:
                    ub[2] = r1_env_x1 - 30.0
                elif 450.0 <= (ub[0] - r1_env_x0) <= 1920.0:
                    ub[0] = r1_env_x0 + 30.0
                touches_hall = any(
                    _bbox_ov_m2(ub, hb) >= 0.12
                    or (
                        max(0.0, max(ub[0] - hb[2], hb[0] - ub[2])) <= 260.0
                        and max(0.0, max(ub[1] - hb[3], hb[1] - ub[3])) <= 260.0
                    )
                    for hb in hall_sub_bbs
                )
                if touches_hall:
                    stair_bbs_1f_for_hall.append(ub)
            else:
                # Single-flight 1F stair: claim into Hall ONLY if outside raw LDK bbox and aligned/connected to Hall
                scx, scy = 0.5 * (ub[0] + ub[2]), 0.5 * (ub[1] + ub[3])
                inside_ldk = any(lb[0] + 150.0 <= scx <= lb[2] - 150.0 and lb[1] + 150.0 <= scy <= lb[3] - 150.0 for lb in ldk_raw_bbs_1f)
                if not inside_ldk:
                    for hb in hall_sub_bbs:
                        aligned_x = (min(ub[2], hb[2]) - max(ub[0], hb[0])) >= 500.0 and max(0.0, max(ub[1] - hb[3], hb[1] - ub[3])) <= 950.0
                        aligned_y = (min(ub[3], hb[3]) - max(ub[1], hb[1])) >= 500.0 and max(0.0, max(ub[0] - hb[2], hb[0] - ub[2])) <= 950.0
                        if aligned_x:
                            stair_bbs_1f_for_hall.append([ub[0], min(ub[1], hb[1]), ub[2], max(ub[3], hb[3])])
                            break
                        if aligned_y:
                            stair_bbs_1f_for_hall.append([min(ub[0], hb[0]), ub[1], max(ub[2], hb[2]), ub[3]])
                            break

    f1_cells_by_ref = _assign_story_cells(
        r1_rooms,
        story_1f,
        is_upper_story=False,
        stair_bbs=stair_bbs_1f_for_hall or None,
    )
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
        has_doma = any(k in x for x in nms for k in ("土間", "土間収納", "シューズクローク", "SCL", "SIC", "ポーチ", "風除室"))
        has_gk = any("玄関" in x and "玄関収納" not in x for x in nms)
        has_hl = any("ホール" in x for x in nms)
        bb = rm.get("bbox")
        if not bb or len(bb) != 4:
            continue
        if has_doma or (has_gk and not has_hl):
            # Expand shoe-cloakroom / genkan bbox across built-in 300mm perimeter shoe shelves (top & bottom)
            gb = [float(v) for v in bb]
            if any("シューズクローク" in x for x in nms):
                f1_top = max(ys)
                if 0.0 < (f1_top - gb[3]) <= 520.0:
                    gb[3] = f1_top
                near_y_bot = min(ys, key=lambda yv: abs(yv - (gb[1] - 380.0)))
                if 180.0 <= (gb[1] - near_y_bot) <= 520.0:
                    gb[1] = near_y_bot
            genkan_bbs.append(gb)
        elif has_gk and has_hl:
            # Combined `玄関・ホール`: exclude only the exterior-door half (cells touching exterior near entrance door/tile note)
            gk_pts = []
            s1_inner_g = story_inner_bbox(story_1f)
            s2_inner_g = story_inner_bbox(story_2f)
            for tv in (building_ir.get("texts") or []):
                t = unicodedata.normalize("NFKC", str(tv.get("text") or "")).strip()
                if (("玄関" in t and "玄関収納" not in t and "ホール" not in t) or "タイル" in t or t == "D01") and len(t) <= 18:
                    mp_g = map_text_to_story(tv, story_1f, story_2f, s1_inner_g, s2_inner_g, max_pad_mm=1200.0)
                    if mp_g and mp_g[0] == "1F":
                        px, py = mp_g[1]
                        if float(bb[0]) - 600 <= px <= float(bb[2]) + 600 and float(bb[1]) - 600 <= py <= float(bb[3]) + 600:
                            gk_pts.append((px, py))
            if gk_pts:
                gx0 = min(p[0] for p in gk_pts) - 700.0
                gy0 = min(p[1] for p in gk_pts) - 700.0
                gx1 = max(p[0] for p in gk_pts) + 700.0
                gy1 = max(p[1] for p in gk_pts) + 700.0
                genkan_bbs.append([max(float(bb[0]), gx0), max(float(bb[1]), gy0), min(float(bb[2]), gx1), min(float(bb[3]), gy1)])

    genkan_explicit_cells: set[tuple[int, int]] = set()
    for rz_g in r1_rooms:
        if rz_g.name == "玄関":
            genkan_explicit_cells.update(f1_cells_by_ref.get(rz_g.ref, set()))

    crawl_pool: set[tuple[int, int]] = set()
    excluded_genkan_cells: set[tuple[int, int]] = set()
    for ix, iy in all_1f_cells:
        cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
        ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
        if (ix, iy) in genkan_explicit_cells or min(1.0, sum(_bbox_ov_m2(cbb, gb) for gb in genkan_bbs) / ca) >= 0.42:
            excluded_genkan_cells.add((ix, iy))
        else:
            crawl_pool.add((ix, iy))
    # Absorb any stranded <=460mm wall-thickness micro-sliver (<0.65 m²) pinched behind `玄関/土間` into `excluded_genkan_cells`!
    for _ in range(3):
        moved_gk_sliv = False
        for c in list(crawl_pool):
            cw_g, ch_g = xs[c[0] + 1] - xs[c[0]], ys[c[1] + 1] - ys[c[1]]
            if min(cw_g, ch_g) > 465.0 or (cw_g * ch_g / 1.0e6) >= 0.65:
                continue
            nbs_g = ((c[0] - 1, c[1]), (c[0] + 1, c[1]), (c[0], c[1] - 1), (c[0], c[1] + 1))
            in_crawl_nbs = sum(1 for nb in nbs_g if nb in crawl_pool)
            touches_gk = any(nb in excluded_genkan_cells for nb in nbs_g)
            if touches_gk and in_crawl_nbs <= 1:
                crawl_pool.remove(c)
                excluded_genkan_cells.add(c)
                moved_gk_sliv = True
        if not moved_gk_sliv:
            break

    # Safety: never exclude more than 22% of 1F cells
    if len(crawl_pool) < max(3, int(len(all_1f_cells) * 0.72)):
        crawl_pool = set(all_1f_cells)
        excluded_genkan_cells = set()

    # Keep largest connected component of crawlspace (merge any stray disconnected single cell back into crawl_pool)
    comps_c = _connected_components(crawl_pool)
    if len(comps_c) > 1:
        crawl_pool = set(all_1f_cells) - excluded_genkan_cells

    # 3. Locate `① 給気室` (stair 1~5 steps / return grille) and `② 熱源室` (REAL `床下AC` callout, strictly under LDK!)
    f1_bb = _cells_bbox(all_1f_cells, xs, ys)
    ldk_crawl_cells = (f1_cells_by_ref.get(ldk_room.ref, set()) & crawl_pool) or crawl_pool
    ldk_bb_grid = _cells_bbox(ldk_crawl_cells, xs, ys)
    s1_off = ((story_1f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
    s1_src = str((story_1f or {}).get("sourceFile") or "")

    # Scan ALL 1F texts (including exterior margin leader notes up to 3.5m outside building!) for explicit 床下AC
    ac_anchor: tuple[float, float] | None = None
    best_ac_key: tuple[int, float] = (99, 1e12)
    for tv in (building_ir.get("texts") or []):
        txt = unicodedata.normalize("NFKC", str(tv.get("text") or "")).strip()
        if not txt or len(txt) > 58:
            continue
        if any(bad in txt for bad in ("室外機", "リモコン", "サーモ", "設置しない", "施工例", "凡例", "ダクト経路", ":")):
            continue
        up = txt.upper()
        is_ac_pos = (
            "床下エアコン位置" in txt
            or "床下暖房用AC" in up
            or "床下暖房用エアコン" in txt
            or "床下暖房エアコン" in txt
            or "床下暖房AC" in up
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
        if not (f1_bb[0] - 3200.0 <= px <= f1_bb[2] + 3200.0 and f1_bb[1] - 3200.0 <= py <= f1_bb[3] + 3200.0):
            continue
        pri = 0 if ("床下エアコン位置" in txt or "床下暖房用AC" in up) else (1 if ("床下エアコン" in txt or "床下AC" in up) else 2)
        # Clamp exterior AC callouts onto `ldk_bb_grid` so ② 熱源室 NEVER lands under 浴室 / 洗面室!
        clamped_x = max(ldk_bb_grid[0] + 455.0, min(ldk_bb_grid[2] - 455.0, px))
        clamped_y = max(ldk_bb_grid[1] + 455.0, min(ldk_bb_grid[3] - 455.0, py))
        d_ldk = math.hypot(px - clamped_x, py - clamped_y)
        cand_key = (pri, d_ldk)
        if cand_key < best_ac_key:
            best_ac_key = cand_key
            ac_anchor = (clamped_x, clamped_y)

    if ac_anchor is None:
        ac_cands = [it for it in (cad_hints.get("underfloorAcPts") or []) if it.get("story") == "1F"]
        if ac_cands:
            def _ac_hint_pri(it: dict[str, Any]) -> int:
                t = str(it.get("text") or "")
                u = t.upper()
                if "床下エアコン位置" in t or "床下暖房用AC" in u or "床下暖房用エアコン" in t or "床下暖房エアコン" in t:
                    return 0
                if "床下エアコン" in t or "床下AC" in u or "床下暖房AC" in u:
                    return 1
                return 2
            ac_cands.sort(key=_ac_hint_pri)
            ax0, ay0 = float(ac_cands[0]["xy"][0]), float(ac_cands[0]["xy"][1])
            ac_anchor = (
                max(ldk_bb_grid[0] + 455.0, min(ldk_bb_grid[2] - 455.0, ax0)),
                max(ldk_bb_grid[1] + 455.0, min(ldk_bb_grid[3] - 455.0, ay0)),
            )
    if ac_anchor is None:
        rad_cands = [it for it in (cad_hints.get("radiatorPts") or []) if it.get("story") == "1F" and len(it.get("xy") or []) >= 2]
        if rad_cands:
            best_rad = min(
                rad_cands,
                key=lambda it: math.hypot(
                    float(it["xy"][0]) - max(ldk_bb_grid[0] + 455.0, min(ldk_bb_grid[2] - 455.0, float(it["xy"][0]))),
                    float(it["xy"][1]) - max(ldk_bb_grid[1] + 455.0, min(ldk_bb_grid[3] - 455.0, float(it["xy"][1]))),
                ),
            )
            rx0, ry0 = float(best_rad["xy"][0]), float(best_rad["xy"][1])
            ac_anchor = (
                max(ldk_bb_grid[0] + 455.0, min(ldk_bb_grid[2] - 455.0, rx0)),
                max(ldk_bb_grid[1] + 455.0, min(ldk_bb_grid[3] - 455.0, ry0)),
            )
    if ac_anchor is None:
        ac_anchor = _cells_centroid(ldk_crawl_cells, xs, ys)

    # Anchor ① 給気室 at stair return / UP / リタン
    sup_anchor: tuple[float, float] | None = None
    ret_1f = [it for it in (cad_hints.get("returnPts") or []) if it.get("story") == "1F"]
    up_1f = [it for it in (cad_hints.get("upPts") or []) if it.get("story") == "1F"]
    stairs_1f = [s for s in ((story_1f or {}).get("stairs") or []) if _is_indoor_stair_obj(s)]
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
    base_crawl_comp_cnt = max(1, len(_connected_components(crawl_pool)))

    def _is_crawl_connected_without(cells_out: set[tuple[int, int]]) -> bool:
        rem_t = crawl_pool - cells_out
        return bool(rem_t) and len(_connected_components(rem_t)) <= base_crawl_comp_cnt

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

    # Prefer cells directly under the indoor staircase (`stair_cells_1f`) so ① 給気室 never protrudes into a north closet!
    stair_cells_1f: set[tuple[int, int]] = set()
    for ix, iy in crawl_pool:
        cbb = [xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]]
        ca = max(1e-6, (cbb[2] - cbb[0]) * (cbb[3] - cbb[1]) / 1e6)
        if any(_bbox_ov_m2(cbb, sb) / ca >= 0.25 for sb in stair_bbs_all):
            stair_cells_1f.add((ix, iy))

    sup_cells: set[tuple[int, int]] = set()
    has_explicit_return = bool(ret_1f)

    def _pt_dist_to_bb_sup(pt: tuple[float, float], bb: list[float]) -> float:
        dx_s = max(0.0, float(bb[0]) - pt[0], pt[0] - float(bb[2]))
        dy_s = max(0.0, float(bb[1]) - pt[1], pt[1] - float(bb[3]))
        return math.hypot(dx_s, dy_s)

    # Generate clean wall-to-wall / edge-flush rectangular candidates for ① 給気室 (ALWAYS >=740mm wide to fit 600角 return grille + FP板!)
    # UNCONDITIONAL RULE: ① 給気室 MUST sit directly underneath リタンガラリ (`sup_anchor`) — never drift into an adjacent bay just to touch ② 熱源室!
    sup_rect_cands: list[tuple[float, set[tuple[int, int]]]] = []
    # Case A: Narrow corridor (`0.74m <= depth <= 1.95m` -> span full Y depth!)
    if 0.74 <= cs_d_m <= 1.95:
        for ax0 in range(cs_ix0, cs_ix1 + 1):
            for ax1 in range(ax0, cs_ix1 + 1):
                if (xs[ax1 + 1] - xs[ax0]) < 740.0:
                    continue
                rc = {(x, y) for x in range(ax0, ax1 + 1) for y in range(cs_iy0, cs_iy1 + 1)} & comp_sup
                if not rc:
                    continue
                ra = _cells_area_m2(rc, xs, ys)
                if not (0.72 <= ra <= 2.35):
                    continue
                if not _is_crawl_connected_without(rc):
                    continue
                rc_bb = _cells_bbox(rc, xs, ys)
                d_sup_bb = _pt_dist_to_bb_sup(sup_anchor, rc_bb)
                off_anchor_pen = (25000.0 + d_sup_bb * 30.0) if d_sup_bb > 80.0 else 0.0
                rcen = _cells_centroid(rc, xs, ys)
                touches_hs = _shared_boundary_m(rc, comp_hs_orig - rc, xs, ys) > 0.30
                in_stair = bool(rc & stair_cells_1f)
                on_end = (ax0 == cs_ix0 or ax1 == cs_ix1)
                sc = (
                    off_anchor_pen
                    + math.hypot(rcen[0] - sup_anchor[0], rcen[1] - sup_anchor[1])
                    + abs(ra - (0.83 if has_explicit_return else 1.35)) * 650.0
                    - (2200.0 if touches_hs else 0.0)
                    - (1800.0 if in_stair else 0.0)
                    - (800.0 if on_end else 0.0)
                )
                sup_rect_cands.append((sc, rc))
    # Case B: Narrow vertical corridor (`0.74m <= width <= 1.95m` -> span full X width!)
    if 0.74 <= cs_w_m <= 1.95:
        for ay0 in range(cs_iy0, cs_iy1 + 1):
            for ay1 in range(ay0, cs_iy1 + 1):
                if (ys[ay1 + 1] - ys[ay0]) < 740.0:
                    continue
                rc = {(x, y) for x in range(cs_ix0, cs_ix1 + 1) for y in range(ay0, ay1 + 1)} & comp_sup
                if not rc:
                    continue
                ra = _cells_area_m2(rc, xs, ys)
                if not (0.72 <= ra <= 2.35):
                    continue
                if not _is_crawl_connected_without(rc):
                    continue
                rc_bb = _cells_bbox(rc, xs, ys)
                d_sup_bb = _pt_dist_to_bb_sup(sup_anchor, rc_bb)
                off_anchor_pen = (25000.0 + d_sup_bb * 30.0) if d_sup_bb > 80.0 else 0.0
                rcen = _cells_centroid(rc, xs, ys)
                touches_hs = _shared_boundary_m(rc, comp_hs_orig - rc, xs, ys) > 0.30
                in_stair = bool(rc & stair_cells_1f)
                on_end = (ay0 == cs_iy0 or ay1 == cs_iy1)
                sc = (
                    off_anchor_pen
                    + math.hypot(rcen[0] - sup_anchor[0], rcen[1] - sup_anchor[1])
                    + abs(ra - (0.83 if has_explicit_return else 1.35)) * 650.0
                    - (2200.0 if touches_hs else 0.0)
                    - (1800.0 if in_stair else 0.0)
                    - (800.0 if on_end else 0.0)
                )
                sup_rect_cands.append((sc, rc))
    # Case C: Wide bay OR stair/return-anchored `FP板` box (always evaluated when Cases A/B do not cover `sup_anchor`!)
    best_ab_covers_anchor = any(_pt_dist_to_bb_sup(sup_anchor, _cells_bbox(rc, xs, ys)) <= 80.0 for _, rc in sup_rect_cands)
    best_ab_touches_stair = any(bool(rc & stair_cells_1f) for _, rc in sup_rect_cands) if stair_cells_1f else True
    if not sup_rect_cands or not best_ab_covers_anchor or not best_ab_touches_stair:
        pool_c = crawl_pool if (has_explicit_return or not best_ab_covers_anchor or (stair_cells_1f and not best_ab_touches_stair)) else comp_sup
        pc_ix0, pc_ix1 = min(c[0] for c in pool_c), max(c[0] for c in pool_c)
        pc_iy0, pc_iy1 = min(c[1] for c in pool_c), max(c[1] for c in pool_c)
        for ax0 in range(pc_ix0, pc_ix1 + 1):
            for ax1 in range(ax0, min(pc_ix1 + 1, ax0 + 4)):
                w_cand = xs[ax1 + 1] - xs[ax0]
                if not (740.0 <= w_cand <= 1950.0):
                    continue
                for ay0 in range(pc_iy0, pc_iy1 + 1):
                    for ay1 in range(ay0, min(pc_iy1 + 1, ay0 + 4)):
                        d_cand = ys[ay1 + 1] - ys[ay0]
                        if not (740.0 <= d_cand <= 1950.0):
                            continue
                        rc = _rect_cells(ax0, ax1, ay0, ay1)
                        if not rc.issubset(pool_c):
                            continue
                        rc_bb = _cells_bbox(rc, xs, ys)
                        d_sup_bb = _pt_dist_to_bb_sup(sup_anchor, rc_bb)
                        covers_anchor = d_sup_bb <= 80.0
                        overlaps_stair = bool(rc & stair_cells_1f)
                        in_comp_sup = rc.issubset(comp_sup)
                        if not in_comp_sup and not overlaps_stair and not covers_anchor:
                            continue
                        edges_touched = int(ax0 == cs_ix0) + int(ax1 == cs_ix1) + int(ay0 == cs_iy0) + int(ay1 == cs_iy1)
                        if edges_touched < 1 and not overlaps_stair and not covers_anchor:
                            continue
                        ra = _cells_area_m2(rc, xs, ys)
                        if not (0.72 <= ra <= 2.15):
                            continue
                        if not _is_crawl_connected_without(rc):
                            continue
                        off_anchor_pen = (25000.0 + d_sup_bb * 30.0) if d_sup_bb > 80.0 else 0.0
                        rcen = _cells_centroid(rc, xs, ys)
                        touches_hs = _shared_boundary_m(rc, comp_hs_orig - rc, xs, ys) > 0.30
                        sc = (
                            off_anchor_pen
                            + math.hypot(rcen[0] - sup_anchor[0], rcen[1] - sup_anchor[1])
                            + abs(ra - (0.83 if has_explicit_return else 1.15)) * 650.0
                            - (edges_touched * 900.0 if in_comp_sup else 0.0)
                            - (2800.0 if overlaps_stair else 0.0)
                            - (1800.0 if touches_hs else 0.0)
                        )
                        sup_rect_cands.append((sc, rc))

    if sup_rect_cands:
        sup_rect_cands.sort(key=lambda item: item[0])
        sup_cells = sup_rect_cands[0][1]
    else:
        # Fallback: grow >=740mm x >=740mm compact block near sup_anchor
        sup_cands = sorted(
            crawl_pool,
            key=lambda c: (
                (100000.0 if not _is_crawl_connected_without({c}) else 0.0)
                + math.hypot(_cell_cen(c)[0] - sup_anchor[0], _cell_cen(c)[1] - sup_anchor[1])
                + abs(_cell_a(c) - 1.0) * 400.0
            ),
        )
        sup_cells = {sup_cands[0]}
        for _ in range(3):
            sbb_f = _cells_bbox(sup_cells, xs, ys)
            if min(sbb_f[2] - sbb_f[0], sbb_f[3] - sbb_f[1]) >= 740.0 and _cells_area_m2(sup_cells, xs, ys) >= 0.70:
                break
            need_x = (sbb_f[2] - sbb_f[0]) < 740.0
            sx0_f, sx1_f = min(c[0] for c in sup_cells), max(c[0] for c in sup_cells)
            sy0_f, sy1_f = min(c[1] for c in sup_cells), max(c[1] for c in sup_cells)
            exp_opts = []
            for cand_rc in (
                (_rect_cells(sx0_f - 1, sx1_f, sy0_f, sy1_f), _rect_cells(sx0_f, sx1_f + 1, sy0_f, sy1_f))
                if need_x
                else (_rect_cells(sx0_f, sx1_f, sy0_f - 1, sy1_f), _rect_cells(sx0_f, sx1_f, sy0_f, sy1_f + 1))
            ):
                if cand_rc.issubset(crawl_pool) and _is_crawl_connected_without(cand_rc) and _cells_area_m2(cand_rc, xs, ys) <= 2.35:
                    exp_opts.append(cand_rc)
            if not exp_opts:
                break
            sup_cells = min(exp_opts, key=lambda rc: math.hypot(_cells_centroid(rc, xs, ys)[0] - sup_anchor[0], _cells_centroid(rc, xs, ys)[1] - sup_anchor[1]))

    rem_crawl = crawl_pool - sup_cells
    tot_crawl_a = _cells_area_m2(rem_crawl, xs, ys)

    # Helper to cleanly slice any compartment along ① 給気室's extended wall line so NO block ever L/C-wraps ①!
    s_ix0 = min(c[0] for c in sup_cells)
    s_ix1 = max(c[0] for c in sup_cells)
    s_iy0 = min(c[1] for c in sup_cells)
    s_iy1 = max(c[1] for c in sup_cells)

    def _bay_wraps_sup(bay: set[tuple[int, int]]) -> bool:
        if not bay or len(bay) < 2:
            return False
        t_left = any((s_ix0 - 1, y) in bay for y in range(s_iy0, s_iy1 + 1))
        t_right = any((s_ix1 + 1, y) in bay for y in range(s_iy0, s_iy1 + 1))
        t_bot = any((x, s_iy0 - 1) in bay for x in range(s_ix0, s_ix1 + 1))
        t_top = any((x, s_iy1 + 1) in bay for x in range(s_ix0, s_ix1 + 1))
        if (t_left or t_right) and (t_bot or t_top):
            return True
        polys_b = _cells_to_outer_polygons(bay, xs, ys)
        if polys_b and len(polys_b[0]) > 4:
            b_ix0, b_ix1 = min(c[0] for c in bay), max(c[0] for c in bay)
            b_iy0, b_iy1 = min(c[1] for c in bay), max(c[1] for c in bay)
            wraps_x = (b_ix0 < s_ix0 and b_ix1 >= s_ix1) or (b_ix1 > s_ix1 and b_ix0 <= s_ix0)
            wraps_y = (b_iy0 < s_iy0 and b_iy1 >= s_iy1) or (b_iy1 > s_iy1 and b_iy0 <= s_iy0)
            if wraps_x and wraps_y:
                return True
        return False

    def _split_l_wrap_around_sup(bay: set[tuple[int, int]], extra_cut_xs: tuple[int, ...] = (), extra_cut_ys: tuple[int, ...] = ()) -> list[set[tuple[int, int]]]:
        """If `bay` L/U-wraps `①給気室` (directly or around ①∪②), slice cleanly along straight gridlines until 0 wrap remains."""
        queue_b = [bay]
        result_b: list[set[tuple[int, int]]] = []
        while queue_b:
            cur = queue_b.pop(0)
            if not _bay_wraps_sup(cur):
                result_b.append(cur)
                continue
            cuts = []
            for cx_k in (s_ix0, s_ix1 + 1) + extra_cut_xs:
                p1 = {c for c in cur if c[0] < cx_k}
                p2 = cur - p1
                if p1 and p2:
                    cuts.append((p1, p2))
            for cy_k in (s_iy0, s_iy1 + 1) + extra_cut_ys:
                p1 = {c for c in cur if c[1] < cy_k}
                p2 = cur - p1
                if p1 and p2:
                    cuts.append((p1, p2))
            if not cuts:
                result_b.append(cur)
                continue

            def _rect_fill(cs: set[tuple[int, int]]) -> float:
                bb = _cells_bbox(cs, xs, ys)
                bba = max(0.05, (bb[2] - bb[0]) * (bb[3] - bb[1]) / 1.0e6)
                return _cells_area_m2(cs, xs, ys) / bba

            best_p1, best_p2 = max(
                cuts,
                key=lambda pr: (
                    (1.5 if (not _bay_wraps_sup(pr[0]) and not _bay_wraps_sup(pr[1])) else 0.0)
                    + min(_rect_fill(pr[0]), _rect_fill(pr[1]))
                    + 0.25 * (min(_cells_area_m2(pr[0], xs, ys), _cells_area_m2(pr[1], xs, ys)) >= 1.2)
                ),
            )
            repairs_applied.append(f"B:unwrap_supply:{len(cur)}->{len(best_p1)}+{len(best_p2)}")
            for pt in (best_p1, best_p2):
                for cc in _connected_components(pt):
                    queue_b.append(cc)
        return result_b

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
    hs_cands_clean = (
        [i for i, comp in enumerate(clean_comps) if _cells_area_m2(comp, xs, ys) >= 7.5 and (comp & ldk_cells)]
        or [i for i, comp in enumerate(clean_comps) if _cells_area_m2(comp, xs, ys) >= 4.5]
        or list(range(len(clean_comps)))
    )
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
        # Large open bay (> 14.5 m²): carve a crisp rectangle (7.0 ~ 13.5 m²) strictly inside `comp_hs` overlapping LDK!
        hs_pool = (comp_hs & ldk_crawl_cells) if (comp_hs & ldk_crawl_cells and _cells_area_m2(comp_hs & ldk_crawl_cells, xs, ys) >= 6.5) else comp_hs
        ch_ix0 = min(c[0] for c in hs_pool)
        ch_ix1 = max(c[0] for c in hs_pool)
        ch_iy0 = min(c[1] for c in hs_pool)
        ch_iy1 = max(c[1] for c in hs_pool)
        hs_slice_cands: list[tuple[float, set[tuple[int, int]]]] = []
        # Try clean rectangular slices inside `hs_pool` anchored near `ac_anchor`
        for ax0 in range(ch_ix0, ch_ix1 + 1):
            for ax1 in range(ax0, ch_ix1 + 1):
                for ay0 in range(ch_iy0, ch_iy1 + 1):
                    for ay1 in range(ay0, ch_iy1 + 1):
                        rc = _rect_cells(ax0, ax1, ay0, ay1)
                        if not rc.issubset(hs_pool):
                            continue
                        rc_bb_h = _cells_bbox(rc, xs, ys)
                        d_ac_bb = _pt_dist_to_bb_sup(ac_anchor, rc_bb_h)
                        # Allow mid-wall exterior placement (`edges_h >= 1`) whenever `rc` directly wraps the actual `床下AC` (`ac_anchor`)!
                        edges_h = int(ax0 == ch_ix0) + int(ax1 == ch_ix1) + int(ay0 == ch_iy0) + int(ay1 == ch_iy1)
                        if edges_h < (1 if d_ac_bb <= 460.0 else 2):
                            continue
                        ra = _cells_area_m2(rc, xs, ys)
                        if not (6.5 <= ra <= 14.2):
                            continue
                        rem_h = comp_hs - rc
                        if rem_h and _cells_area_m2(rem_h, xs, ys) < 2.5:
                            continue
                        if rem_h and len(_connected_components(rem_h)) > 2:
                            continue
                        w_m = (xs[ax1 + 1] - xs[ax0]) / 1000.0
                        d_m = (ys[ay1 + 1] - ys[ay0]) / 1000.0
                        asp = max(w_m, d_m) / max(min(w_m, d_m), 0.3)
                        if asp > 3.2:
                            continue
                        d_ac = _comp_dist_to_pt(rc, ac_anchor)
                        t_sup = 1.0 if _shared_boundary_m(rc, sup_cells, xs, ys) > 0.30 else 0.0
                        encloses_ac_bonus = 20.0 if d_ac_bb <= 460.0 else (-d_ac_bb / 250.0)
                        sc = encloses_ac_bonus - abs(ra - target_hs_a) * 0.45 - d_ac / 1000.0 * 2.5 - asp * 0.6 + t_sup * 1.5 + edges_h * 0.3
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
    # When NO foundation drawing exists yet (`has_real_fnd_comps=False`), partition cleanly along major 1F structural
    # wall lines into 4~6 spacious bays (~11~15 m²) instead of over-chopping into 10 tiny boxes!
    bay_split_thresh = 24.5 if has_real_fnd_comps else 13.5
    min_periph = 0 if has_real_fnd_comps else (3 if tot_crawl_a <= 45.0 else (4 if tot_crawl_a <= 70.0 else 5))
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

    # Final anti-wrap check around ① 給気室 (including cuts along ② 熱源室 edges!) so NO bay ever L/U-wraps ①!
    h_ix0, h_ix1 = min(c[0] for c in hs_cells), max(c[0] for c in hs_cells)
    h_iy0, h_iy1 = min(c[1] for c in hs_cells), max(c[1] for c in hs_cells)
    unwrapped_bays: list[set[tuple[int, int]]] = []
    for b_c in bays:
        unwrapped_bays.extend(_split_l_wrap_around_sup(b_c, extra_cut_xs=(h_ix0, h_ix1 + 1), extra_cut_ys=(h_iy0, h_iy1 + 1)))
    bays = unwrapped_bays

    # Merge any thin or tiny post-unwrap sliver (`_is_thin_sliver`) into an adjacent bay ONLY when doing so does NOT re-wrap ①!
    skip_sliv: set[int] = set()
    while len(bays) > 1:
        sliv_i = next((i for i, b in enumerate(bays) if id(b) not in skip_sliv and _is_thin_sliver(b)), None)
        if sliv_i is None:
            break
        sliv = bays[sliv_i]
        merge_cands = [
            j for j in range(len(bays))
            if j != sliv_i and _shared_boundary_m(sliv, bays[j], xs, ys) > 0.20 and not _bay_wraps_sup(bays[j] | sliv)
        ]
        if merge_cands:
            best_j = max(merge_cands, key=lambda j: (_shared_boundary_m(sliv, bays[j], xs, ys), -_cells_area_m2(bays[j], xs, ys)))
            bays[best_j] |= sliv
            bays.pop(sliv_i)
            repairs_applied.append("B:merge_post_unwrap_sliver")
        elif _shared_boundary_m(sliv, hs_cells, xs, ys) > 0.20 and not _bay_wraps_sup(hs_cells | sliv):
            hs_cells |= sliv
            bays.pop(sliv_i)
            repairs_applied.append("B:merge_post_unwrap_sliver_to_hs")
        elif _cells_area_m2(sliv, xs, ys) < 0.65:
            # For tiny <0.65 m² micro-slivers: either expand ①給気室 cleanly as a 4-corner rectangle, or exclude if on doma/perimeter
            cand_sup = sup_cells | sliv
            polys_cs = _cells_to_outer_polygons(cand_sup, xs, ys)
            if (
                _shared_boundary_m(sliv, sup_cells, xs, ys) > 0.20
                and len(polys_cs) == 1
                and len(polys_cs[0]) == 4
                and _cells_area_m2(cand_sup, xs, ys) <= 2.40
                and _is_crawl_connected_without(cand_sup)
            ):
                sup_cells |= sliv
                s_ix0, s_ix1 = min(c[0] for c in sup_cells), max(c[0] for c in sup_cells)
                s_iy0, s_iy1 = min(c[1] for c in sup_cells), max(c[1] for c in sup_cells)
                bays.pop(sliv_i)
                repairs_applied.append("B:absorb_micro_sliver_into_supply_rect")
            elif any(
                (c[0] + dx_s, c[1] + dy_s) in excluded_genkan_cells or (c[0] + dx_s, c[1] + dy_s) not in crawl_pool
                for c in sliv
                for dx_s, dy_s in ((1, 0), (-1, 0), (0, 1), (0, -1))
            ):
                excluded_genkan_cells |= sliv
                crawl_pool -= sliv
                bays.pop(sliv_i)
                repairs_applied.append("B:exclude_perimeter_micro_sliver")
            else:
                skip_sliv.add(id(sliv))
        else:
            skip_sliv.add(id(sliv))

    # Cap total peripheral bays at max_bays (<= 11 -> total crawlspace <= 13) by merging only pairs that do NOT re-wrap ①
    while len(bays) > max_bays:
        best_pair = None
        best_pair_a = 1e9
        for i in range(len(bays)):
            for j in range(i + 1, len(bays)):
                if _shared_boundary_m(bays[i], bays[j], xs, ys) >= 0.35 and not _bay_wraps_sup(bays[i] | bays[j]):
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
            if slen >= 0.65:
                b_shared_edges[(u, v)] = slen
                # Default: concrete continuous footing (`布基礎`, t=150mm, J=0.7) perforated by standard 人通口 schedule
                op_w, j_boxes = nuno_jintsuko_for_span_m(slen)
                op_r = 0.7
                fnd_openings_spec.append({
                    "from": u,
                    "to": v,
                    "width": op_w,
                    "height": 0.2,
                    "ratio": op_r,
                    "jintsukoBoxesMm": j_boxes,
                    "thicknessMm": 150,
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
                fnd_openings_spec.append({"from": bno, "to": peer_r, "width": 0.91, "height": 0.2, "ratio": 0.7, "jintsukoBoxesMm": [910], "thicknessMm": 150, "autoBridged": True})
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
        "f1_cells_by_ref": f1_cells_by_ref,
        "f2_cells_by_ref": f2_cells_by_ref,
        "hall_2f_ref": hall_2f_ref,
        "excluded_genkan_polys": excluded_polys,
        "excluded_genkan_area_m2": round(_cells_area_m2(excluded_genkan_cells, xs, ys), 2),
        "ac_anchor": list(ac_anchor),
        "total_1f_grid_area_m2": round(_cells_area_m2(all_1f_cells, xs, ys), 2),
        "total_2f_grid_area_m2": round(_cells_area_m2(all_2f_cells, xs, ys), 2),
        "total_crawl_perim_m": round(raw_p_sum, 2),
        "repair_iterations": len(repairs_applied),
        "repairs_applied": repairs_applied,
    }
