---
name: baqool-pro
description: BAQOOL ventilation/heating/cooling plot drafting and strict thermal simulation workflow using official legend standards, foundation footing-opening plots, and harsh-condition verification. Use when creating BAQOOL plot drawings, reviewing 1F/2F/foundation layouts, or running sen_sim v2 simulations.
---

# BAQOOL pro workflow

Read `plugins/sen_sim/data/baqool_standards.json` before drafting or simulating. That file holds the 4 legend profiles, allowed grille models, mandatory capacities, symbol colors, and exclusions. Do not copy rules from memory.

## Hard rules

1. Protect originals. Never modify customer source drawings, `simul full auto/`, or Google Drive files. Write all customer outputs under a gitignored workspace folder.
2. Pick the matching legend profile from `baqool_standards.json` (`floor_radiator_2f`, `floor_radiator_1f`, `floor_ac_2f`, `floor_ac_1f`). Draw only that profile's symbols and colors.
3. Floor grilles: use `YV-15079` (solid red bar) and `YV-7560` (hollow red bar) only. Never use `YV-7530`, `YV-9027`, or `90x274`. Never place grilles in `玄関`, `土間`, `ポーチ`, `バルコニー`, `ベランダ`, `浴室`, `UB`, or any `外気に接する床`. Place grilles strictly inside the heated room floor, 50 mm off the wall.
4. Inspection hatches: place `床下点検口 600角` (green X) directly in front of the `床下暖房用エアコン`. Do not draw utility-room `床点`. Do not draw `天井点検口`.
5. Underfloor AC: specify `三菱製・寒冷地用・定格暖房能力6.0kW以上・ワイヤードリモコン・床下完全隠蔽`. Keep `>= 3,640 mm` clear throw across crawlspace footings. Forbid underfloor cooling and dry mode.
6. Return air (2-story): place `リタンガラリ 600角` (red diagonal hatch, `>= 1,800 cm²`) under the stair start (`1〜4段蹴込板オープン`, `>= 1,500 cm²`). Wrap it with `FP板 t=100mm` (`給気室`). Draw the continuous blue `(仮)床下ダクト経路` from exterior `給気口 150Φ×2` into that `給気室`.
7. Vertical chases: ensure `>= 0.08 m²` net interior area excluding 45 mm framing studs and pipes (`105 mm` depth for 軸組, `89 mm` for 2×4, minimum `60 mm`). Triangular `PS` dual-use is valid when labeled with the exact `pipeSpaceNote` from `baqool_standards.json`. Add the red firestop warning at 1F↔2F openings and the beam-clearance warning (`100 mm`) on 2F.
8. 2F cooling and exhaust: place `冷房メイン用エアコン` in `2Fホール` (`>= 2.8 kW` Hokkaido/Tohoku, `>= 4.0 kW` elsewhere). Place two `VB-GE150P` exhaust grilles in front of it. Stack them vertically when a central snow duct blocks horizontal alignment. Mark 2F floor over `玄関`, `土間`, or exterior air with blue-hatched `外気に接する床 (床ガラリ設置不可範囲)`. Add optional `1F冷房AC (2.0 kW以上)` for hall-stair LDKs or wide south glazing.
9. No slop on plots: omit fake zone badges (`①給気室`, `②熱源室`), omit arbitrary code tags (`G1-1`), and omit explanatory prose boxes. Use the official legend sheet symbols directly.

## Plot deliverable (3 sheets, A3 landscape 1:50; 2 sheets for `平屋`)

Never write one-off coordinate scripts. Always generate plots through the universal `sen loop` plugin (`plugins/sen_sim/plot_planner.py` + `plugins/sen_sim/plot_pdf.py`), which aligns every symbol to extracted `柱` bays, inner `壁` faces, and real `布基礎` footing-wall centerlines.

```bash
./target/release/sen loop 1f.jwc --extra 2f.jwc --extra elev.jwc \
  --plugin "python3 plugins/sen_sim/cli_plugin.py" \
  --out out_sim.jww --companion-dir companions --report report.json \
  --params '{"city":"札幌","mode":"both","heatSource":"floor_ac","plotJwwCompanion":true,"plotPdfOut":"01_BAQOOL_換気暖房プロット図.pdf","proofPdfOut":"02_外皮抽出エビデンス_Proof.pdf","pdfOut":"03_BAQOOL_SIM結果.pdf","xlsxOut":"03_BAQOOL_SIM結果.xlsx"}'
```

