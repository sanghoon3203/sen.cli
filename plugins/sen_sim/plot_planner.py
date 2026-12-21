"""Universal, zero-hardcoding BAQOOL plot planner (`plot_planner.py`).

Takes Rust-extracted building geometry (`walls`, `columns`, `openings`, `rooms`,
`stairs`, `foundation.footingWalls`, `chases`) and `baqool_standards.json` rules,
snaps every BAQOOL symbol to real left/right `柱` bays, inner `壁` faces, and
actual `布基礎` footing-wall centerlines, and audits the output with
`validate_plot_plan`.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

_STANDARDS_PATH = Path(__file__).resolve().parent / "data" / "baqool_standards.json"

_EXCLUDED_ROOM_TOKENS = (
    "玄関",
    "土間",
    "ポーチ",
    "バルコニー",
    "ベランダ",
    "テラス",
    "浴室",
    "UB",
    "外部",
)
_STORAGE_TOKENS = ("PS", "パイプ", "収納", "物入", "押入", "CL", "クローゼット", "WIC", "パントリー", "食品庫", "納戸", "食器棚", "カップボード")
_LDK_TOKENS = ("LDK", "リビング", "ダイニング", "DK", "居間", "キッチン")
_HALL_TOKENS = ("ホール", "廊下", "階段")
_WET_TOKENS = ("洗面", "脱衣", "ユーティリティ", "ランドリー", "トイレ", "WC")
_HAB_TOKENS = ("洋室", "和室", "寝室", "主寝室", "子供", "書斎", "フリースペース", "ファミリールーム")

_ALLOWED_GRILLE_DIMS_MM: dict[str, tuple[float, float]] = {
    "YV-15079": (790.0, 150.0),
    "YV-7560": (600.0, 75.0),
}


def load_standards() -> dict[str, Any]:
    with _STANDARDS_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _dist(a: tuple[float, float] | list[float], b: tuple[float, float] | list[float]) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1]))


def _point_to_seg_dist(
    p: tuple[float, float],
    a: tuple[float, float],
    b: tuple[float, float],
) -> tuple[float, tuple[float, float], float]:
    """Return `(distance, closest_point, t_in_0_1)`."""
    vx = b[0] - a[0]
    vy = b[1] - a[1]
    l2 = vx * vx + vy * vy
    if l2 <= 1e-9:
        return (_dist(p, a), (a[0], a[1]), 0.0)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / l2))
    proj = (a[0] + t * vx, a[1] + t * vy)
    return (_dist(p, proj), proj, t)


def _room_label(room: dict[str, Any]) -> str:
    names = room.get("names") or []
    return " ".join(str(n) for n in names if n).strip()


def _room_bbox(room: dict[str, Any]) -> tuple[float, float, float, float]:
    bb = room.get("bbox") or [0.0, 0.0, 0.0, 0.0]
    return (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))


def _bbox_area_m2(bb: tuple[float, float, float, float]) -> float:
    return max(0.0, bb[2] - bb[0]) * max(0.0, bb[3] - bb[1]) / 1.0e6


def _bbox_intersection(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> tuple[float, float, float, float] | None:
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _bbox_contains(bb: tuple[float, float, float, float], pt: tuple[float, float], pad: float = 0.0) -> bool:
    return (bb[0] - pad) <= pt[0] <= (bb[2] + pad) and (bb[1] - pad) <= pt[1] <= (bb[3] + pad)


def _rotated_item_bbox(
    cx: float,
    cy: float,
    w: float,
    h: float,
    angle_deg: float,
) -> tuple[float, float, float, float]:
    ang = math.radians(angle_deg % 180.0)
    ca = abs(math.cos(ang))
    sa = abs(math.sin(ang))
    bw = w * ca + h * sa
    bh = w * sa + h * ca
    return (cx - bw * 0.5, cy - bh * 0.5, cx + bw * 0.5, cy + bh * 0.5)


def _bboxes_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    shrink: float = 0.0,
) -> bool:
    return (
        a[0] + shrink < b[2] - shrink
        and a[2] - shrink > b[0] + shrink
        and a[1] + shrink < b[3] - shrink
        and a[3] - shrink > b[1] + shrink
    )


def _is_excluded_room(room: dict[str, Any]) -> bool:
    zk = str(room.get("zoneKind") or "")
    if zk in ("exterior", "bath", "void"):
        return True
    lbl = _room_label(room)
    up = lbl.upper()
    # Keep `階段` excluded only from grilles separately; do not mark `玄関ホール` excluded if it's a pure hall
    if "階段" in lbl:
        return False
    return any(tok in lbl or tok in up for tok in _EXCLUDED_ROOM_TOKENS)


def _is_entrance_or_exterior(room: dict[str, Any]) -> bool:
    zk = str(room.get("zoneKind") or "")
    if zk == "exterior":
        return True
    lbl = _room_label(room)
    return any(tok in lbl for tok in ("玄関", "土間", "ポーチ", "バルコニー", "ベランダ", "テラス"))


def _is_stair_room(room: dict[str, Any]) -> bool:
    return str(room.get("zoneKind") or "") == "stair" or "階段" in _room_label(room)


def _is_ldk_room(room: dict[str, Any]) -> bool:
    lbl = _room_label(room).upper()
    return any(tok.upper() in lbl for tok in _LDK_TOKENS)


def _is_storage_like(room: dict[str, Any]) -> bool:
    if str(room.get("zoneKind") or "") == "habitable":
        return False
    lbl = _room_label(room)
    up = lbl.upper()
    if float(room.get("areaM2") or 0.0) >= 8.0 and any(tok in lbl or tok in up for tok in ("LDK", "リビング", "ダイニング", "洋室", "和室", "寝室")):
        return False
    return any(tok in lbl or tok in up for tok in _STORAGE_TOKENS)


def _is_wet_room(room: dict[str, Any]) -> bool:
    lbl = _room_label(room)
    up = lbl.upper()
    return any(tok in lbl or tok in up for tok in _WET_TOKENS)


def _is_hall_room(room: dict[str, Any]) -> bool:
    lbl = _room_label(room)
    return any(tok in lbl for tok in _HALL_TOKENS)


def _is_habitable_room(room: dict[str, Any]) -> bool:
    if _is_excluded_room(room) or _is_stair_room(room):
        return False
    if str(room.get("zoneKind") or "") == "habitable":
        return True
    lbl = _room_label(room)
    return any(tok in lbl for tok in _HAB_TOKENS) or _is_ldk_room(room)


def _primary_room_title(room: dict[str, Any]) -> str:
    raw = [str(n).strip() for n in (room.get("names") or []) if str(n).strip()]
    names = [n for n in raw if not (n.startswith("(") and n.endswith(")"))] or raw
    for pref in ("LDK", "リビング", "主寝室", "寝室", "洋室", "和室", "ホール", "廊下", "洗面", "脱衣", "階段"):
        for n in names:
            if pref in n:
                return n
    return names[0] if names else "室"


def _ray_seg_dist(
    origin: tuple[float, float],
    dir_rad: float,
    max_dist: float,
    a: tuple[float, float],
    b: tuple[float, float],
) -> float | None:
    dx, dy = math.cos(dir_rad), math.sin(dir_rad)
    sx, sy = b[0] - a[0], b[1] - a[1]
    denom = dx * sy - dy * sx
    if abs(denom) < 1e-9:
        return None
    qx, qy = a[0] - origin[0], a[1] - origin[1]
    t = (qx * sy - qy * sx) / denom
    u = (qx * dy - qy * dx) / denom
    if 25.0 <= t <= max_dist and 0.0 <= u <= 1.0:
        return t
    return None


class ColumnWallSnapper:
    """Geometric snapper aligning BAQOOL symbols to real walls, `柱` bays, and `布基礎` lines."""

    def __init__(
        self,
        walls: list[dict[str, Any]],
        columns: list[dict[str, Any]],
        openings: list[dict[str, Any]],
        rooms: list[dict[str, Any]],
        footing_walls: list[dict[str, Any]] | None = None,
    ) -> None:
        self.walls = list(walls or [])
        self.columns = list(columns or [])
        self.openings = list(openings or [])
        self.rooms = list(rooms or [])
        self.footing_walls = list(footing_walls or [])

    def _column_bboxes(self) -> list[tuple[float, float, float, float]]:
        out: list[tuple[float, float, float, float]] = []
        for c in self.columns:
            at = c.get("at") or [0.0, 0.0]
            w = float(c.get("widthMm") or 105.0)
            d = float(c.get("depthMm") or w)
            out.append((at[0] - w * 0.5, at[1] - d * 0.5, at[0] + w * 0.5, at[1] + d * 0.5))
        return out

    def room_wall_faces(self, room: dict[str, Any]) -> list[dict[str, Any]]:
        """Derive inward-facing wall segments bordering `room`, grounded on CAD `walls[]` when present."""
        bb = _room_bbox(room)
        cx = (bb[0] + bb[2]) * 0.5
        cy = (bb[1] + bb[3]) * 0.5
        tol = 380.0
        faces: list[dict[str, Any]] = []

        # Collect CAD wall segments aligned with each of the 4 sides of room bbox
        side_defs = [
            ("N", True, bb[3], (0.0, -1.0), 0.0, bb[0], bb[2]),
            ("S", True, bb[1], (0.0, 1.0), 0.0, bb[0], bb[2]),
            ("E", False, bb[2], (-1.0, 0.0), 90.0, bb[1], bb[3]),
            ("W", False, bb[0], (1.0, 0.0), 90.0, bb[1], bb[3]),
        ]
        for side, is_h, edge_coord, inward, ang_deg, span_lo, span_hi in side_defs:
            matched: list[dict[str, Any]] = []
            for w in self.walls:
                wa = w.get("a") or [0.0, 0.0]
                wb = w.get("b") or [0.0, 0.0]
                th = max(60.0, float(w.get("thickness") or 120.0))
                if is_h and abs(wa[1] - wb[1]) <= 40.0:
                    wy = (wa[1] + wb[1]) * 0.5
                    if abs(wy - edge_coord) <= tol:
                        ov0 = max(span_lo, min(wa[0], wb[0]))
                        ov1 = min(span_hi, max(wa[0], wb[0]))
                        if ov1 - ov0 >= 300.0:
                            # Inner face coord is wall centerline shifted inward toward room center
                            sign = -1.0 if wy > cy else 1.0
                            matched.append({
                                "side": side,
                                "isH": True,
                                "coord": wy + sign * th * 0.5,
                                "centerCoord": wy,
                                "thickness": th,
                                "lo": ov0,
                                "hi": ov1,
                                "inward": inward,
                                "angleDeg": ang_deg,
                                "isExterior": bool(w.get("exterior")),
                                "ref": str(w.get("ref") or f"wall:{side}"),
                                "grounded": True,
                            })
                elif (not is_h) and abs(wa[0] - wb[0]) <= 40.0:
                    wx = (wa[0] + wb[0]) * 0.5
                    if abs(wx - edge_coord) <= tol:
                        ov0 = max(span_lo, min(wa[1], wb[1]))
                        ov1 = min(span_hi, max(wa[1], wb[1]))
                        if ov1 - ov0 >= 300.0:
                            sign = -1.0 if wx > cx else 1.0
                            matched.append({
                                "side": side,
                                "isH": False,
                                "coord": wx + sign * th * 0.5,
                                "centerCoord": wx,
                                "thickness": th,
                                "lo": ov0,
                                "hi": ov1,
                                "inward": inward,
                                "angleDeg": ang_deg,
                                "isExterior": bool(w.get("exterior")),
                                "ref": str(w.get("ref") or f"wall:{side}"),
                                "grounded": True,
                            })
            if matched:
                faces.extend(matched)
            elif (span_hi - span_lo) >= 600.0:
                faces.append({
                    "side": side,
                    "isH": is_h,
                    "coord": edge_coord,
                    "centerCoord": edge_coord,
                    "thickness": 105.0,
                    "lo": span_lo + 40.0,
                    "hi": span_hi - 40.0,
                    "inward": inward,
                    "angleDeg": ang_deg,
                    "isExterior": False,
                    "ref": f"room-edge:{side}",
                    "grounded": False,
                })
        return faces

    def find_clear_bay(
        self,
        face: dict[str, Any],
        item_w: float,
        item_d: float,
        clearance_mm: float = 50.0,
        avoid_pts: list[tuple[float, float]] | None = None,
        prefer_target_xy: tuple[float, float] | None = None,
        room_bbox: tuple[float, float, float, float] | None = None,
        min_gap_to_col_mm: float = 15.0,
    ) -> dict[str, Any] | None:
        """Partition `face` by real columns (`柱`) and return the best collision-free bay placement."""
        lo = float(face["lo"])
        hi = float(face["hi"])
        if hi - lo < item_w + 2.0 * min_gap_to_col_mm:
            return None

        is_h = bool(face["isH"])
        wall_c = float(face["centerCoord"])
        inner_c = float(face["coord"])
        inward_vec = face["inward"]
        perp_sign = inward_vec[1] if is_h else inward_vec[0]
        # Item center sits `clearance_mm + item_d * 0.5` inside the inner wall face
        item_c = inner_c + perp_sign * (clearance_mm + item_d * 0.5)

        # Keep item within room span along the wall; trust exact CAD inner wall face perpendicularly when grounded
        edge_pad = min(10.0, max(0.0, clearance_mm))
        if room_bbox is not None:
            if is_h:
                if not face.get("grounded"):
                    item_c = max(room_bbox[1] + item_d * 0.5 + edge_pad, min(room_bbox[3] - item_d * 0.5 - edge_pad, item_c))
                lo = max(lo, room_bbox[0] + 15.0)
                hi = min(hi, room_bbox[2] - 15.0)
            else:
                if not face.get("grounded"):
                    item_c = max(room_bbox[0] + item_d * 0.5 + edge_pad, min(room_bbox[2] - item_d * 0.5 - edge_pad, item_c))
                lo = max(lo, room_bbox[1] + 15.0)
                hi = min(hi, room_bbox[3] - 15.0)
            if hi - lo < item_w + 2.0 * min_gap_to_col_mm:
                return None

        # Collect column blocking intervals along `face`
        blocks: list[tuple[float, float]] = []
        for col in self.columns:
            at = col.get("at") or [0.0, 0.0]
            cw = float(col.get("widthMm") or 105.0)
            cd = float(col.get("depthMm") or cw)
            c_along = at[0] if is_h else at[1]
            c_perp = at[1] if is_h else at[0]
            c_half_along = (cw if is_h else cd) * 0.5
            c_half_perp = (cd if is_h else cw) * 0.5
            # Check perpendicular proximity to EITHER wall centerline OR the item sweep band
            item_p0 = item_c - item_d * 0.5 - 10.0
            item_p1 = item_c + item_d * 0.5 + 10.0
            near_wall = abs(c_perp - wall_c) <= (float(face["thickness"]) * 0.5 + c_half_perp + 30.0)
            near_item = (c_perp + c_half_perp) > item_p0 and (c_perp - c_half_perp) < item_p1
            if (near_wall or near_item) and (c_along + c_half_along) > lo and (c_along - c_half_along) < hi:
                blocks.append((c_along - c_half_along - min_gap_to_col_mm, c_along + c_half_along + min_gap_to_col_mm))

        blocks.sort()
        free_spans: list[tuple[float, float]] = []
        cur = lo
        for b0, b1 in blocks:
            if b0 > cur:
                free_spans.append((cur, b0))
            cur = max(cur, b1)
        if cur < hi:
            free_spans.append((cur, hi))

        valid_spans = [(s0, s1) for (s0, s1) in free_spans if (s1 - s0) >= item_w]
        if not valid_spans:
            return None

        avoid = avoid_pts or []
        best: tuple[float, dict[str, Any]] | None = None
        for s0, s1 in valid_spans:
            if prefer_target_xy is not None:
                tgt = prefer_target_xy[0] if is_h else prefer_target_xy[1]
                pos_along = max(s0 + item_w * 0.5, min(s1 - item_w * 0.5, tgt))
            else:
                pos_along = (s0 + s1) * 0.5
            xy = (pos_along, item_c) if is_h else (item_c, pos_along)
            # Avoid overlapping previously placed items
            min_avoid = min((_dist(xy, ap) for ap in avoid), default=9999.0)
            if min_avoid < max(item_w * 0.65, 350.0):
                # Try endpoints of the span too
                for cand_a in (s0 + item_w * 0.5, s1 - item_w * 0.5):
                    cxy = (cand_a, item_c) if is_h else (item_c, cand_a)
                    cd = min((_dist(cxy, ap) for ap in avoid), default=9999.0)
                    if cd > min_avoid:
                        xy, min_avoid, pos_along = cxy, cd, cand_a
            # Verify column-bbox non-collision directly
            ib = _rotated_item_bbox(xy[0], xy[1], item_w, item_d, float(face["angleDeg"]))
            if any(_bboxes_overlap(ib, cb, shrink=2.0) for cb in self._column_bboxes()):
                continue
            score = (s1 - s0) * 0.1
            if prefer_target_xy is not None:
                score -= _dist(xy, prefer_target_xy) * 0.6
            if min_avoid < 400.0:
                score -= 2000.0
            if face.get("grounded"):
                score += 200.0
            cand = {
                "xy": [round(xy[0]), round(xy[1])],
                "angleDeg": float(face["angleDeg"]),
                "wallRef": face["ref"],
                "wallSide": face["side"],
                "wallFaceCoord": round(inner_c, 1),
                "clearanceMm": round(abs(item_c - inner_c) - item_d * 0.5, 1),
                "targetClearanceMm": clearance_mm,
                "baySpanMm": round(s1 - s0),
                "isExteriorWall": bool(face.get("isExterior")),
                "grounded": bool(face.get("grounded")),
            }
            if best is None or score > best[0]:
                best = (score, cand)
        return best[1] if best else None

    def snap_to_wall_face(
        self,
        target_xy: tuple[float, float],
        item_w: float,
        item_d: float,
        clearance_mm: float = 50.0,
        room: dict[str, Any] | None = None,
        prefer_exterior: bool | None = None,
        avoid_pts: list[tuple[float, float]] | None = None,
    ) -> dict[str, Any] | None:
        if room is not None:
            faces = self.room_wall_faces(room)
            rb = _room_bbox(room)
        else:
            faces = []
            for w in self.walls:
                wa = w.get("a") or [0.0, 0.0]
                wb = w.get("b") or [0.0, 0.0]
                th = max(60.0, float(w.get("thickness") or 120.0))
                if abs(wa[1] - wb[1]) <= 40.0:
                    wy = (wa[1] + wb[1]) * 0.5
                    sgn = 1.0 if target_xy[1] >= wy else -1.0
                    faces.append({
                        "side": "S" if sgn > 0 else "N",
                        "isH": True,
                        "coord": wy + sgn * th * 0.5,
                        "centerCoord": wy,
                        "thickness": th,
                        "lo": min(wa[0], wb[0]),
                        "hi": max(wa[0], wb[0]),
                        "inward": (0.0, sgn),
                        "angleDeg": 0.0,
                        "isExterior": bool(w.get("exterior")),
                        "ref": str(w.get("ref") or "wall"),
                        "grounded": True,
                    })
                elif abs(wa[0] - wb[0]) <= 40.0:
                    wx = (wa[0] + wb[0]) * 0.5
                    sgn = 1.0 if target_xy[0] >= wx else -1.0
                    faces.append({
                        "side": "W" if sgn > 0 else "E",
                        "isH": False,
                        "coord": wx + sgn * th * 0.5,
                        "centerCoord": wx,
                        "thickness": th,
                        "lo": min(wa[1], wb[1]),
                        "hi": max(wa[1], wb[1]),
                        "inward": (sgn, 0.0),
                        "angleDeg": 90.0,
                        "isExterior": bool(w.get("exterior")),
                        "ref": str(w.get("ref") or "wall"),
                        "grounded": True,
                    })
            rb = None

        if prefer_exterior is not None:
            filtered = [f for f in faces if bool(f.get("isExterior")) == prefer_exterior]
            if filtered:
                faces = filtered

        best_res: tuple[float, dict[str, Any]] | None = None
        for f in faces:
            res = self.find_clear_bay(
                f,
                item_w=item_w,
                item_d=item_d,
                clearance_mm=clearance_mm,
                avoid_pts=avoid_pts,
                prefer_target_xy=target_xy,
                room_bbox=rb,
            )
            if res is None:
                continue
            d = _dist(tuple(res["xy"]), target_xy)
            snap_err = abs(float(res["clearanceMm"]) - clearance_mm)
            score = -d - snap_err * 25.0 + (150.0 if res.get("grounded") else 0.0)
            if best_res is None or score > best_res[0]:
                best_res = (score, res)
        return best_res[1] if best_res else None

    def snap_footing_opening(
        self,
        target_xy: tuple[float, float],
        opening_w: float = 600.0,
        min_corner_clearance: float = 455.0,
        exclude_bboxes: list[tuple[float, float, float, float]] | None = None,
        avoid_pts: list[tuple[float, float]] | None = None,
        interior_only: bool = True,
    ) -> dict[str, Any] | None:
        """Snap a `基礎開口希望部` red-X box strictly onto a real footing-wall centerline."""
        walls = self.footing_walls if self.footing_walls else self.walls
        if not walls:
            return None
        excludes = exclude_bboxes or []
        avoid = avoid_pts or []

        best: tuple[float, dict[str, Any]] | None = None
        for w in walls:
            is_ext = bool(w.get("isExterior", w.get("exterior", False)))
            if interior_only and is_ext:
                continue
            a = (float(w["a"][0]), float(w["a"][1]))
            b = (float(w["b"][0]), float(w["b"][1]))
            wlen = _dist(a, b)
            if wlen < opening_w + 120.0:
                continue
            # Check midpoint isn't inside excluded exterior recess / entrance doma
            wmid = ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5)
            if any(_bbox_contains(ex, wmid, pad=-20.0) for ex in excludes):
                continue
            d, proj, t = _point_to_seg_dist(target_xy, a, b)
            # Enforce corner clearance along the footing wall
            eff_clr = min(min_corner_clearance, max(120.0, (wlen - opening_w) * 0.48))
            t_min = (eff_clr + opening_w * 0.5) / wlen
            t_max = 1.0 - t_min
            if t_max < t_min:
                t_snap = 0.5
            else:
                t_snap = max(t_min, min(t_max, t))
            cx = a[0] + (b[0] - a[0]) * t_snap
            cy = a[1] + (b[1] - a[1]) * t_snap
            if any(_bbox_contains(ex, (cx, cy), pad=-10.0) for ex in excludes):
                continue
            if any(_dist((cx, cy), ap) < opening_w * 1.1 for ap in avoid):
                continue
            ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
            th = float(w.get("thicknessMm") or w.get("thickness") or 150.0)
            c_clr = min(t_snap * wlen, (1.0 - t_snap) * wlen) - opening_w * 0.5
            dist_to_wall = _point_to_seg_dist((cx, cy), a, b)[0]
            score = -d + min(c_clr, 500.0) * 0.2
            if best is None or score > best[0]:
                best = (
                    score,
                    {
                        "xy": [round(cx), round(cy)],
                        "widthMm": round(opening_w),
                        "thicknessMm": round(th),
                        "angleDeg": round(ang, 1),
                        "wallLayerId": str(w.get("layerId") or ""),
                        "wallA": [round(a[0]), round(a[1])],
                        "wallB": [round(b[0]), round(b[1])],
                        "offWallMm": round(dist_to_wall, 2),
                        "cornerClearanceMm": round(max(0.0, c_clr), 1),
                        "isExterior": is_ext,
                    },
                )
        return best[1] if best else None


def _detect_profile(stories: list[dict[str, Any]], params: dict[str, Any]) -> str:
    floor_stories = [s for s in stories if s.get("kind") in ("floor", "attic")]
    is_two_story = len(floor_stories) >= 2
    hs = str(params.get("heatSource") or "").lower()
    is_radiator = ("radiator" in hs) or ("放熱器" in hs)
    if is_radiator:
        return "floor_radiator_2f" if is_two_story else "floor_radiator_1f"
    return "floor_ac_2f" if is_two_story else "floor_ac_1f"


def _compute_exterior_floor_zones(
    rooms_1f: list[dict[str, Any]],
    rooms_2f: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute 2F `外気に接する床 (床ガラリ設置不可範囲)` over 1F `玄関/土間/ポーチ` or overhang."""
    zones: list[dict[str, Any]] = []
    if not rooms_2f:
        return zones
    ent_1f = [r for r in rooms_1f if _is_entrance_or_exterior(r)]
    cond_1f_bbs = [_room_bbox(r) for r in rooms_1f if not _is_entrance_or_exterior(r)]
    if cond_1f_bbs:
        u1 = (
            min(b[0] for b in cond_1f_bbs),
            min(b[1] for b in cond_1f_bbs),
            max(b[2] for b in cond_1f_bbs),
            max(b[3] for b in cond_1f_bbs),
        )
    else:
        u1 = None

    for r2 in rooms_2f:
        if _is_entrance_or_exterior(r2) or str(r2.get("zoneKind")) == "void":
            continue
        bb2 = _room_bbox(r2)
        for er in ent_1f:
            inter = _bbox_intersection(bb2, _room_bbox(er))
            if inter and _bbox_area_m2(inter) >= 0.45:
                zones.append({
                    "bbox": [round(v) for v in inter],
                    "reason": f"1F {_primary_room_title(er)} 直上",
                    "room2F": _primary_room_title(r2),
                })
        if u1 is not None:
            # Check significant overhang bands beyond 1F conditioned envelope
            if bb2[1] < u1[1] - 400.0:
                ov = (bb2[0], bb2[1], bb2[2], u1[1])
                if _bbox_area_m2(ov) >= 0.45:
                    zones.append({
                        "bbox": [round(v) for v in ov],
                        "reason": "1F外部オーバーハング",
                        "room2F": _primary_room_title(r2),
                    })
            if bb2[3] > u1[3] + 400.0:
                ov = (bb2[0], u1[3], bb2[2], bb2[3])
                if _bbox_area_m2(ov) >= 0.45:
                    zones.append({
                        "bbox": [round(v) for v in ov],
                        "reason": "1F外部オーバーハング",
                        "room2F": _primary_room_title(r2),
                    })
    # Deduplicate overlapping boxes
    dedup: list[dict[str, Any]] = []
    for z in zones:
        zb = tuple(float(v) for v in z["bbox"])
        if not any(
            _bbox_intersection(zb, tuple(float(v) for v in ez["bbox"])) is not None
            and _bbox_area_m2(_bbox_intersection(zb, tuple(float(v) for v in ez["bbox"]))) >= 0.7 * min(_bbox_area_m2(zb), _bbox_area_m2(tuple(float(v) for v in ez["bbox"])))
            for ez in dedup
        ):
            dedup.append(z)
    return dedup


