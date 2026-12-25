"""2-Stage Floor Grille (`床ガラリ`) Placement Recommender & Patch v2 CAD Ops Builder.

Stage 1 (`applyOption=None`):
  Evaluates candidate coordinates per habitable/conditioned room using the 2.5D Sub-Zone
  physics model, ranks Options A / B / C vs poor near-door placement, and emits a
  non-destructive companion drawing (`sim_recommend_abc.jww`) without modifying main layers.

Stage 2 (`applyOption="A" | "B" | "C"` or dict `{room_ref: "A"}`):
  Drafts the designer-approved grille symbol + temperature/airflow annotations onto `draftOps`,
  then verifies committed labels in pass 2 (`converged=True`) and emits final `.jww` sheets.
"""
from __future__ import annotations

import math
from typing import Any

from .physics import BuildingModel, RoomZone, solve_room_subzones, solve_scenario


def _clamp_inside_bbox(pt: tuple[float, float], bb: list[float], margin: float = 280.0) -> tuple[float, float]:
    x0, y0, x1, y1 = bb[0], bb[1], bb[2], bb[3]
    if x1 - x0 <= 2.0 * margin:
        mx = (x0 + x1) / 2.0
    else:
        mx = min(max(pt[0], x0 + margin), x1 - margin)
    if y1 - y0 <= 2.0 * margin:
        my = (y0 + y1) / 2.0
    else:
        my = min(max(pt[1], y0 + margin), y1 - margin)
    return (round(mx, 1), round(my, 1))


def _lerp(a: tuple[float, float], b: tuple[float, float], t: float) -> tuple[float, float]:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def generate_room_candidates(room: RoomZone) -> list[dict[str, Any]]:
    """Generate interior candidate coordinates and the diagnostic near-door comparison point."""
    # For merged wet-core blocks (`浴室・脱衣室` / `浴室・UT`), place floor grilles in the washroom/UT sub-box (`sub_bboxes_mm[0]`)
    sub_bbs = getattr(room, "sub_bboxes_mm", None) or []
    bb = list(sub_bbs[0]) if (room.name.startswith("浴室・") and len(sub_bbs) >= 2) else room.bbox_mm
    win = _clamp_inside_bbox(room.window_pt_mm, bb, 120.0) if room.name.startswith("浴室・") else room.window_pt_mm
    ex = _clamp_inside_bbox(room.exit_pt_mm, bb, 120.0) if room.name.startswith("浴室・") else room.exit_pt_mm
    cen = ((bb[0] + bb[2]) * 0.5, (bb[1] + bb[3]) * 0.5) if room.name.startswith("浴室・") else room.centroid_mm

    # 1. Window-perimeter candidate: 350mm inward from primary exterior window face
    win_in = _clamp_inside_bbox(_lerp(win, cen, 0.20), bb, 300.0)
    # 2. Lateral exterior-side / far-corner candidate
    far_x = bb[0] + 420.0 if abs(ex[0] - bb[0]) > abs(ex[0] - bb[2]) else bb[2] - 420.0
    far_y = win_in[1]
    far_corner = _clamp_inside_bbox(((far_x + win_in[0]) / 2.0, far_y), bb, 320.0)
    # 3. Room center
    center_pt = _clamp_inside_bbox(cen, bb, 300.0)
    # 4. Near-door comparison baseline (for short-circuit warning)
    near_door = _clamp_inside_bbox(_lerp(ex, cen, 0.16), bb, 280.0)

    return [
        {"key": "window_perimeter", "label": "窓際ペリメーター", "xy": win_in, "isDiagnosticAvoid": False},
        {"key": "far_corner_perimeter", "label": "対角外周側", "xy": far_corner, "isDiagnosticAvoid": False},
        {"key": "room_center", "label": "室中央", "xy": center_pt, "isDiagnosticAvoid": False},
        {"key": "near_door", "label": "出入口付近(非推奨)", "xy": near_door, "isDiagnosticAvoid": True},
    ]


def _score_candidate(w_sub: dict[str, Any], c_sub: dict[str, Any] | None) -> float:
    s = float(w_sub["comfortScore"]) * 0.75 if c_sub else float(w_sub["comfortScore"])
    if c_sub:
        s += float(c_sub["comfortScore"]) * 0.25
    # Prefer uniform horizontal 3-zone temperatures and low exit short-circuit
    s -= float(w_sub.get("horizontalSpreadC", 0.0)) * 2.5
    s -= float(w_sub["shortCircuitPct"]) * 0.18
    return round(s, 2)


