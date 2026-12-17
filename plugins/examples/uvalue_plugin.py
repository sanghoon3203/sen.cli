#!/usr/bin/env python3
"""Reference L3 Multi-Story U-value & Japanese Insulation Grade plugin for `sen loop`.

Reads `sen-plugin-request/1` JSON on stdin (using `assembly.envelope` when available,
or falling back to flat room/wall totals) and emits `sen-plugin-response/1` JSON on stdout.
"""
import json
import sys


def grade_region6(ua: float) -> str:
    if ua <= 0.0:
        return "N/A"
    if ua <= 0.26:
        return "等級7"
    if ua <= 0.46:
        return "等級6"
    if ua <= 0.60:
        return "等級5"
    if ua <= 0.87:
        return "等級4"
    return "等級4未満"


def main() -> None:
    req = json.load(sys.stdin)
    building = req.get("building") or {}
    params = req.get("params") or {}

    u_wall = float(params.get("u_wall", 0.26))
    u_window = float(params.get("u_window", 1.30))
    u_roof = float(params.get("u_roof", 0.18))
    u_floor = float(params.get("u_floor", 0.24))
    u_foundation = float(params.get("u_foundation", params.get("u_floor", 0.34)))
    u_overhang = float(params.get("u_overhang", u_floor))
    ch_m = float(params.get("ceiling_height_m", 2.4))

    views = building.get("views") or []
    rooms = []
    ext_wall_m = 0.0
    for v in views:
        el = v.get("elements") or {}
        for r in el.get("rooms") or []:
            rooms.append(r)
        for w in el.get("walls") or []:
            if w.get("exterior") is True:
                ext_wall_m += float(w.get("length", 0.0)) / 1000.0

    asm = building.get("assembly") or {}
    env = asm.get("envelope") if isinstance(asm, dict) else None
    stories = asm.get("stories") or [] if isinstance(asm, dict) else []

    if env and (float(env.get("totalRoofCeilingAreaM2", 0.0)) > 0.0 or float(env.get("totalConditionedFloorAreaM2", 0.0)) > 0.0):
        floor_area_m2 = round(float(env.get("totalConditionedFloorAreaM2", 0.0)), 2)
        by_ori = env.get("exteriorWallsByOrientation") or {}
        net_wall_m2 = sum(float(st.get("netWallAreaM2", 0.0)) for st in by_ori.values())
        opening_m2 = sum(float(st.get("openingAreaM2", 0.0)) for st in by_ori.values())
        ext_wall_len_m = round(sum(float(st.get("lengthMm", 0.0)) for st in by_ori.values()) / 1000.0, 2)
        roof_m2 = float(env.get("upperRoofAreaM2", 0.0)) + float(env.get("lowerRoofAreaM2", 0.0))
        overhang_m2 = float(env.get("overhangFloorAreaM2", 0.0))
        foundation_m2 = float(env.get("foundationAreaM2", 0.0))

        envelope_area_m2 = round(net_wall_m2 + opening_m2 + roof_m2 + overhang_m2 + foundation_m2, 2)
        ua_sum = round(
            net_wall_m2 * u_wall
            + opening_m2 * u_window
            + roof_m2 * u_roof
            + overhang_m2 * u_overhang
            + foundation_m2 * u_foundation,
            3,
        )
        ua = round(ua_sum / envelope_area_m2, 3) if envelope_area_m2 > 0 else 0.0
    else:
        floor_area_m2 = round(sum(float(r.get("area", 0.0)) for r in rooms), 2)
        if ext_wall_m <= 0.0 and floor_area_m2 > 0.0:
            ext_wall_m = round(4.0 * (floor_area_m2 ** 0.5), 2)
        ext_wall_len_m = round(ext_wall_m, 2)
        ext_wall_area_m2 = round(ext_wall_m * ch_m, 2)
        envelope_area_m2 = round(ext_wall_area_m2 + 2.0 * floor_area_m2, 2)
        ua_sum = round(ext_wall_area_m2 * u_wall + floor_area_m2 * u_roof + floor_area_m2 * u_floor, 3)
        ua = round(ua_sum / envelope_area_m2, 3) if envelope_area_m2 > 0 else 0.0

    grade = grade_region6(ua)
    draft_ops = []
    if params.get("annotate", True):
        draft_ops.append(
            {
                "op": "add",
                "tempId": None,
                "entity": {
                    "kind": "text",
                    "layer": "0:2",
                    "at": [0.0, -800.0],
                    "text": f"[U-CALC] Stories={len(stories) or 1} Area={floor_area_m2}m2 UA={ua} W/m2K ({grade})",
                    "height": 3.0,
                    "width": 3.0,
                    "spacing": 0,
                    "angle": 0,
                    "style": None,
                    "color": 2,
                },
            }
        )

    resp = {
        "schema": "sen-plugin-response/1",
        "converged": True,
        "results": {
            "stories": len(stories) or 1,
            "roomCount": len(rooms),
            "floorAreaM2": floor_area_m2,
            "extWallLengthM": ext_wall_len_m,
            "envelopeAreaM2": envelope_area_m2,
            "heatLossCoeffSumWK": ua_sum,
            "uaValueWM2K": ua,
            "insulationGrade": grade,
        },
        "draftOps": draft_ops,
        "diagnostics": [],
    }
    json.dump(resp, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
