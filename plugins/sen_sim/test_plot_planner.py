"""Unit tests for universal `plot_planner.py`, `plot_pdf.py`, and cooling thermostat clamp."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from sen_sim.physics import extract_building_model, solve_scenario
from sen_sim.plot_pdf import build_plot_jww_ops, generate_plot_pdf
from sen_sim.plot_planner import ColumnWallSnapper, plan_baqool_plot, validate_plot_plan


def _sample_two_story_ir(with_ps: bool = True, narrow_hall: bool = False) -> dict:
    hall_x1 = 1500.0 if narrow_hall else 2730.0
    chases_1f = (
        [{"ref": "1F:chase:1", "kind": "ps", "at": [4550.0, 2730.0], "widthMm": 450.0, "depthMm": 450.0, "netAreaM2": 0.087, "pass008": True, "hiddenZoneKind": "ps"}]
        if with_ps
        else []
    )
    return {
        "fileName": "sample_2f.jww",
        "assembly": {
            "envelope": {"totalConditionedFloorAreaM2": 108.0},
            "foundation": {
                "method": "nuno",
                "footingWalls": [
                    {"a": [0, 0], "b": [7280, 0], "thicknessMm": 150, "isExterior": True, "layerId": "2:1"},
                    {"a": [0, 5460], "b": [7280, 5460], "thicknessMm": 150, "isExterior": True, "layerId": "2:1"},
                    {"a": [0, 0], "b": [0, 5460], "thicknessMm": 150, "isExterior": True, "layerId": "2:1"},
                    {"a": [7280, 0], "b": [7280, 5460], "thicknessMm": 150, "isExterior": True, "layerId": "2:1"},
                    {"a": [3640, 0], "b": [3640, 5460], "thicknessMm": 150, "isExterior": False, "layerId": "2:1"},
                    {"a": [0, 2730], "b": [7280, 2730], "thicknessMm": 150, "isExterior": False, "layerId": "2:1"},
                ],
            },
            "stories": [
                {
                    "id": "1F",
                    "kind": "floor",
                    "bbox": [0, 0, 7280, 5460],
                    "elevationFlMm": 500,
                    "ceilingHeightMm": 2400,
                    "columns": [
                        {"at": [0, 0], "widthMm": 105, "depthMm": 105, "isThrough": True},
                        {"at": [910, 0], "widthMm": 105, "depthMm": 105, "isThrough": False},
                        {"at": [1820, 0], "widthMm": 105, "depthMm": 105, "isThrough": False},
                        {"at": [3640, 0], "widthMm": 105, "depthMm": 105, "isThrough": True},
                        {"at": [5460, 0], "widthMm": 105, "depthMm": 105, "isThrough": True},
                        {"at": [7280, 0], "widthMm": 105, "depthMm": 105, "isThrough": True},
                        {"at": [3640, 2730], "widthMm": 105, "depthMm": 105, "isThrough": False},
                    ],
                    "walls": [
                        {"ref": "1F:w1", "a": [0, 0], "b": [7280, 0], "thickness": 120, "exterior": True},
                        {"ref": "1F:w2", "a": [0, 5460], "b": [7280, 5460], "thickness": 120, "exterior": True},
                        {"ref": "1F:w3", "a": [0, 0], "b": [0, 5460], "thickness": 120, "exterior": True},
                        {"ref": "1F:w4", "a": [7280, 0], "b": [7280, 5460], "thickness": 120, "exterior": True},
                        {"ref": "1F:w5", "a": [3640, 0], "b": [3640, 5460], "thickness": 120, "exterior": False},
                        {"ref": "1F:w6", "a": [0, 2730], "b": [7280, 2730], "thickness": 120, "exterior": False},
                    ],
                    "rooms": [
                        {"ref": "1F:r1", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 24.5, "bbox": [0, 0, 5460, 2730]},
                        {"ref": "1F:r2", "names": ["玄関"], "zoneKind": "non-habitable", "areaM2": 4.2, "bbox": [5460, 0, 7280, 2730]},
                        {"ref": "1F:r3", "names": ["階段"], "zoneKind": "stair", "areaM2": 3.8, "bbox": [3640, 2730, 5460, 4550]},
                        {"ref": "1F:r4", "names": ["洗面"], "zoneKind": "non-habitable", "areaM2": 3.3, "bbox": [0, 2730, 1820, 5460]},
                        {"ref": "1F:r5", "names": ["浴室"], "zoneKind": "bath", "areaM2": 3.3, "bbox": [1820, 2730, 3640, 5460]},
                        {"ref": "1F:r6", "names": ["トイレ"], "zoneKind": "non-habitable", "areaM2": 1.65, "bbox": [5460, 2730, 7280, 3640]},
                    ],
                    "stairs": [{"steps": 13, "pitchMm": 210, "widthMm": 910, "bbox": [3640, 2730, 5460, 4550]}],
                    "openings": [],
                    "chases": chases_1f,
                },
                {
                    "id": "2F",
                    "kind": "floor",
                    "bbox": [0, 0, 7280, 5460],
                    "elevationFlMm": 3350,
                    "ceilingHeightMm": 2400,
                    "columns": [
                        {"at": [0, 0], "widthMm": 105, "depthMm": 105, "isThrough": True},
                        {"at": [3640, 5460], "widthMm": 105, "depthMm": 105, "isThrough": True},
                    ],
                    "walls": [
                        {"ref": "2F:w1", "a": [0, 0], "b": [7280, 0], "thickness": 120, "exterior": True},
                        {"ref": "2F:w2", "a": [0, 5460], "b": [7280, 5460], "thickness": 120, "exterior": True},
                        {"ref": "2F:w3", "a": [0, 0], "b": [0, 5460], "thickness": 120, "exterior": True},
                        {"ref": "2F:w4", "a": [7280, 0], "b": [7280, 5460], "thickness": 120, "exterior": True},
                    ],
                    "rooms": [
                        {"ref": "2F:r1", "names": ["洋室"], "zoneKind": "habitable", "areaM2": 10.0, "bbox": [5460, 0, 7280, 2730]},
                        {"ref": "2F:r2", "names": ["ホール"], "zoneKind": "non-habitable", "areaM2": 4.0, "bbox": [0, 2730, hall_x1, 5460]},
                        {"ref": "2F:r3", "names": ["寝室"], "zoneKind": "habitable", "areaM2": 13.2, "bbox": [0, 0, 3640, 2730]},
                    ],
                    "stairs": [],
                    "openings": [],
                    "chases": [],
                },
            ],
        },
    }


class TestPlotPlanner(unittest.TestCase):
    def test_snapper_avoids_column_and_snaps_50mm(self) -> None:
        walls = [{"ref": "w1", "a": [0, 0], "b": [3640, 0], "thickness": 120, "exterior": True}]
        cols = [
            {"at": [0, 0], "widthMm": 105, "depthMm": 105},
            {"at": [910, 0], "widthMm": 105, "depthMm": 105},
            {"at": [1820, 0], "widthMm": 105, "depthMm": 105},
        ]
        rooms = [{"ref": "r1", "names": ["LDK"], "zoneKind": "habitable", "bbox": [0, 0, 3640, 3640]}]
        snap = ColumnWallSnapper(walls, cols, [], rooms, walls)
        face = next(f for f in snap.room_wall_faces(rooms[0]) if f["side"] == "S")
        res = snap.find_clear_bay(face, item_w=790.0, item_d=150.0, clearance_mm=50.0, room_bbox=(0, 0, 3640, 3640))
        self.assertIsNotNone(res)
        assert res is not None
        self.assertAlmostEqual(res["clearanceMm"], 50.0, delta=0.5)
        # Inner wall face is at y = 60, so item center y = 60 + 50 + 75 = 185
        self.assertAlmostEqual(res["xy"][1], 185.0, delta=1.0)
        # Must fit inside a clear bay (not overlapping column at x=910 or x=1820)
        self.assertGreater(res["xy"][0] - 395.0, 1820.0 + 52.5)

    def test_two_story_floor_ac_plan_qa_and_pdf(self) -> None:
        ir = _sample_two_story_ir(with_ps=True, narrow_hall=True)
        uval = {"region": 2, "uaValueWM2K": 0.28, "insulationGrade": "断熱等級6", "totalFloorAreaM2": 108.0}
        plan = plan_baqool_plot(ir, uval, None, None, None, None, {"heatSource": "floor_ac"})
        self.assertEqual(plan["profileKey"], "floor_ac_2f")
        self.assertTrue(plan["qa"]["passed"], f"QA failed: {plan['qa']}")
        self.assertEqual(plan["qa"]["columnCollisions"], 0)
        self.assertEqual(plan["qa"]["footingOpeningOffWallCount"], 0)
        self.assertEqual(plan["qa"]["forbiddenGrilleCount"], 0)
        self.assertEqual(plan["qa"]["outOfHeatedFloorCount"], 0)
        self.assertTrue(plan["qa"]["hasInspectionHatchFrontOfAc"])
        self.assertTrue(plan["qa"]["noUtilityFloorHatch"])
        self.assertTrue(plan["qa"]["noCeilingInspectionHatch"])
        # Narrow 2F hall stacks VB-GE150P vertically
        self.assertEqual(plan["coolingAc"]["exhaustLayout"], "vertical")
        # 2F room over 1F 玄関 marked 外気に接する床
        self.assertGreaterEqual(len(plan["exteriorFloorZones2F"]), 1)
        # Triangular PS chase carries official 0.08m2 note
        self.assertIn("0.08㎡", plan["chases"][0]["note"])
        # Footing openings & wall snaps were ACTUALLY checked (no silent bypass!)
        self.assertGreater(plan["qa"]["footingOpeningCheckedCount"], 0)
        self.assertGreater(plan["qa"]["wallSnapCheckedCount"], 0)
        # PPTX rule: supply ducts MUST sit on 1F exterior wall, zero on 2F
        self.assertGreaterEqual(len(plan["supplyDucts"]), 1)
        self.assertTrue(all(sd["story"] == "1F" for sd in plan["supplyDucts"]))
        # PPTX rule: 2F habitable rooms MUST get floor grilles
        grilles_2f = [g for g in plan["floorGrilles"] if g["story"] == "2F"]
        self.assertGreaterEqual(len(grilles_2f), 1)
        # PPTX Slide 75: 1F トイレ MUST get a YV-7560 grille
        toilet_grilles = [g for g in plan["floorGrilles"] if g["story"] == "1F" and "トイレ" in g["roomName"]]
        self.assertGreaterEqual(len(toilet_grilles), 1)
        self.assertEqual(toilet_grilles[0]["model"], "YV-7560")
        # Exhaust grilles carry exterior exit arrows
        self.assertTrue(all("exhaustDuctExit" in eg for eg in plan["exhaustGrilles"]))
        # PPTX Slides 84-87: high-airtight pipe fan >= 1/floor, never in toilet or bath
        pf_stories = {pf["story"] for pf in plan["pipeFans"]}
        self.assertEqual(pf_stories, {"1F", "2F"})
        self.assertTrue(all("トイレ" not in pf["roomName"] and "浴室" not in pf["roomName"] for pf in plan["pipeFans"]))
        # Expanded footing openings span interior footing dividers
        self.assertGreaterEqual(len(plan["foundation"]["footingOpenings"]), 4)
        # JWW companion ops are valid Patch v2 `op: "add"` entities
        ops = build_plot_jww_ops(plan, overlay_target={"ventilationLayer": "D:1"})
        self.assertGreater(len(ops), 0)
        self.assertTrue(all(op.get("op") == "add" and isinstance(op.get("entity"), dict) for op in ops))
        self.assertTrue(any(op["entity"].get("layer") == "D:1" for op in ops))

        with tempfile.TemporaryDirectory() as td:
            out_pdf = Path(td) / "plot.pdf"
            rep = generate_plot_pdf(out_pdf, ir, uval, plan)
            self.assertEqual(rep["pages"], 3)
            self.assertTrue(out_pdf.exists() and out_pdf.stat().st_size > 15_000)

    def test_flat_house_radiator_2_page_pdf(self) -> None:
        ir = _sample_two_story_ir(with_ps=False)
        ir["assembly"]["stories"] = [ir["assembly"]["stories"][0]]
        uval = {"region": 6, "uaValueWM2K": 0.42, "insulationGrade": "断熱等級5", "totalFloorAreaM2": 72.0}
        plan = plan_baqool_plot(ir, uval, None, None, None, None, {"heatSource": "floor_radiator"})
        self.assertEqual(plan["profileKey"], "floor_radiator_1f")
        self.assertTrue(plan["qa"]["passed"], f"QA failed: {plan['qa']}")
        self.assertEqual(plan["returnGrille"]["kind"], "return_300x1200")
        self.assertGreaterEqual(len(plan["underfloorRadiators"]), 1)
        with tempfile.TemporaryDirectory() as td:
            out_pdf = Path(td) / "hiraya.pdf"
            rep = generate_plot_pdf(out_pdf, ir, uval, plan)
            self.assertEqual(rep["pages"], 2)
            self.assertTrue(out_pdf.exists())

    def test_aux_cooling_1f_thermostat_clamps_toward_setpoint(self) -> None:
        ir = _sample_two_story_ir(with_ps=True)
        uval = {"region": 2, "uaValueWM2K": 0.27, "etaAC": 1.1, "city": "札幌"}
        model = extract_building_model(ir, uval, {"city": "札幌"})
        res = solve_scenario(
            model,
            "cooling",
            {},
            {
                "city": "札幌",
                "outdoorTempSummerC": 35.0,
                "hvac": {
                    "coolingSetpointC": 26.0,
                    "coolingCapacityW": 2800.0,
                    "auxCooling1FW": 2000.0,
                },
            },
        )
        ldk = next(r for r in res["rooms"] if "LDK" in r["name"])
        # Without thermostat modulation LDK dropped to ~21.3C; with modulation it holds >= 25.0C
        self.assertGreaterEqual(float(ldk["coreLowerTempC"]), 25.0)
        self.assertLessEqual(float(ldk["coreLowerTempC"]), 27.5)


if __name__ == "__main__":
    unittest.main()
