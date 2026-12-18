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
            "params": {"city": "札幌", "mode": "both"},
        })
        w = ok_resp["results"]["heating"]
        c = ok_resp["results"]["cooling"]
        self.assertGreaterEqual(w["habitableMinCoreC"], 20.0)
        self.assertLessEqual(w["habitableMaxCoreC"], 25.0)
        self.assertLessEqual(w["habitableSpreadC"], 3.5)
        self.assertLessEqual(c["habitableMaxCoreC"], 27.0)
        self.assertTrue(ok_resp["results"]["reviewGate"]["passed"])

        # Undersized heater (400W in -8.6C Sapporo) must clamp at 400W and trigger REVIEW gate
        fail_resp = run_plugin({
            "schema": "sen-plugin-request/1",
            "iteration": 1,
            "building": ir,
            "params": {"city": "札幌", "mode": "heating", "heatingCapacityW": 400.0},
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
            "params": {"city": "札幌", "mode": "both", "applyOption": "A"},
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
            "params": {"city": "札幌", "mode": "both", "applyOption": "A"},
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
                "params": {"city": "札幌", "mode": "both", "pdfOut": pdf_p, "xlsxOut": xlsx_p},
            })
            self.assertTrue(resp["converged"])
            self.assertTrue(Path(pdf_p).exists())
            self.assertTrue(Path(pdf_p).read_bytes().startswith(b"%PDF-"))
            self.assertTrue(Path(xlsx_p).exists())
            with zipfile.ZipFile(xlsx_p) as zf:
                wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
                for sname in ("室温確認", "開口リスト", "伝熱リスト", "外皮U値計算"):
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



if __name__ == "__main__":
    unittest.main()
