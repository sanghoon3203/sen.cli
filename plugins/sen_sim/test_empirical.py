"""Tier 1 CI-safe Empirical, Conservation-Invariant, Anti-Leakage & Harsh-Condition Tests.

Pure stdlib, zero customer PII, zero external CAD files required.
"""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from typing import Any

PLUGINS_DIR = Path(__file__).resolve().parent.parent
if str(PLUGINS_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGINS_DIR))

from sen_sim.baqool_solver import compile_house_spec, solve_converged, solve_house_spec
from sen_sim.block_extract import (
    build_model_from_block_spec,
    extract_block_plot,
    is_post_sim_result_text,
)
from sen_sim.cli_plugin import run_plugin
from sen_sim.physics import extract_building_model, solve_room_subzones, solve_scenario
from sen_sim.uvalue import compute_envelope, parse_jww_u_table


def _synthetic_type_b_ir() -> dict[str, Any]:
    """Build a realistic synthetic 2-story Type B BAQOOL block-plot IR (paper mm, scale 1:100)."""
    # Helper to emit a closed rectangle on layer index 0 ("1:1") with given pen color
    def rect_lines(x0: float, y0: float, x1: float, y1: float, lidx: int, col: int) -> list[list[Any]]:
        return [
            [x0, y0, x1, y0, lidx, col, 1],
            [x1, y0, x1, y1, lidx, col, 1],
            [x1, y1, x0, y1, lidx, col, 1],
            [x0, y1, x0, y0, lidx, col, 1],
        ]

    lines: list[list[Any]] = []
    # Crawlspace B (left-bottom, x=-140..-60, y=-90..-20) -> 8m x 7m = 56m2
    # 1: 給気室 (-140..-120, -90..-70), 2: 熱源室 (-120..-60, -90..-55), 3: 床下 (-140..-120, -70..-20), 4: 床下 (-120..-60, -55..-20)
    lines += rect_lines(-140, -90, -120, -70, 0, 8)
    lines += rect_lines(-120, -90, -60, -55, 0, 8)
    lines += rect_lines(-140, -70, -120, -20, 0, 8)
    lines += rect_lines(-120, -55, -60, -20, 0, 8)

    # 1F (left-top, x=-140..-60, y=20..90) -> 8m x 7m
    # 5: LDK (-140..-60, 20..55), 6: 玄関・ホール (-140..-100, 55..90), 7: 洗面室 (-100..-80, 55..90), 8: 浴室 (-80..-60, 55..90)
    lines += rect_lines(-140, 20, -60, 55, 0, 6)
    lines += rect_lines(-140, 55, -100, 90, 0, 6)
    lines += rect_lines(-100, 55, -80, 90, 0, 6)
    lines += rect_lines(-80, 55, -60, 90, 0, 6)

    # 2F (right-top, x=60..140, y=20..70) -> 8m x 5m
    # 9: ホール (-100+160..200 -> 60..85, 20..70), 10: 主寝室 (85..140, 20..45), 11: 洋室1 (85..140, 45..70)
    lines += rect_lines(60, 20, 85, 70, 0, 3)
    lines += rect_lines(85, 20, 140, 45, 0, 3)
    lines += rect_lines(85, 45, 140, 70, 0, 3)

    # Green floor grilles (layer index 1 = "2:9", color=3, 150x800 => 1.5x8.0 paper mm -> 0.15x0.80 m)
    lines += rect_lines(-100, 30, -98.5, 38, 1, 3)  # in LDK (#5)
    lines += rect_lines(-130, 30, -128.5, 38, 1, 3)  # in LDK (#5)
    lines += rect_lines(-120, 65, -118.5, 73, 1, 3)  # in 玄関・ホール (#6)
    lines += rect_lines(-90, 65, -88.5, 73, 1, 3)   # in 洗面室 (#7)
    lines += rect_lines(105, 30, 106.5, 38, 1, 3)   # in 2F 主寝室 (#10)
    lines += rect_lines(105, 55, 106.5, 63, 1, 3)   # in 2F 洋室1 (#11)

    def txt(s: str, px: float, py: float, lid: str = "1:D", col: int = 2) -> dict[str, Any]:
        return {
            "text": s,
            "paperAt": [px, py],
            "at": [px * 100.0, py * 100.0],
            "layer": lid,
            "color": col,
            "visible": True,
            "onPaper": True,
        }

    texts = [
        # Circled markers ①..⑪
        txt("①", -130, -80), txt("②", -90, -72), txt("③", -130, -45), txt("④", -90, -37),
        txt("⑤", -100, 37), txt("⑥", -120, 72), txt("⑦", -90, 72), txt("⑧", -70, 72),
        txt("⑨", 72, 45), txt("⑩", 112, 32), txt("⑪", 112, 57),
        # Room names
        txt("給気室", -130, -83), txt("熱源室", -90, -75),
        txt("LDK", -100, 42), txt("玄関・ホール", -120, 77), txt("洗面室", -90, 77), txt("浴室", -70, 77),
        txt("ホール", 72, 50), txt("主寝室", 112, 37), txt("洋室1", 112, 62),
        # Exhaust & legend & levels
        txt("天井付:換気グリル", 72, 40),
        txt("排気塔高さ8,500", 0, 120),
        txt("既製床ガラリ:150×800(JOTO)", -20, -60),
        txt("階段蹴込み開口1～5段", -20, -65),
        txt("D105", 105, 32),
        # JWW U-value table
        txt("Sim入力 各部熱貫流率", -20, 80),
        txt("基礎", -20, 75), txt("0.420", 0, 75),
        txt("土台", -20, 70), txt("0.286", 0, 70),
        txt("外壁", -20, 65), txt("0.145", 0, 65),
        txt("階間", -20, 60), txt("0.160", 0, 60),
        txt("天井", -20, 55), txt("0.120", 0, 55),
        txt("サッシュ", -20, 50), txt("1.10", 0, 50),
        txt("玄関ドア", -20, 45), txt("1.50", 0, 45),
        # Fake post-simulation result texts (MUST BE STRIPPED by anti-leakage filter!)
        txt("99.9℃", -100, 35),
        txt("888m3", -90, -70),
        txt("暖房負荷 99999W", 0, 0),
        # Sash code paired with printed area
        txt("QHTP-25620", -105, 13), txt("5.12", -96, 13),
        txt("QHKP-16518", 115, 13), txt("2.97", 124, 13),
        txt("QXF-16505", 115, 76), txt("0.83", 124, 76),
    ]

    layers = [
        {"id": "1:1", "scale": 100.0, "state": 2, "groupState": 2},
        {"id": "2:9", "scale": 100.0, "state": 2, "groupState": 2},
        {"id": "1:D", "scale": 100.0, "state": 2, "groupState": 2},
    ]
    return {
        "schema": "sen-building-ir/1",
        "fileName": "synthetic_type_b.jww",
        "layers": layers,
        "texts": texts,
        "planPrimitives": {
            "paperWindowMm": [-275, -220, 275, 220],
            "layerTable": ["1:1", "2:9"],
            "lines": lines,
            "circles": [],
        },
        "views": [],
        "assembly": None,
    }