def _reason_text(key: str, w_sub: dict[str, Any], door_w: dict[str, Any]) -> str:
    d_min = round(float(w_sub["horizontalMinTempC"]) - float(door_w["horizontalMinTempC"]), 2)
    d_avg = round(float(w_sub["horizontalMeanTempC"]) - float(door_w["horizontalMeanTempC"]), 2)
    spread = float(w_sub.get("horizontalSpreadC", 0.0))
    sc = w_sub["shortCircuitPct"]
    if key == "window_perimeter":
        return f"外皮側ゾーン補正 (最小{d_min:+.2f}℃ / 3分割平均{d_avg:+.2f}℃, 水平差{spread:.2f}℃, SC={sc}%)"
    if key == "far_corner_perimeter":
        return f"対角外周設置・出口から十分離隔 (水平差{spread:.2f}℃, 最小{d_min:+.2f}℃, SC={sc}%)"
    if key == "room_center":
        return f"室中央均等吹出・水平3分割バランス型 (水平差{spread:.2f}℃, SC={sc}%)"
    return f"出入口至近のためショートサーキット過大 (水平差{spread:.2f}℃, SC={sc}%)"


def recommend_grilles(
    model: BuildingModel,
    winter_res: dict[str, Any],
    summer_res: dict[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate A/B/C grille coordinates per habitable/conditioned room across winter + summer."""
    w_by_ref = {r["ref"]: r for r in winter_res["rooms"]}
    c_by_ref = {r["ref"]: r for r in summer_res["rooms"]} if summer_res else {}
    t_out_w = float(winter_res["outdoorTempC"])
    t_out_c = float(summer_res["outdoorTempC"]) if summer_res else 34.8
    t_sup_w = float(winter_res.get("underfloorTempC") or 24.5)

    rooms_recs: list[dict[str, Any]] = []
    excluded_kw = ("玄関", "土間", "ポーチ", "バルコニー", "ベランダ")
    for rz in model.rooms:
        if rz.zone_kind not in ("habitable", "non-habitable") or rz.area_m2 < 3.0 or rz.name in ("浴室", "UB"):
            continue
        if any(k in rz.name for k in excluded_kw):
            continue
        if rz.story != "1F" and rz.overhang_m2 >= rz.area_m2 * 0.65:
            continue
        if rz.story != "1F" and rz.zone_kind != "habitable":
            continue
        wr = w_by_ref.get(rz.ref)
        if not wr:
            continue
        cr = c_by_ref.get(rz.ref)

        cands = generate_room_candidates(rz)
        evaluated: list[dict[str, Any]] = []
        door_eval: dict[str, Any] | None = None

        for cand in cands:
            w_sub = solve_room_subzones(
                rz,
                float(wr["macroTempC"]),
                t_out_w,
                cand["xy"],
                35.0 if rz.story == "1F" else 18.0,
                t_sup_w if rz.story == "1F" else float(wr["macroTempC"]) + 1.5,
                "heating",
                model,
            )
            c_sub = None
            if cr:
                c_sub = solve_room_subzones(
                    rz,
                    float(cr["macroTempC"]),
                    t_out_c,
                    cand["xy"],
                    18.0,
                    float(cr["macroTempC"]) - 2.0,
                    "cooling",
                    model,
                )
            entry = {
                "key": cand["key"],
                "label": cand["label"],
                "xy": list(cand["xy"]),
                "winter": w_sub,
                "cooling": c_sub,
                "score": _score_candidate(w_sub, c_sub),
                "isDiagnosticAvoid": cand["isDiagnosticAvoid"],
            }
            if cand["isDiagnosticAvoid"]:
                door_eval = entry
            else:
                evaluated.append(entry)

        evaluated.sort(key=lambda e: e["score"], reverse=True)
        letters = ["A", "B", "C"]
        ranked: list[dict[str, Any]] = []
        for idx, e in enumerate(evaluated[:3]):
            e_out = {
                "option": letters[idx],
                "key": e["key"],
                "label": e["label"],
                "xy": e["xy"],
                "score": e["score"],
                "winter": e["winter"],
                "cooling": e["cooling"],
                "reason": _reason_text(e["key"], e["winter"], door_eval["winter"] if door_eval else e["winter"]),
            }
            ranked.append(e_out)

        avoid_info = None
        if door_eval and ranked:
            best = ranked[0]
            avoid_info = {
                "key": door_eval["key"],
                "label": door_eval["label"],
                "xy": door_eval["xy"],
                "winter": door_eval["winter"],
                "deltaVsOptionA": {
                    "coreLowerTempC": round(best["winter"]["coreLowerTempC"] - door_eval["winter"]["coreLowerTempC"], 2),
                    "perimeterTempC": round(best["winter"]["perimeterTempC"] - door_eval["winter"]["perimeterTempC"], 2),
                    "shortCircuitPct": round(best["winter"]["shortCircuitPct"] - door_eval["winter"]["shortCircuitPct"], 1),
                },
            }

        rooms_recs.append({
            "roomRef": rz.ref,
            "roomName": rz.name,
            "story": rz.story,
            "zoneKind": rz.zone_kind,
            "grilleSpec": wr.get("grilleSpec") or "YV-15079",
            "options": ranked,
            "avoidNearDoor": avoid_info,
        })

    return {"rooms": rooms_recs}


def _line_op(layer: str, a: list[float], b: list[float], color: int, style: int) -> dict[str, Any]:
    return {
        "op": "add",
        "tempId": None,
        "entity": {
            "kind": "line",
            "layer": layer,
            "start": [round(float(a[0]), 2), round(float(a[1]), 2)],
            "end": [round(float(b[0]), 2), round(float(b[1]), 2)],
            "pen": {"color": int(color), "style": int(style), "width": None},
        },
    }


def _arc_op(layer: str, center: list[float], radius: float, color: int, style: int) -> dict[str, Any]:
    return {
        "op": "add",
        "tempId": None,
        "entity": {
            "kind": "arc",
            "layer": layer,
            "center": [round(float(center[0]), 2), round(float(center[1]), 2)],
            "radius": round(float(radius), 2),
            "startAngle": 0.0,
            "sweepAngle": 360.0,
            "flatness": None,
            "tilt": None,
            "pen": {"color": int(color), "style": int(style), "width": None},
        },
    }


def _text_op(layer: str, at: list[float], text: str, height: float = 2.8, color: int = 2) -> dict[str, Any]:
    clean = str(text).replace("\0", "").replace("\r", " ").replace("\n", " ").strip() or "-"
    return {
        "op": "add",
        "tempId": None,
        "entity": {
            "kind": "text",
            "layer": layer,
            "at": [round(float(at[0]), 2), round(float(at[1]), 2)],
            "text": clean,
            "height": round(float(height), 2),
            "width": round(float(height), 2),
            "spacing": 0.0,
            "angle": 0.0,
            "style": None,
            "color": int(color),
        },
    }


def _grille_symbol_ops(layer: str, xy: list[float], label: str, color: int) -> list[dict[str, Any]]:
    x, y = float(xy[0]), float(xy[1])
    hw, hh = 403.5, 82.5
    ops = [
        _line_op(layer, [x - hw, y - hh], [x + hw, y - hh], color, 1),
        _line_op(layer, [x + hw, y - hh], [x + hw, y + hh], color, 1),
        _line_op(layer, [x + hw, y + hh], [x - hw, y + hh], color, 1),
        _line_op(layer, [x - hw, y + hh], [x - hw, y - hh], color, 1),
    ]
    ihw, ihh = hw - 25.0, hh - 22.0
    ops.append(_line_op(layer, [x - ihw, y - ihh], [x + ihw, y - ihh], color, 1))
    ops.append(_line_op(layer, [x - ihw, y + ihh], [x + ihw, y + ihh], color, 1))
    for lx in range(-330, 331, 60):
        ops.append(_line_op(layer, [x + lx, y - ihh], [x + lx, y + ihh], color, 1))
    ops.append(_text_op(layer, [x - hw, y + hh + 90.0], label, 2.2, color))
    return ops


def _flow_arrow_ops(layer: str, a: tuple[float, float], b: tuple[float, float], label: str) -> list[dict[str, Any]]:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    if L < 50.0:
        return []
    ux, uy = dx / L, dy / L
    p0 = [a[0] + 0.25 * dx, a[1] + 0.25 * dy]
    p1 = [a[0] + 0.75 * dx, a[1] + 0.75 * dy]
    if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) < 30.0:
        return []
    head = min(180.0, L * 0.15)
    wing = head * 0.5
    hx, hy = p1[0] - ux * head, p1[1] - uy * head
    nx, ny = -uy * wing, ux * wing
    mid = [(p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0 + 90.0]
    return [
        _line_op(layer, p0, p1, 3, 1),
        _line_op(layer, p1, [hx + nx, hy + ny], 3, 1),
        _line_op(layer, p1, [hx - nx, hy - ny], 3, 1),
        _text_op(layer, mid, label, 2.0, 3),
    ]


def build_stage1_companion_ops(
    model: BuildingModel,
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    recs: dict[str, Any],
    story_offsets: dict[str, list[float]],
    in_building_coords: bool = False,
    overlay_target: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build Patch v2 ops for companion sheet showing Room temperatures, flows, and A/B/C markers."""
    ops: list[dict[str, Any]] = []
    ot = overlay_target or {}
    ann_layer = str(ot.get("annotationLayer") or "0:2")
    vent_layer = str(ot.get("ventilationLayer") or "0:6")
    marker_layer = str(ot.get("ventilationLayer") or "0:5")
    off = [0.0, 0.0] if in_building_coords else (story_offsets.get("1F") or [0.0, 0.0])
    get_off = lambda sid: [0.0, 0.0] if in_building_coords else story_offsets.get(sid, off)
    to_sheet = lambda xy: [float(xy[0]) - off[0], float(xy[1]) - off[1]]

    room_map = {r.ref: r for r in model.rooms}
    w_rooms = {r["ref"]: r for r in (winter_res or {}).get("rooms", [])}
    c_rooms = {r["ref"]: r for r in (summer_res or {}).get("rooms", [])}

    for r in model.rooms:
        wr = w_rooms.get(r.ref)
        cr = c_rooms.get(r.ref)
        parts = []
        if wr:
            parts.append(f"冬:{wr['coreLowerTempC']:.1f}℃(最小{wr['perimeterTempC']:.1f})")
        if cr:
            parts.append(f"夏:{cr['coreLowerTempC']:.1f}℃")
        if parts:
            st_off = get_off(r.story)
            dy = -240.0 if (in_building_coords and r.story == "1F") else (220.0 if in_building_coords else -180.0)
            pt = [r.centroid_mm[0] - st_off[0], r.centroid_mm[1] - st_off[1] + dy]
            ops.append(_text_op(ann_layer, pt, f"[{r.story}] {' '.join(parts)}", 2.4, 2 if r.story == "1F" else 3))

    # Flow arrows on layer 0:6
    ref_flows = (winter_res or summer_res or {}).get("flows", [])
    for fl in ref_flows[:16]:
        ra = room_map.get(fl["from"])
        rb = room_map.get(fl["to"])
        if not ra or not rb or ra.story != rb.story:
            continue
        st_off = get_off(ra.story)
        pa = (ra.centroid_mm[0] - st_off[0], ra.centroid_mm[1] - st_off[1])
        pb = (rb.centroid_mm[0] - st_off[0], rb.centroid_mm[1] - st_off[1])
        ops.extend(_flow_arrow_ops(vent_layer, pa, pb, f"{fl['m3h']}m3/h"))

    # A/B/C recommendation markers on layer 0:5
    opt_colors = {"A": 4, "B": 5, "C": 9}
    for rrec in recs.get("rooms", []):
        st_off = get_off(rrec["story"])
        for opt in rrec.get("options", []):
            letter = opt["option"]
            col = opt_colors.get(letter, 9)
            px = [float(opt["xy"][0]) - st_off[0], float(opt["xy"][1]) - st_off[1]]
            ops.append(_arc_op(marker_layer, px, 160.0 if letter == "A" else 120.0, col, 1))
            ops.append(_text_op(marker_layer, [px[0] + 180.0, px[1] - 60.0], f"案{letter}", 2.2, col))

    # Summary note above 1F
    if winter_res:
        ops.append(_text_op(ann_layer, to_sheet([0.0, -950.0]), f"[STAGE1-REC] 冬外気{winter_res['outdoorTempC']}℃ / 最小居室{winter_res['habitableMinCoreC']}℃ / 推奨A案マーカー(0:5)", 2.8, 2))
    return ops


def build_stage2_draft_ops(
    selection: str | dict[str, str],
    recs: dict[str, Any],
    story_offsets: dict[str, list[float]],
    target_story: str | None = None,
    overlay_target: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, tuple[float, float]]]:
    """Generate L1/L2-valid Patch v2 ops for the designer-selected Option A/B/C grilles."""
    ops: list[dict[str, Any]] = []
    chosen_xy: dict[str, tuple[float, float]] = {}
    off_default = story_offsets.get("1F") or [0.0, 0.0]

    for rrec in recs.get("rooms", []):
        rref = rrec["roomRef"]
        opt_letter = (
            selection.get(rref, selection.get("default", "A"))
            if isinstance(selection, dict)
            else str(selection).upper()
        )
        picked = next((o for o in rrec.get("options", []) if o["option"] == opt_letter), None)
        if picked is None and rrec.get("options"):
            picked = rrec["options"][0]
        if picked is None:
            continue

        chosen_xy[rref] = (float(picked["xy"][0]), float(picked["xy"][1]))
        # Draft directly onto entities belonging to the main CAD file's coordinate system
        if target_story is None or rrec["story"] == target_story:
            st_off = story_offsets.get(rrec["story"], off_default)
            pt = [float(picked["xy"][0]) - st_off[0], float(picked["xy"][1]) - st_off[1]]
            vent_layer = str((overlay_target or {}).get("ventilationLayer") or "0:6")
            ops.extend(_grille_symbol_ops(vent_layer, pt, f"[床ガラリ-{picked['option']}] 200cm2", 4))

    return ops, chosen_xy
