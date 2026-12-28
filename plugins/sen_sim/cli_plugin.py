#!/usr/bin/env python3
"""Production `sen loop` plugin orchestrating Envelope UA/etaAC + 2.5D Heating/Cooling Physics +
2-Stage `床ガラリ` A/B/C Placement Recommendation + Multi-Page Automatic PDF Generation.

Usage via `sen loop`:
  sen loop 1f.jww --extra 2f.jwc --plugin "python3 plugins/sen_sim/cli_plugin.py" \\
      --out out_sim.jww --companion-dir companions --report sim_report.json \\
      --params '{"city":"札幌","mode":"both","pdfOut":"report.pdf","applyOption":"A"}'
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sen_sim.block_extract import build_model_from_block_spec, extract_block_plot
from sen_sim.crosscheck import run_three_stage_crosscheck
from sen_sim.equipment_symbols import extract_equipment_and_proposal
from sen_sim.excel_export import export_sen_sim_xlsx
from sen_sim.manifest import evaluate_input_manifest
from sen_sim.model_builder import optimize_baqool_v2, run_baqool_block_mode
from sen_sim.pdf_report import generate_pdf_report
from sen_sim.physics import extract_building_model, solve_scenario
from sen_sim.placement_advisor import build_placement_and_deadzone_advice
from sen_sim.plot_pdf import build_plot_jww_ops, generate_plot_pdf
from sen_sim.plot_planner import plan_baqool_plot
from sen_sim.proof_pdf import generate_extraction_proof_pdf
from sen_sim.recommender import build_stage1_companion_ops, build_stage2_draft_ops, recommend_grilles
from sen_sim.upper_ac import detect_upper_cooling_acs
from sen_sim.uvalue import compute_envelope


def _evaluate_review_gate(
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check designer confirmation gate (居室 >=23.0C, spread <=3.5C, 非居室 >=20.0C, cooling <=27.0C)."""
    params = params or {}
    is_prelim = bool(params.get("preliminary") or params.get("provisional"))
    t_hab_min = float(params.get("targetHabitableMinC", 20.0 if is_prelim else 23.0))
    t_spread_max = float(params.get("targetMaxSpreadC", 3.5))
    t_nonhab_min = float(params.get("targetNonHabitableMinC", 18.0 if is_prelim else 20.0))

    reasons: list[str] = []
    nonhab_warnings: list[str] = []
    if winter_res:
        h_min = float(winter_res.get("habitableMinMacroC", winter_res.get("habitableMinCoreC", 0.0)))
        if h_min < t_hab_min:
            reasons.append(f"冬季居室最小温度 {h_min:.2f}℃ < {t_hab_min:.1f}℃")
        h_spread = float(winter_res.get("habitableSpreadMacroC", winter_res.get("habitableSpreadC", 0.0)))
        if h_spread > t_spread_max:
            reasons.append(f"冬季居室間温度差 {h_spread:.2f}℃ > {t_spread_max:.1f}℃")
        for ex in (winter_res.get("excluded2FChases") or []):
            reasons.append(f"2F {ex.get('roomName')} ふかし壁経路不可(BAQOOL対象外リスク)")
        nh_min = winter_res.get("nonHabitableMinMacroC")
        if nh_min is not None and float(nh_min) < t_nonhab_min:
            nonhab_warnings.append(f"非居室最小温度 {float(nh_min):.2f}℃ < {t_nonhab_min:.1f}℃")
    if summer_res:
        if float(summer_res["habitableMaxCoreC"]) > 27.0:
            reasons.append(f"夏季居室最大温度 {summer_res['habitableMaxCoreC']}℃ > 27.0℃")
    return {
        "passed": len(reasons) == 0,
        "requiresDesignerReview": len(reasons) > 0,
        "reasons": reasons,
        "nonHabitableWarnings": nonhab_warnings,
        "targets": {
            "habitableMinC": t_hab_min,
            "maxSpreadC": t_spread_max,
            "nonHabitableMinC": t_nonhab_min,
        },
        "heatSourceGuidance": (winter_res or {}).get("heatSourceGuidance"),
    }


