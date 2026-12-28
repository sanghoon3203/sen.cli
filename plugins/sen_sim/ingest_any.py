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
    r"^(?:L[・･\-\.\s]*D[・･\-\.\s]*K|LDK|居間[・･\s]*食堂|リビング(?:[・･\s]*ダイニング(?:[・･\s]*キッチン)?)?|ダイニング|キッチン"
    r"|洋室[A-D1-4]?|主寝室|寝室|和室|書斎|子供室|小上がり"
    r"|玄関|ホール[AB]?|廊下|階段|土間収納|SCL|SIC|シューズクローク"
    r"|浴室|UB|ユニットバス|脱衣室|脱衣所|洗面脱衣室?|洗濯物干室兼脱衣室|脱衣洗濯室|洗面所|洗面室|洗面スペース|洗面"
    r"|ユーティリティー?|UT|ランドリー(?:スペース|ルーム)?|物干室|家事室"
    r"|トイレ[AB]?|WC|食品庫|パントリー|納戸|WIC|WCL|ウォークイン[・･]?クローゼット|クローゼット|物入|階段下収納)$",
    re.IGNORECASE,
)

_SASH_CODE_RE = re.compile(
    r"\b(Q[A-Z]{2,3}\s*[-_]?\s*\d{4,6}|SX[A-Z]{0,2}\s*[-_]?\s*\d{4,6}|(?:F|HH|DS)\s*-\s*\d{4,6})\b",
    re.IGNORECASE,
)
_COMPACT_SASH_RE = re.compile(
    r"(Q[A-Z]{2,3}[-_]?\d{4,6}|SX[A-Z]{0,2}[-_]?\d{4,6}|(?:F|HH|DS)-\d{4,6})",
    re.IGNORECASE,
)
_JO_RE = re.compile(r"([0-9]+(?:\s*\.\s*[0-9]+)?)\s*(帖|畳|坪)")
_CH_RE = re.compile(r"(?:CH\s*[=＝]\s*[+＋]?|天井高(?:さ)?\s*[=＝:]?\s*)([23],?\d{3})")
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
    py_tag = f"python{sys.version_info.major}.{sys.version_info.minor}"
    cand_dirs: list[Path] = []
    for root in search_roots:
        if not root or not root.exists():
            continue
        cand_dirs.append(root / "tools" / "pdf-evidence")
        cand_dirs.append(root / ".venv" / "lib" / py_tag / "site-packages")
        cand_dirs.append(root / ".venv" / "Lib" / "site-packages")

    for d in cand_dirs:
        if d.is_dir() and ((d / "fitz").exists() or (d / "pymupdf").exists()):
            ds = str(d)
            added = ds not in sys.path
            if added:
                sys.path.insert(0, ds)
            try:
                import fitz  # type: ignore

                return fitz
            except Exception:
                if added and ds in sys.path:
                    sys.path.remove(ds)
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
    u = nm.upper().replace("・", "").replace("･", "")
    if any(k in u for k in ("LDK", "居間", "食堂", "リビング", "ダイニング", "キッチン", "洋室", "寝室", "主寝室", "和室", "書斎", "子供", "小上がり")):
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

    # 2. Extract vector lines, filled symbol bars, yellow exclusion zones & circles in paper mm
    lines_paper: list[tuple[float, float, float, float, int, int, float]] = []  # x0,y0,x1,y1,col,sty,w_pt
    circles_paper: list[tuple[float, float, float, int]] = []  # cx,cy,r_mm,col
    yellow_zones_paper: list[list[float]] = []  # [x0, y0, x1, y1] in paper mm
    red_bars_paper: list[tuple[float, float, float, float, bool, float]] = []  # cx, cy, long_mm, short_mm, is_fill, w_pt
    for d in page.get_drawings():
        fl_raw = d.get("fill")
        cl_raw = d.get("color")
        rc_d = d.get("rect")
        items = d.get("items") or []
        if rc_d:
            rw_pt, rh_pt = float(rc_d.width), float(rc_d.height)
            # Detect large yellow `BAQOOL範囲対象外` / `外気に接する床` highlight rectangles
            if (
                fl_raw
                and len(fl_raw) >= 3
                and float(fl_raw[0]) > 0.82
                and float(fl_raw[1]) > 0.82
                and float(fl_raw[2]) < 0.48
                and rw_pt > 40.0
                and rh_pt > 40.0
            ):
                p0_y = to_paper_mm(rc_d.x0, rc_d.y0)
                p1_y = to_paper_mm(rc_d.x1, rc_d.y1)
                yellow_zones_paper.append([
                    round(min(p0_y[0], p1_y[0]), 2),
                    round(min(p0_y[1], p1_y[1]), 2),
                    round(max(p0_y[0], p1_y[0]), 2),
                    round(max(p0_y[1], p1_y[1]), 2),
                ])
            # Detect vector red `床ガラリ` bars (filled = YV-15079, white/hollow stroked = YV-7560)
            is_r_fill = bool(fl_raw and len(fl_raw) >= 3 and float(fl_raw[0]) > 0.72 and float(fl_raw[1]) < 0.28 and float(fl_raw[2]) < 0.28)
            is_no_or_white_fill = (not fl_raw) or (len(fl_raw) >= 3 and min(float(fl_raw[0]), float(fl_raw[1]), float(fl_raw[2])) > 0.90)
            is_r_stroke = bool(cl_raw and len(cl_raw) >= 3 and float(cl_raw[0]) > 0.72 and float(cl_raw[1]) < 0.28 and float(cl_raw[2]) < 0.28 and is_no_or_white_fill and len(items) <= 2)
            if (is_r_fill or is_r_stroke) and rw_pt > 1.5 and rh_pt > 1.5:
                long_mm = max(rw_pt, rh_pt) * PT_TO_MM
                short_mm = min(rw_pt, rh_pt) * PT_TO_MM
                if 2.0 <= long_mm <= 45.0 and 0.4 <= short_mm <= 10.0:
                    rcx, rcy = to_paper_mm((rc_d.x0 + rc_d.x1) * 0.5, (rc_d.y0 + rc_d.y1) * 0.5)
                    w_pt_d = float(d.get("width") or (1.5 if is_r_fill else 0.0))
                    red_bars_paper.append((round(rcx, 2), round(rcy, 2), round(long_mm, 2), round(short_mm, 2), is_r_fill, round(w_pt_d, 2)))

        col = _rgb_to_jww_color(cl_raw)
        is_fill_only = False
        if col is None and fl_raw is not None:
            fcol = _rgb_to_jww_color(fl_raw)
            # Capture saturated colored filled symbols (red YV-15079 grilles, blue fukashi/AC bars, green exhausts)
            if fcol in (3, 5, 6, 8):
                col = fcol
                is_fill_only = True
        if col is None:
            continue
        w_stroke = 1.4 if is_fill_only else float(d.get("width") or 0.4)
        dashes = str(d.get("dashes") or "")
        sty = 2 if (dashes and dashes not in ("[] 0", "None", "")) else 1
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

    # Classify page story: "1F", "2F", or "FND" (ignore `※基礎伏図によって...` disclaimer mentions!)
    joined_t = " ".join(s["text"] for s in raw_spans)
    title_spans = [
        s["text"]
        for s in raw_spans
        if "※" not in s["text"] and "によって" not in s["text"] and "もとに" not in s["text"] and "作成後" not in s["text"]
    ]
    joined_title = " ".join(title_spans)
    if "2階平面" in joined_title or "２階平面" in joined_title:
        story_id = "2F"
    elif "1階平面" in joined_title or "１階平面" in joined_title:
        story_id = "1F"
    elif "基礎伏" in joined_title and len(joined_title) < 400:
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
        "yellowZonesPaper": yellow_zones_paper,
        "redBarsPaper": red_bars_paper,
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
    ch_samples: list[tuple[float, float, float]] = []  # (v_ch_mm, bx, by)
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
            t_comp_s = re.sub(r"\s+", "", t)
            for m_s in _COMPACT_SASH_RE.finditer(t_comp_s):
                s_norm = re.sub(r"^([A-Z]+)[-_]?(\d+)$", r"\1-\2", m_s.group(1).upper())
                sash_codes.append(s_norm)
            for m_ch in _CH_RE.finditer(t):
                v_ch = float(m_ch.group(1).replace(",", ""))
                if 2100.0 <= v_ch <= 3400.0:
                    ch_samples.append((v_ch, bx, by))

    # Story ceiling height = mode of detected CH annotations (smaller value on tie, default 2400mm)
    if ch_samples:
        ch_counts: dict[float, int] = defaultdict(int)
        for v_ch, _bx, _by in ch_samples:
            ch_counts[round(v_ch / 50.0) * 50.0] += 1
        ch_mm = sorted(ch_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    else:
        ch_mm = 2400.0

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
        if not head_clean or len(head_clean) > 16:
            continue
        if any(k in head_clean for k in ("バルコニー", "ベランダ", "フラットルーフ", "陸屋根", "テラス", "ロジア", "ポーチ", "風除室")):
            outdoor_raw_pts.append((tx, ty, head_clean))
            continue
        if not _ROOM_LABEL_RE.match(head_clean):
            continue
        # Look for nearby `(N帖)` / `1.25坪` within 1250mm below/near the room label
        area_hint_m2: float | None = None
        for tv2 in merged_texts:
            d2 = math.hypot(float(tv2["at"][0]) - tx, float(tv2["at"][1]) - ty)
            if d2 <= 1250.0:
                mj = _JO_RE.search(tv2["text"])
                if mj:
                    val = float(re.sub(r"\s+", "", mj.group(1)))
                    unit = mj.group(2)
                    area_hint_m2 = val * 3.3124 if unit == "坪" else val * 1.6562
                    break
        # Deduplicate identical room labels within 900mm
        norm_nm = (
            "LDK"
            if (
                ("D" in head_clean.upper() and "K" in head_clean.upper() and "L" in head_clean.upper())
                or ("居間" in head_clean and "食堂" in head_clean)
                or ("リビング" in head_clean and "ダイニング" in head_clean)
            )
            else head_clean
        )
        if any(s["name"] == norm_nm and math.hypot(s["xy"][0] - tx, s["xy"][1] - ty) <= 900.0 for s in room_seeds):
            continue
        room_seeds.append({
            "name": norm_nm,
            "xy": (tx, ty),
            "areaHintM2": area_hint_m2,
            "isOutdoor": False,
        })

    # Compute house floorplan bounding envelope around indoor room seeds (generous 6.2m wing span so large LDK wings are never clipped)
    if room_seeds:
        rx0 = min(s["xy"][0] for s in room_seeds) - 6200.0
        ry0 = min(s["xy"][1] for s in room_seeds) - 6200.0
        rx1 = max(s["xy"][0] for s in room_seeds) + 6200.0
        ry1 = max(s["xy"][1] for s in room_seeds) + 6200.0
    else:
        rx0, ry0, rx1, ry1 = -7500.0, -6500.0, 7500.0, 6500.0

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

    # Collect orthogonal structural wall lines while ignoring thin outer reference grid lines (`軸線`) & hatch hairlines!
    v_wall_xs: list[float] = []
    h_wall_ys: list[float] = []
    walls_out: list[dict[str, Any]] = []
    backdrop_lines: list[list[Any]] = []
    backdrop_arcs: list[list[Any]] = []

    raw_ortho_candidates: list[tuple[float, float, float, float, float]] = []  # ax, ay, bx, by, w_pt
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
            is_ortho = abs(bx1 - bx0) <= 18.0 or abs(by1 - by0) <= 18.0
            is_diag_hatch = (not is_ortho) and col == 2 and w_pt <= 0.32
            role = (
                "hatch"
                if is_diag_hatch
                else ("grid" if (sty >= 2 or (col == 2 and w_pt <= 0.28 and L_mm >= 2500.0)) else ("wall" if (col == 2 and w_pt >= 0.34 and L_mm >= 450.0) else "other"))
            )
            backdrop_lines.append([round(sx0, 2), round(sy0, 2), round(sx1, 2), round(sy1, 2), col, sty, role])
            if col == 2 and sty == 1 and L_mm >= 750.0 and is_ortho:
                if max(bx0, bx1) < rx0 or min(bx0, bx1) > rx1 or max(by0, by1) < ry0 or min(by0, by1) > ry1:
                    continue
                raw_ortho_candidates.append((bx0, by0, bx1, by1, w_pt))

        for ccx, ccy, crm, col in pg["circlesPaper"]:
            backdrop_arcs.append([round(ccx * ratio, 2), round(ccy * ratio, 2), round(crm * ratio, 2), 0.0, round(math.pi * 2.0, 4), col, "symbols"])

    # Filter out thin `0.24-0.25pt` reference grid hairlines (`軸線`) when thicker structural wall strokes (`>=0.34pt`) exist
    thick_count = sum(1 for *_, w_pt in raw_ortho_candidates if w_pt >= 0.34)
    min_wall_w_pt = 0.33 if thick_count >= 30 else 0.0
    v_segs_pre: list[tuple[float, float, float]] = []  # xm, y0, y1
    h_segs_pre: list[tuple[float, float, float]] = []  # ym, x0, x1
    for bx0, by0, bx1, by1, w_pt in raw_ortho_candidates:
        if w_pt < min_wall_w_pt:
            continue
        if abs(bx1 - bx0) <= 18.0:
            v_segs_pre.append((0.5 * (bx0 + bx1), min(by0, by1), max(by0, by1)))
        elif abs(by1 - by0) <= 18.0:
            h_segs_pre.append((0.5 * (by0 + by1), min(bx0, bx1), max(bx0, bx1)))

    # Lock true building perimeter using parallel double-wall pairs (`55..260mm` wall thickness) + indoor room seed hull
    dw_xs: list[float] = []
    for i_v, (xa, ya0, ya1) in enumerate(v_segs_pre):
        for xb, yb0, yb1 in v_segs_pre[i_v + 1 :]:
            if 55.0 <= abs(xa - xb) <= 260.0 and (min(ya1, yb1) - max(ya0, yb0)) >= 550.0:
                dw_xs.extend((xa, xb))
                break
    dw_ys: list[float] = []
    for i_h, (ya, xa0, xa1) in enumerate(h_segs_pre):
        for yb, xb0, xb1 in h_segs_pre[i_h + 1 :]:
            if 55.0 <= abs(ya - yb) <= 260.0 and (min(xa1, xb1) - max(xa0, xb0)) >= 550.0:
                dw_ys.extend((ya, yb))
                break

    if len(dw_xs) >= 4 and len(dw_ys) >= 4:
        clip_x0, clip_x1 = min(dw_xs) - 180.0, max(dw_xs) + 180.0
        clip_y0, clip_y1 = min(dw_ys) - 180.0, max(dw_ys) + 180.0
        if room_seeds:
            clip_x0 = min(clip_x0, min(s["xy"][0] for s in room_seeds) - 1500.0)
            clip_x1 = max(clip_x1, max(s["xy"][0] for s in room_seeds) + 1500.0)
            clip_y0 = min(clip_y0, min(s["xy"][1] for s in room_seeds) - 1500.0)
            clip_y1 = max(clip_y1, max(s["xy"][1] for s in room_seeds) + 1500.0)
    else:
        clip_x0, clip_y0, clip_x1, clip_y1 = rx0, ry0, rx1, ry1

    for xm, ylo, yhi in v_segs_pre:
        if clip_x0 <= xm <= clip_x1 and yhi >= clip_y0 and ylo <= clip_y1:
            cy0, cy1 = max(ylo, clip_y0), min(yhi, clip_y1)
            if cy1 - cy0 >= 550.0:
                v_wall_xs.append(xm)
                walls_out.append({"a": [round(xm, 1), round(cy0, 1)], "b": [round(xm, 1), round(cy1, 1)], "exterior": False})
    for ym, xlo, xhi in h_segs_pre:
        if clip_y0 <= ym <= clip_y1 and xhi >= clip_x0 and xlo <= clip_x1:
            cx0, cx1 = max(xlo, clip_x0), min(xhi, clip_x1)
            if cx1 - cx0 >= 550.0:
                h_wall_ys.append(ym)
                walls_out.append({"a": [round(cx0, 1), round(ym, 1)], "b": [round(cx1, 1), round(ym, 1)], "exterior": False})

    # Tag backdrop whiskers extending outside the locked building perimeter as `"dimension"` so PDF rendering stays clean
    if len(dw_xs) >= 4 and len(dw_ys) >= 4:
        for bl in backdrop_lines:
            bx_a, by_a, bx_b, by_b = bl[0] * sc, bl[1] * sc, bl[2] * sc, bl[3] * sc
            if bl[4] == 2 and (
                min(bx_a, bx_b) < clip_x0 - 250.0
                or max(bx_a, bx_b) > clip_x1 + 250.0
                or min(by_a, by_b) < clip_y0 - 250.0
                or max(by_a, by_b) > clip_y1 + 250.0
            ):
                bl[6] = "dimension"

    gx = _cluster_1d(v_wall_xs, tol=180.0)
    gy = _cluster_1d(h_wall_ys, tol=180.0)
    # Guard against raster/photo floorplan PDFs where vector lines exist only in a small legend corner
    if len(gx) >= 2 and len(gy) >= 2 and (gx[-1] - gx[0]) >= 3600.0 and (gy[-1] - gy[0]) >= 3600.0:
        env_bb = [gx[0], gy[0], gx[-1], gy[-1]]
    else:
        env_bb = [-4550.0, -4095.0, 4550.0, 4095.0]
        gx = [env_bb[0] + k * 910.0 for k in range(int(round((env_bb[2] - env_bb[0]) / 910.0)) + 1)]
        gy = [env_bb[1] + k * 910.0 for k in range(int(round((env_bb[3] - env_bb[1]) / 910.0)) + 1)]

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
        # Attach per-room ceilingHeightMm (e.g. `LDKのみ天井高 2,700` while rest of 1F is 2,400)
        r_ch_hits = [
            v_ch for v_ch, cx_s, cy_s in ch_samples
            if (bb_r[0] - 80.0 <= cx_s <= bb_r[2] + 80.0 and bb_r[1] - 80.0 <= cy_s <= bb_r[3] + 80.0)
            and (abs(cx_s - sd["xy"][0]) <= 1200.0 and abs(cy_s - sd["xy"][1]) <= 1200.0 or len(polys_r) == 0)
        ]
        if not r_ch_hits and ch_samples:
            from .physics import _point_in_poly as _pip_ch

            r_ch_hits = [v_ch for v_ch, cx_s, cy_s in ch_samples if _pip_ch((cx_s, cy_s), poly_main)]
        rm_entry: dict[str, Any] = {
            "ref": f"{story_id}:room:{len(rooms_ir) + 1}",
            "names": [sd["name"]],
            "zoneKind": _zone_kind_for_name(sd["name"]),
            "areaM2": max(0.8, use_a),
            "bbox": [round(v, 1) for v in bb_r],
            "polygon": poly_main,
        }
        if r_ch_hits:
            rm_entry["ceilingHeightMm"] = max(r_ch_hits)
        rooms_ir.append(rm_entry)

    if not rooms_ir:
        fb_nm = "LDK" if story_id == "1F" else "洋室"
        rooms_ir.append({
            "ref": f"{story_id}:room:1",
            "names": [fb_nm],
            "zoneKind": "habitable",
            "areaM2": 32.0 if story_id == "1F" else 16.0,
            "bbox": [round(v, 1) for v in env_bb],
            "polygon": [[env_bb[0], env_bb[1]], [env_bb[2], env_bb[1]], [env_bb[2], env_bb[3]], [env_bb[0], env_bb[3]]],
        })

    if indoor_cells_final:
        env_bb = _cells_bbox(indoor_cells_final, gx, gy)
        # Keep only structural columns touching actual indoor cells, and mark L-notch setback walls as `exterior: True`
        in_cell_bbs = [[gx[ix], gy[iy], gx[ix + 1], gy[iy + 1]] for ix, iy in indoor_cells_final]
        cols_ir = [
            c for c in cols_ir
            if any(b[0] - 180.0 <= float(c["at"][0]) <= b[2] + 180.0 and b[1] - 180.0 <= float(c["at"][1]) <= b[3] + 180.0 for b in in_cell_bbs)
        ]
        for w_o in walls_out:
            ax_w, ay_w = float(w_o["a"][0]), float(w_o["a"][1])
            bx_w, by_w = float(w_o["b"][0]), float(w_o["b"][1])
            mx_w, my_w = 0.5 * (ax_w + bx_w), 0.5 * (ay_w + by_w)
            if abs(ax_w - bx_w) <= 20.0:
                s_neg = any(b[0] <= mx_w - 140.0 <= b[2] and b[1] <= my_w <= b[3] for b in in_cell_bbs)
                s_pos = any(b[0] <= mx_w + 140.0 <= b[2] and b[1] <= my_w <= b[3] for b in in_cell_bbs)
                if s_neg != s_pos:
                    w_o["exterior"] = True
            elif abs(ay_w - by_w) <= 20.0:
                s_neg = any(b[0] <= mx_w <= b[2] and b[1] <= my_w - 140.0 <= b[3] for b in in_cell_bbs)
                s_pos = any(b[0] <= mx_w <= b[2] and b[1] <= my_w + 140.0 <= b[3] for b in in_cell_bbs)
                if s_neg != s_pos:
                    w_o["exterior"] = True
    openings_ir: list[dict[str, Any]] = []
    seen_win_keys: set[tuple[str, int, int]] = set()
    for tv in merged_texts:
        t_comp = re.sub(r"\s+", "", _norm(tv["text"]))
        ms = _COMPACT_SASH_RE.search(t_comp)
        if not ms:
            continue
        code_raw = ms.group(1).upper().replace("_", "-")
        # Normalize `QXF165033` -> `QXF-165033` if hyphen missing
        code = re.sub(r"^([A-Z]+)-?(\d+)$", r"\1-\2", code_raw)
        tx, ty = float(tv["at"][0]), float(tv["at"][1])
        if not (env_bb[0] - 2500.0 <= tx <= env_bb[2] + 2500.0 and env_bb[1] - 2500.0 <= ty <= env_bb[3] + 2500.0):
            continue
        wk_s = (code, round(tx / 200.0), round(ty / 200.0))
        if wk_s in seen_win_keys:
            continue
        seen_win_keys.add(wk_s)
        digits = re.sub(r"\D", "", code)
        w_mm = float(digits[:3]) * 10.0 if len(digits) >= 5 else 1650.0
        h_mm = float(digits[3:5]) * 100.0 if len(digits) >= 5 else 1100.0
        if len(digits) >= 6:
            h_mm = float(digits[3:6]) * 10.0
        w_mm = max(350.0, min(2800.0, w_mm))
        h_mm = max(300.0, min(2400.0, h_mm))
        d_sides = [
            ("W", abs(tx - env_bb[0])),
            ("E", abs(tx - env_bb[2])),
            ("S", abs(ty - env_bb[1])),
            ("N", abs(ty - env_bb[3])),
        ]
        orient = min(d_sides, key=lambda kv: kv[1])[0]
        # Assign window to room with closest bbox/edge (NOT centroid!) so large rooms (LDK) beat small interior rooms
        def _win_to_room_dist(r_obj: dict[str, Any]) -> tuple[float, float]:
            rb = r_obj["bbox"]
            dx_r = max(0.0, rb[0] - tx, tx - rb[2])
            dy_r = max(0.0, rb[1] - ty, ty - rb[3])
            d_edge = math.hypot(dx_r, dy_r)
            is_ext_r = 0.0 if (
                abs(rb[0] - env_bb[0]) <= 350.0 or abs(rb[2] - env_bb[2]) <= 350.0
                or abs(rb[1] - env_bb[1]) <= 350.0 or abs(rb[3] - env_bb[3]) <= 350.0
            ) else 400.0
            return (d_edge + is_ext_r, -float(r_obj.get("areaM2") or 0.0))

        owner_r = min(rooms_ir, key=_win_to_room_dist)["ref"] if rooms_ir else None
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
    open_bounds_pdf_ir: list[dict[str, Any]] = []
    seen_ob_pdf: set[tuple[str, str]] = set()
    for tv in merged_texts:
        t_clean = unicodedata.normalize("NFKC", str(tv["text"])).strip()
        if t_clean in ("60", "75", "89", "105", "120", "PS"):
            tx, ty = float(tv["at"][0]), float(tv["at"][1])
            if env_bb[0] - 400.0 <= tx <= env_bb[2] + 400.0 and env_bb[1] - 400.0 <= ty <= env_bb[3] + 400.0:
                chases_ir.append({
                    "kind": "ps" if t_clean == "PS" else "fukashi",
                    "depthMm": 105.0 if t_clean == "PS" else float(t_clean),
                    "widthMm": 910.0,
                    "at": [round(tx, 1), round(ty, 1)],
                    "hiddenZoneKind": "ps" if t_clean == "PS" else "closet",
                })
        elif any(k in t_clean for k in ("タレカベ", "垂れ壁", "垂壁", "たれ壁")):
            tx, ty = float(tv["at"][0]), float(tv["at"][1])
            best_ob_pair: tuple[float, dict[str, Any], dict[str, Any], float] | None = None
            for i_r in range(len(rooms_ir)):
                for j_r in range(i_r + 1, len(rooms_ir)):
                    ra_p, rb_p = rooms_ir[i_r], rooms_ir[j_r]
                    ba_p, bb_p = ra_p["bbox"], rb_p["bbox"]
                    ov_x = min(ba_p[2], bb_p[2]) - max(ba_p[0], bb_p[0])
                    ov_y = min(ba_p[3], bb_p[3]) - max(ba_p[1], bb_p[1])
                    if (abs(ba_p[2] - bb_p[0]) <= 180.0 or abs(bb_p[2] - ba_p[0]) <= 180.0) and ov_y >= 550.0:
                        sx_m = 0.5 * (max(ba_p[0], bb_p[0]) + min(ba_p[2], bb_p[2]))
                        sy_m = 0.5 * (max(ba_p[1], bb_p[1]) + min(ba_p[3], bb_p[3]))
                        d_ob = math.hypot(tx - sx_m, ty - sy_m)
                        if d_ob <= 1100.0 and (best_ob_pair is None or d_ob < best_ob_pair[0]):
                            best_ob_pair = (d_ob, ra_p, rb_p, min(1200.0, max(780.0, ov_y * 0.5)))
                    elif (abs(ba_p[3] - bb_p[1]) <= 180.0 or abs(bb_p[3] - ba_p[1]) <= 180.0) and ov_x >= 550.0:
                        sx_m = 0.5 * (max(ba_p[0], bb_p[0]) + min(ba_p[2], bb_p[2]))
                        sy_m = 0.5 * (max(ba_p[1], bb_p[1]) + min(ba_p[3], bb_p[3]))
                        d_ob = math.hypot(tx - sx_m, ty - sy_m)
                        if d_ob <= 1100.0 and (best_ob_pair is None or d_ob < best_ob_pair[0]):
                            best_ob_pair = (d_ob, ra_p, rb_p, min(1200.0, max(780.0, ov_x * 0.5)))
            if best_ob_pair is not None:
                _, ra_p, rb_p, w_ob = best_ob_pair
                ob_key = tuple(sorted((ra_p["ref"], rb_p["ref"])))
                if ob_key not in seen_ob_pdf:
                    seen_ob_pdf.add(ob_key)
                    open_bounds_pdf_ir.append({
                        "roomARef": ra_p["ref"],
                        "roomBRef": rb_p["ref"],
                        "widthMm": round(w_ob, 1),
                        "transomDropMm": 350.0,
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

    # Detect vector `リタンガラリ 600角` symbol (red diagonal-hatched ~600mm square) on 1F so `① 給気室` locks 100% under it!
    if story_id == "1F":
        has_in_env_rg = any(
            ("リタン" in unicodedata.normalize("NFKC", str(tv.get("text") or "")))
            and env_bb[0] - 200.0 <= float(tv["at"][0]) <= env_bb[2] + 200.0
            and env_bb[1] - 200.0 <= float(tv["at"][1]) <= env_bb[3] + 200.0
            for tv in merged_texts
        )
        if not has_in_env_rg:
            red_diags: list[tuple[float, float]] = []
            for sx0, sy0, sx1, sy1, col, _sty, _role in backdrop_lines:
                if col != 8:
                    continue
                bx0, by0, bx1, by1 = float(sx0) * sc, float(sy0) * sc, float(sx1) * sc, float(sy1) * sc
                dx_l, dy_l = abs(bx1 - bx0), abs(by1 - by0)
                L_d = math.hypot(dx_l, dy_l)
                if dx_l > 70.0 and dy_l > 70.0 and 180.0 <= L_d <= 1050.0:
                    mcx, mcy = 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)
                    if env_bb[0] - 100.0 <= mcx <= env_bb[2] + 100.0 and env_bb[1] - 100.0 <= mcy <= env_bb[3] + 100.0:
                        red_diags.append((mcx, mcy))
            best_rg_cluster: list[tuple[float, float]] = []
            for px_r, py_r in red_diags:
                cl_r = [(qx, qy) for qx, qy in red_diags if math.hypot(qx - px_r, qy - py_r) <= 520.0]
                if len(cl_r) >= 3 and len(cl_r) > len(best_rg_cluster):
                    best_rg_cluster = cl_r
            if best_rg_cluster:
                rg_cx = sum(p[0] for p in best_rg_cluster) / len(best_rg_cluster)
                rg_cy = sum(p[1] for p in best_rg_cluster) / len(best_rg_cluster)
                merged_texts.append({
                    "text": "リタンガラリ 600角",
                    "at": [round(rg_cx, 1), round(rg_cy, 1)],
                    "sourceFile": src_virtual,
                })

    # Detect yellow `BAQOOL範囲対象外` / `外気に接する床` highlight zones & vector red `床ガラリ` bars
    has_oos_text = any(
        any(kw in _norm(tv["text"]) for kw in ("BAQOOL", "対象外", "外気に接する床"))
        for tv in merged_texts
    )
    baqool_excl_bbs: list[list[float]] = []
    if has_oos_text or story_id == "2F":
        for pg in pages:
            psc = float(pg["scale"])
            for yb in (pg.get("yellowZonesPaper") or []):
                ybb_b = [round(yb[0] * psc, 1), round(yb[1] * psc, 1), round(yb[2] * psc, 1), round(yb[3] * psc, 1)]
                ov_x = min(ybb_b[2], env_bb[2]) - max(ybb_b[0], env_bb[0])
                ov_y = min(ybb_b[3], env_bb[3]) - max(ybb_b[1], env_bb[1])
                if ov_x >= 400.0 and ov_y >= 400.0:
                    baqool_excl_bbs.append(ybb_b)
    if baqool_excl_bbs and story_id == "2F":
        for rm_o in rooms_ir:
            rb_o = rm_o["bbox"]
            rcx_o, rcy_o = 0.5 * (rb_o[0] + rb_o[2]), 0.5 * (rb_o[1] + rb_o[3])
            if any(yb[0] - 80.0 <= rcx_o <= yb[2] + 80.0 and yb[1] - 80.0 <= rcy_o <= yb[3] + 80.0 for yb in baqool_excl_bbs):
                rm_o["baqoolOutOfScope"] = True

    detected_grilles: list[dict[str, Any]] = []
    for pg in pages:
        psc = float(pg["scale"])
        for rcx, rcy, long_mm, short_mm, is_fill, w_pt in (pg.get("redBarsPaper") or []):
            bx, by = rcx * psc, rcy * psc
            if not (env_bb[0] - 180.0 <= bx <= env_bb[2] + 180.0 and env_bb[1] - 180.0 <= by <= env_bb[3] + 180.0):
                continue
            if any(yb[0] - 20.0 <= bx <= yb[2] + 20.0 and yb[1] - 20.0 <= by <= yb[3] + 20.0 for yb in baqool_excl_bbs):
                continue
            long_b, short_b = long_mm * psc, short_mm * psc
            ratio_b = long_b / max(short_b, 1.0)
            mdl_g = None
            if is_fill and 520.0 <= long_b <= 960.0 and 65.0 <= short_b <= 210.0 and ratio_b >= 3.2:
                mdl_g = "YV-15079"
            elif (not is_fill) and w_pt >= 1.1 and 450.0 <= long_b <= 720.0 and 55.0 <= short_b <= 130.0 and ratio_b >= 3.5:
                mdl_g = "YV-7560"
            if mdl_g is None:
                continue
            if any(math.hypot(bx - float(g["at"][0]), by - float(g["at"][1])) <= 220.0 for g in detected_grilles):
                continue
            detected_grilles.append({"model": mdl_g, "at": [round(bx, 1), round(by, 1)]})

    story_dict = {
        "id": story_id,
        "kind": "floor",
        "scale": sc,
        "pdfPage": int(base_pg.get("pageIndex", 0)),
        "sourceFile": src_virtual,
        "elevationFlMm": 500.0 if story_id == "1F" else 3350.0,
        "ceilingHeightMm": ch_mm,
        "bbox": [round(v, 1) for v in env_bb],
        "registration": {"offset": [0.0, 0.0], "method": "pdf-page-center"},
        "columns": cols_ir,
        "walls": walls_out,
        "rooms": rooms_ir,
        "openings": openings_ir,
        "openBoundaries": open_bounds_pdf_ir,
        "chases": chases_ir,
        "stairs": stairs_ir,
        "detectedGrilles": detected_grilles,
        "baqoolExcludedBboxes": baqool_excl_bbs,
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
            # Detect 1-page side-by-side `1F` (left) + `2F` (right) vector plots and split cleanly
            f1_lbls = [sp for sp in p_raw["spans"] if sp["text"].strip() in ("1F", "１Ｆ", "1階平面図", "１階平面図")]
            f2_lbls = [sp for sp in p_raw["spans"] if sp["text"].strip() in ("2F", "２Ｆ", "2階平面図", "２階平面図")]
            if f1_lbls and f2_lbls:
                x1_m = sum(float(sp["paperMm"][0]) for sp in f1_lbls) / len(f1_lbls)
                x2_m = sum(float(sp["paperMm"][0]) for sp in f2_lbls) / len(f2_lbls)
                if abs(x2_m - x1_m) >= 80.0:
                    x_mid = 0.5 * (x1_m + x2_m)
                    f1_left = x1_m < x2_m
                    for sid_sp, is_left in (("1F", f1_left), ("2F", not f1_left)):
                        chk = (lambda xv, il=is_left: xv <= x_mid if il else xv > x_mid)
                        sp_sub = [
                            sp for sp in p_raw["spans"]
                            if chk(float(sp["paperMm"][0])) or ("※" in sp["text"] or "定格" in sp["text"] or "エアコン" in sp["text"])
                        ]
                        ln_sub = [ln for ln in p_raw["linesPaper"] if chk(0.5 * (ln[0] + ln[2]))]
                        cr_sub = [cr for cr in p_raw["circlesPaper"] if chk(cr[0])]
                        yz_sub = [yz for yz in (p_raw.get("yellowZonesPaper") or []) if chk(0.5 * (yz[0] + yz[2]))]
                        rb_sub = [rb for rb in (p_raw.get("redBarsPaper") or []) if chk(rb[0])]
                        if len(ln_sub) >= 12:
                            p_sub = dict(p_raw)
                            p_sub["storyId"] = sid_sp
                            p_sub["spans"] = sp_sub
                            p_sub["linesPaper"] = ln_sub
                            p_sub["circlesPaper"] = cr_sub
                            p_sub["yellowZonesPaper"] = yz_sub
                            p_sub["redBarsPaper"] = rb_sub
                            pages_by_story[sid_sp].append(p_sub)
                    continue
            pages_by_story[p_raw["storyId"]].append(p_raw)
        doc.close()

    stories_out: list[dict[str, Any]] = []
    backdrops_out: list[dict[str, Any]] = []
    all_texts: list[dict[str, Any]] = []

    if not pages_by_story.get("1F") and pages_by_story.get("FND"):
        pages_by_story["1F"] = list(pages_by_story["FND"])

    for sid in ("1F", "2F"):
        if not pages_by_story.get(sid):
            continue
        st_d, bd_d, txts_d, _sashes = _synthesize_story_from_pdf_pages(sid, pages_by_story[sid], first_name)
        stories_out.append(st_d)
        backdrops_out.append(bd_d)
        all_texts.extend(txts_d)

    # Register 2F onto 1F envelope via multi-candidate corner + stair alignment scorer!
    if len(stories_out) >= 2:
        s1, s2 = stories_out[0], stories_out[1]
        b1_env, b2_env = s1["bbox"], s2["bbox"]
        st1_list = s1.get("stairs") or []
        st2_list = s2.get("stairs") or []
        cand_shifts: list[tuple[float, float]] = [
            (0.0, 0.0),
            (b1_env[0] - b2_env[0], b1_env[3] - b2_env[3]),  # NW corner
            (b1_env[0] - b2_env[0], b1_env[1] - b2_env[1]),  # SW corner
            (b1_env[2] - b2_env[2], b1_env[3] - b2_env[3]),  # NE corner
            (b1_env[2] - b2_env[2], b1_env[1] - b2_env[1]),  # SE corner
        ]
        if st1_list and st2_list:
            sb1, sb2 = st1_list[0]["bbox"], st2_list[0]["bbox"]
            cand_shifts.append((0.5 * (sb1[0] + sb1[2]) - 0.5 * (sb2[0] + sb2[2]), 0.5 * (sb1[1] + sb1[3]) - 0.5 * (sb2[1] + sb2[3])))

        def _score_shift(dx_s: float, dy_s: float) -> float:
            sb_x0, sb_y0, sb_x1, sb_y1 = b2_env[0] + dx_s, b2_env[1] + dy_s, b2_env[2] + dx_s, b2_env[3] + dy_s
            ov_x = max(0.0, min(b1_env[2], sb_x1) - max(b1_env[0], sb_x0))
            ov_y = max(0.0, min(b1_env[3], sb_y1) - max(b1_env[1], sb_y0))
            ov_m2 = (ov_x * ov_y) / 1.0e6
            spill_mm = max(b1_env[0] - sb_x0, sb_x1 - b1_env[2], b1_env[1] - sb_y0, sb_y1 - b1_env[3], 0.0)
            spill_pen = (spill_mm - 950.0) * 0.06 if spill_mm > 950.0 else 0.0
            shared_walls = sum(
                1 for e1, e2 in ((b1_env[0], sb_x0), (b1_env[2], sb_x1), (b1_env[1], sb_y0), (b1_env[3], sb_y1))
                if abs(e1 - e2) <= 250.0
            )
            st_pen = 0.0
            if st1_list and st2_list:
                c1x, c1y = 0.5 * (st1_list[0]["bbox"][0] + st1_list[0]["bbox"][2]), 0.5 * (st1_list[0]["bbox"][1] + st1_list[0]["bbox"][3])
                c2x, c2y = 0.5 * (st2_list[0]["bbox"][0] + st2_list[0]["bbox"][2]) + dx_s, 0.5 * (st2_list[0]["bbox"][1] + st2_list[0]["bbox"][3]) + dy_s
                d_st = math.hypot(c1x - c2x, c1y - c2y)
                if d_st > 2600.0:
                    st_pen = 120.0 + (d_st - 2600.0) * 0.02
                else:
                    st_pen = (d_st / 1000.0) * 4.0
            return ov_m2 + shared_walls * 15.0 - spill_pen - st_pen

        dx, dy = max(cand_shifts, key=lambda kv: _score_shift(kv[0], kv[1]))
        if abs(dx) > 50.0 or abs(dy) > 50.0:
            s2["registration"] = {"offset": [round(dx, 1), round(dy, 1)], "method": "pdf-corner-stair-scored"}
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
            for dg in s2.get("detectedGrilles") or []:
                dg["at"] = [round(float(dg["at"][0]) + dx, 1), round(float(dg["at"][1]) + dy, 1)]
            if s2.get("baqoolExcludedBboxes"):
                s2["baqoolExcludedBboxes"] = [
                    [round(yb[0] + dx, 1), round(yb[1] + dy, 1), round(yb[2] + dx, 1), round(yb[3] + dy, 1)]
                    for yb in s2["baqoolExcludedBboxes"]
                ]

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


def build_building_ir_from_agent_reading(
    agent_reading: dict[str, Any],
    pdf_paths: list[Path] | None = None,
) -> dict[str, Any]:
    """Convert an AI Agent's visual reading of a photo/scan/handwritten drawing into `sen-building-ir/1`.

    Lets a multimodal AI Agent do what it does best (understanding messy raster floorplans,
    handwritten notes, `BAQOOL範囲対象外` callouts, heat-source types, and room connectivity)
    while delegating exact coupled thermal/airflow physics & vector PDF drafting to Python!
    """
    MOD_MM = float(agent_reading.get("gridModuleMm") or 910.0)
    proj_name = str(agent_reading.get("projectName") or (pdf_paths[0].stem if pdf_paths else "agent_reading"))
    stories_in = list(agent_reading.get("stories") or [])
    if not stories_in:
        raise ValueError("agentReading.stories が空です")

    all_texts: list[dict[str, Any]] = []
    # Preserve any raw PDF texts (legends, notes, sash codes) when pdf_paths are also supplied
    if pdf_paths:
        try:
            fitz = _import_bundled_fitz()
            for pp in pdf_paths:
                doc = fitz.open(str(pp))
                for pidx in range(len(doc)):
                    pr = _extract_pdf_page_raw(doc[pidx], pidx)
                    psc = float(pr["scale"])
                    for sp in pr["spans"]:
                        all_texts.append({
                            "text": sp["text"],
                            "at": [round(float(sp["paperMm"][0]) * psc, 1), round(float(sp["paperMm"][1]) * psc, 1)],
                            "sourceFile": pp.name,
                        })
                doc.close()
        except Exception:
            pass

    hs_kind = str(agent_reading.get("heatSource") or "").lower()
    fac_in = agent_reading.get("floorAc") if isinstance(agent_reading.get("floorAc"), dict) else {}
    fac_at = [float(fac_in["at"][0]), float(fac_in["at"][1])] if (fac_in.get("at") and len(fac_in["at"]) >= 2) else [1500.0, 1500.0]
    fac_kw_lbl = float(fac_in.get("kw") or fac_in.get("ratedKw") or 6.0)
    if "radiator" in hs_kind or "ufn" in hs_kind or "放熱器" in hs_kind:
        all_texts.append({"text": "床下放熱器 UFN-200 UFN-130", "at": fac_at, "sourceFile": f"{proj_name}_1F.agent"})
    else:
        all_texts.append({"text": f"床下暖房用エアコン {fac_kw_lbl:.1f}kW", "at": fac_at, "sourceFile": f"{proj_name}_1F.agent"})

    rg_in = agent_reading.get("returnGrille") if isinstance(agent_reading.get("returnGrille"), dict) else {}
    if rg_in.get("at") and len(rg_in["at"]) >= 2:
        all_texts.append({
            "text": "リタンガラリ 600角",
            "at": [float(rg_in["at"][0]), float(rg_in["at"][1])],
            "sourceFile": f"{proj_name}_1F.agent",
        })

    for note_s in agent_reading.get("notes") or []:
        all_texts.append({"text": str(note_s), "at": [0.0, 0.0], "sourceFile": proj_name})

    stories_out: list[dict[str, Any]] = []
    backdrops_out: list[dict[str, Any]] = []

    for st_idx, st_in in enumerate(stories_in):
        sid = str(st_in.get("id") or ("1F" if st_idx == 0 else f"{st_idx + 1}F")).upper()
        ch_mm = float(st_in.get("ceilingHeightMm") or 2400.0)
        src_v = f"{proj_name}_{sid}.agent"
        rooms_raw = list(st_in.get("rooms") or [])
        if not rooms_raw:
            continue

        rooms_ir: list[dict[str, Any]] = []
        room_by_name: dict[str, dict[str, Any]] = {}
        auto_col = 0
        auto_row = 0
        xs_set: set[float] = set()
        ys_set: set[float] = set()

        for r_i, rm in enumerate(rooms_raw, start=1):
            nm = str(rm.get("name") or f"室{r_i}").strip()
            jo = rm.get("areaJo")
            area_m2 = float(rm.get("areaM2") or (float(jo) * 1.6562 if jo is not None else 9.94))
            if rm.get("bbox") and len(rm["bbox"]) == 4:
                x0, y0, x1, y1 = [float(v) for v in rm["bbox"]]
            elif rm.get("grid") and len(rm["grid"]) == 4:
                gx0, gy0, gw, gh = [float(v) for v in rm["grid"]]
                x0, y0 = gx0 * MOD_MM, gy0 * MOD_MM
                x1, y1 = (gx0 + max(1.0, gw)) * MOD_MM, (gy0 + max(1.0, gh)) * MOD_MM
                if rm.get("areaM2") is None and jo is None:
                    area_m2 = round((x1 - x0) * (y1 - y0) / 1e6, 2)
            else:
                # Auto-pack onto clean 910mm module grid if Agent only gave room names & areas
                w_cells = max(1, min(6, int(round(math.sqrt(max(area_m2, 1.65) / 0.828 * 1.2)))))
                h_cells = max(1, int(round(max(area_m2, 1.65) / (0.828 * w_cells))))
                x0, y0 = auto_col * MOD_MM, auto_row * MOD_MM
                x1, y1 = (auto_col + w_cells) * MOD_MM, (auto_row + h_cells) * MOD_MM
                auto_col += w_cells
                if auto_col >= 10:
                    auto_col = 0
                    auto_row += max(2, h_cells)

            xs_set.update((round(x0, 1), round(x1, 1)))
            ys_set.update((round(y0, 1), round(y1, 1)))
            r_obj = {
                "ref": f"{sid}:room:{r_i}",
                "names": [nm],
                "zoneKind": str(rm.get("zoneKind") or _zone_kind_for_name(nm)),
                "areaM2": round(max(0.8, area_m2), 2),
                "bbox": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)],
                "polygon": [[round(x0, 1), round(y0, 1)], [round(x1, 1), round(y0, 1)], [round(x1, 1), round(y1, 1)], [round(x0, 1), round(y1, 1)]],
            }
            if rm.get("pdfPt") and len(rm["pdfPt"]) >= 2:
                r_obj["pdfPt"] = [float(rm["pdfPt"][0]), float(rm["pdfPt"][1])]
            if rm.get("pdfPage") is not None:
                r_obj["pdfPage"] = int(rm["pdfPage"])
            if rm.get("baqoolExcluded"):
                r_obj["baqoolExcluded"] = True
                all_texts.append({
                    "text": f"※BAQOOL範囲対象外 ({sid} {nm})",
                    "at": [round(0.5 * (x0 + x1), 1), round(0.5 * (y0 + y1), 1)],
                    "sourceFile": src_v,
                })
            rooms_ir.append(r_obj)
            room_by_name.setdefault(nm, r_obj)
            all_texts.append({
                "text": nm,
                "at": [round(0.5 * (x0 + x1), 1), round(0.5 * (y0 + y1), 1)],
                "sourceFile": src_v,
            })

        env_bb = [
            min(r["bbox"][0] for r in rooms_ir),
            min(r["bbox"][1] for r in rooms_ir),
            max(r["bbox"][2] for r in rooms_ir),
            max(r["bbox"][3] for r in rooms_ir),
        ]

        # Build 910mm structural columns ONLY on/adjacent to actual indoor rooms on THIS story
        # (never placing phantom 2F columns out on an empty 1F下屋 roof over 玄関!)
        indoor_r_bbs = [r["bbox"] for r in rooms_ir if r.get("zoneKind") != "exterior"] or [r["bbox"] for r in rooms_ir]

        def _pt_in_any_story_room(px: float, py: float, pad: float = 0.0) -> bool:
            return any(
                b[0] - pad <= px <= b[2] + pad and b[1] - pad <= py <= b[3] + pad
                for b in indoor_r_bbs
            )

        gx_all = sorted(xs_set | {round(env_bb[0] + k * MOD_MM, 1) for k in range(int(round((env_bb[2] - env_bb[0]) / MOD_MM)) + 1)})
        gy_all = sorted(ys_set | {round(env_bb[1] + k * MOD_MM, 1) for k in range(int(round((env_bb[3] - env_bb[1]) / MOD_MM)) + 1)})
        cols_ir = [
            {"at": [x, y], "widthMm": 105, "depthMm": 105, "isThrough": False}
            for x in gx_all
            for y in gy_all
            if _pt_in_any_story_room(x, y, pad=25.0)
        ]

        # Subdivide room boundary edges at `gx_all`/`gy_all` grid vertices so L-shaped setbacks (e.g. 2F setback over 1F 玄関)
        # accurately flag their outer step-back segments as `exterior: True`!
        walls_ir: list[dict[str, Any]] = []
        bd_lines: list[list[Any]] = []
        seen_w: set[tuple[int, int, int, int]] = set()
        for r_obj in rooms_ir:
            bx0, by0, bx1, by1 = r_obj["bbox"]
            xs_sub = [x for x in gx_all if bx0 - 5.0 <= x <= bx1 + 5.0] or [bx0, bx1]
            ys_sub = [y for y in gy_all if by0 - 5.0 <= y <= by1 + 5.0] or [by0, by1]
            seg_cands: list[tuple[float, float, float, float]] = []
            for y_edge in (by0, by1):
                for k_x in range(len(xs_sub) - 1):
                    seg_cands.append((xs_sub[k_x], y_edge, xs_sub[k_x + 1], y_edge))
            for x_edge in (bx0, bx1):
                for k_y in range(len(ys_sub) - 1):
                    seg_cands.append((x_edge, ys_sub[k_y], x_edge, ys_sub[k_y + 1]))
            for ax, ay, bx, by in seg_cands:
                if math.hypot(bx - ax, by - ay) < 50.0:
                    continue
                wk = (round(min(ax, bx)), round(min(ay, by)), round(max(ax, bx)), round(max(ay, by)))
                if wk in seen_w:
                    continue
                seen_w.add(wk)
                mx_s, my_s = 0.5 * (ax + bx), 0.5 * (ay + by)
                if abs(ax - bx) <= 5.0:
                    in_l = _pt_in_any_story_room(mx_s - 60.0, my_s, pad=-5.0)
                    in_r = _pt_in_any_story_room(mx_s + 60.0, my_s, pad=-5.0)
                    is_ext = (in_l != in_r)
                else:
                    in_d = _pt_in_any_story_room(mx_s, my_s - 60.0, pad=-5.0)
                    in_u = _pt_in_any_story_room(mx_s, my_s + 60.0, pad=-5.0)
                    is_ext = (in_d != in_u)
                walls_ir.append({"a": [ax, ay], "b": [bx, by], "exterior": is_ext})
                bd_lines.append([round(ax / 100.0, 2), round(ay / 100.0, 2), round(bx / 100.0, 2), round(by / 100.0, 2), 2, 1, "wall"])

        # Build open doorless boundaries (`タレカベ` / 垂れ壁 / walk-in archways) AND interior doors (`openings` with `exterior: False`)
        openings_ir: list[dict[str, Any]] = []
        open_bounds_ir: list[dict[str, Any]] = []
        open_pair_refs: set[tuple[str, str]] = set()
        for ob_in in list(st_in.get("openBoundaries") or []):
            if isinstance(ob_in, (list, tuple)) and len(ob_in) >= 2:
                ra_o = room_by_name.get(str(ob_in[0]))
                rb_o = room_by_name.get(str(ob_in[1]))
                w_ob_mm = float(ob_in[2]) if len(ob_in) >= 3 else 910.0
                drop_mm = float(ob_in[3]) if len(ob_in) >= 4 else 350.0
            elif isinstance(ob_in, dict):
                ra_o = room_by_name.get(str(ob_in.get("from") or ob_in.get("roomA") or ""))
                rb_o = room_by_name.get(str(ob_in.get("to") or ob_in.get("roomB") or ""))
                w_ob_mm = float(ob_in.get("widthMm") or 910.0)
                drop_mm = float(ob_in.get("transomDropMm") or 350.0)
            else:
                continue
            if not ra_o or not rb_o or ra_o["ref"] == rb_o["ref"]:
                continue
            ob_k = tuple(sorted((ra_o["ref"], rb_o["ref"])))
            if ob_k in open_pair_refs:
                continue
            open_pair_refs.add(ob_k)
            open_bounds_ir.append({
                "roomARef": ra_o["ref"],
                "roomBRef": rb_o["ref"],
                "widthMm": round(w_ob_mm, 1),
                "transomDropMm": round(drop_mm, 1),
            })

        doors_in = list(st_in.get("doors") or [])
        if not doors_in:
            # Default residential connectivity: connect Hall/LDK to adjacent non-toilet/shared-edge rooms, and Toilet only to Hall
            hub_rooms = [r for r in rooms_ir if any(k in r["names"][0] for k in ("ホール", "廊下", "LDK"))]
            for r_a in hub_rooms:
                for r_b in rooms_ir:
                    if r_a is r_b:
                        continue
                    if "トイレ" in r_b["names"][0] and "LDK" in r_a["names"][0] and any("ホール" in h["names"][0] for h in hub_rooms):
                        continue
                    ba, bb = r_a["bbox"], r_b["bbox"]
                    ov_x = min(ba[2], bb[2]) - max(ba[0], bb[0])
                    ov_y = min(ba[3], bb[3]) - max(ba[1], bb[1])
                    if (abs(ba[2] - bb[0]) <= 30.0 or abs(bb[2] - ba[0]) <= 30.0) and ov_y >= 600.0:
                        doors_in.append([r_a["names"][0], r_b["names"][0]])
                    elif (abs(ba[3] - bb[1]) <= 30.0 or abs(bb[3] - ba[1]) <= 30.0) and ov_x >= 600.0:
                        doors_in.append([r_a["names"][0], r_b["names"][0]])

        for d_pair in doors_in:
            is_open_arch = False
            if isinstance(d_pair, (list, tuple)) and len(d_pair) >= 2:
                ra = room_by_name.get(str(d_pair[0]))
                rb = room_by_name.get(str(d_pair[1]))
                if len(d_pair) >= 3 and str(d_pair[2]).lower() in ("open", "archway", "tarekabe", "タレカベ", "垂れ壁"):
                    is_open_arch = True
            elif isinstance(d_pair, dict):
                ra = room_by_name.get(str(d_pair.get("from", "")))
                rb = room_by_name.get(str(d_pair.get("to", "")))
                if str(d_pair.get("kind") or d_pair.get("type") or "").lower() in ("open", "archway", "tarekabe", "タレカベ", "垂れ壁"):
                    is_open_arch = True
            else:
                continue
            if not ra or not rb:
                continue
            ob_k = tuple(sorted((ra["ref"], rb["ref"])))
            if is_open_arch:
                if ob_k not in open_pair_refs:
                    open_pair_refs.add(ob_k)
                    open_bounds_ir.append({
                        "roomARef": ra["ref"],
                        "roomBRef": rb["ref"],
                        "widthMm": 910.0,
                        "transomDropMm": 350.0,
                    })
                continue
            if ob_k in open_pair_refs:
                continue
            ba, bb = ra["bbox"], rb["bbox"]
            ov_x0, ov_x1 = max(ba[0], bb[0]), min(ba[2], bb[2])
            ov_y0, ov_y1 = max(ba[1], bb[1]), min(ba[3], bb[3])
            dx_pt = 0.5 * (ov_x0 + ov_x1)
            dy_pt = 0.5 * (ov_y0 + ov_y1)
            # If an L-shaped Hall bbox wraps a smaller room `rc` (e.g. 書斎 nested inside ホール bbox),
            # place the door midpoint on the uncovered corridor span so it never touches `rc`'s solid wall!
            if abs(ov_y1 - ov_y0) <= 30.0 and (ov_x1 - ov_x0) >= 600.0:
                free_x = [(ov_x0, ov_x1)]
                for rc in rooms_ir:
                    if rc is ra or rc is rb:
                        continue
                    bc = rc["bbox"]
                    if bc[1] - 20.0 <= dy_pt <= bc[3] + 20.0 and (bc[2] - bc[0]) < max(ba[2] - ba[0], bb[2] - bb[0]):
                        nxt_x = []
                        for sx0, sx1 in free_x:
                            if bc[2] <= sx0 or bc[0] >= sx1:
                                nxt_x.append((sx0, sx1))
                            else:
                                if bc[0] > sx0 + 300.0:
                                    nxt_x.append((sx0, bc[0]))
                                if bc[2] < sx1 - 300.0:
                                    nxt_x.append((bc[2], sx1))
                        if nxt_x:
                            free_x = nxt_x
                best_sx = max(free_x, key=lambda seg: seg[1] - seg[0])
                dx_pt = 0.5 * (best_sx[0] + best_sx[1])
            elif abs(ov_x1 - ov_x0) <= 30.0 and (ov_y1 - ov_y0) >= 600.0:
                free_y = [(ov_y0, ov_y1)]
                for rc in rooms_ir:
                    if rc is ra or rc is rb:
                        continue
                    bc = rc["bbox"]
                    if bc[0] - 20.0 <= dx_pt <= bc[2] + 20.0 and (bc[3] - bc[1]) < max(ba[3] - ba[1], bb[3] - bb[1]):
                        nxt_y = []
                        for sy0, sy1 in free_y:
                            if bc[3] <= sy0 or bc[1] >= sy1:
                                nxt_y.append((sy0, sy1))
                            else:
                                if bc[1] > sy0 + 300.0:
                                    nxt_y.append((sy0, bc[1]))
                                if bc[3] < sy1 - 300.0:
                                    nxt_y.append((bc[3], sy1))
                        if nxt_y:
                            free_y = nxt_y
                best_sy = max(free_y, key=lambda seg: seg[1] - seg[0])
                dy_pt = 0.5 * (best_sy[0] + best_sy[1])
            openings_ir.append({
                "ref": f"{sid}:door:{len(openings_ir) + 1}",
                "kind": "door",
                "doorSubtype": "swing",
                "at": [round(dx_pt, 1), round(dy_pt, 1)],
                "width": 780.0,
                "exterior": False,
            })

        # Add exterior windows / sash codes if provided by Agent
        for s_item in st_in.get("sashes") or agent_reading.get("sashes") or []:
            if isinstance(s_item, str):
                s_code, s_ori, s_rm = s_item, "S", rooms_ir[0]
            else:
                if str(s_item.get("story", sid)).upper() != sid:
                    continue
                s_code = str(s_item.get("code") or "QHTP-16520")
                s_ori = str(s_item.get("orientation") or "S").upper()
                s_rm = room_by_name.get(str(s_item.get("room") or "")) or rooms_ir[0]
            rb_s = s_rm["bbox"]
            wx = rb_s[0] if s_ori == "W" else (rb_s[2] if s_ori == "E" else 0.5 * (rb_s[0] + rb_s[2]))
            wy = rb_s[1] if s_ori == "S" else (rb_s[3] if s_ori == "N" else 0.5 * (rb_s[1] + rb_s[3]))
            openings_ir.append({
                "ref": f"{sid}:win:{len(openings_ir) + 1}",
                "kind": "window",
                "doorSubtype": "window",
                "sashCode": s_code,
                "orientation": s_ori,
                "ownerRoomRef": s_rm["ref"],
                "at": [round(wx, 1), round(wy, 1)],
                "width": 1650.0,
                "height": 1100.0,
                "exterior": True,
            })

        # Fukashi / PS chases (supports explicit `at: [x, y]` or `atRoom` with automatic spread if multiple in same room)
        chases_ir: list[dict[str, Any]] = []
        fk_count_by_rm: dict[str, int] = defaultdict(int)
        for fk in st_in.get("fukashi") or []:
            d_mm = float(fk.get("depthMm") or 105.0) if isinstance(fk, dict) else float(fk)
            if isinstance(fk, dict) and fk.get("at") and len(fk["at"]) >= 2:
                fx, fy = float(fk["at"][0]), float(fk["at"][1])
            else:
                rm_key = str(fk.get("atRoom") or "") if isinstance(fk, dict) else ""
                rm_fk = room_by_name.get(rm_key)
                if rm_fk:
                    k_idx = fk_count_by_rm[rm_key]
                    fk_count_by_rm[rm_key] += 1
                    b0, b1, b2, b3 = rm_fk["bbox"]
                    frac = (k_idx + 1) / float(k_idx + 2)
                    fx = b0 + 180.0 if (k_idx % 2 == 0) else b2 - 180.0
                    fy = b1 + frac * (b3 - b1)
                else:
                    fx, fy = 0.5 * (env_bb[0] + env_bb[2]), 0.5 * (env_bb[1] + env_bb[3])
            chases_ir.append({
                "kind": "ps" if (isinstance(fk, dict) and fk.get("kind") == "ps") else "fukashi",
                "depthMm": d_mm,
                "widthMm": float(fk.get("widthMm", 910.0)) if isinstance(fk, dict) else 910.0,
                "at": [round(fx, 1), round(fy, 1)],
                "hiddenZoneKind": "closet",
            })

        # Stairs (auto-anchor on Hall/Stair room when multi-story)
        stairs_ir: list[dict[str, Any]] = []
        if len(stories_in) >= 2 or any("階段" in r["names"][0] for r in rooms_ir):
            st_rm = next((r for r in rooms_ir if "階段" in r["names"][0] or "ホール" in r["names"][0]), rooms_ir[0])
            sb = st_rm["bbox"]
            scx, scy = 0.5 * (sb[0] + sb[2]), 0.5 * (sb[1] + sb[3])
            stairs_ir.append({
                "steps": 14,
                "pitchMm": 220.0,
                "widthMm": 910.0,
                "bbox": [round(scx - 455.0, 1), round(scy - 910.0, 1), round(scx + 455.0, 1), round(scy + 910.0, 1)],
            })

        # Upper/aux cooling AC hints
        c_ac = agent_reading.get("coolingAc")
        if isinstance(c_ac, dict):
            if str(c_ac.get("story") or ("2F" if len(stories_in) >= 2 else "1F")).upper() == sid:
                ac_rm = room_by_name.get(str(c_ac.get("room") or "")) or next((r for r in rooms_ir if "ホール" in r["names"][0] or "LDK" in r["names"][0]), rooms_ir[0])
                ab = ac_rm["bbox"]
                if c_ac.get("at") and len(c_ac["at"]) >= 2:
                    ac_pt_2f = [round(float(c_ac["at"][0]), 1), round(float(c_ac["at"][1]), 1)]
                else:
                    bdir_c = str(c_ac.get("blowDir") or "").upper()
                    if bdir_c == "E":
                        ac_pt_2f = [round(ab[0] + 150.0, 1), round(ab[1] + 0.35 * (ab[3] - ab[1]), 1)]
                    elif bdir_c == "W":
                        ac_pt_2f = [round(ab[2] - 150.0, 1), round(ab[1] + 0.35 * (ab[3] - ab[1]), 1)]
                    elif bdir_c == "N":
                        ac_pt_2f = [round(0.5 * (ab[0] + ab[2]), 1), round(ab[1] + 150.0, 1)]
                    else:
                        ac_pt_2f = [round(0.5 * (ab[0] + ab[2]), 1), round(ab[3] - 120.0, 1)]
                all_texts.append({
                    "text": f"冷房メイン用エアコン {float(c_ac.get('kw') or 2.8):.1f}kW",
                    "at": ac_pt_2f,
                    "sourceFile": src_v,
                })
            if sid == "1F" and c_ac.get("aux1FKw"):
                aux_rm = room_by_name.get(str(c_ac.get("aux1FRoom") or "LDK")) or rooms_ir[0]
                ab1 = aux_rm["bbox"]
                all_texts.append({
                    "text": f"冷房AC追加 {float(c_ac['aux1FKw']):.1f}kW 寒冷地用",
                    "at": [round(ab1[2] - 150.0, 1), round(0.5 * (ab1[1] + ab1[3]), 1)],
                    "sourceFile": src_v,
                })

        st_dict_out: dict[str, Any] = {
            "id": sid,
            "kind": "floor",
            "scale": 100.0,
            "sourceFile": src_v,
            "elevationFlMm": float(st_in.get("elevationFlMm") or (545.0 if sid == "1F" else 3405.0)),
            "ceilingHeightMm": ch_mm,
            "bbox": [round(v, 1) for v in env_bb],
            "registration": {"offset": [0.0, 0.0], "method": "agent-vision-grid"},
            "columns": cols_ir,
            "walls": walls_ir,
            "rooms": rooms_ir,
            "openings": openings_ir,
            "openBoundaries": open_bounds_ir,
            "chases": chases_ir,
            "stairs": stairs_ir,
        }
        if st_in.get("pdfViewport") and len(st_in["pdfViewport"]) == 4:
            st_dict_out["pdfViewport"] = [float(v) for v in st_in["pdfViewport"]]
        if st_in.get("pdfPage") is not None:
            st_dict_out["pdfPage"] = int(st_in["pdfPage"])
        # Auto-detect vector `リタンガラリ 600角` (red diagonal-hatched square) inside 1F pdfViewport if not manually given
        if sid == "1F" and pdf_paths and st_dict_out.get("pdfViewport") and not (rg_in.get("at") and len(rg_in["at"]) >= 2):
            try:
                fitz_rg = _import_bundled_fitz()
                vp_r = st_dict_out["pdfViewport"]
                p_i_rg = int(st_dict_out.get("pdfPage") or 0)
                doc_rg = fitz_rg.open(str(pdf_paths[0]))
                if 0 <= p_i_rg < len(doc_rg):
                    red_pts: list[tuple[float, float]] = []
                    for d_rg in doc_rg[p_i_rg].get_drawings():
                        rc_d = d_rg.get("rect")
                        if not rc_d:
                            continue
                        if _rgb_to_jww_color(d_rg.get("color")) != 8 or d_rg.get("fill") not in (None, (1.0, 1.0, 1.0)):
                            continue
                        if 4.0 <= rc_d.width <= 26.0 and 4.0 <= rc_d.height <= 26.0:
                            cx_d, cy_d = 0.5 * (rc_d.x0 + rc_d.x1), 0.5 * (rc_d.y0 + rc_d.y1)
                            if vp_r[0] - 5.0 <= cx_d <= vp_r[2] + 5.0 and vp_r[1] - 5.0 <= cy_d <= vp_r[3] + 5.0:
                                red_pts.append((cx_d, cy_d))
                    best_cl_rg: list[tuple[float, float]] = []
                    for px_d, py_d in red_pts:
                        cl_d = [(qx, qy) for qx, qy in red_pts if math.hypot(qx - px_d, qy - py_d) <= 14.0]
                        if len(cl_d) >= 4 and len(cl_d) > len(best_cl_rg):
                            best_cl_rg = cl_d
                    if best_cl_rg:
                        cx_rg = sum(p[0] for p in best_cl_rg) / len(best_cl_rg)
                        cy_rg = sum(p[1] for p in best_cl_rg) / len(best_cl_rg)
                        fx_rg = (cx_rg - vp_r[0]) / max(1.0, vp_r[2] - vp_r[0])
                        fy_rg = (vp_r[3] - cy_rg) / max(1.0, vp_r[3] - vp_r[1])
                        mx_rg = env_bb[0] + fx_rg * (env_bb[2] - env_bb[0])
                        my_rg = env_bb[1] + fy_rg * (env_bb[3] - env_bb[1])
                        all_texts.append({"text": "リタンガラリ 600角", "at": [round(mx_rg, 1), round(my_rg, 1)], "sourceFile": src_v})
                doc_rg.close()
            except Exception:
                pass
        stories_out.append(st_dict_out)
        backdrops_out.append({
            "fileName": src_v,
            "scale": 100.0,
            "lines": bd_lines,
            "arcs": [],
            "texts": [],
        })

    return {
        "schema": "sen-building-ir/1",
        "fileName": proj_name,
        "sourceFormat": "agent-vision",
        "texts": all_texts,
        "cadBackdrops": backdrops_out,
        "assembly": {
            "stories": stories_out,
            "verticalLinks": [],
        },
    }


def _resolve_clean_project_title(
    raw_title: str | None,
    building_ir: dict[str, Any] | None = None,
    fallback_city: str = "札幌",
) -> str:
    """Return a clean human architectural project title (never internal `media_1798...pdf` hashes)."""
    cand = re.sub(r"\.(?:pdf|jww|jwc)$", "", str(raw_title or "").strip(), flags=re.IGNORECASE).strip()
    is_hash_name = (not cand) or bool(re.match(r"^(?:media_|upload_|uploaded_|tmp|temp|file_|[0-9a-f]{12,})", cand, re.IGNORECASE))
    if not is_hash_name:
        return cand
    for tv in ((building_ir or {}).get("texts") or []):
        t_s = _norm(str(tv.get("text") or ""))
        if not t_s or len(t_s) > 36 or "※" in t_s or "担当" in t_s:
            continue
        m_tei = re.search(r"([^\s:：/\\()（）]{1,18}(?:様邸|邸))", t_s)
        if m_tei and not any(bad in m_tei.group(1) for bad in ("施主", "お施主", "お客様")):
            return m_tei.group(1)
    return f"対象住宅（{fallback_city}）"


def _lerp_rgb(c0: tuple[float, float, float], c1: tuple[float, float, float], t: float) -> tuple[float, float, float]:
    u = max(0.0, min(1.0, t))
    return (
        round(c0[0] + (c1[0] - c0[0]) * u, 4),
        round(c0[1] + (c1[1] - c0[1]) * u, 4),
        round(c0[2] + (c1[2] - c0[2]) * u, 4),
    )


def _diverging_heatmap_rgb(temp_c: float, lo_c: float, mid_c: float, hi_c: float) -> tuple[float, float, float]:
    """5-stop architectural diverging colormap (steel-blue <-> neutral ivory <-> blush/rose-coral)."""
    stops = (
        (0.00, (0.53, 0.71, 0.87)),  # Cool steel-blue (#87B5DE)
        (0.36, (0.84, 0.90, 0.96)),  # Pale cool mist (#D6E6F5)
        (0.50, (0.96, 0.96, 0.96)),  # Neutral pivot ivory (#F5F5F5)
        (0.68, (0.94, 0.83, 0.85)),  # Soft blush pink (#F0D4D9)
        (1.00, (0.84, 0.52, 0.56)),  # Rich muted rose-coral (#D6858F)
    )
    if temp_c <= mid_c:
        u = 0.50 * (temp_c - lo_c) / max(0.1, mid_c - lo_c)
    else:
        u = 0.50 + 0.50 * (temp_c - mid_c) / max(0.1, hi_c - mid_c)
    u = max(0.0, min(1.0, u))
    for k in range(len(stops) - 1):
        p0, col0 = stops[k]
        p1, col1 = stops[k + 1]
        if u <= p1 + 1e-9:
            return _lerp_rgb(col0, col1, (u - p0) / max(1e-6, p1 - p0))
    return stops[-1][1]


def _enable_multiply_on_extgstate(doc: Any, page: Any, opacity_token: str = "82") -> None:
    """Upgrade matching PyMuPDF `fitzca*` ExtGState entries on `page` to PDF `/BM /Multiply`."""
    try:
        k_type, res_str = doc.xref_get_key(page.xref, "Resources")
        pat = rf"(/fitzca\w*{opacity_token}\s*<<)"
        if k_type == "xref":
            rx = int(res_str.split()[0])
            obj_s = doc.xref_object(rx)
            upd = re.sub(pat, r"\1/BM/Multiply", obj_s)
            if upd != obj_s:
                doc.update_object(rx, upd)
        elif res_str:
            upd = re.sub(pat, r"\1/BM/Multiply", res_str)
            if upd != res_str:
                doc.xref_set_key(page.xref, "Resources", upd)
    except Exception:
        pass


def _prepend_original_drawing_overlay(
    source_pdf_path: Path,
    generated_pdf_path: Path,
    results: dict[str, Any],
    *,
    building_ir: dict[str, Any] | None = None,
    agent_reading: dict[str, Any] | None = None,
) -> None:
    """Prepend self-contained Architectural Heatmap & Age-of-Air Overlay sheet(s) directly onto the attached PDF.

    Visual standard:
    - Semi-transparent diverging room-polygon heatmap (`17°C-20°C-23°C` winter, `24°C-26°C-28°C` summer) using
      PDF `/BM /Multiply` so underlying CAD walls, furniture, dimensions, and grilles remain 100% razor-sharp black.
    - Borderless centered inside-room typography (`室名` / bold `XX.X°C` / `換気 X.XX回/h(1/τ)` / compact summer check).
    - Floor-grille/chase vertical flow micro-labels (`↑ XX` / `↓ XX` m³/h) & doorway undercut micro-labels (`UC XXm³/h`).
    - Bottom diverging colorbar + 3-line architectural engineering summary so later technical tables are optional.
    """
    if not source_pdf_path.is_file() or not generated_pdf_path.is_file():
        return
    try:
        fitz = _import_bundled_fitz()
        from .pdf_report import _discover_font_path
    except Exception:
        return

    reg_fp = _discover_font_path(False)
    bold_fp = _discover_font_path(True) or reg_fp
    if not reg_fp:
        return
    try:
        font_reg_m = fitz.Font(fontfile=reg_fp)
        font_bold_m = fitz.Font(fontfile=bold_fp)
    except Exception:
        font_reg_m = None
        font_bold_m = None

    def _txt_w(s: str, fs: float, bold: bool = False) -> float:
        f_obj = font_bold_m if bold else font_reg_m
        if f_obj is not None:
            try:
                return float(f_obj.text_length(s, fontsize=fs))
            except Exception:
                pass
        return sum(fs * (0.96 if ord(ch) > 127 else 0.56) for ch in s)

    src_doc = fitz.open(str(source_pdf_path))
    gen_doc = fitz.open(str(generated_pdf_path))
    if len(src_doc) == 0:
        src_doc.close()
        gen_doc.close()
        return

    heat = results.get("heating") or {}
    cool = results.get("cooling") or {}
    uval = results.get("uvalue") or {}
    cap_aud = heat.get("heatingCapacityAudit") or {}
    guidance = heat.get("heatSourceGuidance") or ((results.get("reviewGate") or {}).get("heatSourceGuidance"))

    h_rooms = list(heat.get("rooms") or [])
    c_rooms = list(cool.get("rooms") or [])
    c_by_ref = {str(r.get("ref")): float(r.get("macroTempC", 26.0)) for r in c_rooms if r.get("macroTempC") is not None}
    c_by_key = {(str(r.get("story")), str(r.get("name"))): float(r.get("macroTempC", 26.0)) for r in c_rooms if r.get("macroTempC") is not None}
    c_closed_by_ref = {str(r.get("ref")): float(r["closedDoorMacroTempC"]) for r in c_rooms if r.get("closedDoorMacroTempC") is not None}
    c_closed_by_key = {(str(r.get("story")), str(r.get("name"))): float(r["closedDoorMacroTempC"]) for r in c_rooms if r.get("closedDoorMacroTempC") is not None}

    stories_ir = ((building_ir or {}).get("assembly") or {}).get("stories") or []
    ir_room_by_ref: dict[str, dict[str, Any]] = {}
    story_by_id: dict[str, dict[str, Any]] = {}
    for st in stories_ir:
        sid = str(st.get("id") or "1F")
        story_by_id[sid] = st
        for rm in st.get("rooms") or []:
            ir_room_by_ref[str(rm.get("ref"))] = rm

    # Auto-calibrate pdfViewport if a story gave 2+ room `pdfPt`s without `pdfViewport`
    inferred_vp_by_story: dict[str, list[float]] = {}
    for sid, st in story_by_id.items():
        if st.get("pdfViewport") and len(st["pdfViewport"]) == 4:
            inferred_vp_by_story[sid] = [float(v) for v in st["pdfViewport"]]
            continue
        pts_cal: list[tuple[float, float, float, float]] = []
        for rm in st.get("rooms") or []:
            if rm.get("pdfPt") and rm.get("bbox"):
                bb = rm["bbox"]
                pts_cal.append((0.5 * (bb[0] + bb[2]), 0.5 * (bb[1] + bb[3]), float(rm["pdfPt"][0]), float(rm["pdfPt"][1])))
        if len(pts_cal) >= 2:
            sbb = [float(v) for v in (st.get("bbox") or [0.0, 0.0, 7280.0, 8190.0])]
            dx_m = max(pts_cal, key=lambda p: p[0])[0] - min(pts_cal, key=lambda p: p[0])[0]
            dy_m = max(pts_cal, key=lambda p: p[1])[1] - min(pts_cal, key=lambda p: p[1])[1]
            dx_p = max(pts_cal, key=lambda p: p[0])[2] - min(pts_cal, key=lambda p: p[0])[2]
            dy_p = min(pts_cal, key=lambda p: p[1])[3] - max(pts_cal, key=lambda p: p[1])[3]
            sc_x = dx_p / dx_m if dx_m >= 900.0 and abs(dx_p) >= 20.0 else (dy_p / dy_m if dy_m >= 900.0 else 0.0)
            sc_y = dy_p / dy_m if dy_m >= 900.0 and abs(dy_p) >= 20.0 else sc_x
            if sc_x > 1e-4 and sc_y > 1e-4:
                mx_avg = sum(p[0] for p in pts_cal) / len(pts_cal)
                my_avg = sum(p[1] for p in pts_cal) / len(pts_cal)
                px_avg = sum(p[2] for p in pts_cal) / len(pts_cal)
                py_avg = sum(p[3] for p in pts_cal) / len(pts_cal)
                vx0 = px_avg + (sbb[0] - mx_avg) * sc_x
                vx1 = px_avg + (sbb[2] - mx_avg) * sc_x
                vy1 = py_avg - (sbb[1] - my_avg) * sc_y
                vy0 = py_avg - (sbb[3] - my_avg) * sc_y
                inferred_vp_by_story[sid] = [vx0, vy0, vx1, vy1]

    def _map_mm_to_src_pt(st_id: str, mx: float, my: float, sw: float, sh: float) -> tuple[float, float] | None:
        st_obj = story_by_id.get(st_id) or (stories_ir[0] if stories_ir else {})
        vp = inferred_vp_by_story.get(st_id)
        if vp:
            sbb = [float(v) for v in (st_obj.get("bbox") or [0.0, 0.0, 7280.0, 8190.0])]
            fx = (mx - sbb[0]) / max(1.0, sbb[2] - sbb[0])
            fy = (my - sbb[1]) / max(1.0, sbb[3] - sbb[1])
            return (vp[0] + fx * (vp[2] - vp[0]), vp[3] - fy * (vp[3] - vp[1]))
        if (building_ir or {}).get("sourceFormat") == "pdf":
            sc = float(st_obj.get("scale") or 50.0)
            off = ((st_obj.get("registration") or {}).get("offset")) or [0.0, 0.0]
            bx_raw = mx - float(off[0])
            by_raw = my - float(off[1])
            return (sw * 0.5 + (bx_raw / max(1.0, sc)) / PT_TO_MM, sh * 0.5 - (by_raw / max(1.0, sc)) / PT_TO_MM)
        return None

    hg_geom = heat.get("hashiraRoomGeom") or {}
    pins_by_page: dict[int, list[dict[str, Any]]] = defaultdict(list)
    room_pin_by_ref: dict[str, dict[str, Any]] = {}

    for rm_h in h_rooms:
        rref = str(rm_h.get("ref") or "")
        st_id = str(rm_h.get("story") or "1F")
        rname = str(rm_h.get("name") or "")
        zk = str(rm_h.get("zoneKind") or "habitable")
        w_t = float(rm_h.get("macroTempC", 20.0))
        s_t = c_by_ref.get(rref, c_by_key.get((st_id, rname)))
        s_closed_t = c_closed_by_ref.get(rref, c_closed_by_key.get((st_id, rname)))
        st_obj = story_by_id.get(st_id) or (stories_ir[0] if stories_ir else {})
        ir_rm = ir_room_by_ref.get(rref)
        is_split_child = rref.endswith(("_gk", "_hl", "_z1", "_z2"))
        if ir_rm is None and st_obj and not is_split_child:
            for cand_r in st_obj.get("rooms") or []:
                cnm = (cand_r.get("names") or [""])[0]
                if cnm and (cnm in rname or rname in cnm):
                    ir_rm = cand_r
                    break

        p_idx = int((ir_rm or {}).get("pdfPage", st_obj.get("pdfPage", 0 if st_id == "1F" else min(len(src_doc) - 1, 1 if len(src_doc) >= 2 else 0))))
        p_idx = max(0, min(len(src_doc) - 1, p_idx))
        src_pg = src_doc[p_idx]
        sw, sh = float(src_pg.rect.width), float(src_pg.rect.height)

        hg_r = hg_geom.get(rref) or {}
        rbb = [float(v) for v in (rm_h.get("bbox") or hg_r.get("bbox") or (ir_rm or {}).get("bbox") or [0.0, 0.0, 1820.0, 1820.0])]
        raw_polys = list(rm_h.get("subPolygons") or hg_r.get("sub_polygons") or [])
        if not raw_polys:
            p_one = rm_h.get("polygon") or hg_r.get("polygon") or (ir_rm or {}).get("polygon")
            if p_one and len(p_one) >= 3:
                raw_polys = [p_one]
            else:
                raw_polys = [[[rbb[0], rbb[1]], [rbb[2], rbb[1]], [rbb[2], rbb[3]], [rbb[0], rbb[3]]]]

        polys_src_pt: list[list[tuple[float, float]]] = []
        for pl in raw_polys:
            mapped_pl: list[tuple[float, float]] = []
            for pt_m in pl:
                mp = _map_mm_to_src_pt(st_id, float(pt_m[0]), float(pt_m[1]), sw, sh)
                if mp is not None:
                    mapped_pl.append(mp)
            if len(mapped_pl) >= 3:
                polys_src_pt.append(mapped_pl)

        cent_mm = rm_h.get("centroid") or hg_r.get("centroid") or [0.5 * (rbb[0] + rbb[2]), 0.5 * (rbb[1] + rbb[3])]
        sx_pt: float | None = None
        sy_pt: float | None = None
        mp_c = _map_mm_to_src_pt(st_id, float(cent_mm[0]), float(cent_mm[1]), sw, sh)
        if mp_c is not None:
            sx_pt, sy_pt = mp_c
        elif ir_rm and ir_rm.get("pdfPt"):
            sx_pt, sy_pt = float(ir_rm["pdfPt"][0]), float(ir_rm["pdfPt"][1])

        gxy_mm = rm_h.get("grilleXy")
        g_src_pt = _map_mm_to_src_pt(st_id, float(gxy_mm[0]), float(gxy_mm[1]), sw, sh) if (gxy_mm and len(gxy_mm) >= 2) else None

        if sx_pt is not None and sy_pt is not None:
            pin_obj = {
                "ref": rref,
                "story": st_id,
                "name": rname,
                "zoneKind": zk,
                "winterC": w_t,
                "summerC": s_t,
                "summerClosedC": s_closed_t,
                "ventRateAch": float(rm_h.get("ventRateAch") or 0.40),
                "airAgeHours": float(rm_h.get("airAgeHours") or 2.50),
                "supplyUpM3h": float(rm_h.get("supplyUpM3h") or 0.0),
                "returnDownM3h": float(rm_h.get("returnDownM3h") or 0.0),
                "areaM2": float(rm_h.get("areaM2") or 0.0),
                "bboxMm": rbb,
                "polysSrcPt": polys_src_pt,
                "grilleSrcPt": g_src_pt,
                "pageIdx": p_idx,
                "sx": max(18.0, min(sw - 18.0, sx_pt)),
                "sy": max(18.0, min(sh - 18.0, sy_pt)),
            }
            pins_by_page[p_idx].append(pin_obj)
            room_pin_by_ref[rref] = pin_obj

    if not pins_by_page:
        src_doc.close()
        gen_doc.close()
        return

    def _collect_door_labels(flows_list: list[dict[str, Any]], p_idx: int, sw: float, sh: float) -> list[dict[str, Any]]:
        pair_m3h: dict[tuple[str, str], float] = defaultdict(float)
        pair_kind: dict[tuple[str, str], str] = {}
        for fl in flows_list:
            fa, fb = str(fl.get("from") or ""), str(fl.get("to") or "")
            pa, pb = room_pin_by_ref.get(fa), room_pin_by_ref.get(fb)
            if not pa or not pb or pa["pageIdx"] != p_idx or pb["pageIdx"] != p_idx or pa["story"] != pb["story"]:
                continue
            qv = abs(float(fl.get("m3h") or 0.0))
            if qv < 1.5:
                continue
            k_ord = (fa, fb) if fa < fb else (fb, fa)
            pair_m3h[k_ord] += qv if (fa, fb) == k_ord else -qv
            fnm = str(fl.get("name") or "")
            if "開放" in fnm:
                pair_kind[k_ord] = "開放"
            elif k_ord not in pair_kind:
                pair_kind[k_ord] = "UC"

        out_lbls: list[dict[str, Any]] = []
        for (ra, rb), signed_q in pair_m3h.items():
            net_q = abs(signed_q)
            if net_q < 7.0:
                continue
            pa, pb = room_pin_by_ref[ra], room_pin_by_ref[rb]
            ba, bb = pa["bboxMm"], pb["bboxMm"]
            shared_mm: tuple[float, float] | None = None
            if min(ba[2], bb[2]) - max(ba[0], bb[0]) >= 350.0 and min(abs(ba[3] - bb[1]), abs(bb[3] - ba[1])) <= 120.0:
                mx_d = 0.5 * (max(ba[0], bb[0]) + min(ba[2], bb[2]))
                my_d = ba[3] if abs(ba[3] - bb[1]) <= 120.0 else ba[1]
                shared_mm = (mx_d, my_d)
            elif min(ba[3], bb[3]) - max(ba[1], bb[1]) >= 350.0 and min(abs(ba[2] - bb[0]), abs(bb[2] - ba[0])) <= 120.0:
                mx_d = ba[2] if abs(ba[2] - bb[0]) <= 120.0 else ba[0]
                my_d = 0.5 * (max(ba[1], bb[1]) + min(ba[3], bb[3]))
                shared_mm = (mx_d, my_d)
            if shared_mm is not None:
                mp_d = _map_mm_to_src_pt(pa["story"], shared_mm[0], shared_mm[1], sw, sh)
                if mp_d is not None:
                    tag_p = pair_kind.get((ra, rb), "UC")
                    out_lbls.append({"sx": mp_d[0], "sy": mp_d[1], "text": f"{tag_p} {net_q:.0f}m³/h"})
        return out_lbls

    out_doc = fitz.open()
    A3W, A3H = 1190.55, 841.89
    city_lbl = str(uval.get("city") or (agent_reading or {}).get("city") or "札幌")
    raw_proj = str((agent_reading or {}).get("projectName") or (building_ir or {}).get("fileName") or source_pdf_path.stem)
    proj_title = _resolve_clean_project_title(raw_proj, building_ir, city_lbl)
    grade_lbl = str(uval.get("insulationGrade") or "等級6")
    t_out = float(heat.get("outdoorTempC", -5.0))
    t_out_s = float(cool.get("outdoorTempC", 26.5))
    hs_t = float(heat.get("heatSourceTempC", 30.0))
    load_kw = float(heat.get("totalLoadW", 0.0)) / 1000.0
    cool_load_kw = abs(float(cool.get("totalLoadW", 0.0))) / 1000.0
    ua_v = float(results.get("uaValueWM2K") or uval.get("uaValueWM2K") or 0.0)
    rated_h_kw = float(cap_aud.get("ratedHeatingKw") or 6.0)
    eff_max_kw = float(cap_aud.get("effectiveMaxCapacityW") or (rated_h_kw * 850.0)) / 1000.0
    cool_ac_info = ((results.get("upperCoolingAcAudit") or {}).get("mainCoolingAc")) or {}
    cool_kw = float((agent_reading or {}).get("coolingAc", {}).get("kw") or cool_ac_info.get("ratedCoolingKw") or 2.8)

    hab_w_temps = [p["winterC"] for pts in pins_by_page.values() for p in pts if p["zoneKind"] == "habitable"] or [p["winterC"] for pts in pins_by_page.values() for p in pts]
    w_min, w_max = min(hab_w_temps), max(hab_w_temps)
    w_spread = w_max - w_min
    w_avg = sum(hab_w_temps) / len(hab_w_temps)
    q_out_m3h = float(heat.get("outdoorIntakeM3h") or 80.0)
    q_code_m3h = float(heat.get("codeHalfAchM3h") or 120.0)
    conv_str = "converged" if heat.get("converged", True) else "iter-limit"

    all_s_open = [p["summerC"] for pts in pins_by_page.values() for p in pts if p["summerC"] is not None]
    all_s_closed = [p["summerClosedC"] for pts in pins_by_page.values() for p in pts if p["summerClosedC"] is not None]
    c_min = min(all_s_open) if all_s_open else 25.5
    c_max = max(all_s_open) if all_s_open else 26.2
    c_cl_max = max(all_s_closed) if all_s_closed else c_max

    _dir_v_pt = {
        "E": (1.0, 0.0), "W": (-1.0, 0.0), "N": (0.0, -1.0), "S": (0.0, 1.0),
        "NE": (0.707, -0.707), "NW": (-0.707, -0.707), "SE": (0.707, 0.707), "SW": (-0.707, 0.707),
    }

    seasons_to_render = ["winter"]
    if c_rooms and all_s_open:
        seasons_to_render.append("summer")

    for p_idx in sorted(pins_by_page.keys()):
        src_pg = src_doc[p_idx]
        sw, sh = float(src_pg.rect.width), float(src_pg.rect.height)
        door_lbls_w = _collect_door_labels(list(heat.get("flows") or []), p_idx, sw, sh)
        door_lbls_s = _collect_door_labels(list(cool.get("flows") or []), p_idx, sw, sh)

        for season in seasons_to_render:
            is_winter = season == "winter"
            lo_c, mid_c, hi_c = (17.0, 20.0, 23.0) if is_winter else (24.0, 26.0, 28.0)
            ov_pg = out_doc.new_page(width=A3W, height=A3H)
            ov_pg.draw_rect(fitz.Rect(0, 0, A3W, A3H), color=None, fill=(1.0, 1.0, 1.0))

            top_pad, bot_footer = 10.0, 58.0
            avail_w, avail_h = A3W - 24.0, (A3H - bot_footer) - top_pad
            scale_fit = min(avail_w / max(1.0, sw), avail_h / max(1.0, sh))
            dw, dh = sw * scale_fit, sh * scale_fit
            dx0 = (A3W - dw) * 0.5
            dy0 = top_pad + (avail_h - dh) * 0.5
            ov_pg.show_pdf_page(fitz.Rect(dx0, dy0, dx0 + dw, dy0 + dh), src_doc, p_idx)

            def map_pt(sx: float, sy: float) -> tuple[float, float]:
                return (dx0 + sx * scale_fit, dy0 + sy * scale_fit)

            # 1. Semi-transparent room-polygon diverging heatmap using PDF `/BM /Multiply` (keeps CAD lines 100% jet-black!)
            heat_sh = ov_pg.new_shape()
            has_any_poly = False
            for p_rm in pins_by_page[p_idx]:
                if is_winter:
                    t_val = p_rm["winterC"]
                else:
                    t_val = float(p_rm["summerClosedC"]) if p_rm.get("summerClosedC") is not None else float(p_rm["summerC"] or 26.0)
                fill_col = _diverging_heatmap_rgb(t_val, lo_c, mid_c, hi_c)
                stroke_col = _lerp_rgb(fill_col, (0.35, 0.42, 0.50), 0.35)
                for pl_src in p_rm["polysSrcPt"]:
                    pts_fitz = [fitz.Point(*map_pt(px, py)) for px, py in pl_src]
                    if len(pts_fitz) >= 3:
                        heat_sh.draw_polyline(pts_fitz + [pts_fitz[0]])
                        heat_sh.finish(fill=fill_col, color=stroke_col, width=0.55, fill_opacity=0.82, stroke_opacity=0.45)
                        has_any_poly = True
            if has_any_poly:
                heat_sh.commit()
                _enable_multiply_on_extgstate(out_doc, ov_pg, opacity_token="82")

            # 2. Compact AC blow-direction vector arrow (`床下AC` in winter, `冷房AC` in summer)
            ac_markers: list[dict[str, Any]] = []
            if agent_reading:
                fac = agent_reading.get("floorAc")
                if is_winter and isinstance(fac, dict) and fac.get("pdfPt") and int(fac.get("pdfPage", 0)) == p_idx:
                    ac_markers.append({
                        "pt": fac["pdfPt"],
                        "dir": str(fac.get("blowDir") or "E").upper(),
                        "label": f"床下AC {float(fac.get('ratedKw') or rated_h_kw):.1f}kW",
                        "rgb": (0.78, 0.14, 0.14),
                    })
                cac = agent_reading.get("coolingAc")
                if (not is_winter) and isinstance(cac, dict) and cac.get("pdfPt") and int(cac.get("pdfPage", 0)) == p_idx:
                    ac_markers.append({
                        "pt": cac["pdfPt"],
                        "dir": str(cac.get("blowDir") or "E").upper(),
                        "label": f"冷房AC {float(cac.get('kw') or cool_kw):.1f}kW",
                        "rgb": (0.06, 0.36, 0.78),
                    })

            for acm in ac_markers:
                ax, ay = map_pt(float(acm["pt"][0]), float(acm["pt"][1]))
                vx, vy = _dir_v_pt.get(acm["dir"], (1.0, 0.0))
                ex_a, ey_a = ax + vx * 24.0, ay + vy * 24.0
                nx_a, ny_a = -vy, vx
                ov_pg.draw_line(fitz.Point(ax, ay), fitz.Point(ex_a, ey_a), color=(1, 1, 1), width=3.8)
                ov_pg.draw_line(fitz.Point(ax, ay), fitz.Point(ex_a, ey_a), color=acm["rgb"], width=2.1)
                head_pts = [
                    fitz.Point(ex_a + vx * 4.0, ey_a + vy * 4.0),
                    fitz.Point(ex_a - vx * 5.8 + nx_a * 4.2, ey_a - vy * 5.8 + ny_a * 4.2),
                    fitz.Point(ex_a - vx * 5.8 - nx_a * 4.2, ey_a - vy * 5.8 - ny_a * 4.2),
                ]
                ov_pg.draw_polyline(head_pts + [head_pts[0]], color=(1, 1, 1), fill=acm["rgb"], width=0.85)
                # Place compact AC label tucked just above/along the indoor jet (never protruding left onto CAD dimension lines!)
                lbl_a = acm["label"]
                tw_a = len(lbl_a) * 4.5 + 7.0
                tx_a = ax + 2.0 if vx >= 0 else ax - tw_a - 2.0
                ty_a = ay - 14.5
                ov_pg.draw_rect(fitz.Rect(tx_a, ty_a, tx_a + tw_a, ty_a + 10.8), color=acm["rgb"], fill=(1, 1, 1), width=0.75, radius=0.14, fill_opacity=0.92)
                ov_pg.insert_text(fitz.Point(tx_a + 3.2, ty_a + 8.1), lbl_a, fontsize=6.1, fontname="jpb", fontfile=bold_fp, color=acm["rgb"])

            # 3. Clean 3-line human architectural typography (`室名` / bold `XX.X℃` / `換気 0.XX回/h(1/τ)`)
            #    over a room-tinted 94%-opaque veil that masks underlying CAD room-name ghosting invisibly!
            labels: list[dict[str, Any]] = []
            for p_rm in pins_by_page[p_idx]:
                ax, ay = map_pt(p_rm["sx"], p_rm["sy"])
                nm_short = p_rm["name"]
                is_small_rm = float(p_rm.get("areaM2") or 5.0) <= 2.6
                if is_winter:
                    t_fill_v = p_rm["winterC"]
                    line1 = nm_short
                    line2 = f"{p_rm['winterC']:.1f}℃"
                    line3 = f"換気 {p_rm['ventRateAch']:.2f}回/h" if is_small_rm else f"換気 {p_rm['ventRateAch']:.2f}回/h(1/τ)"
                else:
                    s_open = float(p_rm["summerC"] if p_rm["summerC"] is not None else 26.0)
                    sc_cl = p_rm.get("summerClosedC")
                    t_fill_v = float(sc_cl) if sc_cl is not None else s_open
                    line1 = nm_short
                    line2 = f"{s_open:.1f}℃"
                    line3 = f"閉時 {float(sc_cl):.1f}℃" if sc_cl is not None else ""

                rm_fill_col = _diverging_heatmap_rgb(t_fill_v, lo_c, mid_c, hi_c)
                veil_col = _lerp_rgb(rm_fill_col, (1.0, 1.0, 1.0), 0.66)
                fs_nm = 5.8 if is_small_rm else 6.4
                fs_tp = 8.6 if is_small_rm else 9.8
                fs_s3 = 5.1 if is_small_rm else 5.5
                w1 = _txt_w(line1, fs_nm, bold=True)
                w2 = _txt_w(line2, fs_tp, bold=True)
                w3 = _txt_w(line3, fs_s3, bold=False) if line3 else 0.0
                lw = max(w1, w2, w3) + (5.5 if is_small_rm else 8.5)
                lh = (23.0 if is_small_rm else 25.5) if line3 else (17.5 if is_small_rm else 19.5)
                labels.append({
                    **p_rm,
                    "ax": ax, "ay": ay,
                    "cx": ax, "cy": ay,
                    "lw": lw, "lh": lh,
                    "fsNm": fs_nm, "fsTp": fs_tp, "fsS3": fs_s3,
                    "w1": w1, "w2": w2, "w3": w3,
                    "veilCol": veil_col,
                    "isSmall": is_small_rm,
                    "line1": line1, "line2": line2, "line3": line3,
                })

            for _it in range(36):
                moved = False
                for i_b in range(len(labels)):
                    for j_b in range(i_b + 1, len(labels)):
                        bi, bj = labels[i_b], labels[j_b]
                        req_dx = 0.5 * (bi["lw"] + bj["lw"]) + 2.5
                        req_dy = 0.5 * (bi["lh"] + bj["lh"]) + 2.2
                        ddx = bj["cx"] - bi["cx"]
                        ddy = bj["cy"] - bi["cy"]
                        if abs(ddx) < req_dx and abs(ddy) < req_dy:
                            pen_x = req_dx - abs(ddx)
                            pen_y = req_dy - abs(ddy)
                            if pen_x < pen_y:
                                s_dir = 1.0 if ddx >= 0 else -1.0
                                bi["cx"] -= s_dir * pen_x * 0.50
                                bj["cx"] += s_dir * pen_x * 0.50
                            else:
                                s_dir = 1.0 if ddy >= 0 else -1.0
                                bi["cy"] -= s_dir * pen_y * 0.50
                                bj["cy"] += s_dir * pen_y * 0.50
                            moved = True
                if not moved:
                    break

            occupied_boxes: list[tuple[float, float, float, float]] = []
            for lb in labels:
                cx, cy = lb["cx"], lb["cy"]
                lw, lh = lb["lw"], lb["lh"]
                x0 = cx - lw * 0.5
                y0 = cy - lh * 0.5
                occupied_boxes.append((x0 - 2.0, y0 - 2.0, x0 + lw + 2.0, y0 + lh + 2.0))
                if math.hypot(cx - lb["ax"], cy - lb["ay"]) > 13.0:
                    ov_pg.draw_line(fitz.Point(lb["ax"], lb["ay"]), fitz.Point(cx, cy), color=(0.32, 0.38, 0.46), width=0.65)
                # Room-tinted 95%-opaque veil completely prevents double-printed ghost text while melting into the room fill!
                ov_pg.draw_rect(
                    fitz.Rect(x0, y0, x0 + lw, y0 + lh),
                    color=None,
                    fill=lb["veilCol"],
                    radius=0.16,
                    fill_opacity=0.95,
                )
                y_b1 = y0 + (6.4 if lb["isSmall"] else 7.0)
                y_b2 = y0 + (15.6 if lb["isSmall"] else 17.4)
                y_b3 = y0 + (21.4 if lb["isSmall"] else 23.6)
                ov_pg.insert_text(
                    fitz.Point(cx - lb["w1"] * 0.5, y_b1),
                    lb["line1"],
                    fontsize=lb["fsNm"],
                    fontname="jpb",
                    fontfile=bold_fp,
                    color=(0.18, 0.22, 0.28),
                )
                t_main_col = (0.07, 0.10, 0.16)
                if is_winter and lb["zoneKind"] == "habitable" and lb["winterC"] < 18.0:
                    t_main_col = (0.58, 0.10, 0.12)
                elif (not is_winter) and lb.get("summerClosedC") and float(lb["summerClosedC"]) > 27.5:
                    t_main_col = (0.68, 0.22, 0.06)
                ov_pg.insert_text(
                    fitz.Point(cx - lb["w2"] * 0.5, y_b2),
                    lb["line2"],
                    fontsize=lb["fsTp"],
                    fontname="jpb",
                    fontfile=bold_fp,
                    color=t_main_col,
                )
                if lb["line3"]:
                    l3_col = (0.68, 0.24, 0.05) if ((not is_winter) and lb.get("summerClosedC") and float(lb["summerClosedC"]) > 27.5) else (0.24, 0.29, 0.36)
                    ov_pg.insert_text(
                        fitz.Point(cx - lb["w3"] * 0.5, y_b3),
                        lb["line3"],
                        fontsize=lb["fsS3"],
                        fontname="jpr",
                        fontfile=reg_fp,
                        color=l3_col,
                    )

            def _box_free(bx0: float, by0: float, bx1: float, by1: float) -> bool:
                for ox0, oy0, ox1, oy1 in occupied_boxes:
                    if bx0 < ox1 and bx1 > ox0 and by0 < oy1 and by1 > oy0:
                        return False
                return True

            if is_winter:
                for lb in labels:
                    up_q, dn_q = lb["supplyUpM3h"], lb["returnDownM3h"]
                    if up_q < 4.0 and dn_q < 4.0:
                        continue
                    g_txt = f"↑ {up_q:.0f}" if up_q >= dn_q else f"↓ {dn_q:.0f}"
                    g_col = (0.58, 0.14, 0.16) if up_q >= dn_q else (0.14, 0.35, 0.62)
                    if lb.get("grilleSrcPt"):
                        gx, gy = map_pt(lb["grilleSrcPt"][0], lb["grilleSrcPt"][1])
                    else:
                        gx, gy = lb["ax"], lb["ay"] + lb["lh"] * 0.66
                    if not _box_free(gx - 12.0, gy - 4.5, gx + 12.0, gy + 4.5):
                        if lb["isSmall"]:
                            continue
                        gy = lb["cy"] + lb["lh"] * 0.5 + 7.0
                    gw_t = _txt_w(g_txt, 5.4, bold=True)
                    gh_w = gw_t * 0.5 + 3.0
                    if _box_free(gx - gh_w, gy - 4.0, gx + gh_w, gy + 4.0):
                        occupied_boxes.append((gx - gh_w, gy - 4.0, gx + gh_w, gy + 4.0))
                        ov_pg.draw_rect(fitz.Rect(gx - gh_w, gy - 3.8, gx + gh_w, gy + 3.8), color=None, fill=lb["veilCol"], radius=0.15, fill_opacity=0.93)
                        ov_pg.insert_text(
                            fitz.Point(gx - gw_t * 0.5, gy + 1.9),
                            g_txt,
                            fontsize=5.4,
                            fontname="jpb",
                            fontfile=bold_fp,
                            color=g_col,
                        )

            for dl in (door_lbls_w if is_winter else door_lbls_s):
                dx_p, dy_p = map_pt(dl["sx"], dl["sy"])
                dw_t = _txt_w(dl["text"], 5.0, bold=False)
                tw_d = dw_t * 0.5 + 3.0
                if _box_free(dx_p - tw_d, dy_p - 4.0, dx_p + tw_d, dy_p + 4.0):
                    occupied_boxes.append((dx_p - tw_d, dy_p - 4.0, dx_p + tw_d, dy_p + 4.0))
                    ov_pg.draw_rect(fitz.Rect(dx_p - tw_d, dy_p - 3.6, dx_p + tw_d, dy_p + 3.8), color=None, fill=(1, 1, 1), radius=0.15, fill_opacity=0.88)
                    ov_pg.insert_text(
                        fitz.Point(dx_p - dw_t * 0.5, dy_p + 1.8),
                        dl["text"],
                        fontsize=5.0,
                        fontname="jpr",
                        fontfile=reg_fp,
                        color=(0.22, 0.27, 0.34),
                    )

            # 5. Architectural bottom diverging colorbar + 3-line engineering summary (exact style of reference)
            fy_top = A3H - bot_footer + 3.0
            ov_pg.draw_line(fitz.Point(28.0, fy_top), fitz.Point(A3W - 28.0, fy_top), color=(0.86, 0.88, 0.91), width=0.6)

            cb_x0, cb_x1 = 44.0, 248.0
            cb_y0, cb_y1 = fy_top + 11.0, fy_top + 22.0
            n_seg = 54
            seg_w = (cb_x1 - cb_x0) / n_seg
            for k_s in range(n_seg):
                t_k = lo_c + (hi_c - lo_c) * (k_s + 0.5) / n_seg
                col_k = _diverging_heatmap_rgb(t_k, lo_c, mid_c, hi_c)
                ov_pg.draw_rect(
                    fitz.Rect(cb_x0 + k_s * seg_w, cb_y0, cb_x0 + (k_s + 1.05) * seg_w, cb_y1),
                    color=None,
                    fill=col_k,
                )
            ov_pg.draw_rect(fitz.Rect(cb_x0, cb_y0, cb_x1, cb_y1), color=(0.68, 0.72, 0.78), fill=None, width=0.45)
            ov_pg.insert_text(fitz.Point(cb_x0, cb_y1 + 9.5), f"{lo_c:.0f}°C", fontsize=6.6, fontname="jpr", fontfile=reg_fp, color=(0.35, 0.40, 0.48))
            ov_pg.insert_text(fitz.Point(0.5 * (cb_x0 + cb_x1) - 6.0, cb_y1 + 9.5), f"{mid_c:.0f}", fontsize=6.6, fontname="jpr", fontfile=reg_fp, color=(0.35, 0.40, 0.48))
            ov_pg.insert_text(fitz.Point(cb_x1 - 16.0, cb_y1 + 9.5), f"{hi_c:.0f}°C", fontsize=6.6, fontname="jpr", fontfile=reg_fp, color=(0.35, 0.40, 0.48))

            sx_txt = 274.0
            if is_winter:
                guide_tail = ""
                if guidance and guidance.get("requiredHeatSourceTempC") and w_min < 20.0:
                    req_t = float(guidance["requiredHeatSourceTempC"])
                    req_kw = float(guidance.get("heatingLoadW") or 0.0) / 1000.0
                    guide_tail = f"  │  ★全居室20.0°C達成目安: 熱源室 {req_t:.1f}°C (出力 {req_kw:.2f}kW ≦ 実効上限 {eff_max_kw:.2f}kW)"
                cap_line1 = (
                    f"{proj_title}   寒冷地({city_lbl}・冬季外気 {t_out:+.1f}°C) 暖房・パッシブ換気設計日"
                    f"   [床下熱源室 {hs_t:.1f}°C ／ 生活発熱 0W(純暖房) ／ 外皮 UA={ua_v:.2f} W/m²K ({grade_lbl})]"
                )
                cap_line2 = (
                    f"居室室温差 {w_spread:.1f} K (最低 {w_min:.1f}°C 〜 最高 {w_max:.1f}°C ／ 平均 {w_avg:.1f}°C)"
                    f"  ／  外気量 {q_out_m3h:.0f} m³/h (0.5回/h相当 {q_code_m3h:.0f} m³/h)"
                    f"  ／  暖房負荷 {load_kw:.2f} kW (定格{rated_h_kw:.1f}kW→寒冷地実効上限 {eff_max_kw:.2f} kW)"
                )
                cap_line3 = (
                    f"↑↓ = 床ガラリ・風道風量 m³/h   UC/開放 = 室間通気 m³/h   換気 = 局所平均空気齢から 1/τ [回/h]   status: {conv_str}"
                    f"  │  夏季冷房(外気{t_out_s:.1f}°C): 全室 {c_min:.1f}〜{c_max:.1f}°C(ドア閉最大 {c_cl_max:.1f}°C){guide_tail}"
                )
            else:
                overheat_cnt = sum(1 for v in all_s_closed if v > 27.5)
                cl_verdict = f"個室ドア閉時最大 {c_cl_max:.1f}°C (全室27.5°C以下・良好)" if overheat_cnt == 0 else f"⚠ 個室ドア閉時最大 {c_cl_max:.1f}°C ({overheat_cnt}室で27.5°C超→ドア開放・欄間通気推奨)"
                cap_line1 = (
                    f"{proj_title}   夏季冷房設計日 ({city_lbl}・JMA8月最高平年値 {t_out_s:.1f}°C)"
                    f"   [上部冷房AC {cool_kw:.1f}kW(設定26.0°C) ／ 地中冷却ボーナスなし(Tg=Tout) ／ 外皮 UA={ua_v:.2f} W/m²K]"
                )
                cap_line2 = (
                    f"全室ドア開放時 {c_min:.1f}〜{c_max:.1f}°C (温度差 {c_max - c_min:.1f} K)"
                    f"  ／  {cl_verdict}"
                    f"  ／  顕熱冷房負荷 {cool_load_kw:.2f} kW (床下冷房・ドライ運転禁止)"
                )
                cap_line3 = (
                    f"塗色 = 個室はドア閉時室温・開放空間は開放時室温   UC/開放 = 室間冷気通気 m³/h (欄間W750×H50+UC20浮力換気)"
                    f"   │   冬季暖房(外気{t_out:+.1f}°C・熱源{hs_t:.0f}°C): 居室 {w_min:.1f}〜{w_max:.1f}°C (平均 {w_avg:.1f}°C)"
                )

            ov_pg.insert_text(fitz.Point(sx_txt, fy_top + 14.5), cap_line1, fontsize=7.9, fontname="jpb", fontfile=bold_fp, color=(0.10, 0.13, 0.18))
            ov_pg.insert_text(fitz.Point(sx_txt, fy_top + 27.5), cap_line2, fontsize=7.5, fontname="jpr", fontfile=reg_fp, color=(0.16, 0.20, 0.26))
            ov_pg.insert_text(fitz.Point(sx_txt, fy_top + 40.5), cap_line3, fontsize=7.2, fontname="jpr", fontfile=reg_fp, color=(0.24, 0.29, 0.36))

    out_doc.insert_pdf(gen_doc)
    out_doc.subset_fonts()
    merged_bytes = out_doc.tobytes(garbage=4, deflate=True)
    out_doc.close()
    src_doc.close()
    gen_doc.close()
    if merged_bytes.startswith(b"%PDF-1."):
        merged_bytes = b"%PDF-1.5" + merged_bytes[8:]
    generated_pdf_path.write_bytes(merged_bytes)


def run_from_agent_reading(
    agent_reading: dict[str, Any],
    *,
    pdf_paths: list[str | Path] | None = None,
    params: dict[str, Any] | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Direct entrypoint for Agent-Vision interpretation -> BAQOOL Physics + Embedded-Font `SIM結果.pdf`."""
    from .cli_plugin import run_plugin

    p_list = [Path(p).expanduser().resolve() for p in (pdf_paths or []) if Path(p).expanduser().is_file()]
    ir = build_building_ir_from_agent_reading(agent_reading, p_list or None)
    work_dir = Path(out_dir).expanduser().resolve() if out_dir else Path(tempfile.mkdtemp(prefix="baqool_agent_"))
    work_dir.mkdir(parents=True, exist_ok=True)

    params_use = dict(params or {})
    if agent_reading.get("city") and "city" not in params_use:
        params_use["city"] = agent_reading["city"]
    if agent_reading.get("outdoorTempC") is not None and "outdoorTempC" not in params_use:
        params_use["outdoorTempC"] = float(agent_reading["outdoorTempC"])
    params_use.setdefault("outdoorTempC", -5.0)
    if agent_reading.get("heatSource") and "heatSource" not in params_use:
        params_use["heatSource"] = agent_reading["heatSource"]
    if agent_reading.get("heatSourceTempC") is not None and "heatSourceTempC" not in params_use:
        params_use["heatSourceTempC"] = float(agent_reading["heatSourceTempC"])
    params_use.setdefault("heatSourceTempC", 30.0)
    if agent_reading.get("exhaustTowerM") is not None and "exhaustTowerM" not in params_use:
        params_use["exhaustTowerM"] = float(agent_reading["exhaustTowerM"])
    fac_cfg = agent_reading.get("floorAc")
    if isinstance(fac_cfg, dict):
        if fac_cfg.get("ratedKw") is not None and "heatingRatedKw" not in params_use:
            params_use["heatingRatedKw"] = float(fac_cfg["ratedKw"])
        if fac_cfg.get("blowDir") and "floorAcBlowDir" not in params_use:
            params_use["floorAcBlowDir"] = str(fac_cfg["blowDir"]).upper()
    cac_cfg = agent_reading.get("coolingAc")
    if isinstance(cac_cfg, dict):
        if cac_cfg.get("kw") is not None and "coolingCapacityW" not in params_use:
            params_use["coolingCapacityW"] = float(cac_cfg["kw"]) * 1000.0
        if cac_cfg.get("blowDir") and "coolingMainBlowDir" not in params_use:
            params_use["coolingMainBlowDir"] = str(cac_cfg["blowDir"]).upper()
        if cac_cfg.get("aux1FKw") is not None and "auxCooling1FW" not in params_use:
            params_use["auxCooling1FW"] = float(cac_cfg["aux1FKw"]) * 1000.0
        if cac_cfg.get("at") and len(cac_cfg["at"]) >= 2 and "coolingMainAt" not in params_use:
            params_use["coolingMainAt"] = [float(cac_cfg["at"][0]), float(cac_cfg["at"][1])]
        if cac_cfg.get("room") and "coolingMainRoomRef" not in params_use:
            want_st = str(cac_cfg.get("story") or "2F").upper()
            want_rm = str(cac_cfg["room"]).strip()
            for st_ir in (ir.get("assembly") or {}).get("stories") or []:
                if str(st_ir.get("id") or "").upper() != want_st:
                    continue
                for rm_ir in st_ir.get("rooms") or []:
                    nms_ir = [str(x) for x in (rm_ir.get("names") or [])]
                    if any(want_rm in x or x in want_rm for x in nms_ir):
                        params_use["coolingMainRoomRef"] = str(rm_ir["ref"])
                        break

    params_use.setdefault("preliminary", True)
    params_use.setdefault("mode", "both")
    proj_stem = str(agent_reading.get("projectName") or (p_list[0].stem if p_list else "agent_plan"))
    params_use.setdefault("pdfOut", str(work_dir / f"{proj_stem}_SIM結果.pdf"))

    resp = run_plugin({
        "building": ir,
        "params": params_use,
        "iteration": 1,
        "sourceFile": str(p_list[0]) if p_list else proj_stem,
    })
    pdf_rep = (resp.get("results") or {}).get("pdfReport")
    if pdf_rep and p_list and params_use.get("overlayOriginalPdf", True):
        overlay_src = Path(agent_reading["overlayPdfPath"]).expanduser().resolve() if agent_reading.get("overlayPdfPath") else p_list[0]
        _prepend_original_drawing_overlay(
            overlay_src,
            Path(pdf_rep),
            resp.get("results") or {},
            building_ir=ir,
            agent_reading=agent_reading,
        )
    if pdf_rep:
        from .crosscheck import run_three_stage_crosscheck

        res_d = resp.get("results") or {}
        cc_final = run_three_stage_crosscheck(
            ir,
            res_d.get("uvalue") or {},
            None,
            res_d.get("heating"),
            res_d.get("cooling"),
            res_d.get("plotPlan"),
            pdf_path=pdf_rep,
            params=params_use,
        )
        res_d["threeStageCrossCheck"] = cc_final
        if not cc_final["passed"]:
            resp.setdefault("diagnostics", []).append({
                "level": "warning",
                "code": "THREE_STAGE_CROSSCHECK",
                "message": "; ".join(cc_final["errors"]),
            })
    rep_json = work_dir / "sim_report.json"
    rep_json.write_text(json.dumps(resp, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "sourceFormat": "agent-vision",
        "inputFiles": [str(p) for p in p_list],
        "reportJson": str(rep_json),
        "pdfReport": pdf_rep,
        "results": resp.get("results") or {},
    }


def run_unified_drawing_pipeline(
    input_files: list[str | Path],
    params: dict[str, Any] | None = None,
    *,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Unified `.pdf` / `.jww` / `.jwc` / `agentReading` ingestion -> Proposal + Winter/Summer Sim + Vector PDF."""
    params_use = dict(params or {})
    if isinstance(params_use.get("agentReading"), dict):
        ar = params_use.pop("agentReading")
        return run_from_agent_reading(ar, pdf_paths=input_files, params=params_use, out_dir=out_dir)

    paths = [Path(p).expanduser().resolve() for p in input_files]
    if not paths:
        raise ValueError("input_files が空です")
    for p in paths:
        if not p.is_file():
            raise FileNotFoundError(f"入力図面が見つかりません: {p}")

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
        ir["fileName"] = _resolve_clean_project_title(ir.get("fileName"), ir, str(params_use.get("city") or "札幌"))
        # Default BAQOOL winter outdoor calibration temp (-5.0C), heat-source chamber (30.0C) & preliminary preview mode unless overridden
        params_use.setdefault("outdoorTempC", -5.0)
        params_use.setdefault("heatSourceTempC", 30.0)
        params_use.setdefault("preliminary", True)
        resp = run_plugin({
            "building": ir,
            "params": params_use,
            "iteration": 1,
            "sourceFile": str(pdf_only[0]),
        })
        pdf_rep = (resp.get("results") or {}).get("pdfReport")
        if pdf_rep and params_use.get("overlayOriginalPdf", True):
            _prepend_original_drawing_overlay(
                pdf_only[0],
                Path(pdf_rep),
                resp.get("results") or {},
                building_ir=ir,
            )
        if pdf_rep:
            from .crosscheck import run_three_stage_crosscheck

            res_d = resp.get("results") or {}
            cc_final = run_three_stage_crosscheck(
                ir,
                res_d.get("uvalue") or {},
                None,
                res_d.get("heating"),
                res_d.get("cooling"),
                res_d.get("plotPlan"),
                pdf_path=pdf_rep,
                params=params_use,
            )
            res_d["threeStageCrossCheck"] = cc_final
            if not cc_final["passed"]:
                resp.setdefault("diagnostics", []).append({
                    "level": "warning",
                    "code": "THREE_STAGE_CROSSCHECK",
                    "message": "; ".join(cc_final["errors"]),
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
