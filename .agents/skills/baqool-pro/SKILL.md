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

## Plot deliverable (3 sheets, A3 landscape 1:50)

1. `床下換気暖房図` (1F plan + Group 2 foundation overlay): highlight actual Layer `2:1` `布基礎` footing walls in neon green (`#39E650`), draw cyan-teal `FP板 t=100mm` (`#00B5AD`) enclosing only `ホール`/`階段` start around `リタンガラリ 600角` (excluding `階段下収納`), place red-X `基礎開口希望部` straddling actual `布基礎` wall centerlines (zero floating boxes and zero openings into `玄関・土間`), draw blue `(仮)床下ダクト経路`, red-hatched `床下暖房用エアコン`, and green-X `床下点検口 600角` directly in front of the AC.
2. `1階換気暖房図` (1F plan): draw `YV-15079` / `YV-7560` grilles inside walls, `リタンガラリ 600角` under the stair start, `ふかし壁 105` and triangular `PS` with exact notes, firestop warning, `給気口 150Φ×2`, and optional `1F冷房AC (2.0kW以上)`.
3. `2階換気暖房図` (2F plan): draw `YV-15079` / `YV-7560` grilles over chases, `冷房メイン用エアコン` in `ホール`, two `VB-GE150P` exhaust grilles, `高気密パイプファン`, blue-hatched `外気に接する床`, beam-clearance warning, and parapet/eave header (`下屋パラペット`, `本屋パラペット`, `軒の出`).

## Simulation and harsh-condition verification

Run `./target/release/sen loop` with `--plugin "python3 plugins/sen_sim/cli_plugin.py"`. Require `inputGate.status == "VERIFIED_COMPLETE"` (all 6 inputs confirmed, 0 unconfirmed windows) before delivering `SIM結果.pdf`.

Verify these cases on every real project:

1. Regional design winter (`heatSourceTempC: 26.0` baseline). Record `heatSourceGuidance` if habitable rooms fall below `23.0℃`.
2. Recommended winter heat-source run (confirm habitable `>= 23.0℃` and non-habitable `>= 20.0℃`).
3. Extreme cold stress (`-15.0℃` or design `-5℃` with `grilleFilter: true`, verifying `×0.47` resistance, zero NaN, and residual `0.0 W`).
4. Peak summer (`+35.0℃`): compare 2F-only cooling vs `2F + 1F補助 (auxCooling1FW: 2000)`. Verify underfloor cooling remains blocked.

## Visual QA gate

Open every rendered PDF page with `read_file` before replying. Check:

1. Zero Japanese tofu glyphs and zero overlapping labels.
2. Every symbol matches `baqool_standards.json` legend color and shape.
3. No floor grille sits outside heated walls, on `玄関`/`土間`, on `バルコニー`, or on `外気に接する床`.
4. `床下点検口 600角` sits directly in front of the `床下暖房用エアコン`, with no utility `床点` and no `天井点検口`. Every red-X `基礎開口希望部` straddles a real neon-green `布基礎` wall centerline.
5. `リタンガラリ 600角` sits under the stair start inside the `FP板 t=100mm` enclosure.
6. Simulation tables display real habitable room names (`LDK`, `洋室C`) rather than `収納`/`クローゼット`.
