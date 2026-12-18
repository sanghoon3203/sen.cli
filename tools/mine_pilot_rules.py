#!/usr/bin/env python3
"""Read-only BAQOOL CAD Corpus Pilot Miner for `ロゴスホーム` & `豊栄建設` (50 drawings/pairs).

Safety guarantees:
1. NEVER writes, creates, modifies, or deletes anything under `/Users/kimsanghoon/Library/CloudStorage`.
2. Hashes every project and filename (`sha256[:12]`) so zero homeowner PII or addresses ever enter outputs.
3. Invokes `sen diff` (pair mode) and `sen diff --overlay` (single completed sheet mode) to synthesize
   `profiles/learned_drafting_rules.json`.
"""
from __future__ import annotations

import hashlib
import json
import os
import statistics
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SEN_BIN = REPO_ROOT / "target" / "release" / "sen"
CORPUS_ROOT = Path("/Users/kimsanghoon/Library/CloudStorage/GoogleDrive-kim@baqool.jp/공유 드라이브/BAQOOL")
OUT_LOCAL = REPO_ROOT / ".local_corpus"
OUT_PROFILE = REPO_ROOT / "profiles" / "learned_drafting_rules.json"
OUT_EMBEDDED_GRAMMAR = REPO_ROOT / "crates" / "sen-engine" / "assets" / "drafting-grammar.json"