1. `床下換気暖房図` (1F plan + extracted foundation overlay): highlight actual `布基礎` footing walls (`foundationLines` / `foundation.footingWalls`) in neon green (`#39E650`), draw cyan-teal `FP板 t=100mm` (`#00B5AD`) enclosing only the return-grille supply chamber (excluding `階段下収納`), place red-X `基礎開口希望部` straddling real `布基礎` wall centerlines (zero floating boxes and zero openings into `玄関・土間`), draw blue `(仮)床下ダクト経路`, red-hatched `床下暖房用エアコン`, and green-X `床下点検口 600角` directly in front of the AC.
2. `1階換気暖房図` (1F plan): draw subtle extracted `柱` squares (`105×105`), `YV-15079` (solid red) / `YV-7560` (hollow red) grilles `50 mm` inside real wall faces between left/right `柱`, `リタンガラリ 600角` under the stair start (`300×1200` for `平屋`), `ふかし壁 105` and triangular `PS` with exact `0.08㎡` notes, firestop warning, and `床下点検口 600角` in front of AC only.
3. `2階換気暖房図` (2F plan, 2-story only): draw extracted `2F 柱` squares, `冷房メイン用エアコン` in `ホール`, two `VB-GE150P` exhaust grilles (vertical stack when narrow hall blocks horizontal spacing), `給気口 150Φ×2`, vertical chase alignment markers, and blue-hatched `外気に接する床 (床ガラリ設置不可範囲)` over `1F 玄関・土間` or overhangs.

## Universal `plotPlan.qa` gate

Require `results.plotPlan.qa.passed == true` in `report.json` before shipping any plot:

- `columnCollisions == 0` (no floor grille, AC, return grille, or supply duct overlapping `105×105` `柱`).
- `wallSnapMaxErrMm <= 5.0` (independently recomputed against `walls_by_story` for every grounded item).
- `footingOpeningOffWallCount == 0` (`footingOpeningCheckedCount > 0` whenever footing walls exist; every red-X straddles a real footing centerline).
- `forbiddenGrilleCount == 0` (`YV-7530`, `YV-9027`, `90x274` banned).
- `outOfHeatedFloorCount == 0` (no grille inside `玄関`, `土間`, `ポーチ`, `浴室`, `UB`, `バルコニー`, or outside heated footing envelope).
- `chasePass008All == true`, `hasInspectionHatchFrontOfAc == true`, `noUtilityFloorHatch == true`, `noCeilingInspectionHatch == true`.

## Simulation and harsh-condition verification

Run `./target/release/sen loop` with `--plugin "python3 plugins/sen_sim/cli_plugin.py"`. Require `inputGate.status == "VERIFIED_COMPLETE"` (all 6 inputs confirmed, 0 unconfirmed windows) before delivering final `SIM結果.pdf` (use `"preview": true` only for draft verification).

Verify these cases on every real project:

1. Regional design winter (`heatSourceTempC: 26.0` baseline). Record `heatSourceGuidance` if habitable rooms fall below `23.0℃`.
2. Recommended winter heat-source run (confirm habitable `>= 23.0℃` and non-habitable `>= 20.0℃`).
3. Extreme cold stress (`-15.0℃` or design `-5℃` with `grilleFilter: true`, verifying `×0.47` resistance, zero NaN, and residual `0.0 W`).
4. Peak summer (`+35.0℃`): compare 2F-only cooling vs `2F + 1F補助 (auxCooling1FW: 2000)`. Verify `1F` thermostat clamping holds `LDK` near `coolingSetpointC` (`26.0℃`) and underfloor cooling remains blocked.

## Visual QA gate

Render every page of `01_BAQOOL_換気暖房プロット図.pdf` to PNG (on macOS via `PDFKit`) and open each PNG with `read_file` before replying. Check:

1. Real CAD architectural linework is visible on every page (never blank white backdrop).
2. Zero Japanese tofu glyphs, zero clipped pill labels, and zero overlapping symbols.
3. Every `YV-15079` / `YV-7560` sits cleanly between real left/right `柱`, `50 mm` inside the wall face, and never overlaps `床下暖房用AC` or `床下点検口 600角`.
4. Every symbol matches `baqool_standards.json` legend color and shape, with green `幾何検証 PASS` badge in the right panel.
5. Every red-X `基礎開口希望部` straddles a real neon-green `布基礎` wall centerline; `FP板 t=100mm` encloses only the return-grille supply chamber.
6. Zero customer PII (`名前`, `住所`, project-specific coordinates) in any tracked file.
