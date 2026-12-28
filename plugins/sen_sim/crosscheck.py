"""Mandatory End-of-Workflow 3-Stage Cross-Check (`3段階クロスチェック`).

Automatically runs at the end of every BAQOOL simulation & PDF generation workflow
(`cli_plugin.run_plugin`, `ingest_any.run_unified_drawing_pipeline`, and
`ingest_any.run_from_agent_reading`) to actively catch defects across three
independent verification layers before returning deliverables:

- Stage 1: Geometry, Envelope & Sash Parity (`図面・外皮・開口部整合`)
- Stage 2: Physics, Airflow, Backflow & Energy Balance (`熱・気流物理・器具逆流`)
- Stage 3: Plot QA & Rendered PDF Visual/Text Deliverable Audit (`作図QA・納品PDF監査`)
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
from typing import Any

_FORBIDDEN_PDF_TOKENS: tuple[str, ...] = (
    "media_1798",
    "信頼度",
    "UNCALIBRATED",
    "None°C",
    "None℃",
    "Traceback",
)
_NAN_RE = re.compile(r"\bNaN\b")
_TEMP_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:°C|℃)")


def _make_check(name: str, passed: bool, severity: str, detail: str, metrics: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name,
        "passed": bool(passed),
        "severity": severity,
        "detail": detail,
    }
    if metrics:
        out["metrics"] = metrics
    return out


def audit_rendered_pdf(
    pdf_path: str | Path,
    winter_res: dict[str, Any] | None = None,
    summer_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect the actual rendered PDF bytes for completeness, embedded fonts, labels, and zero AI-slop tokens."""
    p = Path(pdf_path)
    issues: list[str] = []
    if not p.is_file():
        return {
            "passed": False,
            "path": str(p),
            "fileSizeBytes": 0,
            "pageCount": 0,
            "embeddedFontRefs": 0,
            "tempTokenCount": 0,
            "forbiddenHits": [],
            "issues": [f"PDFファイルが存在しません: {p.name}"],
        }

    size_b = p.stat().st_size
    if size_b <= 20_000:
        issues.append(f"PDFサイズが小さすぎます ({size_b} bytes <= 20,000)")

    fitz = None
    fitz_err: Exception | None = None
    try:
        from .ingest_any import _import_bundled_fitz

        fitz = _import_bundled_fitz()
    except Exception as exc:
        fitz_err = exc

    if fitz is not None:
        doc = fitz.open(str(p))
        try:
            page_count = len(doc)
            all_texts: list[str] = []
            font_refs = 0
            for pg in doc:
                all_texts.append(pg.get_text("text") or "")
                font_refs += len(pg.get_fonts() or [])
            joined = "\n".join(all_texts)
        finally:
            doc.close()
    else:
        import json
        import subprocess
        from .pdf_report import _find_fitz_python

        fitz_py = _find_fitz_python()
        if not fitz_py:
            return {
                "passed": False,
                "path": str(p),
                "fileSizeBytes": size_b,
                "pageCount": 0,
                "embeddedFontRefs": 0,
                "tempTokenCount": 0,
                "forbiddenHits": [],
                "issues": [f"PyMuPDF読込エラー: {fitz_err}"],
            }
        audit_script = (
            "import json, sys, fitz\n"
            "doc = fitz.open(sys.argv[1])\n"
            "try:\n"
            "    out = {\n"
            "        'pageCount': len(doc),\n"
            "        'fontRefs': sum(len(pg.get_fonts() or []) for pg in doc),\n"
            "        'joined': '\\n'.join((pg.get_text('text') or '') for pg in doc),\n"
            "    }\n"
            "finally:\n"
            "    doc.close()\n"
            "print(json.dumps(out, ensure_ascii=False))\n"
        )
        try:
            proc = subprocess.run(
                [fitz_py, "-W", "ignore", "-c", audit_script, str(p)],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
            info = json.loads(proc.stdout)
            page_count = int(info.get("pageCount", 0))
            font_refs = int(info.get("fontRefs", 0))
            joined = str(info.get("joined", ""))
        except Exception as sub_exc:
            return {
                "passed": False,
                "path": str(p),
                "fileSizeBytes": size_b,
                "pageCount": 0,
                "embeddedFontRefs": 0,
                "tempTokenCount": 0,
                "forbiddenHits": [],
                "issues": [f"PyMuPDFサブプロセス監査エラー: {sub_exc}"],
            }

    if page_count < 3:
        issues.append(f"ページ数不足 ({page_count} < 3)")

    if font_refs <= 0:
        issues.append("埋め込みフォント参照が0件です")

    forbidden_hits: list[str] = [tok for tok in _FORBIDDEN_PDF_TOKENS if tok in joined]
    if _NAN_RE.search(joined):
        forbidden_hits.append("NaN")
    if forbidden_hits:
        issues.append(f"禁止/デバッグ文字列を検出: {', '.join(forbidden_hits)}")

    temp_matches = _TEMP_TOKEN_RE.findall(joined)
    temp_count = len(temp_matches)
    expected_rooms = len((winter_res or {}).get("rooms") or [])
    if expected_rooms > 0 and temp_count < expected_rooms:
        issues.append(f"室温ラベル描画数が不足 ({temp_count} < 室数 {expected_rooms})")

    return {
        "passed": len(issues) == 0,
        "path": str(p),
        "fileSizeBytes": size_b,
        "pageCount": page_count,
        "embeddedFontRefs": font_refs,
        "tempTokenCount": temp_count,
        "expectedMinTempTokens": expected_rooms,
        "forbiddenHits": forbidden_hits,
        "issues": issues,
    }


def _story_bbox_overlap_m2(b1: list[float], b2: list[float]) -> float:
    ox = max(0.0, min(float(b1[2]), float(b2[2])) - max(float(b1[0]), float(b2[0])))
    oy = max(0.0, min(float(b1[3]), float(b2[3])) - max(float(b1[1]), float(b2[1])))
    return (ox * oy) / 1.0e6


def run_three_stage_crosscheck(
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    model: Any,
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    plot_plan: dict[str, Any] | None,
    *,
    pdf_path: str | Path | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run unconditional 3-stage cross-check across geometry/envelope, physics/airflow, and plot/PDF."""
    params = params or {}
    asm = building_ir.get("assembly") or {}
    stories = [s for s in (asm.get("stories") or []) if s.get("kind") in ("floor", "attic", None)]
    st1 = next((s for s in stories if str(s.get("id") or "") == "1F"), stories[0] if stories else None)
    st2 = next((s for s in stories if str(s.get("id") or "") == "2F"), None)

    spec = (winter_res or {}).get("baqoolSpec") or {}
    raw_res = (winter_res or {}).get("baqoolRawResult") or {}
    crawl_blocks = (winter_res or {}).get("crawlspaceBlocks") or []
    n_crawl = len(crawl_blocks)
    spec_rooms = list(spec.get("rooms") or [])
    ext_map = ((spec.get("heat") or {}).get("exterior") or {}) if spec else {}

    # ------------------------------------------------------------------
    # Stage 1: Geometry, Envelope & Sash Parity
    # ------------------------------------------------------------------
    s1_checks: list[dict[str, Any]] = []

    # 1a. Exterior wall perimeter sanity (catches L-shaped bbox double-counting)
    if ext_map and stories:
        total_spec_wall = sum(float((v.get("wall") or [0.0])[0]) for v in ext_map.values() if isinstance(v, dict))
        perim_env_wall = 0.0
        for st in stories:
            bb_s = st.get("bbox")
            if bb_s and len(bb_s) == 4:
                w_m = max(0.5, (float(bb_s[2]) - float(bb_s[0])) / 1000.0)
                d_m = max(0.5, (float(bb_s[3]) - float(bb_s[1])) / 1000.0)
                ch_m = max(2.0, float(st.get("ceilingHeightMm") or 2400.0) / 1000.0)
                perim_env_wall += 2.0 * (w_m + d_m) * ch_m
        ratio_wall = total_spec_wall / max(perim_env_wall, 1.0)
        ok_wall = ratio_wall <= 1.35
        s1_checks.append(_make_check(
            "exterior_wall_perimeter_ratio",
            ok_wall,
            "error" if not ok_wall else "ok",
            f"外壁面積比 {ratio_wall:.2f}x (spec {total_spec_wall:.1f}㎡ / 外周包絡 {perim_env_wall:.1f}㎡)",
            {"specWallM2": round(total_spec_wall, 2), "envelopePerimWallM2": round(perim_env_wall, 2), "ratio": round(ratio_wall, 3)},
        ))

    # 1b. Inter-story 1F <-> 2F overlap ratio (catches page-center misregistration)
    if st1 and st2 and st1.get("bbox") and st2.get("bbox"):
        b1_s, b2_s = st1["bbox"], st2["bbox"]
        a1_b = max(0.5, (float(b1_s[2]) - float(b1_s[0])) * (float(b1_s[3]) - float(b1_s[1])) / 1.0e6)
        a2_b = max(0.5, (float(b2_s[2]) - float(b2_s[0])) * (float(b2_s[3]) - float(b2_s[1])) / 1.0e6)
        ov_12 = _story_bbox_overlap_m2(b1_s, b2_s)
        ov_ratio = ov_12 / max(min(a1_b, a2_b), 0.5)
        ok_ov = ov_ratio >= 0.70
        s1_checks.append(_make_check(
            "inter_story_overlap_ratio",
            ok_ov,
            "error" if not ok_ov else "ok",
            f"1F-2F 重複率 {ov_ratio * 100.0:.1f}% ({ov_12:.1f}㎡)",
            {"overlapM2": round(ov_12, 2), "minStoryBboxM2": round(min(a1_b, a2_b), 2), "ratio": round(ov_ratio, 3)},
        ))

    # 1c. Sash assignment parity & phantom-window guard
    sashes = list(uval.get("sashes") or [])
    if sashes and ext_map:
        conf_win_m2 = sum(float(s.get("area_m2") or 0.0) for s in sashes)
        spec_win_m2 = sum(
            float(w.get("area") or 0.0)
            for v in ext_map.values()
            if isinstance(v, dict)
            for w in (v.get("windows") or [])
        )
        rel_diff = abs(spec_win_m2 - conf_win_m2) / max(conf_win_m2, 0.1)
        owned_cnt = sum(1 for s in sashes if s.get("ownerRoomRef"))
        all_owned = owned_cnt >= len(sashes) * 0.90
        ok_sash = rel_diff <= 0.12 if all_owned else (spec_win_m2 <= conf_win_m2 * 1.40)
        s1_checks.append(_make_check(
            "sash_assignment_parity",
            ok_sash,
            "error" if not ok_sash else "ok",
            f"サッシュ面積 spec {spec_win_m2:.2f}㎡ / 確定 {conf_win_m2:.2f}㎡ (乖離 {rel_diff * 100.0:.1f}%, 所有特定 {owned_cnt}/{len(sashes)})",
            {"specWinM2": round(spec_win_m2, 2), "confirmedWinM2": round(conf_win_m2, 2), "relDiff": round(rel_diff, 3), "ownedCount": owned_cnt, "totalSashes": len(sashes)},
        ))

    # 1d. Strict 玄関 vs ホール separation check on 1F
    w_rooms = list((winter_res or {}).get("rooms") or [])
    r1_w = [r for r in w_rooms if str(r.get("story") or "") == "1F"]
    merged_gh = [r["name"] for r in r1_w if ("玄関" in str(r.get("name") or "") and "ホール" in str(r.get("name") or ""))]
    ok_gh = len(merged_gh) == 0
    s1_checks.append(_make_check(
        "entrance_hall_separation",
        ok_gh,
        "error" if not ok_gh else "ok",
        "1F 玄関・ホール分離OK" if ok_gh else f"1F 玄関とホールが統合されています: {merged_gh}",
    ))

    # 1e. 2F setback exclusion check (2F indoor floor area must not vastly exceed 1F + cantilever)
    r2_w = [r for r in w_rooms if str(r.get("story") or "") == "2F"]
    if r1_w and r2_w:
        a1_tot = sum(float(r.get("areaM2") or 0.0) for r in r1_w)
        a2_tot = sum(float(r.get("areaM2") or 0.0) for r in r2_w)
        ok_sb = a2_tot <= a1_tot * 1.18 + 2.0
        s1_checks.append(_make_check(
            "setback_2f_exclusion",
            ok_sb,
            "error" if not ok_sb else "ok",
            f"延床整合 1F {a1_tot:.2f}㎡ / 2F {a2_tot:.2f}㎡",
            {"area1FM2": round(a1_tot, 2), "area2FM2": round(a2_tot, 2)},
        ))

    s1_passed = all(c["passed"] for c in s1_checks if c["severity"] == "error")

    # ------------------------------------------------------------------
    # Stage 2: Physics, Airflow, Backflow & Energy Balance
    # ------------------------------------------------------------------
    s2_checks: list[dict[str, Any]] = []
    if winter_res and raw_res:
        openings_raw = list(raw_res.get("openings") or [])
        pruned_bf = list(winter_res.get("backflowPrunedGrilles") or [])

        # 2a. Zero active 1F supply grille downward backflow
        bf_active: list[dict[str, Any]] = []
        for fl in openings_raw:
            if "床ガラリ" in str(fl.get("name") or "") and float(fl.get("m3h") or 0.0) > 1.0:
                s_n, d_n = int(fl.get("from", 0)), int(fl.get("to", 0))
                if s_n > n_crawl and 1 <= d_n <= n_crawl:
                    bf_active.append({"from": fl.get("fromName"), "to": fl.get("toName"), "m3h": round(float(fl["m3h"]), 1)})
        ok_bf = len(bf_active) == 0
        s2_checks.append(_make_check(
            "zero_1f_grille_backflow",
            ok_bf,
            "error" if not ok_bf else "ok",
            f"1F床ガラリ逆流 {len(bf_active)}件 (自動除外 {len(pruned_bf)}件)",
            {"activeBackflow": bf_active, "autoPrunedCount": len(pruned_bf), "autoPruned": pruned_bf},
        ))

        # 2b. No 1F supply grille inside the 1F return-grille hall on 2-story plans
        if st2 is not None and spec.get("openings"):
            ret_nos = {
                int(ro.get("to", 0))
                for ro in (spec["openings"].get("return_openings") or [])
                if int(ro.get("to", 0)) > n_crawl
            }
            fg_in_ret = [
                fg for fg in (spec["openings"].get("floor_grilles") or [])
                if int(fg.get("to", fg.get("room_no", 0))) in ret_nos
            ]
            ok_ret = len(fg_in_ret) == 0
            s2_checks.append(_make_check(
                "no_return_room_supply_grille",
                ok_ret,
                "error" if not ok_ret else "ok",
                "リタン室(1Fホール)への供給床ガラリ誤配置なし" if ok_ret else f"リタン室に供給床ガラリ {len(fg_in_ret)}件あり",
                {"returnRoomNos": sorted(ret_nos), "conflictingGrilles": fg_in_ret},
            ))

        # 2c. ① 給気室 encloses plotPlan returnGrille (<= 150 mm tolerance)
        rg_pp = (plot_plan or {}).get("returnGrille") or {}
        cb1 = next((b for b in crawl_blocks if int(b.get("no", 0)) == 1), None)
        if cb1 and cb1.get("bbox") and rg_pp.get("xy") and len(rg_pp["xy"]) >= 2:
            b_c1 = cb1["bbox"]
            rx_g, ry_g = float(rg_pp["xy"][0]), float(rg_pp["xy"][1])
            dx_c1 = max(0.0, float(b_c1[0]) - rx_g, rx_g - float(b_c1[2]))
            dy_c1 = max(0.0, float(b_c1[1]) - ry_g, ry_g - float(b_c1[3]))
            off_mm = (dx_c1 * dx_c1 + dy_c1 * dy_c1) ** 0.5
            ok_c1 = off_mm <= 150.0
            s2_checks.append(_make_check(
                "supply_chamber_under_return",
                ok_c1,
                "error" if not ok_c1 else "ok",
                f"①給気室↔リタンガラリ芯ズレ {off_mm:.0f} mm",
                {"offsetMm": round(off_mm, 1), "chamberBbox": b_c1, "returnGrilleXy": rg_pp["xy"]},
            ))

        # 2d. Nodal airflow mass conservation (|Σ Q_in - Σ Q_out| <= 0.6 m³/h)
        q_in_map: dict[int, float] = defaultdict(float)
        q_out_map: dict[int, float] = defaultdict(float)
        for fl in openings_raw:
            qv = float(fl.get("m3h") or 0.0)
            s_n, d_n = int(fl.get("from", 0)), int(fl.get("to", 0))
            if s_n > 0:
                q_out_map[s_n] += qv
            if d_n > 0:
                q_in_map[d_n] += qv
        max_imb = 0.0
        worst_node = None
        for r_s in spec_rooms:
            no_i = int(r_s.get("no", 0))
            if no_i <= 0:
                continue
            imb = abs(q_in_map[no_i] - q_out_map[no_i])
            if imb > max_imb:
                max_imb = imb
                worst_node = f"{no_i}:{r_s.get('name')}"
        ok_mass = max_imb <= 0.6
        s2_checks.append(_make_check(
            "nodal_mass_conservation",
            ok_mass,
            "error" if not ok_mass else "ok",
            f"最大節点風量収支誤差 {max_imb:.2f} m³/h" + (f" ({worst_node})" if worst_node else ""),
            {"maxImbalanceM3h": round(max_imb, 3), "worstNode": worst_node},
        ))

        # 2e. Energy balance / specific heating load sanity (10..65 W/m² at winter design day)
        load_w = float(winter_res.get("totalLoadW") or raw_res.get("heatingLoad") or 0.0)
        tot_floor_m2 = max(1.0, sum(float(r.get("areaM2") or 0.0) for r in w_rooms))
        w_per_m2 = load_w / tot_floor_m2
        ok_en = load_w > 0.0 and 10.0 <= w_per_m2 <= 65.0
        s2_checks.append(_make_check(
            "energy_balance_consistency",
            ok_en,
            "error" if not ok_en else "ok",
            f"暖房負荷 {load_w:.0f} W ({w_per_m2:.1f} W/㎡, 延床 {tot_floor_m2:.1f}㎡)",
            {"heatingLoadW": round(load_w, 1), "totalFloorM2": round(tot_floor_m2, 2), "wPerM2": round(w_per_m2, 2)},
        ))

        # 2f. Thermal comfort & BAQOOL out-of-scope audit (informational/warning — never hides cold rooms!)
        h_min = float(winter_res.get("habitableMinMacroC") or 0.0)
        h_sp = float(winter_res.get("habitableSpreadMacroC") or 0.0)
        excl_2f = list(winter_res.get("excluded2FChases") or [])
        guidance = winter_res.get("heatSourceGuidance")
        ok_comf = h_min >= 20.0 and h_sp <= 3.5
        s2_checks.append(_make_check(
            "thermal_comfort_audit",
            ok_comf,
            "warning" if not ok_comf else "ok",
            f"対象居室最低 {h_min:.2f}℃ / 温度差 {h_sp:.2f}K / 対象外2F {len(excl_2f)}室",
            {
                "habitableMinMacroC": round(h_min, 2),
                "habitableSpreadMacroC": round(h_sp, 2),
                "excluded2FCount": len(excl_2f),
                "heatSourceGuidance": guidance,
            },
        ))

    s2_passed = all(c["passed"] for c in s2_checks if c["severity"] == "error")

    # ------------------------------------------------------------------
    # Stage 3: Plot QA & Rendered PDF Deliverable Audit
    # ------------------------------------------------------------------
    s3_checks: list[dict[str, Any]] = []
    if plot_plan is not None:
        qa_p = plot_plan.get("qa") or {}
        ok_qa = bool(qa_p.get("passed"))
        s3_checks.append(_make_check(
            "plot_qa_passed",
            ok_qa,
            "error" if not ok_qa else "ok",
            "プロット作図QA全項目合格" if ok_qa else f"プロットQA要確認: {'; '.join(qa_p.get('reasons') or [])}",
            {
                "columnCollisions": qa_p.get("columnCollisions"),
                "footingOpeningOffWallCount": qa_p.get("footingOpeningOffWallCount"),
                "forbiddenGrilleCount": qa_p.get("forbiddenGrilleCount"),
                "outOfHeatedFloorCount": qa_p.get("outOfHeatedFloorCount"),
                "chasePass008All": qa_p.get("chasePass008All"),
            },
        ))

    if pdf_path is not None:
        pdf_aud = audit_rendered_pdf(pdf_path, winter_res=winter_res, summer_res=summer_res)
        s3_checks.append(_make_check(
            "pdf_visual_and_text_audit",
            pdf_aud["passed"],
            "error" if not pdf_aud["passed"] else "ok",
            (
                f"納品PDF検証OK ({pdf_aud['pageCount']}p, {pdf_aud['fileSizeBytes'] // 1024}KB, 温度表記 {pdf_aud['tempTokenCount']}件)"
                if pdf_aud["passed"]
                else f"納品PDF要確認: {'; '.join(pdf_aud['issues'])}"
            ),
            pdf_aud,
        ))

    s3_passed = all(c["passed"] for c in s3_checks if c["severity"] == "error")

    all_errors = [
        f"[{st_lbl}] {c['name']}: {c['detail']}"
        for st_lbl, clist in (
            ("Stage1", s1_checks),
            ("Stage2", s2_checks),
            ("Stage3", s3_checks),
        )
        for c in clist
        if (not c["passed"]) and c["severity"] == "error"
    ]
    all_warnings = [
        f"[{st_lbl}] {c['name']}: {c['detail']}"
        for st_lbl, clist in (
            ("Stage1", s1_checks),
            ("Stage2", s2_checks),
            ("Stage3", s3_checks),
        )
        for c in clist
        if (not c["passed"]) and c["severity"] == "warning"
    ]

    return {
        "schema": "baqool-3stage-crosscheck/1",
        "passed": s1_passed and s2_passed and s3_passed,
        "stage1_geometry_envelope": {"label": "図面・外皮・開口部整合チェック", "passed": s1_passed, "checks": s1_checks},
        "stage2_physics_airflow": {"label": "熱・気流物理・器具逆流チェック", "passed": s2_passed, "checks": s2_checks},
        "stage3_plot_and_pdf_deliverable": {"label": "作図QA・視覚オーバーレイ・納品ゲートチェック", "passed": s3_passed, "checks": s3_checks},
        "errorCount": len(all_errors),
        "warningCount": len(all_warnings),
        "errors": all_errors,
        "warnings": all_warnings,
    }
