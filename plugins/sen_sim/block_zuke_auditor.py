"""7-Invariant Geometric & Topological Auditor + Self-Healing Oracle for BAQOOL `ブロック付け`.

Evaluates every generated `1F`, `2F`, and `床下(B)` block polygon against raw CAD primitives
(`story.walls`, `cadBackdrops`, `story.columns`, `story.rooms`, `story.stairs`, `building_ir.texts`):

1. Wall-Centerline Alignment (`wall_zure_p95_mm`, `off_wall_edges`)
2. Conditioned Envelope Coverage & Exterior/Void Exclusion (`uncovered_indoor_labels`, `exterior_bleed_labels`)
3. Staircase & 2F Hall Completeness (`uncovered_stairs`)
4. Disconnected Islands & Parasitic Thin Tentacles < 580mm (`disconnected_blocks`, `tentacle_cells`)
5. Standalone Toilet & Distinct Bedroom Separation (`merged_room_violations`)
6. Crawlspace `①給気室` / `②熱源室` / `布基礎` / `土間` Topology (`crawl_violations`)
7. Rendered PDF Badge / Equipment Overlap Count (`pdf_collisions`)
"""
from __future__ import annotations

import math
import os
import re
import unicodedata
from collections import defaultdict
from typing import Any

from .placement_advisor import map_text_to_story, story_inner_bbox


INDOOR_LABEL_KEYWORDS: tuple[str, ...] = (
    "LDK", "L・D・K", "リビング", "ダイニング", "キッチン", "居間", "食堂", "台所",
    "洋室", "主寝室", "寝室", "子供室", "和室", "書斎", "納戸", "フリースペース",
    "WIC", "W.I.C", "ウォークイン", "クローゼット", "クロゼット", "CL",
    "シューズクローク", "シューズイン", "SCL", "SIC", "土間収納",
    "玄関", "ホール", "廊下", "トイレ", "便所", "WC",
    "洗面", "脱衣", "UT", "ユーティリティ", "ランドリー", "家事室",
    "浴室", "UB", "ユニットバス", "パントリー", "食品庫",
    "階段下収納", "物入", "押入", "PS", "パイプスペース", "エコキュート",
)

EXTERIOR_OR_VOID_KEYWORDS: tuple[str, ...] = (
    "ポーチ", "風除室", "バルコニー", "ベランダ", "テラス", "ウッドデッキ", "カーポート", "外部",
    "タラップ", "下屋", "フラットルーフ", "パラペット",
)

VOID_2F_KEYWORDS: tuple[str, ...] = (
    "吹抜", "吹き抜け",
)

KITCHEN_APPLIANCE_KEYWORDS: tuple[str, ...] = (
    "IHヒータ", "レンジフード", "カップボード", "食器棚",
)

IGNORE_NOTE_TOKENS: tuple[str, ...] = (
    ":", "：", "※", "凡例", "面積", "天井", "下がり壁", "腰壁", "手摺", "仕様",
    "換気", "ガラリ", "エアコン", "AC", "ダクト", "ふかし", "フカシ", "開口",
    "点検口", "屋外", "室外機", "メーター", "散水栓", "給気口", "排気", "階段へ",
    "ポーチへ", "リビングへ", "ホールへ", "玄関収納", "吊戸", "カウンター", "リモコン",
    "TV", "テレビ", "冷蔵庫", "洗濯機", "FL=", "FL+", "FL-", "CH=", "GL+", "S=1/",
    "平面図", "詳細図", "伏図", "担当", "確認", "注意", "お願い", "範囲", "対象外",
)


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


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


def _dist_pt_to_poly_edges(px: float, py: float, poly: list[list[float]]) -> float:
    best = 1e12
    n = len(poly)
    for i in range(n):
        ax, ay = float(poly[i][0]), float(poly[i][1])
        bx, by = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        if L2 <= 1e-9:
            d = math.hypot(px - ax, py - ay)
        else:
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
            d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
        if d < best:
            best = d
    return best


def _pt_in_or_near_polys(px: float, py: float, polys: list[list[list[float]]], tol_mm: float = 95.0) -> bool:
    for p in polys:
        if _pt_in_poly(px, py, p):
            return True
    if tol_mm > 0.0:
        for p in polys:
            if _dist_pt_to_poly_edges(px, py, p) <= tol_mm:
                return True
    return False


def _bbox_ov_ratio(inner_bb: list[float], outer_polys: list[list[list[float]]], samples: int = 4) -> float:
    x0, y0, x1, y1 = float(inner_bb[0]), float(inner_bb[1]), float(inner_bb[2]), float(inner_bb[3])
    if x1 <= x0 or y1 <= y0 or not outer_polys:
        return 0.0
    hits = 0
    tot = samples * samples
    dx = (x1 - x0) / samples
    dy = (y1 - y0) / samples
    for ix in range(samples):
        px = x0 + (ix + 0.5) * dx
        for iy in range(samples):
            py = y0 + (iy + 0.5) * dy
            if any(_pt_in_poly(px, py, p) for p in outer_polys):
                hits += 1
    return hits / max(1, tot)


