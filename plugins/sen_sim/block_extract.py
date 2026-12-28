"""Pure-stdlib BAQOOL Type B Block-Plot / Ventilation-Plot Extractor from `sen-building-ir/1`.

Reads native Rust-decoded `planPrimitives` + `texts` + `layers` directly (zero `baqool.exe`,
zero `openpyxl`, zero customer PII) and enforces strict anti-leakage filtering by dropping
post-simulation result overlay strings (`xx.x℃`, `xxm³`, `暖房負荷`).

Capabilities:
1. Planar-graph half-edge minimal-face tracing for colored block-boundary polygons.
2. Active circled-marker (`①..㊿`) extraction (handling `^!` prefixes and multi-layer markers)
   plus unmarked colored-block auto-discovery strictly gated against raw Type A plans.
3. Exact non-convex cross-floor alignment & polygon intersection (`B <-> 1F`, `1F <-> 2F`).
4. Legend / section level / per-room CH / foundation opening gap / green & closed-box
   floor-grille & return detection / 2F `ふかし壁` ducts / UC & doorless 4-strip boundaries /
   paired sash code + area window extraction.
5. `build_model_from_block_spec()` so cooling, horizontal 3-zone subzones, recommender, PDF,
   and XLSX share the exact same 1:1 room list and geometry.
"""
from __future__ import annotations

import itertools
import math
import re
import unicodedata
from collections import defaultdict
from typing import Any

from .physics import BuildingModel, ConductionLink, AirOpening, RoomZone
from .uvalue import _clean_jww_ctrl, _extract_direct_u_overrides, lookup_sash_u, parse_jww_u_table

CIRCLED: dict[str, int] = {
    **{chr(0x2460 + i): i + 1 for i in range(20)},
    **{chr(0x3251 + i): i + 21 for i in range(15)},
    **{chr(0x32B1 + i): i + 36 for i in range(15)},
}

# Strict anti-leakage patterns: NEVER treat post-simulation result overlay texts as inputs
_POST_SIM_TEMP_RE = re.compile(r"^\s*[-+]?\d+(?:\.\d+)?\s*[℃°][Cc]?\s*$")
_POST_SIM_FLOW_RE = re.compile(r"^\s*[-+]?\d+(?:\.\d+)?\s*m[3³](?:/h)?\s*$", re.IGNORECASE)

ROOM_NAME_PATTERNS: list[tuple[str, str]] = [
    ("LDK", "LDK"), ("ＬＤＫ", "LDK"), ("リビング", "LDK"),
    ("主寝室", "主寝室"), ("寝室", "寝室"),
    ("洗面脱衣", "洗面脱衣室"), ("脱衣室", "脱衣室"), ("脱衣", "脱衣室"),
    ("洗面室", "洗面室"), ("洗面", "洗面室"), ("UB", "浴室"), ("浴室", "浴室"),
    ("UT", "UT"), ("ユーティリティ", "UT"),
    ("トイレ", "WC"), ("WC", "WC"), ("ＷＣ", "WC"),
    ("玄関・ホール", "玄関・ホール"), ("玄関ホール", "玄関・ホール"), ("玄関", "玄関"), ("ホール", "ホール"), ("ﾎｰﾙ", "ホール"),
    ("和室", "和室"), ("洋室A", "洋室A"), ("洋室B", "洋室B"), ("洋室C", "洋室C"),
    ("洋室1", "洋室1"), ("洋室2", "洋室2"), ("洋室3", "洋室3"),
    ("洋室", "洋室"), ("子供部屋", "洋室"),
    ("LD", "LD"), ("DK", "DK"), ("キッチン", "K"), ("ｷｯﾁﾝ", "K"),
    ("WICL", "WIC"), ("WIC", "WIC"), ("WCL", "WIC"), ("納戸", "納戸"), ("物入", "納戸"),
    ("ワーク", "ワークスペース"), ("ﾜｰｸ", "ワークスペース"), ("書斎", "書斎"),
    ("パントリー", "パントリー"), ("ｼｭｰｽﾞ", "SCL"), ("SCL", "SCL"), ("SIC", "SCL"),
    ("吹抜", "吹抜"), ("吹抜け", "吹抜"), ("階段", "階段"),
    ("給気室", "給気室"), ("熱源室", "熱源室"), ("床下", "床下"),
]

_B_KEYWORDS = ("給気室", "熱源室", "床下AC", "床下エアコン", "床下放熱器", "床下暖房", "放熱器", "人通口", "基礎", "FP板")
_1F_KEYWORDS = ("玄関", "ポーチ", "LDK", "ＬＤＫ", "L1", "LD", "ＬＤ", "キッチン", "台所", "浴室", "脱衣", "洗面", "UT", "ユーティリティ", "土間", "リビング", "和室")
_2F_KEYWORDS = ("主寝室", "寝室", "洋室", "子供", "WIC", "WICL", "吹抜", "2F", "２階", "2階")
_REJECT_COMP_TITLES = ("断面図", "立面図", "矩計", "凡例", "熱貫流率")

_BLOCK_COLORS = (3, 5, 6, 8, 102, 103, 104, 117)


def is_post_sim_result_text(raw: str) -> bool:
    """Return True for post-simulation output overlay texts that must be stripped to avoid leakage."""
    s = unicodedata.normalize("NFKC", _clean_jww_ctrl(raw)).strip()
    if not s:
        return True
    if _POST_SIM_TEMP_RE.match(s) or _POST_SIM_FLOW_RE.match(s):
        return True
    if "暖房負荷" in s or "冷房負荷" in s:
        return True
    return False


# ---------------------------------------------------------------------------
# Pure-stdlib 2D computational geometry
# ---------------------------------------------------------------------------

def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _poly_area(pts: list[tuple[float, float]]) -> float:
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _poly_centroid(pts: list[tuple[float, float]]) -> tuple[float, float]:
    a = _poly_area(pts)
    if abs(a) < 1e-9:
        n = max(1, len(pts))
        return (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n)
    cx = cy = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        cr = x1 * y2 - x2 * y1
        cx += (x1 + x2) * cr
        cy += (y1 + y2) * cr
    return (cx / (6.0 * a), cy / (6.0 * a))


