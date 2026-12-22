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
   - Crawlspace hierarchy: `① 給気室` (`910×910mm`, `0.83 m²`, `FP板 t=100mm`, `ext=None`, 0 mm plot↔sim parity), `② 熱源室` (localized `4.3〜8.5 m²`), `③〜k 床下` (2-level openings, BFS connectivity, zero `①` leak).
   - Exact Rust polygon serialization (`assembly.rs`), oversized/L-shaped `1F` `LDK` splitting into up to 3 compact zones linked by 4-strip doorless `開放境界`, corner room separation (`洋室A` etc.) ignoring parenthetical notes, `玄関・ホール` sub-polygon preservation (no union-bbox bloat or grey X over `① 給気室`).
   - Opaque bold block-division borders drawn ON TOP of CAD underlay matching legend (`1F` blue `width=6`, `2F` green `width=6`, `③〜k 床下` red `width=6`, `① 給気室` blue `width=7`, `② 熱源室` red `width=7`).
2. **[Physics, Envelope, and Harsh-Condition Verification](references/physics_and_envelope.md)**
   - Strict 6-input manifest, YKK sash decoder, `基礎A/B` 10% guard, `下屋`/`外気床` separation.
   - Excel-parity coupled thermal/airflow model: **no exterior chase heat-loss node**, **horizontal 3-equal-area (`A/3`) room subzones** (`(T0+T1+T2)/3`, no vertical/window-sliver split).
   - Vertical chases `>= 0.08 m²` net interior area (`D105` interior, `D120` exterior per PPTX Slide 74, `D60`, triangular `PS` dual-use).
   - Underfloor cooling/dry strictly forbidden; `2F` main AC + `1F` aux AC (`2.0 kW+`) thermostat clamp; 4-case winter/summer stress matrix.
3. **[Plot Drafting, Legend Standards, and QA Gates](references/plot_drafting_and_qa.md)**
   - 4 legend profiles (`floor_radiator_2f`, `floor_radiator_1f`, `floor_ac_2f`, `floor_ac_1f`), allowed/banned grilles (`YV-15079`/`YV-7560` only), inspection hatches, `リタンガラリ 600角` + `1F` exterior `給気口 150Φ×2`, `2F` `VB-GE150P` snow-duct vertical stacking, `外気に接する床`.
   - Authentic full-bleed A3 `1:50` CAD sheet layout (zero AI dashboard slop), `plotPlan.qa` hard thresholds, and mandatory PDF visual inspection.

## Mandatory Release & QA Gate

Never report a task complete until ALL checks pass:

1. **Automated checks**: `cargo clippy --workspace --all-targets -- -D warnings` (when Rust touched), `cargo test --workspace`, `python3 -m unittest discover -s plugins/sen_sim -p "test_*.py" -v`, and Tier-2 solver regression.
2. **`plotPlan.qa.passed == true`** for shipping plots (`columnCollisions == 0`, `wallSnapMaxErrMm <= 5.0`, `footingOpeningOffWallCount == 0`, `forbiddenGrilleCount == 0`, `outOfHeatedFloorCount == 0`, `chasePass008All == true`).
3. **Visual PDF QA (`read_file`)**: open rendered PDF pages and verify real CAD linework visible, zero tofu/clipping/overlaps, exact wall-hugging block polygons, crisp bold block borders over CAD lines, clean `①給気室`/`②熱源室`, and zero grey X-hatch over `①給気室` or `ホール`.
4. **Hygiene**: confirm zero customer PII in tracked files and zero writes on Google Shared Drive.
