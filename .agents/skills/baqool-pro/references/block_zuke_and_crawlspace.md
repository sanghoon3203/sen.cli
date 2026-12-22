# Block Zoning (`ブロック付け`), Crawlspace, and Bold-Border PDF Rules

This chapter documents the exact spatial zoning rules enforced across `crates/sen-understand/src/understand/assembly.rs`, `plugins/sen_sim/physics.py`, `plugins/sen_sim/model_builder.py`, and `plugins/sen_sim/pdf_report.py`.

## 1. Crawlspace (`B`) Block Structure

Number crawlspace zones sequentially starting from `1` before assigning `1F` and `2F` rooms:

### `① 給気室` (Supply / Return Chamber)
- **Exact standard size**: `910 × 910 mm` (`0.83 m²`), insulated with `FP板 t=100mm`.
- **No exterior foundation heat loss**: set `ext = None` in the thermal model (matches official ground-truth cases).
- **Zero-leak rule**: no direct airflow opening from `①` into general `③〜k 床下` bays; incoming outdoor air and stair return air route cleanly through `① -> ② 熱源室`.
- **2-story anchor**: place under the `1F` stair start (`スリッド蹴込` / `スリット蹴込` / `UP` / `ﾘﾀﾝｶﾞﾗﾘ`).
  - Normalize annotation text with `NFKC` to match half-width katakana (`ﾘﾀﾝｶﾞﾗﾘ`).
  - Clip annotation scan strictly to the `1F` building envelope so off-building margin legend tables (e.g. `リタンガラリ：600×600`) never hijack the anchor.
  - Keep `plot_planner.py` (`plot.pdf`) and `model_builder.py` (`sim.pdf`) at **0 mm coordinate discrepancy**.
- **`平屋` (1-story) anchor**: flush against the `LDK` interior wall facing the hall / house center (`>= 1,365 mm` from the underfloor AC).
- **No giant FP-board strips**: draw only the compact `910 × 910` airtight `FP板` chamber box (plus the connected supply-duct corridor where applicable on the foundation plot), never an oversized slab covering the whole hallway.

### `② 熱源室` (Underfloor Heat-Source Zone)
- **Never assign the entire `LDK` crawlspace (`10〜18 m²`) as `② 熱源室`.**
- Subdivide oversized foundation zones (`> 8.5 m²` or span `> 3.1 m`) on the `910 / 455 mm` module grid around the `床下AC` anchor to localize `② 熱源室` to **`4.3〜8.5 m²`**.
- Move the remainder into adjacent `床下` bays connected by 2-level foundation openings (`ratio = 0.8`).
- Crop C-shaped enclosing foundation bounding boxes away from inner bays so crawlspace zones never overlap.

### `③〜k 床下` (General Heated Crawlspace Bays)
- Clip `footingWalls` and crawlspace bay extents to the `1F` enclosed building envelope.
- Exclude `玄関` / `土間` / `ポーチ` / `浴室` / `UB` from heated crawlspace supply.
- Connect adjacent bays via 2-level (`O6`/`O7`) openings (`ratio = 0.8`), and verify every bay `③〜k` reaches `② 熱源室` transitively via BFS **without bypassing through `①`**.

## 2. `1F` / `2F` Polygon `ブロック付け` Rules

### Exact Polygon Serialization
- `StoryRoom.polygon` (registered orthogonal flood-fill contour from `plan.rs`) must be serialized in `assembly.rs` (`assembly.stories[].rooms[].polygon`).
- Never fall back to drawing a bloated axis-aligned union `bbox` when a room is L-shaped or composed of merged sub-rooms.

### Large / L-Shaped `1F` `LDK` Subdivision
Follow official BAQOOL `ブロック付け` practice (single isothermal blocks must not span an entire L-shaped multi-zone living floor):
- **Separate merged rooms first (`Step 1b-i`)**: when an `LDK` polygon (`>= 20 m²`) contains a genuine distinct room label (`洋室`, `和室`, `主寝室`, `寝室`, `書斎`, `畳コーナー`), split it off cleanly using reflex vertices / orthogonal cuts that isolate kitchen cues (`キッチン`, `ｷｯﾁﾝﾊﾟﾈﾙ`, `食品庫`, `パントリー`).
  - Always ignore parenthetical disclaimers such as `(寝室として使用しない)` or strings starting with `(` / `（`.
  - If a corner room cannot be isolated in one straight cut (e.g., kitchen to north, living to west), peel off the kitchen wing first and re-queue for clean orthogonal separation.
