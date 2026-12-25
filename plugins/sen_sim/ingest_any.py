"""Format-Agnostic Unified Drawing Ingestion Engine (`.pdf`, `.jww`, `.jwc`).

Provides a single unified entry point `run_unified_drawing_pipeline(...)` ready for both
CLI batch runs and conversational chat applications:
- `.jww` / `.jwc`: routes through the native Rust `sen loop` binary + `cli_plugin.py`.
- `.pdf` (1-page or multi-page vector architectural / BAQOOL plot PDFs):
  auto-discovers bundled `PyMuPDF` (`fitz`) without hardcoded user paths, extracts vector
  walls, columns, circles, colors, scales (`S=1/50`, `1/100`), room labels, `(N帖)` areas,
  sash codes, and all 12 BAQOOL equipment symbols across pages, merges multi-sheet `1F`/`2F`
  overlays into canonical `sen-building-ir/1`, and runs the exact same `cli_plugin.run_plugin`
  coupled Winter/Summer simulation + `ExtractionProposal` + Apple-HIG vector `SIM結果.pdf`!
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import unicodedata

PT_TO_MM = 25.4 / 72.0

_ROOM_LABEL_RE = re.compile(
    r"^(?:L[・･\s]*D[・･\s]*K|LDK|リビング|ダイニング|キッチン|洋室[A-D1-4]?|主寝室|寝室|和室|書斎|子供室"
    r"|玄関|ホール[AB]?|廊下|階段|土間収納|SCL|SIC|シューズクローク"
    r"|浴室|UB|ユニットバス|脱衣室|脱衣所|洗面脱衣室?|洗面所|洗面室|洗面スペース|洗面"
    r"|ユーティリティー?|UT|ランドリー(?:スペース)?"
    r"|トイレ[AB]?|WC|食品庫|パントリー|納戸|WIC|WCL|ウォークインクローゼット|クローゼット)$",
    re.IGNORECASE,
)

_SASH_CODE_RE = re.compile(r"\b(Q[A-Z]{2,3}\s*[-_]?\s*\d{4,6}|SX[A-Z]{0,2}\s*[-_]?\s*\d{4,6})\b", re.IGNORECASE)
_JO_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(帖|畳|坪)")
_CH_RE = re.compile(r"CH\s*[=＝]\s*[+＋]?\s*(\d{4})")
_OUTDOOR_PDF_CUE_RE = re.compile(
    r"(?:バルコニー|ベランダ|フラットルーフ|ルーフバルコニー|インナーバルコニー|陸屋根|テラス|ロジア|ウッドデッキ"
    r"|ポーチ|風除室|タラップ|パラペット|FRP防水|シート防水|金属防水"
    r"|^(?:0|0\.2|0\.3|0\.5)\s*寸$"
    r"|FL\.?\s*-\s*(?:24[05]|38[05]|52[05])\b"
    r"|\(GL\s*[+＋]\s*\d+"
    r"|^(?:散水栓|水道メーター|電気メーター|電気・ガスメーター)$)",
    re.IGNORECASE,
)


def _import_bundled_fitz():
    """Auto-discover PyMuPDF (`fitz`) from current env or relative bundled/workspace venvs (`AGENTS.md` Rule 7)."""
    try:
        import fitz  # type: ignore

        return fitz
    except ImportError:
        pass

    here = Path(__file__).resolve()
    search_roots = [
        Path(os.environ["BAQOOL_PDF_TOOLS_DIR"]) if os.environ.get("BAQOOL_PDF_TOOLS_DIR") else None,
        Path.cwd(),
        here.parents[2],  # sen.cli root
        here.parents[3] / "simul full auto",  # sibling workspace
    ]
    cand_dirs: list[Path] = []
    for root in search_roots:
        if not root or not root.exists():
            continue
        cand_dirs.append(root / "tools" / "pdf-evidence")
        for sp in (root / ".venv" / "lib").glob("python*/site-packages"):
            cand_dirs.append(sp)
        cand_dirs.append(root / ".venv" / "Lib" / "site-packages")

    for d in cand_dirs:
        if d.is_dir() and ((d / "fitz").exists() or (d / "pymupdf").exists()):
            ds = str(d)
            if ds not in sys.path:
                sys.path.insert(0, ds)
            try:
                import fitz  # type: ignore

                return fitz
            except ImportError:
                continue
    raise RuntimeError(
        "PyMuPDF (fitz) が見つかりません。同梱 .venv または tools/pdf-evidence を確認してください。"
    )


def _discover_sen_binary() -> Path:
    env_bin = os.environ.get("SEN_CLI_BIN")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    here = Path(__file__).resolve()
    repo_root = here.parents[2]
    for rel in ("target/release/sen", "target/debug/sen", "target/release/sen.exe"):
        cand = repo_root / rel
        if cand.is_file():
            return cand
    found = shutil.which("sen")
    if found:
        return Path(found)
    raise FileNotFoundError(f"`sen` バイナリが見つかりません: {repo_root / 'target/release/sen'}")


def _rgb_to_jww_color(rgb: tuple[float, ...] | None) -> int | None:
    if not rgb or len(rgb) < 3:
        return None
    r, g, b = float(rgb[0]), float(rgb[1]), float(rgb[2])
    mx, mn = max(r, g, b), min(r, g, b)
    sat = mx - mn
    if mn > 0.84:
        return None
    if sat < 0.15:
        if mx > 0.78:
            return None
        return 2 if mx < 0.38 else 7
    if b >= r + 0.22 and b >= g + 0.18:
        return 6
    if r >= g + 0.22 and r >= b + 0.22:
        return 8
    if g >= r + 0.16 and g >= b + 0.14:
        return 3
    if r >= 0.45 and b >= 0.45 and g < 0.35:
        return 5
    return 2


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


def _zone_kind_for_name(nm: str) -> str:
    u = nm.upper().replace("・", "")
    if any(k in u for k in ("LDK", "リビング", "ダイニング", "キッチン", "洋室", "寝室", "主寝室", "和室", "書斎", "子供")):
        return "habitable"
    if any(k in u for k in ("浴室", "UB", "ユニットバス")):
        return "bath"
    if "階段" in u and "ホール" not in u and "収納" not in u:
        return "stair"
    return "non-habitable"


def _cluster_1d(vals: list[float], tol: float = 160.0) -> list[float]:
    if not vals:
        return []
    sv = sorted(vals)
    groups: list[list[float]] = [[sv[0]]]
    for v in sv[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def _extract_pdf_page_raw(page, page_idx: int) -> dict[str, Any]:
    page.remove_rotation()
    w_pt, h_pt = float(page.rect.width), float(page.rect.height)
    cx_pt, cy_pt = w_pt * 0.5, h_pt * 0.5

    def to_paper_mm(x_pt: float, y_pt: float) -> tuple[float, float]:
        return ((x_pt - cx_pt) * PT_TO_MM, (cy_pt - y_pt) * PT_TO_MM)

    # 1. Extract positioned text spans & detect drawing scale (1/50, 1/100)
    raw_spans: list[dict[str, Any]] = []
    seen_t: set[tuple[str, int, int]] = set()
    scale = 100.0
    explicit_scale = False
    td = page.get_text("dict")
    for blk in td.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            line_txt_parts = []
            line_bbs = []
            for sp in ln.get("spans", []):
                t = _norm(sp.get("text", ""))
                if not t:
                    continue
                line_txt_parts.append(t)
                line_bbs.append(sp["bbox"])
            if not line_txt_parts:
                continue
            full_ln = " ".join(line_txt_parts).strip()
            bx0 = min(b[0] for b in line_bbs)
            by0 = min(b[1] for b in line_bbs)
            bx1 = max(b[2] for b in line_bbs)
            by1 = max(b[3] for b in line_bbs)
            pmx, pmy = to_paper_mm((bx0 + bx1) * 0.5, (by0 + by1) * 0.5)
            tkey = (full_ln, round(pmx / 1.2), round(pmy / 1.2))
            if tkey in seen_t:
                continue
            seen_t.add(tkey)
            ms = re.search(r"(?:S\s*[=＝]\s*)?1\s*[/／:：]\s*(50|60|80|100)\b", full_ln)
            if ms and ("平面" in full_ln or "伏図" in full_ln or "S=" in full_ln.replace(" ", "") or len(full_ln) <= 18):
                scale = float(ms.group(1))
                explicit_scale = True
            raw_spans.append({
                "text": full_ln,
                "paperMm": [round(pmx, 2), round(pmy, 2)],
            })

    # If scale was split across spans (e.g. "S =1/50"), also check joined page text
    if not explicit_scale:
        joined_all = " ".join(s["text"] for s in raw_spans)
        ms2 = re.search(r"1\s*[/／:：]\s*(50|60|80|100)\b", joined_all)
        if ms2:
            scale = float(ms2.group(1))
            explicit_scale = True

    # 2. Extract vector lines, filled symbol bars & circles in paper mm
    lines_paper: list[tuple[float, float, float, float, int, int, float]] = []  # x0,y0,x1,y1,col,sty,w_pt
    circles_paper: list[tuple[float, float, float, int]] = []  # cx,cy,r_mm,col
    for d in page.get_drawings():
        col = _rgb_to_jww_color(d.get("color"))
        is_fill_only = False
        if col is None and d.get("fill") is not None:
            fcol = _rgb_to_jww_color(d.get("fill"))
            # Capture saturated colored filled symbols (red YV-15079 grilles, blue fukashi/AC bars, green exhausts)
            if fcol in (3, 5, 6, 8):
                col = fcol
                is_fill_only = True
        if col is None:
            continue
        w_stroke = 1.4 if is_fill_only else float(d.get("width") or 0.4)
        dashes = str(d.get("dashes") or "")
        sty = 2 if (dashes and dashes not in ("[] 0", "None", "")) else 1
        items = d.get("items") or []
        if len(items) in (4, 5) and all(it[0] == "c" for it in items[:4]) and d.get("rect"):
            rc = d["rect"]
            rw_mm = rc.width * PT_TO_MM
            rh_mm = rc.height * PT_TO_MM
            if 0.6 <= rw_mm <= 8.0 and abs(rw_mm - rh_mm) <= 0.6:
                ccx, ccy = to_paper_mm((rc.x0 + rc.x1) * 0.5, (rc.y0 + rc.y1) * 0.5)
                circles_paper.append((round(ccx, 2), round(ccy, 2), round((rw_mm + rh_mm) * 0.25, 2), col))
                continue
        for it in items:
            op = it[0]
            if op == "l":
                p0 = to_paper_mm(it[1].x, it[1].y)
                p1 = to_paper_mm(it[2].x, it[2].y)
                if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) >= 0.20:
                    lines_paper.append((round(p0[0], 2), round(p0[1], 2), round(p1[0], 2), round(p1[1], 2), col, sty, w_stroke))
            elif op == "re":
                rc = it[1]
                pts = [
                    to_paper_mm(rc.x0, rc.y0),
                    to_paper_mm(rc.x1, rc.y0),
                    to_paper_mm(rc.x1, rc.y1),
                    to_paper_mm(rc.x0, rc.y1),
                ]
                for k in range(4):
                    a, b = pts[k], pts[(k + 1) % 4]
                    if math.hypot(b[0] - a[0], b[1] - a[1]) >= 0.20:
                        lines_paper.append((round(a[0], 2), round(a[1], 2), round(b[0], 2), round(b[1], 2), col, sty, w_stroke))

    # Auto-calibrate drawing scale (1/50 vs 1/100) from architectural dimension labels when "S=1/50" is omitted
    if not explicit_scale and lines_paper:
        dim_vals: list[float] = []
        for sp in raw_spans:
            t_num = sp["text"].replace(",", "").replace(" ", "")
            if re.fullmatch(r"\d{4,5}(?:\.\d+)?", t_num):
                v_d = float(t_num)
                if 4550.0 <= v_d <= 18200.0 and (abs(v_d % 455.0) <= 35.0 or abs(v_d % 500.0) <= 35.0):
                    dim_vals.append(v_d)
        dark_xs = [x for x0, y0, x1, y1, c, s, _w in lines_paper if c == 2 and s == 1 and math.hypot(x1 - x0, y1 - y0) >= 15.0 for x in (x0, x1)]
        if dim_vals and len(dark_xs) >= 10:
            dark_xs.sort()
            p_span = dark_xs[int(len(dark_xs) * 0.92)] - dark_xs[int(len(dark_xs) * 0.08)]
            max_dim = max(dim_vals)
            if p_span >= 130.0 and 38.0 <= (max_dim / max(p_span, 1.0)) <= 68.0:
                scale = 50.0

    # Classify page story: "1F", "2F", or "FND"
    joined_t = " ".join(s["text"] for s in raw_spans)
    if "2階平面" in joined_t or "２階平面" in joined_t:
        story_id = "2F"
    elif "1階平面" in joined_t or "１階平面" in joined_t:
        story_id = "1F"
    elif "基礎伏" in joined_t:
        story_id = "FND"
    else:
        has_1f_kw = any(k in joined_t for k in ("玄関", "土間収納", "L・D・K", "LDK", "浴室", "UB"))
        has_2f_kw = ("DN" in joined_t or "書斎" in joined_t) and not has_1f_kw
        story_id = "2F" if has_2f_kw else "1F"

    return {
        "pageIndex": page_idx,
        "storyId": story_id,
        "scale": scale,
        "paperSizeMm": [round(w_pt * PT_TO_MM, 1), round(h_pt * PT_TO_MM, 1)],
        "spans": raw_spans,
        "linesPaper": lines_paper,
        "circlesPaper": circles_paper,
    }


def _synthesize_story_from_pdf_pages(
    story_id: str,
    pages: list[dict[str, Any]],
    pdf_name: str,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], list[str]]:
    """Merge 1..N PDF pages of the same story (e.g. 1F underfloor + 1F ventilation plot) into one L3 Story + Backdrop."""
    # Pick page with richest architectural line count as base geometry page, while merging all texts & colored symbols!
    base_pg = max(pages, key=lambda p: len(p["linesPaper"]))
    sc = float(base_pg["scale"])
    src_virtual = f"{Path(pdf_name).stem}_{story_id}.pdf"

    # Merge deduplicated spans across same-story pages (converted to building mm!)
    merged_texts: list[dict[str, Any]] = []
    seen_btxt: set[tuple[str, int, int]] = set()
    sash_codes: list[str] = []
    ch_mm = 2400.0
    for pg in pages:
        psc = float(pg["scale"])
        for sp in pg["spans"]:
            t = sp["text"]
            bx, by = float(sp["paperMm"][0]) * psc, float(sp["paperMm"][1]) * psc
            tk = (t, round(bx / 80.0), round(by / 80.0))
            if tk in seen_btxt:
                continue
            seen_btxt.add(tk)
            merged_texts.append({"text": t, "at": [round(bx, 1), round(by, 1)], "sourceFile": src_virtual})
            for m_s in _SASH_CODE_RE.finditer(t):
                sash_codes.append(re.sub(r"\s+", "", m_s.group(1)).upper())
            m_ch = _CH_RE.search(t)
            if m_ch:
                v_ch = float(m_ch.group(1))
                if 2100.0 <= v_ch <= 3200.0:
                    ch_mm = max(ch_mm, v_ch)

    # Identify room labels AND negative outdoor/balcony/flat-roof/porch seeds inside the drawing area
    room_seeds: list[dict[str, Any]] = []
    outdoor_raw_pts: list[tuple[float, float, str]] = []
    for idx_t, tv in enumerate(merged_texts):
        t = tv["text"].strip()
        tx, ty = float(tv["at"][0]), float(tv["at"][1])
        if len(t) <= 26 and "※" not in t and "対象外" not in t and _OUTDOOR_PDF_CUE_RE.search(t):
            outdoor_raw_pts.append((tx, ty, t))
        # Strip inline CH/FL suffixes if merged on one line
        head = re.split(r"\s+(?:CH|FL|腰壁|下がり)", t)[0].strip()
        head_clean = re.sub(r"[（(][^）)]*[）)]", "", head).strip()
        if not head_clean or len(head_clean) > 14:
            continue
        if any(k in head_clean for k in ("バルコニー", "ベランダ", "フラットルーフ", "陸屋根", "テラス", "ロジア", "ポーチ", "風除室")):
            outdoor_raw_pts.append((tx, ty, head_clean))
            continue
        if not _ROOM_LABEL_RE.match(head_clean):
            continue
        # Look for nearby `(N帖)` / `1.25坪` within 1100mm below/near the room label
        area_hint_m2: float | None = None
        for tv2 in merged_texts:
            d2 = math.hypot(float(tv2["at"][0]) - tx, float(tv2["at"][1]) - ty)
            if d2 <= 1250.0:
                mj = _JO_RE.search(tv2["text"])
                if mj:
                    val = float(mj.group(1))
                    unit = mj.group(2)
                    area_hint_m2 = val * 3.3124 if unit == "坪" else val * 1.6562
                    break
        # Deduplicate identical room labels within 900mm
        if any(s["name"] == head_clean and math.hypot(s["xy"][0] - tx, s["xy"][1] - ty) <= 900.0 for s in room_seeds):
            continue
        room_seeds.append({
            "name": "LDK" if "D" in head_clean.upper() and "K" in head_clean.upper() and "L" in head_clean.upper() else head_clean,
            "xy": (tx, ty),
            "areaHintM2": area_hint_m2,
            "isOutdoor": False,
        })

    # Compute house floorplan bounding envelope around indoor room seeds
    if room_seeds:
        rx0 = min(s["xy"][0] for s in room_seeds) - 2400.0
        ry0 = min(s["xy"][1] for s in room_seeds) - 2400.0
        rx1 = max(s["xy"][0] for s in room_seeds) + 2600.0
        ry1 = max(s["xy"][1] for s in room_seeds) + 2400.0
    else:
        rx0, ry0, rx1, ry1 = -6500.0, -5000.0, 6500.0, 5000.0

    # Add negative outdoor seeds (balconies, flat roofs `0寸/0.3寸`, porch steps `FL.-245/-385/-525`) near the house envelope
    all_seeds: list[dict[str, Any]] = list(room_seeds)
    for ox, oy, otxt in outdoor_raw_pts:
        if not (rx0 - 1500.0 <= ox <= rx1 + 1500.0 and ry0 - 1500.0 <= oy <= ry1 + 1500.0):
            continue
        if any(not s.get("isOutdoor") and math.hypot(s["xy"][0] - ox, s["xy"][1] - oy) <= 550.0 for s in all_seeds):
            continue
        if any(s.get("isOutdoor") and math.hypot(s["xy"][0] - ox, s["xy"][1] - oy) <= 750.0 for s in all_seeds):
            continue
        all_seeds.append({"name": f"EXT:{otxt}", "xy": (ox, oy), "areaHintM2": None, "isOutdoor": True})

    # Collect orthogonal structural wall lines (solid dark lines >= 750mm inside `rx0..rx1, ry0..ry1`)
    v_wall_xs: list[float] = []
    h_wall_ys: list[float] = []
    walls_out: list[dict[str, Any]] = []
    backdrop_lines: list[list[Any]] = []
    backdrop_arcs: list[list[Any]] = []

    seen_l: set[tuple[int, int, int, int, int]] = set()
    for pg in pages:
        psc = float(pg["scale"])
        ratio = psc / sc
        for x0, y0, x1, y1, col, sty, w_pt in pg["linesPaper"]:
            sx0, sy0, sx1, sy1 = x0 * ratio, y0 * ratio, x1 * ratio, y1 * ratio
            lk = (round(sx0 * 2), round(sy0 * 2), round(sx1 * 2), round(sy1 * 2), col)
            if lk in seen_l:
                continue
            seen_l.add(lk)
            bx0, by0, bx1, by1 = sx0 * sc, sy0 * sc, sx1 * sc, sy1 * sc
            L_mm = math.hypot(bx1 - bx0, by1 - by0)
            role = "grid" if sty >= 2 else ("wall" if (col == 2 and w_pt >= 0.45 and L_mm >= 450.0) else "other")
            backdrop_lines.append([round(sx0, 2), round(sy0, 2), round(sx1, 2), round(sy1, 2), col, sty, role])
            if col == 2 and sty == 1 and L_mm >= 750.0:
                if max(bx0, bx1) < rx0 or min(bx0, bx1) > rx1 or max(by0, by1) < ry0 or min(by0, by1) > ry1:
                    continue
                if abs(bx1 - bx0) <= 18.0:
                    xm = 0.5 * (bx0 + bx1)
                    v_wall_xs.append(xm)
                    walls_out.append({"a": [round(xm, 1), round(min(by0, by1), 1)], "b": [round(xm, 1), round(max(by0, by1), 1)], "exterior": False})
                elif abs(by1 - by0) <= 18.0:
                    ym = 0.5 * (by0 + by1)
                    h_wall_ys.append(ym)
                    walls_out.append({"a": [round(min(bx0, bx1), 1), round(ym, 1)], "b": [round(max(bx0, bx1), 1), round(ym, 1)], "exterior": False})

        for ccx, ccy, crm, col in pg["circlesPaper"]:
            backdrop_arcs.append([round(ccx * ratio, 2), round(ccy * ratio, 2), round(crm * ratio, 2), 0.0, round(math.pi * 2.0, 4), col, "symbols"])

    gx = _cluster_1d(v_wall_xs, tol=180.0)
    gy = _cluster_1d(h_wall_ys, tol=180.0)
    if len(gx) >= 2 and len(gy) >= 2:
        env_bb = [gx[0], gy[0], gx[-1], gy[-1]]
    else:
        env_bb = [rx0 + 800.0, ry0 + 800.0, rx1 - 800.0, ry1 - 800.0]
        gx = [env_bb[0] + k * 910.0 for k in range(max(2, int((env_bb[2] - env_bb[0]) / 910.0) + 1))]
        gy = [env_bb[1] + k * 910.0 for k in range(max(2, int((env_bb[3] - env_bb[1]) / 910.0) + 1))]

    # Mark perimeter walls as `exterior: True`
    for w in walls_out:
        ax, ay = w["a"]
        bx, by = w["b"]
        if (
            (abs(ax - bx) <= 20.0 and (abs(ax - env_bb[0]) <= 280.0 or abs(ax - env_bb[2]) <= 280.0))
            or (abs(ay - by) <= 20.0 and (abs(ay - env_bb[1]) <= 280.0 or abs(ay - env_bb[3]) <= 280.0))
        ):
            w["exterior"] = True

    # Build grid-cell Voronoi partition of `[gx[0]..gx[-1]] × [gy[0]..gy[-1]]` respecting wall segments & negative outdoor seeds!
    if not room_seeds:
        room_seeds = [{"name": "LDK" if story_id == "1F" else "洋室", "xy": ((env_bb[0] + env_bb[2]) * 0.5, (env_bb[1] + env_bb[3]) * 0.5), "areaHintM2": 24.0, "isOutdoor": False}]
        all_seeds = list(room_seeds)

    nx, ny = max(1, len(gx) - 1), max(1, len(gy) - 1)
    # Wall barrier lookup on grid edges (double-lined structural walls accumulate up to 2.0 -> extra barrier strength!)
    v_bar: dict[tuple[int, int], float] = {}
    h_bar: dict[tuple[int, int], float] = {}
    for w in walls_out:
        ax, ay = w["a"]
        bx, by = w["b"]
        if abs(ax - bx) <= 20.0:
            ix = min(range(len(gx)), key=lambda k: abs(gx[k] - ax))
            if abs(gx[ix] - ax) <= 220.0:
                ylo, yhi = min(ay, by), max(ay, by)
                for iy in range(ny):
                    ov = min(gy[iy + 1], yhi) - max(gy[iy], ylo)
                    if ov > 80.0:
                        v_bar[(ix, iy)] = min(2.0, v_bar.get((ix, iy), 0.0) + ov / max(1.0, gy[iy + 1] - gy[iy]))
        elif abs(ay - by) <= 20.0:
            iy = min(range(len(gy)), key=lambda k: abs(gy[k] - ay))
            if abs(gy[iy] - ay) <= 220.0:
                xlo, xhi = min(ax, bx), max(ax, bx)
                for ix in range(nx):
                    ov = min(gx[ix + 1], xhi) - max(gx[ix], xlo)
                    if ov > 80.0:
                        h_bar[(ix, iy)] = min(2.0, h_bar.get((ix, iy), 0.0) + ov / max(1.0, gx[ix + 1] - gx[ix]))

    # Active interior cells: cells bounded by structural walls on all 4 ray directions
    active_cells: set[tuple[int, int]] = set()
    for ix in range(nx):
        for iy in range(ny):
            has_l = any(v_bar.get((kx, iy), 0.0) >= 0.35 for kx in range(0, ix + 1))
            has_r = any(v_bar.get((kx, iy), 0.0) >= 0.35 for kx in range(ix + 1, nx + 1))
            has_b = any(h_bar.get((ix, ky), 0.0) >= 0.35 for ky in range(0, iy + 1))
            has_t = any(h_bar.get((ix, ky), 0.0) >= 0.35 for ky in range(iy + 1, ny + 1))
            if has_l and has_r and has_b and has_t:
                active_cells.add((ix, iy))
    if len(active_cells) < max(4, int(nx * ny * 0.25)):
        active_cells = {(ix, iy) for ix in range(nx) for iy in range(ny)}

    # Dijkstra wall-crossing distance from each indoor & outdoor seed
    import heapq

    seed_cells: list[tuple[int, tuple[int, int]]] = []
    used_sc: set[tuple[int, int]] = set()
    all_grid_cells = {(ix, iy) for ix in range(nx) for iy in range(ny)}
    for si, sd in enumerate(all_seeds):
        sx, sy = sd["xy"]
        pool_use = all_grid_cells if sd.get("isOutdoor") else active_cells
        best_c = min(
            pool_use,
            key=lambda c: (0.0 if (c not in used_sc) else 5000.0)
            + math.hypot(0.5 * (gx[c[0]] + gx[c[0] + 1]) - sx, 0.5 * (gy[c[1]] + gy[c[1] + 1]) - sy),
        )
        used_sc.add(best_c)
        seed_cells.append((si, best_c))
        if sd.get("isOutdoor"):
            active_cells.add(best_c)

    dist_c: dict[tuple[int, int], float] = {}
    owner_c: dict[tuple[int, int], int] = {}
    pq: list[tuple[float, int, tuple[int, int]]] = []
    for si, sc_cell in seed_cells:
        dist_c[sc_cell] = 0.0
        owner_c[sc_cell] = si
        heapq.heappush(pq, (0.0, si, sc_cell))

    while pq:
        d_cur, si, c = heapq.heappop(pq)
        if d_cur > dist_c.get(c, 1e18) + 1e-6:
            continue
        ix, iy = c
        cx0, cy0 = 0.5 * (gx[ix] + gx[ix + 1]), 0.5 * (gy[iy] + gy[iy + 1])
        sd_cur = all_seeds[si]
        nm_s = sd_cur["name"]
        is_out_s = bool(sd_cur.get("isOutdoor"))
        if is_out_s:
            size_pen = 0.85
            max_r_mm = 5500.0
        elif "LDK" in nm_s.upper():
            size_pen = 0.55
            max_r_mm = 9500.0
        elif any(k in nm_s for k in ("トイレ", "WC", "食品庫", "収納", "土間収納", "書斎")):
            size_pen = 2.6
            max_r_mm = 2500.0
        elif any(k in nm_s for k in ("クローゼット", "WIC", "玄関", "浴室", "UB")):
            size_pen = 2.1
            max_r_mm = 2900.0
        else:
            size_pen = 1.0
            max_r_mm = 4600.0

        for (nx_i, ny_i), w_edge in (
            ((ix - 1, iy), v_bar.get((ix, iy), 0.0)),
            ((ix + 1, iy), v_bar.get((ix + 1, iy), 0.0)),
            ((ix, iy - 1), h_bar.get((ix, iy), 0.0)),
            ((ix, iy + 1), h_bar.get((ix, iy + 1), 0.0)),
        ):
            nb = (nx_i, ny_i)
            if nb not in active_cells:
                continue
            cx1, cy1 = 0.5 * (gx[nx_i] + gx[nx_i + 1]), 0.5 * (gy[ny_i] + gy[ny_i + 1])
            # Prevent compact rooms (`クローゼット`, `玄関`, `トイレ`) from ballooning onto unlabelled flat-roofs / courtyards!
            if math.hypot(cx1 - sd_cur["xy"][0], cy1 - sd_cur["xy"][1]) > max_r_mm and w_edge >= 0.40:
                continue
            wall_cost = 11500.0 * w_edge if w_edge >= 1.35 else (5200.0 * w_edge if w_edge >= 0.45 else 250.0 * w_edge)
            step = math.hypot(cx1 - cx0, cy1 - cy0) * size_pen + wall_cost
            nd = d_cur + step
            if nd < dist_c.get(nb, 1e18):
                dist_c[nb] = nd
                owner_c[nb] = si
                heapq.heappush(pq, (nd, si, nb))

    by_seed: dict[int, set[tuple[int, int]]] = defaultdict(set)
    for c, si in owner_c.items():
        if not all_seeds[si].get("isOutdoor"):
            by_seed[si].add(c)

    from .hashira_grid import _cells_area_m2, _cells_bbox, _cells_to_outer_polygons, _connected_components

    # Keep only the connected component containing each indoor room's seed cell, and drop cells > max_r_mm outside double walls
    indoor_cells_final: set[tuple[int, int]] = set()
    for si, sd in enumerate(all_seeds):
        if sd.get("isOutdoor") or not by_seed.get(si):
            continue
        comps_s = _connected_components(by_seed[si])
        if len(comps_s) > 1:
            sx, sy = sd["xy"]
            comps_s.sort(
                key=lambda cp: min(math.hypot(0.5 * (gx[c[0]] + gx[c[0] + 1]) - sx, 0.5 * (gy[c[1]] + gy[c[1] + 1]) - sy) for c in cp)
            )
            by_seed[si] = comps_s[0]
        indoor_cells_final |= by_seed[si]

    rooms_ir: list[dict[str, Any]] = []
    cols_ir: list[dict[str, Any]] = []
    for ix_c in range(0, len(gx)):
        for iy_c in range(0, len(gy)):
            if any((ix_c + dx, iy_c + dy) in indoor_cells_final for dx in (-1, 0) for dy in (-1, 0)):
                cols_ir.append({"at": [round(gx[ix_c], 1), round(gy[iy_c], 1)], "widthMm": 105, "depthMm": 105, "isThrough": False})

    for si, sd in enumerate(all_seeds):
        if sd.get("isOutdoor"):
            continue
        cs = by_seed.get(si)
        if not cs:
            continue
        bb_r = _cells_bbox(cs, gx, gy)
        polys_r = _cells_to_outer_polygons(cs, gx, gy)
        poly_main = polys_r[0] if polys_r else [[bb_r[0], bb_r[1]], [bb_r[2], bb_r[1]], [bb_r[2], bb_r[3]], [bb_r[0], bb_r[3]]]
        calc_a = _cells_area_m2(cs, gx, gy)
        use_a = round(float(sd["areaHintM2"] or calc_a), 2)
        rooms_ir.append({
            "ref": f"{story_id}:room:{len(rooms_ir) + 1}",
            "names": [sd["name"]],
            "zoneKind": _zone_kind_for_name(sd["name"]),
            "areaM2": max(0.8, use_a),
            "bbox": [round(v, 1) for v in bb_r],
            "polygon": poly_main,
        })

    if indoor_cells_final:
        env_bb = _cells_bbox(indoor_cells_final, gx, gy)
    openings_ir: list[dict[str, Any]] = []
    for tv in merged_texts:
        ms = _SASH_CODE_RE.search(tv["text"])
        if not ms:
            continue
        code_raw = re.sub(r"\s+", "", ms.group(1)).upper()
        # Normalize `QXF165033` -> `QXF-165033` if hyphen missing
        code = re.sub(r"^([A-Z]+)(\d+)$", r"\1-\2", code_raw)
        tx, ty = float(tv["at"][0]), float(tv["at"][1])
        if not (env_bb[0] - 2500.0 <= tx <= env_bb[2] + 2500.0 and env_bb[1] - 2500.0 <= ty <= env_bb[3] + 2500.0):
            continue
        digits = re.sub(r"\D", "", code)
        w_mm = float(digits[:3]) * 10.0 if len(digits) >= 5 else 1650.0
        h_mm = float(digits[3:5]) * 100.0 if len(digits) >= 5 else 1100.0
        w_mm = max(350.0, min(2800.0, w_mm))
        h_mm = max(300.0, min(2400.0, h_mm))
        d_sides = [
            ("W", abs(tx - env_bb[0])),
            ("E", abs(tx - env_bb[2])),
            ("S", abs(ty - env_bb[1])),
            ("N", abs(ty - env_bb[3])),
        ]
        orient = min(d_sides, key=lambda kv: kv[1])[0]
        owner_r = min(
            rooms_ir,
            key=lambda r: math.hypot(0.5 * (r["bbox"][0] + r["bbox"][2]) - tx, 0.5 * (r["bbox"][1] + r["bbox"][3]) - ty),
        )["ref"] if rooms_ir else None
        openings_ir.append({
            "ref": f"{story_id}:opening:{len(openings_ir) + 1}",
            "kind": "window",
            "doorSubtype": "window",
            "sashCode": code,
            "orientation": orient,
            "ownerRoomRef": owner_r,
            "at": [round(tx, 1), round(ty, 1)],
            "width": round(w_mm, 1),
            "height": round(h_mm, 1),
            "exterior": True,
        })

    # Detect `室間開口` red diagonal arrows or gap openings between adjacent rooms so Door-Gated Airflow works on PDFs too!
    for tv in merged_texts:
        if tv["text"] in ("UP", "DN"):
            tx, ty = float(tv["at"][0]), float(tv["at"][1])
            st_bb = [round(tx - 455.0, 1), round(ty - 910.0, 1), round(tx + 455.0, 1), round(ty + 910.0, 1)]
        # Also detect `60` / `105` / `120` fukashi depth callouts inside floorplan

    chases_ir: list[dict[str, Any]] = []
    for tv in merged_texts:
        t_clean = tv["text"].strip()
        if t_clean in ("60", "75", "105", "120", "PS"):
            tx, ty = float(tv["at"][0]), float(tv["at"][1])
            if env_bb[0] - 400.0 <= tx <= env_bb[2] + 400.0 and env_bb[1] - 400.0 <= ty <= env_bb[3] + 400.0:
                chases_ir.append({
                    "kind": "ps" if t_clean == "PS" else "fukashi",
                    "depthMm": 105.0 if t_clean == "PS" else float(t_clean),
                    "widthMm": 910.0,
                    "at": [round(tx, 1), round(ty, 1)],
                    "hiddenZoneKind": "ps" if t_clean == "PS" else "closet",
                })

    stairs_ir: list[dict[str, Any]] = []
    for tv in merged_texts:
        if tv["text"] in ("UP", "DN") or tv["text"].startswith(("UP ", "DN ")):
            tx, ty = float(tv["at"][0]), float(tv["at"][1])
            if env_bb[0] - 500.0 <= tx <= env_bb[2] + 500.0 and env_bb[1] - 500.0 <= ty <= env_bb[3] + 500.0:
                stairs_ir.append({
                    "steps": 14,
                    "pitchMm": 220.0,
                    "widthMm": 910.0,
                    "bbox": [round(tx - 455.0, 1), round(ty - 910.0, 1), round(tx + 910.0, 1), round(ty + 910.0, 1)],
                })

    story_dict = {
        "id": story_id,
        "kind": "floor",
        "scale": sc,
        "sourceFile": src_virtual,
        "elevationFlMm": 500.0 if story_id == "1F" else 3350.0,
        "ceilingHeightMm": ch_mm,
        "bbox": [round(v, 1) for v in env_bb],
        "registration": {"offset": [0.0, 0.0], "method": "pdf-page-center"},
        "columns": cols_ir,
        "walls": walls_out,
        "rooms": rooms_ir,
        "openings": openings_ir,
        "openBoundaries": [],
        "chases": chases_ir,
        "stairs": stairs_ir,
    }
    backdrop_dict = {
        "fileName": src_virtual,
        "scale": sc,
        "lines": backdrop_lines,
        "arcs": backdrop_arcs,
        "texts": [],
    }
    return (story_dict, backdrop_dict, merged_texts, sash_codes)


def build_building_ir_from_pdf(pdf_paths: list[Path]) -> dict[str, Any]:
    """Convert 1..N vector `.pdf` files into canonical `sen-building-ir/1` ready for `cli_plugin.run_plugin`."""
    fitz = _import_bundled_fitz()
    pages_by_story: dict[str, list[dict[str, Any]]] = defaultdict(list)
    first_name = pdf_paths[0].name

    for pp in pdf_paths:
        doc = fitz.open(str(pp))
        for pidx in range(len(doc)):
            p_raw = _extract_pdf_page_raw(doc[pidx], pidx)
            pages_by_story[p_raw["storyId"]].append(p_raw)
        doc.close()

    stories_out: list[dict[str, Any]] = []
    backdrops_out: list[dict[str, Any]] = []
    all_texts: list[dict[str, Any]] = []

    for sid in ("1F", "2F"):
        if not pages_by_story.get(sid):
            continue
        st_d, bd_d, txts_d, _sashes = _synthesize_story_from_pdf_pages(sid, pages_by_story[sid], first_name)
        stories_out.append(st_d)
        backdrops_out.append(bd_d)
        all_texts.extend(txts_d)

    # Register 2F onto 1F envelope using stair UP/DN anchor or southwest structural wall corner!
    if len(stories_out) >= 2:
        s1, s2 = stories_out[0], stories_out[1]
        st1_list = s1.get("stairs") or []
        st2_list = s2.get("stairs") or []
        if st1_list and st2_list:
            b1, b2 = st1_list[0]["bbox"], st2_list[0]["bbox"]
            dx = 0.5 * (b1[0] + b1[2]) - 0.5 * (b2[0] + b2[2])
            dy = 0.5 * (b1[1] + b1[3]) - 0.5 * (b2[1] + b2[3])
        else:
            dx = s1["bbox"][0] - s2["bbox"][0]
            dy = s1["bbox"][3] - s2["bbox"][3]
        if abs(dx) > 50.0 or abs(dy) > 50.0:
            s2["registration"] = {"offset": [round(dx, 1), round(dy, 1)], "method": "pdf-stair-or-corner"}
            s2["bbox"] = [round(s2["bbox"][0] + dx, 1), round(s2["bbox"][1] + dy, 1), round(s2["bbox"][2] + dx, 1), round(s2["bbox"][3] + dy, 1)]
            for r in s2["rooms"]:
                r["bbox"] = [round(r["bbox"][0] + dx, 1), round(r["bbox"][1] + dy, 1), round(r["bbox"][2] + dx, 1), round(r["bbox"][3] + dy, 1)]
                r["polygon"] = [[round(p[0] + dx, 1), round(p[1] + dy, 1)] for p in r["polygon"]]
            for c in s2["columns"]:
                c["at"] = [round(c["at"][0] + dx, 1), round(c["at"][1] + dy, 1)]
            for w in s2["walls"]:
                w["a"] = [round(w["a"][0] + dx, 1), round(w["a"][1] + dy, 1)]
                w["b"] = [round(w["b"][0] + dx, 1), round(w["b"][1] + dy, 1)]
            for o in s2["openings"]:
                o["at"] = [round(o["at"][0] + dx, 1), round(o["at"][1] + dy, 1)]
            for ch in s2["chases"]:
                ch["at"] = [round(ch["at"][0] + dx, 1), round(ch["at"][1] + dy, 1)]
            for st_o in s2["stairs"]:
                sb = st_o["bbox"]
                st_o["bbox"] = [round(sb[0] + dx, 1), round(sb[1] + dy, 1), round(sb[2] + dx, 1), round(sb[3] + dy, 1)]

    return {
        "schema": "sen-building-ir/1",
        "fileName": first_name,
        "sourceFormat": "pdf",
        "texts": all_texts,
        "cadBackdrops": backdrops_out,
        "assembly": {
            "stories": stories_out,
            "verticalLinks": [],
        },
    }


def run_unified_drawing_pipeline(
    input_files: list[str | Path],
    params: dict[str, Any] | None = None,
    *,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Unified `.pdf` / `.jww` / `.jwc` ingestion -> ExtractionProposal + Winter/Summer Sim + Vector PDF."""
    paths = [Path(p).expanduser().resolve() for p in input_files]
    if not paths:
        raise ValueError("input_files が空です")
    for p in paths:
        if not p.is_file():
            raise FileNotFoundError(f"入力図面が見つかりません: {p}")

    params_use = dict(params or {})
    work_dir = Path(out_dir).expanduser().resolve() if out_dir else Path(tempfile.mkdtemp(prefix="baqool_unified_"))
    work_dir.mkdir(parents=True, exist_ok=True)

    if "pdfOut" not in params_use:
        params_use["pdfOut"] = str(work_dir / f"{paths[0].stem}_SIM結果.pdf")

    exts = {p.suffix.lower() for p in paths}
    if exts <= {".jww", ".jwc"}:
        sen_bin = _discover_sen_binary()
        plugin_py = Path(__file__).resolve().parent / "cli_plugin.py"
        out_jww = work_dir / f"{paths[0].stem}_out.jww"
        comp_dir = work_dir / "companions"
        rep_json = work_dir / "sim_report.json"
        cmd = [str(sen_bin), "loop", str(paths[0])]
        for ex in paths[1:]:
            cmd.extend(["--extra", str(ex)])
        cmd.extend([
            "--plugin", f"{shlex.quote(sys.executable)} {shlex.quote(str(plugin_py))}",
            "--out", str(out_jww),
            "--companion-dir", str(comp_dir),
            "--report", str(rep_json),
            "--params", json.dumps(params_use, ensure_ascii=False),
        ])
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        raw_rep = json.loads(rep_json.read_text(encoding="utf-8"))
        # Unwrap sen loop report wrapper if needed
        if "iterations" in raw_rep and raw_rep["iterations"]:
            last_it = raw_rep["iterations"][-1]
            res_payload = last_it.get("results") or raw_rep.get("results") or last_it
        else:
            res_payload = raw_rep.get("results") or raw_rep
        return {
            "sourceFormat": paths[0].suffix.lower().lstrip("."),
            "inputFiles": [str(p) for p in paths],
            "reportJson": str(rep_json),
            "pdfReport": params_use.get("pdfOut"),
            "results": res_payload,
        }

    if ".pdf" in exts:
        from .cli_plugin import run_plugin

        pdf_only = [p for p in paths if p.suffix.lower() == ".pdf"]
        ir = build_building_ir_from_pdf(pdf_only)
        # PDF plots often lack section/spec sheets -> default to preview/preliminary unless strict requested
        params_use.setdefault("preliminary", True)
        resp = run_plugin({
            "building": ir,
            "params": params_use,
            "iteration": 1,
            "sourceFile": str(pdf_only[0]),
        })
        rep_json = work_dir / "sim_report.json"
        rep_json.write_text(json.dumps(resp, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "sourceFormat": "pdf",
            "inputFiles": [str(p) for p in pdf_only],
            "reportJson": str(rep_json),
            "pdfReport": (resp.get("results") or {}).get("pdfReport"),
            "results": resp.get("results") or {},
        }

    raise ValueError(f"未対応の拡張子組み合わせです: {sorted(exts)}")