def _poly_bbox(pts: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _pt_in_poly(pt: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xinters = (x2 - x1) * (y - y1) / (y2 - y1 + 1e-18) + x1
            if x < xinters:
                inside = not inside
    return inside


def _pt_to_seg_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    vx, vy = b[0] - a[0], b[1] - a[1]
    l2 = vx * vx + vy * vy
    if l2 < 1e-12:
        return _dist(pt, a)
    t = max(0.0, min(1.0, ((pt[0] - a[0]) * vx + (pt[1] - a[1]) * vy) / l2))
    return math.hypot(pt[0] - (a[0] + t * vx), pt[1] - (a[1] + t * vy))


def _seg_intersect(
    a: tuple[float, float], b: tuple[float, float],
    c: tuple[float, float], d: tuple[float, float],
    eps: float = 1e-5,
) -> tuple[float, float, tuple[float, float]] | None:
    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    denom = rx * sy - ry * sx
    if abs(denom) < 1e-9:
        return None
    qpx, qpy = c[0] - a[0], c[1] - a[1]
    t = (qpx * sy - qpy * sx) / denom
    u = (qpx * ry - qpy * rx) / denom
    if -eps <= t <= 1.0 + eps and -eps <= u <= 1.0 + eps:
        t = max(0.0, min(1.0, t))
        u = max(0.0, min(1.0, u))
        return (t, u, (a[0] + t * rx, a[1] + t * ry))
    return None


def _pt_on_seg_param(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float], tol: float
) -> float | None:
    vx, vy = b[0] - a[0], b[1] - a[1]
    l2 = vx * vx + vy * vy
    if l2 < 1e-10:
        return None
    t = ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / l2
    if t <= 1e-5 or t >= 1.0 - 1e-5:
        return None
    if math.hypot(p[0] - (a[0] + t * vx), p[1] - (a[1] + t * vy)) <= tol:
        return t
    return None


def _cross2(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _simplify_collinear(poly: list[tuple[float, float]], eps: float = 1e-5) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for p in poly:
        if not pts or _dist(pts[-1], p) > eps:
            pts.append(p)
    if len(pts) > 1 and _dist(pts[0], pts[-1]) <= eps:
        pts.pop()
    changed = True
    while changed and len(pts) >= 3:
        changed = False
        nxt: list[tuple[float, float]] = []
        n = len(pts)
        for i in range(n):
            prev_p, cur_p, next_p = pts[(i - 1) % n], pts[i], pts[(i + 1) % n]
            if abs(_cross2(prev_p, cur_p, next_p)) <= eps * max(1.0, _dist(prev_p, next_p)):
                changed = True
                continue
            nxt.append(cur_p)
        pts = nxt
    return pts


def _triangulate_earclip(poly: list[tuple[float, float]]) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    pts = _simplify_collinear(poly)
    if len(pts) < 3:
        return []
    if _poly_area(pts) < 0:
        pts = list(reversed(pts))
    tris: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    rem = list(pts)
    guard = 0
    while len(rem) > 3 and guard < len(pts) * len(pts) + 20:
        guard += 1
        ear_found = False
        n = len(rem)
        for i in range(n):
            a, b, c = rem[(i - 1) % n], rem[i], rem[(i + 1) % n]
            if _cross2(a, b, c) <= 1e-9:
                continue
            inside = False
            for j in range(n):
                if j in ((i - 1) % n, i, (i + 1) % n):
                    continue
                p = rem[j]
                if _cross2(a, b, p) >= -1e-9 and _cross2(b, c, p) >= -1e-9 and _cross2(c, a, p) >= -1e-9:
                    inside = True
                    break
            if not inside:
                tris.append((a, b, c))
                rem.pop(i)
                ear_found = True
                break
        if not ear_found:
            break
    if len(rem) == 3 and _cross2(rem[0], rem[1], rem[2]) > 1e-9:
        tris.append((rem[0], rem[1], rem[2]))
    return tris


def _line_intersect_inf(
    a: tuple[float, float], b: tuple[float, float],
    c: tuple[float, float], d: tuple[float, float],
) -> tuple[float, float] | None:
    dx1, dy1 = b[0] - a[0], b[1] - a[1]
    dx2, dy2 = d[0] - c[0], d[1] - c[1]
    denom = dx1 * dy2 - dy1 * dx2
    if abs(denom) < 1e-12:
        return None
    t = ((c[0] - a[0]) * dy2 - (c[1] - a[1]) * dx2) / denom
    return (a[0] + t * dx1, a[1] + t * dy1)


def _clip_convex_poly(
    subject: list[tuple[float, float]], clip_ccw: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    out = list(subject)
    m = len(clip_ccw)
    for i in range(m):
        if not out:
            return []
        cp1, cp2 = clip_ccw[i], clip_ccw[(i + 1) % m]
        inp = out
        out = []
        s = inp[-1]
        for e in inp:
            e_in = _cross2(cp1, cp2, e) >= -1e-9
            s_in = _cross2(cp1, cp2, s) >= -1e-9
            if e_in:
                if not s_in:
                    inter = _line_intersect_inf(s, e, cp1, cp2)
                    if inter is not None:
                        out.append(inter)
                out.append(e)
            elif s_in:
                inter = _line_intersect_inf(s, e, cp1, cp2)
                if inter is not None:
                    out.append(inter)
            s = e
    return out


def poly_intersection_area(
    poly_a: list[tuple[float, float]], poly_b: list[tuple[float, float]]
) -> float:
    ax0, ay0, ax1, ay1 = _poly_bbox(poly_a)
    bx0, by0, bx1, by1 = _poly_bbox(poly_b)
    if ax1 <= bx0 + 1e-6 or bx1 <= ax0 + 1e-6 or ay1 <= by0 + 1e-6 or by1 <= ay0 + 1e-6:
        return 0.0
    tris_a = _triangulate_earclip(poly_a)
    tris_b = _triangulate_earclip(poly_b)
    total = 0.0
    for ta in tris_a:
        ta_bb = _poly_bbox(list(ta))
        for tb in tris_b:
            tb_bb = _poly_bbox(list(tb))
            if ta_bb[2] <= tb_bb[0] + 1e-6 or tb_bb[2] <= ta_bb[0] + 1e-6:
                continue
            if ta_bb[3] <= tb_bb[1] + 1e-6 or tb_bb[3] <= ta_bb[1] + 1e-6:
                continue
            clipped = _clip_convex_poly(list(ta), list(tb))
            if len(clipped) >= 3:
                total += abs(_poly_area(clipped))
    return total


def find_minimal_faces(
    segments: list[tuple[tuple[float, float], tuple[float, float]]],
    tol: float = 0.045,
) -> tuple[list[dict[str, Any]], list[tuple[float, float]]]:
    raw_segs = [(a, b) for a, b in segments if _dist(a, b) > tol]
    if not raw_segs:
        return [], []

    splits: list[list[float]] = [[0.0, 1.0] for _ in range(len(raw_segs))]
    all_ends = [p for seg in raw_segs for p in seg]
    for i, (a, b) in enumerate(raw_segs):
        for p in all_ends:
            t = _pt_on_seg_param(p, a, b, tol)
            if t is not None:
                splits[i].append(t)
    for i in range(len(raw_segs)):
        a, b = raw_segs[i]
        for j in range(i + 1, len(raw_segs)):
            c, d = raw_segs[j]
            res = _seg_intersect(a, b, c, d, eps=1e-4)
            if res is not None:
                t, u, _ = res
                if 1e-4 < t < 1.0 - 1e-4:
                    splits[i].append(t)
                if 1e-4 < u < 1.0 - 1e-4:
                    splits[j].append(u)

    pts: list[tuple[float, float]] = []

    def get_vid(p: tuple[float, float]) -> int:
        for idx, q in enumerate(pts):
            if math.hypot(p[0] - q[0], p[1] - q[1]) <= tol:
                return idx
        pts.append(p)
        return len(pts) - 1

    edges: set[tuple[int, int]] = set()
    for i, (a, b) in enumerate(raw_segs):
        ts = sorted(splits[i])
        ax, ay = a
        bx, by = b
        for k in range(len(ts) - 1):
            t0, t1 = ts[k], ts[k + 1]
            if t1 - t0 < 1e-4:
                continue
            u = get_vid((ax + t0 * (bx - ax), ay + t0 * (by - ay)))
            v = get_vid((ax + t1 * (bx - ax), ay + t1 * (by - ay)))
            if u != v:
                edges.add((min(u, v), max(u, v)))

    adj: dict[int, set[int]] = defaultdict(set)
    for u, v in edges:
        adj[u].add(v)
        adj[v].add(u)
    changed = True
    while changed:
        changed = False
        for u in list(adj.keys()):
            if len(adj[u]) <= 1:
                for v in list(adj[u]):
                    adj[v].discard(u)
                del adj[u]
                changed = True

    adj_sorted: dict[int, list[int]] = {}
    for u, nbrs in adj.items():
        ux, uy = pts[u]
        adj_sorted[u] = sorted(nbrs, key=lambda v: math.atan2(pts[v][1] - uy, pts[v][0] - ux))

    visited: set[tuple[int, int]] = set()
    faces: list[dict[str, Any]] = []
    for u, nbrs in adj_sorted.items():
        for v in nbrs:
            if (u, v) in visited:
                continue
            cycle_v: list[int] = []
            cur_u, cur_v = u, v
            ok = True
            for _ in range(500):
                if (cur_u, cur_v) in visited:
                    ok = (cur_u == u and cur_v == v)
                    break
                visited.add((cur_u, cur_v))
                cycle_v.append(cur_u)
                lst = adj_sorted[cur_v]
                idx = lst.index(cur_u)
                nxt = lst[(idx - 1) % len(lst)]
                cur_u, cur_v = cur_v, nxt
            else:
                ok = False
            if ok and len(cycle_v) >= 3:
                poly = [pts[vid] for vid in cycle_v]
                area = _poly_area(poly)
                if 0.25 <= area <= 250.0:
                    f_edges = {
                        (min(cycle_v[k], cycle_v[(k + 1) % len(cycle_v)]),
                         max(cycle_v[k], cycle_v[(k + 1) % len(cycle_v)]))
                        for k in range(len(cycle_v))
                    }
                    faces.append({
                        "vids": cycle_v,
                        "poly": poly,
                        "area": area,
                        "perim": sum(_dist(poly[k], poly[(k + 1) % len(poly)]) for k in range(len(poly))),
                        "edges": f_edges,
                        "centroid": _poly_centroid(poly),
                    })
    return faces, pts


# ---------------------------------------------------------------------------
# IR Normalization (strictly anti-leakage)
# ---------------------------------------------------------------------------

def _load_ir_primitives(building_ir: dict[str, Any]) -> tuple[dict[str, float], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return `(layer_scales, texts, lines, circles)` in paper mm, excluding hidden & post-sim texts."""
    layer_scales: dict[str, float] = {}
    vis_layers: set[str] = set()
    has_layer_meta = False
    for ly in building_ir.get("layers") or []:
        has_layer_meta = True
        lid = str(ly.get("id") or "")
        if not lid:
            continue
        sc = float(ly.get("scale") or 100.0)
        layer_scales[lid] = sc if sc > 0 else 100.0
        if int(ly.get("state", 2)) != 0 and int(ly.get("groupState", 2)) != 0:
            vis_layers.add(lid)

    texts: list[dict[str, Any]] = []
    for t in building_ir.get("texts") or []:
        if t.get("visible") is False:
            continue
        lid = str(t.get("layer") or "")
        if has_layer_meta and lid and vis_layers and lid not in vis_layers:
            continue
        raw = str(t.get("text") or "")
        if not raw or raw.startswith(("Printer_", "View_", "Draw_", "^@BM")):
            continue
        if is_post_sim_result_text(raw):
            continue
        cleaned = _clean_jww_ctrl(raw)
        if not cleaned:
            continue
        pat = t.get("paperAt")
        if pat and len(pat) >= 2:
            x, y = float(pat[0]), float(pat[1])
        else:
            sc = layer_scales.get(lid, 100.0)
            at = t.get("at") or [0.0, 0.0]
            x, y = float(at[0]) / sc, float(at[1]) / sc
        texts.append({
            "text": cleaned,
            "raw": raw,
            "x": x,
            "y": y,
            "layer": lid,
            "color": int(t.get("color", 2)),
            "onPaper": bool(t.get("onPaper", abs(x) <= 222.0 and abs(y) <= 158.0)),
        })

    pp = building_ir.get("planPrimitives") or {}
    lt = [str(x) for x in (pp.get("layerTable") or [])]
    lines: list[dict[str, Any]] = []
    for row in pp.get("lines") or []:
        if len(row) < 6:
            continue
        lidx = int(row[4])
        lid = lt[lidx] if 0 <= lidx < len(lt) else ""
        lines.append({
            "s": (float(row[0]), float(row[1])),
            "t": (float(row[2]), float(row[3])),
            "layer": lid,
            "color": int(row[5]),
            "style": int(row[6]) if len(row) >= 7 else 1,
        })
    circles: list[dict[str, Any]] = []
    for row in pp.get("circles") or []:
        if len(row) < 5:
            continue
        lidx = int(row[3])
        lid = lt[lidx] if 0 <= lidx < len(lt) else ""
        circles.append({
            "cx": float(row[0]),
            "cy": float(row[1]),
            "r": float(row[2]),
            "layer": lid,
            "color": int(row[4]),
        })
    return layer_scales, texts, lines, circles


def _scale_of(layer_scales: dict[str, float], lid: str) -> float:
    return float(layer_scales.get(lid, 100.0) or 100.0)


def _interior_point(poly: list[tuple[float, float]], centroid: tuple[float, float]) -> tuple[float, float]:
    if _pt_in_poly(centroid, poly):
        return centroid
    tris = _triangulate_earclip(poly)
    if tris:
        best_tri = max(tris, key=lambda t: abs(_cross2(t[0], t[1], t[2])))
        return (
            (best_tri[0][0] + best_tri[1][0] + best_tri[2][0]) / 3.0,
            (best_tri[0][1] + best_tri[1][1] + best_tri[2][1]) / 3.0,
        )
    return centroid


def _get_active_circled(texts: list[dict[str, Any]], layer_scales: dict[str, float]) -> dict[int, dict[str, Any]]:
    all_c: list[dict[str, Any]] = []
    for t in texts:
        txt = t["text"].strip()
        if len(txt) == 1 and txt in CIRCLED:
            all_c.append({
                "no": CIRCLED[txt],
                "x": t["x"],
                "y": t["y"],
                "layer": t["layer"],
                "color": t["color"],
                "scale": _scale_of(layer_scales, t["layer"]),
            })
    if not all_c:
        return {}
    soft = [c for c in all_c if -260.0 <= c["x"] <= 260.0 and -190.0 <= c["y"] <= 190.0]
    if not soft:
        return {}
    strict = [c for c in soft if abs(c["x"]) <= 215.0 and abs(c["y"]) <= 155.0]
    pool = strict or soft
    layer_cnt: dict[str, int] = defaultdict(int)
    for c in pool:
        layer_cnt[c["layer"]] += 1
    dom_layer = max(layer_cnt, key=lambda k: layer_cnt[k]) if layer_cnt else ""
    dom_scale = _scale_of(layer_scales, dom_layer)

    by_num: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for c in soft:
        # Allow companion markers (e.g. ① on 1:E beside ②..⑳ on 1:D) sharing same scale inside A3
        if abs(c["scale"] - dom_scale) <= 1.0:
            by_num[c["no"]].append(c)

    chosen: dict[int, dict[str, Any]] = {}
    for num, lst in sorted(by_num.items()):
        lst.sort(key=lambda c: (
            0 if c["layer"] == dom_layer else 1,
            0 if abs(c["x"]) <= 215.0 and abs(c["y"]) <= 155.0 else 1,
            abs(c["x"]) + abs(c["y"]),
        ))
        chosen[num] = lst[0]
    return chosen


def _auto_discover_unmarked_blocks(
    layer_scales: dict[str, float],
    texts: list[dict[str, Any]],
    lines: list[dict[str, Any]],
) -> tuple[str, float, list[dict[str, Any]], list[tuple[float, float]], dict[int, dict[str, Any]], dict[int, int], dict[int, list[int]], dict[str, Any]] | None:
    txt_items: list[tuple[str, float, float, float, float]] = []
    for t in texts:
        if not (-260.0 <= t["x"] <= 260.0 and -190.0 <= t["y"] <= 190.0):
            continue
        k = _scale_of(layer_scales, t["layer"]) / 1000.0
        txt_items.append((t["text"], t["x"] * k, t["y"] * k, t["x"], t["y"]))

    by_lay: dict[str, list[tuple[tuple[float, float], tuple[float, float]]]] = defaultdict(list)
    by_lay_col: dict[tuple[str, int], list[tuple[tuple[float, float], tuple[float, float]]]] = defaultdict(list)
    lay_scales: dict[str, float] = {}
    for ln in lines:
        col = ln["color"]
        if col not in _BLOCK_COLORS:
            continue
        s, t = ln["s"], ln["t"]
        if not ((-235.0 <= s[0] <= 235.0 and -140.0 <= s[1] <= 160.0)
                and (-235.0 <= t[0] <= 235.0 and -140.0 <= t[1] <= 160.0)):
            continue
        lid = ln["layer"]
        sc = _scale_of(layer_scales, lid)
        k = sc / 1000.0
        seg_m = ((s[0] * k, s[1] * k), (t[0] * k, t[1] * k))
        by_lay[lid].append(seg_m)
        by_lay_col[(lid, col)].append(seg_m)
        lay_scales[lid] = sc

    cands: list[tuple[str, float, list[tuple[tuple[float, float], tuple[float, float]]]]] = []
    for lid, segs in by_lay.items():
        if 8 <= len(segs) <= 350:
            cands.append((f"lay:{lid}", lay_scales.get(lid, 100.0), segs))
    for (lid, col), segs in by_lay_col.items():
        if 8 <= len(segs) <= 350:
            cands.append((f"lc:{lid}:{col}", lay_scales.get(lid, 100.0), segs))

    def _valid_floor_comps(faces: list[dict[str, Any]], dom_k: float) -> list[list[int]]:
        valid_fi: list[int] = []
        for fi, f in enumerate(faces):
            if not (0.50 <= f["area"] <= 95.0):
                continue
            x0, y0, x1, y1 = _poly_bbox(f["poly"])
            if (x1 - x0) < 0.55 or (y1 - y0) < 0.55 or (y1 / dom_k) < -122.0:
                continue
            valid_fi.append(fi)
        if not valid_fi:
            return []
        vset = set(valid_fi)
        e2f: dict[tuple[int, int], list[int]] = defaultdict(list)
        for fi in valid_fi:
            for ed in faces[fi]["edges"]:
                e2f[ed].append(fi)
        seen_f: set[int] = set()
        comps: list[list[int]] = []
        for fi in valid_fi:
            if fi in seen_f:
                continue
            comp: list[int] = []
            stk = [fi]
            seen_f.add(fi)
            while stk:
                cur = stk.pop()
                comp.append(cur)
                for ed in faces[cur]["edges"]:
                    for nb in e2f[ed]:
                        if nb in vset and nb not in seen_f:
                            seen_f.add(nb)
                            stk.append(nb)
            tot_a = sum(faces[i]["area"] for i in comp)
            if not ((len(comp) >= 2 and 18.0 <= tot_a <= 240.0) or (len(comp) == 1 and 22.0 <= tot_a <= 150.0)):
                continue
            cx0, cy0, cx1, cy1 = _poly_bbox([p for i in comp for p in faces[i]["poly"]])
            if any(
                any(rj in t for rj in _REJECT_COMP_TITLES)
                and (cx0 - 2.0 <= tx <= cx1 + 2.5) and (cy0 - 3.5 <= ty <= cy1 + 1.5)
                for t, tx, ty, _, _ in txt_items
            ):
                continue
            comps.append(comp)
        return comps

    best_cand = None
    for cname, sc, segs in cands:
        dom_k = sc / 1000.0
        faces, pts = find_minimal_faces(segs, tol=0.045)
        if not faces or len(faces) > 120:
            continue
        comps = _valid_floor_comps(faces, dom_k)
        # Strictly require >=2 floor components for unmarked discovery (prevents Type A single plans misclassifying)
        if len(comps) < 2:
            continue
        vfaces = [fi for c in comps for fi in c]
        if len(vfaces) < 5 or len(vfaces) > 55:
            continue
        has_b_kw = any(
            any(k in t for k in _B_KEYWORDS)
            and any(_pt_in_poly((tx, ty), faces[fi]["poly"]) for fi in vfaces)
            for t, tx, ty, _, _ in txt_items
        )
        if not has_b_kw:
            continue
        kw_hits = sum(
            1 for fi in vfaces
            if any(
                _pt_in_poly((tx, ty), faces[fi]["poly"])
                and (any(p in t for p, _ in ROOM_NAME_PATTERNS) or any(k in t for k in _B_KEYWORDS))
                for t, tx, ty, _, _ in txt_items
            )
        )
        areas = [sum(faces[i]["area"] for i in c) for c in comps]
        fp_bonus = 25 if any(
            min(areas[i], areas[j]) / max(areas[i], areas[j], 1e-6) >= 0.72
            for i in range(len(areas)) for j in range(i + 1, len(areas))
        ) else 0
        noise_pen = max(0, len(faces) - len(vfaces)) * 2
        lay_bonus = 4 if cname.startswith("lay:") else 2
        score = kw_hits * 14 + len(vfaces) * 3 + 30 + fp_bonus + lay_bonus - noise_pen
        if best_cand is None or score > best_cand[0]:
            best_cand = (score, cname, sc, faces, pts, comps)

    if best_cand is None:
        return None
    _, best_name, dom_scale, faces, pts, comps = best_cand
    dom_k = dom_scale / 1000.0

    colored_lines = [
        ((ln["s"][0] + ln["t"][0]) * 0.5 * (_scale_of(layer_scales, ln["layer"]) / 1000.0),
         (ln["s"][1] + ln["t"][1]) * 0.5 * (_scale_of(layer_scales, ln["layer"]) / 1000.0),
         ln["color"])
        for ln in lines if ln["color"] in (3, 6, 8, 102, 103, 104, 117)
    ]

    comp_scores: list[dict[str, float]] = []
    for comp in comps:
        cx0, cy0, cx1, cy1 = _poly_bbox([p for i in comp for p in faces[i]["poly"]])
        sc_b = sc_1 = sc_2 = 0.0
        for t, tx, ty, _, _ in txt_items:
            if (cx0 - 2.0 <= tx <= cx1 + 3.5) and (cy0 - 3.5 <= ty <= cy1 + 2.0):
                if "床下" in t and ("図" in t or "区割" in t or "平面" in t or t == "床下"):
                    sc_b += 120.0
                if ("1階" in t or "１階" in t) and ("図" in t or "区割" in t or "平面" in t or t in ("1階", "１階")):
                    sc_1 += 120.0
                if ("2階" in t or "２階" in t) and ("図" in t or "区割" in t or "平面" in t or t in ("2階", "２階")):
                    sc_2 += 120.0
        living_hits = 0
        for fi in comp:
            poly = faces[fi]["poly"]
            for t, tx, ty, _, _ in txt_items:
                if not _pt_in_poly((tx, ty), poly):
                    continue
                if any(k in t for k in _B_KEYWORDS):
                    sc_b += 18.0
                if any(k in t for k in _1F_KEYWORDS):
                    sc_1 += 16.0
                    living_hits += 1
                if any(k in t for k in _2F_KEYWORDS):
                    sc_2 += 14.0
                    living_hits += 1
        if living_hits == 0:
            sc_b += 25.0
        col_cnt: dict[int, int] = defaultdict(int)
        for lx, ly, col in colored_lines:
            if cx0 - 0.3 <= lx <= cx1 + 0.3 and cy0 - 0.3 <= ly <= cy1 + 0.3:
                col_cnt[col] += 1
        if col_cnt:
            dom_c = max(col_cnt, key=lambda c: col_cnt[c])
            if dom_c in (8, 102):
                sc_b += 12.0
            elif dom_c in (6, 104):
                sc_1 += 12.0
            elif dom_c in (3, 103, 117):
                sc_2 += 12.0
        comp_scores.append({"B": sc_b, "1F": sc_1, "2F": sc_2})

    target_labels = ["B", "1F", "2F", "3F"][: len(comps)]
    best_perm = max(
        itertools.permutations(target_labels),
        key=lambda perm: sum(comp_scores[i].get(perm[i], 0.0) for i in range(len(comps))),
    )
    fl_rank = {"B": 0, "1F": 1, "2F": 2, "3F": 3}
    ordered_comps = sorted(zip(best_perm, comps), key=lambda x: fl_rank.get(x[0], 9))

    circled: dict[int, dict[str, Any]] = {}
    matched: dict[int, int] = {}
    f2r: dict[int, list[int]] = defaultdict(list)
    auto_fl: dict[int, str] = {}
    sup_det = hs_det = False
    next_no = 1

    def _reg(num: int, fi: int, fl: str, pt_m: tuple[float, float] | None = None) -> None:
        pm = pt_m if pt_m is not None else _interior_point(faces[fi]["poly"], faces[fi]["centroid"])
        circled[num] = {
            "no": num,
            "x": round(pm[0] / dom_k, 2),
            "y": round(pm[1] / dom_k, 2),
            "layer": best_name.split(":")[1] if ":" in best_name else "",
            "color": 8 if fl == "B" else (6 if fl == "1F" else 3),
            "auto": True,
        }
        matched[num] = fi
        f2r[fi].append(num)
        auto_fl[num] = fl

    for fl, comp in ordered_comps:
        rem = list(comp)
        if fl == "B" and rem:
            sup_fi = None
            sup_nested = None
            for fi in rem:
                for t, tx, ty, _, _ in txt_items:
                    if "給気室" in t and _pt_in_poly((tx, ty), faces[fi]["poly"]):
                        sup_fi = fi
                        sup_det = True
                        if faces[fi]["area"] >= 5.5:
                            sup_nested = (tx, ty)
                        break
                if sup_fi is not None:
                    break
            if sup_fi is None:
                sup_fi = min(rem, key=lambda fi: faces[fi]["area"])
            if sup_nested is not None:
                _reg(next_no, sup_fi, fl, sup_nested)
            else:
                _reg(next_no, sup_fi, fl)
                rem.remove(sup_fi)
            next_no += 1
            if rem:
                heat_fi = next(
                    (fi for fi in rem if any(
                        any(k in t for k in ("熱源室", "床下AC", "床下エアコン", "床下暖房", "放熱器"))
                        and _pt_in_poly((tx, ty), faces[fi]["poly"])
                        for t, tx, ty, _, _ in txt_items
                    )),
                    None,
                )
                if heat_fi is not None:
                    hs_det = True
                else:
                    heat_fi = max(rem, key=lambda fi: faces[fi]["area"])
                _reg(next_no, heat_fi, fl)
                rem.remove(heat_fi)
                next_no += 1
        rem.sort(key=lambda fi: (-round(faces[fi]["centroid"][1] / 1.8), round(faces[fi]["centroid"][0], 2)))
        for fi in rem:
            _reg(next_no, fi, fl)
            next_no += 1

    return best_name, dom_scale, faces, pts, circled, matched, f2r, {
        "auto_numbered": True,
        "supply_room_detected": sup_det,
        "heat_source_detected": hs_det,
        "floor_by_no": auto_fl,
    }


def _assign_room_names(rooms: dict[int, dict[str, Any]], texts: list[dict[str, Any]], layer_scales: dict[str, float]) -> None:
    cands: dict[int, list[tuple[int, float, str]]] = defaultdict(list)
    for t in texts:
        txt = unicodedata.normalize("NFKC", t["text"]).strip()
        if not txt or len(txt) > 22 or txt in CIRCLED:
            continue
        matched_lbl = None
        prio = 99
        for p_idx, (pat, canonical) in enumerate(ROOM_NAME_PATTERNS):
            if pat in txt:
                cl = re.sub(r"[（(]\d+(?:\.\d+)?[帖畳㎡].*?[）)]", "", txt).strip()
                cl = re.sub(r"[①-㊿]", "", cl).strip()
                matched_lbl = cl if 1 <= len(cl) <= 12 else canonical
                prio = p_idx
                break
        if not matched_lbl:
            continue
        k = _scale_of(layer_scales, t["layer"]) / 1000.0
        pt_m = (t["x"] * k, t["y"] * k)
        for num, r in rooms.items():
            if r["poly"] and _pt_in_poly(pt_m, r["poly"]):
                cands[num].append((prio, _dist(pt_m, tuple(r["marker_m"])), matched_lbl))
                break
    for num, r in rooms.items():
        fl = r.get("floor", "1F")
        if fl == "B":
            r["name"] = "給気室" if num == 1 else ("熱源室" if num == 2 else "床下")
            continue
        lst = cands.get(num)
        if lst:
            lst.sort(key=lambda x: (x[1] > 1.8, x[0], x[1]))
            chosen = lst[0][2]
            if any("玄関" in nm for _, _, nm in lst) and "玄関" not in chosen:
                chosen = f"玄関・{chosen}"
            r["name"] = chosen
        else:
            r["name"] = f"{fl}室{num}"


def _align_floor_offset(src_rooms: list[dict[str, Any]], dst_rooms: list[dict[str, Any]]) -> tuple[float, float, float]:
    src_polys = [r["poly"] for r in src_rooms if r["poly"]]
    dst_polys = [r["poly"] for r in dst_rooms if r["poly"]]
    if not src_polys or not dst_polys:
        return (0.0, 0.0, 0.0)
    sx0, sy0, sx1, sy1 = _poly_bbox([p for poly in src_polys for p in poly])
    dx0, dy0, dx1, dy1 = _poly_bbox([p for poly in dst_polys for p in poly])

    cand_set: set[tuple[int, int]] = set()
    cands: list[tuple[float, float]] = []

    def add_c(ox: float, oy: float) -> None:
        key = (round(ox * 25), round(oy * 25))
        if key not in cand_set:
            cand_set.add(key)
            cands.append((ox, oy))

    for sx in (sx0, sx1, (sx0 + sx1) * 0.5):
        for sy in (sy0, sy1, (sy0 + sy1) * 0.5):
            for dx in (dx0, dx1, (dx0 + dx1) * 0.5):
                for dy in (dy0, dy1, (dy0 + dy1) * 0.5):
                    add_c(dx - sx, dy - sy)
    s_ext = list({(round(p[0], 2), round(p[1], 2)) for r in src_rooms for a, b in r.get("ext_edges", []) for p in (a, b)})
    d_ext = list({(round(p[0], 2), round(p[1], 2)) for r in dst_rooms for a, b in r.get("ext_edges", []) for p in (a, b)})
    for sp in s_ext[:28]:
        for dp in d_ext[:28]:
            add_c(dp[0] - sp[0], dp[1] - sp[1])

    step = 0.455
    samples: list[tuple[float, float]] = []
    x = sx0 + step * 0.5
    while x < sx1:
        y = sy0 + step * 0.5
        while y < sy1:
            if any(_pt_in_poly((x, y), poly) for poly in src_polys):
                samples.append((x, y))
            y += step
        x += step
    if not samples:
        return (dx0 - sx0, dy0 - sy0, 0.0)

    d_wx = {round(a[0], 2) for r in dst_rooms for a, b in r.get("ext_edges", []) if abs(a[0] - b[0]) < 0.05}
    d_wy = {round(a[1], 2) for r in dst_rooms for a, b in r.get("ext_edges", []) if abs(a[1] - b[1]) < 0.05}
    s_wx = {round(a[0], 2) for r in src_rooms for a, b in r.get("ext_edges", []) if abs(a[0] - b[0]) < 0.05}
    s_wy = {round(a[1], 2) for r in src_rooms for a, b in r.get("ext_edges", []) if abs(a[1] - b[1]) < 0.05}

    best_score = -1.0
    best_off = (dx0 - sx0, dy0 - sy0)
    best_cov = 0.0
    for ox, oy in cands:
        if sx1 + ox <= dx0 or dx1 <= sx0 + ox or sy1 + oy <= dy0 or dy1 <= sy0 + oy:
            continue
        hits = 0
        for px, py in samples:
            qx, qy = px + ox, py + oy
            if dx0 - 0.05 <= qx <= dx1 + 0.05 and dy0 - 0.05 <= qy <= dy1 + 0.05:
                if any(_pt_in_poly((qx, qy), dp) for dp in dst_polys):
                    hits += 1
        cov = hits / len(samples)
        wx_m = sum(1 for wx in s_wx if any(abs((wx + ox) - dx) <= 0.06 for dx in d_wx))
        wy_m = sum(1 for wy in s_wy if any(abs((wy + oy) - dy) <= 0.06 for dy in d_wy))
        sc = cov * 100.0 + (wx_m + wy_m) * 1.5
        if sc > best_score:
            best_score, best_off, best_cov = sc, (ox, oy), cov
    return (best_off[0], best_off[1], round(best_cov, 3))


def _compute_cross_floor_overlaps(geom: dict[str, Any]) -> dict[str, Any]:
    rooms = geom["rooms"]
    f_by = {f["floor"]: f["rooms"] for f in geom["floors"]}
    alignments: dict[str, dict[str, Any]] = {}
    overlaps: list[dict[str, Any]] = []

    def pair_fl(src_name: str, dst_name: str, kind: str) -> None:
        if src_name not in f_by or dst_name not in f_by:
            return
        src_list = [rooms[n] for n in f_by[src_name] if rooms[n]["poly"]]
        dst_list = [rooms[n] for n in f_by[dst_name] if rooms[n]["poly"]]
        ox, oy, cov = _align_floor_offset(src_list, dst_list)
        alignments[f"{src_name}->{dst_name}"] = {"dx_m": round(ox, 4), "dy_m": round(oy, 4), "coverage": cov}
        for sr in src_list:
            shifted = [(p[0] + ox, p[1] + oy) for p in sr["poly"]]
            for dr in dst_list:
                area = poly_intersection_area(shifted, dr["poly"])
                if area >= 0.08:
                    overlaps.append({
                        "kind": kind,
                        "a": min(sr["no"], dr["no"]),
                        "b": max(sr["no"], dr["no"]),
                        "lower": sr["no"] if kind == "B-1F" else dr["no"],
                        "upper": dr["no"] if kind == "B-1F" else sr["no"],
                        "area_m2": round(area, 3),
                    })

    pair_fl("B", "1F", "B-1F")
    pair_fl("2F", "1F", "1F-2F")
    return {"alignments": alignments, "overlaps": overlaps}


def _extract_polygons(layer_scales: dict[str, float], texts: list[dict[str, Any]], lines: list[dict[str, Any]]) -> dict[str, Any]:
    circled = _get_active_circled(texts, layer_scales)
    auto_meta: dict[str, Any] = {"auto_numbered": False}
    if len(circled) < 4:
        disc = _auto_discover_unmarked_blocks(layer_scales, texts, lines)
        if disc is None:
            return {"ok": False, "reason": "No circled room markers or closed block polygons found", "rooms": {}, "floors": []}
        best_name, dom_scale, faces, pts, circled, matched, f2r, auto_meta = disc
        dom_k = dom_scale / 1000.0
        c_m = {num: (c["x"] * dom_k, c["y"] * dom_k) for num, c in circled.items()}
    else:
        c_xs = [c["x"] for c in circled.values()]
        c_ys = [c["y"] for c in circled.values()]
        bx0, bx1 = min(c_xs) - 100.0, max(c_xs) + 100.0
        by0, by1 = min(c_ys) - 100.0, max(c_ys) + 100.0
        scales_used = [_scale_of(layer_scales, c["layer"]) for c in circled.values()]
        dom_scale = max(set(scales_used), key=scales_used.count) if scales_used else 100.0
        dom_k = dom_scale / 1000.0
        c_m = {num: (c["x"] * (_scale_of(layer_scales, c["layer"]) / 1000.0), c["y"] * (_scale_of(layer_scales, c["layer"]) / 1000.0)) for num, c in circled.items()}

        by_lay: dict[str, list[tuple[tuple[float, float], tuple[float, float]]]] = defaultdict(list)
        by_lay_col: dict[tuple[str, int], list[tuple[tuple[float, float], tuple[float, float]]]] = defaultdict(list)
        for ln in lines:
            col = ln["color"]
            if col not in _BLOCK_COLORS:
                continue
            s, t = ln["s"], ln["t"]
            if not ((bx0 <= s[0] <= bx1 and by0 <= s[1] <= by1) or (bx0 <= t[0] <= bx1 and by0 <= t[1] <= by1)):
                continue
            lid = ln["layer"]
            k = _scale_of(layer_scales, lid) / 1000.0
            seg_m = ((s[0] * k, s[1] * k), (t[0] * k, t[1] * k))
            by_lay[lid].append(seg_m)
            by_lay_col[(lid, col)].append(seg_m)

        cands: list[tuple[str, list[tuple[tuple[float, float], tuple[float, float]]]]] = []
        for lid, segs in by_lay.items():
            if 6 <= len(segs) <= 320:
                cands.append((f"lay:{lid}", segs))
        for lc, segs in by_lay_col.items():
            if 6 <= len(segs) <= 320:
                cands.append((f"lc:{lc[0]}:{lc[1]}", segs))

        best = None
        for cname, segs in cands:
            faces_c, pts_c = find_minimal_faces(segs, tol=0.045)
            if not faces_c:
                continue
            matched_c: dict[int, int] = {}
            f2r_c: dict[int, list[int]] = defaultdict(list)
            for num, pt in c_m.items():
                encl = [(fi, f["area"]) for fi, f in enumerate(faces_c) if _pt_in_poly(pt, f["poly"])]
                if encl:
                    fi = min(encl, key=lambda x: x[1])[0]
                    matched_c[num] = fi
                    f2r_c[fi].append(num)
            uniq = sum(1 for rms in f2r_c.values() if len(rms) == 1)
            sc = len(matched_c) * 12 + uniq * 6 - abs(len(faces_c) - len(circled))
            if best is None or sc > best[0]:
                best = (sc, cname, faces_c, pts_c, matched_c, f2r_c)
        if best is None:
            return {"ok": False, "reason": "No closed block polygons found", "rooms": {}, "floors": []}
        _, best_name, faces, pts, matched, f2r = best

    e_cnt: dict[tuple[int, int], int] = defaultdict(int)
    for f in faces:
        for ed in f["edges"]:
            e_cnt[ed] += 1

    rooms: dict[int, dict[str, Any]] = {}
    nested_sup: list[tuple[int, int]] = []
    for num in sorted(circled.keys()):
        c = circled[num]
        if num not in matched:
            rooms[num] = {
                "no": num, "marker_jww": [round(c["x"], 2), round(c["y"], 2)],
                "marker_m": [round(c_m[num][0], 3), round(c_m[num][1], 3)],
                "poly": [], "area_m2": 0.0, "perim_m": 0.0, "ext_len_m": 0.0,
                "ext_edges": [], "shared_edges": {}, "shared_edge_geoms": {}, "matched_face": False,
            }
            continue
        fi = matched[num]
        f = faces[fi]
        if len(f2r[fi]) > 1 and 1 in f2r[fi] and num == 1:
            host = next(r for r in f2r[fi] if r != 1)
            nested_sup.append((1, host))
        ext_len = 0.0
        ext_edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
        vids = f["vids"]
        for k_i in range(len(vids)):
            u, v = vids[k_i], vids[(k_i + 1) % len(vids)]
            ed = (min(u, v), max(u, v))
            if e_cnt[ed] == 1:
                ext_len += _dist(pts[u], pts[v])
                ext_edges.append((pts[u], pts[v]))
        rooms[num] = {
            "no": num, "face_idx": fi,
            "marker_jww": [round(c["x"], 2), round(c["y"], 2)],
            "marker_m": [round(c_m[num][0], 3), round(c_m[num][1], 3)],
            "poly": f["poly"],
            "centroid_m": [round(f["centroid"][0], 3), round(f["centroid"][1], 3)],
            "centroid_jww": [round(f["centroid"][0] / dom_k, 2), round(f["centroid"][1] / dom_k, 2)],
            "area_m2": round(f["area"], 3), "perim_m": round(f["perim"], 3),
            "ext_len_m": round(ext_len, 3), "ext_edges": ext_edges,
            "shared_edges": {}, "shared_edge_geoms": {}, "matched_face": True,
        }

    m_nums = [n for n, r in rooms.items() if r["matched_face"]]
    for i in range(len(m_nums)):
        for j in range(i + 1, len(m_nums)):
            na, nb = m_nums[i], m_nums[j]
            fa, fb = rooms[na]["face_idx"], rooms[nb]["face_idx"]
            if fa == fb:
                continue
            common = faces[fa]["edges"] & faces[fb]["edges"]
            if common:
                length = sum(_dist(pts[u], pts[v]) for u, v in common)
                geoms = [(pts[u], pts[v]) for u, v in common]
                rooms[na]["shared_edges"][nb] = round(length, 3)
                rooms[nb]["shared_edges"][na] = round(length, 3)
                rooms[na]["shared_edge_geoms"][nb] = geoms
                rooms[nb]["shared_edge_geoms"][na] = geoms

    for sup_no, host_no in nested_sup:
        mx, my = c_m[sup_no]
        half = 0.455
        sup_poly = [(mx - half, my - half), (mx + half, my - half), (mx + half, my + half), (mx - half, my + half)]
        sup_area = 0.828
        rooms[sup_no]["poly"] = sup_poly
        rooms[sup_no]["area_m2"] = sup_area
        rooms[sup_no]["perim_m"] = 3.64
        rooms[sup_no]["ext_len_m"] = 0.0
        rooms[sup_no]["ext_edges"] = []
        rooms[sup_no]["shared_edges"] = {host_no: 3.64}
        rooms[sup_no]["shared_edge_geoms"] = {host_no: [(sup_poly[0], sup_poly[1])]}
        rooms[host_no]["area_m2"] = round(max(0.5, rooms[host_no]["area_m2"] - sup_area), 3)
        rooms[host_no]["shared_edges"][sup_no] = 3.64
        rooms[host_no]["shared_edge_geoms"][sup_no] = [(sup_poly[0], sup_poly[1])]

    seen: set[int] = set()
    comps: list[list[int]] = []
    for n in sorted(rooms.keys()):
        if n in seen or not rooms[n]["matched_face"]:
            continue
        comp: list[int] = []
        stk = [n]
        seen.add(n)
        while stk:
            cur = stk.pop()
            comp.append(cur)
            for nb in rooms[cur]["shared_edges"]:
                if nb not in seen:
                    seen.add(nb)
                    stk.append(nb)
        comp.sort()
        comps.append(comp)
    comps.sort(key=lambda c: c[0])

    fl_labels = ["B", "1F", "2F", "3F"]
    auto_fl_map = auto_meta.get("floor_by_no") or {}
    floors: list[dict[str, Any]] = []
    for idx, comp in enumerate(comps):
        fl_name = auto_fl_map.get(comp[0]) or (fl_labels[idx] if idx < len(fl_labels) else f"{idx}F")
        tot_a = round(sum(rooms[r]["area_m2"] for r in comp), 2)
        all_p = [p for r in comp for p in rooms[r]["poly"]]
        bb = _poly_bbox(all_p) if all_p else (0.0, 0.0, 0.0, 0.0)
        floors.append({"floor": fl_name, "rooms": comp, "area_m2": tot_a, "bbox_m": [round(x, 3) for x in bb]})
        for r in comp:
            rooms[r]["floor"] = fl_name

    _assign_room_names(rooms, texts, layer_scales)
    return {
        "ok": True,
        "block_layer": best_name,
        "scale": dom_scale,
        "rooms": rooms,
        "floors": floors,
        "matched_count": sum(1 for r in rooms.values() if r["matched_face"]),
        "total_circled": len(circled),
        "auto_numbered": bool(auto_meta.get("auto_numbered")),
    }


def _parse_legend_and_levels(texts: list[dict[str, Any]], floors: list[dict[str, Any]]) -> dict[str, Any]:
    has_2f = any(f["floor"] == "2F" for f in floors)
    legend: dict[str, Any] = {
        "grille_specs": [],
        "return_spec": None,
        "transom_w_m": 0.75,
        "transom_h_m": 0.05,
        "transom_z_rel": 2.20,
        "exhaust_z_m": 7.0 if has_2f else 5.5,
        "crawl_h_m": 0.40,
        "ch_1f_m": 2.40,
        "ch_2f_m": 2.40,
        "interfloor_h_m": 0.40,
        "fl1_m": 0.545,
        "fl2_m": 3.475,
        "foundation_type": "open",
    }
    level_ys: dict[str, list[float]] = defaultdict(list)
    ch_vals: list[float] = []
    explicit_fl1 = False

    yv_map = {
        "15079": (150, 800, 0.0350),
        "N15079": (150, 800, 0.0340),
        "150170": (150, 1700, 0.0750),
        "N150170": (150, 1700, 0.0760),
        "7530": (75, 300, 0.0045),
        "7560": (75, 600, 0.0086),
        "7590": (75, 900, 0.0129),
    }

    for t in texts:
        if not (-270.0 <= t["x"] <= 270.0 and -215.0 <= t["y"] <= 190.0):
            continue
        txt = t["text"]
        if "布基礎" in txt or "ぬのきそ" in txt:
            legend["foundation_type"] = "nuno"
        if "床ガラリ" in txt or "ガラリ:" in txt or "ガラリ：" in txt or "YV-" in txt.upper():
            myv = re.search(r"YV[-_]?(N?150170|N?15079|7590|7560|7530)", txt.upper())
            if myv:
                w_mm, l_mm, aa = yv_map[myv.group(1)]
                ma = re.search(r"[αa]A\s*[=＝]\s*(\d+(?:\.\d+)?)", txt)
                if ma:
                    raw_aa = float(ma.group(1))
                    aa = raw_aa / 10000.0 if raw_aa > 1.0 else raw_aa
                if not any(s["w_mm"] == w_mm and s["l_mm"] == l_mm for s in legend["grille_specs"]):
                    legend["grille_specs"].append({"w_mm": w_mm, "l_mm": l_mm, "alpha_a": round(aa, 4), "label": txt[:40]})
                continue
            m = re.search(r"W?\s*(\d{2,3})\s*[*×xX]\s*L?\s*(\d{3,4})", txt)
            if m:
                w_mm, l_mm = int(m.group(1)), int(m.group(2))
                ma = re.search(r"[αa]A\s*[=＝]\s*(\d+(?:\.\d+)?)", txt)
                if ma:
                    raw_aa = float(ma.group(1))
                    aa = raw_aa / 10000.0 if raw_aa > 1.0 else raw_aa
                elif w_mm >= 140 and l_mm >= 1600:
                    aa = 0.0750
                elif w_mm >= 140 and l_mm >= 780:
                    aa = 0.0350
                elif w_mm >= 140 and l_mm >= 680:
                    aa = 0.0310
                elif w_mm >= 140 and l_mm >= 580:
                    aa = 0.0250
                elif w_mm <= 110 and l_mm >= 850:
                    aa = 0.0129
                elif w_mm <= 110 and l_mm <= 660:
                    aa = 0.0086
                else:
                    aa = round((w_mm / 1000.0) * (l_mm / 1000.0) * 0.25, 4)
                if not any(s["w_mm"] == w_mm and s["l_mm"] == l_mm for s in legend["grille_specs"]):
                    legend["grille_specs"].append({"w_mm": w_mm, "l_mm": l_mm, "alpha_a": round(aa, 4), "label": txt[:40]})
        if "リタン開口" in txt or "リターン開口" in txt:
            if "階段" in txt or "蹴込" in txt:
                legend["return_spec"] = {"stair_risers": 5, "alpha_a": 0.18, "label": txt[:45]}
            else:
                m = re.search(r"W?\s*([\d,]{3,5})\s*[*×xX]\s*L?\s*([\d,]{3,5})", txt)
                ma = re.search(r"[αa]A\s*[=＝]\s*(\d+(?:\.\d+)?)", txt)
                if m:
                    w_mm, l_mm = int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
                    raw_aa = float(ma.group(1)) if ma else None
                    aa = (raw_aa / 10000.0 if raw_aa > 1.0 else raw_aa) if raw_aa is not None else round((w_mm / 1000.0) * (l_mm / 1000.0) * 0.36, 4)
                    legend["return_spec"] = {"w_mm": w_mm, "l_mm": l_mm, "alpha_a": round(aa, 4), "label": txt[:45]}
        if "室間開口" in txt and ("h=" in txt.lower() or "w=" in txt.lower()):
            mh = re.search(r"[hH]\s*=\s*(\d+)", txt)
            mw = re.search(r"[wW]\s*=\s*(\d+)", txt)
            mz = re.search(r"FL\s*\+\s*(\d[\d,]*)", txt)
            if mh:
                legend["transom_h_m"] = int(mh.group(1)) / 1000.0
            if mw:
                legend["transom_w_m"] = int(mw.group(1)) / 1000.0
            if mz:
                legend["transom_z_rel"] = int(mz.group(1).replace(",", "")) / 1000.0
        if "排気塔高" in txt or "換気塔高" in txt or "排気高" in txt:
            m = re.search(r"(\d,\d{3}|\d{4})", txt)
            if m:
                legend["exhaust_z_m"] = round(int(m.group(1).replace(",", "")) / 1000.0, 2)
        if "CH" in txt or "天井高" in txt:
            m = re.search(r"(?:CH|天井高)\s*[=＝:：]?\s*(\d,\d{3}|\d{4})", txt)
            if m:
                v = int(m.group(1).replace(",", "")) / 1000.0
                if 2.0 <= v <= 4.5:
                    ch_vals.append(v)
        if txt in ("設計GL", "GL", "▼設計GL", "▼GL"):
            level_ys["GL"].append(t["y"])
        elif txt in ("1FL", "▼1FL", "1F FL") or re.search(r"\+\d+\s*1FL", txt):
            level_ys["1FL"].append(t["y"])
            m = re.search(r"\+(\d{3,4})\s*1FL", txt)
            if m:
                legend["fl1_m"] = round(int(m.group(1)) / 1000.0, 3)
                explicit_fl1 = True
        elif re.search(r"GL\s*\+\s*([\d,]{3,5})", txt):
            mg = re.search(r"GL\s*\+\s*([\d,]{3,5})", txt)
            gv = int(mg.group(1).replace(",", ""))
            if 350 <= gv <= 800:
                legend["fl1_m"] = round(gv / 1000.0, 3)
                explicit_fl1 = True
        elif txt in ("2FL", "▼2FL", "2F FL"):
            level_ys["2FL"].append(t["y"])
        elif "排気高" in txt or "自然換気用排気塔" in txt or "自然排気塔" in txt:
            level_ys["EXH"].append(t["y"])

    if not explicit_fl1 and level_ys["GL"] and level_ys["1FL"]:
        best_dy = min((abs(y1 - y0) for y0 in level_ys["GL"] for y1 in level_ys["1FL"] if 2.0 <= abs(y1 - y0) <= 12.0), default=None)
        if best_dy is not None:
            legend["fl1_m"] = round(best_dy * 0.1, 3)
    if level_ys["1FL"] and level_ys["2FL"]:
        best_dy = min((abs(y2 - y1) for y1 in level_ys["1FL"] for y2 in level_ys["2FL"] if 20.0 <= abs(y2 - y1) <= 38.0), default=None)
        if best_dy is not None:
            legend["fl2_m"] = round(legend["fl1_m"] + best_dy * 0.1, 3)
    if level_ys["GL"] and level_ys["EXH"] and legend["exhaust_z_m"] in (5.5, 7.0):
        best_dy = min((abs(ye - y0) for y0 in level_ys["GL"] for ye in level_ys["EXH"] if 35.0 <= abs(ye - y0) <= 105.0), default=None)
        if best_dy is not None:
            legend["exhaust_z_m"] = round(best_dy * 0.1, 2)
    hab_ch_vals = [v for v in ch_vals if 2.35 <= v <= 2.65]
    if hab_ch_vals:
        hab_ch_vals.sort()
        legend["ch_1f_m"] = round(hab_ch_vals[len(hab_ch_vals) // 2], 2)
    if not legend["grille_specs"]:
        legend["grille_specs"] = [
            {"w_mm": 150, "l_mm": 800, "alpha_a": 0.0350, "label": "default 150x800 (YV-15079)"},
            {"w_mm": 75, "l_mm": 600, "alpha_a": 0.0086, "label": "default 75x600 (YV-7560)"},
        ]
    return legend


def _detect_green_rects(lines: list[dict[str, Any]], layer_scales: dict[str, float], target_rooms: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not target_rooms:
        return [], []
    bx0, by0, bx1, by1 = _poly_bbox([p for r in target_rooms for p in r["poly"]])
    bx0 -= 0.5; by0 -= 0.5; bx1 += 0.5; by1 += 0.5
    segs_by_lay: dict[str, list[tuple[tuple[float, float], tuple[float, float], float]]] = defaultdict(list)
    for ln in lines:
        if ln["color"] != 3:
            continue
        lid = ln["layer"]
        k = _scale_of(layer_scales, lid) / 1000.0
        s = (ln["s"][0] * k, ln["s"][1] * k)
        t = (ln["t"][0] * k, ln["t"][1] * k)
        L = _dist(s, t)
        if 0.04 <= L <= 1.60 and bx0 <= (s[0] + t[0]) * 0.5 <= bx1 and by0 <= (s[1] + t[1]) * 0.5 <= by1:
            segs_by_lay[lid].append((s, t, L))

    grilles: list[dict[str, Any]] = []
    returns: list[dict[str, Any]] = []
    for lid, segs in segs_by_lay.items():
        if len(segs) < 2 or len(segs) > 240:
            continue
        n = len(segs)
        par = list(range(n))

        def find(x: int) -> int:
            while par[x] != x:
                par[x] = par[par[x]]
                x = par[x]
            return x

        for i in range(n):
            a0, a1, la = segs[i]
            ax0, ax1 = min(a0[0], a1[0]) - 0.12, max(a0[0], a1[0]) + 0.12
            ay0, ay1 = min(a0[1], a1[1]) - 0.12, max(a0[1], a1[1]) + 0.12
            ux, uy = (a1[0] - a0[0]) / max(la, 1e-6), (a1[1] - a0[1]) / max(la, 1e-6)
            for j in range(i + 1, n):
                b0, b1, lb = segs[j]
                if max(b0[0], b1[0]) < ax0 or min(b0[0], b1[0]) > ax1 or max(b0[1], b1[1]) < ay0 or min(b0[1], b1[1]) > ay1:
                    continue
                if min(_dist(a0, b0), _dist(a0, b1), _dist(a1, b0), _dist(a1, b1)) <= 0.045:
                    ra, rb = find(i), find(j)
                    if ra != rb:
                        par[ra] = rb
                    continue
                if abs(la - lb) <= 0.06 and lb >= 0.35:
                    vx, vy = (b1[0] - b0[0]) / max(lb, 1e-6), (b1[1] - b0[1]) / max(lb, 1e-6)
                    if abs(ux * vx + uy * vy) >= 0.985:
                        ma = ((a0[0] + a1[0]) * 0.5, (a0[1] + a1[1]) * 0.5)
                        mb = ((b0[0] + b1[0]) * 0.5, (b0[1] + b1[1]) * 0.5)
                        dxm, dym = mb[0] - ma[0], mb[1] - ma[1]
                        if abs(dxm * ux + dym * uy) <= 0.06 and abs(dxm * (-uy) + dym * ux) <= 0.095:
                            ra, rb = find(i), find(j)
                            if ra != rb:
                                par[ra] = rb

        clusters: dict[int, list[int]] = defaultdict(list)
        for i in range(n):
            clusters[find(i)].append(i)
        for idxs in clusters.values():
            if len(idxs) < 2 or len(idxs) > 40:
                continue
            pts = [p for i in idxs for p in (segs[i][0], segs[i][1])]
            ls, lt, ll = segs[max(idxs, key=lambda ii: segs[ii][2])]
            if ll > 1e-6:
                ox, oy = (lt[0] - ls[0]) / ll, (lt[1] - ls[1]) / ll
                us = [p[0] * ox + p[1] * oy for p in pts]
                vs = [p[0] * (-oy) + p[1] * ox for p in pts]
                w, l = min(max(us) - min(us), max(vs) - min(vs)), max(max(us) - min(us), max(vs) - min(vs))
                uc, vc = (min(us) + max(us)) * 0.5, (min(vs) + max(vs)) * 0.5
                cx, cy = uc * ox - vc * oy, uc * oy + vc * ox
            else:
                x0, y0, x1, y1 = _poly_bbox(pts)
                w, l = min(x1 - x0, y1 - y0), max(x1 - x0, y1 - y0)
                cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
            r_no = next((r["no"] for r in target_rooms if _pt_in_poly((cx, cy), r["poly"])), None)
            if r_no is None:
                best_d = 0.16
                for r in target_rooms:
                    poly = r["poly"]
                    for pi in range(len(poly)):
                        de = _pt_to_seg_dist((cx, cy), poly[pi], poly[(pi + 1) % len(poly)])
                        if de < best_d:
                            best_d, r_no = de, r["no"]
            if r_no is None:
                continue
            if 0.02 <= w <= 0.24 and 0.48 <= l <= 1.05:
                grilles.append({"room_1f": r_no, "x_m": cx, "y_m": cy, "w_mm": round(w * 1000), "l_mm": round(l * 1000), "layer": lid})
            elif 0.05 <= w <= 0.24 and 1.05 < l <= 2.20:
                n_sub = max(2, round(l / 0.80))
                for _ in range(n_sub):
                    grilles.append({"room_1f": r_no, "x_m": cx, "y_m": cy, "w_mm": round(w * 1000), "l_mm": round((l / n_sub) * 1000), "layer": lid})
            elif len(idxs) >= 4 and 0.25 <= w <= 1.15 and 0.45 <= l <= 1.50:
                returns.append({"room_1f": r_no, "x_m": cx, "y_m": cy, "w_mm": round(w * 1000), "l_mm": round(l * 1000), "layer": lid})

    # Filter out architectural fixture false positives (e.g. layer 2:7) once dedicated ventilation layer(s) dominate
    lay_g_cnt: dict[str, int] = defaultdict(int)
    for g in grilles:
        lay_g_cnt[g["layer"]] += 1
    dom_g_layers = {lay for lay, cnt in lay_g_cnt.items() if cnt >= 2}
    if any(l.endswith(":9") for l in dom_g_layers):
        dom_g_layers |= {l for l in lay_g_cnt if l.endswith(":9")}
    if sum(lay_g_cnt[l] for l in dom_g_layers) >= 4:
        grilles = [g for g in grilles if g["layer"] in dom_g_layers]
        returns = [r for r in returns if r["layer"] in dom_g_layers]

    def _dedup(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for it in items:
            if not any(o["layer"] != it["layer"] and math.hypot(it["x_m"] - o["x_m"], it["y_m"] - o["y_m"]) < 0.25 for o in out):
                out.append(it)
        return out

    return _dedup(grilles), _dedup(returns)


def _detect_closed_box_grilles(
    lines: list[dict[str, Any]],
    layer_scales: dict[str, float],
    target_rooms: list[dict[str, Any]],
    legend: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not target_rooms:
        return [], []
    bx0, by0, bx1, by1 = _poly_bbox([p for r in target_rooms for p in r["poly"]])
    bx0 -= 0.4; by0 -= 0.4; bx1 += 0.4; by1 += 0.4

    g_targets: list[tuple[float, float, float, int]] = []
    for gs in legend.get("grille_specs", []):
        w, l, aa = gs["w_mm"] / 1000.0, gs["l_mm"] / 1000.0, float(gs["alpha_a"])
        if 0.14 <= w <= 0.16 and 0.78 <= l <= 0.82:
            g_targets.append((0.165, 0.807, aa, 0))
        if 0.07 <= w <= 0.085 and 0.58 <= l <= 0.62:
            g_targets.append((0.090, 0.625, aa, 0))
        g_targets.append((w, l, aa, 1))
    g_targets.sort(key=lambda x: x[3])

    r_targets: list[tuple[float, float, float]] = []
    rs = legend.get("return_spec")
    if rs and rs.get("w_mm") and rs.get("l_mm"):
        w_r, l_r = min(rs["w_mm"], rs["l_mm"]) / 1000.0, max(rs["w_mm"], rs["l_mm"]) / 1000.0
        if w_r >= 0.22 and l_r >= 0.45:
            r_targets.append((w_r, l_r, float(rs.get("alpha_a", 0.13))))

    by_lc: dict[tuple[str, int], list[tuple[tuple[float, float], tuple[float, float], float, float, float, float, float]]] = defaultdict(list)
    for ln in lines:
        col = ln["color"]
        if col in (6, 8):
            continue
        lid = ln["layer"]
        k = _scale_of(layer_scales, lid) / 1000.0
        s = (ln["s"][0] * k, ln["s"][1] * k)
        t = (ln["t"][0] * k, ln["t"][1] * k)
        L = _dist(s, t)
        if not (0.04 <= L <= 1.55):
            continue
        mx, my = (s[0] + t[0]) * 0.5, (s[1] + t[1]) * 0.5
        if bx0 <= mx <= bx1 and by0 <= my <= by1:
            by_lc[(lid, col)].append((s, t, L, (t[0] - s[0]) / L, (t[1] - s[1]) / L, mx, my))

    raw_g: list[dict[str, Any]] = []
    ret_out: list[dict[str, Any]] = []
    for (lid, _), segs in by_lc.items():
        grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for idx, seg in enumerate(segs):
            grid[(int(math.floor(seg[5] * 2)), int(math.floor(seg[6] * 2)))].append(idx)
        for i, (_, _, l1, ux1, uy1, mx1, my1) in enumerate(segs):
            m_g = [tg for tg in g_targets if abs(l1 - tg[1]) <= 0.022]
            m_r = [tr for tr in r_targets if abs(l1 - tr[1]) <= 0.045]
            if not m_g and not m_r:
                continue
            gx, gy = int(math.floor(mx1 * 2)), int(math.floor(my1 * 2))
            cand_js = [j for dx in (-1, 0, 1) for dy in (-1, 0, 1) for j in grid.get((gx + dx, gy + dy), ())]
            for j in cand_js:
                if j <= i:
                    continue
                _, _, l2, ux2, uy2, mx2, my2 = segs[j]
                if abs(l1 - l2) > 0.018 or abs(ux1 * ux2 + uy1 * uy2) < 0.995:
                    continue
                dxm, dym = mx2 - mx1, my2 - my1
                d_perp = abs(dxm * (-uy1) + dym * ux1)
                if abs(dxm * ux1 + dym * uy1) > 0.025:
                    continue
                hit_g = next((tg for tg in m_g if abs(d_perp - tg[0]) <= 0.018), None)
                hit_r = None if hit_g else next((tr for tr in m_r if abs(d_perp - tr[0]) <= 0.040), None)
                if not hit_g and not hit_r:
                    continue
                cx, cy = (mx1 + mx2) * 0.5, (my1 + my2) * 0.5
                end_pos: set[int] = set()
                for ki in cand_js:
                    if ki in (i, j):
                        continue
                    _, _, lk, uxk, uyk, mxk, myk = segs[ki]
                    if abs(ux1 * uxk + uy1 * uyk) > 0.10 or abs(lk - d_perp) > 0.025:
                        continue
                    rx, ry = mxk - cx, myk - cy
                    lu, lv = rx * ux1 + ry * uy1, abs(rx * (-uy1) + ry * ux1)
                    if lv <= 0.028 and abs(abs(lu) - l1 * 0.5) <= 0.028:
                        end_pos.add(1 if lu > 0 else -1)
                if len(end_pos) < 2:
                    continue
                r_no = next((r["no"] for r in target_rooms if _pt_in_poly((cx, cy), r["poly"])), None)
                if r_no is None:
                    best_d = 0.16
                    for r in target_rooms:
                        poly = r["poly"]
                        for pi in range(len(poly)):
                            de = _pt_to_seg_dist((cx, cy), poly[pi], poly[(pi + 1) % len(poly)])
                            if de < best_d:
                                best_d, r_no = de, r["no"]
                if r_no is None:
                    continue
                if hit_g:
                    raw_g.append({"room_1f": r_no, "x_m": cx, "y_m": cy, "w_mm": round(d_perp * 1000), "l_mm": round(l1 * 1000), "alpha_a_hint": hit_g[2], "prio": hit_g[3], "layer": lid})
                elif hit_r and not any(math.hypot(cx - o["x_m"], cy - o["y_m"]) < 0.25 for o in ret_out):
                    ret_out.append({"room_1f": r_no, "x_m": cx, "y_m": cy, "w_mm": round(d_perp * 1000), "l_mm": round(l1 * 1000), "layer": lid})

    flange_hits = [g for g in raw_g if g["prio"] == 0]
    pool = flange_hits if len(flange_hits) >= 4 else raw_g
    g_out: list[dict[str, Any]] = []
    for g in sorted(pool, key=lambda x: x["prio"]):
        if not any(math.hypot(g["x_m"] - o["x_m"], g["y_m"] - o["y_m"]) < 0.16 for o in g_out):
            g_out.append(g)
    return g_out, ret_out


def _decode_sash_dims(text: str) -> tuple[float, float, float] | None:
    s = re.sub(r"\s+", "", str(text)).upper()
    m_wh = re.search(r"W?(\d{3,4})\s*[×X*]\s*H?(\d{3,4})", s)
    if m_wh:
        w_mm, h_mm = int(m_wh.group(1)), int(m_wh.group(2))
        if 200 <= w_mm <= 4500 and 200 <= h_mm <= 3200:
            return (round(w_mm / 1000.0, 3), round(h_mm / 1000.0, 3), round((w_mm / 1000.0) * (h_mm / 1000.0), 4))
    m6 = re.search(r"(?:^|[-_A-Z])(\d{3})(\d{3})(?:$|[^0-9])", s)
    if m6:
        w_mm, h_mm = int(m6.group(1)) * 10, int(m6.group(2)) * 10
        if 250 <= w_mm <= 3600 and 200 <= h_mm <= 2600:
            return (round(w_mm / 1000.0, 3), round(h_mm / 1000.0, 3), round((w_mm / 1000.0) * (h_mm / 1000.0), 4))
    m5 = re.search(r"(?:^|[-_A-Z])(\d{3})(\d{2})(?:$|[^0-9])", s)
    if m5:
        w_mm, h_mm = int(m5.group(1)) * 10, int(m5.group(2)) * 100
        if 250 <= w_mm <= 3600 and 200 <= h_mm <= 2600:
            return (round(w_mm / 1000.0, 3), round(h_mm / 1000.0, 3), round((w_mm / 1000.0) * (h_mm / 1000.0), 4))
    return None


def _measure_gap(edge_geoms: list[tuple[tuple[float, float], tuple[float, float]]], wall_segs: list[tuple[tuple[float, float], tuple[float, float]]], perp_tol: float, min_gap: float, sum_mode: bool) -> float:
    acc = 0.0
    for a, b in edge_geoms:
        el = _dist(a, b)
        if el < min_gap:
            continue
        ux, uy = (b[0] - a[0]) / el, (b[1] - a[1]) / el
        cov: list[tuple[float, float]] = []
        for s, t in wall_segs:
            vx, vy = t[0] - s[0], t[1] - s[1]
            wl = math.hypot(vx, vy)
            if wl < 0.20 or abs((vx * ux + vy * uy) / wl) < 0.94:
                continue
            if abs((s[0] - a[0]) * (-uy) + (s[1] - a[1]) * ux) > perp_tol:
                continue
            p0 = (s[0] - a[0]) * ux + (s[1] - a[1]) * uy
            p1 = (t[0] - a[0]) * ux + (t[1] - a[1]) * uy
            lo, hi = max(0.0, min(p0, p1)), min(el, max(p0, p1))
            if hi - lo > 0.06:
                cov.append((lo, hi))
        if not cov:
            acc = (acc + el) if sum_mode else max(acc, el)
        else:
            cov.sort()
            merged = [cov[0]]
            for lo, hi in cov[1:]:
                if lo <= merged[-1][1] + 0.07:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
                else:
                    merged.append((lo, hi))
            cur = 0.0
            for lo, hi in merged:
                g = lo - cur
                if sum_mode:
                    if g >= 0.25:
                        acc += g
                else:
                    acc = max(acc, g)
                cur = hi
            g = el - cur
            if sum_mode:
                if g >= 0.25:
                    acc += g
            else:
                acc = max(acc, g)
    return round(acc, 2)


def extract_block_plot(
    building_ir: dict[str, Any],
    uval: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Detect and extract a complete BAQOOL Type B block-plot `house_spec` from `building_ir`.

    Returns `None` if the drawing is not a valid Type B ventilation/block plot (so caller
    uses architectural Mode A cleanly).
    """
    pp = building_ir.get("planPrimitives")
    if not pp or not (pp.get("lines") or []):
        return None
    layer_scales, texts, lines, circles = _load_ir_primitives(building_ir)
    if not lines or not texts:
        return None

    geom = _extract_polygons(layer_scales, texts, lines)
    if not geom.get("ok"):
        return None
    fl_names = {f["floor"] for f in geom["floors"]}
    if "B" not in fl_names or "1F" not in fl_names or geom["matched_count"] < 5:
        return None

    cross = _compute_cross_floor_overlaps(geom)
    b1_cov = float(((cross.get("alignments") or {}).get("B->1F") or {}).get("coverage", 0.0))
    if b1_cov < 0.70:
        return None

    params = params or {}
    cond_p = params.get("conditions") if isinstance(params.get("conditions"), dict) else {}
    legend = _parse_legend_and_levels(texts, geom["floors"])
    if float(legend["ch_1f_m"]) > 2.65:
        legend["ch_1f_m"] = 2.40

    jww_u = (uval or {}).get("jwwUTable") or parse_jww_u_table(list(building_ir.get("texts") or []))
    jww_u_vals = jww_u.get("u_values") or {}
    direct_u = _extract_direct_u_overrides(params)
    u_vals: dict[str, float] = {
        "foundation": 0.65,
        "sill": 0.286,
        "wall": 0.25,
        "interfloor": 0.0,
        "ceiling": 0.16,
        "roof": 0.16,
        "window_avg": 1.10,
        "door": 1.50,
        "floor_ext": 0.0,
        "interior_wall": 2.0,
        "interior_floor": 2.0,
    }
    u_vals.update({k: float(v) for k, v in jww_u_vals.items() if isinstance(v, (int, float))})
    if uval:
        comp = uval.get("components") or {}
        for ck, uk, dk in (
            ("wall", "wall", "wall"),
            ("roof", "ceiling", "roof"),
            ("overhangFloor", "floor_ext", "overhang"),
            ("door", "door", "door"),
        ):
            if dk in direct_u:
                u_vals[uk] = float(direct_u[dk])
            elif ck in comp and not jww_u_vals:
                u_vals[uk] = float(comp[ck]["u"])
        if "foundation" in direct_u:
            u_vals["foundation"] = float(direct_u["foundation"])
        elif "foundation" not in jww_u_vals:
            u_vals["foundation"] = float((uval.get("foundationComparison") or {}).get("selectedPsiWMK", u_vals["foundation"]))
        if "sill" in direct_u:
            u_vals["sill"] = float(direct_u["sill"])
        elif uval.get("uSill") is not None and "sill" not in jww_u_vals:
            u_vals["sill"] = float(uval["uSill"])
        if "interfloor" in direct_u:
            u_vals["interfloor"] = float(direct_u["interfloor"])
        elif uval.get("uInterfloor") is not None and "interfloor" not in jww_u_vals:
            u_vals["interfloor"] = float(uval["uInterfloor"])
        if "window" in direct_u:
            u_vals["window_avg"] = float(direct_u["window"])
        elif "window_avg" not in jww_u_vals and (comp.get("window") or {}).get("u"):
            u_vals["window_avg"] = float(comp["window"]["u"])
    if "ceiling" in u_vals:
        u_vals["roof"] = u_vals["ceiling"]

    rooms = geom["rooms"]
    floors_by_name = {f["floor"]: f["rooms"] for f in geom["floors"]}
    b_nos = floors_by_name.get("B", [])
    f1_nos = floors_by_name.get("1F", [])
    f2_nos = floors_by_name.get("2F", [])
    rooms_b = [rooms[n] for n in b_nos if rooms[n]["poly"]]
    rooms_1f = [rooms[n] for n in f1_nos if rooms[n]["poly"]]
    rooms_2f = [rooms[n] for n in f2_nos if rooms[n]["poly"]]
    has_2f = bool(f2_nos)

    crawl_h = float(legend["crawl_h_m"])
    fl1 = float(legend["fl1_m"])
    fl2 = float(legend["fl2_m"])
    ch1 = float(legend["ch_1f_m"])
    ch2 = float(legend["ch_2f_m"])
    h_strip = round(crawl_h * 0.5, 3)
    z_bot = round(h_strip * 0.5, 3)
    z_top = round(h_strip * 1.5, 3)
    ftype = str(params.get("foundationType") or legend.get("foundation_type", "open"))
    f_ratio = 0.7 if ftype == "nuno" else 0.8
    open_j = float(params.get("openBoundaryJ", 0.8))

    # 1. Exhaust room (top floor)
    top_rooms = rooms_2f if rooms_2f else rooms_1f
    exh_votes: dict[int, int] = defaultdict(int)
    exh_kws = ("アエレコ", "ｱｴﾚｺ", "換気グリル", "排気グリル", "VB-GE", "P-18GL", "自然排気", "排気口", "排気")
    for t in texts:
        txt = t["text"]
        if any(w in txt for w in ("位置", "凡例", "高さ")):
            continue
        if any(kw in txt for kw in exh_kws):
            k = _scale_of(layer_scales, t["layer"]) / 1000.0
            pt = (t["x"] * k, t["y"] * k)
            for rm in top_rooms:
                if _pt_in_poly(pt, rm["poly"]):
                    exh_votes[rm["no"]] += 12 if any(w in txt for w in ("アエレコ", "ｱｴﾚｺ", "換気グリル", "排気グリル")) else 8
                    break
    if not exh_votes:
        for ci in circles:
            if ci["color"] == 6 and 0.45 <= ci["r"] <= 0.85:
                k = _scale_of(layer_scales, ci["layer"]) / 1000.0
                pt = (ci["cx"] * k, ci["cy"] * k)
                for rm in top_rooms:
                    if _pt_in_poly(pt, rm["poly"]):
                        exh_votes[rm["no"]] += 1
                        break
    if exh_votes:
        primary_exh = max(exh_votes, key=lambda no: (exh_votes[no], 1 if any(w in rooms[no]["name"] for w in ("ホール", "ﾎｰﾙ", "LDK", "LD")) else 0, -no))
    else:
        hall = [r["no"] for r in top_rooms if any(w in r["name"] for w in ("ホール", "ﾎｰﾙ", "LDK", "LD"))]
        primary_exh = hall[0] if hall else (top_rooms[0]["no"] if top_rooms else 1)

    # 2. Crawlspace foundation openings (nearest-edge dimension ownership + multi-opening summation)
    bx0, by0, bx1, by1 = _poly_bbox([p for r in rooms_b for p in r["poly"]])
    blk_grp = geom["block_layer"].split(":")[1].split(":")[0] if ":" in geom["block_layer"] else ""
    b_dims_all: list[tuple[float, float, float, bool]] = []  # (px, py, val_m, is_vent_dim_layer)
    for t in texts:
        s = t["text"].strip()
        if re.fullmatch(r"\d{3,4}|\d,\d{3}", s):
            val = int(s.replace(",", ""))
            if 400 <= val <= 5800:
                k = _scale_of(layer_scales, t["layer"]) / 1000.0
                px, py = t["x"] * k, t["y"] * k
                if bx0 - 0.6 <= px <= bx1 + 0.6 and by0 - 0.6 <= py <= by1 + 0.6:
                    t_grp = t["layer"].split(":")[0] if ":" in t["layer"] else ""
                    is_vent_dim = t["layer"].endswith((":E", ":D")) and (t_grp == blk_grp or t_grp == "1")
                    b_dims_all.append((px, py, val / 1000.0, is_vent_dim))

    blk_lay_raw = geom["block_layer"].split(":")[1] if ":" in geom["block_layer"] else ""
    crawl_walls: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for ln in lines:
        if ln["layer"] == blk_lay_raw or ln["color"] not in (1, 2, 7) or ln["style"] != 1:
            continue
        k = _scale_of(layer_scales, ln["layer"]) / 1000.0
        s = (ln["s"][0] * k, ln["s"][1] * k)
        t = (ln["t"][0] * k, ln["t"][1] * k)
        if _dist(s, t) >= 0.20 and bx0 - 0.3 <= (s[0] + t[0]) * 0.5 <= bx1 + 0.3 and by0 - 0.3 <= (s[1] + t[1]) * 0.5 <= by1 + 0.3:
            crawl_walls.append((s, t))

    host_1 = 2 if 2 in b_nos else (b_nos[1] if len(b_nos) > 1 else b_nos[0])
    if 1 in rooms and rooms[1]["shared_edges"]:
        nbrs = rooms[1]["shared_edges"]
        if 2 in nbrs:
            host_1 = 2
        else:
            gaps = {nb: _measure_gap(rooms[1]["shared_edge_geoms"].get(nb, []), crawl_walls, 0.22, 0.30, True) for nb in nbrs if nb in b_nos}
            valid = [nb for nb, g in gaps.items() if 0.35 <= g <= 1.50]
            host_1 = valid[0] if valid else max(nbrs, key=lambda k: nbrs[k])

    # Collect all candidate crawlspace shared edges and assign each dimension text to its SINGLE nearest edge
    b_edge_pairs: list[tuple[int, int]] = []
    if 1 in b_nos and host_1 in b_nos and host_1 != 1:
        b_edge_pairs.append((1, host_1))
    seen_bp: set[tuple[int, int]] = set()
    for rno in b_nos:
        if rno == 1:
            continue
        for nb, sh_l in rooms[rno]["shared_edges"].items():
            if nb == 1 or nb not in b_nos or sh_l < 0.60:
                continue
            pair = (min(rno, nb), max(rno, nb))
            if pair not in seen_bp:
                seen_bp.add(pair)
                b_edge_pairs.append(pair)

    dims_by_edge: dict[tuple[int, int], list[tuple[float, float, float, bool]]] = defaultdict(list)
    for px, py, val_m, is_vd in b_dims_all:
        best_p: tuple[int, int] | None = None
        best_d = 0.85
        for pair in b_edge_pairs:
            geoms = rooms[pair[0]]["shared_edge_geoms"].get(pair[1], [])
            if not geoms:
                continue
            d = min(_pt_to_seg_dist((px, py), a, b) for a, b in geoms)
            if d < best_d:
                best_d = d
                best_p = pair
        if best_p is not None:
            dims_by_edge[best_p].append((px, py, val_m, is_vd))

    def _resolve_crawl_dim_width(pair: tuple[int, int], sh_l: float, geoms: list[tuple[tuple[float, float], tuple[float, float]]]) -> float | None:
        assigned = dims_by_edge.get(pair) or []
        if not assigned:
            return None
        vent_dims = [it for it in assigned if it[3]]
        pool = vent_dims if vent_dims else assigned
        # Deduplicate stacked identical dimension values within 0.35 m
        uniq: list[tuple[float, float, float]] = []
        for px, py, val_m, _ in pool:
            if val_m > sh_l + 0.08:
                continue
            if not any(math.hypot(px - ux, py - uy) < 0.35 and abs(val_m - uv) < 0.03 for ux, uy, uv in uniq):
                uniq.append((px, py, val_m))
        if not uniq:
            return None
        # Sum distinct non-collinear-duplicate openings when they fit within shared edge length
        if len(uniq) >= 2 and vent_dims:
            # Filter out structural 910mm module dims if larger opening dims exist and sum would overflow
            tot = sum(uv for _, _, uv in uniq)
            if tot <= sh_l + 0.08:
                return round(tot, 3)
            # Drop probable grid-pitch 0.91m markers if sum overflows
            no_910 = [uv for _, _, uv in uniq if abs(uv - 0.91) > 0.02]
            if no_910 and sum(no_910) <= sh_l + 0.08:
                return round(sum(no_910), 3)
        min_pl = sh_l * 0.30 if sh_l >= 1.80 else 0.40
        plausible = [uv for _, _, uv in uniq if uv >= min_pl]
        if plausible:
            return round(max(plausible), 3)
        return round(max(uv for _, _, uv in uniq), 3)

    supply_w = 0.60
    if 1 in b_nos and host_1 in b_nos and host_1 != 1:
        s_sh = rooms[1]["shared_edges"].get(host_1, 0.0)
        s_geoms = rooms[1]["shared_edge_geoms"].get(host_1, [])
        sw_dim = _resolve_crawl_dim_width((1, host_1), s_sh, s_geoms)
        if sw_dim is not None and 0.40 <= sw_dim <= 1.25:
            supply_w = round(min(sw_dim, 1.00), 2)
        else:
            g1 = _measure_gap(s_geoms, crawl_walls, 0.22, 0.30, True)
            if 0.45 <= g1 <= 1.15:
                supply_w = round(g1, 2)
    supply_room_opening = {"from": 1, "to": host_1, "width": supply_w, "height": h_strip, "ratio": 0.7, "count": 1}

    foundation_list: list[dict[str, Any]] = []
    for pair in b_edge_pairs:
        if pair[0] == 1:
            continue
        sh_l = rooms[pair[0]]["shared_edges"].get(pair[1], 0.0)
        geoms = rooms[pair[0]]["shared_edge_geoms"].get(pair[1], [])
        w_dim = _resolve_crawl_dim_width(pair, sh_l, geoms)
        if w_dim is not None and w_dim >= 0.40:
            open_w = round(w_dim, 2)
        else:
            cg = _measure_gap(geoms, crawl_walls, 0.22, 0.30, True)
            open_w = round(cg, 2) if 0.45 <= cg <= sh_l * 0.88 else round(max(0.55, min(sh_l - 0.25, sh_l * 0.65)), 2)
        foundation_list.append({"from": pair[0], "to": pair[1], "width": open_w, "height": h_strip, "ratio": f_ratio, "count": 1})

    # Ensure BFS connectivity across crawlspace rooms
    adj_b: dict[int, set[int]] = {n: set() for n in b_nos}
    for ed in [supply_room_opening] + foundation_list:
        u, v = int(ed["from"]), int(ed["to"])
        if u in adj_b and v in adj_b:
            adj_b[u].add(v); adj_b[v].add(u)
    vis_b = {b_nos[0]}
    q_b = [b_nos[0]]
    while q_b:
        cur = q_b.pop(0)
        for nb in adj_b[cur]:
            if nb not in vis_b:
                vis_b.add(nb); q_b.append(nb)
    for n in b_nos:
        if n not in vis_b:
            peer = min(vis_b, key=lambda v: _dist(tuple(rooms[n]["marker_m"]), tuple(rooms[v]["marker_m"])))
            foundation_list.append({"from": min(peer, n), "to": max(peer, n), "width": 0.75, "height": h_strip, "ratio": f_ratio, "count": 1})
            vis_b.add(n)

    # 3. Floor grilles & return openings (B <-> 1F)
    grilles, returns = _detect_green_rects(lines, layer_scales, rooms_1f)
    if len(grilles) < 3 or not returns:
        cbg, cbr = _detect_closed_box_grilles(lines, layer_scales, rooms_1f, legend)
        if len(grilles) < 3 and len(cbg) > len(grilles):
            grilles = cbg
        if not returns and cbr:
            returns = cbr
    b1_al = cross["alignments"].get("B->1F", {"dx_m": 0.0, "dy_m": 0.0})
    dx_b1, dy_b1 = float(b1_al["dx_m"]), float(b1_al["dy_m"])

    def match_aa(w_mm: int, l_mm: int) -> float:
        best_s = min(legend["grille_specs"], key=lambda s: abs(s["w_mm"] - w_mm) + abs(s["l_mm"] - l_mm) * 0.5)
        return float(best_s["alpha_a"])

    g_cnt: dict[tuple[int, int, float], int] = defaultdict(int)
    for g in grilles:
        bx, by = g["x_m"] - dx_b1, g["y_m"] - dy_b1
        b_no = next((br["no"] for br in rooms_b if br["no"] != 1 and _pt_in_poly((bx, by), br["poly"])), None)
        if b_no is None:
            ov = [o for o in cross["overlaps"] if o["kind"] == "B-1F" and o["upper"] == g["room_1f"] and o["lower"] != 1]
            b_no = max(ov, key=lambda o: o["area_m2"])["lower"] if ov else (2 if 2 in b_nos else None)
        if b_no is not None:
            aa = float(g["alpha_a_hint"]) if g.get("alpha_a_hint") else match_aa(g["w_mm"], g["l_mm"])
            g_cnt[(b_no, g["room_1f"], aa)] += 1
    floor_grilles = [{"from": b, "to": f1, "alpha_a": aa, "count": qty} for (b, f1, aa), qty in sorted(g_cnt.items())]
    if not floor_grilles and b_nos and f1_nos:
        def_aa = float(legend["grille_specs"][0]["alpha_a"])
        for ov in sorted([o for o in cross["overlaps"] if o["kind"] == "B-1F" and o["lower"] != 1 and o["area_m2"] >= 4.0], key=lambda o: -o["area_m2"])[:6]:
            floor_grilles.append({"from": ov["lower"], "to": ov["upper"], "alpha_a": def_aa, "count": 1})

    ret_spec = legend.get("return_spec")
    riser_pitch = round(max(0.18, min(0.22, (fl2 - fl1) / 14.0)), 5) if (has_2f and fl2 > fl1 + 1.5) else 0.20
    riser_zs = [round(fl1 + riser_pitch * (i + 0.5), 4) for i in range(5)]
    return_openings: list[dict[str, Any]] = []
    ret_has_grille = bool(params.get("returnHasGrille", True))
    if 1 in b_nos and f1_nos:
        ov1 = [o for o in cross["overlaps"] if o["kind"] == "B-1F" and o["lower"] == 1]
        def_ret = max(ov1, key=lambda o: o["area_m2"])["upper"] if ov1 else None
        if def_ret is None:
            ov2 = [o for o in cross["overlaps"] if o["kind"] == "B-1F" and o["lower"] == 2]
            def_ret = max(ov2, key=lambda o: o["area_m2"])["upper"] if ov2 else f1_nos[0]
        if (ret_spec and ret_spec.get("stair_risers")) or (has_2f and not returns and ret_spec is None):
            return_openings.append({
                "kind": "stair_risers", "from": returns[0]["room_1f"] if returns else def_ret, "to": 1,
                "width": 0.75, "height": 0.10, "opening_ratio": 0.5 if ret_has_grille else 1.0,
                "eff_ratio": 0.7, "heights_m": riser_zs,
            })
        elif returns:
            ret_aa = float((ret_spec or {}).get("alpha_a", 0.130))
            rx, ry = rooms[1]["marker_m"][0] + dx_b1, rooms[1]["marker_m"][1] + dy_b1
            best_rt = min(returns, key=lambda rt: math.hypot(rt["x_m"] - rx, rt["y_m"] - ry))
            return_openings.append({"from": best_rt["room_1f"], "to": 1, "alpha_a": round(ret_aa, 4), "z": round(fl1, 3)})
        else:
            return_openings.append({"from": def_ret, "to": 1, "alpha_a": round(float((ret_spec or {}).get("alpha_a", 0.130)), 4), "z": round(fl1, 3)})

    # 3b. 2F Riser Ducts (straight vertical alignment check -> 0.7 vs offset/bent -> 0.5)
    ducts_list: list[dict[str, Any]] = []
    if rooms_2f and rooms_b:
        furring_pts: list[tuple[float, float, str]] = []
        for t in texts:
            mf = re.fullmatch(r"(?:ふかし|ﾌｶｼ|D)?\s*(45|60|75|105|140)\s*(?:mm)?", t["text"].strip(), re.IGNORECASE)
            if mf:
                k = _scale_of(layer_scales, t["layer"]) / 1000.0
                furring_pts.append((t["x"] * k, t["y"] * k, f"D{mf.group(1)}"))
        g2f, _ = _detect_green_rects(lines, layer_scales, rooms_2f)
        f21_al = cross["alignments"].get("2F->1F", {"dx_m": 0.0, "dy_m": 0.0})
        dx_21, dy_21 = float(f21_al["dx_m"]), float(f21_al["dy_m"])
        f1_edges = [
            (poly[pi], poly[(pi + 1) % len(poly)])
            for r1 in rooms_1f
            for poly in (r1["poly"],)
            for pi in range(len(poly))
        ]
        d_cnt: dict[tuple[int, int, float, str, float], int] = defaultdict(int)
        for g2 in g2f:
            x1f, y1f = g2["x_m"] + dx_21, g2["y_m"] + dy_21
            bx, by = x1f - dx_b1, y1f - dy_b1
            b_no = next((br["no"] for br in rooms_b if br["no"] != 1 and _pt_in_poly((bx, by), br["poly"])), 2 if 2 in b_nos else b_nos[-1])
            d_code, best_fd = "D105", 1.4
            for fx, fy, fc in furring_pts:
                df = min(math.hypot(fx - x1f, fy - y1f), math.hypot(fx - g2["x_m"], fy - g2["y_m"]))
                if df < best_fd:
                    best_fd, d_code = df, fc
            on_1f_wall = any(_pt_to_seg_dist((x1f, y1f), a, b) <= 0.25 for a, b in f1_edges)
            loss_f = 0.7 if on_1f_wall else 0.5
            d_cnt[(b_no, g2["room_1f"], match_aa(g2["w_mm"], g2["l_mm"]), d_code, loss_f)] += 1
        for (b_no, f2_no, aa, d_code, loss_f), qty in sorted(d_cnt.items()):
            ducts_list.append({
                "from": b_no, "to": f2_no, "duct_code": d_code,
                "grille_type": "150x800", "alpha_a3": aa,
                "count_a1": qty, "count_a2": qty, "loss_factor": loss_f,
            })

    # 4. Same-floor openings (nearest-edge UC / red-bar ownership + measured wall gaps + airtight bath doors)
    uc_pts, open_pts, red_pts = [], [], []
    for t in texts:
        k = _scale_of(layer_scales, t["layer"]) / 1000.0
        pt = (t["x"] * k, t["y"] * k)
        up = t["text"].strip().upper()
        if up == "UC" or ("UC" in up and len(up) <= 8):
            uc_pts.append(pt)
        elif any(w in up for w in ("OPEN", "オープン", "ｵｰﾌﾟﾝ")):
            open_pts.append(pt)
    arch_walls: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for ln in lines:
        k = _scale_of(layer_scales, ln["layer"]) / 1000.0
        s = (ln["s"][0] * k, ln["s"][1] * k)
        t = (ln["t"][0] * k, ln["t"][1] * k)
        L = _dist(s, t)
        if ln["color"] == 8 and 0.05 <= L <= 1.2:
            red_pts.append(((s[0] + t[0]) * 0.5, (s[1] + t[1]) * 0.5))
        if ln["color"] in (1, 2, 7) and ln["style"] == 1 and L >= 0.25:
            arch_walls.append((s, t))

    def _is_separate_bath(nm: str) -> bool:
        return any(k in nm for k in ("浴室", "UB")) and not any(w in nm for w in ("脱衣", "洗面", "UT", "ユーティリ"))

    living_pairs: list[tuple[str, float, tuple[int, int]]] = []
    seen_lp: set[tuple[int, int]] = set()
    for fl_name, fl_nos, base_z in (("1F", f1_nos, fl1), ("2F", f2_nos, fl2)):
        for rno in fl_nos:
            for nb in rooms[rno]["shared_edges"]:
                if nb not in fl_nos:
                    continue
                pair = (min(rno, nb), max(rno, nb))
                if pair not in seen_lp:
                    seen_lp.add(pair)
                    living_pairs.append((fl_name, base_z, pair))

    # Assign each UC point & red bar strictly to its single nearest living-room shared edge
    uc_by_pair: dict[tuple[int, int], int] = defaultdict(int)
    for pt in uc_pts:
        best_p, best_d = None, 0.65
        for _, _, pair in living_pairs:
            geoms = rooms[pair[0]]["shared_edge_geoms"].get(pair[1], [])
            if not geoms:
                continue
            d = min(_pt_to_seg_dist(pt, a, b) for a, b in geoms)
            if d < best_d:
                best_d, best_p = d, pair
        if best_p is not None:
            uc_by_pair[best_p] += 1

    red_by_pair: dict[tuple[int, int], int] = defaultdict(int)
    for pt in red_pts:
        best_p, best_d = None, 0.40
        for _, _, pair in living_pairs:
            geoms = rooms[pair[0]]["shared_edge_geoms"].get(pair[1], [])
            if not geoms:
                continue
            d = min(_pt_to_seg_dist(pt, a, b) for a, b in geoms)
            if d < best_d:
                best_d, best_p = d, pair
        if best_p is not None:
            red_by_pair[best_p] += 1

    inter_1f: list[dict[str, Any]] = []
    inter_2f: list[dict[str, Any]] = []
    doorless: list[dict[str, Any]] = []
    other_list: list[dict[str, Any]] = []
    h_type = "h50" if legend["transom_h_m"] >= 0.045 else ("h40" if legend["transom_h_m"] >= 0.035 else "h30")
    connected_bath_rooms: set[int] = set()

    for fl_name, base_z, pair in living_pairs:
        target_inter = inter_1f if fl_name == "1F" else inter_2f
        geoms = rooms[pair[0]]["shared_edge_geoms"].get(pair[1], [])
        sh_l = rooms[pair[0]]["shared_edges"].get(pair[1], 0.0)
        na_nm, nb_nm = rooms[pair[0]]["name"], rooms[pair[1]]["name"]
        if _is_separate_bath(na_nm) or _is_separate_bath(nb_nm):
            bath_no = pair[0] if _is_separate_bath(na_nm) else pair[1]
            # Connect separate bathroom ONLY to its preferred dressing/UT/washroom neighbor with airtight door
            if bath_no not in connected_bath_rooms:
                pref_ok = any(k in (na_nm if bath_no == pair[1] else nb_nm) for k in ("脱衣", "洗面", "UT", "ユーティリティ"))
                if pref_ok:
                    other_list.append({"name": "浴室ドア上", "from": pair[0], "to": pair[1], "alpha_a": 0.001, "z": round(base_z + 2.2, 3)})
                    other_list.append({"name": "浴室ドア下", "from": pair[0], "to": pair[1], "alpha_a": 0.001, "z": round(base_z, 3)})
                    connected_bath_rooms.add(bath_no)
            continue

        has_open = any(_pt_to_seg_dist(pt, a, b) <= 0.85 for pt in open_pts for a, b in geoms)
        n_uc = uc_by_pair.get(pair, 0)
        n_red = red_by_pair.get(pair, 0)
        is_priv = any(w in (na_nm + nb_nm) for w in ("WC", "トイレ"))
        wgap = _measure_gap(geoms, arch_walls, 0.18, 0.50, False) if not is_priv else 0.0
        is_ld_k_pair = (
            any(k in na_nm for k in ("LD", "リビング")) and any(k in nb_nm for k in ("K", "キッチン"))
        ) or (
            any(k in nb_nm for k in ("LD", "リビング")) and any(k in na_nm for k in ("K", "キッチン"))
        )
        is_doorless = (
            has_open
            or is_ld_k_pair
            or (n_uc == 0 and n_red == 0 and not is_priv and wgap >= 0.72)
            or (not is_priv and n_red == 0 and wgap >= 1.65)
        )
        if is_doorless:
            wm = wgap if 0.72 <= wgap <= sh_l else sh_l * 0.65
            w_op = round(min(sh_l, max(0.80, min(2.80, wm))), 2)
            doorless.append({"name": f"{na_nm}-{nb_nm}", "from": pair[0], "to": pair[1], "width": w_op, "height": round(min(ch1, 2.35), 2), "z_base": round(base_z, 3), "strips": 4, "ratio": round(open_j, 2)})
        elif n_uc > 0 or n_red > 0:
            target_inter.append({"from": pair[0], "to": pair[1], "h_type": h_type, "h_count": max(1, min(2, n_uc or 1)), "uc_count": min(2, n_uc) if n_uc > 0 else 1})

    # Fallback: connect any still-unconnected separate bathroom via airtight door
    for fl_name, fl_nos, base_z in (("1F", f1_nos, fl1), ("2F", f2_nos, fl2)):
        for rno in fl_nos:
            if _is_separate_bath(rooms[rno]["name"]) and rno not in connected_bath_rooms and rooms[rno]["shared_edges"]:
                cands = [nb for nb in rooms[rno]["shared_edges"] if nb in fl_nos]
                if cands:
                    nb = max(cands, key=lambda k: rooms[rno]["shared_edges"][k])
                    pair = (min(rno, nb), max(rno, nb))
                    other_list.append({"name": "浴室ドア上", "from": pair[0], "to": pair[1], "alpha_a": 0.001, "z": round(base_z + 2.2, 3)})
                    other_list.append({"name": "浴室ドア下", "from": pair[0], "to": pair[1], "alpha_a": 0.001, "z": round(base_z, 3)})
                    connected_bath_rooms.add(rno)

    conn_liv = (
        {p["from"] for p in inter_1f + inter_2f + doorless + other_list}
        | {p["to"] for p in inter_1f + inter_2f + doorless + other_list}
    )
    for fl_nos, target_inter in ((f1_nos, inter_1f), (f2_nos, inter_2f)):
        for rno in fl_nos:
            if rno not in conn_liv and not _is_separate_bath(rooms[rno]["name"]) and rooms[rno]["shared_edges"]:
                cands = [nb for nb in rooms[rno]["shared_edges"] if nb in fl_nos and not _is_separate_bath(rooms[nb]["name"])]
                if cands:
                    nb = max(cands, key=lambda k: rooms[rno]["shared_edges"][k])
                    pair = (min(rno, nb), max(rno, nb))
                    target_inter.append({"from": pair[0], "to": pair[1], "h_type": h_type, "h_count": 1, "uc_count": 1})
                    conn_liv.update(pair)

    if has_2f and f1_nos:
        ov12 = [o for o in cross["overlaps"] if o["kind"] == "1F-2F"]
        h2 = [n for n in f2_nos if "ホール" in rooms[n]["name"] or "階段" in rooms[n]["name"]]
        t2 = h2[0] if h2 else f2_nos[0]
        c12 = [o for o in ov12 if o["upper"] == t2]
        if c12:
            hc = [o for o in c12 if any(w in rooms[o["lower"]]["name"] for w in ("ホール", "玄関", "LDK", "LD"))]
            t1 = max(hc or c12, key=lambda o: o["area_m2"])["lower"]
        else:
            t1 = f1_nos[0]
        other_list.append({"name": "階段開口", "from": t1, "to": t2, "alpha_a": 2.20, "z": round(fl2, 3)})

    # 5. Per-room ceiling heights & printed sash/window areas
    dom_k = float(geom["scale"]) / 1000.0
    room_ch: dict[int, float] = {}
    room_ch_p: dict[int, int] = {}
    auto_gains: dict[str, float] = {}
    for t in texts:
        txt = t["text"].strip()
        if any(w in txt for w in ("平均天井高", "天井高", "CH")):
            m = re.search(r"(?:平均天井高|天井高|CH)\s*[=＝:：]?\s*(\d,\d{3}|\d{4})", txt)
            if m:
                vm = int(m.group(1).replace(",", "")) / 1000.0
                if 1.9 <= vm <= 5.5:
                    pr = 0 if "平均天井高" in txt else (1 if "CH" in txt else 2)
                    pm = (t["x"] * dom_k, t["y"] * dom_k)
                    for no, rm in rooms.items():
                        if rm.get("floor") != "B" and rm["poly"] and _pt_in_poly(pm, rm["poly"]):
                            if no not in room_ch or pr < room_ch_p[no]:
                                room_ch[no], room_ch_p[no] = round(vm, 3), pr
                            break
        if "床下AC" in txt or "内部発熱" in txt:
            mw = re.search(r"(\d{3,4})\s*[Ww]", txt)
            if mw:
                pm = (t["x"] * dom_k, t["y"] * dom_k)
                hit = next((no for no, rm in rooms.items() if rm["poly"] and _pt_in_poly(pm, rm["poly"])), None)
                if hit is not None:
                    auto_gains[str(hit)] = auto_gains.get(str(hit), 0.0) + float(mw.group(1))

    win_a_by: dict[int, float] = defaultdict(float)
    win_i_by: dict[int, list[dict[str, Any]]] = defaultdict(list)
    win_found = 0
    living_ext = [r for r in rooms.values() if r.get("floor") != "B" and r.get("ext_edges")]
    u_anc = jww_u.get("anchor")
    if living_ext:
        def _near_ext(tx_mm: float, ty_mm: float, md: float = 2.35) -> int | None:
            if u_anc and (u_anc[0] - 15 <= tx_mm <= u_anc[0] + 85 and u_anc[1] - 55 <= ty_mm <= u_anc[1] + 5):
                return None
            pm = (tx_mm * dom_k, ty_mm * dom_k)
            if any(_pt_in_poly(pm, rm["poly"]) for rm in living_ext):
                return None
            best_r, best_d = None, md
            for rm in living_ext:
                for a, b in rm["ext_edges"]:
                    d = _pt_to_seg_dist(pm, a, b)
                    if d < best_d:
                        best_d, best_r = d, rm["no"]
            return best_r

        code_pts = [(t["x"], t["y"], t["text"].strip()) for t in texts if re.search(r"(?:^|\D)\d{5,6}(?:\D|$)", t["text"].strip())]
        for t in texts:
            s = t["text"].strip()
            if not (re.fullmatch(r"\d\.\d{1,2}", s) or re.fullmatch(r"[1-4]", s)):
                continue
            val = float(s)
            if not (0.15 <= val <= 6.5):
                continue
            near_c = [(math.hypot(t["x"] - sx, t["y"] - sy), ct) for sx, sy, ct in code_pts if math.hypot(t["x"] - sx, t["y"] - sy) <= 12.0]
            if not near_c:
                continue
            rno = _near_ext(t["x"], t["y"])
            if rno is None or ("玄関" in rooms[rno]["name"] and 1.95 <= val <= 2.35):
                continue
            best_c = min(near_c, key=lambda x: x[0])[1]
            mcm = re.search(r"\b(Q[A-Z]{2,3}[-_]?\d{5,6})\b", best_c.upper())
            mc = mcm.group(1) if mcm else None
            u_cat = lookup_sash_u(mc) if mc else None
            win_i_by[rno].append({"code": mc or best_c, "area": round(val, 4), "u": u_cat})
            win_a_by[rno] += val
            win_found += 1

        if win_found < 3:
            raw_hits: list[dict[str, Any]] = []
            for t in texts:
                s = t["text"].strip()
                hp = bool(re.search(r"\bQ[A-Z]{2,3}[-_]?\d{5,6}\b", s.upper()))
                hw = bool(re.search(r"W\d{3,4}\s*[×x*X]\s*H\d{3,4}", s.upper()))
                if not (hp or hw):
                    continue
                dims = _decode_sash_dims(s)
                if not dims:
                    continue
                rno = _near_ext(t["x"], t["y"], 4.80)
                if rno is None or ("玄関" in rooms[rno]["name"] and 1.85 <= dims[2] <= 2.40):
                    continue
                mcm = re.search(r"\b(Q[A-Z]{2,3}[-_]?\d{5,6})\b", s.upper())
                raw_hits.append({"room": rno, "x_m": t["x"] * dom_k, "y_m": t["y"] * dom_k, "is_wh": hw and not hp, "mc": mcm.group(1) if mcm else None, "code": s, "area_m2": dims[2]})
            used: set[int] = set()
            order = sorted(range(len(raw_hits)), key=lambda ii: 0 if raw_hits[ii]["is_wh"] else 1)
            for ii in order:
                if ii in used:
                    continue
                used.add(ii)
                h = dict(raw_hits[ii])
                for jj in order:
                    if jj in used:
                        continue
                    o = raw_hits[jj]
                    if o["is_wh"] != h["is_wh"] and math.hypot(o["x_m"] - h["x_m"], o["y_m"] - h["y_m"]) <= 0.85:
                        used.add(jj)
                        if not h["mc"] and o["mc"]:
                            h["mc"] = o["mc"]
                        break
                u_cat = lookup_sash_u(h["mc"]) if h["mc"] else None
                win_i_by[h["room"]].append({"code": h["mc"] or h["code"], "area": round(h["area_m2"], 4), "u": u_cat})
                win_a_by[h["room"]] += h["area_m2"]
                win_found += 1

    use_printed_w = win_found >= 3
    all_w_items = [wi for lst in win_i_by.values() for wi in lst]
    n_res = sum(1 for wi in all_w_items if wi.get("u") is not None)
    win_mode = "individual" if (use_printed_w and len(all_w_items) > 0 and n_res == len(all_w_items)) else "average"

    cov_2f: dict[int, float] = defaultdict(float)
    for ov in cross["overlaps"]:
        if ov["kind"] == "1F-2F":
            cov_2f[ov["lower"]] += ov["area_m2"]

    f1_polys = [r["poly"] for r in rooms_1f if r["poly"]]
    f1_ext_edges = [
        (a, b) for r in rooms_1f for a, b in (r.get("ext_edges") or [])
    ]

    def _effective_b_ext_len(room_b: dict[str, Any]) -> float:
        """Exclude internal pit walls bordering an enclosed unheated 1F area (e.g. 玄関土間)."""
        total = 0.0
        for a, b in room_b.get("ext_edges") or []:
            seg_l = _dist(a, b)
            mid_1f = ((a[0] + b[0]) * 0.5 + dx_b1, (a[1] + b[1]) * 0.5 + dy_b1)
            strictly_inside_1f = (
                any(_pt_in_poly(mid_1f, p1) for p1 in f1_polys)
                and min((_pt_to_seg_dist(mid_1f, ea, eb) for ea, eb in f1_ext_edges), default=99.0) > 0.35
            )
            if not strictly_inside_1f:
                total += seg_l
        return round(total, 2)

    spec_rooms: list[dict[str, Any]] = []
    heat_ext: dict[str, dict[str, Any]] = {}
    for no in sorted(rooms.keys()):
        r = rooms[no]
        if not r["matched_face"]:
            continue
        fl = r.get("floor", "1F")
        ch = crawl_h if fl == "B" else room_ch.get(no, ch2 if fl == "2F" else ch1)
        el = _effective_b_ext_len(r) if fl == "B" else float(r["ext_len_m"])
        area = float(r["area_m2"])
        ed: dict[str, Any] = {}
        if fl == "B":
            if el > 0.05:
                ed["foundation"] = [round(el, 2), 1.0]
                ed["sill"] = [round(el, 2), 0.14]
        else:
            wa = 0.0
            if el > 0.2:
                if use_printed_w:
                    wa = round(min(win_a_by.get(no, 0.0), el * ch * 0.55), 2)
                else:
                    glaze = 0.20 if any(w in r["name"] for w in ("LDK", "LD", "洋室", "寝室", "和室")) else 0.10
                    wa = round(el * ch * glaze, 2)
            if el > 0.05:
                ed["wall"] = [round(el, 2), round(ch, 3)]
            if fl == "1F" and has_2f and el > 0.05 and u_vals.get("interfloor", 0.0) > 0:
                ed["interfloor"] = [round(el, 2), float(legend["interfloor_h_m"])]
            if wa > 0.05:
                ed["window"] = [wa, 1.0]
                if win_mode == "individual" and win_i_by.get(no):
                    ed["windows"] = win_i_by[no]
            if "玄関" in r["name"] and el > 0.5:
                ed["door"] = [0.99, 2.08]
            ra = area if fl == "2F" else max(0.0, area - cov_2f.get(no, 0.0))
            if ra > 0.1:
                ed["ceiling"] = [round(ra, 2), 1.0]
        if ed:
            heat_ext[str(no)] = ed
        spec_rooms.append({
            "no": no, "name": r["name"], "floor": fl, "height_m": ch,
            "at": r["marker_jww"], "area_m2": r["area_m2"], "ext_len_m": el,
            "poly_m": [[round(p[0], 3), round(p[1], 3)] for p in r["poly"]],
        })

    heat_pairs: list[dict[str, Any]] = []
    seen_wp: set[tuple[int, int]] = set()
    for no, r in rooms.items():
        if not r["matched_face"]:
            continue
        fl = r.get("floor", "1F")
        ca = crawl_h if fl == "B" else room_ch.get(no, ch2 if fl == "2F" else ch1)
        for nb, sh_l in r["shared_edges"].items():
            pair = (min(no, nb), max(no, nb))
            if pair in seen_wp or sh_l < 0.1:
                continue
            seen_wp.add(pair)
            cb = crawl_h if fl == "B" else room_ch.get(nb, ch2 if fl == "2F" else ch1)
            heat_pairs.append({"a": pair[0], "b": pair[1], "area": round(sh_l * min(ca, cb), 2), "u": 2.0})
    for ov in cross["overlaps"]:
        heat_pairs.append({"a": ov["a"], "b": ov["b"], "area": round(ov["area_m2"], 2), "u": 2.0})

    # Resolve conditions (explicit params > params.conditions > BAQOOL standard -10 / 32 / 0W)
    outdoor_c = -10.0
    for wk in ("outdoorTempC", "outdoorTempWinterC", "winterOutdoorC"):
        if params.get(wk) is not None:
            outdoor_c = float(params[wk])
            break
    else:
        if cond_p.get("outdoor_temp") is not None:
            outdoor_c = float(cond_p["outdoor_temp"])
    hs_c = float(params["heatSourceTempC"]) if params.get("heatSourceTempC") is not None else float(cond_p.get("heat_source_temp", 30.0))
    gf = bool(params["grilleFilter"]) if params.get("grilleFilter") is not None else bool(cond_p.get("grille_filter", False))
    ig = dict(cond_p.get("internal_gains") or params.get("internalGains") or auto_gains)
    st_ov = dict(cond_p.get("set_temps") or params.get("setTemps") or {})

    spec_cond: dict[str, Any] = {
        "outdoor_temp": outdoor_c,
        "heat_source_temp": hs_c,
        "grille_filter": gf,
        "internal_gains": ig,
    }
    if st_ov:
        spec_cond["set_temps"] = st_ov

    spec: dict[str, Any] = {
        "schema": "baqool-block-plot/1",
        "project_name": str(building_ir.get("fileName") or "block_plot"),
        "conditions": spec_cond,
        "u_values": {
            "window_mode": win_mode,
            "table": {
                "基礎": round(u_vals["foundation"], 4),
                "土台": round(u_vals["sill"], 4),
                "外壁": round(u_vals["wall"], 4),
                "階間": round(u_vals["interfloor"] if has_2f else 0.0, 4),
                "サッシュ": round(u_vals["window_avg"], 3),
                "玄関ドア": round(u_vals["door"], 3),
                "外気床": round(u_vals["floor_ext"], 4),
                "天井": round(u_vals["ceiling"], 4),
            },
        },
        "levels": {
            "fl1_m": round(fl1, 3), "inter_1f_m": round(fl1 + float(legend["transom_z_rel"]), 3),
            "has_2f": has_2f, "fl2_m": round(fl2, 3) if has_2f else None,
            "inter_2f_m": round(fl2 + float(legend["transom_z_rel"]), 3) if has_2f else None,
            "supply_m": z_bot, "exhaust_tower_m": round(float(legend["exhaust_z_m"]), 3),
            "supply_out_top_m": z_top, "supply_out_bot_m": z_bot,
            "foundation_top_m": z_top, "foundation_bot_m": z_bot,
            "return_heights_m": riser_zs, "ch_1f_m": ch1, "ch_2f_m": ch2, "crawl_h_m": crawl_h,
        },
        "rooms": spec_rooms,
        "openings": {
            "supply": {"from": 1, "alpha_a": 0.011},
            "exhaust": {"from": primary_exh, "alpha_a": 0.011},
            "supply_room_opening": supply_room_opening,
            "foundation": foundation_list,
            "floor_grilles": floor_grilles,
            "inter_room_1f": inter_1f,
            "inter_room_2f": inter_2f,
            "ducts": ducts_list,
            "doorless_boundaries": doorless,
            "return_openings": return_openings,
            "other": other_list,
        },
        "heat": {"exterior": heat_ext, "pairs": heat_pairs},
    }
    return {
        "spec": spec,
        "geom": geom,
        "cross": cross,
        "legend": legend,
        "jwwUTable": jww_u,
        "meta": {
            "mode": "type_b_block_plot",
            "blockLayer": geom["block_layer"],
            "roomsMatched": f"{geom['matched_count']}/{geom['total_circled']}",
            "floorCount": len(geom["floors"]),
            "floorNames": [f["floor"] for f in geom["floors"]],
            "alignmentB1Cov": b1_cov,
            "floorGrillesCount": sum(int(g["count"]) for g in floor_grilles),
            "foundationOpeningsCount": len(foundation_list),
            "ductsCount": len(ducts_list),
            "doorlessCount": len(doorless),
            "exhaustRoom": primary_exh,
            "windowSource": "printed_plan" if use_printed_w else "glazing_ratio",
            "windowMode": win_mode,
            "autoNumbered": bool(geom.get("auto_numbered")),
        },
    }


def _zone_kind_of_name(name: str) -> str:
    if any(k in name for k in ("浴室", "UB")) and not any(w in name for w in ("脱衣", "洗面", "UT", "ユーティリ")):
        return "bath"
    if "階段" in name:
        return "stair"
    if any(k in name for k in ("LDK", "LD", "DK", "洋室", "和室", "寝室", "主寝室", "書斎", "リビング", "ダイニング", "キッチン", "ワーク")):
        return "habitable"
    return "non-habitable"


def build_model_from_block_spec(
    block_bundle: dict[str, Any],
    uval: dict[str, Any],
    params: dict[str, Any] | None = None,
) -> BuildingModel:
    """Build a 1:1 matching `physics.BuildingModel` from an extracted Type B block-plot spec."""
    params = params or {}
    spec = block_bundle["spec"]
    lv = spec["levels"]
    u_tbl = spec["u_values"]["table"]
    cond = spec["conditions"]
    winter_out = float(cond["outdoor_temp"])
    summer_out = float(uval.get("summerOutdoorC", 30.0))
    for sk in ("summerOutdoorTempC", "outdoorTempSummerC", "summerOutdoorC"):
        if params.get(sk) is not None:
            summer_out = float(params[sk])
            break

    rooms_out: list[RoomZone] = []
    no_to_idx: dict[int, int] = {}
    ext_map = (spec.get("heat") or {}).get("exterior") or {}
    idx_cur = 1
    for rm in spec["rooms"]:
        if rm["floor"] == "B":
            continue
        no = int(rm["no"])
        no_to_idx[no] = idx_cur
        poly_m = rm.get("poly_m") or []
        poly_mm = [[p[0] * 1000.0, p[1] * 1000.0] for p in poly_m]
        if poly_mm:
            xs, ys = [p[0] for p in poly_mm], [p[1] for p in poly_mm]
            bb = [min(xs), min(ys), max(xs), max(ys)]
        else:
            ax, ay = rm["at"][0] * 100.0, rm["at"][1] * 100.0
            bb = [ax - 1500.0, ay - 1500.0, ax + 1500.0, ay + 1500.0]
        cx, cy = (bb[0] + bb[2]) * 0.5, (bb[1] + bb[3]) * 0.5
        area = max(0.5, float(rm.get("area_m2", 6.0)))
        ch = float(rm.get("height_m", 2.4))
        fl_z = float(lv["fl1_m"] if rm["floor"] == "1F" else (lv.get("fl2_m") or 3.475))
        ed = ext_map.get(str(no)) or {}
        wall_eg = ed.get("wall") or [0.0, ch]
        win_eg = ed.get("window") or [0.0, 1.0]
        ceil_eg = ed.get("ceiling") or [0.0, 1.0]
        win_a = float(win_eg[0]) * float(win_eg[1])
        net_w = max(0.0, float(wall_eg[0]) * float(wall_eg[1]) - win_a)
        roof_a = float(ceil_eg[0]) * float(ceil_eg[1])
        u_w = float(u_tbl["外壁"])
        u_win = float(u_tbl["サッシュ"])
        u_r = float(u_tbl["天井"])
        ua_out = net_w * u_w + win_a * u_win + roof_a * u_r
        rooms_out.append(RoomZone(
            idx=idx_cur, ref=f"{rm['floor']}:block:{no}", name=rm["name"], story=rm["floor"],
            zone_kind=_zone_kind_of_name(rm["name"]), area_m2=area, volume_m3=area * ch, ch_m=ch,
            z_floor_m=fl_z, z_mid_m=fl_z + ch * 0.5, bbox_mm=bb, polygon_mm=poly_mm,
            centroid_mm=(cx, cy), ext_wall_m2_by_ori={"S": net_w} if net_w > 0 else {},
            win_m2_by_ori={"S": win_a} if win_a > 0 else {}, has_exterior=net_w > 0.1 or win_a > 0.1,
            primary_ext_ori="S" if net_w > 0.1 else None, window_pt_mm=(cx, bb[1]), exit_pt_mm=(cx, bb[3]),
            roof_m2=roof_a, ua_out_wk=round(ua_out, 3), ua_gnd_wk=0.0,
            solar_win_w_factor=win_a * 0.24 * 260.0, internal_gain_w=float((cond.get("internal_gains") or {}).get(str(no), 0.0)),
        ))
        idx_cur += 1

    uf_idx = idx_cur
    total_nodes = idx_cur
    cond_links: list[ConductionLink] = []
    uf_1f_cond: list[tuple[int, float]] = []
    for p in (spec.get("heat") or {}).get("pairs") or []:
        a, b = int(p["a"]), int(p["b"])
        ua = float(p["area"]) * float(p.get("u", 2.0))
        if a in no_to_idx and b in no_to_idx:
            cond_links.append(ConductionLink(no_to_idx[a], no_to_idx[b], ua))
        elif a in no_to_idx and b not in no_to_idx:
            uf_1f_cond.append((no_to_idx[a], ua))
        elif b in no_to_idx and a not in no_to_idx:
            uf_1f_cond.append((no_to_idx[b], ua))

    base_ops: list[AirOpening] = []
    op = spec["openings"]
    for fg in op.get("floor_grilles") or []:
        to_i = no_to_idx.get(int(fg["to"]))
        if to_i:
            base_ops.append(AirOpening(uf_idx, to_i, float(fg.get("alpha_a", 0.035)) * float(fg.get("count", 1)), float(lv["fl1_m"]), 2.0, "床ガラリ"))
    for db in op.get("doorless_boundaries") or []:
        ai, bi = no_to_idx.get(int(db["from"])), no_to_idx.get(int(db["to"]))
        if ai and bi:
            h_s = float(db["height"]) / 4.0
            for k in range(4):
                base_ops.append(AirOpening(ai, bi, float(db["width"]) * h_s * float(db.get("ratio", 0.8)), float(db["z_base"]) + (k + 0.5) * h_s, 2.0, db.get("name", "開放境界")))
    for it in (op.get("inter_room_1f") or []) + (op.get("inter_room_2f") or []):
        ai, bi = no_to_idx.get(int(it["from"])), no_to_idx.get(int(it["to"]))
        if ai and bi:
            base_ops.append(AirOpening(ai, bi, 0.022, float(lv["fl1_m"]) + 1.0, 2.0, "室間"))
    for oo in op.get("other") or []:
        ai, bi = no_to_idx.get(int(oo["from"])), no_to_idx.get(int(oo["to"]))
        if ai and bi:
            base_ops.append(AirOpening(ai, bi, float(oo.get("alpha_a", 1.5)), float(oo.get("z", lv["fl1_m"])), 2.0, oo.get("name", "階段開口")))

    b_ext_len = sum(float(r.get("ext_len_m", 0.0)) for r in spec["rooms"] if r["floor"] == "B")
    uf_gnd_ua = b_ext_len * (float(u_tbl["基礎"]) + 0.14 * float(u_tbl["土台"]))
    return BuildingModel(
        rooms=rooms_out, has_underfloor=True, underfloor_idx=uf_idx, total_nodes=total_nodes,
        base_openings=base_ops, conduction_links=cond_links, underfloor_gnd_ua_wk=round(uf_gnd_ua, 3),
        underfloor_1f_cond=uf_1f_cond, u_wall=float(u_tbl["外壁"]), u_win=float(u_tbl["サッシュ"]),
        u_roof=float(u_tbl["天井"]), u_overhang=float(u_tbl.get("外気床", 0.24)),
        u_fnd=float(u_tbl["基礎"]), eta_c=0.24, winter_outdoor_c=winter_out, summer_outdoor_c=summer_out,
    )
