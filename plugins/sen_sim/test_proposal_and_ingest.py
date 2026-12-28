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

        # 1. Bathroom (`浴室`) must merge into `ユーティリティー` as `浴室・UT`, while `玄関` and `ホール` stay strictly SEPARATE
        names = [r.name for r in model.rooms]
        self.assertIn("浴室・UT", names)
        self.assertNotIn("浴室", names)
        self.assertIn("玄関", names)
        self.assertIn("ホール", names)
        self.assertNotIn("玄関・ホール", names)

        spec, audit = build_baqool_spec_from_ir(ir, uv, model, {"outdoorTempC": -8.0, "heatSourceTempC": 30.0})
        hg = audit["hashiraRoomGeom"]
        hall_r = next(r for r in model.rooms if r.name == "ホール")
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

    def test_agent_vision_reading_and_default_hokkaido_insulation(self) -> None:
        from sen_sim.ingest_any import _JO_RE, run_from_agent_reading
        import re

        m_jo = _JO_RE.search("（20. 2帖）")
        self.assertIsNotNone(m_jo)
        self.assertAlmostEqual(float(re.sub(r"\s+", "", m_jo.group(1))), 20.2, places=2)

        agent_spec = {
            "projectName": "agent_test_house",
            "city": "札幌",
            "heatSource": "floor_ac",
            "floorAc": {"ratedKw": 6.0, "blowDir": "E", "at": [180.0, 2730.0]},
            "returnGrille": {"at": [4095.0, 455.0]},
            "coolingAc": {"story": "2F", "room": "ホール", "kw": 2.8},
            "stories": [
                {
                    "id": "1F",
                    "rooms": [
                        {"name": "LDK", "areaJo": 18.0, "grid": [0, 0, 5, 6]},
                        {"name": "玄関・ホール", "areaJo": 4.0, "grid": [5, 0, 3, 3]},
                        {"name": "トイレ", "areaJo": 1.2, "grid": [5, 3, 1, 2]},
                        {"name": "ユーティリティー", "areaJo": 2.5, "grid": [6, 3, 2, 2]},
                        {"name": "浴室", "areaJo": 2.0, "grid": [6, 5, 2, 2]},
                    ],
                    "doors": [
                        ["玄関・ホール", "LDK"],
                        ["玄関・ホール", "トイレ"],
                        ["LDK", "ユーティリティー"],
                        ["ユーティリティー", "浴室"],
                    ],
                    "fukashi": [
                        {"atRoom": "LDK", "depthMm": 105},
                        {"atRoom": "ユーティリティー", "depthMm": 105},
                    ],
                },
                {
                    "id": "2F",
                    "rooms": [
                        {"name": "ホール", "areaJo": 4.0, "grid": [5, 0, 3, 3]},
                        {"name": "主寝室", "areaJo": 7.0, "grid": [0, 0, 5, 4]},
                        {"name": "洋室A", "areaJo": 5.0, "grid": [0, 4, 4, 3]},
                    ],
                    "doors": [["ホール", "主寝室"], ["ホール", "洋室A"]],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            res = run_from_agent_reading(agent_spec, out_dir=td)
            r = res["results"]
            self.assertLessEqual(r["uaValueWM2K"], 0.36)
            self.assertIn(r["uvalue"]["insulationGrade"], ("等級5", "等級6", "等級7"))
            self.assertEqual(r["heating"]["outdoorTempC"], -5.0)
            self.assertEqual(r["heating"]["heatSourceTempC"], 30.0)
            self.assertEqual(r["cooling"]["outdoorTempC"], 26.5)
            self.assertGreaterEqual(r["cooling"]["habitableMinCoreC"], 25.2)
            c_rooms = {rm["name"]: rm for rm in r["cooling"]["rooms"]}
            self.assertIsNone(c_rooms["LDK"]["closedDoorMacroTempC"])
            self.assertIsNotNone(c_rooms["主寝室"]["closedDoorMacroTempC"])
            self.assertGreaterEqual(c_rooms["主寝室"]["closedDoorMacroTempC"], c_rooms["主寝室"]["macroTempC"])
            # Strict 玄関 vs ホール separation rule: combined "玄関・ホール" must split into separate "玄関" and "ホール" blocks
            r1_names = {rm["name"] for rm in r["heating"]["rooms"] if rm["story"] == "1F"}
            self.assertIn("玄関", r1_names)
            self.assertIn("ホール", r1_names)
            self.assertNotIn("玄関・ホール", r1_names)
            # L-shaped 2F setback rule: 2F must NOT flood onto the empty 1F下屋 corner [5*910..8*910, 3*910..7*910]
            area_1f = sum(float(rm["areaM2"]) for rm in r["heating"]["rooms"] if rm["story"] == "1F")
            area_2f = sum(float(rm["areaM2"]) for rm in r["heating"]["rooms"] if rm["story"] == "2F")
            self.assertLess(area_2f, area_1f - 6.0)
            for rm in r["heating"]["rooms"]:
                if rm["story"] == "2F" and rm.get("bbox"):
                    bb2 = rm["bbox"]
                    # Empty corner [4550..7280, 3640..6370] must remain unoccupied by any 2F block
                    ox = max(0.0, min(float(bb2[2]), 7280.0) - max(float(bb2[0]), 4600.0))
                    oy = max(0.0, min(float(bb2[3]), 6370.0) - max(float(bb2[1]), 3700.0))
                    self.assertEqual(ox * oy, 0.0, f"2F {rm['name']} leaked onto 1F下屋 setback: {bb2}")
            self.assertGreaterEqual(r["heating"]["habitableMinMacroC"], 15.5)
            # Local mean age-of-air (`1/τ` ventilation rate) & outdoor intake checks
            self.assertGreater(r["heating"]["outdoorIntakeM3h"], 30.0)
            for rm_h in r["heating"]["rooms"]:
                self.assertGreater(rm_h["airAgeHours"], 0.3)
                self.assertGreater(rm_h["ventRateAch"], 0.05)
            # UNCONDITIONAL RULE: ① 給気室 (`crawlspaceBlocks[0]`) MUST sit directly underneath リタンガラリ (`[4095, 455]`)
            # even when 床下AC (`② 熱源室`) is on the opposite West side (`x = 180`)!
            cb_sup = next(b for b in r["heating"]["crawlspaceBlocks"] if int(b["no"]) == 1)
            sbb1 = cb_sup["bbox"]
            self.assertTrue(
                sbb1[0] - 50.0 <= 4095.0 <= sbb1[2] + 50.0 and sbb1[1] - 50.0 <= 455.0 <= sbb1[3] + 50.0,
                f"① 給気室 {sbb1} failed to sit directly under リタンガラリ (4095, 455)!",
            )
            rg_xy = r["plotPlan"]["returnGrille"]["xy"]
            self.assertTrue(
                sbb1[0] - 50.0 <= float(rg_xy[0]) <= sbb1[2] + 50.0 and sbb1[1] - 50.0 <= float(rg_xy[1]) <= sbb1[3] + 50.0,
                f"plotPlan returnGrille {rg_xy} outside ① 給気室 {sbb1}!",
            )
            self.assertIsNotNone(r["heating"].get("heatingCapacityAudit"))
            self.assertTrue(Path(res["pdfReport"]).is_file())
            # Verify diverging architectural heatmap palette & attached-PDF direct overlay
            from sen_sim.ingest_any import _diverging_heatmap_rgb, _import_bundled_fitz
            c_cold = _diverging_heatmap_rgb(17.0, 17.0, 20.0, 23.0)
            c_mid = _diverging_heatmap_rgb(20.0, 17.0, 20.0, 23.0)
            c_warm = _diverging_heatmap_rgb(23.0, 17.0, 20.0, 23.0)
            self.assertGreater(c_cold[2], c_cold[0])  # 17C is cool steel-blue (B > R)
            self.assertGreater(c_mid[1], 0.90)        # 20C is neutral light ivory
            self.assertGreater(c_warm[0], c_warm[2])  # 23C is warm rose-coral (R > B)
            agent_spec["stories"][0]["pdfViewport"] = [60.0, 60.0, 520.0, 460.0]
            agent_spec["stories"][1]["pdfViewport"] = [600.0, 60.0, 1060.0, 460.0]
            res_ov = run_from_agent_reading(agent_spec, pdf_paths=[res["pdfReport"]], out_dir=str(Path(td) / "ov_check"))
            self.assertTrue(Path(res_ov["pdfReport"]).is_file())
            try:
                _import_bundled_fitz()
                has_fitz = True
            except Exception:
                has_fitz = False
            if has_fitz:
                self.assertGreater(Path(res_ov["pdfReport"]).stat().st_size, Path(res["pdfReport"]).stat().st_size)

        from sen_sim.hashira_grid import nuno_jintsuko_for_span_m
        self.assertEqual(nuno_jintsuko_for_span_m(3.64), (1.82, [910, 910]))
        self.assertEqual(nuno_jintsuko_for_span_m(2.73), (1.51, [600, 910]))
        self.assertEqual(nuno_jintsuko_for_span_m(1.82), (0.91, [910]))
        self.assertEqual(nuno_jintsuko_for_span_m(0.91), (0.60, [600]))

    def test_mandatory_three_stage_crosscheck_and_backflow_guard(self) -> None:
        from sen_sim.ingest_any import run_from_agent_reading

        agent_spec = {
            "projectName": "Synthetic CrossCheck House",
            "city": "札幌",
            "heatSource": "floor_ac",
            "stories": [
                {
                    "id": "1F",
                    "rooms": [
                        {"name": "LDK", "areaJo": 18.0, "grid": [0, 0, 5, 6]},
                        {"name": "玄関", "areaJo": 2.0, "grid": [5, 0, 2, 3]},
                        {"name": "ホール", "areaJo": 2.0, "grid": [5, 3, 2, 3]},
                        {"name": "洗面室", "areaJo": 2.0, "grid": [7, 0, 2, 3]},
                        {"name": "浴室", "areaJo": 2.0, "grid": [7, 3, 2, 3]},
                    ],
                    "doors": [
                        ["玄関", "ホール"],
                        ["ホール", "LDK"],
                        ["LDK", "洗面室"],
                        ["洗面室", "浴室"],
                    ],
                    "sashes": [
                        {"code": "QHTP-16518", "orientation": "S", "room": "LDK"},
                    ],
                    "fukashi": [
                        {"atRoom": "LDK", "depthMm": 105},
                        {"atRoom": "洗面室", "depthMm": 105},
                    ],
                },
                {
                    "id": "2F",
                    "rooms": [
                        {"name": "ホール", "areaJo": 4.0, "grid": [5, 0, 2, 6]},
                        {"name": "主寝室", "areaJo": 8.0, "grid": [0, 0, 5, 3]},
                        {"name": "洋室A", "areaJo": 8.0, "grid": [0, 3, 5, 6]},
                    ],
                    "doors": [["ホール", "主寝室"], ["ホール", "洋室A"]],
                    "sashes": [
                        {"code": "QXV-06911", "orientation": "S", "room": "主寝室"},
                        {"code": "QXV-06911", "orientation": "N", "room": "洋室A"},
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            res = run_from_agent_reading(agent_spec, out_dir=td)
            r = res["results"]
            cc = r.get("threeStageCrossCheck")
            self.assertIsNotNone(cc, "threeStageCrossCheck must be populated unconditionally!")
            self.assertEqual(cc["schema"], "baqool-3stage-crosscheck/1")
            self.assertTrue(cc["stage1_geometry_envelope"]["passed"], f"Stage 1 failed: {cc['stage1_geometry_envelope']}")
            self.assertTrue(cc["stage2_physics_airflow"]["passed"], f"Stage 2 failed: {cc['stage2_physics_airflow']}")
            s2_names = {c["name"]: c for c in cc["stage2_physics_airflow"]["checks"]}
            self.assertTrue(s2_names["zero_1f_grille_backflow"]["passed"])
            self.assertTrue(s2_names["nodal_mass_conservation"]["passed"])
            self.assertTrue(s2_names["no_return_room_supply_grille"]["passed"])
            s3_names = {c["name"]: c for c in cc["stage3_plot_and_pdf_deliverable"]["checks"]}
            if "pdf_visual_and_text_audit" in s3_names:
                pdf_c = s3_names["pdf_visual_and_text_audit"]
                if "PyMuPDF読込エラー" not in pdf_c["detail"]:
                    self.assertTrue(pdf_c["passed"], f"PDF audit failed: {pdf_c}")
            self.assertTrue(s3_names["plot_qa_passed"]["passed"], f"Plot QA failed: {s3_names['plot_qa_passed']}")

    def test_apw330_sx_lookup_hq_city_ignore_and_fan_convector(self) -> None:
        from sen_sim.uvalue import lookup_sash_spec, parse_jww_insulation_specs

        expected_codes = {
            "SXF-16522": 1.27,
            "SXD-06022": 1.41,
            "SXS-116113": 1.36,
            "SXF-160036": 1.49,
            "SXF-11911": 1.33,
            "SXV-06009": 1.45,
        }
        for code, u_exp in expected_codes.items():
            sp = lookup_sash_spec(code, series="APW330")
            self.assertIsNotNone(sp, f"Missing APW330 mapping for {code}")
            self.assertEqual(sp["series"], "APW330")
            self.assertAlmostEqual(sp["u"], u_exp, places=2)

        det = parse_jww_insulation_specs([
            {"text": "本社：帯広市東3条南13丁目2番地1", "at": [45911.0, -21310.0], "layer": "7:0"},
            {"text": "申請地", "at": [-67185.0, 55390.0], "layer": "0:0"},
            {"text": "北海道札幌市北区1条2丁目", "at": [-67134.0, 54689.0], "layer": "0:0"},
            {"text": "ﾈｵﾏﾌｫｰﾑ仕様", "at": [28843.0, 5709.0], "layer": "3:0"},
            {"text": "ﾌｪﾉｰﾙﾌｫｰﾑ断熱材3種1号27k t=60", "at": [48855.0, -1971.0], "layer": "D:0"},
            {"text": "高性能ｸﾞﾗｽｳｰﾙ16k t=140", "at": [49055.0, -2204.0], "layer": "D:0"},
            {"text": "吹込用ｸﾞﾗｽｳｰﾙ-18k t=300", "at": [47204.0, 2737.0], "layer": "D:0"},
            {"text": "基礎断熱 : 押出法ﾎﾟﾘｽﾁﾚﾝﾌｫｰﾑ断熱材(3種bA)t=65 打込", "at": [-4106.0, -17085.0], "layer": "6:3"},
            {"text": "ﾎﾟﾘｽﾁﾚﾝﾌｫｰﾑt=25敷込", "at": [1048.0, -14481.0], "layer": "6:3"},
            {"text": "(2種bA)", "at": [1418.0, -14599.0], "layer": "6:3"},
            {"text": "ノーリツ　ファンコンベクター FR-5501RN-BL", "at": [25719.0, 5948.0], "layer": "E:D"},
        ])
        self.assertEqual(det["city"], "札幌")
        self.assertEqual(det["missing_parts"], [])
        self.assertEqual(det["heating_source"], "floor_radiator")
        self.assertAlmostEqual(det["spec"]["wall"]["in_m"], 0.14, places=3)
        self.assertAlmostEqual(det["spec"]["wall"]["out_m"], 0.06, places=3)
        self.assertAlmostEqual(det["spec"]["ceiling"]["m"], 0.30, places=3)
        self.assertAlmostEqual(det["spec"]["foundation"]["wall_m"], 0.065, places=3)

    def test_sash_dedup_ac_room_filter_and_embedded_pdf_audit(self) -> None:
        from types import SimpleNamespace
        from sen_sim.crosscheck import audit_rendered_pdf
        from sen_sim.pdf_report import _VectorPage, _write_vector_pdf
        from sen_sim.upper_ac import _match_room_for_point
        from sen_sim.uvalue import compute_envelope

        # 1. Step-2 W-n + standalone series token dedup against Step-1 matched opening
        fake_ir = {
            "texts": [
                {"text": "APW330", "at": [100.0, 100.0], "sourceFile": "sample.jww", "onPaper": True},
                {"text": "W-1 16522", "at": [10500.0, -500.0], "sourceFile": "sample.jww", "onPaper": True},
                {"text": "SXF", "at": [10650.0, -320.0], "sourceFile": "sample.jww", "onPaper": True},
                {"text": "W-2 116113", "at": [14000.0, -500.0], "sourceFile": "sample.jww", "onPaper": True},
                {"text": "SXS", "at": [14150.0, -320.0], "sourceFile": "sample.jww", "onPaper": True},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "sourceFile": "sample.jww",
                        "registration": {"offset": [-10000.0, 1000.0]},
                        "bbox": [0.0, 0.0, 8000.0, 7000.0],
                        "northAngleDeg": 90.0,
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 28.0, "bbox": [0.0, 0.0, 6000.0, 5000.0]},
                        ],
                        "openings": [
                            {"ref": "1F:opening:1", "kind": "window", "exterior": True, "sashCode": "SXF-16522", "orientation": "S", "ownerRoomRef": "1F:room:1", "at": [600.0, 500.0], "width": 1650.0},
                        ],
                    }
                ],
            },
        }
        uv = compute_envelope(fake_ir, {"city": "札幌"})
        sashes = uv["sashes"]
        self.assertEqual(len(sashes), 2, f"Expected 2 deduped sashes, got {sashes}")
        codes = [s["code"] for s in sashes]
        self.assertIn("SXF-16522", codes)
        self.assertIn("SXS-116113", codes)
        self.assertNotIn("SXS-16522", codes)
        self.assertTrue(all(s.get("ownerRoomRef") == "1F:room:1" for s in sashes))

        # 2. _match_room_for_point rejects トイレ when 階段・ホール is available
        toilet_rm = SimpleNamespace(ref="2F:room:1", name="トイレ", story="2F", bbox_mm=[0.0, 4500.0, 1000.0, 7000.0], polygon_mm=[], sub_polygons_mm=[])
        hall_rm = SimpleNamespace(ref="2F:room:2", name="階段・ホール", story="2F", bbox_mm=[1000.0, 4500.0, 3200.0, 7000.0], polygon_mm=[], sub_polygons_mm=[])
        picked, _ = _match_room_for_point((500.0, 4900.0), "2F", [toilet_rm, hall_rm])
        self.assertIsNotNone(picked)
        self.assertEqual(picked.name, "階段・ホール")

        # 3. _write_vector_pdf embeds Japanese fonts and passes audit_rendered_pdf (in-process or fitz subprocess)
        pages = []
        for idx in range(3):
            pg = _VectorPage()
            pg.text(100.0, 100.0, f"ページ{idx + 1} LDK 21.4°C", 18.0, (20, 30, 40), bold=True)
            pages.append(pg)
        with tempfile.TemporaryDirectory() as td:
            pdf_out = Path(td) / "embed_test.pdf"
            _write_vector_pdf(pdf_out, pages)
            aud = audit_rendered_pdf(pdf_out, winter_res={"rooms": [{"name": "LDK"}]})
            self.assertTrue(aud["passed"], f"Embedded PDF audit failed: {aud}")
            self.assertGreater(aud["embeddedFontRefs"], 0)


if __name__ == "__main__":
    unittest.main()