def _choose_underfloor_ac_pos(
    snapper_1f: ColumnWallSnapper,
    rooms_1f: list[dict[str, Any]],
    footing_walls: list[dict[str, Any]],
    excluded_bbs: list[tuple[float, float, float, float]],
    avoid_pts: list[tuple[float, float]],
) -> dict[str, Any] | None:
    """Place `床下暖房用エアコン` in `LDK` with the longest unobstructed 3,640 mm blow ray."""
    ldks = [r for r in rooms_1f if _is_ldk_room(r) and not _is_excluded_room(r)]
    pool = ldks or [r for r in rooms_1f if _is_habitable_room(r)] or rooms_1f
    if not pool:
        return None
    main_room = max(pool, key=lambda r: float(r.get("areaM2") or 1.0))
    rb = _room_bbox(main_room)
    faces = snapper_1f.room_wall_faces(main_room)
    ac_w, ac_d = 850.0, 320.0
    hatch_w, hatch_d = 600.0, 600.0

    best: tuple[float, dict[str, Any]] | None = None
    f_segs = [
        ((float(w["a"][0]), float(w["a"][1])), (float(w["b"][0]), float(w["b"][1])))
        for w in footing_walls
        if _dist(w["a"], w["b"]) >= 250.0
    ]
    for f in faces:
        res = snapper_1f.find_clear_bay(
            f,
            item_w=ac_w,
            item_d=ac_d,
            clearance_mm=0.0,
            avoid_pts=avoid_pts,
            room_bbox=rb,
        )
        if res is None:
            continue
        ax, ay = float(res["xy"][0]), float(res["xy"][1])
        ix, iy = f["inward"]
        # Hatch must sit directly in front of the AC unit inside the same room
        hx = ax + ix * (ac_d * 0.5 + 80.0 + hatch_d * 0.5)
        hy = ay + iy * (ac_d * 0.5 + 80.0 + hatch_d * 0.5)
        if not _bbox_contains(rb, (hx, hy), pad=-200.0):
            continue
        if any(_bbox_contains(ex, (ax, ay), pad=50.0) for ex in excluded_bbs):
            continue
        # Measure clear blow ray up to 3,640 mm against interior footing walls
        blow_rad = math.atan2(iy, ix)
        clear_mm = 3640.0
        for wa, wb in f_segs:
            if _point_to_seg_dist((ax, ay), wa, wb)[0] < 220.0:
                continue
            hit = _ray_seg_dist((ax, ay), blow_rad, 3640.0, wa, wb)
            if hit is not None:
                clear_mm = min(clear_mm, hit)
        score = clear_mm + (300.0 if f.get("isExterior") else 0.0) + (200.0 if f.get("grounded") else 0.0)
        cand = {
            "xy": [round(ax), round(ay)],
            "widthMm": ac_w,
            "depthMm": ac_d,
            "angleDeg": float(res["angleDeg"]),
            "blowDirDeg": round(math.degrees(blow_rad) % 360.0, 1),
            "clearDist3640Mm": round(clear_mm),
            "clearance3640Ok": clear_mm >= 3640.0 - 1.0,
            "roomName": _primary_room_title(main_room),
            "wallRef": res["wallRef"],
            "wallSide": res["wallSide"],
            "wallFaceCoord": res["wallFaceCoord"],
            "clearanceMm": res["clearanceMm"],
            "targetClearanceMm": 0.0,
            "label": "床下暖房用エアコン (6.0kW以上 三菱・寒冷地用・ワイヤードリモコン)",
            "hatch": {
                "xy": [round(hx), round(hy)],
                "sizeMm": 600,
                "angleDeg": float(res["angleDeg"]),
                "label": "床下点検口 600角",
            },
        }
        if best is None or score > best[0]:
            best = (score, cand)
    return best[1] if best else None


