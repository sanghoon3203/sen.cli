#!/usr/bin/env python3
"""Frozen Benchmark & Visual Crop Harness v2 for BAQOOL `ブロック付け` (`verify-block-zuke`).

Drives the real `sen loop` CLI on 1..N architectural `.jww` cases, reads the EXACT
`blockZukeAudit` + `hashiraRoomGeom` + `crawlspaceBlocks` emitted during `sen loop`
(with full `texts` and `cadBackdrops` parity against `SIM結果.pdf`!), renders `*_p1.png`
at 2200px, and extracts zoomed diagnostic crops around any remaining violations.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "plugins"))


def _render_loop_diagnostic_crop(
    out_png: Path,
    building_ir: dict[str, Any],
    heating_res: dict[str, Any],
    story: str,
    focus_bb_mm: list[float],
    title: str,
) -> None:
    """Render a crisp 900x900 zoomed overlay crop using the EXACT `sen loop` polygons (`heating_res`)."""
    from PIL import Image, ImageDraw
    from sen_sim.pdf_report import COLORS, _OccupancyTracker, _draw_cad_backdrop_in_viewport, _find_font

    W, H = 900, 900
    img = Image.new("RGB", (W, H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_hdr = _find_font(20, bold=True)
    f_lbl = _find_font(16, bold=True)
    f_cad = _find_font(13, bold=False)

    fx0, fy0, fx1, fy1 = [float(v) for v in focus_bb_mm]
    pad = max(650.0, 0.35 * max(fx1 - fx0, fy1 - fy0))
    vx0, vy0, vx1, vy1 = fx0 - pad, fy0 - pad, fx1 + pad, fy1 + pad
    span = max(2400.0, vx1 - vx0, vy1 - vy0)
    cx_m, cy_m = 0.5 * (vx0 + vx1), 0.5 * (vy0 + vy1)
    vx0, vx1 = cx_m - 0.5 * span, cx_m + 0.5 * span
    vy0, vy1 = cy_m - 0.5 * span, cy_m + 0.5 * span

    margin_top = 48.0
    margin = 24.0
    usable_w = W - 2 * margin
    usable_h = H - margin_top - margin
    px_per_mm = min(usable_w / span, usable_h / span)

    def map_pt(pt: tuple[float, float] | list[float]) -> tuple[float, float]:
        return (
            margin + (float(pt[0]) - vx0) * px_per_mm,
            margin_top + usable_h - (float(pt[1]) - vy0) * px_per_mm,
        )

    stories = ((building_ir.get("assembly") or {}).get("stories")) or []
    story_1f = next((s for s in stories if s.get("id") == "1F"), stories[0] if stories else None)
    story_2f = next((s for s in stories if s.get("id") == "2F"), None)
    st_meta = story_2f if story == "2F" else story_1f
    if st_meta:
        for w in st_meta.get("walls") or []:
            a, b = w.get("a") or [], w.get("b") or []
            if len(a) >= 2 and len(b) >= 2:
                draw.line([map_pt(a), map_pt(b)], fill=(120, 128, 138), width=2)
        for rm in st_meta.get("rooms") or []:
            rpoly = rm.get("polygon") or []
            if len(rpoly) >= 3:
                pts_r = [map_pt(p) for p in rpoly]
                draw.line(pts_r + [pts_r[0]], fill=(168, 174, 184), width=1)
        for st_o in st_meta.get("stairs") or []:
            sbb = st_o.get("bbox")
            if sbb and len(sbb) == 4:
                draw.rectangle([map_pt((sbb[0], sbb[3])), map_pt((sbb[2], sbb[1]))], outline=(140, 140, 155), width=2)
        for col_o in st_meta.get("columns") or []:
            at = col_o.get("at") or []
            if len(at) >= 2 and vx0 <= float(at[0]) <= vx1 and vy0 <= float(at[1]) <= vy1:
                cx_p, cy_p = map_pt(at)
                draw.rectangle([(cx_p - 4, cy_p - 4), (cx_p + 4, cy_p + 4)], fill=(110, 118, 130))

    hgrid = heating_res.get("hashiraGrid") or {}
    for xv in hgrid.get("xs") or []:
        if vx0 <= xv <= vx1:
            draw.line([map_pt((xv, vy0)), map_pt((xv, vy1))], fill=(215, 232, 245), width=1)
    for yv in hgrid.get("ys") or []:
        if vy0 <= yv <= vy1:
            draw.line([map_pt((vx0, yv)), map_pt((vx1, yv))], fill=(215, 232, 245), width=1)

    room_geom = heating_res.get("hashiraRoomGeom") or {}
    if story in ("1F", "2F"):
        col = COLORS["green"] if story == "2F" else COLORS["blue"]
        for rm in heating_res.get("rooms") or []:
            if rm.get("story") != story:
                continue
            rref = rm["ref"]
            g = room_geom.get(rref) or {}
            sps = g.get("sub_polygons") or ([g["polygon"]] if g.get("polygon") else [])
            for poly in sps:
                if len(poly) >= 3:
                    pts = [map_pt(p) for p in poly]
                    draw.line(pts + [pts[0]], fill=col, width=5)
            cen = g.get("centroid")
            if cen and vx0 <= cen[0] <= vx1 and vy0 <= cen[1] <= vy1:
                px, py = map_pt(cen)
                draw.rectangle([(px - 52, py - 12), (px + 52, py + 12)], fill=(255, 255, 255), outline=col, width=2)
                draw.text((px - 46, py - 9), str(rm.get("name", ""))[:8], fill=col, font=f_lbl)
    else:
        for epoly in heating_res.get("excludedGenkanPolys") or []:
            if len(epoly) >= 3:
                pts = [map_pt(p) for p in epoly]
                draw.polygon(pts, fill=(238, 240, 245), outline=(150, 155, 165))
                draw.line(pts + [pts[0]], fill=(150, 155, 165), width=2)
        for cb in heating_res.get("crawlspaceBlocks") or []:
            bno = int(cb["no"])
            col = COLORS["blue"] if bno == 1 else COLORS["red"]
            sps = cb.get("sub_polygons") or ([cb["polygon"]] if cb.get("polygon") else [])
            for poly in sps:
                if len(poly) >= 3:
                    pts = [map_pt(p) for p in poly]
                    draw.line(pts + [pts[0]], fill=col, width=6 if bno in (1, 2) else 4)
            cen = cb.get("centroid")
            if cen and vx0 <= cen[0] <= vx1 and vy0 <= cen[1] <= vy1:
                px, py = map_pt(cen)
                lbl = "①給気" if bno == 1 else ("②熱源" if bno == 2 else f"床下{bno}")
                draw.rectangle([(px - 34, py - 12), (px + 34, py + 12)], fill=(255, 255, 255), outline=col, width=2)
                draw.text((px - 29, py - 9), lbl, fill=col, font=f_lbl)

    p_tl = map_pt((fx0, fy1))
    p_br = map_pt((fx1, fy0))
    draw.rectangle([p_tl, p_br], outline=(220, 30, 160), width=2)
    draw.rectangle([(0, 0), (W, 40)], fill=(30, 40, 54))
    draw.text((14, 9), f"[{story}] {title}"[:68], fill=(255, 255, 255), font=f_hdr)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)


def evaluate_case(
    sen_bin: Path,
    case_cfg: dict[str, Any],
    out_dir: Path,
) -> dict[str, Any]:
    cid = str(case_cfg["id"])
    primary_jww = Path(case_cfg["jww"])
    extras = [Path(x) for x in (case_cfg.get("extras") or [])]
    case_dir = out_dir / cid
    work_dir = case_dir / "work"
    crops_dir = case_dir / "crops"
    if work_dir.exists():
        shutil.rmtree(work_dir)
    if crops_dir.exists():
        shutil.rmtree(crops_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    crops_dir.mkdir(parents=True, exist_ok=True)

    pdf_out = case_dir / f"{cid}_SIM.pdf"
    rep_json = work_dir / "loop_report.json"
    out_jww = work_dir / "sim_out.jww"

    params = {
        "city": case_cfg.get("city", "札幌"),
        "mode": "both",
        "preliminary": True,
        "preview": True,
        "applyOption": "A",
        "pdfOut": str(pdf_out),
    }
    params.update(case_cfg.get("params") or {})

    u_cmd = [str(sen_bin), "understand", str(primary_jww)]
    for ex in extras:
        u_cmd.extend(["--extra", str(ex)])
    u_res = subprocess.run(u_cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)
    building_ir = json.loads(u_res.stdout) if u_res.returncode == 0 else {}

    l_cmd = [
        str(sen_bin), "loop", str(primary_jww),
        "--plugin", f"{sys.executable} plugins/sen_sim/cli_plugin.py",
        "--out", str(out_jww),
        "--companion-dir", str(work_dir / "companions"),
        "--report", str(rep_json),
        "--params", json.dumps(params, ensure_ascii=False),
    ]
    for ex in extras:
        l_cmd.extend(["--extra", str(ex)])
    l_res = subprocess.run(l_cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)
    if l_res.returncode != 0:
        return {
            "id": cid,
            "error": f"sen loop failed: {l_res.stderr.strip()[:300]}",
            "score_0_100": 0.0,
            "passed": False,
            "total_hard_violations": 99,
        }

    loop_rep = json.loads(rep_json.read_text(encoding="utf-8"))
    last_iter_res = loop_rep.get("results") or ((loop_rep.get("iterations") or [{}])[-1].get("results")) or {}
    heating_res = last_iter_res.get("heating") or {}
    pdf_collisions = int((last_iter_res.get("pdfLayoutQa") or {}).get("overlapCount", 0))
    audit = last_iter_res.get("blockZukeAudit") or heating_res.get("blockZukeAudit")
    if not audit:
        return {
            "id": cid,
            "error": "sen loop did not emit blockZukeAudit (non-hashira fallback?)",
            "score_0_100": 0.0,
            "passed": False,
            "total_hard_violations": 99,
        }
    # Fold rendered PDF collision count into final audit result
    audit["metrics"]["pdf_collisions"] = pdf_collisions
    if pdf_collisions > 0:
        audit["total_hard_violations"] += pdf_collisions
        audit["score_0_100"] = round(max(0.0, float(audit["score_0_100"]) - pdf_collisions * 3.0), 2)
        audit["passed"] = False

    p1_png = case_dir / f"{cid}_p1.png"
    if pdf_out.exists():
        subprocess.run(
            ["qlmanage", "-t", "-s", "2400", "-o", str(case_dir), str(pdf_out)],
            capture_output=True,
            check=False,
        )
        ql_png = case_dir / f"{pdf_out.name}.png"
        if ql_png.exists():
            ql_png.replace(p1_png)

    crop_paths: list[str] = []
    for vi, v in enumerate((audit.get("violations") or [])[:6], start=1):
        cpath = crops_dir / f"viol_{vi:02d}_{v['story']}_{v['kind']}.png"
        _render_loop_diagnostic_crop(cpath, building_ir, heating_res, v["story"], v["bbox_mm"], v["detail"])
        crop_paths.append(str(cpath))

    cb_sup = next((b for b in (heating_res.get("crawlspaceBlocks") or []) if int(b["no"]) == 1), None)
    if cb_sup and cb_sup.get("bbox"):
        sb = cb_sup["bbox"]
        p_b = crops_dir / "check_B_supply_and_crawl.png"
        _render_loop_diagnostic_crop(
            p_b, building_ir, heating_res, "B",
            [sb[0] - 2800.0, sb[1] - 2800.0, sb[2] + 2800.0, sb[3] + 2800.0],
            f"{cid} Crawlspace ①給気室 & ②熱源室",
        )
        crop_paths.append(str(p_b))
        p_1f = crops_dir / "check_1F_stair_and_core.png"
        _render_loop_diagnostic_crop(
            p_1f, building_ir, heating_res, "1F",
            [sb[0] - 2800.0, sb[1] - 2800.0, sb[2] + 2800.0, sb[3] + 2800.0],
            f"{cid} 1F Stair / Wet-Core / Alcoves",
        )
        crop_paths.append(str(p_1f))

    rooms_2f = [r for r in (heating_res.get("rooms") or []) if r.get("story") == "2F"]
    if rooms_2f:
        hall_2f = next((r for r in rooms_2f if any(k in str(r.get("name", "")) for k in ("階段", "ホール", "廊下"))), rooms_2f[0])
        hb = ((heating_res.get("hashiraRoomGeom") or {}).get(hall_2f["ref"]) or {}).get("bbox") or hall_2f.get("bbox")
        if hb:
            p_2f = crops_dir / "check_2F_hall_and_stair.png"
            _render_loop_diagnostic_crop(
                p_2f, building_ir, heating_res, "2F",
                [hb[0] - 1500.0, hb[1] - 1500.0, hb[2] + 1500.0, hb[3] + 1500.0],
                f"{cid} 2F Hall & Staircase",
            )
            crop_paths.append(str(p_2f))

    shutil.rmtree(work_dir, ignore_errors=True)

    return {
        "id": cid,
        "passed": audit["passed"],
        "score_0_100": audit["score_0_100"],
        "total_hard_violations": audit["total_hard_violations"],
        "metrics": audit["metrics"],
        "repairs_applied": heating_res.get("repairsApplied") or [],
        "violations": audit["violations"],
        "pdf_path": str(pdf_out) if pdf_out.exists() else None,
        "page1_png": str(p1_png) if p1_png.exists() else None,
        "crops": crop_paths,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify BAQOOL Block-Zuke v2 (true sen loop deliverable audit)")
    ap.add_argument("--manifest", help="Path to corpus manifest JSON")
    ap.add_argument("--jww", help="Single primary JWW file")
    ap.add_argument("--extra", action="append", default=[], help="Extra JWW files for single case")
    ap.add_argument("--out-dir", required=True, help="Output directory for summary.json and visual crops")
    args = ap.parse_args()

    sen_bin = REPO_ROOT / "target" / "release" / "sen"
    if not sen_bin.exists():
        print(f"ERROR: {sen_bin} not found. Run `cargo build --release --bin sen` first.", file=sys.stderr)
        return 2

    cases: list[dict[str, Any]] = []
    if args.manifest:
        mdata = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        cases = list(mdata.get("cases") or [])
    elif args.jww:
        cases = [{"id": "single_case", "jww": args.jww, "extras": args.extra}]
    else:
        print("ERROR: Provide either --manifest or --jww", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    results = [evaluate_case(sen_bin, c, out_dir) for c in cases]
    scores = [float(r.get("score_0_100", 0.0)) for r in results]
    tot_viol = sum(int(r.get("total_hard_violations", 0)) for r in results)
    passed_cnt = sum(1 for r in results if r.get("passed"))

    summary = {
        "oracle_version": 3,
        "cases_evaluated": len(results),
        "cases_passed": passed_cnt,
        "all_passed": passed_cnt == len(results) and len(results) > 0,
        "mean_score_0_100": round(sum(scores) / max(1, len(scores)), 2),
        "min_score_0_100": round(min(scores) if scores else 0.0, 2),
        "total_hard_violations": tot_viol,
        "cases": results,
    }
    summary_path = out_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=" * 96)
    print(
        f"VERIFY-BLOCK-ZUKE v3 | Cases: {passed_cnt}/{len(results)} passed | "
        f"Mean Score: {summary['mean_score_0_100']:.2f}/100 | "
        f"Min Score: {summary['min_score_0_100']:.2f}/100 | "
        f"Total Hard Violations: {tot_viol}"
    )
    print("-" * 102)
    print(f"{'Case ID':<20} {'Score':>7} {'Viol':>5} {'P95Zure':>8} {'OffW':>5} {'Uncov':>5} {'Bleed':>5} {'Stair':>5} {'Disc':>5} {'Tent':>5} {'Merge':>5} {'Crawl':>5} {'PDFCol':>6}")
    for r in results:
        if r.get("error"):
            print(f"{r['id']:<20} {'ERR':>7}  {r['error']}")
            continue
        m = r["metrics"]
        print(
            f"{r['id']:<20} {r['score_0_100']:>7.2f} {r['total_hard_violations']:>5d} "
            f"{m['wall_zure_p95_mm']:>6.1f}mm {m['off_wall_edges']:>5d} "
            f"{m['uncovered_indoor_labels']:>5d} {m['exterior_bleed_labels']:>5d} "
            f"{m['uncovered_stairs']:>5d} {m['disconnected_blocks']:>5d} "
            f"{m['tentacle_cells']:>5d} {m['merged_room_violations']:>5d} "
            f"{m['crawl_violations']:>5d} {m['pdf_collisions']:>6d}"
        )
    print("=" * 96)
    print(f"Summary written to: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
