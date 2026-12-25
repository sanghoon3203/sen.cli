# Feature: BAQOOL Block-Zuke (`ブロック付け`) Geometric & Visual Alignment

## Sub-features
- Shared `柱芯` (`455mm` / `500mm` phase-locked + `227.5mm` exterior step) grid extraction from opposing CAD room walls and structural columns.
- Complete `1F` and `2F` room, closet, mechanical alcove (`PS`, `エコキュート`, `シューズクローク`), and winder-stair (`廻り階段`) enclosure without thin parasitic tentacles (`< 580mm`) or exterior/void bleed (`ポーチ`, `風除室`, `2F 吹抜`).
- Crawlspace (`床下`) zoning: standalone `① 給気室` at stair return, LDK-anchored `② 熱源室`, `布基礎` 1:1 compartment fidelity, and `玄関/土間`-only grey X exclusion.
- Collision-free A3 `SIM結果.pdf` rendering over authentic CAD backdrop linework.

## How to get to it (user POV)
Designers invoke `sen loop <1F_or_allinone.jww> [--extra <2F.jww> ...] --plugin "python3 plugins/sen_sim/cli_plugin.py"` with `"pdfOut": "SIM結果.pdf"` (and `"preliminary": true, "preview": true` for preliminary `意匠図` drawings).

## Driving it with `verify_block_zuke.py`
Run `python3 .agents/skills/verify-block-zuke/scripts/verify_block_zuke.py --manifest <manifest.json> --out-dir <dir>` and inspect `summary.json` plus `crops/*.png`.

## Gotchas
- Never pass customer names or shared-drive paths into tracked files; keep corpus manifests in gitignored scratch directories.
- Multi-sheet all-in-one `.jww` files store `1F` and `2F` in a single `sourceFile` at different raw XY offsets; story label checks must filter by each story's registered sheet viewport.