def run_plugin(req: dict[str, Any]) -> dict[str, Any]:
    building_ir = req.get("building") or {}
    params = req.get("params") or {}
    iteration = int(req.get("iteration", 1))
    mode = str(params.get("mode", "both")).lower()
    apply_option = params.get("applyOption")

    # 1. Envelope UA / etaAC / Foundation A vs B / Insulation Grade / Sash audit
    uval = compute_envelope(building_ir, params)

    # 1.2 Auto-detect Type B BAQOOL block-plot drawings (zero leakage, pure native Rust primitives)
    block_bundle = None
    if str(params.get("inputMode", "auto")).lower() != "architectural":
        block_bundle = extract_block_plot(building_ir, uval, params)

    # 1.5 Mandatory Input Completeness Gate (strict vs preview)
    manifest = evaluate_input_manifest(building_ir, uval, params, block_bundle=block_bundle)
    diagnostics = list(uval.get("diagnostics") or [])
    if manifest.get("watermark"):
        diagnostics.append({"level": "warning", "code": "PREVIEW_ESTIMATED", "message": manifest["actionablePrompt"]})

    if not manifest["passed"]:
        proof_written = None
        if params.get("proofPdfOut"):
            proof_written = generate_extraction_proof_pdf(str(params["proofPdfOut"]), building_ir, uval, manifest)
        diagnostics.insert(0, {"level": "error", "code": "INPUT_INCOMPLETE", "message": manifest["actionablePrompt"]})
        return {
            "schema": "sen-plugin-response/1",
            "converged": True,
            "results": {
                "status": "INPUT_INCOMPLETE",
                "stage": "Stage0_InputGateBlocked",
                "inputGate": manifest,
                "uvalue": uval,
                "uaValueWM2K": uval["uaValueWM2K"],
                "etaAC": uval["etaAC"],
                "proofPdfReport": proof_written,
            },
            "draftOps": [],
            "companionSheets": [],
            "diagnostics": diagnostics,
        }

    # 2. Extract 3D story model & story coordinate offsets back to source CAD
    if block_bundle is not None:
        model = build_model_from_block_spec(block_bundle, uval, params)
    else:
        model = extract_building_model(building_ir, uval, params)
    asm = building_ir.get("assembly") or {}
    stories_meta = asm.get("stories") or [] if isinstance(asm, dict) else []
    overlay_target = building_ir.get("overlayTarget") or {}
    story_offsets: dict[str, list[float]] = {}
    primary_source_files: set[str] = set()
    src_base = os.path.basename(str(req.get("sourceFile") or ""))
    for st in stories_meta:
        sid = str(st.get("id", "1F"))
        off = ((st.get("registration") or {}).get("offset")) or [0.0, 0.0]
        story_offsets[sid] = [float(off[0]), float(off[1])]
        sf = st.get("sourceFile")
        if sf is None or os.path.basename(str(sf)) == src_base:
            primary_source_files.add(sid)

    multi_file = bool(stories_meta) and len(primary_source_files) < len(stories_meta)
    target_story = next(iter(sorted(primary_source_files)), "1F") if multi_file else None

    # 3. Initial Heating (BAQOOL v2 unified optimizer) & Cooling simulations
    run_heat = mode in ("both", "heating")
    run_cool = mode in ("both", "cooling")
    use_legacy = str(params.get("engine", "baqool_v2")).lower() == "legacy"

    def _run_heating(xy_map: dict[str, tuple[float, float]] | None = None) -> dict[str, Any]:
        if use_legacy:
            return solve_scenario(model, "heating", xy_map or {}, params)
        if block_bundle is not None and not bool(params.get("autoOptimize", False)):
            return run_baqool_block_mode(block_bundle, model, params, xy_map or {})
        return optimize_baqool_v2(building_ir, uval, model, params, xy_map or {})

    winter_base = _run_heating({}) if run_heat else None
    upper_ac_audit = detect_upper_cooling_acs(
        building_ir,
        model,
        uval,
        room_geom_by_ref=(winter_base or {}).get("hashiraRoomGeom"),
    )

    def _build_cooling_params() -> dict[str, Any]:
        cp = dict(params)
        m_ac = upper_ac_audit.get("mainCoolingAc")
        a_ac = upper_ac_audit.get("auxCoolingAc1F")
        if m_ac:
            if m_ac.get("roomRef") and "coolingMainRoomRef" not in cp:
                cp["coolingMainRoomRef"] = m_ac["roomRef"]
            if m_ac.get("overVoid"):
                cp["coolingOverVoid"] = True
            if m_ac.get("blowDir") and "coolingMainBlowDir" not in cp:
                cp["coolingMainBlowDir"] = m_ac["blowDir"]
            if (m_ac.get("snappedWallXy") or m_ac.get("xy")) and "coolingMainXy" not in cp:
                cp["coolingMainXy"] = m_ac.get("snappedWallXy") or m_ac.get("xy")
            if "coolingCapacityW" not in cp and m_ac.get("ratedCoolingKw"):
                cp["coolingCapacityW"] = float(m_ac["ratedCoolingKw"]) * 1000.0
        if a_ac and a_ac.get("detected"):
            if a_ac.get("roomRef") and "coolingAux1FRoomRef" not in cp:
                cp["coolingAux1FRoomRef"] = a_ac["roomRef"]
            if "auxCooling1FW" not in cp:
                cp["auxCooling1FW"] = float(a_ac.get("ratedCoolingKw") or 2.0) * 1000.0
        return cp

    cool_params = _build_cooling_params()
    summer_base = solve_scenario(model, "cooling", {}, cool_params) if run_cool else None

    # 4. 2.5D Sub-Zone A/B/C Floor Grille Recommendations
    recs = recommend_grilles(model, winter_base or _run_heating({}), summer_base)

    texts = [str(t.get("text") or "") for t in (building_ir.get("texts") or [])]
    committed_grilles = [
        t for t in texts
        if "[床ガラリ-" in t or (iteration > 1 and ("床ガラリ：" in t or "床ガラリ:" in t))
    ]

    draft_ops: list[dict[str, Any]] = []
    compose_req: dict[str, Any] | None = None
    companion_sheets: list[dict[str, Any]] = []

    if apply_option is None:
        # Stage 1: Non-destructive recommendation & comparison sheet
        stage = "Stage1_Recommend_ABC"
        winter_final, summer_final = winter_base, summer_base
        converged = True
        comp_ops = build_stage1_companion_ops(model, winter_final, summer_final, recs, story_offsets, in_building_coords=len(stories_meta) > 1, overlay_target=overlay_target)
        companion_sheets.append({
            "name": "sim_recommend_abc.jww",
            "mode": "overlay" if len(stories_meta) > 1 else "blank",
            "extractBase": len(stories_meta) <= 1,
            "title": "床ガラリ推奨配置(A/B/C)",
            "ops": comp_ops if target_story is None else [op for op in comp_ops],
        })
        diagnostics.append({"level": "info", "message": f"Stage 1: {len(recs['rooms'])}室の床ガラリ候補A/B/Cを算出し推奨図面を発行しました"})
    else:
        # Stage 2: Designer selected Option A/B/C -> Pass 1 drafts grilles, Pass 2 verifies & emits final sheets
        stage = f"Stage2_Applied_{apply_option}"
        d_ops, chosen_xy = build_stage2_draft_ops(apply_option, recs, story_offsets, target_story=target_story, overlay_target=overlay_target)
        winter_final = _run_heating(chosen_xy) if run_heat else None
        summer_final = solve_scenario(model, "cooling", chosen_xy, cool_params) if run_cool else None

        if iteration == 1 and not committed_grilles and d_ops:
            converged = False
            draft_ops = d_ops
            comp_items: list[dict[str, Any]] = []
            for rrec in recs.get("rooms", []):
                if target_story is not None and rrec.get("story") != target_story:
                    continue
                rref = rrec["roomRef"]
                opt_letter = (
                    apply_option.get(rref, apply_option.get("default", "A"))
                    if isinstance(apply_option, dict)
                    else str(apply_option).upper()
                )
                picked = next((o for o in rrec.get("options", []) if o["option"] == opt_letter), None)
                if picked is None and rrec.get("options"):
                    picked = rrec["options"][0]
                if picked is None:
                    continue
                st_off = story_offsets.get(rrec["story"], story_offsets.get("1F") or [0.0, 0.0])
                xy_local = [float(picked["xy"][0]) - float(st_off[0]), float(picked["xy"][1]) - float(st_off[1])]
                w_sub = picked.get("winter") or {}
                comp_items.append({
                    "kind": "floor_grille",
                    "room": rrec.get("roomName") or rref,
                    "preferredXy": xy_local,
                    "spec": f"床ガラリ：城東テクノ {rrec.get('grilleSpec', 'YV-15079')}",
                    "note": f"※{opt_letter}案 水平3分割平均{w_sub.get('horizontalMeanTempC', 21.0)}℃/最小{w_sub.get('horizontalMinTempC', 20.0)}℃",
                })
            if comp_items:
                compose_req = {
                    "includeLegend": True,
                    "items": comp_items,
                }
            diagnostics.append({"level": "info", "message": f"Stage 2 Pass 1: 選択案({apply_option})の床ガラリを {len(d_ops)} ops で作図中"})
        else:
            converged = True
            if winter_final:
                w_ops = build_stage1_companion_ops(model, winter_final, None, {"rooms": []}, story_offsets, in_building_coords=len(stories_meta) > 1, overlay_target=overlay_target)
                companion_sheets.append({
                    "name": "sim_heating.jww",
                    "mode": "overlay" if len(stories_meta) > 1 else "blank",
                    "extractBase": len(stories_meta) <= 1,
                    "title": f"暖房SIM結果 ({uval['city']})",
                    "ops": w_ops,
                })
            if summer_final:
                c_ops = build_stage1_companion_ops(model, None, summer_final, {"rooms": []}, story_offsets, in_building_coords=len(stories_meta) > 1, overlay_target=overlay_target)
                companion_sheets.append({
                    "name": "sim_cooling.jww",
                    "mode": "overlay" if len(stories_meta) > 1 else "blank",
                    "extractBase": len(stories_meta) <= 1,
                    "title": f"冷房SIM結果 ({uval['city']})",
                    "ops": c_ops,
                })
            diagnostics.append({"level": "info", "message": f"Stage 2 Pass {iteration}: 作図済み床ガラリ({len(committed_grilles)}件)を検証し最終結果・図面を確定"})

    placement_advice = build_placement_and_deadzone_advice(
        building_ir,
        uval,
        model,
        winter_final,
        summer_final,
        upper_ac_audit,
        cool_params,
    )
    if winter_final is not None:
        winter_final["upperCoolingAcAudit"] = upper_ac_audit
        winter_final["placementAdvisor"] = placement_advice
    if summer_final is not None:
        summer_final["upperCoolingAcAudit"] = upper_ac_audit
        summer_final["placementAdvisor"] = placement_advice

    extraction_proposal = extract_equipment_and_proposal(
        building_ir,
        model,
        uval,
        winter_res=winter_final,
        summer_res=summer_final,
        upper_ac_audit=upper_ac_audit,
        recs=recs,
    )
    if winter_final is not None:
        winter_final["extractionProposal"] = extraction_proposal
    if summer_final is not None:
        summer_final["extractionProposal"] = extraction_proposal

    review_gate = _evaluate_review_gate(winter_final, summer_final, params)
    if review_gate["requiresDesignerReview"]:
        diagnostics.append({"level": "warning", "code": "DESIGN_REVIEW_GATE", "message": "; ".join(review_gate["reasons"])})

    plot_params = dict(params)
    if not plot_params.get("heatSource") and (uval.get("detectedSpecs") or {}).get("heating_source"):
        plot_params["heatSource"] = (uval.get("detectedSpecs") or {})["heating_source"]
    plot_plan = plan_baqool_plot(building_ir, uval, model, winter_final, summer_final, recs, plot_params)
    plot_qa = plot_plan.get("qa") or {}
    if not plot_qa.get("passed"):
        diagnostics.append({
            "level": "warning",
            "code": "PLOT_PLAN_QA",
            "message": "; ".join(plot_qa.get("reasons") or []),
        })
    if params.get("plotJwwCompanion") and converged:
        companion_sheets.append({
            "name": "baqool_plot_overlay.jww",
            "mode": "overlay" if len(stories_meta) > 1 else "blank",
            "extractBase": len(stories_meta) <= 1,
            "title": "BAQOOL換気暖房プロット",
            "ops": build_plot_jww_ops(plot_plan, story_offsets, overlay_target=overlay_target),
        })

    plot_pdf_written = None
    plot_pdf_out = params.get("plotPdfOut")
    if plot_pdf_out and converged:
        plot_pdf_written = generate_plot_pdf(str(plot_pdf_out), building_ir, uval, plot_plan)

    proof_written = None
    proof_out = params.get("proofPdfOut")
    if proof_out and converged:
        proof_written = generate_extraction_proof_pdf(
            str(proof_out),
            building_ir,
            uval,
            manifest,
            foundation_audit=(winter_final or {}).get("foundationAudit"),
            chase_audit=(winter_final or {}).get("chaseAudit"),
            winter_res=winter_final,
        )

    pdf_written = None
    pdf_out = params.get("pdfOut")
    if pdf_out and converged:
        pdf_written = generate_pdf_report(
            str(pdf_out),
            building_ir,
            uval,
            model,
            winter_final,
            summer_final,
            recs,
            stage,
            review_gate,
            input_gate=manifest,
            plot_plan=plot_plan,
        )

    xlsx_written = None
    xlsx_out = params.get("xlsxOut")
    if xlsx_out and converged:
        xlsx_written = export_sen_sim_xlsx(
            str(xlsx_out),
            building_ir,
            uval,
            model,
            winter_final,
            summer_final,
            review_gate,
            stage,
            input_gate=manifest,
        )

    cross_check = run_three_stage_crosscheck(
        building_ir,
        uval,
        model,
        winter_final,
        summer_final,
        plot_plan,
        pdf_path=pdf_written,
        params=params,
    )
    if not cross_check["passed"]:
        diagnostics.append({
            "level": "warning",
            "code": "THREE_STAGE_CROSSCHECK",
            "message": "; ".join(cross_check["errors"]),
        })

    resp: dict[str, Any] = {
        "schema": "sen-plugin-response/1",
        "converged": converged,
        "results": {
            "status": manifest["status"],
            "stage": stage,
            "extractionMode": "type_b_block_plot" if block_bundle is not None else "type_a_architectural",
            "blockMeta": (block_bundle or {}).get("meta"),
            "inputGate": manifest,
            "uvalue": uval,
            "uaValueWM2K": uval["uaValueWM2K"],
            "etaAC": uval["etaAC"],
            "etaAH": uval.get("etaAH"),
            "heating": winter_final,
            "cooling": summer_final,
            "pdfLayoutQa": (winter_final or {}).get("pdfLayoutQa"),
            "blockZukeAudit": (winter_final or {}).get("blockZukeAudit"),
            "extractionProposal": extraction_proposal,
            "equipmentLegend": extraction_proposal.get("equipmentLegend"),
            "recommendations": recs,
            "committedGrilles": committed_grilles,
            "foundationAudit": (winter_final or {}).get("foundationAudit"),
            "chaseAudit": (winter_final or {}).get("chaseAudit"),
            "upperCoolingAcAudit": upper_ac_audit,
            "placementAdvisor": placement_advice,
            "heatSourceGuidance": (winter_final or {}).get("heatSourceGuidance"),
            "reviewGate": review_gate,
            "threeStageCrossCheck": cross_check,
            "plotPlan": plot_plan,
            "plotPdfReport": plot_pdf_written,
            "proofPdfReport": proof_written,
            "pdfReport": pdf_written,
            "xlsxReport": xlsx_written,
        },
        "draftOps": draft_ops,
        "companionSheets": companion_sheets,
        "diagnostics": diagnostics,
    }
    if compose_req is not None:
        resp["composeRequest"] = compose_req
    return resp


def main() -> None:
    req = json.load(sys.stdin)
    resp = run_plugin(req)
    json.dump(resp, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