def extract_cad_wall_axes(
    building_ir: dict[str, Any],
    story_meta: dict[str, Any] | None,
    env_bb: list[float],
) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]:
    """Extract vertical `(x, y0, y1)` and horizontal `(y, x0, x1)` CAD wall/column centerlines in building mm."""
    v_axes: list[tuple[float, float, float]] = []
    h_axes: list[tuple[float, float, float]] = []
    if not story_meta:
        return v_axes, h_axes

    ex0, ey0, ex1, ey1 = env_bb[0] - 600.0, env_bb[1] - 600.0, env_bb[2] + 600.0, env_bb[3] + 600.0

    # 1. Story structural walls (already in building mm)
    v_raw: list[tuple[float, float, float]] = []
    h_raw: list[tuple[float, float, float]] = []
    for w in story_meta.get("walls") or []:
        a, b = w.get("a") or [], w.get("b") or []
        if len(a) < 2 or len(b) < 2:
            continue
        ax, ay, bx, by = float(a[0]), float(a[1]), float(b[0]), float(b[1])
        if max(ax, bx) < ex0 or min(ax, bx) > ex1 or max(ay, by) < ey0 or min(ay, by) > ey1:
            continue
        if abs(ax - bx) <= 12.0 and abs(by - ay) >= 380.0:
            xm = 0.5 * (ax + bx)
            y0, y1 = min(ay, by), max(ay, by)
            v_axes.append((xm, y0, y1))
            v_raw.append((xm, y0, y1))
        elif abs(ay - by) <= 12.0 and abs(bx - ax) >= 380.0:
            ym = 0.5 * (ay + by)
            x0, x1 = min(ax, bx), max(ax, bx)
            h_axes.append((ym, x0, x1))
            h_raw.append((ym, x0, x1))

    # 2. Raw CAD backdrop lines (detect double-line parallel wall centerlines 45..220mm apart!)
    sid = str(story_meta.get("id") or "")
    st_sf = os.path.basename(str(story_meta.get("sourceFile") or ""))
    raw_bds = building_ir.get("cadBackdrops")
    bd: dict[str, Any] = {}
    if isinstance(raw_bds, dict):
        bd = raw_bds.get(sid) or {}
    elif isinstance(raw_bds, list):
        for item in raw_bds:
            if isinstance(item, dict):
                bf = os.path.basename(str(item.get("fileName") or ""))
                if (st_sf and bf == st_sf) or not bd:
                    bd = item
                    if st_sf and bf == st_sf:
                        break
    reg = (story_meta.get("registration") or {}).get("offset") or [0.0, 0.0]
    dx_b, dy_b = float(reg[0]), float(reg[1])
    sc = float(story_meta.get("scale") or bd.get("scale") or 100.0)
    for seg in bd.get("lines") or []:
        if len(seg) < 5:
            continue
        sty = int(seg[5]) if len(seg) > 5 else 1
        if sty >= 2:
            continue  # Skip dashed dimension / grid pitch lines
        ax = float(seg[0]) * sc + dx_b
        ay = float(seg[1]) * sc + dy_b
        bx = float(seg[2]) * sc + dx_b
        by = float(seg[3]) * sc + dy_b
        if max(ax, bx) < ex0 or min(ax, bx) > ex1 or max(ay, by) < ey0 or min(ay, by) > ey1:
            continue
        if abs(ax - bx) <= 10.0 and abs(by - ay) >= 420.0:
            v_raw.append((0.5 * (ax + bx), min(ay, by), max(ay, by)))
        elif abs(ay - by) <= 10.0 and abs(bx - ax) >= 420.0:
            h_raw.append((0.5 * (ay + by), min(ax, bx), max(ax, bx)))

    # Pair double-wall lines (gap 45..310mm for Hokkaido thick exterior walls, overlap >= 360mm) -> exact wall centerline!
    v_raw.sort(key=lambda t: t[0])
    for i in range(len(v_raw)):
        xi, yi0, yi1 = v_raw[i]
        for j in range(i + 1, len(v_raw)):
            xj, yj0, yj1 = v_raw[j]
            gap = xj - xi
            if gap > 315.0:
                break
            if gap >= 45.0 and (min(yi1, yj1) - max(yi0, yj0)) >= 360.0:
                v_axes.append((0.5 * (xi + xj), max(yi0, yj0) - 220.0, min(yi1, yj1) + 220.0))

    h_raw.sort(key=lambda t: t[0])
    for i in range(len(h_raw)):
        yi, xi0, xi1 = h_raw[i]
        for j in range(i + 1, len(h_raw)):
            yj, xj0, xj1 = h_raw[j]
            gap = yj - yi
            if gap > 315.0:
                break
            if gap >= 45.0 and (min(xi1, xj1) - max(xi0, xj0)) >= 360.0:
                h_axes.append((0.5 * (yi + yj), max(xi0, xj0) - 220.0, min(xi1, xj1) + 220.0))

    # 3. Structural columns (true post footprint +/-130mm only — NO 3.7m phantom wall halo across open rooms!)
    #    & room inner faces (+/- 65mm half-wall along actual polygon edges, NOT bloated L-room bounding boxes!)
    for col in story_meta.get("columns") or []:
        at = col.get("at") or []
        if len(at) >= 2:
            cx, cy = float(at[0]), float(at[1])
            if ex0 <= cx <= ex1 and ey0 <= cy <= ey1:
                v_axes.append((cx, cy - 130.0, cy + 130.0))
                h_axes.append((cy, cx - 130.0, cx + 130.0))

    for rm in story_meta.get("rooms") or []:
        nms_rm = "".join(str(x) for x in (rm.get("names") or []))
        if str(rm.get("zoneKind") or "") == "exterior" or any(k in nms_rm for k in EXTERIOR_OR_VOID_KEYWORDS):
            continue
        rpoly = rm.get("polygon") or []
        if len(rpoly) >= 4:
            m_rp = len(rpoly)
            for idx_p in range(m_rp):
                ax_p, ay_p = float(rpoly[idx_p][0]), float(rpoly[idx_p][1])
                bx_p, by_p = float(rpoly[(idx_p + 1) % m_rp][0]), float(rpoly[(idx_p + 1) % m_rp][1])
                if max(ax_p, bx_p) < ex0 or min(ax_p, bx_p) > ex1 or max(ay_p, by_p) < ey0 or min(ay_p, by_p) > ey1:
                    continue
                if abs(ax_p - bx_p) <= 12.0 and abs(by_p - ay_p) >= 380.0:
                    xm_p = 0.5 * (ax_p + bx_p)
                    ya_p, yb_p = min(ay_p, by_p), max(ay_p, by_p)
                    s_sgn = -1.0 if _pt_in_poly(xm_p + 45.0, 0.5 * (ya_p + yb_p), rpoly) else 1.0
                    v_axes.append((xm_p + s_sgn * 65.0, ya_p - 120.0, yb_p + 120.0))
                elif abs(ay_p - by_p) <= 12.0 and abs(bx_p - ax_p) >= 380.0:
                    ym_p = 0.5 * (ay_p + by_p)
                    xa_p, xb_p = min(ax_p, bx_p), max(ax_p, bx_p)
                    s_sgn = -1.0 if _pt_in_poly(0.5 * (xa_p + xb_p), ym_p + 45.0, rpoly) else 1.0
                    h_axes.append((ym_p + s_sgn * 65.0, xa_p - 120.0, xb_p + 120.0))

    # Merge collinear wall axes within <=18mm coordinate offset across <=850mm doorway/corridor openings
    def _merge_collinear(axes: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
        if not axes:
            return axes
        pts = sorted(axes, key=lambda t: (t[0], t[1]))
        out_a: list[tuple[float, float, float]] = []
        i = 0
        while i < len(pts):
            j = i + 1
            grp = [pts[i]]
            while j < len(pts) and abs(pts[j][0] - grp[0][0]) <= 18.0:
                grp.append(pts[j])
                j += 1
            c_avg = sum(g[0] for g in grp) / len(grp)
            segs = sorted((g[1], g[2]) for g in grp)
            cur_s0, cur_s1 = segs[0]
            for s0, s1 in segs[1:]:
                if s0 <= cur_s1 + 850.0:
                    cur_s1 = max(cur_s1, s1)
                else:
                    out_a.append((c_avg, cur_s0, cur_s1))
                    cur_s0, cur_s1 = s0, s1
            out_a.append((c_avg, cur_s0, cur_s1))
            i = j
        return out_a

    v_axes = _merge_collinear(v_axes)
    h_axes = _merge_collinear(h_axes)

    return v_axes, h_axes


def _is_clean_room_label(txt: str) -> str | None:
    """Classify a raw CAD text string into `'indoor'`, `'kitchen_appliance'`, `'exterior'`, `'void_2f'`, or `None`."""
    t = _norm(txt)
    if not t or len(t) > 18 or t.endswith("へ"):
        return None
    if any(k in t for k in KITCHEN_APPLIANCE_KEYWORDS):
        return "kitchen_appliance"
    if any(k in t for k in ("タラップ", "下屋", "フラットルーフ", "パラペット")):
        return "exterior"
    if any(tok in t for tok in IGNORE_NOTE_TOKENS):
        return None
    if re.fullmatch(r"[0-9.,+\-×xX/()m㎡帖坪寸°℃A-Za-z0-9_]+", t) and t.upper() not in (
        "LDK", "WIC", "SCL", "SIC", "CL", "UT", "UB", "WC", "PS",
    ):
        return None
    if any(k in t for k in VOID_2F_KEYWORDS):
        return "void_2f"
    if any(k in t for k in EXTERIOR_OR_VOID_KEYWORDS) and not any(k in t for k in ("玄関", "土間収納", "LDK", "洋室")):
        return "exterior"
    tu = t.upper()
    for kw in INDOOR_LABEL_KEYWORDS:
        if kw in ("CL", "PS", "UT", "UB", "WC", "SCL", "SIC", "WIC", "LDK"):
            if tu == kw or tu.startswith(kw + " ") or tu.startswith(kw + "("):
                return "indoor"
        elif kw in t:
            return "indoor"
    return None


def audit_block_zuke(
    building_ir: dict[str, Any],
    zoning: dict[str, Any],
    r1_rooms: list[Any],
    r2_rooms: list[Any],
    story_1f: dict[str, Any] | None,
    story_2f: dict[str, Any] | None,
    *,
    f1_cells_by_ref: dict[str, set[tuple[int, int]]] | None = None,
    f2_cells_by_ref: dict[str, set[tuple[int, int]]] | None = None,
    pdf_collisions: int = 0,
) -> dict[str, Any]:
    """Run all 7 geometric & topological invariants on a `build_hashira_grid_zoning` result.

    Returns a machine-checkable dict with `score_0_100`, `passed`, metric numbers, and
    localized `violations` (each carrying `story`, `kind`, `bbox_mm`, and `detail` for auto-repair & 200-DPI cropping).
    """
    xs: list[float] = list(zoning.get("xs") or [])
    ys: list[float] = list(zoning.get("ys") or [])
    room_geom: dict[str, dict[str, Any]] = zoning.get("room_geom_by_ref") or {}
    crawl_blocks: list[dict[str, Any]] = zoning.get("crawl_blocks") or []
    violations: list[dict[str, Any]] = []

    def _story_polys(rooms: list[Any]) -> list[list[list[float]]]:
        out: list[list[list[float]]] = []
        for rz in rooms:
            g = room_geom.get(rz.ref) or {}
            sps = g.get("sub_polygons") or ([g["polygon"]] if g.get("polygon") else [])
            for p in sps:
                if p and len(p) >= 3:
                    out.append(p)
        return out

    f1_polys = _story_polys(r1_rooms)
    f2_polys = _story_polys(r2_rooms)

    def _polys_env(polys: list[list[list[float]]]) -> list[float]:
        if not polys:
            return [0.0, 0.0, 0.0, 0.0]
        pts = [pt for p in polys for pt in p]
        return [
            min(p[0] for p in pts),
            min(p[1] for p in pts),
            max(p[0] for p in pts),
            max(p[1] for p in pts),
        ]

    f1_env = _polys_env(f1_polys)
    f2_env = _polys_env(f2_polys)

    # =========================================================================
    # Invariant 1: Wall-Centerline Alignment Error (`wall_zure_p95_mm`)
    # =========================================================================
    edge_errors_mm: list[float] = []
    off_wall_edges = 0
    for st_label, st_rooms, st_meta, st_env in (
        ("1F", r1_rooms, story_1f, f1_env),
        ("2F", r2_rooms, story_2f, f2_env),
    ):
        if not st_rooms or not st_meta:
            continue
        v_axes, h_axes = extract_cad_wall_axes(building_ir, st_meta, st_env)
        if not v_axes and not h_axes:
            continue
        # Detect virtual open-space LDK sub-zone shared edges (LDK① <-> LDK② or LD <-> K) so we only require 柱芯 grid alignment there
        ldk_refs = {
            rz.ref for rz in st_rooms
            if any(k in rz.name.upper() for k in ("LDK", "L・D・K", "リビング", "ダイニング", "キッチン", "居間", "台所"))
            or _norm(rz.name).upper() in ("LD", "DK", "K", "L", "D")
        }
        # Detect virtual open-space / multi-label super-polygon internal split edges (e.g. LDK①<->LDK②, LD<->K, or
        # sliding-door multi-label super-rooms like ['洋室B','洋室C'] / ['L・D・K','洋室A'] that have no solid double-wall)
        sibling_groups: list[set[str]] = []
        if len(ldk_refs) >= 2:
            sibling_groups.append(set(ldk_refs))
        for rm_raw_s in (st_meta.get("rooms") or []):
            rpoly_s = rm_raw_s.get("polygon") or []
            if len(rpoly_s) < 4:
                continue
            inside_refs = {
                rz_s.ref for rz_s in st_rooms
                if (room_geom.get(rz_s.ref) or {}).get("centroid")
                and _pt_in_poly(
                    float(room_geom[rz_s.ref]["centroid"][0]),
                    float(room_geom[rz_s.ref]["centroid"][1]),
                    rpoly_s,
                )
            }
            if len(inside_refs) >= 2:
                sibling_groups.append(inside_refs)

        def _is_shared_sibling_split_edge(rz_ref: str, is_vert: bool, coord_v: float, s0_v: float, s1_v: float) -> bool:
            rel_siblings: set[str] = set()
            for sg in sibling_groups:
                if rz_ref in sg:
                    rel_siblings |= (sg - {rz_ref})
            if not rel_siblings:
                return False
            for sib_ref in rel_siblings:
                g_sib = room_geom.get(sib_ref) or {}
                sps_sib = g_sib.get("sub_polygons") or ([g_sib["polygon"]] if g_sib.get("polygon") else [])
                for sp_s in sps_sib:
                    ms = len(sp_s)
                    for ks in range(ms):
                        sx0, sy0 = float(sp_s[ks][0]), float(sp_s[ks][1])
                        sx1, sy1 = float(sp_s[(ks + 1) % ms][0]), float(sp_s[(ks + 1) % ms][1])
                        if is_vert and abs(sx0 - sx1) <= 2.0 and abs(0.5 * (sx0 + sx1) - coord_v) <= 5.0:
                            if min(s1_v, max(sy0, sy1)) - max(s0_v, min(sy0, sy1)) >= 380.0:
                                return True
                        elif (not is_vert) and abs(sy0 - sy1) <= 2.0 and abs(0.5 * (sy0 + sy1) - coord_v) <= 5.0:
                            if min(s1_v, max(sx0, sx1)) - max(s0_v, min(sx0, sx1)) >= 380.0:
                                return True
            return False

        for rz in st_rooms:
            g = room_geom.get(rz.ref) or {}
            sps = g.get("sub_polygons") or ([g["polygon"]] if g.get("polygon") else [])
            for poly in sps:
                m = len(poly)
                for k in range(m):
                    ax, ay = float(poly[k][0]), float(poly[k][1])
                    bx, by = float(poly[(k + 1) % m][0]), float(poly[(k + 1) % m][1])
                    seg_len = math.hypot(bx - ax, by - ay)
                    if seg_len < 450.0:
                        continue
                    if abs(ax - bx) <= 2.0:
                        x_e = 0.5 * (ax + bx)
                        ya, yb = min(ay, by), max(ay, by)
                        # Skip pure internal split edge between sibling zones of one multi-label open CAD super-polygon
                        if _is_shared_sibling_split_edge(rz.ref, True, x_e, ya, yb):
                            continue
                        cands = [
                            abs(x_e - xv)
                            for xv, y0, y1 in v_axes
                            if (min(yb, y1) - max(ya, y0)) >= min(280.0, (yb - ya) * 0.30)
                        ]
                        err = min(cands) if cands else min((abs(x_e - xv) for xv, _, _ in v_axes), default=0.0)
                        edge_errors_mm.append(round(err, 1))
                        if err > 75.0:
                            off_wall_edges += 1
                            violations.append({
                                "story": st_label,
                                "kind": "off_wall_edge",
                                "room": rz.name,
                                "zure_mm": round(err, 1),
                                "bbox_mm": [x_e - 450.0, ya - 250.0, x_e + 450.0, yb + 250.0],
                                "detail": f"{st_label} {rz.name} vertical edge x={x_e:.0f}mm off CAD wall by {err:.0f}mm",
                            })
                    elif abs(ay - by) <= 2.0:
                        y_e = 0.5 * (ay + by)
                        xa, xb = min(ax, bx), max(ax, bx)
                        if _is_shared_sibling_split_edge(rz.ref, False, y_e, xa, xb):
                            continue
                        cands = [
                            abs(y_e - yv)
                            for yv, x0, x1 in h_axes
                            if (min(xb, x1) - max(xa, x0)) >= min(280.0, (xb - xa) * 0.30)
                        ]
                        err = min(cands) if cands else min((abs(y_e - yv) for yv, _, _ in h_axes), default=0.0)
                        edge_errors_mm.append(round(err, 1))
                        if err > 75.0:
                            off_wall_edges += 1
                            violations.append({
                                "story": st_label,
                                "kind": "off_wall_edge",
                                "room": rz.name,
                                "zure_mm": round(err, 1),
                                "bbox_mm": [xa - 250.0, y_e - 450.0, xb + 250.0, y_e + 450.0],
                                "detail": f"{st_label} {rz.name} horizontal edge y={y_e:.0f}mm off CAD wall by {err:.0f}mm",
                            })

    edge_errors_sorted = sorted(edge_errors_mm)
    p95_idx = min(len(edge_errors_sorted) - 1, int(len(edge_errors_sorted) * 0.95)) if edge_errors_sorted else 0
    wall_zure_p95_mm = edge_errors_sorted[p95_idx] if edge_errors_sorted else 0.0
    wall_zure_median_mm = edge_errors_sorted[len(edge_errors_sorted) // 2] if edge_errors_sorted else 0.0

    # =========================================================================
    # Invariant 2: Indoor Label Coverage & Exterior / 2F-Void Exclusion
    # =========================================================================
    uncovered_indoor_labels = 0
    exterior_bleed_labels = 0
    all_texts = building_ir.get("texts") or []
    b1_inner = story_inner_bbox(story_1f)
    b2_inner = story_inner_bbox(story_2f)
    seen_lbl_pts_by_st: dict[str, list[tuple[float, float, str]]] = {"1F": [], "2F": []}
    flagged_kitchen_storage_refs: set[str] = set()

    for tv in all_texts:
        raw_t = _norm(str(tv.get("text") or ""))
        cls = _is_clean_room_label(raw_t)
        if cls is None:
            continue
        mapped = map_text_to_story(tv, story_1f, story_2f, b1_inner, b2_inner, max_pad_mm=450.0)
        if not mapped:
            continue
        st_label, (px, py), _ = mapped
        st_polys = f1_polys if st_label == "1F" else f2_polys
        st_env = f1_env if st_label == "1F" else f2_env
        if not st_polys:
            continue
        if not (st_env[0] - 420.0 <= px <= st_env[2] + 420.0 and st_env[1] - 420.0 <= py <= st_env[3] + 420.0):
            continue
        seen_lbl_pts = seen_lbl_pts_by_st[st_label]
        if any(math.hypot(px - sx, py - sy) <= 350.0 and raw_t == st_t for sx, sy, st_t in seen_lbl_pts):
            continue
        seen_lbl_pts.append((px, py, raw_t))

        if cls == "indoor":
            if not _pt_in_or_near_polys(px, py, st_polys, tol_mm=125.0):
                uncovered_indoor_labels += 1
                violations.append({
                    "story": st_label,
                    "kind": "uncovered_indoor_label",
                    "label": raw_t,
                    "pt_mm": [round(px, 1), round(py, 1)],
                    "bbox_mm": [px - 1100.0, py - 1100.0, px + 1100.0, py + 1100.0],
                    "detail": f"{st_label} indoor label '{raw_t}' at ({px:.0f},{py:.0f}) outside block union",
                })
            elif ("キッチン" in raw_t or "ｷｯﾁﾝ" in raw_t or "ダイニング" in raw_t) and st_label == "1F":
                for rz_c in r1_rooms:
                    g_c = room_geom.get(rz_c.ref) or {}
                    sps_c = g_c.get("sub_polygons") or ([g_c["polygon"]] if g_c.get("polygon") else [])
                    if any(_pt_in_poly(px, py, pc) for pc in sps_c):
                        if any(bad_n in _norm(rz_c.name) for bad_n in ("収納", "物入", "押入", "WIC", "クローゼット", "トイレ")):
                            uncovered_indoor_labels += 1
                            violations.append({
                                "story": st_label,
                                "kind": "misclassified_kitchen_label",
                                "label": raw_t,
                                "bbox_mm": [px - 1300.0, py - 1300.0, px + 1300.0, py + 1300.0],
                                "detail": f"{st_label} '{raw_t}' misclassified inside storage block '{rz_c.name}'",
                            })
                        break
        elif cls == "kitchen_appliance" and st_label == "1F":
            for rz_c in r1_rooms:
                g_c = room_geom.get(rz_c.ref) or {}
                sps_c = g_c.get("sub_polygons") or ([g_c["polygon"]] if g_c.get("polygon") else [])
                if any(_pt_in_poly(px, py, pc) for pc in sps_c):
                    if (
                        rz_c.ref not in flagged_kitchen_storage_refs
                        and any(bad_n in _norm(rz_c.name) for bad_n in ("収納", "物入", "押入", "WIC", "クローゼット", "トイレ"))
                        and float(g_c.get("area_m2") or 0.0) >= 3.2
                    ):
                        flagged_kitchen_storage_refs.add(rz_c.ref)
                        uncovered_indoor_labels += 1
                        violations.append({
                            "story": st_label,
                            "kind": "misclassified_kitchen_label",
                            "label": raw_t,
                            "bbox_mm": [px - 1300.0, py - 1300.0, px + 1300.0, py + 1300.0],
                            "detail": f"{st_label} kitchen appliance '{raw_t}' enclosed inside large storage block '{rz_c.name}'",
                        })
                    break
        elif cls == "exterior" or (cls == "void_2f" and st_label == "2F"):
            if any(_pt_in_poly(px, py, p) and _dist_pt_to_poly_edges(px, py, p) > 155.0 for p in st_polys):
                exterior_bleed_labels += 1
                violations.append({
                    "story": st_label,
                    "kind": "exterior_or_void_bleed",
                    "label": raw_t,
                    "pt_mm": [round(px, 1), round(py, 1)],
                    "bbox_mm": [px - 1200.0, py - 1200.0, px + 1200.0, py + 1200.0],
                    "detail": f"{st_label} non-floor/exterior '{raw_t}' at ({px:.0f},{py:.0f}) absorbed into conditioned block",
                })

    # Invariant 2b: 4-Quadrant Structural Column-Envelope Bleed (`下屋` lower-roof / overhang without `柱` posts!)
    indoor_pts_by_st: dict[str, list[tuple[float, float]]] = {"1F": [], "2F": []}
    for st_k, pts_k in seen_lbl_pts_by_st.items():
        for lx, ly, lt in pts_k:
            if _is_clean_room_label(lt) == "indoor":
                indoor_pts_by_st[st_k].append((lx, ly))

    for st_label, st_rooms, st_meta, st_env in (
        ("1F", r1_rooms, story_1f, f1_env),
        ("2F", r2_rooms, story_2f, f2_env),
    ):
        if not st_rooms or not st_meta:
            continue
        raw_cols = [
            (float(c["at"][0]), float(c["at"][1]))
            for c in (st_meta.get("columns") or [])
            if c.get("at") and len(c["at"]) >= 2
            and st_env[0] - 800.0 <= float(c["at"][0]) <= st_env[2] + 800.0
            and st_env[1] - 800.0 <= float(c["at"][1]) <= st_env[3] + 800.0
        ]
        # Keep clustered structural columns (within 4.6m of >= 2 other columns)
        st_cols = [
            (cx, cy) for cx, cy in raw_cols
            if sum(1 for ox, oy in raw_cols if 10.0 < math.hypot(cx - ox, cy - oy) <= 4600.0) >= 2
        ]
        if len(st_cols) < 20:
            continue
        for rz in st_rooms:
            g = room_geom.get(rz.ref) or {}
            sps = g.get("sub_polygons") or ([g["polygon"]] if g.get("polygon") else [])
            if not sps:
                continue
            rbb = g.get("bbox")
            if not rbb or len(rbb) != 4:
                continue
            # Sample 455mm grid inside block polygon (>= 230mm inset from block edges)
            nx_s = max(1, int((float(rbb[2]) - float(rbb[0])) / 455.0))
            ny_s = max(1, int((float(rbb[3]) - float(rbb[1])) / 455.0))
            bad_pts: list[tuple[float, float]] = []
            cell_area_m2 = ((float(rbb[2]) - float(rbb[0])) / nx_s) * ((float(rbb[3]) - float(rbb[1])) / ny_s) / 1.0e6
            for ix_s in range(nx_s):
                px_s = float(rbb[0]) + (ix_s + 0.5) * (float(rbb[2]) - float(rbb[0])) / nx_s
                for iy_s in range(ny_s):
                    py_s = float(rbb[1]) + (iy_s + 0.5) * (float(rbb[3]) - float(rbb[1])) / ny_s
                    if not any(_pt_in_poly(px_s, py_s, sp) and _dist_pt_to_poly_edges(px_s, py_s, sp) >= 180.0 for sp in sps):
                        continue
                    q_nw = any(cx <= px_s + 320.0 and cy >= py_s - 320.0 for cx, cy in st_cols)
                    q_ne = any(cx >= px_s - 320.0 and cy >= py_s - 320.0 for cx, cy in st_cols)
                    q_sw = any(cx <= px_s + 320.0 and cy <= py_s + 320.0 for cx, cy in st_cols)
                    q_se = any(cx >= px_s - 320.0 and cy <= py_s + 320.0 for cx, cy in st_cols)
                    if not (q_nw and q_ne and q_sw and q_se):
                        # Exempt genuine labeled cantilever bay ONLY if an indoor room label sits within 950mm of this overhang
                        if any(math.hypot(px_s - lx, py_s - ly) <= 950.0 for lx, ly in indoor_pts_by_st[st_label]):
                            continue
                        bad_pts.append((px_s, py_s))
            bleed_m2 = len(bad_pts) * cell_area_m2
            if bleed_m2 >= 0.72 and bad_pts:
                bx0 = min(p[0] for p in bad_pts) - 500.0
                by0 = min(p[1] for p in bad_pts) - 500.0
                bx1 = max(p[0] for p in bad_pts) + 500.0
                by1 = max(p[1] for p in bad_pts) + 500.0
                exterior_bleed_labels += 1
                violations.append({
                    "story": st_label,
                    "kind": "lower_roof_or_column_hull_bleed",
                    "room": rz.name,
                    "bleed_area_m2": round(bleed_m2, 2),
                    "bbox_mm": [bx0, by0, bx1, by1],
                    "detail": f"{st_label} {rz.name} bleeds {bleed_m2:.2f}m² outside 4-quadrant 柱(column) envelope (1F lower roof 下屋 / exterior)",
                })

    # =========================================================================
    # Invariant 3: Staircase & 2F Hall Completeness (Indoor Stairs Only)
    # =========================================================================
    uncovered_stairs = 0
    for st_label, st_meta, st_polys, st_env in (
        ("1F", story_1f, f1_polys, f1_env),
        ("2F", story_2f, f2_polys, f2_env),
    ):
        if not st_meta or not st_polys:
            continue
        cond_room_polys: list[list[list[float]]] = []
        for rm_raw in st_meta.get("rooms") or []:
            nms_raw = "".join(str(x) for x in (rm_raw.get("names") or []))
            if str(rm_raw.get("zoneKind") or "") == "exterior" or any(k in nms_raw for k in EXTERIOR_OR_VOID_KEYWORDS):
                continue
            rbb_raw = rm_raw.get("bbox")
            if rbb_raw and len(rbb_raw) == 4:
                x0r, y0r, x1r, y1r = [float(v) for v in rbb_raw]
                cond_room_polys.append([[x0r, y0r], [x1r, y0r], [x1r, y1r], [x0r, y1r]])
        for st_obj in st_meta.get("stairs") or []:
            sbb = st_obj.get("bbox")
            if not sbb or len(sbb) != 4:
                continue
            steps_n = int(st_obj.get("steps") or 0)
            pitch_mm = float(st_obj.get("pitchMm") or 0.0)
            # Filter out exterior porch entrance steps (<=5 steps with >=275mm tread, or outside conditioned rooms & 2F)
            if steps_n <= 5 and pitch_mm >= 275.0:
                continue
            sb = [float(v) for v in sbb]
            if cond_room_polys and _bbox_ov_ratio(sb, cond_room_polys, samples=4) < 0.12:
                if not f2_polys or _bbox_ov_ratio(sb, f2_polys, samples=4) < 0.12:
                    continue
            if sb[2] < st_env[0] - 500.0 or sb[0] > st_env[2] + 500.0 or sb[3] < st_env[1] - 500.0 or sb[1] > st_env[3] + 500.0:
                continue
            cov = _bbox_ov_ratio(sb, st_polys, samples=5)
            if cov < 0.88:
                uncovered_stairs += 1
                violations.append({
                    "story": st_label,
                    "kind": "uncovered_stair",
                    "coverage": round(cov, 2),
                    "bbox_mm": [sb[0] - 600.0, sb[1] - 600.0, sb[2] + 600.0, sb[3] + 600.0],
                    "detail": f"{st_label} staircase bbox {sb} only {cov*100:.0f}% enclosed by blocks",
                })

    # =========================================================================
    # Invariant 4: Disconnected Room Islands & Parasitic Thin Tentacles (< 580mm)
    # =========================================================================
    disconnected_blocks = 0
    tentacle_cells = 0
    for st_label, st_rooms, cells_map in (
        ("1F", r1_rooms, f1_cells_by_ref or {}),
        ("2F", r2_rooms, f2_cells_by_ref or {}),
    ):
        if not st_rooms:
            continue
        if cells_map and len(xs) >= 2 and len(ys) >= 2:
            owner_of: dict[tuple[int, int], str] = {}
            for rf, cs in cells_map.items():
                for c in cs:
                    owner_of[c] = rf
            name_by_ref = {rz.ref: rz.name for rz in st_rooms}
            for rz in st_rooms:
                cs = cells_map.get(rz.ref) or set()
                if not cs:
                    continue
                # Check connected components
                rem = set(cs)
                comps: list[set[tuple[int, int]]] = []
                while rem:
                    seed = next(iter(rem))
                    comp = {seed}
                    rem.remove(seed)
                    q = [seed]
                    while q:
                        ix, iy = q.pop()
                        for nb in ((ix + 1, iy), (ix - 1, iy), (ix, iy + 1), (ix, iy - 1)):
                            if nb in rem:
                                rem.remove(nb)
                                comp.add(nb)
                                q.append(nb)
                    comps.append(comp)
                if len(comps) > 1:
                    disconnected_blocks += len(comps) - 1
                    comps.sort(key=len)
                    c_bad = next(iter(comps[0]))
                    violations.append({
                        "story": st_label,
                        "kind": "disconnected_block",
                        "room": rz.name,
                        "room_ref": rz.ref,
                        "cell": list(c_bad),
                        "bbox_mm": [xs[c_bad[0]] - 800.0, ys[c_bad[1]] - 800.0, xs[c_bad[0] + 1] + 800.0, ys[c_bad[1] + 1] + 800.0],
                        "detail": f"{st_label} {rz.name} split into {len(comps)} disconnected cell islands",
                    })
                # Check parasitic thin tentacle cells (ONLY on non-rectangular >=6-vertex blocks where removing cell does not add corners!)
                g_cur = room_geom.get(rz.ref) or {}
                poly_cur = g_cur.get("polygon") or []
                if len(cs) >= 2 and len(poly_cur) >= 6:
                    v_axes_st, h_axes_st = extract_cad_wall_axes(
                        building_ir,
                        story_1f if st_label == "1F" else story_2f,
                        f1_env if st_label == "1F" else f2_env,
                    )
                    for ix, iy in cs:
                        cw = xs[ix + 1] - xs[ix]
                        ch = ys[iy + 1] - ys[iy]
                        if min(cw, ch) > 580.0:
                            continue
                        own_len = 0.0
                        own_deg = 0
                        other_lens: dict[str, float] = defaultdict(float)
                        other_degs: dict[str, int] = defaultdict(int)
                        for nb, el, is_v, coord_line, s0, s1 in (
                            ((ix - 1, iy), ch, True, xs[ix], ys[iy], ys[iy + 1]),
                            ((ix + 1, iy), ch, True, xs[ix + 1], ys[iy], ys[iy + 1]),
                            ((ix, iy - 1), cw, False, ys[iy], xs[ix], xs[ix + 1]),
                            ((ix, iy + 1), cw, False, ys[iy + 1], xs[ix], xs[ix + 1]),
                        ):
                            ow = owner_of.get(nb)
                            if ow == rz.ref:
                                own_len += el
                                own_deg += 1
                            elif ow is not None:
                                # Do not accuse a cell of protruding into `ow` across a real CAD wall on that shared edge!
                                if is_v:
                                    has_w = any(abs(coord_line - xv) <= 85.0 and (min(s1, y1) - max(s0, y0)) >= el * 0.45 for xv, y0, y1 in v_axes_st)
                                else:
                                    has_w = any(abs(coord_line - yv) <= 85.0 and (min(s1, x1) - max(s0, x0)) >= el * 0.45 for yv, x0, x1 in h_axes_st)
                                if not has_w:
                                    other_lens[ow] += el
                                    other_degs[ow] += 1
                        if own_deg <= 1 and other_lens:
                            best_oth, best_oth_len = max(other_lens.items(), key=lambda kv: kv[1])
                            if best_oth_len > own_len * 1.45 and (other_degs[best_oth] >= 2 or best_oth_len >= max(cw, ch)):
                                tentacle_cells += 1
                                violations.append({
                                    "story": st_label,
                                    "kind": "parasitic_tentacle",
                                    "room": rz.name,
                                    "room_ref": rz.ref,
                                    "target_ref": best_oth,
                                    "cell": [ix, iy],
                                    "bbox_mm": [xs[ix] - 900.0, ys[iy] - 900.0, xs[ix + 1] + 900.0, ys[iy + 1] + 900.0],
                                    "detail": f"{st_label} {rz.name} extends {min(cw, ch):.0f}mm tentacle cell {ix,iy} into {name_by_ref.get(best_oth, best_oth)}",
                                })
        else:
            # Polygon fallback check for disconnected sub_polygons
            for rz in st_rooms:
                g = room_geom.get(rz.ref) or {}
                sps = g.get("sub_polygons") or []
                if len(sps) > 1:
                    disconnected_blocks += len(sps) - 1
                    p0 = sps[-1][0]
                    violations.append({
                        "story": st_label,
                        "kind": "disconnected_block",
                        "room": rz.name,
                        "bbox_mm": [p0[0] - 900.0, p0[1] - 900.0, p0[0] + 900.0, p0[1] + 900.0],
                        "detail": f"{st_label} {rz.name} has {len(sps)} disconnected polygons",
                    })

    # =========================================================================
    # Invariant 5: Standalone Toilet & Cross-Wall Room Intrusion Separation
    # =========================================================================
    merged_room_violations = 0
    for st_label, st_rooms, st_meta in (("1F", r1_rooms, story_1f), ("2F", r2_rooms, story_2f)):
        for rz in st_rooms:
            g = room_geom.get(rz.ref) or {}
            a_m2 = float(g.get("area_m2") or getattr(rz, "area_m2", 0.0))
            nm = _norm(rz.name)
            if ("トイレ" in nm or nm.upper() == "WC") and a_m2 > 4.6:
                merged_room_violations += 1
                bb = g.get("bbox") or rz.bbox_mm
                violations.append({
                    "story": st_label,
                    "kind": "oversized_merged_toilet",
                    "room": rz.name,
                    "bbox_mm": list(bb),
                    "detail": f"{st_label} standalone toilet '{rz.name}' bloated to {a_m2:.2f}m² (> 4.6m²)",
                })
        # Invariant 5b: Cross-Wall Foreign Block Intrusion into Single-Room CAD Polygons
        if st_meta and st_rooms:
            for rm_raw in st_meta.get("rooms") or []:
                raw_names = [_norm(str(x)) for x in (rm_raw.get("names") or []) if _norm(str(x))]
                if not raw_names:
                    continue
                joined_rn = " ".join(raw_names)
                if str(rm_raw.get("zoneKind") or "") in ("exterior", "void") or any(k in joined_rn for k in EXTERIOR_OR_VOID_KEYWORDS + VOID_2F_KEYWORDS):
                    continue
                # Skip open LDK / multi-bedroom super-polygons that are meant to be split into sub-rooms
                hab_tokens = [n for n in raw_names if any(k in n for k in ("LDK", "L・D・K", "リビング", "ダイニング", "洋室", "寝室", "主寝室", "和室", "書斎"))]
                if len(hab_tokens) >= 2 or any(k in joined_rn for k in ("LDK", "L・D・K", "リビング")):
                    continue
                rpoly_raw = rm_raw.get("polygon") or []
                rbb_raw = rm_raw.get("bbox") or []
                raw_area = float(rm_raw.get("areaM2") or rm_raw.get("area") or 0.0)
                if len(rpoly_raw) < 4 or len(rbb_raw) != 4 or not (2.4 <= raw_area <= 24.0):
                    continue
                primary_toks = [
                    re.sub(r"[（(].*?[)）]", "", n).replace("クローゼット", "").replace("収納", "").strip()
                    for n in raw_names
                ]
                primary_toks = [p for p in primary_toks if len(p) >= 2]
                if not primary_toks:
                    continue
                nx_r = max(4, int((float(rbb_raw[2]) - float(rbb_raw[0])) / 400.0))
                ny_r = max(4, int((float(rbb_raw[3]) - float(rbb_raw[1])) / 400.0))
                tot_in = 0
                usurp_by: dict[str, int] = defaultdict(int)
                for ix_r in range(nx_r):
                    px_r = float(rbb_raw[0]) + (ix_r + 0.5) * (float(rbb_raw[2]) - float(rbb_raw[0])) / nx_r
                    for iy_r in range(ny_r):
                        py_r = float(rbb_raw[1]) + (iy_r + 0.5) * (float(rbb_raw[3]) - float(rbb_raw[1])) / ny_r
                        if not (_pt_in_poly(px_r, py_r, rpoly_raw) and _dist_pt_to_poly_edges(px_r, py_r, rpoly_raw) >= 120.0):
                            continue
                        tot_in += 1
                        for rz_o in st_rooms:
                            nm_o = _norm(rz_o.name)
                            # Match if block shares primary room name, closet/WIC synonym, or intentional bath/washroom or hall/stair grouping
                            if any(pt in nm_o or nm_o in pt for pt in primary_toks):
                                continue
                            if any(k in joined_rn.upper() for k in ("ウォークイン", "WIC", "クローク", "クローゼット")) and any(
                                k in nm_o.upper() for k in ("ウォークイン", "WIC", "クローク", "クローゼット")
                            ):
                                continue
                            if any(k in joined_rn.upper() for k in ("シューズ", "SCL", "SIC", "土間")) and any(
                                k in nm_o.upper() for k in ("シューズ", "SCL", "SIC", "土間", "玄関")
                            ):
                                continue
                            if any(k in joined_rn for k in ("浴室", "脱衣", "洗面", "UT", "ユーティリ")) and any(k in nm_o for k in ("浴室", "脱衣", "洗面", "UT", "ユーティリ")):
                                continue
                            if any(k in joined_rn for k in ("ホール", "廊下", "階段", "玄関")) and any(k in nm_o for k in ("ホール", "廊下", "階段", "玄関")):
                                continue
                            g_o = room_geom.get(rz_o.ref) or {}
                            sps_o = g_o.get("sub_polygons") or ([g_o["polygon"]] if g_o.get("polygon") else [])
                            if any(_pt_in_poly(px_r, py_r, sp_o) for sp_o in sps_o):
                                usurp_by[rz_o.name] += 1
                                break
                if tot_in >= 6 and usurp_by:
                    worst_blk, worst_cnt = max(usurp_by.items(), key=lambda kv: kv[1])
                    frac = worst_cnt / tot_in
                    usurp_m2 = raw_area * frac
                    if usurp_m2 >= 1.15 and frac >= 0.20:
                        merged_room_violations += 1
                        violations.append({
                            "story": st_label,
                            "kind": "cross_wall_room_intrusion",
                            "room": worst_blk,
                            "victim_room": "/".join(primary_toks),
                            "intrusion_m2": round(usurp_m2, 2),
                            "bbox_mm": [float(v) for v in rbb_raw],
                            "detail": f"{st_label} '{worst_blk}' crossed CAD wall and usurped {usurp_m2:.2f}m² ({frac*100:.0f}%) of '{'/'.join(primary_toks)}'",
                        })

    # =========================================================================
    # Invariant 6: Crawlspace (`床下`) Topological Fidelity
    # =========================================================================
    crawl_violations = 0
    if crawl_blocks:
        cb_sup = next((b for b in crawl_blocks if int(b["no"]) == 1), None)
        cb_hs = next((b for b in crawl_blocks if int(b["no"]) == 2), None)
        if cb_sup is None or cb_hs is None:
            crawl_violations += 1
            violations.append({
                "story": "B",
                "kind": "missing_supply_or_heatsource",
                "bbox_mm": f1_env,
                "detail": "Crawlspace missing ①給気室 or ②熱源室",
            })
        else:
            sup_a = float(cb_sup.get("area_m2") or 0.0)
            sup_bb = cb_sup.get("bbox") or [0, 0, 0, 0]
            sup_min_dim = min(float(sup_bb[2]) - float(sup_bb[0]), float(sup_bb[3]) - float(sup_bb[1]))
            if not (0.68 <= sup_a <= 2.50):
                crawl_violations += 1
                violations.append({
                    "story": "B",
                    "kind": "supply_area_out_of_bounds",
                    "bbox_mm": list(sup_bb),
                    "detail": f"①給気室 area {sup_a:.2f}m² outside [0.68, 2.50]m²",
                })
            if sup_min_dim < 720.0:
                crawl_violations += 1
                violations.append({
                    "story": "B",
                    "kind": "supply_slit_too_narrow",
                    "bbox_mm": list(sup_bb),
                    "detail": f"①給気室 min width {sup_min_dim:.0f}mm < 720mm (cannot fit 600角 return grille + FP板)",
                })
            # Check ①給気室 is anchored within <=2.2m of 1F indoor staircase when 2F exists
            if r2_rooms and story_1f:
                in_stairs_1f = [
                    [float(v) for v in s["bbox"]]
                    for s in (story_1f.get("stairs") or [])
                    if s.get("bbox") and len(s["bbox"]) == 4 and not (int(s.get("steps") or 0) <= 5 and float(s.get("pitchMm") or 0.0) >= 275.0)
                ]
                if in_stairs_1f:
                    def _bb_gap(a: list[float], b: list[float]) -> float:
                        gx = max(0.0, max(a[0] - b[2], b[0] - a[2]))
                        gy = max(0.0, max(a[1] - b[3], b[1] - a[3]))
                        return math.hypot(gx, gy)
                    min_st_gap = min(_bb_gap([float(x) for x in sup_bb], sb) for sb in in_stairs_1f)
                    if min_st_gap > 1400.0:
                        crawl_violations += 1
                        violations.append({
                            "story": "B",
                            "kind": "supply_far_from_stair",
                            "bbox_mm": list(sup_bb),
                            "detail": f"①給気室 displaced {min_st_gap:.0f}mm from 1F staircase (> 1400mm)",
                        })
            # Check ①給気室 does not protrude outside 1F envelope
            if f1_polys and _bbox_ov_ratio(sup_bb, f1_polys, samples=4) < 0.90:
                crawl_violations += 1
                violations.append({
                    "story": "B",
                    "kind": "supply_protrudes_outside_1f",
                    "bbox_mm": list(sup_bb),
                    "detail": "①給気室 protrudes outside 1F conditioned envelope",
                })
            # Check no crawlspace bay L-wraps ①給気室 (bbox of another block strictly encloses >= 2 orthogonal sides of ①)
            for ob in crawl_blocks:
                if int(ob["no"]) == 1:
                    continue
                op = ob.get("polygon") or []
                if len(op) > 4:
                    obb = ob.get("bbox") or [0, 0, 0, 0]
                    wraps_x = (obb[0] < sup_bb[0] - 50.0 and obb[2] > sup_bb[1] and obb[2] >= sup_bb[2] - 10.0) or (
                        obb[2] > sup_bb[2] + 50.0 and obb[0] <= sup_bb[0] + 10.0
                    )
                    wraps_y = (obb[1] < sup_bb[1] - 50.0 and obb[3] >= sup_bb[3] - 10.0) or (
                        obb[3] > sup_bb[3] + 50.0 and obb[1] <= sup_bb[1] + 10.0
                    )
                    if wraps_x and wraps_y:
                        crawl_violations += 1
                        violations.append({
                            "story": "B",
                            "kind": "bay_wraps_supply_chamber",
                            "bbox_mm": list(obb),
                            "detail": f"Crawlspace block {ob['no']} ({ob['name']}) L-wraps ①給気室",
                        })
            # Check ②熱源室 overlaps 1F LDK
            ldk_refs_1f = {
                rz.ref for rz in r1_rooms
                if any(k in rz.name.upper() for k in ("LDK", "リビング", "ダイニング", "キッチン", "居間"))
            }
            ov_1f_hs = set(cb_hs.get("overlap_1f") or [])
            if ldk_refs_1f and not (ov_1f_hs & ldk_refs_1f):
                crawl_violations += 1
                violations.append({
                    "story": "B",
                    "kind": "heatsource_outside_ldk",
                    "bbox_mm": list(cb_hs.get("bbox") or f1_env),
                    "detail": f"②熱源室 overlaps {ov_1f_hs}, missing 1F LDK ({ldk_refs_1f})",
                })
            # Check no peripheral bay is a tiny sub-0.80m² sliver, <650mm thin strip, or disconnected
            for ob in crawl_blocks:
                if int(ob["no"]) >= 3:
                    ob_a = float(ob.get("area_m2") or 0.0)
                    obb_s = ob.get("bbox") or [0, 0, 1000, 1000]
                    ob_min_d = min(float(obb_s[2]) - float(obb_s[0]), float(obb_s[3]) - float(obb_s[1]))
                    if ob_a < 0.80 or (ob_min_d < 650.0 and ob_a < 2.20):
                        crawl_violations += 1
                        violations.append({
                            "story": "B",
                            "kind": "tiny_crawlspace_sliver",
                            "bbox_mm": list(ob.get("bbox") or f1_env),
                            "detail": f"Crawlspace block {ob['no']} is thin sliver ({ob_a:.2f}m², min_dim={ob_min_d:.0f}mm)",
                        })
                if len(ob.get("sub_polygons") or []) > 1:
                    crawl_violations += 1
                    violations.append({
                        "story": "B",
                        "kind": "disconnected_crawlspace_bay",
                        "bbox_mm": list(ob.get("bbox") or f1_env),
                        "detail": f"Crawlspace block {ob['no']} is split into {len(ob['sub_polygons'])} islands",
                    })

    # =========================================================================
    # Composite Score (0 .. 100) — Sensitive, monotonic metric for pstack Hillclimb
    # =========================================================================
    penalty = (
        max(0.0, wall_zure_p95_mm - 20.0) * 0.12
        + off_wall_edges * 3.5
        + uncovered_indoor_labels * 6.0
        + exterior_bleed_labels * 6.0
        + uncovered_stairs * 7.0
        + disconnected_blocks * 6.0
        + tentacle_cells * 5.0
        + merged_room_violations * 6.0
        + crawl_violations * 6.0
        + pdf_collisions * 3.0
    )
    score = round(max(0.0, 100.0 - penalty), 2)
    total_hard_violations = (
        off_wall_edges
        + uncovered_indoor_labels
        + exterior_bleed_labels
        + uncovered_stairs
        + disconnected_blocks
        + tentacle_cells
        + merged_room_violations
        + crawl_violations
        + pdf_collisions
    )

    return {
        "passed": total_hard_violations == 0 and wall_zure_p95_mm <= 65.0,
        "score_0_100": score,
        "total_hard_violations": total_hard_violations,
        "metrics": {
            "wall_zure_median_mm": round(wall_zure_median_mm, 1),
            "wall_zure_p95_mm": round(wall_zure_p95_mm, 1),
            "checked_edges": len(edge_errors_mm),
            "off_wall_edges": off_wall_edges,
            "uncovered_indoor_labels": uncovered_indoor_labels,
            "exterior_bleed_labels": exterior_bleed_labels,
            "uncovered_stairs": uncovered_stairs,
            "disconnected_blocks": disconnected_blocks,
            "tentacle_cells": tentacle_cells,
            "merged_room_violations": merged_room_violations,
            "crawl_violations": crawl_violations,
            "pdf_collisions": pdf_collisions,
        },
        "violations": violations,
    }
