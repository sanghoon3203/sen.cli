---
name: baqool-pro
description: BAQOOL passive ventilation/heating/cooling plot drafting, polygon block zoning (ブロック付け), crawlspace layout, bold-border SIM PDF rendering, and strict coupled thermal simulation workflow. Use when drafting BAQOOL plots, auditing 1F/2F/foundation block zoning, running sen_sim v2 simulations, or verifying deliverables.
---

# BAQOOL Pro Skillbook

Read `plugins/sen_sim/data/baqool_standards.json` before drafting or simulating. That file is the single source of truth for the 4 legend profiles, allowed grille models, mandatory capacities, symbol colors, and exclusions. Never rely on memory for numerical limits.

## Non-Negotiable Core Rules

1. **Protect originals & zero trace**: Never modify customer source drawings, `simul full auto/`, or Google Shared Drive files (`SHARED_DRIVE_ZERO_TRACE`). Run batch verification against local read-only copies and write outputs strictly outside shared drives / inside gitignored folders.
2. **Zero PII**: Never write customer names, addresses, or project-specific coordinates into code, comments, tests, or skillbook docs.
3. **Never guess inputs**: Require `inputGate.status == "VERIFIED_COMPLETE"` (all 6 mandatory inputs confirmed, zero unconfirmed window U-values) before issuing a final `SIM結果.pdf`. Use `"preview": true` strictly for draft/test verification.
4. **PDF designer-review gate**: If any habitable room is `< 20.0℃` or habitable room spread is `> 3.5℃`, stop and report/consult the designer instead of silently shipping a final deliverable.

## Standard End-to-End CLI Workflow

Never write one-off coordinate scripts. Always run through the universal `sen loop` CLI and `plugins/sen_sim/cli_plugin.py`:

```bash
./target/release/sen loop 1f.jwc --extra 2f.jwc --extra elev.jwc \
  --plugin "python3 plugins/sen_sim/cli_plugin.py" \
  --out out_sim.jww --companion-dir companions --report report.json \
  --params '{"city":"札幌","mode":"both","heatSource":"floor_ac","plotJwwCompanion":true,"plotPdfOut":"01_BAQOOL_換気暖房プロット図.pdf","proofPdfOut":"02_外皮抽出エビデンス_Proof.pdf","pdfOut":"03_BAQOOL_SIM結果.pdf","xlsxOut":"03_BAQOOL_SIM結果.xlsx"}'
```

- **Strict gate pass**: run with `"preview": false` first to record `strictStatus` (`VERIFIED_COMPLETE` vs `INPUT_INCOMPLETE`) and `proofPdfOut`.
- **Stage 1 (`Stage1_Recommend_ABC`)**: generates `床ガラリ` candidates `A`/`B`/`C` and companion sheet `sim_recommend_abc.jww` without modifying originals.
- **Stage 2 (`Stage2_Applied_<opt>`)**: after designer selection, drafts grilles in Pass 1, verifies committed grilles in Pass 2, and emits final `SIM結果.jww` / `検算.xlsx` / `SIM結果.pdf`.

## Skillbook Reference Chapters

Read the relevant chapter before executing each phase:

1. **[Block Zoning (`ブロック付け`), Crawlspace, and Bold-Border PDF](references/block_zuke_and_crawlspace.md)**
   - Crawlspace hierarchy: `① 給気室` (**UNCONDITIONALLY directly underneath `1F` `リタンガラリ`**, `910×910mm`, `0.83 m²`, `FP板 t=100mm`, `ext=None`, 0 mm plot↔sim parity — never shifted away from `リタンガラリ` to touch `② 熱源室`), `② 熱源室` (localized `4.3〜8.5 m²`), `③〜k 床下` (`布基礎` `人通口` span schedule `3640→910×2`, `2730→600+910`, `1820→910×1`, `910→600×1`, `J=0.7`, BFS connectivity, zero `①` leak).
   - Strict `玄関` vs `ホール` separation (never merged; coupled via 4-strip `開放境界`; only `玄関` `土間` excluded from heated crawlspace), and strict `2F` setback (`1F下屋`) exclusion so `2F` rooms never flood onto empty lower-roof space above `1F 玄関`.
   - Exact Rust polygon serialization (`assembly.rs`), oversized/L-shaped `1F` `LDK` splitting into up to 3 compact zones linked by 4-strip doorless `開放境界`, corner room separation (`洋室A` etc.) ignoring parenthetical notes.
   - Opaque bold block-division borders drawn ON TOP of CAD underlay matching legend (`1F` blue `width=6`, `2F` green `width=6`, `③〜k 床下` red `width=6`, `① 給気室` blue `width=7`, `② 熱源室` red `width=7`).