- **Subdivide oversized or strongly L-shaped `LDK` (`Step 1b-ii`)**: when `areaM2 >= 26.0` (or `>= 22.0` with `fill_ratio < 0.78`), split up to 2 cuts (max 3 compact zones) along reflex vertices and the `455 mm` grid:
  - Prefer cuts that separate kitchen cues (`キッチン`/`食品庫`/`パントリー`) from living cues (`リビング`/`CH=3000`/`天井UP`/`吹抜`).
  - Name zones with standard BAQOOL labels: `リビング` / `ダイニング` / `キッチン`, `リビング` / `DK`, or `LD` / `K`.
  - Rewrite `virtualOpenPeers` references cleanly whenever an already-split child is split again.
- **Open boundary coupling (`model_builder.py`)**:
  - Do **not** insert solid drywall conduction (`u = 2.0`) between `virtualOpenPeers`.
  - Connect split peers via **4-strip doorless `開放境界`** (`doorless_boundaries`, `strips = 4`, `ratio = 0.8`, `height = CH`).
  - Preserve confirmed window sashes across split children via `originRef` (assign each sash to the child closest to its `at` coordinate, fallback: largest child).

### `玄関・ホール` & Absorbed Storage Alcoves
- When merging `土間収納` / `SCL` / `SIC` / `玄関収納` into `玄関・ホール`, or `食品庫` / `パントリー` / `収納` into an adjacent lived-in room:
  - Clear single `polygon = []` to signal a multi-polygon room.
  - Always preserve `subPolygons`, `subBboxes`, and `subEntries` (each holding `name`, `names`, `bbox`, `polygon`, `areaM2`, `zoneKind`).
- **Marker placement**: compute `centroid_mm` as `_poly_interior_point` of the largest sub-polygon (shoelace centroid if inside, else midpoint of the longest horizontal interior chord) so circled room markers never sit in an L-shaped empty notch.
- **Exterior wall & crawlspace overlap**: evaluate exterior-wall intervals and crawlspace overlap (`_room_crawl_overlap_m2`) per sub-bbox rather than the union bounding rectangle.
- **Excluded shading in `床下区割図`**: draw grey X-hatching strictly from `subEntries` that are `bath` or `玄関`/`ポーチ`/`土間`; skip pure `ホール` sub-entries and skip any combined sub-entry overlapping `① 給気室`.

## 3. Bold Block-Border PDF Rendering (`SIM結果.pdf`)

Every numbered block must stand out clearly above the CAD architectural underlay, matching the sheet legend (`凡例: ①床下(赤) 1F(青) 2F(緑)`):

- **Layer order (bottom → top)**:
  1. Soft translucent temperature fill (`alpha = 40`, no faint border underneath).
  2. Clipped CAD vector backdrop (`lines` / `arcs` / faint room labels).
  3. **Opaque bold block-division borders (`d1.line(..., joint="curve")`)**:
     - `1F` blocks: `COLORS["blue"]` `(10, 77, 204)`, `width = 6`
     - `2F` blocks: `COLORS["green"]` `(0, 166, 31)`, `width = 6`
     - Other stories: `COLORS["slate"]`, `width = 6`
     - `床下区割図` `③〜k 床下`: crimson/red `(196, 36, 36)`, `width = 6` (distinct from green foundation lines)
     - `床下区割図` `① 給気室`: `COLORS["blue"]`, `width = 7` (drawn last, on top)
     - `床下区割図` `② 熱源室`: `COLORS["red"]`, `width = 7` (drawn last, on top)
  4. Floor grilles, airflow block arrows, circled room numbers, temperature badges, and flow labels.
