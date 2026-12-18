"""Physics, UA/etaAC, 2.5D grille placement sensitivity, and PDF tests for plugins/sen_sim."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sen_sim.cli_plugin import run_plugin
from sen_sim.physics import extract_building_model, solve_room_subzones, solve_scenario
from sen_sim.recommender import recommend_grilles
from sen_sim.uvalue import calc_component_u_values, compute_envelope, decode_sash_code


def _sample_building_ir() -> dict:
    return {
        "schema": "sen-building-ir/1",
        "fileName": "test_house.jww",
        "texts": [
            {"id": "t1", "text": "QHTP-25620"},
            {"id": "t2", "text": "QXF-074033"},
        ],
        "assembly": {
            "stories": [
                {
                    "id": "1F",
                    "kind": "floor",
                    "elevationFlMm": 500.0,
                    "ceilingHeightMm": 2400.0,
                    "bbox": [0.0, 0.0, 7280.0, 3640.0],
                    "registration": {"offset": [0.0, 0.0], "method": "datum"},
                    "walls": [
                        {"ref": "1F:wall:1", "a": [0.0, 0.0], "b": [7280.0, 0.0], "exterior": True},
                        {"ref": "1F:wall:2", "a": [7280.0, 0.0], "b": [7280.0, 3640.0], "exterior": True},
                        {"ref": "1F:wall:3", "a": [7280.0, 3640.0], "b": [0.0, 3640.0], "exterior": True},
                        {"ref": "1F:wall:4", "a": [0.0, 3640.0], "b": [0.0, 0.0], "exterior": True},
                    ],
                    "rooms": [
                        {
                            "ref": "1F:room:1",
                            "names": ["LDK"],
                            "zoneKind": "habitable",
                            "areaM2": 13.25,
                            "bbox": [60.0, 60.0, 3580.0, 3580.0],
                            "polygon": [[60.0, 60.0], [3580.0, 60.0], [3580.0, 3580.0], [60.0, 3580.0]],
                        },
                        {
                            "ref": "1F:room:2",
                            "names": ["玄関"],
                            "zoneKind": "non-habitable",
                            "areaM2": 6.0,
                            "bbox": [3700.0, 60.0, 7220.0, 1760.0],
                            "polygon": [[3700.0, 60.0], [7220.0, 60.0], [7220.0, 1760.0], [3700.0, 1760.0]],
                        },
                        {
                            "ref": "1F:room:3",
                            "names": ["階段"],
                            "zoneKind": "stair",
                            "areaM2": 6.0,
                            "bbox": [3700.0, 1880.0, 7220.0, 3580.0],
                            "polygon": [[3700.0, 1880.0], [7220.0, 1880.0], [7220.0, 3580.0], [3700.0, 3580.0]],
                        },
                    ],
                },
                {
                    "id": "2F",
                    "kind": "floor",
                    "elevationFlMm": 3350.0,
                    "ceilingHeightMm": 2400.0,
                    "bbox": [0.0, 0.0, 5460.0, 3640.0],
                    "registration": {"offset": [-16000.0, 0.0], "method": "grid-labels"},
                    "walls": [
                        {"ref": "2F:wall:1", "a": [0.0, 0.0], "b": [5460.0, 0.0], "exterior": True},
                        {"ref": "2F:wall:2", "a": [5460.0, 0.0], "b": [5460.0, 3640.0], "exterior": True},
                    ],
                    "rooms": [
                        {
                            "ref": "2F:room:1",
                            "names": ["吹抜"],
                            "zoneKind": "void",
                            "areaM2": 6.0,
                            "bbox": [60.0, 60.0, 1760.0, 3580.0],
                            "polygon": [[60.0, 60.0], [1760.0, 60.0], [1760.0, 3580.0], [60.0, 3580.0]],
                        },
                        {
                            "ref": "2F:room:2",
                            "names": ["主寝室"],
                            "zoneKind": "habitable",
                            "areaM2": 12.0,
                            "bbox": [1880.0, 60.0, 5400.0, 3580.0],
                            "polygon": [[1880.0, 60.0], [5400.0, 60.0], [5400.0, 3580.0], [1880.0, 3580.0]],
                        },
                    ],
                },
            ],
            "verticalLinks": [
                {"kind": "void", "lowerStory": "1F", "upperStory": "2F", "overlapAreaM2": 6.0, "lowerRooms": ["1F:room:1"], "upperRooms": ["2F:room:1"]},
            ],
            "envelope": {
                "foundationAreaM2": 26.5,
                "lowerRoofAreaM2": 6.6,
                "upperRoofAreaM2": 19.9,
                "overhangFloorAreaM2": 0.0,
                "totalRoofCeilingAreaM2": 26.5,
                "totalConditionedFloorAreaM2": 37.25,
                "exteriorWallsByOrientation": {
                    "N": {"lengthMm": 12740.0, "grossAreaM2": 30.58, "openingAreaM2": 3.0, "netWallAreaM2": 27.58, "openingCount": 2},
                    "E": {"lengthMm": 7280.0, "grossAreaM2": 17.47, "openingAreaM2": 1.8, "netWallAreaM2": 15.67, "openingCount": 1},
                    "S": {"lengthMm": 12740.0, "grossAreaM2": 30.58, "openingAreaM2": 6.2, "netWallAreaM2": 24.38, "openingCount": 2},
                    "W": {"lengthMm": 7280.0, "grossAreaM2": 17.47, "openingAreaM2": 1.5, "netWallAreaM2": 15.97, "openingCount": 1},
                },
            },
        },
    }


class TestSenSimPhysics(unittest.TestCase):
    def test_uvalue_jis_wood_frame_and_sash_decoder(self) -> None:
        comp = calc_component_u_values({
            "structure": "軸組",
            "wall": "HGW16k 105mm + ネオマフォーム 30mm",
            "ceiling": "BGW18k 300mm",
        })
        self.assertLess(comp["wall"], 0.30)
        self.assertLess(comp["roof"], 0.22)

        d1 = decode_sash_code("QHTP-25620")
        self.assertIsNotNone(d1)
        self.assertAlmostEqual(d1["area_m2"], 5.12, places=2)
        d2 = decode_sash_code("QXF-074033")
        self.assertIsNotNone(d2)
        self.assertAlmostEqual(d2["w_m"], 0.74, places=2)

        ir = _sample_building_ir()
        env_sapporo = compute_envelope(ir, {"city": "札幌"})
        self.assertEqual(env_sapporo["region"], 2)
        self.assertLess(env_sapporo["uaValueWM2K"], 0.46)
        self.assertGreater(env_sapporo["etaAC"], 0.5)
        self.assertIn(env_sapporo["insulationGrade"], ("等級5", "等級6", "等級7"))

        env_tokyo = compute_envelope(ir, {"city": "東京"})
        self.assertEqual(env_tokyo["region"], 6)
        self.assertIn(env_tokyo["insulationGrade"], ("等級6", "等級7"))

    def test_floor_grille_position_sensitivity(self) -> None:
        ir = _sample_building_ir()
        uval = compute_envelope(ir, {"city": "札幌"})
        model = extract_building_model(ir, uval)
        ldk = model.rooms[0]

        win_sub = solve_room_subzones(ldk, 21.5, -8.6, ldk.window_pt_mm, 38.0, 25.5, "heating", model)
        door_sub = solve_room_subzones(ldk, 21.5, -8.6, ldk.exit_pt_mm, 38.0, 25.5, "heating", model)

        self.assertGreater(
            win_sub["perimeterTempC"] - door_sub["perimeterTempC"],
            1.0,
            f"Expected >= +1.0C Perimeter gain at window: win={win_sub}, door={door_sub}",
        )
        self.assertGreater(
            win_sub["coreLowerTempC"] - door_sub["coreLowerTempC"],
            0.5,
            f"Expected >= +0.5C Core-Lower gain vs near-door short circuit: win={win_sub}, door={door_sub}",
        )
        self.assertLess(win_sub["shortCircuitPct"], door_sub["shortCircuitPct"])
        self.assertGreater(win_sub["comfortScore"], door_sub["comfortScore"])

        winter = solve_scenario(model, "heating")
        summer = solve_scenario(model, "cooling")
        recs = recommend_grilles(model, winter, summer)
        self.assertTrue(recs["rooms"])
        opts = recs["rooms"][0]["options"]
        self.assertEqual([o["option"] for o in opts], ["A", "B", "C"])
        self.assertGreater(recs["rooms"][0]["avoidNearDoor"]["deltaVsOptionA"]["perimeterTempC"], 0.8)

    def test_winter_heating_vs_summer_cooling_and_pdf(self) -> None:
        ir = _sample_building_ir()
        with tempfile.TemporaryDirectory() as td:
            pdf1 = str(Path(td) / "stage1.pdf")
            resp1 = run_plugin({
                "schema": "sen-plugin-request/1",
                "iteration": 1,
                "sourceFile": "/tmp/test_house.jww",
                "building": ir,
                "params": {"city": "東京", "mode": "both", "pdfOut": pdf1},
            })
            self.assertTrue(resp1["converged"])
            res1 = resp1["results"]
            self.assertLess(res1["cooling"]["totalLoadW"], 0.0)
            self.assertGreater(res1["heating"]["totalLoadW"], 0.0)
            self.assertTrue(Path(pdf1).exists())
            raw_pdf = Path(pdf1).read_bytes()
            self.assertTrue(raw_pdf.startswith(b"%PDF-"))
            self.assertGreater(len(raw_pdf), 10_000)

            # Verify BAQOOL underfloor cooling condensation guard
            model = extract_building_model(ir, res1["uvalue"])
            cool_blocked = solve_scenario(model, "cooling", {}, {"coolingZone": "underfloor"})
            self.assertEqual(cool_blocked["totalLoadW"], 0.0)


if __name__ == "__main__":
    unittest.main()
