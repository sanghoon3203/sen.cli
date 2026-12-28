# Plot Drafting, Legend Standards, and QA Gate Rules

This chapter consolidates all practical drafting standards derived from official BAQOOL plot examples, `設計・施工用` PPTX guidelines, and `plugins/sen_sim/data/baqool_standards.json`.

## 1. Legend Profiles (`baqool_standards.json`)

Pick the exact matching profile before drawing a single symbol; draw only that profile's symbols and colors:
- `floor_radiator_2f` (2-story, underfloor hot-water radiator)
- `floor_radiator_1f` (`平屋`, underfloor hot-water radiator)
- `floor_ac_2f` (2-story, underfloor heating AC)
- `floor_ac_1f` (`平屋`, underfloor heating AC)

## 2. Equipment & Placement Rules

### Floor Grilles (`床ガラリ`)
- **Allowed models only**: `YV-15079` (solid red bar) and `YV-7560` (hollow red bar).
- **Banned models**: never use `YV-7530`, `YV-9027`, or `90×274`.
- **Forbidden locations**: never place grilles in `玄関`, `土間`, `ポーチ`, `バルコニー`, `ベランダ`, `浴室`, `UB`, or any `外気に接する床`.
- **Mandatory inclusions**: `1F トイレ` (`YV-7560`, min 1, PPTX Slide 75) and `2F` habitable rooms aligned with `1F` chases and clear of `外気に接する床`.
- **Snap rule**: strictly inside heated floor bounds, `50 mm` off the wall face, zero collision with `105×105` `柱`.

### Inspection Hatches (`点検口`)
- Place `床下点検口 600角` (green X) **directly in front of the `床下暖房用エアコン`**.
- Do **not** draw utility-room `床下点検口`.
- Do **not** draw `天井点検口`.

### Underfloor AC (`床下暖房用エアコン`)
- Spec: `三菱製・寒冷地用・定格暖房能力6.0kW以上・ワイヤードリモコン・床下完全隠蔽`.
- Maintain **`>= 3,640 mm`** clear throw across crawlspace footings (no blocking `布基礎` directly in front of the throw path).
- Keep `plot.pdf` and `sim.pdf` aligned on the same `① 給気室` (`910×910mm`) and `LDK` AC bay.

### Return Air, `1F` Supply, and Foundation Ducting (2-Story & `平屋`)
- **Unconditional `① 給気室` = Directly Under `リタンガラリ` Rule**: `① 給気室` (`FP板 t=100mm`) MUST ALWAYS be positioned directly underneath `リタンガラリ` (`returnGrille["xy"]` strictly enclosed inside `① 給気室` `bbox` on both 2-story and `平屋` plans, with `0 mm` offset between `plotPlan` and `crawlspaceBlocks[0]`).
- `リタンガラリ 600角` (red diagonal hatch, `>= 1,800 cm²`) under the stair start (`1〜4段蹴込板オープン`, `>= 1,500 cm²`). For `平屋`, use `300×1200`.
- Paired `給気口 150Φ×2` (`KS-8680AWG`, `>= 2.0 m` from kitchen/bath exhaust) on a **`1F` exterior wall** (never `2F`).
- Cyan-teal `FP板 t=100mm` enclosing the return chamber (`給気室`) and duct corridor (excluding `階段下収納`).
- Blue double-line `(仮)床下ダクト経路` connecting `1F` `給気口` into `リタンガラリ`.
- Red-X `基礎開口希望部` across interior `布基礎` bay dividers strictly inside the `1F` building envelope (zero floating boxes outside, zero openings into `玄関・土間`).

### `2F` Cooling, Exhaust, and Overhang Warnings
- `冷房メイン用エアコン` in `2Fホール` (`>= 2.8 kW` Hokkaido/Tohoku, `>= 4.0 kW` elsewhere).
- Paired `VB-GE150P` exhaust grilles in front of the `2F` AC with green exhaust duct arrows extending outside the exterior wall; **stack vertically** when corridor width `< 1,850 mm` (snow-duct clearance).
- At least one `高気密パイプファン` per floor (never inside `トイレ` or `UB`).
- Blue-hatched `外気に接する床 (床ガラリ設置不可範囲)` over `ポーチ` / `テラス` / exterior overhang or uninsulated `玄関` strip.
- Red callout ovals and outer-margin leader boxes: firestop warning at `1F↔2F` chase openings, and `梁下空間 100mm以上確保` warning on `2F`.

## 3. Authentic CAD Sheet Layout (Zero AI Slop)

- Full-bleed A3 landscape `1:50` plans (3 sheets for 2-story: `床下換気暖房図` / `1階換気暖房図` / `2階換気暖房図`; 2 sheets for `平屋`).
- **No** right dashboard sidebar, **no** fake zone tags inside the plot sheet (`G1-1`, etc.), and **no** inside-room pill clutter.
- Bottom-left compact symbol legend, bottom-center boxed sheet title (`1階平面詳細図 S=1/50`), outer-margin red/blue leader callout boxes, and bottom-right compact `幾何検証 PASS` stamp.
- Note: `SIM結果.pdf` uses the dedicated multi-page A3 `シミュレーション結果` layout with `1F`/`2F`/`床下区割図`, bold floor-colored block borders, airflow arrows, and `室温確認表` + `外皮U値監査` + `床ガラリ比較`.

