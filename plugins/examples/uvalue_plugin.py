#!/usr/bin/env python3
"""Reference U-value & envelope calculation plugin for `sen loop`.

Reads `sen-plugin-request/1` JSON on stdin and emits `sen-plugin-response/1` JSON on stdout.
"""
import json
import sys


def main() -> None:
    req = json.load(sys.stdin)
    building = req.get("building") or {}
    params = req.get("params") or {}

    u_wall = float(params.get("u_wall", 0.25))
    u_roof = float(params.get("u_roof", 0.16))
    u_floor = float(params.get("u_floor", 0.24))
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

    floor_area_m2 = round(sum(float(r.get("area", 0.0)) for r in rooms), 2)
    if ext_wall_m <= 0.0 and floor_area_m2 > 0.0:
        ext_wall_m = round(4.0 * (floor_area_m2 ** 0.5), 2)

    ext_wall_area_m2 = round(ext_wall_m * ch_m, 2)
    envelope_area_m2 = round(ext_wall_area_m2 + 2.0 * floor_area_m2, 2)
    ua_sum = round(ext_wall_area_m2 * u_wall + floor_area_m2 * u_roof + floor_area_m2 * u_floor, 3)
    ua = round(ua_sum / envelope_area_m2, 3) if envelope_area_m2 > 0 else 0.0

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
                    "text": f"[U-CALC] Area={floor_area_m2}m2 UA={ua} W/m2K",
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
            "roomCount": len(rooms),
            "floorAreaM2": floor_area_m2,
            "extWallLengthM": round(ext_wall_m, 2),
            "envelopeAreaM2": envelope_area_m2,
            "heatLossCoeffSumWK": ua_sum,
            "uaValueWM2K": ua,
        },
        "draftOps": draft_ops,
        "diagnostics": [],
    }
    json.dump(resp, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
