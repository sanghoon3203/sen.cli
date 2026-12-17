#!/usr/bin/env python3
"""Reference 2-pass simulation & auto-drafting loop plugin for `sen loop`.

Pass 1: computes room temperatures from Building IR, drafts `[SIM]` temperature labels onto the drawing (`converged: false`).
Pass 2: verifies `[SIM]` labels are now visible in `building.texts`, emits a companion blank sheet with `extractBase: true`, and finishes (`converged: true`).
"""
import json
import sys


def main() -> None:
    req = json.load(sys.stdin)
    iteration = int(req.get("iteration", 1))
    building = req.get("building") or {}
    params = req.get("params") or {}
    t_out = float(params.get("outdoorTempC", -10.0))
    t_base = float(params.get("targetTempC", 22.0))

    rooms = []
    for v in building.get("views") or []:
        el = v.get("elements") or {}
        rooms.extend(el.get("rooms") or [])

    room_temps = []
    draft_ops = []
    for idx, r in enumerate(rooms):
        name = (r.get("names") or [f"Room{idx + 1}"])[0]
        area = float(r.get("area", 10.0))
        # Deterministic simplified thermal balance for loop verification
        temp = round(t_base - min(2.5, max(0.0, (area - 10.0) * 0.05)) + (0.4 if iteration > 1 else 0.0), 1)
        bb = r.get("bbox") or [0.0, 0.0, 1000.0, 1000.0]
        cx = round((float(bb[0]) + float(bb[2])) / 2.0, 1)
        cy = round((float(bb[1]) + float(bb[3])) / 2.0 - 350.0, 1)
        room_temps.append({"name": name, "areaM2": round(area, 2), "tempC": temp})
        if iteration == 1:
            draft_ops.append(
                {
                    "op": "add",
                    "tempId": None,
                    "entity": {
                        "kind": "text",
                        "layer": "0:2",
                        "at": [cx, cy],
                        "text": f"[SIM] {name}: {temp}C",
                        "height": 3.0,
                        "width": 3.0,
                        "spacing": 0,
                        "angle": 0,
                        "style": None,
                        "color": 2,
                    },
                }
            )

    existing_sim_labels = [
        t.get("text", "")
        for t in (building.get("texts") or [])
        if str(t.get("text", "")).startswith("[SIM]")
    ]

    load_kw = round(max(0.5, sum(max(0.1, (rt["tempC"] - t_out) * 0.04) for rt in room_temps)), 2)

    if iteration == 1:
        resp = {
            "schema": "sen-plugin-response/1",
            "converged": False,
            "results": {
                "outdoorTempC": t_out,
                "heatingLoadKw": load_kw,
                "rooms": room_temps,
                "draftedLabelsInPass": len(draft_ops),
            },
            "draftOps": draft_ops,
            "diagnostics": [{"level": "info", "message": "Pass 1 drafted [SIM] annotations; verifying in pass 2."}],
        }
    else:
        resp = {
            "schema": "sen-plugin-response/1",
            "converged": True,
            "results": {
                "outdoorTempC": t_out,
                "heatingLoadKw": load_kw,
                "rooms": room_temps,
                "verifiedSimLabels": len(existing_sim_labels),
            },
            "draftOps": [],
            "companionSheets": [
                {
                    "name": "sim_overlay.jww",
                    "mode": "blank",
                    "extractBase": True,
                    "title": f"SIM RESULT ({load_kw} kW)",
                    "ops": [],
                }
            ],
            "diagnostics": [{"level": "info", "message": f"Converged with {len(existing_sim_labels)} verified SIM labels."}],
        }

    json.dump(resp, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