### Attached-PDF Direct Heatmap & Age-of-Air Overlay Standard (`元図面ヒートマップオーバーレイ`)
Whenever the user provides a `.pdf` drawing (`run_from_agent_reading` with `pdf_paths` or `run_unified_drawing_pipeline` on `.pdf` input), prepend self-contained **Architectural Heatmap & Ventilation Overlay** sheets directly onto the user's original drawing so all key decisions can be made on Pages 1–2 without consulting back-page tables:
- **Layering & Blend Mode**:
  - Render the user's original PDF page untouched on a pure white architectural A3 sheet above a `58 pt` bottom summary footer.
  - Fill each actual indoor room polygon (`1F` and `2F`, strictly leaving `2F` `1F下屋` voids untinted) with a 5-stop diverging pastel colormap (`17℃` steel-blue ↔ `20℃` neutral ivory ↔ `23℃` warm rose for winter; `24℃` ↔ `26℃` ↔ `28℃` for summer) using PDF **`/BM /Multiply`** blend mode so underlying black CAD lines, fixtures, dimensions, and symbols stay 100% razor-sharp black.
- **Borderless Inside-Room Minimalist Typography (Zero Floating Card Clutter)**:
  - Never stamp heavy opaque bordered boxes over the plan. Place centered borderless typography over a subtle soft white text-veil (`opacity ≈ 0.69`):
    1. Room name (`主寝室`, `LDK`, `玄関`, `ホール` — keeping `玄関` and `ホール` strictly separate)
    2. Prominent bold room temperature (`XX.X°C`)
    3. Local ventilation rate from Sandberg age-of-air (`換気 X.XX回/h(1/τ)` on Winter sheet; `ドア閉 XX.X°C` / `開放空間` on Summer sheet)
    4. Cross-season glance line (`夏XX.X°(閉XX.X°)` on Winter sheet; `冬 XX.X°C` on Summer sheet)
- **Micro-Flow & Summary Annotations**:
  - Print `↑ XX` / `↓ XX` vertical floor-grille/chase airflows (`m³/h`) near grilles, `UC XXm³/h` / `開放 XXm³/h` across shared doorways, and compact directional AC blow arrows (`床下AC`, `冷房AC`).
  - Place a smooth continuous diverging colorbar (`17°C — 20 — 23°C` / `24°C — 26 — 28°C`) at bottom-left alongside a 3-line architectural summary (`UA`, spread/mean, `外気量 m³/h (0.5回/h相当)`, heating/cooling load vs cold-region AC effective capacity, convergence status, and `全居室20.0°C達成目安`).

## 4. Universal `plotPlan.qa` Gate

Require `results.plotPlan.qa.passed == true` before shipping any plot drawing:
- `columnCollisions == 0` (no grille, AC, return grille, or supply duct overlapping `105×105` `柱`).
- `wallSnapMaxErrMm <= 5.0` (verified independently against `walls_by_story`).
- `footingOpeningOffWallCount == 0` (`footingOpeningCheckedCount > 0` when footing walls exist).
- `forbiddenGrilleCount == 0` (`YV-7530`, `YV-9027`, `90×274` banned).
- `outOfHeatedFloorCount == 0` (no grille outside heated floor / footing envelope).
- `chasePass008All == true`, `hasInspectionHatchFrontOfAc == true`, `noUtilityFloorHatch == true`, `noCeilingInspectionHatch == true`.

## 5. Mandatory Visual QA & Hygiene Checklist

Open rendered PDF pages with `read_file` before reporting completion:
1. Real CAD linework is visible on every page (never blank white backdrop).
2. Zero tofu glyphs, zero clipped labels, zero overlapping equipment symbols.
3. All `1F` (blue), `2F` (green), and `床下` (red) blocks are bounded by crisp bold lines on top of the CAD underlay, matching actual wall contours.
4. `① 給気室` (`910×910` blue) and `② 熱源室` (localized red) are clean and unmasked (zero grey X-hatch covering `① 給気室` or `ホール`).
5. Every `基礎開口希望部` straddles a real neon-green `布基礎` centerline.
6. Confirm zero customer PII in tracked repository files (`rg` check) and zero modifications on Google Shared Drive.

## 6. Mandatory End-of-Workflow 3-Stage Cross-Check (`results["threeStageCrossCheck"]`)

Every workflow invocation (`sen loop` / `cli_plugin.py`, `run_unified_drawing_pipeline`, and `run_from_agent_reading`) unconditionally executes `sen_sim/crosscheck.py:run_three_stage_crosscheck(...)` after physics, plotting, and final PDF overlay merging:
- **Stage 1 (`stage1_geometry_envelope`)**: validates exterior-wall area against outer perimeter (`<= 1.35x`), `1F↔2F` footprint overlap (`>= 70%`), sash-code area parity (`±12%`), strict `玄関`/`ホール` separation, and `2F` `1F下屋` setback exclusion.
- **Stage 2 (`stage2_physics_airflow`)**: confirms zero active `1F` supply-grille downward backflow (auto-pruned and re-solved if detected), no supply grille inside the `1F` return-grille hall on 2-story plans, `① 給気室` aligned under `リタンガラリ` (`<= 150 mm`), nodal mass balance (`<= 0.6 m³/h`), specific load sanity (`10–65 W/m²`), and BAQOOL out-of-scope comfort reporting.
- **Stage 3 (`stage3_plot_and_pdf_deliverable`)**: asserts `plotPlan.qa.passed == true` and runs `audit_rendered_pdf(...)` on the final merged PDF bytes (size, page count, embedded fonts, rendered `°C`/`℃` count >= room count, and zero debug/AI-slop tokens).