2. **[Physics, Envelope, and Harsh-Condition Verification](references/physics_and_envelope.md)**
   - Strict 6-input manifest, YKK sash decoder, `基礎A/B` 10% guard, `下屋`/`外気床` separation.
   - Honest defaults: winter `-5.0℃` outdoor, `② 熱源室 30.0℃`, `0 W` internal heat gains, cold-climate floor AC defrost derating (`×0.85`), directional AC blow weighting, Sandberg nodal local mean age-of-air (`換気 1/τ [回/h]`), JMA 1991–2020 August daily max summer normals (`札幌 26.5℃`), zero underground cooling bonus (`T_g = T_out`), and closed-door bedroom overheat check (`> 27.5℃`).
   - Excel-parity coupled thermal/airflow model: **no exterior chase heat-loss node**, **horizontal 3-equal-area (`A/3`) room subzones** (`(T0+T1+T2)/3`, no vertical/window-sliver split).
   - Vertical chases `>= 0.08 m²` net interior area (`D105` interior, `D120` exterior per PPTX Slide 74, `D60`, triangular `PS` dual-use).
   - Underfloor cooling/dry strictly forbidden; `2F` main AC + `1F` aux AC (`2.0 kW+`) adaptive thermostat clamp; 4-case winter/summer stress matrix.
3. **[Plot Drafting, Attached-PDF Heatmap Overlay, and QA Gates](references/plot_drafting_and_qa.md)**
   - **Attached-PDF Direct Heatmap & Age-of-Air Overlay**: whenever a `.pdf` is provided, prepend self-contained Winter (`17–20–23℃`) and Summer (`24–26–28℃`) diverging `/BM /Multiply` room-polygon heatmap sheets directly on the user's original plan with borderless centered `室名 / XX.X℃ / 換気 1/τ` labels, `↑↓` grille `m³/h`, `UC` doorway `m³/h`, and bottom colorbar + 3-line summary so back-page tables are optional.
   - 4 legend profiles (`floor_radiator_2f`, `floor_radiator_1f`, `floor_ac_2f`, `floor_ac_1f`), allowed/banned grilles (`YV-15079`/`YV-7560` only), inspection hatches, `リタンガラリ 600角` + `1F` exterior `給気口 150Φ×2`, `2F` `VB-GE150P` snow-duct vertical stacking, `外気に接する床`.
   - Authentic full-bleed A3 `1:50` CAD sheet layout (zero AI dashboard slop), `plotPlan.qa` hard thresholds, and mandatory PDF visual inspection.

## Mandatory Release & QA Gate

Never report a task complete until ALL checks pass:

1. **Automated checks**: `cargo clippy --workspace --all-targets -- -D warnings` (when Rust touched), `cargo test --workspace`, `python3 -m unittest discover -s plugins/sen_sim -p "test_*.py" -v`, and Tier-2 solver regression.
2. **Mandatory End-of-Workflow 3-Stage Cross-Check (`results["threeStageCrossCheck"]["passed"] == true`)**: automatically executed inside `cli_plugin.py:run_plugin` and re-run after PDF overlay prepending in `ingest_any.py` (`run_unified_drawing_pipeline`, `run_from_agent_reading`):
   - **Stage 1 (`stage1_geometry_envelope`)**: exterior-wall perimeter ratio (`<= 1.35x`), `1F↔2F` overlap (`>= 70%`), sash assignment parity (`±12%`, zero phantom fallback windows), strict `玄関` vs `ホール` separation, and `2F` setback exclusion.
   - **Stage 2 (`stage2_physics_airflow`)**: zero active `1F` floor-grille downward backflow (`room -> crawlspace > 1.0 m³/h`, with automatic self-healing), zero `1F` supply grilles in the `リタンガラリ` return hall on 2-story plans, `① 給気室` enclosing `returnGrille`, nodal airflow mass conservation (`<= 0.6 m³/h`), specific heating load sanity (`10–65 W/m²`), and BAQOOL out-of-scope comfort audit.
   - **Stage 3 (`stage3_plot_and_pdf_deliverable`)**: `plotPlan.qa.passed == true` plus `audit_rendered_pdf` checking file integrity, embedded fonts, rendered room temperature labels, and zero forbidden debug/AI-slop tokens (`media_1798`, `信頼度`, `UNCALIBRATED`, `NaN`, `None°C`).
3. **`plotPlan.qa.passed == true`** for shipping plots (`columnCollisions == 0`, `wallSnapMaxErrMm <= 5.0`, `footingOpeningOffWallCount == 0`, `forbiddenGrilleCount == 0`, `outOfHeatedFloorCount == 0`, `chasePass008All == true`).
4. **Visual PDF QA (`read_file`)**: open rendered PDF pages and verify real CAD linework visible, zero tofu/clipping/overlaps, exact wall-hugging block polygons, crisp bold block borders over CAD lines, clean `①給気室`/`②熱源室`, and zero grey X-hatch over `①給気室` or `ホール`.
5. **Hygiene**: confirm zero customer PII in tracked files and zero writes on Google Shared Drive.