def _safe_write_text(path: Path, content: str) -> None:
    resolved = str(path.expanduser().resolve())
    assert "/CloudStorage/" not in resolved and "공유 드라이브" not in resolved, (
        f"SAFETY VIOLATION: Refusing to write inside CloudStorage: {resolved}"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _anon_id(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _run_sen(args: list[str], timeout: int = 25) -> dict[str, Any] | None:
    try:
        cp = subprocess.run([str(SEN_BIN)] + args, capture_output=True, text=True, timeout=timeout, check=False)
        if cp.returncode != 0 or not cp.stdout.strip():
            return None
        return json.loads(cp.stdout)
    except Exception:
        return None


def _is_cad(p: Path) -> bool:
    n = p.name.lower()
    return (
        p.is_file()
        and n.endswith((".jww", ".jwc"))
        and not p.name.startswith(".")
        and "自動保存" not in p.name
    )


def _find_project_items(builder: str, dirs: list[Path], limit: int) -> list[dict[str, Any]]:
    """Collect anonymized pair or overlay tasks for a builder from 1-2 depth folders."""
    tasks: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()

    def scan_proj(proj_dir: Path) -> None:
        if len(tasks) >= limit:
            return
        root_cads = sorted([f for f in proj_dir.iterdir() if _is_cad(f)])
        subdirs = sorted([d for d in proj_dir.iterdir() if d.is_dir() and not d.name.startswith(".")])

        # Also inspect 1 extra nesting level (e.g. Logos regional branch folder) if no CADs directly in proj_dir
        if not root_cads and subdirs and all("依頼" not in d.name and "mail" not in d.name.lower() for d in subdirs):
            first_has_cads = any(any(_is_cad(x) for x in sd.iterdir()) for sd in subdirs[:3] if sd.is_dir())
            if not first_has_cads:
                return

        irai_dirs = [d for d in subdirs if "依頼" in d.name]
        mail_dirs = [d for d in subdirs if "mail" in d.name.lower()]
        dated_dirs = [d for d in subdirs if d not in irai_dirs and d not in mail_dirs]

        # Priority 1: Before (依頼 / earlier dated) -> After (mail / root final) 1階/換気 plot pair
        paired = False
        if irai_dirs and mail_dirs:
            b_cads = [f for d in irai_dirs for f in sorted(d.iterdir()) if _is_cad(f) and ("1階" in f.name or "換気" in f.name or "プロット" in f.name or "02." in f.name)]
            a_cads = [f for d in mail_dirs for f in sorted(d.iterdir()) if _is_cad(f) and ("1階" in f.name or "換気" in f.name or "プロット" in f.name or "02." in f.name)]
            if b_cads and a_cads:
                tasks.append({"builder": builder, "mode": "pair", "projHash": _anon_id(str(proj_dir)), "before": b_cads[0], "after": a_cads[-1]})
                paired = True

        if not paired and root_cads and (dated_dirs or irai_dirs):
            # Compare earlier dated/依頼 1F or ventilation JWW against root final JWW
            pool_before = [f for d in (dated_dirs + irai_dirs) for f in sorted(d.iterdir()) if _is_cad(f)]
            after_cand = next((f for f in root_cads if "換気" in f.name or "プロット" in f.name), None) or next(
                (f for f in root_cads if "1階" in f.name or "02." in f.name), None
            )
            if after_cand and pool_before:
                key_tok = "換気" if ("換気" in after_cand.name or "プロット" in after_cand.name) else ("1階" if "1階" in after_cand.name else "02.")
                before_cand = next((f for f in pool_before if key_tok in f.name), None)
                if before_cand and before_cand != after_cand:
                    tasks.append({"builder": builder, "mode": "pair", "projHash": _anon_id(str(proj_dir)), "before": before_cand, "after": after_cand})
                    paired = True

        if not paired:
            # Priority 2: Completed ventilation / 1F / 2F sheet via single-file overlay audit
            pick = next((f for f in root_cads if "換気" in f.name or "プロット" in f.name), None) or next(
                (f for f in root_cads if "1階" in f.name or "02." in f.name), None
            )
            if not pick and mail_dirs:
                m_cads = [f for d in mail_dirs for f in sorted(d.iterdir()) if _is_cad(f)]
                pick = next((f for f in m_cads if "換気" in f.name or "1階" in f.name or "02." in f.name), m_cads[0] if m_cads else None)
            if pick:
                tasks.append({"builder": builder, "mode": "overlay", "projHash": _anon_id(str(proj_dir)), "file": pick})
                return

            # Nested branch subprojects (e.g. Logos 【完工】 branch -> customer project folder)
            for sd in subdirs:
                if len(tasks) >= limit:
                    break
                sd_cads = sorted([f for f in sd.iterdir() if _is_cad(f)])
                if sd_cads:
                    spick = next((f for f in sd_cads if "換気" in f.name or "1階" in f.name or "02." in f.name), sd_cads[0])
                    h = _anon_id(str(spick))
                    if h not in seen_hashes:
                        seen_hashes.add(h)
                        tasks.append({"builder": builder, "mode": "overlay", "projHash": _anon_id(str(sd)), "file": spick})

    for root in dirs:
        if not root.exists() or len(tasks) >= limit:
            continue
        for pdir in sorted(root.iterdir()):
            if len(tasks) >= limit:
                break
            if pdir.is_dir() and not pdir.name.startswith("."):
                scan_proj(pdir)

    return tasks[:limit]


def _aggregate_builder_profile(builder_name: str, recs: list[dict[str, Any]]) -> dict[str, Any]:
    pair_cnt = sum(1 for r in recs if r["mode"] == "pair")
    overlay_cnt = sum(1 for r in recs if r["mode"] == "overlay")
    scales = Counter()
    layer_ids = Counter()
    layer_names = Counter()
    group_names = Counter()
    strategies = Counter()
    heights = Counter()
    text_colors = Counter()
    line_colors = Counter()
    line_styles = Counter()
    equip_cats = Counter()

    ext_ratios: list[float] = []
    collision_pcts: list[float] = []
    col_right_offsets: list[float] = []
    col_pitches: list[float] = []
    col_subnote_indents: list[float] = []
    leader_orth_pcts: list[float] = []
    leader_diag_pcts: list[float] = []
    overlay_counts: list[int] = []
    solid_counts: list[int] = []
    block_counts: list[int] = []
    slotted_total = 0
    hatched_sq_total = 0
    circ_vents_total = 0
    solid_arrow_lens: list[float] = []
    solid_arrow_wids: list[float] = []
    framed_rates: list[float] = []
    wall_parallel_pcts: list[float] = []

    for r in recs:
        if r.get("overlayStrategy"):
            strategies[r["overlayStrategy"]] += 1
        erg = r.get("ergonomics") or {}
        if erg.get("planScale"):
            scales[str(int(round(float(erg["planScale"]))))] += 1
        overlay_counts.append(int(erg.get("overlayEntityCount", 0)))

        for ly in erg.get("overlayLayers") or []:
            cnt = int(ly.get("count", 0))
            if cnt <= 0:
                continue
            layer_ids[ly["id"]] += 1
            if ly.get("name"):
                layer_names[ly["name"]] += 1
            if ly.get("groupName"):
                group_names[ly["groupName"]] += 1

        typo = erg.get("typography") or {}
        for k, v in (typo.get("paperHeightsMm") or {}).items():
            heights[k] += int(v)
        for k, v in (typo.get("textColors") or {}).items():
            text_colors[k] += int(v)
        for k, v in (typo.get("lineColors") or {}).items():
            line_colors[k] += int(v)
        for k, v in (typo.get("lineStyles") or {}).items():
            line_styles[k] += int(v)

        sp = erg.get("spatialReadability") or {}
        if int(sp.get("totalOverlayTexts", 0)) > 0:
            ext_ratios.append(float(sp.get("exteriorMarginRatio", 0.0)))
            collision_pcts.append(float(sp.get("baseTextCollisionPct", 0.0)))
        for lc in sp.get("legendColumns") or []:
            if lc.get("offsetFromPlanRightPaperMm") is not None:
                col_right_offsets.append(float(lc["offsetFromPlanRightPaperMm"]))
            if lc.get("medianPitchPaperMm") is not None:
                col_pitches.append(float(lc["medianPitchPaperMm"]))
            if lc.get("subnoteIndentPaperMm") is not None:
                col_subnote_indents.append(float(lc["subnoteIndentPaperMm"]))
        ld = sp.get("leaderLines") or {}
        if int(ld.get("count", 0)) >= 5:
            leader_orth_pcts.append(float(ld.get("orthogonalPct", 0.0)))
            leader_diag_pcts.append(float(ld.get("diagonalPct", 0.0)))

        sym = erg.get("symbols") or {}
        solid_counts.append(int(sym.get("solidFillCount", 0)))
        block_counts.append(int(sym.get("blockInstanceCount", 0)))
        for cat in sym.get("equipmentCategories") or []:
            equip_cats[cat] += 1

        gr = erg.get("grammar") or {}
        sm = gr.get("symbolMotifs") or {}
        slotted_total += int(sm.get("slottedGrilles", 0))
        hatched_sq_total += int(sm.get("hatchedSquares", 0))
        circ_vents_total += int(sm.get("circularDuctVents", 0))
        sa = gr.get("solidArrowheads") or {}
        if sa.get("medianLengthMm") is not None:
            solid_arrow_lens.append(float(sa["medianLengthMm"]))
        if sa.get("medianWidthMm") is not None:
            solid_arrow_wids.append(float(sa["medianWidthMm"]))
        fc = gr.get("framedCallouts") or {}
        if int(fc.get("totalCallouts", 0)) > 0:
            framed_rates.append(float(fc.get("rate", 0.0)))
        wa = gr.get("wallAlignment") or {}
        if int(wa.get("measuredCount", 0)) > 0:
            wall_parallel_pcts.append(float(wa.get("parallelPct", 0.0)))

    def med(xs: list[float]) -> float | None:
        return round(statistics.median(xs), 2) if xs else None

    def mean(xs: list[float]) -> float | None:
        return round(statistics.fmean(xs), 2) if xs else None

    # Sort font heights into paper-mm roles based on observed distribution
    top_heights = sorted(((k, v) for k, v in heights.items()), key=lambda kv: -kv[1])
    return {
        "builder": builder_name,
        "sampleCount": len(recs),
        "modeBreakdown": {"pair": pair_cnt, "overlay": overlay_cnt},
        "dominantPlanScales": dict(scales.most_common(4)),
        "overlayTargetStrategies": dict(strategies.most_common(4)),
        "preferredLayers": dict(layer_ids.most_common(8)),
        "preferredLayerNames": dict(layer_names.most_common(8)),
        "preferredGroupNames": dict(group_names.most_common(6)),
        "typographyRules": {
            "paperHeightsMmDistribution": dict(top_heights[:8]),
            "textColorDistribution": dict(text_colors.most_common(6)),
            "lineColorDistribution": dict(line_colors.most_common(8)),
            "lineStyleDistribution": dict(line_styles.most_common(6)),
            "recommendedPaperHeightsMm": {
                "title": 3.5 if "3.5" in heights else 3.0,
                "primaryLegend": 3.0 if heights.get("3.0", 0) >= heights.get("2.5", 0) * 0.4 else 2.5,
                "roomEquipmentTag": 2.5,
                "subnote": 2.0,
            },
        },
        "spatialErgonomics": {
            "medianExteriorMarginTextRatio": med(ext_ratios),
            "meanExteriorMarginTextRatio": mean(ext_ratios),
            "medianBaseTextCollisionPct": med(collision_pcts),
            "medianLegendColumnOffsetFromPlanRightPaperMm": med(col_right_offsets),
            "medianLegendLinePitchPaperMm": med(col_pitches),
            "medianSubnoteIndentPaperMm": med(col_subnote_indents),
            "medianLeaderOrthogonalPct": med(leader_orth_pcts),
            "medianLeaderDiagonal45Pct": med(leader_diag_pcts),
        },
        "symbolPatterns": {
            "medianOverlayEntitiesPerSheet": med([float(x) for x in overlay_counts]),
            "sheetsUsingSolidArrowheads": sum(1 for x in solid_counts if x > 0),
            "sheetsUsingJwwBlocks": sum(1 for x in block_counts if x > 0),
            "equipmentCategoriesObserved": dict(equip_cats.most_common(12)),
            "symbolMotifsTotal": {
                "slottedGrilles": slotted_total,
                "hatchedSquares": hatched_sq_total,
                "circularDuctVents": circ_vents_total,
            },
            "solidArrowheadMedianMm": {
                "length": med(solid_arrow_lens),
                "width": med(solid_arrow_wids),
            },
            "framedCalloutRate": mean(framed_rates),
            "wallParallelAlignmentPct": mean(wall_parallel_pcts),
        },
    }


def main() -> None:
    t0 = time.time()
    hoei_dirs = [
        CORPUS_ROOT / "2026年度/換気プロット図/豊栄建設",
        CORPUS_ROOT / "2025年度/換気プロット図【完工】/豊栄建設",
        CORPUS_ROOT / "2026年度/換気プロット図【完工】/豊栄建設",
    ]
    logos_dirs = [
        CORPUS_ROOT / "2026年度/換気プロット図/ロゴスホーム",
        CORPUS_ROOT / "2026年度/換気プロット図【完工】/ロゴスホーム",
    ]

    hoei_tasks = _find_project_items("豊栄建設", hoei_dirs, 28)
    logos_tasks = _find_project_items("ロゴスホーム", logos_dirs, 22)
    all_tasks = hoei_tasks + logos_tasks
    print(f"Discovered {len(hoei_tasks)} Hoei tasks + {len(logos_tasks)} Logos tasks = {len(all_tasks)} total.")

    records: list[dict[str, Any]] = []
    failures = 0

    for idx, t in enumerate(all_tasks, 1):
        builder = t["builder"]
        if t["mode"] == "pair":
            res = _run_sen(["diff", str(t["before"]), str(t["after"])])
        else:
            res = _run_sen(["diff", "--overlay", str(t["file"])])

        if not res or "error" in res:
            failures += 1
            continue



        rec = {
            "id": idx,
            "builder": builder,
            "projHash": t["projHash"],
            "mode": res.get("mode"),
            "ergonomics": res.get("ergonomics"),
            "layerDeltas": res.get("layerDeltas", []),
        }
        records.append(rec)
        if idx % 10 == 0:
            print(f"  Processed {idx}/{len(all_tasks)} (ok={len(records)}, fail={failures})")

    hoei_recs = [r for r in records if r["builder"] == "豊栄建設"]
    logos_recs = [r for r in records if r["builder"] == "ロゴスホーム"]

    hoei_prof = _aggregate_builder_profile("豊栄建設", hoei_recs)
    logos_prof = _aggregate_builder_profile("ロゴスホーム", logos_recs)
    global_prof = _aggregate_builder_profile("GLOBAL_DEFAULT", records)

    # Also store explicit machine-readable drafting constraints for sen-engine / sen_sim
    learned_db = {
        "schema": "sen-drafting-rules/1",
        "corpusStats": {
            "pilotTargetDrawings": len(all_tasks),
            "decodedSucceeded": len(records),
            "decodedFailed": failures,
            "elapsedSec": round(time.time() - t0, 2),
            "buildersSampled": {"豊栄建設": len(hoei_recs), "ロゴスホーム": len(logos_recs)},
        },
        "globalDefault": global_prof,
        "builders": {
            "豊栄建設": hoei_prof,
            "ロゴスホーム": logos_prof,
        },
        "hardReadabilityGates": {
            "maxBaseTextCollisionPct": 2.0,
            "minLeaderOrthogonalOr45Pct": 75.0,
            "maxLegendColumnXDeviationPaperMm": 1.0,
            "neverTouchArchitecturalCoreLayers": ["0:0", "0:1", "0:2", "0:3", "0:4", "0:5", "0:6", "0:7", "0:A", "0:B", "0:C"],
        },
    }

    _safe_write_text(OUT_LOCAL / "pilot_50_records.json", json.dumps(records, ensure_ascii=False, indent=2))
    payload = json.dumps(learned_db, ensure_ascii=False, indent=2)
    _safe_write_text(OUT_PROFILE, payload)
    _safe_write_text(OUT_EMBEDDED_GRAMMAR, payload)
    print(f"Completed pilot in {learned_db['corpusStats']['elapsedSec']}s! Saved {OUT_PROFILE} and synced {OUT_EMBEDDED_GRAMMAR}")


if __name__ == "__main__":
    main()
