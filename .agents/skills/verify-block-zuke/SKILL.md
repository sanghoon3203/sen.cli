---
name: verify-block-zuke
description: "Drive sen loop + sen_sim on real JWW architectural drawings to deterministically score 7 BAQOOL block-zuke (ブロック付け) geometric/topological invariants and render 200-DPI zoomed CAD-vs-block overlay crops for fresh visual verification. Use whenever touching hashira_grid.py, pdf_report.py, or sen-understand."
---

# Verify BAQOOL Block-Zuke (`verify-block-zuke`)

Project-local verification skill generated under `pstack` (`create-verification-skill` + `hillclimb` harness spec) to measure and visually prove `1F` / `2F` / `床下(B)` block-zuke (`ブロック付け`) precision against real `.jww` architectural linework.

## Launch

Build the release `sen` binary once before driving the harness:

```bash
cargo build --release --bin sen
```

Ready means `./target/release/sen --help` exits `0` and `python3 -c "import PIL"` exits `0`.

## Doctor

Run this read-only health check first whenever anything looks off:

```bash
test -x ./target/release/sen && PYTHONPATH=plugins python3 -c "import PIL, sen_sim.block_zuke_auditor; print('DOCTOR_OK')"
```

(`PYTHONPATH=plugins` if invoked outside the script.)

## Drive

Run the frozen benchmark harness on either a single `.jww` drawing or a multi-house corpus manifest JSON (kept in a gitignored scratch folder so zero customer PII ever enters git):

```bash
python3 ./.agents/skills/verify-block-zuke/scripts/verify_block_zuke.py \
  --manifest /path/to/scratch/corpus_manifest.json \
  --out-dir /path/to/scratch/eval_run
```

Or on a single drawing:

```bash
python3 ./.agents/skills/verify-block-zuke/scripts/verify_block_zuke.py \
  --jww /path/to/1f.jww --extra /path/to/2f.jww \
  --out-dir /tmp/verify_bz_single
```

The harness exercises the **real user CLI path** (`./target/release/sen loop ... --plugin "python3 plugins/sen_sim/cli_plugin.py"`), never internal mocks, and emits:
1. One deterministic JSON summary (`summary.json`) + human-readable table printing:
   - `mean_score_0_100` and `min_score_0_100` (primary Hillclimb scalar metrics)
   - `total_hard_violations` across all houses
   - Per-house `wall_zure_p95_mm`, `off_wall_edges`, `uncovered_indoor_labels`, `exterior_bleed_labels`, `uncovered_stairs`, `disconnected_blocks`, `tentacle_cells`, `crawl_violations`, `pdf_collisions`
2. High-resolution rendered page PNGs (`<case_id>_p1.png`) plus zoomed **200-DPI diagnostic overlay crops** (`<case_id>_crop_<N>_<kind>.png`) for every detected violation AND key corners (1F stair/wet-core, 2F hall/stair, crawlspace `①給気室`/`②熱源室`) so an independent fresh verifier subagent can inspect CAD double-walls vs bold block borders visually.

## Evidence

Proof requires BOTH:
1. `summary.json` showing `total_hard_violations == 0` (or monotonic `mean_score_0_100` gain with zero per-house regressions on `hillclimb` steps) AND unit tests green (`cargo test --workspace` + `python3 -m unittest discover -s plugins/sen_sim -p "test_*.py"`).
2. Independent visual inspection (`read_file` by a fresh verifier subagent that did NOT author the patch) on the generated `<case_id>_p1.png` and zoomed crops confirming crisp wall-centerline alignment, complete staircase/alcove coverage, clean `①給気室`/`②熱源室`, and zero label collisions.

## Cleanup

Scratch `.jww` outputs inside `--out-dir/<case_id>/work/` may be deleted after a run, while `summary.json` and `crops/*.png` survive inside `--out-dir` as persistent proof artifacts. Never modify or delete source `.jww` inputs.
