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

        self.assertEqual(win_sub["subzoneModel"], "horizontal_3split")
        self.assertEqual(len(win_sub["horizontalZoneTempsC"]), 3)
        self.assertAlmostEqual(
            win_sub["horizontalMeanTempC"],
            sum(win_sub["horizontalZoneTempsC"]) / 3.0,
            delta=0.02,
        )
        self.assertEqual(win_sub["verticalDeltaTC"], 0.0)
        self.assertGreater(
            win_sub["horizontalMinTempC"],
            door_sub["horizontalMinTempC"],
            f"Expected higher horizontal min temp near exterior wall: win={win_sub}, door={door_sub}",
        )
        self.assertLess(
            win_sub["horizontalSpreadC"],
            door_sub["horizontalSpreadC"],
            f"Expected smaller horizontal spread near exterior wall: win={win_sub}, door={door_sub}",
        )
        self.assertLess(win_sub["shortCircuitPct"], door_sub["shortCircuitPct"])
        self.assertGreater(win_sub["comfortScore"], door_sub["comfortScore"])

        winter = solve_scenario(model, "heating")
        summer = solve_scenario(model, "cooling")
        recs = recommend_grilles(model, winter, summer)
        self.assertTrue(recs["rooms"])
        opts = recs["rooms"][0]["options"]
        self.assertEqual([o["option"] for o in opts], ["A", "B", "C"])
        self.assertGreater(recs["rooms"][0]["avoidNearDoor"]["deltaVsOptionA"]["perimeterTempC"], 0.0)

    def test_winter_heating_vs_summer_cooling_and_pdf(self) -> None:
        ir = _sample_building_ir()
        with tempfile.TemporaryDirectory() as td:
            pdf1 = str(Path(td) / "stage1.pdf")
            resp1 = run_plugin({
                "schema": "sen-plugin-request/1",
                "iteration": 1,
                "sourceFile": "/tmp/test_house.jww",
                "building": ir,
                "params": {"city": "東京", "mode": "both", "pdfOut": pdf1, "preview": True},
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



    def test_subzone_exact_energy_conservation_invariant(self) -> None:
        ir = _sample_building_ir()
        uval = compute_envelope(ir, {"city": "札幌"})
        model = extract_building_model(ir, uval)
        ldk = model.rooms[0]
        for mode, t_mac, t_out in (("heating", 22.0, -8.6), ("cooling", 26.2, 34.8)):
            for pt in (ldk.window_pt_mm, ldk.centroid_mm, ldk.exit_pt_mm):
                sub = solve_room_subzones(ldk, t_mac, t_out, pt, 35.0, 29.0, mode, model)
                self.assertAlmostEqual(
                    sub["conservationResidualW"],
                    0.0,
                    places=5,
                    msg=f"Energy conservation broken in {mode} at {pt}: {sub}",
                )

    def test_envelope_to_model_heat_loss_reconciliation(self) -> None:
        ir = _sample_building_ir()
        uval = compute_envelope(ir, {"city": "東京"})
        model = extract_building_model(ir, uval)
        model_ua = sum(r.ua_out_wk for r in model.rooms) + model.underfloor_gnd_ua_wk
        self.assertAlmostEqual(model_ua, uval["totalHeatLossWK"], delta=0.25)

    def test_review_gate_pass_and_capacity_clamp_fail(self) -> None:
        ir = _sample_building_ir()
        ok_resp = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "東京", "mode": "both", "preview": True, "heatSourceTempC": 33.5, "auxCooling1FW": 2000.0},
        })
        w = ok_resp["results"]["heating"]
        c = ok_resp["results"]["cooling"]
        self.assertGreaterEqual(w["habitableMinMacroC"], 23.0)
        self.assertLessEqual(w["habitableSpreadMacroC"], 3.5)
        self.assertLessEqual(c["habitableMaxCoreC"], 27.0)
        self.assertTrue(ok_resp["results"]["reviewGate"]["passed"])

        # Undersized heater (400W in -8.6C Sapporo) must clamp at 400W and trigger REVIEW gate
        fail_resp = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "札幌", "mode": "heating", "heatingCapacityW": 400.0, "preview": True},
        })
        self.assertEqual(fail_resp["results"]["heating"]["totalLoadW"], 400.0)
        self.assertFalse(fail_resp["results"]["reviewGate"]["passed"])
        self.assertTrue(any(d.get("code") == "DESIGN_REVIEW_GATE" for d in fail_resp["diagnostics"]))

    def test_strict_window_u_gate_and_missing_sash_diagnostic(self) -> None:
        ir = _sample_building_ir()
        ir["texts"].append({"id": "t_unk", "text": "QZZ-16511"})
        uval = compute_envelope(ir, {"city": "東京", "strictWindowU": True})
        self.assertTrue(any(d.get("code") == "MISSING_WINDOW_U" for d in uval["diagnostics"]))

    def test_stage2_convergence_and_companion_sheets(self) -> None:
        ir = _sample_building_ir()
        r_pass1 = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "札幌", "mode": "both", "applyOption": "A", "preview": True},
        })
        self.assertFalse(r_pass1["converged"])
        self.assertTrue(r_pass1["draftOps"])
        self.assertFalse(r_pass1["companionSheets"])

        # Simulate committed [床ガラリ-A] texts on pass 2
        ir2 = _sample_building_ir()
        ir2["texts"].append({"id": "g1", "text": "[床ガラリ-A] 200cm2"})
        r_pass2 = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 2,
            "building": ir2,
            "params": {"city": "札幌", "mode": "both", "applyOption": "A", "preview": True},
        })
        self.assertTrue(r_pass2["converged"])
        names = {s["name"] for s in r_pass2["companionSheets"]}
        self.assertEqual(names, {"sim_heating.jww", "sim_cooling.jww"})

    def test_non_window_niche_and_offpaper_sash_filtering(self) -> None:
        from sen_sim.uvalue import decode_sash_code
        for bad in ("ﾆｯﾁ:300×600", "ﾘﾓｺﾝﾆｯﾁ:550×300", "床下人通口 600×530", "リタンガラリ：600×600(木製、FRR製等)", "325×300"):
            self.assertIsNone(decode_sash_code(bad), f"must reject non-window: {bad}")
        for ok in ("QHTP-25620", "QXF-165033", "QXS-11911", "QXV-06011"):
            self.assertIsNotNone(decode_sash_code(ok), f"must decode sash: {ok}")

        ir = _sample_building_ir()
        ir["texts"] = [
            {"id": "s1", "sourceFile": "02.1F.jww", "onPaper": True, "at": [1000, 1000], "text": "QHTP-25620"},
            {"id": "s_off", "sourceFile": "02.1F.jww", "onPaper": False, "at": [1000, 15000], "text": "QXS-11911"},
            {"id": "s_niche", "sourceFile": "02.1F.jww", "onPaper": True, "at": [2000, 1000], "text": "ﾆｯﾁ:300×600"},
            {"id": "s_2f", "sourceFile": "03.2F.jww", "onPaper": True, "at": [1000, 1000], "text": "QXS-11911"},
        ]
        uval = compute_envelope(ir, {"city": "札幌", "strictWindowU": False})
        codes = [s["code"] for s in uval["sashes"]]
        self.assertEqual(codes, ["QHTP-25620", "QXS-11911"])

    def test_baqool_solver_and_missing_window_gate(self) -> None:
        from sen_sim.baqool_solver import MissingWindowUError, solve_house_spec

        spec = {
            "project_name": "synthetic-baqool-case",
            "conditions": {"outdoor_temp": -10.0, "heat_source_temp": 32.0, "internal_gains": {}, "grille_filter": False},
            "u_values": {
                "window_mode": "individual",
                "table": {"基礎": 0.40, "土台": 0.286, "外壁": 0.132, "階間": 0.16, "サッシュ": 1.10, "玄関ドア": 1.5, "外気床": 0.0, "天井": 0.11},
            },
            "levels": {"has_2f": False, "exhaust_tower_m": 6.0, "fl1_m": 0.545},
            "rooms": [
                {"no": 1, "name": "給気室", "floor": "B", "at": [40.0, 20.0]},
                {"no": 2, "name": "熱源室", "floor": "B", "at": [10.0, 20.0]},
                {"no": 3, "name": "LDK", "floor": "1F", "at": [-60.0, 20.0]},
            ],
            "openings": {
                "supply": {"from": 1, "alpha_a": 0.0104},
                "exhaust": {"from": 3, "alpha_a": 0.0111},
                "supply_room_opening": {"from": 1, "to": 2, "width": 0.5, "height": 0.2, "ratio": 0.7},
                "floor_grilles": [{"from": 2, "to": 3, "type": "yv-15079", "count": 2}],
                "return_openings": [{"kind": "floor_grille", "from": 1, "to": 3, "width": 1.0, "height": 0.3, "opening_ratio": 0.5, "eff_ratio": 0.6, "z": 0.545}],
            },
            "heat": {
                "exterior": {
                    "2": {"foundation": [12.0, 1.0], "sill": [12.0, 0.145]},
                    "3": {
                        "wall": [18.0, 2.43],
                        "ceiling": [25.0, 1.0],
                        "windows": [{"tag": "W-1", "code": "QHTP-16520", "area": 3.3}],
                    },
                },
                "pairs": [
                    {"a": 1, "b": 2, "e": 2.0, "g": 0.545},
                    {"a": 2, "b": 3, "e": 12.0, "g": 2.0},
                ],
            },
            "overlay": {"arrows": [{"from_jww": [10.0, 20.0], "to_jww": [-60.0, 20.0], "color": "red"}], "flows": [{"between": [2, 3], "at_jww": [-25.0, 25.0], "kind": "warm"}]},
        }

        res, _ = solve_house_spec(spec)
        self.assertTrue(res["converged"])
        self.assertGreater(res["heatingLoad"], 500.0)
        self.assertGreater(res["rooms"][2]["temp"], 15.0)

        # Uncatalogued window must raise MissingWindowUError
        spec["heat"]["exterior"]["3"]["windows"].append({"tag": "W-2", "code": "UNVERIFIED-99999", "area": 1.2})
        with self.assertRaises(MissingWindowUError):
            solve_house_spec(spec)

    def test_jww_insulation_parser_and_xlsx_pdf_outputs(self) -> None:
        import zipfile
        from sen_sim.excel_export import export_baqool_spec_xlsx, export_sen_sim_xlsx
        from sen_sim.pdf_report import render_baqool_spec_pdf
        from sen_sim.uvalue import parse_jww_insulation_specs

        det = parse_jww_insulation_specs([
            {"text": "旭川市", "at": [0, 0], "layer": "0:0"},
            {"text": "グラスウール t=105+外張硬質ウレタンパネル t=60", "at": [10, 0], "layer": "0:0"},
            {"text": "吹込用グラスウール-18k t=400", "at": [10, -10], "layer": "0:0"},
            {"text": "基礎断熱 XPS3種 t=100", "at": [10, -20], "layer": "0:0"},
        ])
        self.assertEqual(det["city"], "旭川")
        self.assertTrue(det["found"])
        self.assertEqual(det["missing_parts"], [])
        self.assertEqual(det["spec"]["wall"]["in_m"], 0.105)
        self.assertEqual(det["spec"]["wall"]["out_m"], 0.06)

        ir = _sample_building_ir()
        with tempfile.TemporaryDirectory() as td:
            pdf_p = str(Path(td) / "sim_result.pdf")
            xlsx_p = str(Path(td) / "kenzan.xlsx")
            resp = run_plugin({
                "schema": "sen-plugin-request/1",
                "iteration": 1,
                "sourceFile": "/tmp/test_house.jww",
                "building": ir,
                "params": {"city": "札幌", "mode": "both", "pdfOut": pdf_p, "xlsxOut": xlsx_p, "preview": True},
            })
            self.assertTrue(resp["converged"])
            self.assertTrue(Path(pdf_p).exists())
            self.assertTrue(Path(pdf_p).read_bytes().startswith(b"%PDF-"))
            self.assertTrue(Path(xlsx_p).exists())
            with zipfile.ZipFile(xlsx_p) as zf:
                wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
                for sname in ("室温確認", "開口リスト", "伝熱リスト", "外皮U値計算", "抽出検算・規則判定"):
                    self.assertIn(sname, wb_xml)

            # Also verify render_baqool_spec_pdf & export_baqool_spec_xlsx
            spec_pdf = str(Path(td) / "spec_out.pdf")
            spec_xlsx = str(Path(td) / "spec_out.xlsx")
            spec = {
                "project_name": "synthetic-spec",
                "rooms": [{"no": 1, "name": "給気室", "floor": "B", "at": [20, 20]}, {"no": 2, "name": "熱源室", "floor": "B", "at": [0, 20]}],
                "heat": {"exterior": {}, "pairs": [{"a": 1, "b": 2}]},
                "u_values": {"table": {"外壁": 0.132}},
                "overlay": {"arrows": [{"from_jww": [20, 20], "to_jww": [0, 20], "color": "green"}], "flows": []},
            }
            sim_res = {"outdoorTemp": -10, "passes": 8, "lastChange": 0.002, "heatingLoad": 1500.0, "rooms": [{"no": 1, "name": "給気室", "temp": 10.0}, {"no": 2, "name": "熱源室", "temp": 32.0, "heated": True, "load": 1500.0}], "openings": []}
            render_baqool_spec_pdf(spec, sim_res, spec_pdf)
            export_baqool_spec_xlsx(spec_xlsx, spec, sim_res)
            self.assertTrue(Path(spec_pdf).read_bytes().startswith(b"%PDF-"))
            self.assertTrue(Path(spec_xlsx).exists())



    def test_v2_strict_input_manifest_block_vs_preview_and_proof_pdf(self) -> None:
        ir = _sample_building_ir()
        with tempfile.TemporaryDirectory() as td:
            proof_p = str(Path(td) / "proof_blocked.pdf")
            pdf_p = str(Path(td) / "should_not_exist.pdf")
            blocked = run_plugin({
                "schema": "sen-plugin-request/1",
                "iteration": 1,
                "sourceFile": "/tmp/test_house.jww",
                "building": ir,
                "params": {"city": "東京", "proofPdfOut": proof_p, "pdfOut": pdf_p},
            })
            self.assertEqual(blocked["results"]["status"], "INPUT_INCOMPLETE")
            self.assertFalse(blocked["results"]["inputGate"]["passed"])
            self.assertIn("foundation_plan", blocked["results"]["inputGate"]["missingKeys"])
            self.assertTrue(any(d.get("code") == "INPUT_INCOMPLETE" for d in blocked["diagnostics"]))
            self.assertTrue(Path(proof_p).exists())
            self.assertFalse(Path(pdf_p).exists())

            # Preview bypasses gate cleanly with explicit watermark
            prev = run_plugin({
                "schema": "sen-plugin-request/1",
                "iteration": 1,
                "sourceFile": "/tmp/test_house.jww",
                "building": ir,
                "params": {"city": "東京", "preview": True, "proofPdfOut": proof_p},
            })
            self.assertEqual(prev["results"]["status"], "PREVIEW_ESTIMATED")
            self.assertTrue(prev["results"]["inputGate"]["watermark"])

    def test_v2_ykk_sash_db_and_foundation_ab_10pct_guard(self) -> None:
        from sen_sim.uvalue import calc_foundation_a_and_b, lookup_sash_spec

        s430 = lookup_sash_spec("QXV-07409", series="APW430")
        self.assertIsNotNone(s430)
        self.assertEqual(s430["u"], 1.03)
        s330 = lookup_sash_spec("QXV-16513", series="APW330")
        self.assertIsNotNone(s330)
        self.assertGreater(s330["u"], 1.15)
        self.assertIsNone(lookup_sash_spec("UNVERIFIED-12345"))

        # Exact reference test from U値計算.xlsx: 基礎B (+145.8% vs 基礎A) -> must auto-switch to B
        ab_b = calc_foundation_a_and_b(
            {"wall_mat": "EPS1号(セルボード)", "wall_m": 0.100, "floor_mat": "EPS1号(セルボード)", "floor_m": 0.100},
            outer_perimeter_m=39.13,
            center_area_m2=56.996125,
            floor_area_m2=92.13,
        )
        self.assertAlmostEqual(ab_b["foundationA"]["psiWMK"], 0.1868, places=3)
        self.assertAlmostEqual(ab_b["foundationB"]["klWMK"], 0.3224, places=4)
        self.assertEqual(ab_b["selectedMethod"], "B")
        self.assertTrue(ab_b["autoSwitchedToB"])

        # Case with no horizontal slab insulation where 基礎A & 基礎B stay close (<10% or forced A) -> select A when <10%
        ab_a = calc_foundation_a_and_b(
            {"wall_mat": "XPS3種", "wall_m": 0.050, "floor_mat": None, "floor_m": 0.0},
            outer_perimeter_m=30.0,
            center_area_m2=10.0,
            floor_area_m2=35.0,
        )
        if ab_a["diffPctBvsA"] < 10.0:
            self.assertEqual(ab_a["selectedMethod"], "A")
            self.assertFalse(ab_a["autoSwitchedToB"])

    def test_v2_chase_008_exterior_loss_and_heat_source_guidance(self) -> None:
        from sen_sim.baqool_solver import solve_house_spec

        base_spec = {
            "project_name": "chase-thermal-test",
            "conditions": {"outdoor_temp": -10.0, "heat_source_temp": 26.0, "internal_gains": {}, "grille_filter": False},
            "u_values": {"window_mode": "individual", "table": {"基礎": 0.3, "土台": 0.28, "外壁": 0.132, "階間": 0.0, "サッシュ": 1.05, "玄関ドア": 1.5, "外気床": 0.0, "天井": 0.14}},
            "levels": {"has_2f": True, "exhaust_tower_m": 6.0, "fl1_m": 0.545, "fl2_m": 3.35},
            "rooms": [
                {"no": 1, "name": "給気室", "floor": "B"},
                {"no": 2, "name": "熱源室", "floor": "B"},
                {"no": 3, "name": "LDK", "floor": "1F"},
                {"no": 4, "name": "主寝室", "floor": "2F"},
            ],
            "openings": {
                "supply": {"from": 1, "alpha_a": 0.0104},
                "exhaust": {"from": 4, "alpha_a": 0.0111},
                "supply_room_opening": {"from": 1, "to": 2, "width": 0.5, "height": 0.2, "ratio": 0.7},
                "floor_grilles": [{"from": 2, "to": 3, "type": "yv-15079", "count": 2}],
                "ducts": [{
                    "from": 2, "to": 4, "duct_code": "D60",
                    "fukashi_width_m": 1.50, "fukashi_depth_m": 0.060, "stud_count": 1,
                    "grille_type": "yv-15079", "loss_factor": 0.7, "chase_ua_wk": 0.0,
                }],
                "return_openings": [{"kind": "stair_risers", "from": 1, "to": 3, "width": 0.78, "height": 0.1, "opening_ratio": 0.5, "eff_ratio": 0.7, "heights_m": [0.68, 0.88, 1.08]}],
            },
            "heat": {
                "exterior": {
                    "1": {"foundation": [8.0, 1.0], "sill": [8.0, 0.145]},
                    "2": {"foundation": [16.0, 1.0], "sill": [16.0, 0.145]},
                    "3": {"wall": [24.0, 2.43], "windows": [{"tag": "W1", "code": "QHTP-25620", "area": 5.0}]},
                    "4": {"wall": [24.0, 2.43], "ceiling": [30.0, 1.0], "windows": [{"tag": "W2", "code": "QXV-07409", "area": 1.5}]},
                },
                "pairs": [
                    {"a": 1, "b": 2, "e": 4.0, "g": 0.5},
                    {"a": 1, "b": 3, "e": 4.0, "g": 1.0},
                    {"a": 2, "b": 3, "e": 26.0, "g": 1.0},
                    {"a": 3, "b": 4, "e": 30.0, "g": 1.0},
                ],
            },
        }
        res_adiab, meta_adiab = solve_house_spec(base_spec)
        # 1.50 * 0.06 - 0.045 * 0.06 * 1 = 0.09 - 0.0027 = 0.0873 >= 0.08 -> PASS
        self.assertTrue(meta_adiab["duct_audit"][0]["pass008"])
        self.assertAlmostEqual(meta_adiab["duct_audit"][0]["netAreaM2"], 0.0873, places=4)

        import copy
        ext_spec = copy.deepcopy(base_spec)
        ext_spec["openings"]["ducts"][0]["chase_ua_wk"] = 1.5
        res_ext, meta_ext = solve_house_spec(ext_spec)
        # Exterior chase heat-loss node removed to match original Excel (no extra node created)
        self.assertEqual(meta_ext["total_nodes"], meta_ext["rooms"])
        self.assertNotIn("chaseNode", meta_ext["duct_audit"][0])
        self.assertEqual(res_ext["rooms"][3]["temp"], res_adiab["rooms"][3]["temp"])

        # D60 x 0.91m -> 0.91*0.06 - 0.0027 = 0.0519 < 0.08 -> FAIL
        small_spec = copy.deepcopy(base_spec)
        small_spec["openings"]["ducts"][0]["fukashi_width_m"] = 0.91
        _, meta_small = solve_house_spec(small_spec)
        self.assertFalse(meta_small["duct_audit"][0]["pass008"])

        # Heat source guidance when 26C yields < 23C in Sapporo
        ir = _sample_building_ir()
        sap = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "札幌", "heatSourceTempC": 26.0, "preview": True},
        })
        h = sap["results"]["heating"]
        if h["habitableMinMacroC"] < 23.0:
            g = sap["results"]["heatSourceGuidance"]
            self.assertIsNotNone(g)
            self.assertGreater(g["requiredHeatSourceTempC"], 26.0)
            self.assertIn("6.0 kW", g["suggestedAcCapacity"])

    def test_baqool_practitioner_rules_no_entrance_grille_and_6kw_floor_ac(self) -> None:
        ir = _sample_building_ir()
        # Rename room 2F:room:2 to have storage label first + habitable label second
        ir["assembly"]["stories"][0]["rooms"][0]["names"] = ["収納", "LDK", "(備考)"]
        ir["assembly"]["stories"][1]["rooms"][1]["names"] = ["クローゼット", "主寝室"]
        resp = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "札幌", "heatSourceTempC": 26.0, "preview": True, "mode": "both"},
        })
        res = resp["results"]
        # 1. Room primary names pick habitable names over storage
        names = {r["name"] for r in res["heating"]["rooms"]}
        self.assertIn("LDK", names)
        self.assertIn("主寝室", names)
        # 2. Zero entrance/bath floor grilles in recommendations or spec
        rec_names = {r["roomName"] for r in res["recommendations"]["rooms"]}
        self.assertNotIn("玄関", rec_names)
        spec_grilles = res["heating"]["baqoolSpec"]["openings"]["floor_grilles"]
        allowed_codes = {"yv-7560", "yv-15079", "yv-150170"}
        for fg in spec_grilles:
            self.assertIn(fg["type"], allowed_codes)
        # 3. 2F return opening includes リタンガラリ600角 (1800cm2) + stair risers
        ret_ops = res["heating"]["baqoolSpec"]["openings"]["return_openings"]
        self.assertTrue(any(o.get("name") == "リタンガラリ600角" for o in ret_ops))
        # 4. Heat source guidance enforces 6.0 kW+ cold-region Mitsubishi baseline
        g = res["heatSourceGuidance"]
        if g is not None:
            self.assertIn("6.0 kW", g["suggestedAcCapacity"])

    def test_harsh_condition_extreme_cold_filter_clog_and_summer_aux_ac(self) -> None:
        import math
        ir = _sample_building_ir()
        # Harsh winter: -15.0C extreme cold + clogged filter (x0.47)
        harsh_w = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "旭川", "outdoorTempC": -15.0, "heatSourceTempC": 32.0, "grilleFilter": True, "preview": True, "mode": "heating"},
        })
        wh = harsh_w["results"]["heating"]
        self.assertGreater(wh["totalLoadW"], 0.0)
        self.assertTrue(math.isfinite(wh["habitableMinMacroC"]))
        for r in wh["rooms"]:
            self.assertAlmostEqual(r["conservationResidualW"], 0.0, places=5)
        # Peak summer +35.0C: 2F-only vs 2F + 1F aux 2.0kW cooling
        cool_only = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "東京", "summerOutdoorTempC": 35.0, "preview": True, "mode": "cooling", "auxCooling1FW": 0.0},
        })["results"]["cooling"]
        cool_aux = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "東京", "summerOutdoorTempC": 35.0, "preview": True, "mode": "cooling", "auxCooling1FW": 2000.0},
        })["results"]["cooling"]
        ldk_only = next(r for r in cool_only["rooms"] if r["name"] == "LDK")
        ldk_aux = next(r for r in cool_aux["rooms"] if r["name"] == "LDK")
        self.assertLess(ldk_aux["macroTempC"], ldk_only["macroTempC"])

    def test_large_ldk_split_corner_room_and_genkan_subpolygons(self) -> None:
        # 1. L-shaped 41.6 m² LDK splits into compact zones with 4-strip doorless open boundaries
        ir_l = {
            "schema": "sen-building-ir/1",
            "fileName": "l_shape_test.jww",
            "texts": [
                {"text": "キッチンパネル範囲", "at": [4500.0, 6200.0], "sourceFile": "l_shape_test.jww"},
                {"text": "食品庫", "at": [1500.0, 6000.0], "sourceFile": "l_shape_test.jww"},
                {"text": "CH=3000", "at": [6800.0, 1400.0], "sourceFile": "l_shape_test.jww"},
            ],
            "assembly": {
                "stories": [{
                    "id": "1F",
                    "kind": "floor",
                    "elevationFlMm": 500.0,
                    "ceilingHeightMm": 2400.0,
                    "bbox": [0.0, 0.0, 9000.0, 7200.0],
                    "sourceFile": "l_shape_test.jww",
                    "registration": {"offset": [0.0, 0.0], "method": "datum"},
                    "walls": [],
                    "rooms": [
                        {
                            "ref": "1F:room:1",
                            "names": ["玄関", "ホール"],
                            "zoneKind": "non-habitable",
                            "areaM2": 4.3,
                            "bbox": [0.0, 2200.0, 1600.0, 5200.0],
                            "polygon": [[0.0, 2200.0], [1600.0, 2200.0], [1600.0, 5200.0], [0.0, 5200.0]],
                        },
                        {
                            "ref": "1F:room:2",
                            "names": ["土間収納"],
                            "zoneKind": "non-habitable",
                            "areaM2": 0.9,
                            "bbox": [1600.0, 2200.0, 2800.0, 3000.0],
                            "polygon": [[1600.0, 2200.0], [2800.0, 2200.0], [2800.0, 3000.0], [1600.0, 3000.0]],
                        },
                        {
                            "ref": "1F:room:3",
                            "names": ["LDK", "食品庫"],
                            "zoneKind": "habitable",
                            "areaM2": 41.6,
                            "bbox": [0.0, 0.0, 9000.0, 7200.0],
                            "polygon": [
                                [0.0, 3600.0], [5000.0, 3600.0], [5000.0, 0.0],
                                [9000.0, 0.0], [9000.0, 7200.0], [0.0, 7200.0],
                            ],
                        },
                    ],
                }],
            },
        }
        uv = compute_envelope(ir_l, {"city": "札幌"})
        m = extract_building_model(ir_l, uv)
        gk = next(r for r in m.rooms if r.name == "玄関")
        hl = next(r for r in m.rooms if r.name == "ホール")
        self.assertEqual(gk.polygon_mm, [])
        self.assertGreaterEqual(len(gk.sub_polygons_mm), 2)
        self.assertIn(hl.ref, gk.virtual_open_peers)
        hab_ldk = [r for r in m.rooms if r.zone_kind == "habitable"]
        self.assertGreaterEqual(len(hab_ldk), 2)
        self.assertLessEqual(max(r.area_m2 for r in hab_ldk), 26.5)
        self.assertAlmostEqual(sum(r.area_m2 for r in hab_ldk), 41.6, delta=0.2)
        self.assertTrue(all(r.virtual_open_peers for r in hab_ldk))

        from sen_sim.model_builder import build_baqool_spec_from_ir
        spec, _ = build_baqool_spec_from_ir(ir_l, uv, m)
        dbounds = spec["openings"]["doorless_boundaries"]
        self.assertTrue(dbounds)
        self.assertTrue(all(db["strips"] == 4 and db["ratio"] == 0.8 for db in dbounds))

        # 2. Corner room merged with LDK splits cleanly while ignoring parenthetical note
        ir_c = {
            "schema": "sen-building-ir/1",
            "fileName": "corner_test.jww",
            "texts": [
                {"text": "LDK", "at": [2500.0, 3800.0], "sourceFile": "corner_test.jww"},
                {"text": "キッチンパネル範囲", "at": [6800.0, 5200.0], "sourceFile": "corner_test.jww"},
                {"text": "洋室A", "at": [5800.0, 1800.0], "sourceFile": "corner_test.jww"},
                {"text": "(寝室として使用しない)", "at": [5800.0, 1500.0], "sourceFile": "corner_test.jww"},
            ],
            "assembly": {
                "stories": [{
                    "id": "1F",
                    "kind": "floor",
                    "elevationFlMm": 500.0,
                    "ceilingHeightMm": 2400.0,
                    "bbox": [0.0, 0.0, 7200.0, 7200.0],
                    "sourceFile": "corner_test.jww",
                    "registration": {"offset": [0.0, 0.0], "method": "datum"},
                    "walls": [],
                    "rooms": [{
                        "ref": "1F:room:1",
                        "names": ["L・D・K", "洋室A", "(寝室として使用しない)"],
                        "zoneKind": "habitable",
                        "areaM2": 41.2,
                        "bbox": [0.0, 0.0, 7200.0, 7200.0],
                        "polygon": [
                            [0.0, 0.0], [4500.0, 0.0], [4500.0, 3600.0], [4600.0, 3600.0],
                            [4600.0, 900.0], [7200.0, 900.0], [7200.0, 7200.0], [0.0, 7200.0],
                        ],
                    }],
                }],
            },
        }
        m_c = extract_building_model(ir_c, compute_envelope(ir_c, {"city": "札幌"}))
        y_rooms = [r for r in m_c.rooms if r.name == "洋室A"]
        self.assertEqual(len(y_rooms), 1)
        self.assertLess(y_rooms[0].area_m2, 10.5)
        self.assertGreater(y_rooms[0].area_m2, 4.5)
        self.assertTrue(all(r.virtual_open_peers for r in m_c.rooms))

    def test_block_zuke_topology_and_isoperimetric_guard(self) -> None:
        from sen_sim.model_builder import build_baqool_spec_from_ir
        from sen_sim.physics import extract_building_model
        from sen_sim.uvalue import compute_envelope

        # Two-story house with truncated CAD foundation perimeter (8.8m for 50m2!),
        # fragmented 6-bay crawlspace, 4.3m2 closet, and enclosed 2.0m2 2F 書斎.
        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "bz_regression.jww",
            "texts": [],
            "assembly": {
                "envelope": {
                    "totalConditionedFloorAreaM2": 100.0,
                    "totalConditionedVolumeM3": 240.0,
                    "foundationAreaM2": 50.0,
                    "upperRoofAreaM2": 50.0,
                    "lowerRoofAreaM2": 0.0,
                    "overhangFloorAreaM2": 0.0,
                    "exteriorWallsByOrientation": {
                        "S": {"netWallAreaM2": 22.0, "openingAreaM2": 6.0, "lengthMm": 8000.0},
                        "N": {"netWallAreaM2": 24.0, "openingAreaM2": 4.0, "lengthMm": 8000.0},
                        "E": {"netWallAreaM2": 18.0, "openingAreaM2": 3.0, "lengthMm": 6250.0},
                        "W": {"netWallAreaM2": 18.0, "openingAreaM2": 3.0, "lengthMm": 6250.0},
                    },
                },
                "foundation": {
                    "outerPerimeterM": 8.84,  # Truncated single-edge extraction (impossible for 50m2)
                    "zones": [
                        {"no": 1, "name": "床下1", "role": "heat_source", "bbox": [0, 0, 3600, 3000], "areaM2": 10.8, "outerPerimeterM": 3.0},
                        {"no": 2, "name": "床下2", "role": "crawlspace", "bbox": [3600, 0, 4800, 3000], "areaM2": 2.4, "outerPerimeterM": 1.2},
                        {"no": 3, "name": "床下3", "role": "crawlspace", "bbox": [4800, 0, 6200, 3000], "areaM2": 2.8, "outerPerimeterM": 1.4},
                        {"no": 4, "name": "床下4", "role": "crawlspace", "bbox": [6200, 0, 8000, 3000], "areaM2": 5.4, "outerPerimeterM": 3.2},
                        {"no": 5, "name": "床下5", "role": "crawlspace", "bbox": [0, 3000, 4000, 6250], "areaM2": 13.0, "outerPerimeterM": 4.0},
                        {"no": 6, "name": "床下6", "role": "crawlspace", "bbox": [4000, 3000, 8000, 6250], "areaM2": 13.0, "outerPerimeterM": 4.0},
                    ],
                    "openings": [
                        {"fromZone": 1, "toZone": 2, "netWidthMm": 760},
                        {"fromZone": 2, "toZone": 3, "netWidthMm": 760},
                        {"fromZone": 3, "toZone": 4, "netWidthMm": 760},
                        {"fromZone": 1, "toZone": 5, "netWidthMm": 760},
                        {"fromZone": 5, "toZone": 6, "netWidthMm": 760},
                    ],
                },
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 545.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 8000.0, 6250.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "walls": [],
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 26.0, "bbox": [0.0, 0.0, 4500.0, 6250.0]},
                            {"ref": "1F:room:2", "names": ["洋室A"], "zoneKind": "habitable", "areaM2": 12.0, "bbox": [4500.0, 0.0, 8000.0, 3400.0]},
                            {"ref": "1F:room:3", "names": ["ホール"], "zoneKind": "non-habitable", "areaM2": 12.0, "bbox": [4500.0, 3400.0, 8000.0, 6250.0]},
                        ],
                    },
                    {
                        "id": "2F",
                        "kind": "floor",
                        "elevationFlMm": 3475.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 8000.0, 6250.0],
                        "sourceFile": "2f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "walls": [],
                        "rooms": [
                            {"ref": "2F:room:1", "names": ["主寝室"], "zoneKind": "habitable", "areaM2": 16.0, "bbox": [0.0, 0.0, 4000.0, 4000.0]},
                            {"ref": "2F:room:2", "names": ["クローゼット"], "zoneKind": "non-habitable", "areaM2": 4.3, "bbox": [0.0, 4000.0, 4000.0, 5100.0]},
                            {"ref": "2F:room:3", "names": ["書斎"], "zoneKind": "habitable", "areaM2": 2.0, "bbox": [4000.0, 0.0, 5400.0, 1500.0]},
                            {"ref": "2F:room:4", "names": ["洋室B"], "zoneKind": "habitable", "areaM2": 12.0, "bbox": [5400.0, 0.0, 8000.0, 4600.0]},
                            {"ref": "2F:room:5", "names": ["ホール"], "zoneKind": "non-habitable", "areaM2": 8.0, "bbox": [4000.0, 1500.0, 5400.0, 6250.0]},
                        ],
                    },
                ],
            },
        }
        uv = compute_envelope(ir, {"city": "札幌"})
        # 1. Isoperimetric perimeter guard prevents psi_b_eff blowup (>0.75) from truncated 8.84m perimeter
        self.assertGreaterEqual(uv["foundationComparison"]["outerPerimeterM"], 28.0)
        self.assertLess(uv["foundationComparison"]["selectedPsiWMK"], 0.65)

        m = extract_building_model(ir, uv)
        # 2. 4.3m2 クローゼット absorbed into adjacent 2F bedroom (no detached frozen closet block)
        self.assertFalse(any(r.name == "クローゼット" for r in m.rooms))

        spec, _ = build_baqool_spec_from_ir(ir, uv, m, {"outdoorTempC": -5.0, "heatSourceTempC": 26.0})
        rooms_by_no = {int(r["no"]): r for r in spec["rooms"]}
        pairs = spec["heat"]["pairs"]
        f12_cnt = sum(1 for p in pairs if {rooms_by_no[p["a"]]["floor"], rooms_by_no[p["b"]]["floor"]} == {"1F", "2F"})
        bb_cnt = sum(1 for p in pairs if rooms_by_no[p["a"]]["floor"] == "B" and rooms_by_no[p["b"]]["floor"] == "B")
        # 3. Inter-story 1F<->2F and crawlspace B<->B thermal pairs are generated
        self.assertGreaterEqual(f12_cnt, 3)
        self.assertGreaterEqual(bb_cnt, 3)
        # 4. Crawlspace consolidated cleanly (<= 5 blocks for 50m2 footprint) with standard 布基礎 jintsuko (>= 0.60m)
        b_cnt = sum(1 for r in spec["rooms"] if r["floor"] == "B")
        self.assertLessEqual(b_cnt, 5)
        self.assertTrue(all(float(f["width"]) >= 0.60 for f in spec["openings"]["foundation"]))
        # 5. Enclosed 2F 2.0m2 書斎 receives its own vertical chase duct
        duct_names = {d.get("room_name") for d in spec["openings"]["ducts"]}
        self.assertIn("書斎", duct_names)

    def test_hashira_centerline_grid_zoning_excludes_only_genkan(self) -> None:
        from sen_sim.model_builder import build_baqool_spec_from_ir
        from sen_sim.physics import extract_building_model
        from sen_sim.uvalue import compute_envelope

        # Synthetic 910mm-module column grid (7280 x 5460 mm = 39.75 m2) with 玄関, 浴室, 脱衣室, LDK
        cols_1f = [
            {"at": [float(x), float(y)], "widthMm": 105, "depthMm": 105, "isThrough": True}
            for x in (0, 1820, 3640, 5460, 7280)
            for y in (0, 1820, 3640, 5460)
        ]
        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "hashira_test.jww",
            "texts": [
                {"text": "床下エアコン位置", "at": [6200.0, 2700.0], "sourceFile": "1f.jww"},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 545.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 7280.0, 5460.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols_1f,
                        "walls": [],
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["玄関"], "zoneKind": "non-habitable", "areaM2": 3.0, "bbox": [65.0, 65.0, 1755.0, 1755.0]},
                            {"ref": "1F:room:2", "names": ["浴室"], "zoneKind": "bath", "areaM2": 3.0, "bbox": [65.0, 1885.0, 1755.0, 3575.0]},
                            {"ref": "1F:room:3", "names": ["脱衣室"], "zoneKind": "non-habitable", "areaM2": 3.0, "bbox": [65.0, 3705.0, 1755.0, 5395.0]},
                            {"ref": "1F:room:4", "names": ["ホール"], "zoneKind": "non-habitable", "areaM2": 9.0, "bbox": [1885.0, 65.0, 3575.0, 5395.0]},
                            {"ref": "1F:room:5", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 18.5, "bbox": [3705.0, 65.0, 7215.0, 5395.0]},
                        ],
                    }
                ]
            },
        }
        uv = compute_envelope(ir, {"city": "北広島"})
        self.assertEqual(uv["city"], "北広島")
        self.assertEqual(uv["region"], 2)
        m = extract_building_model(ir, uv)
        spec, audit = build_baqool_spec_from_ir(ir, uv, m, {"outdoorTempC": -5.0, "heatSourceTempC": 26.0})
        self.assertEqual(audit["foundationAudit"]["source"], "hashira_centerline_grid")
        # 1F grid area matches full 7.28 x 5.46 = 39.75 m2 (0mm wall gap!)
        self.assertAlmostEqual(audit["hashiraGrid"]["total1FM2"], 39.75, delta=0.2)
        # 浴室・脱衣室 merged cleanly into 1 wet-zone block and MUST be covered by crawlspace B<->1F pairs; only 玄関 excluded
        r_by_no = {r["no"]: r for r in spec["rooms"]}
        bath_no = next(r["no"] for r in spec["rooms"] if "浴室" in r["name"])
        self.assertEqual(r_by_no[bath_no]["name"], "浴室・脱衣室")
        b_pairs_bath = [p for p in spec["heat"]["pairs"] if bath_no in (p["a"], p["b"]) and "B" in (r_by_no[p["a"]]["floor"], r_by_no[p["b"]]["floor"])]
        self.assertTrue(b_pairs_bath, "浴室・脱衣室 must sit over crawlspace (only 玄関 土間 is excluded)")
        self.assertTrue(audit["excludedGenkanPolys"])

    def test_hashira_fills_enclosed_ecocute_alcove_as_single_rectangle(self) -> None:
        from sen_sim.model_builder import build_baqool_spec_from_ir
        from sen_sim.physics import extract_building_model
        from sen_sim.uvalue import compute_envelope

        # 7280 x 5460 mm footprint with a 455mm half-module line through an unlabelled 910x1820mm エコキュート bay
        # along the north exterior column wall between 脱衣室 (x=0..1820) and LDK (x=2730..7280), above ホール (y=0..3640).
        # Also include an exterior SW porch cutout (x=0..1820, y=0..1820) with NO interior rooms left/below it — must stay excluded!
        cols_1f = [
            {"at": [float(x), float(y)], "widthMm": 105, "depthMm": 105, "isThrough": True}
            for x in (0, 1820, 2275, 2730, 4550, 7280)
            for y in (1820, 3640, 5460)
        ] + [
            {"at": [float(x), 0.0], "widthMm": 105, "depthMm": 105, "isThrough": True}
            for x in (1820, 2730, 4550, 7280)
        ]
        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "ecocute_alcove_test.jww",
            "texts": [
                {"text": "床下エアコン位置", "at": [6200.0, 2700.0], "sourceFile": "1f.jww"},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 545.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 7280.0, 5460.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols_1f,
                        "walls": [],
                        "rooms": [
                            {"ref": "1F:room:0", "names": ["ポーチ"], "zoneKind": "exterior", "areaM2": 3.3, "bbox": [65.0, 65.0, 1755.0, 1755.0]},
                            {"ref": "1F:room:1", "names": ["浴室"], "zoneKind": "bath", "areaM2": 3.0, "bbox": [65.0, 1885.0, 1755.0, 3575.0]},
                            {"ref": "1F:room:2", "names": ["脱衣室"], "zoneKind": "non-habitable", "areaM2": 3.0, "bbox": [65.0, 3705.0, 1755.0, 5395.0]},
                            {"ref": "1F:room:3", "names": ["玄関", "ホール"], "zoneKind": "non-habitable", "areaM2": 3.0, "bbox": [1885.0, 65.0, 2665.0, 3575.0]},
                            {"ref": "1F:room:4", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 24.5, "bbox": [2795.0, 65.0, 7215.0, 5395.0]},
                        ],
                    }
                ]
            },
        }
        uv = compute_envelope(ir, {"city": "北広島"})
        m = extract_building_model(ir, uv)
        spec, audit = build_baqool_spec_from_ir(ir, uv, m, {"outdoorTempC": -5.0, "heatSourceTempC": 26.0})
        # Total conditioned 1F = 7.28*5.46 (39.75) - 1.82*1.82 SW porch (3.31) = 36.44 m2 (including full 1.66 m2 エコキュート bay!)
        self.assertAlmostEqual(audit["hashiraGrid"]["total1FM2"], 36.44, delta=0.25)
        # Entire エコキュート bay (910x1820 = 1.66 m2) absorbed cleanly as 1 piece into 浴室・脱衣室 (6.62 + 1.66 = 8.28 m2)
        bath = next(r for r in spec["rooms"] if r["floor"] == "1F" and "浴室" in r["name"])
        self.assertAlmostEqual(float(bath["area_m2"]), 8.28, delta=0.25)
        # ① 給気室 is never starved to a 455mm half-module slice (< 0.70 m2)
        sup = next(r for r in spec["rooms"] if r["floor"] == "B" and "給気" in r["name"])
        self.assertGreaterEqual(float(sup["area_m2"]), 0.70)

    def test_unified_ldk_nuno_compartments_and_independent_supply_chamber(self) -> None:
        from sen_sim.model_builder import build_baqool_spec_from_ir
        from sen_sim.physics import extract_building_model
        from sen_sim.uvalue import compute_envelope

        # Realistic 布基礎 1F plan (9100 x 7280 mm = 66.25 m2) with:
        # - Regular open LDK (~34 m2) + half-width katakana ﾗﾝﾄﾞﾘｰｽﾍﾟｰｽ trapped inside LDK polygon
        # - Real 布基礎 zones (small 1.6-3.3 m2 north boxes + east AC bay bounded by a solid 布基礎 stem wall)
        cols_1f = [
            {"at": [float(x), float(y)], "widthMm": 105, "depthMm": 105, "isThrough": True}
            for x in (0, 1820, 3640, 4550, 5460, 7280, 9100)
            for y in (0, 1820, 3640, 4550, 5460, 7280)
        ]
        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "nuno_blocks_test.jww",
            "texts": [
                {"text": "床下暖房用AC", "at": [8900.0, 2730.0], "sourceFile": "1f.jww"},
                {"text": "ﾗﾝﾄﾞﾘｰｽﾍﾟｰｽ", "at": [4550.0, 6370.0], "sourceFile": "1f.jww"},
                {"text": "LDK", "at": [7000.0, 2730.0], "sourceFile": "1f.jww"},
            ],
            "assembly": {
                "foundation": {
                    "method": "nuno",
                    "outerPerimeterM": 32.76,
                    "zones": [
                        {"no": 1, "name": "浴室下", "role": "crawlspace", "areaM2": 3.3, "bbox": [75, 5535, 1745, 7205]},
                        {"no": 2, "name": "脱衣下", "role": "crawlspace", "areaM2": 3.3, "bbox": [1895, 5535, 3565, 7205]},
                        {"no": 3, "name": "ランドリー下", "role": "crawlspace", "areaM2": 3.3, "bbox": [3715, 5535, 5385, 7205]},
                        {"no": 4, "name": "パントリー下", "role": "crawlspace", "areaM2": 6.6, "bbox": [5535, 5535, 9025, 7205]},
                        {"no": 5, "name": "階段廊下下", "role": "crawlspace", "areaM2": 6.6, "bbox": [1895, 3715, 5385, 5385]},
                        {"no": 6, "name": "LDK西下", "role": "crawlspace", "areaM2": 13.2, "bbox": [1895, 75, 5385, 3565]},
                        {"no": 7, "name": "LDK東下", "role": "crawlspace", "areaM2": 19.8, "bbox": [5535, 75, 9025, 5385]},
                    ],
                    "openings": [],
                },
                "stories": [
                    {
                        "id": "FND",
                        "kind": "foundation",
                        "elevationFlMm": 0.0,
                        "bbox": [0.0, 0.0, 9100.0, 7280.0],
                        "sourceFile": "fnd.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "same-file-origin"},
                    },
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 545.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 9100.0, 7280.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols_1f,
                        "walls": [],
                        "stairs": [{"bbox": [3640.0, 3640.0, 5460.0, 5460.0], "steps": 14, "widthMm": 800.0}],
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["玄関"], "zoneKind": "non-habitable", "areaM2": 6.6, "bbox": [65.0, 65.0, 1755.0, 3575.0]},
                            {"ref": "1F:room:2", "names": ["ホール"], "zoneKind": "non-habitable", "areaM2": 6.6, "bbox": [65.0, 3705.0, 3575.0, 5395.0]},
                            {"ref": "1F:room:3", "names": ["浴室"], "zoneKind": "bath", "areaM2": 3.3, "bbox": [65.0, 5525.0, 1755.0, 7215.0]},
                            {"ref": "1F:room:4", "names": ["脱衣室"], "zoneKind": "non-habitable", "areaM2": 3.3, "bbox": [1885.0, 5525.0, 3575.0, 7215.0]},
                            {
                                "ref": "1F:room:5",
                                "names": ["ランドリースペース", "L・D・K"],
                                "zoneKind": "habitable",
                                "areaM2": 39.0,
                                "bbox": [1885.0, 65.0, 9035.0, 7215.0],
                                "polygon": [
                                    [1885.0, 65.0], [9035.0, 65.0], [9035.0, 7215.0],
                                    [3705.0, 7215.0], [3705.0, 5460.0], [5460.0, 5460.0],
                                    [5460.0, 3640.0], [1885.0, 3640.0],
                                ],
                            },
                        ],
                    },
                ],
            },
        }
        uv = compute_envelope(ir, {"city": "北広島"})
        m = extract_building_model(ir, uv)
        spec, audit = build_baqool_spec_from_ir(ir, uv, m, {"outdoorTempC": -5.0, "heatSourceTempC": 26.0})
        f1_names = [r["name"] for r in spec["rooms"] if r["floor"] == "1F"]
        # 1. Open LDK stays unified as ONE `LDK` block (never chopped into リビング/ダイニング/キッチン!)
        self.assertIn("LDK", f1_names)
        self.assertNotIn("ダイニング", f1_names)
        self.assertIn("ランドリースペース", f1_names)
        # 2. Real 布基礎 compartments from 07.基礎伏図 are obeyed 1-to-1:
        #    NEVER invent fake cuts inside the open 19.87m2 east AC bay or 13.25m2 west LDK bay!
        b_rooms = [r for r in spec["rooms"] if r["floor"] == "B"]
        self.assertIn(len(b_rooms), (8, 9))
        hs = next(r for r in b_rooms if r["no"] == 2)
        self.assertAlmostEqual(float(hs["area_m2"]), 19.87, delta=0.4)
        self.assertTrue(any(abs(float(r["area_m2"]) - 13.25) <= 0.4 for r in b_rooms if r["no"] >= 3))
        # 3. ① 給気室 is an independent block (0.72..2.4 m2) discharging directly to ② 熱源室
        sup = next(r for r in b_rooms if r["no"] == 1)
        self.assertGreaterEqual(float(sup["area_m2"]), 0.72)
        self.assertLessEqual(float(sup["area_m2"]), 2.40)

    def test_upper_cooling_ac_detection_model_decode_and_blow_clearance(self) -> None:
        from sen_sim.physics import extract_building_model, solve_scenario
        from sen_sim.upper_ac import detect_upper_cooling_acs
        from sen_sim.uvalue import compute_envelope

        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "upper_ac_test.jww",
            "texts": [
                {"text": "床下暖房用AC", "at": [6500.0, 2700.0], "sourceFile": "1f.jww"},
                {"text": "冷房サブAC", "at": [6900.0, 1200.0], "sourceFile": "1f.jww"},
                {"text": "冷房メインAC", "at": [2730.0, 5200.0], "sourceFile": "2f.jww"},
                {"text": "エアコンCS-K285D-W", "at": [1000.0, -3000.0], "sourceFile": "04.平面図凡例.jww"},
                {"text": "床下エアコンMSZ-NXV4026S-W", "at": [1000.0, -3300.0], "sourceFile": "04.平面図凡例.jww"},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 545.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 7280.0, 5460.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "walls": [
                            {"a": [0.0, 0.0], "b": [7280.0, 0.0]},
                            {"a": [7280.0, 0.0], "b": [7280.0, 5460.0]},
                            {"a": [0.0, 5460.0], "b": [7280.0, 5460.0]},
                            {"a": [0.0, 0.0], "b": [0.0, 5460.0]},
                        ],
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 28.0, "bbox": [1820.0, 0.0, 7280.0, 5460.0]},
                            {"ref": "1F:room:2", "names": ["玄関", "ホール"], "zoneKind": "non-habitable", "areaM2": 9.5, "bbox": [0.0, 0.0, 1820.0, 5460.0]},
                        ],
                    },
                    {
                        "id": "2F",
                        "kind": "floor",
                        "elevationFlMm": 3475.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 7280.0, 5460.0],
                        "sourceFile": "2f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "walls": [
                            {"a": [0.0, 5460.0], "b": [7280.0, 5460.0]},
                            {"a": [0.0, 0.0], "b": [7280.0, 0.0]},
                            {"a": [0.0, 0.0], "b": [0.0, 5460.0]},
                            {"a": [7280.0, 0.0], "b": [7280.0, 5460.0]},
                        ],
                        "rooms": [
                            {"ref": "2F:room:1", "names": ["階段", "ホール"], "zoneKind": "stair", "areaM2": 8.0, "bbox": [1820.0, 2730.0, 3640.0, 5460.0]},
                            {"ref": "2F:room:2", "names": ["主寝室"], "zoneKind": "habitable", "areaM2": 14.0, "bbox": [3640.0, 0.0, 7280.0, 5460.0]},
                            {"ref": "2F:room:3", "names": ["洋室A"], "zoneKind": "habitable", "areaM2": 10.0, "bbox": [0.0, 0.0, 3640.0, 2730.0]},
                        ],
                    },
                ]
            },
        }
        uv = compute_envelope(ir, {"city": "札幌"})
        m = extract_building_model(ir, uv)
        res = detect_upper_cooling_acs(ir, m, uv)
        self.assertEqual(res["detectedCount"], 2)
        self.assertEqual(res["modelCode"], "CS-K285D-W")
        self.assertAlmostEqual(res["ratedCoolingKw"], 2.8, delta=0.05)
        m_ac = res["mainCoolingAc"]
        a_ac = res["auxCoolingAc1F"]
        self.assertTrue(m_ac["detected"])
        self.assertEqual(m_ac["story"], "2F")
        self.assertEqual(m_ac["roomRef"], "2F:room:1")
        self.assertEqual(m_ac["wallSide"], "N")
        self.assertEqual(m_ac["blowDir"], "S")
        self.assertTrue(m_ac["blowClearanceOk"])
        self.assertEqual(m_ac["placementGrade"], "optimal_stair_hall")
        self.assertTrue(a_ac["detected"])
        self.assertEqual(a_ac["story"], "1F")
        self.assertEqual(a_ac["roomRef"], "1F:room:1")
        # Verify summer cooling solver uses detected 2F main + 1F aux AC cleanly
        cool_no_aux = solve_scenario(m, "cooling", {}, {"coolingMainRoomRef": m_ac["roomRef"], "coolingCapacityW": 3400.0})
        cool_with_aux = solve_scenario(
            m, "cooling", {},
            {"coolingMainRoomRef": m_ac["roomRef"], "coolingCapacityW": 3400.0, "coolingAux1FRoomRef": a_ac["roomRef"], "auxCooling1FW": 2200.0},
        )
        ldk_no = next(r for r in cool_no_aux["rooms"] if r["ref"] == "1F:room:1")
        ldk_wi = next(r for r in cool_with_aux["rooms"] if r["ref"] == "1F:room:1")
        self.assertLessEqual(ldk_wi["macroTempC"], ldk_no["macroTempC"])

    def test_preliminary_deadzone_detector_and_ac_placement_advisor(self) -> None:
        # 2-story house where 2F 書斎 sits exclusively over 1F 玄関・土間 (no crawlspace / ふかし壁 path)
        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "prelim_deadzone_test.jww",
            "texts": [
                {"text": "コンフォート", "at": [100.0, 100.0], "sourceFile": "prelim_deadzone_test.jww"},
                {"text": "QHTP-25620", "at": [4500.0, 200.0], "sourceFile": "prelim_deadzone_test.jww"},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 545.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 9100.0, 6370.0],
                        "sourceFile": "prelim_deadzone_test.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "walls": [],
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["玄関"], "zoneKind": "non-habitable", "areaM2": 5.8, "bbox": [0.0, 0.0, 2275.0, 2730.0]},
                            {"ref": "1F:room:2", "names": ["土間収納"], "zoneKind": "non-habitable", "areaM2": 3.3, "bbox": [0.0, 2730.0, 1820.0, 4550.0]},
                            {"ref": "1F:room:3", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 33.5, "bbox": [2275.0, 0.0, 9100.0, 6370.0]},
                        ],
                    },
                    {
                        "id": "2F",
                        "kind": "floor",
                        "elevationFlMm": 3475.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [20000.0, 0.0, 29100.0, 6370.0],
                        "sourceFile": "prelim_deadzone_test.jww",
                        "registration": {"offset": [-20000.0, 0.0], "method": "grid-labels"},
                        "walls": [],
                        "rooms": [
                            {"ref": "2F:room:1", "names": ["書斎"], "zoneKind": "habitable", "areaM2": 4.9, "bbox": [0.0, 0.0, 1820.0, 2730.0]},
                            {"ref": "2F:room:2", "names": ["ホール"], "zoneKind": "stair", "areaM2": 7.5, "bbox": [2275.0, 3640.0, 5005.0, 6370.0]},
                            {"ref": "2F:room:3", "names": ["主寝室"], "zoneKind": "habitable", "areaM2": 15.0, "bbox": [5005.0, 0.0, 9100.0, 6370.0]},
                        ],
                    },
                ]
            },
        }
        resp = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "sourceFile": "/tmp/prelim_deadzone_test.jww",
            "building": ir,
            "params": {"preliminary": True, "mode": "both", "outdoorTempC": -5.0, "heatSourceTempC": 26.0},
        })
        res = resp["results"]
        self.assertEqual(res["status"], "PREVIEW_ESTIMATED")
        # Auto-inferred Sapporo (Region 2) from "コンフォート" cue
        self.assertEqual(res["uvalue"]["city"], "札幌")
        adv = res["placementAdvisor"]
        excl_names = [e["roomName"] for e in adv["deadZones"]["excluded2FRooms"]]
        self.assertIn("書斎", excl_names)
        tl_study = next(t for t in adv["roomTrafficLights"] if t["roomName"] == "書斎")
        self.assertEqual(tl_study["trafficLight"], "red")
        self.assertTrue(tl_study["baqoolExcludedRisk"])
        # Underfloor AC ranking & 1F auxiliary cooling verdict (>28m2 LDK)
        self.assertIsNotNone(adv["underfloorAcPlacement"]["recommended"])
        self.assertGreaterEqual(len(adv["underfloorAcPlacement"]["candidates"]), 2)
        self.assertTrue(adv["coolingAcPlacement"]["aux1FCoolingVerdict"]["needed"])

    def test_block_zuke_auditor_7_invariants_and_self_healing(self) -> None:
        from sen_sim.block_zuke_auditor import audit_block_zuke
        from sen_sim.cli_plugin import run_plugin

        cols = [
            {"at": [float(x), float(y)], "widthMm": 105, "depthMm": 105, "isThrough": True}
            for x in (0, 1820, 3640, 5460, 7280, 9100)
            for y in (0, 1820, 3640, 5460)
        ]
        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "auditor_self_heal_test.jww",
            "texts": [
                {"text": "床下エアコン位置", "at": [6400.0, 900.0], "sourceFile": "1f.jww"},
                {"text": "ポーチ", "at": [900.0, 900.0], "sourceFile": "1f.jww"},
                {"text": "LDK", "at": [6000.0, 2700.0], "sourceFile": "1f.jww"},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 545.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 9100.0, 5460.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols,
                        "stairs": [{"steps": 14, "pitchMm": 210.0, "widthMm": 910.0, "bbox": [3705.0, 3705.0, 5395.0, 5395.0]}],
                        "walls": [
                            {"a": [1820.0, 0.0], "b": [1820.0, 1820.0], "exterior": True},
                            {"a": [0.0, 1820.0], "b": [1820.0, 1820.0], "exterior": True},
                        ],
                        "rooms": [
                            {"ref": "1F:room:0", "names": ["ポーチ"], "zoneKind": "exterior", "areaM2": 3.31, "bbox": [65.0, 65.0, 1755.0, 1755.0]},
                            {"ref": "1F:room:1", "names": ["浴室"], "zoneKind": "bath", "areaM2": 3.31, "bbox": [65.0, 1885.0, 1755.0, 3575.0]},
                            {"ref": "1F:room:2", "names": ["脱衣室"], "zoneKind": "non-habitable", "areaM2": 3.31, "bbox": [65.0, 3705.0, 1755.0, 5395.0]},
                            {"ref": "1F:room:3", "names": ["玄関", "ホール"], "zoneKind": "non-habitable", "areaM2": 6.62, "bbox": [1885.0, 65.0, 3575.0, 3575.0]},
                            {"ref": "1F:room:4", "names": ["トイレ"], "zoneKind": "non-habitable", "areaM2": 1.66, "bbox": [1885.0, 3705.0, 3575.0, 4490.0]},
                            {"ref": "1F:room:5", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 29.8, "bbox": [3705.0, 65.0, 9035.0, 5395.0]},
                        ],
                    },
                    {
                        "id": "2F",
                        "kind": "floor",
                        "elevationFlMm": 3475.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [1820.0, 0.0, 9100.0, 5460.0],
                        "sourceFile": "2f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": [c for c in cols if c["at"][0] >= 1820.0],
                        "walls": [],
                        "rooms": [
                            {"ref": "2F:room:1", "names": ["ホール"], "zoneKind": "stair", "areaM2": 6.62, "bbox": [3705.0, 2795.0, 5395.0, 5395.0]},
                            {"ref": "2F:room:2", "names": ["洋室A"], "zoneKind": "habitable", "areaM2": 13.2, "bbox": [1885.0, 65.0, 5395.0, 2665.0]},
                            {"ref": "2F:room:3", "names": ["主寝室"], "zoneKind": "habitable", "areaM2": 19.8, "bbox": [5525.0, 65.0, 9035.0, 5395.0]},
                        ],
                    },
                ]
            },
        }
        resp = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "sourceFile": "/tmp/auditor_self_heal_test.jww",
            "building": ir,
            "params": {"preliminary": True, "preview": True, "mode": "heating"},
        })
        bza = resp["results"]["blockZukeAudit"]
        self.assertIsNotNone(bza)
        self.assertEqual(bza["metrics"]["exterior_bleed_labels"], 0)
        self.assertEqual(bza["metrics"]["disconnected_blocks"], 0)
        self.assertEqual(bza["metrics"]["tentacle_cells"], 0)
        self.assertEqual(bza["metrics"]["crawl_violations"], 0)
        sup_cb = next(b for b in resp["results"]["heating"]["crawlspaceBlocks"] if int(b["no"]) == 1)
        sup_bb = sup_cb["bbox"]
        self.assertGreaterEqual(min(sup_bb[2] - sup_bb[0], sup_bb[3] - sup_bb[1]), 740.0)

    def test_column_first_lower_roof_exclusion_and_bedroom_stair_wall_guard(self) -> None:
        from sen_sim.cli_plugin import run_plugin

        # 1F is full 9100 x 7280 rectangle; 2F has an L-shaped 柱(column) hull missing NW lower-roof [0..3640, 5460..7280]
        # (with "タラップ位置" on that 1F lower roof) and a walled 洋室D next to 2F 階段・ホール.
        cols_1f = [
            {"at": [float(x), float(y)], "widthMm": 105, "depthMm": 105, "isThrough": True}
            for x in (0, 910, 1820, 2730, 3640, 5460, 7280, 9100)
            for y in (0, 1820, 3640, 5460, 7280)
        ]
        cols_2f = [
            c for c in cols_1f
            if not (c["at"][0] < 3640.0 and c["at"][1] > 5460.0)
        ]
        ir = {
            "schema": "sen-building-ir/1",
            "fileName": "col_first_roof_and_wall_test.jww",
            "texts": [
                {"text": "床下エアコン位置", "at": [6400.0, 1200.0], "sourceFile": "1f.jww"},
                {"text": "タラップ位置", "at": [2200.0, 6370.0], "sourceFile": "2f.jww"},
            ],
            "assembly": {
                "stories": [
                    {
                        "id": "1F",
                        "kind": "floor",
                        "elevationFlMm": 545.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 9100.0, 7280.0],
                        "sourceFile": "1f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols_1f,
                        "stairs": [{"steps": 14, "pitchMm": 220.0, "widthMm": 910.0, "bbox": [3700.0, 2730.0, 4610.0, 5460.0]}],
                        "walls": [],
                        "rooms": [
                            {"ref": "1F:room:1", "names": ["玄関", "ホール"], "zoneKind": "non-habitable", "areaM2": 9.9, "bbox": [65.0, 65.0, 2665.0, 3575.0]},
                            {"ref": "1F:room:2", "names": ["浴室"], "zoneKind": "bath", "areaM2": 6.6, "bbox": [65.0, 3705.0, 2665.0, 7215.0]},
                            {"ref": "1F:room:3", "names": ["LDK"], "zoneKind": "habitable", "areaM2": 46.0, "bbox": [2795.0, 65.0, 9035.0, 7215.0]},
                        ],
                    },
                    {
                        "id": "2F",
                        "kind": "floor",
                        "elevationFlMm": 3475.0,
                        "ceilingHeightMm": 2400.0,
                        "bbox": [0.0, 0.0, 9100.0, 7280.0],
                        "sourceFile": "2f.jww",
                        "registration": {"offset": [0.0, 0.0], "method": "datum"},
                        "columns": cols_2f,
                        "stairs": [{"steps": 9, "pitchMm": 227.0, "widthMm": 720.0, "bbox": [2795.0, 2730.0, 3575.0, 4800.0]}],
                        "walls": [
                            {"a": [0.0, 5460.0], "b": [3640.0, 5460.0], "exterior": True},
                            {"a": [3640.0, 5460.0], "b": [3640.0, 7280.0], "exterior": True},
                            {"a": [3640.0, 1820.0], "b": [3640.0, 5460.0], "exterior": False},
                        ],
                        "rooms": [
                            {"ref": "2F:room:1", "names": ["トイレ"], "zoneKind": "non-habitable", "areaM2": 1.66, "bbox": [65.0, 4615.0, 1755.0, 5395.0]},
                            {"ref": "2F:room:2", "names": ["ホール"], "zoneKind": "stair", "areaM2": 4.97, "bbox": [1885.0, 2795.0, 3575.0, 5395.0]},
                            {"ref": "2F:room:3", "names": ["洋室D"], "zoneKind": "habitable", "areaM2": 9.94, "bbox": [3705.0, 65.0, 5395.0, 5395.0], "polygon": [[3705.0, 65.0], [5395.0, 65.0], [5395.0, 5395.0], [3705.0, 5395.0]]},
                            {"ref": "2F:room:4", "names": ["洋室A"], "zoneKind": "habitable", "areaM2": 26.5, "bbox": [3705.0, 5525.0, 9035.0, 7215.0]},
                            {"ref": "2F:room:5", "names": ["主寝室"], "zoneKind": "habitable", "areaM2": 19.8, "bbox": [5525.0, 65.0, 9035.0, 5395.0]},
                        ],
                    },
                ]
            },
        }
        resp = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "sourceFile": "/tmp/col_first_roof_and_wall_test.jww",
            "building": ir,
            "params": {"preliminary": True, "preview": True, "mode": "heating"},
        })
        bza = resp["results"]["blockZukeAudit"]
        self.assertEqual(bza["metrics"]["exterior_bleed_labels"], 0)
        self.assertEqual(bza["metrics"]["merged_room_violations"], 0)
        geom = resp["results"]["heating"]["hashiraRoomGeom"]
        # 2F ホール must NOT bleed north of y=5460 onto the NW 1F lower roof (タラップ位置), nor east of x=3640 into 洋室D!
        hall_bb = geom["2F:room:2"]["bbox"]
        self.assertLessEqual(hall_bb[3], 5500.0)
        self.assertLessEqual(hall_bb[2], 3680.0)


if __name__ == "__main__":
    unittest.main()