def _assert_conservation(h_in, a_in, res, tc: unittest.TestCase) -> None:
    n = a_in.n
    temps = [h_in.outdoor] + [float(r["temp"]) for r in res["rooms"]]
    # 1. Global outdoor air mass conservation: sum(Q_in from 0) == sum(Q_out to 0)
    q_in_tot = 0.0
    q_out_tot = 0.0
    node_bal = [0.0] * (n + 1)
    for o in res["openings"]:
        f_r, t_r, m3h = int(o["from"]), int(o["to"]), float(o["m3h"])
        if 0 <= f_r <= n:
            node_bal[f_r] -= m3h
        if 0 <= t_r <= n:
            node_bal[t_r] += m3h
        if f_r == 0:
            q_in_tot += m3h
        if t_r == 0:
            q_out_tot += m3h
    tc.assertAlmostEqual(q_in_tot, q_out_tot, delta=0.35, msg=f"outdoor mass imbalance: in={q_in_tot}, out={q_out_tot}")
    max_node_imbal = max(abs(node_bal[i]) for i in range(1, n + 1))
    tc.assertLess(max_node_imbal, 1.5, f"room mass imbalance too large: {max_node_imbal}")

    # 2. Macro thermal balance using exact f32 solver units (kcal/h / 0.86 = W)
    # Check finite temperatures in sane bounds
    for r in res["rooms"]:
        tc.assertGreater(float(r["temp"]), h_in.outdoor - 0.1)
        tc.assertLess(float(r["temp"]), 45.0)
    tc.assertGreater(float(res["heatingLoad"]), 0.0)


