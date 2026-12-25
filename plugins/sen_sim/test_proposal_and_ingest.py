"""Unit tests for 1F U-turn stairwell unity, Door-Gated Airflow, Bath+UT merge,
12-Category Equipment Legend Extraction, Apple-HIG Dual-Season Vector PDF, and Unified PDF/JWW Ingestion.
"""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from sen_sim.cli_plugin import run_plugin
from sen_sim.equipment_symbols import EQUIPMENT_CATEGORIES, extract_equipment_and_proposal
from sen_sim.model_builder import build_baqool_spec_from_ir
from sen_sim.physics import extract_building_model
from sen_sim.uvalue import compute_envelope


class TestProposalAndUnifiedPipeline(unittest.TestCase):
    def _build_uturn_house_ir(self) -> dict:
        cols_1f = [
            {"at": [float(x), float(y)], "widthMm": 105, "depthMm": 105, "isThrough": True}
            for x in (0, 1820, 3640, 4550, 5460, 6370, 9100)
            for y in (0, 1820, 3640, 5460)
        ]
        walls_1f = [
            {"a": [0.0, 0.0], "b": [9100.0, 0.0], "exterior": True},
            {"a": [0.0, 5460.0], "b": [9100.0, 5460.0], "exterior": True},
            {"a": [0.0, 0.0], "b": [0.0, 5460.0], "exterior": True},
            {"a": [9100.0, 0.0], "b": [9100.0, 5460.0], "exterior": True},
            # Solid east & south walls around Toilet (3640..4550, 3640..5460)
            {"a": [4550.0, 3640.0], "b": [4550.0, 5460.0], "exterior": False},
            {"a": [3640.0, 3640.0], "b": [4550.0, 3640.0], "exterior": False},
            # Stairwell east wall (x = 6370)
            {"a": [6370.0, 1820.0], "b": [6370.0, 5460.0], "exterior": False},
        ]
        return {
            "schema": "sen-building-ir/1",
            "fileName": "uturn_bath_door_test.jww",
            "texts": [
                {"text": "床下暖房用エアコン 6.0kW", "at": [7800.0, 1200.0], "sourceFile": "1f.jww"},
                {"text": "給気口 150Φ×2", "at": [5400.0, 5350.0], "sourceFile": "1f.jww"},
                {"text": "排気グリル VB-GE150P", "at": [8800.0, 5300.0], "sourceFile": "1f.jww"},
                {"text": "パイプファン", "at": [4000.0, 5300.0], "sourceFile": "1f.jww"},
                {"text": "リタンガラリ 600角", "at": [5000.0, 2200.0], "sourceFile": "1f.jww"},
                {"text": "床下点検口 600角", "at": [7500.0, 4200.0], "sourceFile": "1f.jww"},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 500.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 9100.0, 5460.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols_1f,
                        "walls": walls_1f,
                        "stairs": [
                            {"steps": 7, "pitchMm": 227, "widthMm": 850, "bbox": [4600.0, 1850.0, 5410.0, 3580.0]},
                            {"steps": 6, "pitchMm": 227, "widthMm": 850, "bbox": [5510.0, 1850.0, 6320.0, 3580.0]},
                        ],
                        "chases": [
                            {"kind": "fukashi", "depthMm": 105.0, "widthMm": 910.0, "at": [6500.0, 4800.0], "hiddenZoneKind": "closet"},
                        ],
                        "openings": [
                            # Bath -> UT door
                            {"ref": "op:1", "kind": "door", "doorSubtype": "swing", "at": [1000.0, 1820.0], "width": 780.0, "exterior": False},
                            # UT -> Washroom door
                            {"ref": "op:2", "kind": "sliding-door", "doorSubtype": "sliding", "at": [1820.0, 2800.0], "width": 780.0, "exterior": False},
                            # Toilet ONLY has a door on its WEST wall (x=3640) to Washroom — ZERO door to Hall or LDK!
                            {"ref": "op:3", "kind": "sliding-door", "doorSubtype": "sliding", "at": [3640.0, 4400.0], "width": 780.0, "exterior": False},
                            # Hall -> LDK door
                            {"ref": "op:4", "kind": "sliding-door", "doorSubtype": "sliding", "at": [6370.0, 900.0], "width": 820.0, "exterior": False},
                            # Exterior window with known sash code
                            {"ref": "op:5", "kind": "window", "doorSubtype": "window", "sashCode": "QHTP-16520", "orientation": "S", "at": [7600.0, 0.0], "width": 1650.0, "height": 2000.0, "exterior": True},
                        ],
                        "openBoundaries": [
                            {"roomARef": "1F:room:3", "roomBRef": "1F:room:5", "widthMm": 1200.0, "at": [3640.0, 1200.0], "transomDropMm": 0.0},
                        ],
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["浴室"], "zoneKind": "bath", "areaM2": 3.3, "bbox": [65.0, 65.0, 1755.0, 1755.0]},
                            {"ref": "1F:room:2", "names": ["ユーティリティー"], "zoneKind": "non-habitable", "areaM2": 6.6, "bbox": [65.0, 1885.0, 1755.0, 5395.0]},
                            {"ref": "1F:room:3", "names": ["洗面所"], "zoneKind": "non-habitable", "areaM2": 9.8, "bbox": [1885.0, 65.0, 3575.0, 5395.0]},
                            {"ref": "1F:room:4", "names": ["トイレ"], "zoneKind": "non-habitable", "areaM2": 1.65, "bbox": [3705.0, 3705.0, 4485.0, 5395.0]},
                            {"ref": "1F:room:5", "names": ["玄関", "ホール"], "zoneKind": "non-habitable", "areaM2": 4.9, "bbox": [3705.0, 65.0, 5395.0, 1755.0]},
                            {"ref": "1F:room:6", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 22.0, "bbox": [4600.0, 65.0, 9035.0, 5395.0]},
                        ],
                    }
                ]
            },
        }

    def test_bath_ut_merge_uturn_stair_unity_and_door_gated_airflow(self) -> None:
        ir = self._build_uturn_house_ir()
        uv = compute_envelope(ir, {"city": "札幌", "preliminary": True})
        model = extract_building_model(ir, uv, {"preliminary": True})

        # 1. Bathroom (`浴室`) must merge into `ユーティリティー` as `浴室・UT` with NO separate `浴室` block
        names = [r.name for r in model.rooms]
        self.assertIn("浴室・UT", names)
        self.assertNotIn("浴室", names)

        spec, audit = build_baqool_spec_from_ir(ir, uv, model, {"outdoorTempC": -8.0, "heatSourceTempC": 30.0})
        hg = audit["hashiraRoomGeom"]
        hall_r = next(r for r in model.rooms if "玄関" in r.name or "ホール" in r.name)
        toilet_r = next(r for r in model.rooms if "トイレ" in r.name)
        ldk_r = next(r for r in model.rooms if "LDK" in r.name)

        # 2. Both U-turn stair flights + north turnaround landing (`4550..6370, 1820..5460`) must belong to `玄関・ホール`
        hall_bb = hg[hall_r.ref]["bbox"]
        self.assertGreaterEqual(hall_bb[2], 6300.0)
        self.assertGreaterEqual(hall_bb[3], 5400.0)

        # 3. Door-Gated Airflow: ZERO inter_1f door opening between Toilet and Hall or Toilet and LDK!
        no_by_name = {r["name"]: r["no"] for r in spec["rooms"]}
        t_no = no_by_name[toilet_r.name]
        ldk_no = no_by_name[ldk_r.name]
        hall_no = no_by_name[hall_r.name]
        inter_pairs = {
            (min(o["from"], o["to"]), max(o["from"], o["to"]))
            for o in spec.get("inter_1f", [])
        }
        self.assertNotIn((min(t_no, ldk_no), max(t_no, ldk_no)), inter_pairs)
        self.assertNotIn((min(t_no, hall_no), max(t_no, hall_no)), inter_pairs)

    def test_12_category_equipment_extraction_and_apple_hig_pdf(self) -> None:
        ir = self._build_uturn_house_ir()
        with tempfile.TemporaryDirectory() as td:
            pdf_out = Path(td) / "apple_hig_sim.pdf"
            resp = run_plugin({
                "building": ir,
                "params": {"city": "札幌", "mode": "both", "preliminary": True, "pdfOut": str(pdf_out)},
                "iteration": 1,
            })
            res = resp["results"]
            prop = res["extractionProposal"]
            self.assertEqual(prop["schema"], "baqool-extraction-proposal/1")
            self.assertEqual(len(prop["equipmentLegend"]["countsByCategory"]), len(EQUIPMENT_CATEGORIES))
            self.assertGreaterEqual(prop["summary"]["cadSymbolsDetected"], 5)
            self.assertTrue(prop["topologicalDecisions"]["mergedWetCores"])
            self.assertIsNotNone(res["heating"])
            self.assertIsNotNone(res["cooling"])
            self.assertEqual(res["pdfLayoutQa"]["overlapCount"], 0)
            self.assertTrue(pdf_out.is_file())
            self.assertTrue(pdf_out.read_bytes().startswith(b"%PDF-1.5"))

    def test_inner_balcony_with_corner_posts_is_excluded_from_house_blocks(self) -> None:
        # 2F plan where `洋室A` (x=0..3640, y=1820..5460) and `ホール` (x=3640..7280, y=1820..5460)
        # sit behind an `インナーバルコニー` (x=0..7280, y=0..1820) that has corner `☒` posts and a leaked bbox!
        cols_2f = [
            {"at": [float(x), float(y)], "widthMm": 105, "depthMm": 105, "isThrough": True}
            for x in (0, 3640, 7280)
            for y in (0, 1820, 5460)
        ]
        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "balcony_excl_test.jww",
            "texts": [
                {"text": "インナーバルコニー", "at": [1820.0, 910.0], "sourceFile": "2f.jww"},
                {"text": "フラットルーフ", "at": [5460.0, 910.0], "sourceFile": "2f.jww"},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 500.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 7280.0, 5460.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols_2f,
                        "walls": [{"a": [0.0, 1820.0], "b": [7280.0, 1820.0], "exterior": False}],
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 39.7, "bbox": [65.0, 65.0, 7215.0, 5395.0]},
                        ],
                    },
                    {
                        "id": "2F",
                        "kind": "floor",
                        "elevationFlMm": 3350.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 7280.0, 5460.0],
                        "sourceFile": "2f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols_2f,
                        "walls": [
                            {"a": [0.0, 1820.0], "b": [7280.0, 1820.0], "exterior": True},
                            {"a": [3640.0, 1820.0], "b": [3640.0, 5460.0], "exterior": False},
                        ],
                        "openings": [
                            {"ref": "2F:op:1", "kind": "window", "sashCode": "QHTP-16520", "orientation": "S", "at": [1820.0, 1820.0], "width": 1650.0, "height": 2000.0, "exterior": True},
                        ],
                        "rooms": [
                            # Even if 洋室A's raw bbox accidentally leaked down to y=65 over the balcony, hashira_grid must exclude y=0..1820!
                            {"ref": "2F:room:1", "names": ["洋室A"], "zoneKind": "habitable", "areaM2": 13.2, "bbox": [65.0, 65.0, 3575.0, 5395.0]},
                            {"ref": "2F:room:2", "names": ["ホール"], "zoneKind": "non-habitable", "areaM2": 13.2, "bbox": [3705.0, 1885.0, 7215.0, 5395.0]},
                        ],
                    },
                ]
            },
        }
        uv = compute_envelope(ir, {"city": "札幌", "preliminary": True})
        model = extract_building_model(ir, uv, {"preliminary": True})
        _spec, audit = build_baqool_spec_from_ir(ir, uv, model, {"outdoorTempC": -8.0, "heatSourceTempC": 28.0})
        hg = audit["hashiraRoomGeom"]
        for r in model.rooms:
            if r.story == "2F":
                self.assertGreaterEqual(hg[r.ref]["bbox"][1], 1750.0, f"2F {r.name} bled onto balcony y<1820: {hg[r.ref]['bbox']}")


if __name__ == "__main__":
    unittest.main()