def plan_baqool_plot(
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    model: Any,
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    recs: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, column/wall-aligned BAQOOL plot plan for ANY house."""
    params = params or {}
    stds = load_standards()
    asm = building_ir.get("assembly") or {}
    stories = asm.get("stories") or []
    fnd = asm.get("foundation") or {}
    footing_walls = list(fnd.get("footingWalls") or [])
    profile_key = _detect_profile(stories, params)
    profile = stds["legendProfiles"][profile_key]
    is_two_story = profile_key.endswith("_2f")
    is_floor_ac = profile_key.startswith("floor_ac")

    floor_1f = next((s for s in stories if s.get("id") == "1F"), None)
    if floor_1f is None:
        floor_1f = next((s for s in stories if s.get("kind") == "floor"), None)
    floor_2f = next((s for s in stories if s.get("id") == "2F"), None)

    rooms_1f = list((floor_1f or {}).get("rooms") or [])
    rooms_2f = list((floor_2f or {}).get("rooms") or [])
    walls_1f = list((floor_1f or {}).get("walls") or [])
    walls_2f = list((floor_2f or {}).get("walls") or [])
    cols_1f = list((floor_1f or {}).get("columns") or [])
    cols_2f = list((floor_2f or {}).get("columns") or [])
    open_1f = list((floor_1f or {}).get("openings") or [])
    open_2f = list((floor_2f or {}).get("openings") or [])
    stairs_1f = list((floor_1f or {}).get("stairs") or [])
    stairs_2f = list((floor_2f or {}).get("stairs") or [])

    # Fallback footing walls to 1F walls when no foundation plan is embedded
    eff_footing_walls = footing_walls or [
        {"a": w["a"], "b": w["b"], "thicknessMm": w.get("thickness", 150.0), "isExterior": w.get("exterior", False), "layerId": ""}
        for w in walls_1f
    ]

    snapper_1f = ColumnWallSnapper(walls_1f, cols_1f, open_1f, rooms_1f, eff_footing_walls)
    snapper_2f = ColumnWallSnapper(walls_2f, cols_2f, open_2f, rooms_2f, [])

    excluded_1f_bbs = [_room_bbox(r) for r in rooms_1f if _is_entrance_or_exterior(r) or str(r.get("zoneKind")) == "bath"]
    # Universal heated footing envelope from real footing_walls (prevents recess/terrace placements on L-shaped houses)
    heated_footing_bbox: tuple[float, float, float, float] | None = None
    if footing_walls:
        kept_pts: list[tuple[float, float]] = []
        for fw in footing_walls:
            wa = (float(fw["a"][0]), float(fw["a"][1]))
            wb = (float(fw["b"][0]), float(fw["b"][1]))
            wmid = ((wa[0] + wb[0]) * 0.5, (wa[1] + wb[1]) * 0.5)
            if any(_bbox_contains(ex, wmid, pad=-20.0) for ex in excluded_1f_bbs):
                continue
            kept_pts.extend([wa, wb])
        if len(kept_pts) >= 4:
            heated_footing_bbox = (
                min(p[0] for p in kept_pts),
                min(p[1] for p in kept_pts),
                max(p[0] for p in kept_pts),
                max(p[1] for p in kept_pts),
            )
    ext_floor_zones_2f = _compute_exterior_floor_zones(rooms_1f, rooms_2f)
    ext_floor_bbs_2f = [tuple(float(v) for v in z["bbox"]) for z in ext_floor_zones_2f]

    total_area_m2 = float((asm.get("envelope") or {}).get("totalConditionedFloorAreaM2") or uval.get("totalFloorAreaM2") or 100.0)
    scale_40 = float(stds["hvacRules"]["largeHouseScaleFactor"]) if total_area_m2 >= float(stds["hvacRules"]["largeHouseThresholdM2"]) else 1.0

    # --- 1. Return grille (`リタンガラリ 600角` under 1F stair start, or `300×1200` in 平屋 LDK) ---
    return_grille: dict[str, Any] | None = None
    fp_board_bbox: list[float] | None = None
    stair_1f_boxes = [_room_bbox(r) for r in rooms_1f if _is_stair_room(r)]
    for st in stairs_1f:
        sbb = st.get("bbox")
        if sbb:
            stair_1f_boxes.append((float(sbb[0]), float(sbb[1]), float(sbb[2]), float(sbb[3])))
    ent_1f_rooms = [r for r in rooms_1f if _is_entrance_or_exterior(r) and "玄関" in _room_label(r)]
    ent_center = (
        ((_room_bbox(ent_1f_rooms[0])[0] + _room_bbox(ent_1f_rooms[0])[2]) * 0.5,
         (_room_bbox(ent_1f_rooms[0])[1] + _room_bbox(ent_1f_rooms[0])[3]) * 0.5)
        if ent_1f_rooms
        else None
    )

    if is_two_story and stair_1f_boxes:
        sbb = stair_1f_boxes[0]
        # Place 600角 near the stair end closest to `玄関` (stair 1〜4 risers start side)
        scx, scy = (sbb[0] + sbb[2]) * 0.5, (sbb[1] + sbb[3]) * 0.5
        if (sbb[2] - sbb[0]) >= (sbb[3] - sbb[1]):
            cands = [(sbb[0] + 455.0, scy), (sbb[2] - 455.0, scy)]
        else:
            cands = [(scx, sbb[1] + 455.0), (scx, sbb[3] - 455.0)]
        picked_rg = min(cands, key=lambda p: _dist(p, ent_center)) if ent_center else cands[0]
        rg_size = 600.0
        # Keep inside stair bbox (and shrink gracefully for narrow stairs)
        rg_size = min(rg_size, max(380.0, min(sbb[2] - sbb[0], sbb[3] - sbb[1]) - 120.0))
        return_grille = {
            "story": "1F",
            "kind": "return_600",
            "xy": [round(picked_rg[0]), round(picked_rg[1])],
            "widthMm": round(rg_size),
            "depthMm": round(rg_size),
            "angleDeg": 0.0,
            "label": "リタンガラリ 600角",
            "note": "階段1〜4段蹴込板オープン1500cm²以上",
        }
        # FP板 t=100mm surrounds ONLY the return-grille supply chamber (excluding 階段下収納)
        fp_board_bbox = [
            round(picked_rg[0] - rg_size * 0.5 - 150.0),
            round(picked_rg[1] - rg_size * 0.5 - 150.0),
            round(picked_rg[0] + rg_size * 0.5 + 150.0),
            round(picked_rg[1] + rg_size * 0.5 + 150.0),
        ]
    else:
        # 平屋 or no detected stair -> 300×1200 in LDK
        ldks = [r for r in rooms_1f if _is_ldk_room(r) and not _is_excluded_room(r)]
        if ldks:
            ldk = max(ldks, key=lambda r: float(r.get("areaM2") or 1.0))
            res = snapper_1f.snap_to_wall_face(
                ((_room_bbox(ldk)[0] + _room_bbox(ldk)[2]) * 0.5, (_room_bbox(ldk)[1] + _room_bbox(ldk)[3]) * 0.5),
                item_w=1200.0,
                item_d=300.0,
                clearance_mm=50.0,
                room=ldk,
            )
            if res:
                return_grille = {
                    "story": "1F",
                    "kind": "return_300x1200",
                    "xy": res["xy"],
                    "widthMm": 1200,
                    "depthMm": 300,
                    "angleDeg": res["angleDeg"],
                    "wallRef": res["wallRef"],
                    "clearanceMm": res["clearanceMm"],
                    "targetClearanceMm": 50.0,
                    "label": "リタンガラリ 300×1200",
                    "note": "開口面積1800cm²以上",
                }
                fp_board_bbox = [
                    round(res["xy"][0] - 650.0),
                    round(res["xy"][1] - 350.0),
                    round(res["xy"][0] + 650.0),
                    round(res["xy"][1] + 350.0),
                ]

    # --- 2. Underfloor AC + front 600角 inspection hatch (or floor radiator) ---
    used_1f_pts: list[tuple[float, float]] = []
    if return_grille:
        used_1f_pts.append((float(return_grille["xy"][0]), float(return_grille["xy"][1])))
    underfloor_ac = _choose_underfloor_ac_pos(snapper_1f, rooms_1f, eff_footing_walls, excluded_1f_bbs, used_1f_pts) if is_floor_ac else None
    underfloor_radiators: list[dict[str, Any]] = []
    if underfloor_ac and heated_footing_bbox is not None:
        if not _bbox_contains(heated_footing_bbox, (float(underfloor_ac["xy"][0]), float(underfloor_ac["xy"][1])), pad=120.0):
            underfloor_ac = None
    if underfloor_ac:
        used_1f_pts.append((float(underfloor_ac["xy"][0]), float(underfloor_ac["xy"][1])))
        used_1f_pts.append((float(underfloor_ac["hatch"]["xy"][0]), float(underfloor_ac["hatch"]["xy"][1])))
    elif not is_floor_ac:
        ldks = [r for r in rooms_1f if _is_ldk_room(r) and not _is_excluded_room(r)]
        if ldks:
            ldk = max(ldks, key=lambda r: float(r.get("areaM2") or 1.0))
            res = snapper_1f.snap_to_wall_face(
                ((_room_bbox(ldk)[0] + _room_bbox(ldk)[2]) * 0.5, _room_bbox(ldk)[1] + 200.0),
                item_w=900.0,
                item_d=250.0,
                clearance_mm=50.0,
                room=ldk,
            )
            if res:
                underfloor_radiators.append({
                    "xy": res["xy"],
                    "angleDeg": res["angleDeg"],
                    "widthMm": 900,
                    "depthMm": 250,
                    "label": "床下放熱器 (UFN-200)",
                    "wallRef": res["wallRef"],
                    "clearanceMm": res["clearanceMm"],
                    "targetClearanceMm": 50.0,
                })

    # --- 3. Floor Grilles (`YV-15079` and `YV-7560` ONLY, 50mm inside real wall face) ---
    rec_side_by_ref: dict[str, str] = {}
    for rr in (recs or {}).get("rooms") or []:
        opts = rr.get("options") or []
        if opts:
            xy_r = opts[0].get("xy") or [0.0, 0.0]
            rec_side_by_ref[str(rr.get("roomRef") or "")] = str(opts[0].get("side") or "")
            _ = xy_r

    floor_grilles: list[dict[str, Any]] = []
    clearance_g = float(stds["floorGrilles"]["wallClearanceMm"])
    for r in rooms_1f:
        if _is_excluded_room(r) or _is_stair_room(r) or _is_storage_like(r):
            continue
        area = float(r.get("areaM2") or 0.0)
        if area < 2.2:
            continue
        rb = _room_bbox(r)
        is_ldk = _is_ldk_room(r)
        is_hab = _is_habitable_room(r)
        is_wet = _is_wet_room(r)
        if not (is_ldk or is_hab or is_wet):
            continue
        count = 2 if (is_ldk and area >= 22.0) else (2 if scale_40 > 1.2 and is_ldk else 1)
        if is_ldk and area >= 30.0 * (1.0 / scale_40):
            count = max(count, 2)
        if is_ldk and scale_40 > 1.2:
            count = max(count, 3)

        faces = snapper_1f.room_wall_faces(r)
        # Prefer exterior south/west/east walls for perimeter warmth
        def _face_rank(f: dict[str, Any]) -> tuple[int, int, float]:
            ext_r = 1 if f.get("isExterior") else 0
            side_r = {"S": 4, "E": 3, "W": 3, "N": 2}.get(str(f["side"]), 1)
            return (ext_r, side_r, float(f["hi"]) - float(f["lo"]))

        faces.sort(key=_face_rank, reverse=True)
        model_code = "YV-15079" if (is_ldk or is_hab) else "YV-7560"
        gw, gd = _ALLOWED_GRILLE_DIMS_MM[model_code]
        placed_here = 0
        for f in faces:
            if placed_here >= count:
                break
            res = snapper_1f.find_clear_bay(
                f,
                item_w=gw,
                item_d=gd,
                clearance_mm=clearance_g,
                avoid_pts=used_1f_pts,
                room_bbox=rb,
            )
            if res is None and model_code == "YV-15079":
                # Fallback to smaller allowed YV-7560 if column bay is narrow (never YV-7530!)
                gw2, gd2 = _ALLOWED_GRILLE_DIMS_MM["YV-7560"]
                res = snapper_1f.find_clear_bay(
                    f,
                    item_w=gw2,
                    item_d=gd2,
                    clearance_mm=clearance_g,
                    avoid_pts=used_1f_pts,
                    room_bbox=rb,
                )
                use_code, uw, ud = "YV-7560", gw2, gd2
            else:
                use_code, uw, ud = model_code, gw, gd
            if res is None:
                continue
            xy_tup = (float(res["xy"][0]), float(res["xy"][1]))
            if any(_bbox_contains(ex, xy_tup, pad=10.0) for ex in excluded_1f_bbs):
                continue
            if heated_footing_bbox is not None and not _bbox_contains(heated_footing_bbox, xy_tup, pad=120.0):
                continue
            g_bb = _rotated_item_bbox(xy_tup[0], xy_tup[1], uw, ud, float(res["angleDeg"]))
            if return_grille is not None:
                rg_bb = _rotated_item_bbox(
                    float(return_grille["xy"][0]),
                    float(return_grille["xy"][1]),
                    float(return_grille["widthMm"]),
                    float(return_grille["depthMm"]),
                    float(return_grille.get("angleDeg") or 0.0),
                )
                if _bboxes_overlap(g_bb, rg_bb, shrink=-60.0):
                    continue
            if underfloor_ac is not None:
                uac_bb = _rotated_item_bbox(
                    float(underfloor_ac["xy"][0]),
                    float(underfloor_ac["xy"][1]),
                    float(underfloor_ac["widthMm"]),
                    float(underfloor_ac["depthMm"]),
                    float(underfloor_ac.get("angleDeg") or 0.0),
                )
                if _bboxes_overlap(g_bb, uac_bb, shrink=-80.0):
                    continue
                ht_ac = underfloor_ac.get("hatch")
                if ht_ac:
                    ht_bb = _rotated_item_bbox(
                        float(ht_ac["xy"][0]),
                        float(ht_ac["xy"][1]),
                        float(ht_ac["sizeMm"]),
                        float(ht_ac["sizeMm"]),
                        float(ht_ac.get("angleDeg") or 0.0),
                    )
                    if _bboxes_overlap(g_bb, ht_bb, shrink=-80.0):
                        continue
            used_1f_pts.append(xy_tup)
            placed_here += 1
            floor_grilles.append({
                "story": "1F",
                "roomRef": str(r.get("ref") or ""),
                "roomName": _primary_room_title(r),
                "model": use_code,
                "symbol": stds["floorGrilles"]["allowed"][use_code]["symbol"],
                "widthMm": uw,
                "depthMm": ud,
                "xy": res["xy"],
                "angleDeg": res["angleDeg"],
                "wallRef": res["wallRef"],
                "wallSide": res["wallSide"],
                "wallFaceCoord": res["wallFaceCoord"],
                "clearanceMm": res["clearanceMm"],
                "targetClearanceMm": clearance_g,
                "baySpanMm": res["baySpanMm"],
            })

    # --- 4. Vertical air chases (`ふかし壁` / triangular `PS兼用`, >= 0.08 m²) ---
    chases: list[dict[str, Any]] = []
    if is_two_story:
        rust_chases = [c for c in (floor_1f or {}).get("chases") or [] if c.get("pass008")]
        for rc in rust_chases[:2]:
            at = rc.get("at") or [0.0, 0.0]
            cw = max(450.0, float(rc.get("widthMm") or 450.0))
            cd = max(105.0, float(rc.get("depthMm") or 105.0))
            is_ps = str(rc.get("kind")) == "ps"
            chases.append({
                "story": "1F",
                "kind": "ps_triangle" if is_ps else "fukashi",
                "xy": [round(float(at[0])), round(float(at[1]))],
                "widthMm": round(cw),
                "depthMm": round(cd),
                "angleDeg": 0.0,
                "netAreaM2": round(float(rc.get("netAreaM2") or 0.08), 4),
                "pass008": True,
                "hiddenZoneKind": str(rc.get("hiddenZoneKind") or ("ps" if is_ps else "closet")),
                "note": stds["verticalChases"]["pipeSpaceNote"] if is_ps else f"ふかし壁 D{round(cd)} W{round(cw)} (有効{float(rc.get('netAreaM2') or 0.08):.3f}㎡)",
            })
        if not chases:
            # Also scan raw 1F texts in building_ir for explicit `PS` / `パイプスペース` markers
            f1_src = os.path.basename(str((floor_1f or {}).get("sourceFile") or "")) if floor_1f else ""
            f1_off = ((floor_1f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
            f1_bbox = (floor_1f or {}).get("bbox")
            for tv in building_ir.get("texts") or []:
                if len(chases) >= 1:
                    break
                if not tv.get("onPaper", True):
                    continue
                if f1_src and tv.get("sourceFile") and os.path.basename(str(tv["sourceFile"])) != f1_src:
                    continue
                raw_txt = str(tv.get("text") or "").strip()
                up_txt = raw_txt.upper()
                if not (up_txt == "PS" or up_txt.startswith("PS ") or up_txt.startswith("PS(") or "パイプスペース" in raw_txt):
                    continue
                at_raw = tv.get("at") or [0.0, 0.0]
                pt_b = (float(at_raw[0]) + float(f1_off[0]), float(at_raw[1]) + float(f1_off[1]))
                if f1_bbox and not _bbox_contains(tuple(float(v) for v in f1_bbox), pt_b, pad=0.0):
                    continue
                if any(_bbox_contains(ex, pt_b, pad=-20.0) for ex in excluded_1f_bbs):
                    continue
                cw_ps, cd_ps = 620.0, 620.0
                res_ps = snapper_1f.snap_to_wall_face(pt_b, item_w=cw_ps, item_d=cd_ps, clearance_mm=0.0, avoid_pts=used_1f_pts)
                px_ps, py_ps = (res_ps["xy"][0], res_ps["xy"][1]) if res_ps else (round(pt_b[0]), round(pt_b[1]))
                net_a_ps = round((cw_ps * cd_ps * 0.5 / 1e6) - 0.0143, 4)
                chases.append({
                    "story": "1F",
                    "roomName": "PS",
                    "kind": "ps_triangle",
                    "xy": [round(px_ps), round(py_ps)],
                    "widthMm": round(cw_ps),
                    "depthMm": round(cd_ps),
                    "angleDeg": float(res_ps["angleDeg"]) if res_ps else 0.0,
                    "wallRef": res_ps["wallRef"] if res_ps else None,
                    "wallFaceCoord": res_ps["wallFaceCoord"] if res_ps else None,
                    "clearanceMm": res_ps["clearanceMm"] if res_ps else None,
                    "targetClearanceMm": 0.0 if res_ps else None,
                    "netAreaM2": net_a_ps,
                    "pass008": net_a_ps >= 0.08,
                    "hiddenZoneKind": "ps",
                    "note": stds["verticalChases"]["pipeSpaceNote"],
                })
        if not chases:
            # Auto-select hidden storage / cupboard / PS bay in 1F aligned with 2F rooms
            cands_1f = [r for r in rooms_1f if _is_storage_like(r) and not _is_excluded_room(r)]
            if not cands_1f:
                cands_1f = [r for r in rooms_1f if _is_wet_room(r) or _is_hall_room(r)]
            cands_1f.sort(
                key=lambda r: (
                    0 if ("PS" in _room_label(r).upper() or "パイプ" in _room_label(r)) else (1 if ("食器" in _room_label(r) or "カップ" in _room_label(r)) else 2),
                    -float(r.get("areaM2") or 0.0),
                )
            )
            used_chase_pts: list[tuple[float, float]] = []
            for cr in cands_1f:
                if len(chases) >= 2:
                    break
                rb = _room_bbox(cr)
                lbl = _room_label(cr)
                is_ps = "PS" in lbl.upper() or "パイプ" in lbl
                cw, cd = (450.0, 450.0) if is_ps else (860.0, 105.0)
                if (rb[2] - rb[0]) < 350.0 or (rb[3] - rb[1]) < 350.0:
                    continue
                res = snapper_1f.snap_to_wall_face(
                    ((rb[0] + rb[2]) * 0.5, (rb[1] + rb[3]) * 0.5),
                    item_w=cw,
                    item_d=cd,
                    clearance_mm=0.0,
                    room=cr,
                    avoid_pts=used_chase_pts + used_1f_pts,
                )
                if res is None:
                    # Try smaller D105 x 820 (0.086 m²)
                    cw, cd = 820.0, 105.0
                    res = snapper_1f.snap_to_wall_face(
                        ((rb[0] + rb[2]) * 0.5, (rb[1] + rb[3]) * 0.5),
                        item_w=cw,
                        item_d=cd,
                        clearance_mm=0.0,
                        room=cr,
                        avoid_pts=used_chase_pts,
                    )
                if res is None:
                    continue
                net_a = round((cw * cd * 0.5 / 1e6 - 0.0143) if is_ps else (cw * cd / 1e6), 4)
                if net_a < 0.08:
                    cw = 900.0 if not is_ps else 620.0
                    cd = 105.0 if not is_ps else 620.0
                    net_a = round((cw * cd * 0.5 / 1e6 - 0.0143) if is_ps else (cw * cd / 1e6), 4)
                used_chase_pts.append((float(res["xy"][0]), float(res["xy"][1])))
                chases.append({
                    "story": "1F",
                    "roomName": _primary_room_title(cr),
                    "kind": "ps_triangle" if is_ps else "fukashi",
                    "xy": res["xy"],
                    "widthMm": round(cw),
                    "depthMm": round(cd),
                    "angleDeg": res["angleDeg"],
                    "wallRef": res["wallRef"],
                    "wallFaceCoord": res["wallFaceCoord"],
                    "clearanceMm": res["clearanceMm"],
                    "targetClearanceMm": 0.0,
                    "netAreaM2": net_a,
                    "pass008": net_a >= 0.08,
                    "hiddenZoneKind": "ps" if is_ps else "closet",
                    "note": stds["verticalChases"]["pipeSpaceNote"] if is_ps else f"ふかし壁 D105×W{round(cw)} (有効{net_a:.3f}㎡)\n床・天井貼りなし",
                })

    # --- 5. Foundation openings (`基礎開口希望部`) strictly straddling real footing walls ---
    footing_openings: list[dict[str, Any]] = []
    duct_path: list[list[float]] = []
    if underfloor_ac or return_grille:
        anchor_xy = (
            tuple(float(v) for v in underfloor_ac["xy"])
            if underfloor_ac
            else tuple(float(v) for v in return_grille["xy"])
        )
        # Snap openings onto interior footing walls adjacent to anchor and room zones
        used_fo_pts: list[tuple[float, float]] = []
        # Target centroids: return grille + other 1F non-excluded room centroids
        targets: list[tuple[float, float]] = []
        if return_grille:
            targets.append((float(return_grille["xy"][0]), float(return_grille["xy"][1])))
        for r in rooms_1f:
            if not _is_excluded_room(r):
                rb = _room_bbox(r)
                targets.append(((rb[0] + rb[2]) * 0.5, (rb[1] + rb[3]) * 0.5))
        for tgt in targets:
            if len(footing_openings) >= 6:
                break
            mid = ((anchor_xy[0] + tgt[0]) * 0.5, (anchor_xy[1] + tgt[1]) * 0.5)
            fo = snapper_1f.snap_footing_opening(
                mid,
                opening_w=600.0,
                min_corner_clearance=455.0,
                exclude_bboxes=excluded_1f_bbs,
                avoid_pts=used_fo_pts,
                interior_only=True,
            )
            if fo is not None:
                used_fo_pts.append((float(fo["xy"][0]), float(fo["xy"][1])))
                footing_openings.append(fo)

        # `(仮)床下ダクト経路`: blue parallel arrows linking `給気室 (FP板)` -> `リタンガラリ`
        if return_grille and chases:
            c0 = chases[0]["xy"]
            rg = return_grille["xy"]
            duct_path = [
                [round(float(c0[0])), round(float(c0[1]))],
                [round(float(c0[0])), round(float(rg[1]))],
                [round(float(rg[0])), round(float(rg[1]))],
            ]
        elif return_grille and underfloor_ac:
            ac = underfloor_ac["xy"]
            rg = return_grille["xy"]
            duct_path = [
                [round(float(ac[0])), round(float(ac[1]))],
                [round(float(rg[0])), round(float(ac[1]))],
                [round(float(rg[0])), round(float(rg[1]))],
            ]

    # --- 6. 2F cooling AC (`冷房メイン用エアコン`) + `VB-GE150P × 2` + `給気口 150Φ × 2` ---
    cooling_story = "2F" if is_two_story and rooms_2f else "1F"
    c_rooms = rooms_2f if cooling_story == "2F" else rooms_1f
    c_snapper = snapper_2f if cooling_story == "2F" else snapper_1f
    c_avoid: list[tuple[float, float]] = []
    if cooling_story == "2F":
        hall_pool = [r for r in c_rooms if _is_hall_room(r) and not _is_excluded_room(r)]
        ac_room_pool = hall_pool or [r for r in c_rooms if _is_habitable_room(r)] or c_rooms
    else:
        ac_room_pool = [r for r in c_rooms if _is_ldk_room(r)] or c_rooms

    cooling_ac: dict[str, Any] | None = None
    exhaust_grilles: list[dict[str, Any]] = []
    supply_ducts: list[dict[str, Any]] = []
    if ac_room_pool:
        acr = max(ac_room_pool, key=lambda r: float(r.get("areaM2") or 1.0))
        arb = _room_bbox(acr)
        region = int(uval.get("region") or 6)
        min_kw = float(stds["hvacRules"]["coolingAc2FMinKwColdRegion"] if region <= 3 else stds["hvacRules"]["coolingAc2FMinKwOther"])
        res_ac = c_snapper.snap_to_wall_face(
            ((arb[0] + arb[2]) * 0.5, arb[3] - 200.0),
            item_w=800.0,
            item_d=250.0,
            clearance_mm=0.0,
            room=acr,
            avoid_pts=c_avoid,
        )
        if res_ac:
            ax, ay = float(res_ac["xy"][0]), float(res_ac["xy"][1])
            c_avoid.append((ax, ay))
            side = str(res_ac["wallSide"])
            inward_map = {"N": (0.0, -1.0), "S": (0.0, 1.0), "E": (-1.0, 0.0), "W": (1.0, 0.0)}
            ix, iy = inward_map.get(side, (0.0, -1.0))
            tang = (-iy, ix)
            # Determine if horizontal parallel fits or must stack vertically (central snow duct interference)
            hall_span = (arb[2] - arb[0]) if abs(tang[0]) > 0.5 else (arb[3] - arb[1])
            layout = "vertical" if hall_span < 1650.0 else "horizontal"
            cooling_ac = {
                "story": cooling_story,
                "roomName": _primary_room_title(acr),
                "xy": res_ac["xy"],
                "widthMm": 800,
                "depthMm": 250,
                "angleDeg": res_ac["angleDeg"],
                "wallRef": res_ac["wallRef"],
                "wallSide": side,
                "wallFaceCoord": res_ac["wallFaceCoord"],
                "clearanceMm": res_ac["clearanceMm"],
                "targetClearanceMm": 0.0,
                "minKw": min_kw,
                "exhaustLayout": layout,
                "label": f"冷房メイン用エアコン ({min_kw:.1f}kW以上)",
            }
            for idx_e in range(2):
                if layout == "horizontal":
                    off_t = -320.0 if idx_e == 0 else 320.0
                    ex = ax + ix * 520.0 + tang[0] * off_t
                    ey = ay + iy * 520.0 + tang[1] * off_t
                else:
                    off_n = 420.0 if idx_e == 0 else 860.0
                    ex = ax + ix * off_n
                    ey = ay + iy * off_n
                exhaust_grilles.append({
                    "story": cooling_story,
                    "xy": [round(ex), round(ey)],
                    "diameterMm": 150,
                    "model": "VB-GE150P",
                    "layout": layout,
                    "label": "排気グリル VB-GE150P (150Φ)",
                })

        # Two exterior supply ducts (`給気口 150Φ×2`) on non-entrance exterior walls
        sup_faces: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for rr in c_rooms:
            if _is_excluded_room(rr) or _is_stair_room(rr):
                continue
            for f in c_snapper.room_wall_faces(rr):
                if f.get("isExterior") and (f["hi"] - f["lo"]) >= 600.0:
                    sup_faces.append((rr, f))
        sup_faces.sort(key=lambda pair: ({"N": 3, "W": 2, "E": 2, "S": 1}.get(str(pair[1]["side"]), 0), pair[1]["hi"] - pair[1]["lo"]), reverse=True)
        for rr, f in sup_faces:
            if len(supply_ducts) >= 2:
                break
            res_s = c_snapper.find_clear_bay(
                f,
                item_w=200.0,
                item_d=200.0,
                clearance_mm=0.0,
                avoid_pts=c_avoid,
                room_bbox=_room_bbox(rr),
            )
            if res_s is None:
                continue
            c_avoid.append((float(res_s["xy"][0]), float(res_s["xy"][1])))
            supply_ducts.append({
                "story": cooling_story,
                "roomName": _primary_room_title(rr),
                "xy": res_s["xy"],
                "diameterMm": 150,
                "model": "KS-8680AWG",
                "wallRef": res_s["wallRef"],
                "wallSide": res_s["wallSide"],
                "wallFaceCoord": res_s["wallFaceCoord"],
                "clearanceMm": res_s["clearanceMm"],
                "targetClearanceMm": 0.0,
                "label": "給気口 150Φ (保温t25mm)",
            })

    # Optional 1F aux cooling AC advisory for large/void LDK
    aux_cooling_note = None
    if is_two_story and is_floor_ac:
        aux_cooling_note = profile.get("auxCoolingAc")

    # Stair 2F open marker
    stair_2f_bb = None
    if stairs_2f and stairs_2f[0].get("bbox"):
        stair_2f_bb = [round(float(v)) for v in stairs_2f[0]["bbox"]]
    else:
        s2r = [r for r in rooms_2f if _is_stair_room(r)]
        if s2r:
            stair_2f_bb = [round(v) for v in _room_bbox(s2r[0])]

    plan = {
        "schema": "baqool-plot-plan/1",
        "profileKey": profile_key,
        "profileLabel": profile["label"],
        "isTwoStory": is_two_story,
        "isFloorAc": is_floor_ac,
        "totalAreaM2": round(total_area_m2, 2),
        "scale40": scale_40,
        "standards": {
            "heatSource": profile["heatSource"],
            "returnGrille": profile["returnGrille"],
            "coolingAc": profile["coolingAc"],
            "auxCoolingAc": aux_cooling_note,
            "supplyDuct": profile["supplyDuct"],
            "exhaustGrille": profile["exhaustGrille"],
            "noFirestopNote": stds["verticalChases"]["noFirestopNote"],
            "beamClearanceNote": stds["verticalChases"]["beamClearanceNote"],
            "exteriorFloorNote": stds["verticalChases"]["exteriorFloorNote"],
            "pipeSpaceNote": stds["verticalChases"]["pipeSpaceNote"],
        },
        "stories": {
            "1F": {
                "bbox": (floor_1f or {}).get("bbox"),
                "sourceFile": (floor_1f or {}).get("sourceFile"),
                "registration": (floor_1f or {}).get("registration"),
                "columnCount": len(cols_1f),
                "wallCount": len(walls_1f),
            },
            "2F": {
                "bbox": (floor_2f or {}).get("bbox"),
                "sourceFile": (floor_2f or {}).get("sourceFile"),
                "registration": (floor_2f or {}).get("registration"),
                "columnCount": len(cols_2f),
                "wallCount": len(walls_2f),
            } if floor_2f else None,
        },
        "foundation": {
            "method": fnd.get("method") or "unknown",
            "footingWallCount": len(footing_walls),
            "fpBoardBbox": fp_board_bbox,
            "footingOpenings": footing_openings,
            "ductPath": duct_path,
        },
        "floorGrilles": floor_grilles,
        "returnGrille": return_grille,
        "underfloorAc": underfloor_ac,
        "underfloorRadiators": underfloor_radiators,
        "chases": chases,
        "coolingAc": cooling_ac,
        "exhaustGrilles": exhaust_grilles,
        "supplyDucts": supply_ducts,
        "exteriorFloorZones2F": ext_floor_zones_2f,
        "stair2FBbox": stair_2f_bb,
        "excluded1FBboxes": [[round(v) for v in b] for b in excluded_1f_bbs],
        "exteriorFloorBboxes2F": [[round(v) for v in b] for b in ext_floor_bbs_2f],
        "flags": {
            "utilityFloorHatchPlotted": False,
            "ceilingInspectionHatchPlotted": False,
        },
    }

    qa = validate_plot_plan(
        plan,
        walls_by_story={"1F": walls_1f, "2F": walls_2f},
        columns_by_story={"1F": cols_1f, "2F": cols_2f},
        footing_walls=eff_footing_walls,
        rooms_by_story={"1F": rooms_1f, "2F": rooms_2f},
    )
    plan["qa"] = qa
    return plan


def validate_plot_plan(
    plot_plan: dict[str, Any],
    walls_by_story: dict[str, list[dict[str, Any]]],
    columns_by_story: dict[str, list[dict[str, Any]]],
    footing_walls: list[dict[str, Any]],
    rooms_by_story: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Mathematically verify column clearance, wall snap accuracy, footing alignment, and standards."""
    stds = load_standards()
    forbidden = {s.upper() for s in stds["floorGrilles"]["forbidden"]}

    col_collisions: list[str] = []
    wall_snap_errs: list[float] = []
    footing_off_wall = 0
    max_footing_off_mm = 0.0
    forbidden_count = 0
    out_of_heated = 0

    def _col_bbs(story: str) -> list[tuple[float, float, float, float]]:
        out: list[tuple[float, float, float, float]] = []
        for c in columns_by_story.get(story) or []:
            at = c.get("at") or [0.0, 0.0]
            w = float(c.get("widthMm") or 105.0)
            d = float(c.get("depthMm") or w)
            out.append((at[0] - w * 0.5, at[1] - d * 0.5, at[0] + w * 0.5, at[1] + d * 0.5))
        return out

    def _indep_wall_clearance_err(story: str, xy: tuple[float, float], item_d: float, target_clr: float, wall_ref: str | None) -> float | None:
        if not wall_ref or str(wall_ref).startswith("room-edge:"):
            return None
        wlist = walls_by_story.get(story) or []
        wmatch = next((w for w in wlist if str(w.get("ref") or "") == str(wall_ref)), None)
        if wmatch is None:
            return None
        wa = (float(wmatch["a"][0]), float(wmatch["a"][1]))
        wb = (float(wmatch["b"][0]), float(wmatch["b"][1]))
        th = max(60.0, float(wmatch.get("thickness") or 120.0))
        d_center = _point_to_seg_dist(xy, wa, wb)[0]
        actual_clr = max(0.0, d_center - th * 0.5 - item_d * 0.5)
        return abs(actual_clr - target_clr)

    # Floor grilles
    exc_1f = [tuple(float(v) for v in b) for b in (plot_plan.get("excluded1FBboxes") or [])]
    r1_bbs = [_room_bbox(r) for r in (rooms_by_story or {}).get("1F") or [] if not _is_excluded_room(r)]
    for i, g in enumerate(plot_plan.get("floorGrilles") or []):
        m = str(g.get("model") or "").upper()
        if m in forbidden or "7530" in m or "9027" in m:
            forbidden_count += 1
        st = str(g.get("story") or "1F")
        xy = (float(g["xy"][0]), float(g["xy"][1]))
        ib = _rotated_item_bbox(xy[0], xy[1], float(g["widthMm"]), float(g["depthMm"]), float(g.get("angleDeg") or 0.0))
        if any(_bboxes_overlap(ib, cb, shrink=3.0) for cb in _col_bbs(st)):
            col_collisions.append(f"floorGrille:{i}:{g.get('roomName')}")
        if "clearanceMm" in g and "targetClearanceMm" in g and g.get("clearanceMm") is not None:
            ind_err = _indep_wall_clearance_err(st, xy, float(g["depthMm"]), float(g["targetClearanceMm"]), g.get("wallRef"))
            wall_snap_errs.append(ind_err if ind_err is not None else abs(float(g["clearanceMm"]) - float(g["targetClearanceMm"])))
        if any(_bbox_contains(ex, xy, pad=-5.0) for ex in exc_1f):
            out_of_heated += 1
        elif r1_bbs and not any(_bbox_contains(rb, xy, pad=120.0) for rb in r1_bbs):
            out_of_heated += 1

    # Return grille column check
    rg = plot_plan.get("returnGrille")
    if rg:
        st = str(rg.get("story") or "1F")
        xy = (float(rg["xy"][0]), float(rg["xy"][1]))
        ib = _rotated_item_bbox(xy[0], xy[1], float(rg["widthMm"]), float(rg["depthMm"]), float(rg.get("angleDeg") or 0.0))
        if any(_bboxes_overlap(ib, cb, shrink=3.0) for cb in _col_bbs(st)):
            # Stair-bay return grille may kiss a stair corner post; flag only deep overlap (>15mm)
            if any(_bboxes_overlap(ib, cb, shrink=15.0) for cb in _col_bbs(st)):
                col_collisions.append("returnGrille")

    # Underfloor AC
    uac = plot_plan.get("underfloorAc")
    has_1f_hab = any(_is_habitable_room(r) for r in (rooms_by_story or {}).get("1F") or [])
    has_hatch_front = (not plot_plan.get("isFloorAc")) or (not has_1f_hab)
    if uac:
        xy = (float(uac["xy"][0]), float(uac["xy"][1]))
        ib = _rotated_item_bbox(xy[0], xy[1], float(uac["widthMm"]), float(uac["depthMm"]), float(uac.get("angleDeg") or 0.0))
        if any(_bboxes_overlap(ib, cb, shrink=3.0) for cb in _col_bbs("1F")):
            col_collisions.append("underfloorAc")
        if "clearanceMm" in uac and "targetClearanceMm" in uac and uac.get("clearanceMm") is not None:
            ind_err = _indep_wall_clearance_err("1F", xy, float(uac["depthMm"]), float(uac["targetClearanceMm"]), uac.get("wallRef"))
            wall_snap_errs.append(ind_err if ind_err is not None else abs(float(uac["clearanceMm"]) - float(uac["targetClearanceMm"])))
        hatch = uac.get("hatch")
        if hatch:
            has_hatch_front = _dist(xy, (float(hatch["xy"][0]), float(hatch["xy"][1]))) <= 950.0
        else:
            has_hatch_front = False

    # Chases
    chase_pass_all = True
    for i, ch in enumerate(plot_plan.get("chases") or []):
        if float(ch.get("netAreaM2") or 0.0) < 0.08 or not ch.get("pass008"):
            chase_pass_all = False
        if ch.get("clearanceMm") is not None and ch.get("targetClearanceMm") is not None:
            st = str(ch.get("story") or "1F")
            xy = (float(ch["xy"][0]), float(ch["xy"][1]))
            ind_err = _indep_wall_clearance_err(st, xy, float(ch["depthMm"]), float(ch["targetClearanceMm"]), ch.get("wallRef"))
            wall_snap_errs.append(ind_err if ind_err is not None else abs(float(ch["clearanceMm"]) - float(ch["targetClearanceMm"])))

    # Cooling AC
    cac = plot_plan.get("coolingAc")
    if cac:
        st = str(cac.get("story") or "2F")
        xy = (float(cac["xy"][0]), float(cac["xy"][1]))
        ib = _rotated_item_bbox(xy[0], xy[1], float(cac["widthMm"]), float(cac["depthMm"]), float(cac.get("angleDeg") or 0.0))
        if any(_bboxes_overlap(ib, cb, shrink=3.0) for cb in _col_bbs(st)):
            col_collisions.append("coolingAc")
        if "clearanceMm" in cac and "targetClearanceMm" in cac and cac.get("clearanceMm") is not None:
            ind_err = _indep_wall_clearance_err(st, xy, float(cac["depthMm"]), float(cac["targetClearanceMm"]), cac.get("wallRef"))
            wall_snap_errs.append(ind_err if ind_err is not None else abs(float(cac["clearanceMm"]) - float(cac["targetClearanceMm"])))

    # Supply ducts column check
    for i, sd in enumerate(plot_plan.get("supplyDucts") or []):
        st = str(sd.get("story") or "2F")
        xy = (float(sd["xy"][0]), float(sd["xy"][1]))
        d_mm = float(sd.get("diameterMm") or 150.0)
        ib = _rotated_item_bbox(xy[0], xy[1], d_mm, d_mm, 0.0)
        if any(_bboxes_overlap(ib, cb, shrink=3.0) for cb in _col_bbs(st)):
            col_collisions.append(f"supplyDuct:{i}")

    # Footing openings must straddle an actual footing wall centerline (read from foundation.footingOpenings!)
    footing_openings = (plot_plan.get("foundation") or {}).get("footingOpenings") or plot_plan.get("footingOpenings") or []
    for fo in footing_openings:
        xy = (float(fo["xy"][0]), float(fo["xy"][1]))
        min_d = min(
            (_point_to_seg_dist(xy, (float(w["a"][0]), float(w["a"][1])), (float(w["b"][0]), float(w["b"][1])))[0] for w in footing_walls),
            default=9999.0,
        )
        max_footing_off_mm = max(max_footing_off_mm, min_d)
        if min_d > 25.0:
            footing_off_wall += 1

    max_snap_err = max(wall_snap_errs, default=0.0)
    flags = plot_plan.get("flags") or {}
    no_utility_hatch = not bool(flags.get("utilityFloorHatchPlotted"))
    no_ceil_hatch = not bool(flags.get("ceilingInspectionHatchPlotted"))

    reasons: list[str] = []
    if col_collisions:
        reasons.append(f"columnCollisions={len(col_collisions)} ({', '.join(col_collisions[:4])})")
    if max_snap_err > 5.0:
        reasons.append(f"wallSnapMaxErrMm={max_snap_err:.2f} > 5.0")
    if footing_off_wall > 0:
        reasons.append(f"footingOpeningOffWallCount={footing_off_wall}")
    if forbidden_count > 0:
        reasons.append(f"forbiddenGrilleCount={forbidden_count}")
    if out_of_heated > 0:
        reasons.append(f"outOfHeatedFloorCount={out_of_heated}")
    if not chase_pass_all:
        reasons.append("chasePass008All=False")
    if not has_hatch_front:
        reasons.append("hasInspectionHatchFrontOfAc=False")
    if not no_utility_hatch:
        reasons.append("utilityFloorHatchPlotted=True")
    if not no_ceil_hatch:
        reasons.append("ceilingInspectionHatchPlotted=True")

    return {
        "passed": len(reasons) == 0,
        "columnCollisions": len(col_collisions),
        "columnCollisionItems": col_collisions,
        "wallSnapMaxErrMm": round(max_snap_err, 2),
        "wallSnapCheckedCount": len(wall_snap_errs),
        "footingOpeningOffWallCount": footing_off_wall,
        "footingOpeningCheckedCount": len(footing_openings),
        "footingOpeningMaxOffMm": round(max_footing_off_mm, 2),
        "forbiddenGrilleCount": forbidden_count,
        "outOfHeatedFloorCount": out_of_heated,
        "chasePass008All": chase_pass_all,
        "hasInspectionHatchFrontOfAc": has_hatch_front,
        "noUtilityFloorHatch": no_utility_hatch,
        "noCeilingInspectionHatch": no_ceil_hatch,
        "reasons": reasons,
    }