class TestEmpiricalInvariants(unittest.TestCase):
    def test_synthetic_type_b_end_to_end_and_anti_leakage(self) -> None:
        ir = _synthetic_type_b_ir()
        self.assertTrue(is_post_sim_result_text("99.9℃"))
        self.assertTrue(is_post_sim_result_text("888m3"))
        self.assertTrue(is_post_sim_result_text("暖房負荷 99999W"))
        self.assertFalse(is_post_sim_result_text("LDK"))
        self.assertFalse(is_post_sim_result_text("QHTP-25620"))

        uval = compute_envelope(ir, {})
        self.assertTrue(uval["jwwUTable"]["found"])
        self.assertAlmostEqual(uval["jwwUTable"]["u_values"]["wall"], 0.145, places=3)
        self.assertAlmostEqual(uval["jwwUTable"]["u_values"]["foundation"], 0.420, places=3)

        resp = run_plugin({"schema": "sen-plugin-request/1", "iteration": 1, "building": ir, "params": {"mode": "both"}})
        res = resp["results"]
        self.assertEqual(res["extractionMode"], "type_b_block_plot")
        self.assertEqual(res["status"], "VERIFIED_COMPLETE")
        raw = res["heating"]["baqoolRawResult"]
        self.assertEqual(len(raw["rooms"]), 11)
        # Ensure fake 99.9℃ never leaked into any room temperature
        for r in raw["rooms"]:
            self.assertLess(float(r["temp"]), 35.0)

        # Strip all post-sim fake texts and assert bit-identical output
        ir_clean = copy.deepcopy(ir)
        ir_clean["texts"] = [t for t in ir_clean["texts"] if not is_post_sim_result_text(t["text"])]
        resp2 = run_plugin({"schema": "sen-plugin-request/1", "iteration": 1, "building": ir_clean, "params": {"mode": "both"}})
        raw2 = resp2["results"]["heating"]["baqoolRawResult"]
        for a, b in zip(raw["rooms"], raw2["rooms"]):
            self.assertEqual(float(a["temp"]), float(b["temp"]))
        self.assertEqual(float(raw["heatingLoad"]), float(raw2["heatingLoad"]))

        # Verify conservation invariants
        bundle = extract_block_plot(ir, uval, {})
        assert bundle is not None
        h_in, a_in, _ = compile_house_spec(bundle["spec"], allow_average_window_u=True)
        _assert_conservation(h_in, a_in, raw, self)

        # Verify horizontal 3-zone subzone exact mean & conservation on extracted block model
        model = build_model_from_block_spec(bundle, uval, {})
        for rz in model.rooms:
            sub = solve_room_subzones(rz, 21.5, -10.0, rz.centroid_mm, 30.0, 25.0, "heating", model)
            self.assertLess(abs(sub["conservationResidualW"]), 1e-5)
            h_avg = (sub["horizontalZoneTempsC"][0] + sub["horizontalZoneTempsC"][1] + sub["horizontalZoneTempsC"][2]) / 3.0
            self.assertAlmostEqual(sub["horizontalMeanTempC"], h_avg, places=1)

    def test_parameter_and_insulation_override_monotonicity(self) -> None:
        ir = _synthetic_type_b_ir()
        # Higher wallU & windowU MUST monotonically increase heating load
        r_good = run_plugin({
            "schema": "sen-plugin-request/1", "iteration": 1, "building": ir,
            "params": {"mode": "heating", "insulation": {"wallU": 0.12, "ceilingU": 0.10, "foundationU": 0.30, "windowU": 0.85}},
        })["results"]
        r_poor = run_plugin({
            "schema": "sen-plugin-request/1", "iteration": 1, "building": ir,
            "params": {"mode": "heating", "insulation": {"wallU": 0.45, "ceilingU": 0.35, "foundationU": 0.90, "windowU": 2.30}},
        })["results"]
        self.assertGreater(r_poor["uvalue"]["components"]["wall"]["u"], r_good["uvalue"]["components"]["wall"]["u"])
        self.assertGreater(r_poor["uvalue"]["components"]["roof"]["u"], r_good["uvalue"]["components"]["roof"]["u"])
        self.assertGreater(r_poor["heating"]["totalLoadW"], r_good["heating"]["totalLoadW"] * 1.4)

        # Colder winterOutdoorC MUST increase heating load; hotter outdoorTempSummerC MUST increase |cooling load|
        r_warm_w = run_plugin({
            "schema": "sen-plugin-request/1", "iteration": 1, "building": ir,
            "params": {"mode": "heating", "outdoorTempWinterC": 0.0},
        })["results"]
        r_cold_w = run_plugin({
            "schema": "sen-plugin-request/1", "iteration": 1, "building": ir,
            "params": {"mode": "heating", "outdoorTempWinterC": -20.0},
        })["results"]
        self.assertGreater(r_cold_w["heating"]["totalLoadW"], r_warm_w["heating"]["totalLoadW"])

        r_mild_s = run_plugin({
            "schema": "sen-plugin-request/1", "iteration": 1, "building": ir,
            "params": {"mode": "cooling", "outdoorTempSummerC": 28.0},
        })["results"]
        r_hot_s = run_plugin({
            "schema": "sen-plugin-request/1", "iteration": 1, "building": ir,
            "params": {"mode": "cooling", "outdoorTempSummerC": 38.0},
        })["results"]
        self.assertGreater(abs(r_hot_s["cooling"]["totalLoadW"]), abs(r_mild_s["cooling"]["totalLoadW"]))

    def test_harsh_condition_matrix(self) -> None:
        ir = _synthetic_type_b_ir()
        # 1. Extreme cold (-22C) + filter clog (x0.47)
        r_ext = run_plugin({
            "schema": "sen-plugin-request/1", "iteration": 1, "building": ir,
            "params": {"mode": "both", "outdoorTempWinterC": -22.0, "grilleFilter": True, "outdoorTempSummerC": 38.0, "auxCooling1FW": 2000.0},
        })["results"]
        ht = r_ext["heating"]
        co = r_ext["cooling"]
        self.assertGreater(ht["totalLoadW"], 1500.0)
        self.assertLess(co["totalLoadW"], -500.0)
        self.assertLess(co["habitableMaxCoreC"], 28.5)

        # 2. Underfloor cooling condensation block guard
        r_guard = run_plugin({
            "schema": "sen-plugin-request/1", "iteration": 1, "building": ir,
            "params": {"mode": "cooling", "outdoorTempSummerC": 35.0, "coolingZone": "underfloor"},
        })["results"]["cooling"]
        self.assertTrue(r_guard.get("underfloorCoolingBlocked") or r_guard["totalLoadW"] == 0.0)

        # 3. Direct parse_jww_u_table ignores off-sheet scratch table
        u_tbl = parse_jww_u_table([
            {"text": "Sim入力 各部熱貫流率", "paperAt": [400, 400], "visible": True},
            {"text": "外壁", "paperAt": [400, 395], "visible": True},
            {"text": "9.99", "paperAt": [410, 395], "visible": True},
            {"text": "Sim入力 各部熱貫流率", "paperAt": [-20, 40], "visible": True},
            {"text": "外壁", "paperAt": [-20, 35], "visible": True},
            {"text": "0.18", "paperAt": [-5, 35], "visible": True},
        ])
        self.assertTrue(u_tbl["found"])
        self.assertAlmostEqual(u_tbl["u_values"]["wall"], 0.18, places=3)


if __name__ == "__main__":
    unittest.main()
