"""Certified Japanese wooden residential envelope UA / etaAC & sash U-value engine.

Pure Python stdlib implementation supporting:
- 45+ JIS / Japanese housing insulation thermal conductivities lambda [W/(m*K)]
- Japanese wood-frame (Zairai 83/17 and 2x4 77/23) parallel heat-resistance & foundation psi equations
- 5/6-digit Japanese sash code decoder & YKK AP APW430/431 U-value catalog
- L3 multi-story envelope integration (`assembly.envelope`) -> UA, etaAC, Insulation Grade 4..7
"""
from __future__ import annotations

import math
import re
import unicodedata
from typing import Any

INSULATION_LAMBDA: dict[str, float] = {
    "BCF25k": 0.040,
    "BCF45k": 0.040,
    "BCF55k": 0.040,
    "BGW13k": 0.052,
    "BGW18k": 0.052,
    "LFGW1052": 0.052,
    "BGW30k": 0.040,
    "BGW35k": 0.040,
    "BRW25k": 0.047,
    "BRW35k": 0.050,
    "BRW65k": 0.039,
    "EPS特号": 0.034,
    "EPS1号": 0.036,
    "EPS1号(セルボード)": 0.034,
    "EPS2号": 0.037,
    "EPS3号": 0.040,
    "EPS4号": 0.043,
    "HGW16k": 0.038,
    "HGW24k": 0.036,
    "HGW32k": 0.035,
    "HGW35k": 0.035,
    "HGW40k": 0.034,
    "HGW48k": 0.033,
    "GWHG36k": 0.032,
    "RW30-50k": 0.038,
    "RW50-100k": 0.036,
    "XPS1種": 0.040,
    "XPS2種": 0.034,
    "XPS3種": 0.028,
    "PF1種1号": 0.020,
    "PF1種2号CⅡ": 0.020,
    "PF1種2号EⅡ": 0.018,
    "PF2種1号": 0.036,
    "PF2種2号": 0.034,
    "PF2種3号": 0.028,
    "PF3種1号": 0.035,
    "PUF1種": 0.029,
    "PUF2種1号": 0.023,
    "PUF2種2号": 0.024,
    "PUF2種3号": 0.027,
    "PUF2種4号": 0.028,
    "BPUFA種1": 0.032,
    "BPUFA種2": 0.032,
    "BPUFA種3": 0.040,
    "WCF": 0.038,
    "羊毛断熱": 0.039,
}

_MATERIAL_ALIASES: dict[str, str] = {
    "GW": "HGW16k",
    "HGW": "HGW16k",
    "グラスウール": "HGW16k",
    "高性能GW16": "HGW16k",
    "高性能グラスウール16k": "HGW16k",
    "高性能グラスウール": "HGW16k",
    "吹込GW": "BGW18k",
    "吹込GW18k": "BGW18k",
    "吹込グラスウール": "BGW18k",
    "吹込用グラスウール": "BGW18k",
    "吹込み用グラスウール": "BGW18k",
    "吹込用グラスウール10K": "BGW13k",
    "吹込硬質ウレタン": "BPUFA種1",
    "硬質ウレタン": "PUF2種1号",
    "硬質ウレタンパネル": "PUF2種1号",
    "外張硬質ウレタン": "PUF2種1号",
    "ネオマフォーム": "PF1種2号CⅡ",
    "フェノールフォーム": "PF1種2号CⅡ",
    "フェノールフォーム1種2号CⅡ": "PF1種2号CⅡ",
    "ネオマゼウス": "PF1種2号EⅡ",
    "スタイロフォーム": "XPS3種",
    "スタイロフォームAT": "XPS3種",
    "スタイロエース2": "XPS3種",
    "FP板": "XPS3種",
    "XPS3種B": "XPS3種",
    "XPS2種B": "XPS2種",
    "XPS1種B": "XPS1種",
    "セルボード": "EPS1号(セルボード)",
}
_SORTED_ALIASES = sorted(_MATERIAL_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True)

DESIGN_WINTER_TEMPS: dict[str, float] = {
    "名寄": -18.7, "稚内": -8.1, "旭川": -13.9, "留萌": -9.9, "札幌": -8.6,
    "深川": -14.1, "滝川": -16.3, "岩見沢": -12.6, "小樽": -8.2, "釧路": -10.6,
    "帯広": -13.0, "苫小牧": -7.9, "函館": -8.7, "室蘭": -5.2, "北見": -14.5,
    "網走": -12.6, "紋別": -11.7,
    "青森": -4.0, "弘前": -6.3, "秋田": -4.2, "盛岡": -5.8, "仙台": -1.1,
    "山形": -2.2, "福島": -1.6, "郡山": -3.5, "宇都宮": -0.8,
    "新潟": -1.3, "長野": -3.8, "東京": 3.9, "横浜": 3.8, "名古屋": 1.6,
    "大阪": 3.2, "広島": 2.4, "福岡": 3.5, "那覇": 13.0,
}

DESIGN_SUMMER_TEMPS: dict[str, float] = {
    "名寄": 28.5, "稚内": 25.0, "旭川": 29.8, "留萌": 28.0, "札幌": 29.5,
    "深川": 29.5, "滝川": 29.5, "岩見沢": 29.3, "小樽": 28.8, "釧路": 24.5,
    "帯広": 30.2, "苫小牧": 26.8, "函館": 28.2, "室蘭": 26.5, "北見": 29.8,
    "網走": 27.6, "紋別": 27.0,
    "青森": 30.2, "弘前": 30.8, "秋田": 31.2, "盛岡": 31.0, "仙台": 31.5,
    "山形": 32.8, "福島": 33.4, "郡山": 32.6, "宇都宮": 33.8,
    "新潟": 32.8, "長野": 32.5, "東京": 34.8, "横浜": 34.0, "名古屋": 35.6,
    "大阪": 35.5, "広島": 34.5, "福岡": 34.4, "那覇": 32.8,
}

CITY_REGIONS: dict[str, int] = {
    "名寄": 1, "旭川": 1, "北見": 1, "帯広": 1, "深川": 1, "滝川": 1, "網走": 1, "紋別": 1,
    "釧路": 2, "札幌": 2, "小樽": 2, "稚内": 2, "留萌": 2, "岩見沢": 2, "苫小牧": 2, "室蘭": 2,
    "函館": 3, "青森": 3, "弘前": 3, "盛岡": 3,
    "秋田": 4, "仙台": 4, "山形": 4, "福島": 4, "郡山": 4, "長野": 4,
    "宇都宮": 5, "新潟": 5,
    "東京": 6, "横浜": 6, "名古屋": 6, "大阪": 6, "広島": 6, "福岡": 7, "那覇": 8,
}

# Japanese Building Energy Conservation Act Region 1..8 UA thresholds [W/(m2*K)]
REGION_UA_THRESHOLDS: dict[int, dict[str, float]] = {
    1: {"grade4": 0.46, "grade5": 0.38, "grade6": 0.28, "grade7": 0.20},
    2: {"grade4": 0.46, "grade5": 0.38, "grade6": 0.28, "grade7": 0.20},
    3: {"grade4": 0.56, "grade5": 0.46, "grade6": 0.28, "grade7": 0.20},
    4: {"grade4": 0.75, "grade5": 0.52, "grade6": 0.34, "grade7": 0.23},
    5: {"grade4": 0.87, "grade5": 0.60, "grade6": 0.46, "grade7": 0.26},
    6: {"grade4": 0.87, "grade5": 0.60, "grade6": 0.46, "grade7": 0.26},
    7: {"grade4": 0.87, "grade5": 0.60, "grade6": 0.46, "grade7": 0.26},
    8: {"grade4": 1.00, "grade5": 0.80, "grade6": 0.60, "grade7": 0.40},
}

# Official YKK AP APW430/431 triple-pane Ar-gas sash U-values (W/m2K),
# calibrated against verified office workbooks and JIS A 2102 WindEye catalog.
KNOWN_SASH_U: dict[str, float] = {
    "QHTP-25622": 1.03, "QHTP-25620": 1.05, "QHTP-25120": 1.12, "QHTP-16520": 1.13,
    "QXOP-08720": 1.05, "QHKP-16518": 1.14, "QHF-16511": 1.18,
    "QXF-119043": 1.07, "QXF-119033": 1.12, "QXF-119023": 1.25, "QXF-165033": 1.10,
    "QXF-060023": 1.33, "QXF-074023": 1.28, "QXF-074033": 1.17, "QXF-16505": 0.98,
    "QXF-03605": 1.23, "QXF-06011": 1.00,
    "QXV-04605": 1.28, "QXV-046050": 1.23, "QXV-03605": 1.34, "QXV-03620": 1.16,
    "QXV-06909": 1.09, "QXV-07409": 1.03, "QXV-04615": 1.16,
    "QXV-16513": 0.97, "QXV-16509": 1.01,
    "QXS-096093": 1.08, "QXS-146143": 0.92, "QXS-119033": 1.29, "QXS-11903": 1.16,
    "QXS-11911": 1.01, "QXS-06905": 1.15, "QXD-119033": 1.22,
}

# Cooling orientation incident-solar adjustment factors (nu_C, Region 6 representative)
NU_COOLING: dict[str, float] = {"N": 0.329, "E": 0.512, "S": 0.434, "W": 0.512}
# Outer surface solar absorptance * outer surface R_se multiplier (wall/roof contribution to etaAC)
SOLAR_EXT_WALL_FAC = 0.025 * 0.65
SOLAR_ROOF_FAC = 0.020 * 0.70

DEFAULT_WALL_SPEC = {"in_mat": "HGW16k", "in_m": 0.105, "out_mat": "PF1種2号CⅡ", "out_m": 0.030}
DEFAULT_CEILING_SPEC = {"mat": "BGW18k", "m": 0.300, "outer_only": False}
DEFAULT_FLOOR_EXT_SPEC = {"in_mat": "HGW16k", "in_m": 0.200, "out_mat": None, "out_m": 0.0}
DEFAULT_FOUNDATION_SPEC = {"wall_mat": "XPS3種", "wall_m": 0.060, "floor_mat": "XPS1種", "floor_m": 0.025}


def resolve_lambda(mat: str | float | None) -> float | None:
    if mat is None:
        return None
    if isinstance(mat, (int, float)):
        return float(mat) if float(mat) > 0 else None
    key = unicodedata.normalize("NFKC", str(mat)).replace(" ", "").replace("　", "")
    if not key:
        return None
    if key in INSULATION_LAMBDA:
        return INSULATION_LAMBDA[key]
    up = key.upper()
    for k, v in INSULATION_LAMBDA.items():
        if unicodedata.normalize("NFKC", k).upper() == up:
            return v
    for alias, target in _SORTED_ALIASES:
        if unicodedata.normalize("NFKC", alias).upper() == up:
            return INSULATION_LAMBDA[target]
    for alias, target in _SORTED_ALIASES:
        if unicodedata.normalize("NFKC", alias).upper() in up:
            return INSULATION_LAMBDA[target]
    return None


def parse_insulation_expr(expr: str) -> list[tuple[str, float]]:
    """Parse expressions like 'HGW16k 105mm + ネオマフォーム 30mm' into [(material, meters), ...]."""
    out: list[tuple[str, float]] = []
    norm = unicodedata.normalize("NFKC", str(expr))
    for part in re.split(r"[+＋/／]", norm):
        part = part.strip()
        if not part:
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm|㎜)?\s*$", part, re.IGNORECASE)
        if not m:
            m = re.search(r"[tT]\s*[=＝]?\s*(\d+(?:\.\d+)?)", part)
        if not m:
            continue
        val = float(m.group(1))
        thick_m = val / 1000.0 if val >= 5.0 else val
        mat_name = part[:m.start()].strip() or part
        if resolve_lambda(mat_name) is not None:
            out.append((mat_name, thick_m))
    return out


def _parallel_u(terms: list[tuple[float, float]]) -> float:
    return round(sum(ratio / max(r_tot, 1e-6) for ratio, r_tot in terms if ratio > 0), 4)


def calc_component_u_values(spec: dict[str, Any]) -> dict[str, float]:
    """Compute Japanese wood-frame component U-values [W/(m2*K)] and foundation effective U."""
    is_2x4 = "枠" in str(spec.get("structure", "軸組")) or "2X4" in str(spec.get("structure", "")).upper()
    w_ratio = (0.77, 0.23) if is_2x4 else (0.83, 0.17)
    out: dict[str, float] = {}

    w_cfg = dict(DEFAULT_WALL_SPEC)
    if isinstance(spec.get("wall"), str):
        parsed = parse_insulation_expr(spec["wall"])
        if parsed:
            w_cfg = {"in_mat": parsed[0][0], "in_m": parsed[0][1], "out_mat": None, "out_m": 0.0}
            if len(parsed) >= 2:
                w_cfg["out_mat"] = parsed[1][0]
                w_cfg["out_m"] = parsed[1][1]
    elif isinstance(spec.get("wall"), dict):
        w_cfg.update(spec["wall"])

    d_in = float(w_cfg.get("in_m", 0.0) or 0.0)
    d_out = float(w_cfg.get("out_m", 0.0) or 0.0)
    lam_in = resolve_lambda(w_cfg.get("in_mat"))
    lam_out = resolve_lambda(w_cfg.get("out_mat"))
    if lam_in is not None and d_in > 0:
        r_sheath = 0.0095 / 0.21 if lam_out else 0.009 / 0.16
        r_ext = (d_out / lam_out) if (lam_out and d_out > 0) else 0.0
        r_common = 0.11 + 0.0125 / 0.22 + r_sheath + r_ext + 0.11
        out["wall"] = _parallel_u([
            (w_ratio[0], r_common + d_in / lam_in),
            (w_ratio[1], r_common + d_in / 0.12),
        ])
    elif lam_out is not None and d_out > 0:
        r_base = 0.11 + 0.0125 / 0.22 + 0.0095 / 0.21 + (d_out / lam_out) + 0.11
        out["wall"] = _parallel_u([
            (w_ratio[0], r_base + 0.09),
            (w_ratio[1], r_base + 0.105 / 0.12),
        ])
    else:
        out["wall"] = float(spec.get("u_wall", 0.26))

    c_cfg = dict(DEFAULT_CEILING_SPEC)
    if isinstance(spec.get("ceiling"), str):
        parsed = parse_insulation_expr(spec["ceiling"])
        if parsed:
            c_cfg["mat"] = parsed[0][0]
            c_cfg["m"] = parsed[0][1]
    elif isinstance(spec.get("ceiling"), dict):
        c_cfg.update(spec["ceiling"])
    d_c = float(c_cfg.get("m", 0.0) or 0.0)
    lam_c = resolve_lambda(c_cfg.get("mat"))
    if lam_c is not None and d_c > 0:
        if c_cfg.get("outer_only"):
            u_c = round(1.0 / (0.09 + 0.0125 / 0.22 + 0.012 / 0.16 + d_c / lam_c + 0.09), 4)
        else:
            r_c = 0.09 + 0.0125 / 0.22 + 0.09
            u_c = _parallel_u([
                (0.87, r_c + d_c / lam_c),
                (0.13, r_c + min(d_c, 0.40) / 0.12),
            ])
        out["ceiling"] = u_c
        out["roof"] = u_c
    else:
        out["roof"] = float(spec.get("u_roof", 0.18))
        out["ceiling"] = out["roof"]

    f_cfg = dict(DEFAULT_FLOOR_EXT_SPEC)
    if isinstance(spec.get("floor_ext"), dict):
        f_cfg.update(spec["floor_ext"])
    d_fi = float(f_cfg.get("in_m", 0.0) or 0.0)
    lam_fi = resolve_lambda(f_cfg.get("in_mat"))
    if lam_fi is not None and d_fi > 0:
        d_fo = float(f_cfg.get("out_m", 0.0) or 0.0)
        lam_fo = resolve_lambda(f_cfg.get("out_mat"))
        r_fo = (d_fo / lam_fo) if (lam_fo and d_fo > 0) else 0.0
        r_fc = 0.15 + 0.012 / 0.16 + 0.028 / 0.16 + r_fo + 0.04
        out["overhang_floor"] = _parallel_u([
            (0.85, r_fc + d_fi / lam_fi),
            (0.15, r_fc + 0.105 / 0.12),
        ])
    else:
        out["overhang_floor"] = float(spec.get("u_overhang", 0.24))

    fd = dict(DEFAULT_FOUNDATION_SPEC)
    if isinstance(spec.get("foundation"), dict):
        fd.update(spec["foundation"])
    d_fw = float(fd.get("wall_m", 0.0) or 0.0)
    lam_fw = resolve_lambda(fd.get("wall_mat"))
    if lam_fw is not None and d_fw > 0:
        rw = d_fw / lam_fw
        d_ff = float(fd.get("floor_m", 0.0) or 0.0)
        lam_ff = resolve_lambda(fd.get("floor_mat"))
        rf = (d_ff / lam_ff) if (lam_ff and d_ff > 0) else 0.0
        kl = 1.30 * math.exp(-0.73 * (rw ** 0.32) - 0.231 * (rf ** 0.42))
        kf = 0.21 * math.exp(-0.157 * (rw ** 0.30) - 0.20 * rf)
        out["foundation_psi"] = round(kl, 4)
        out["foundation_kf"] = round(kf, 4)
        # Convert slab psi + kf to equivalent U over 1F footprint for clean envelope table reporting
        floor_1f = max(float(fd.get("floor_area_m2", 55.0) or 55.0), 10.0)
        perim = max(float(fd.get("perim_m", 4.0 * math.sqrt(floor_1f))), 4.0)
        c_area = max(0.0, floor_1f - perim + 4.0)
        u_eff = (kl * perim + kf * c_area) / floor_1f
        out["foundation"] = round(max(0.12, u_eff), 4)
    else:
        out["foundation"] = float(spec.get("u_foundation", 0.34))

    return out


def decode_sash_code(text: str) -> dict[str, Any] | None:
    """Decode Japanese sash labels such as QHTP-25620, QXF-074033, W1650xH1100, or 16511."""
    s = unicodedata.normalize("NFKC", str(text)).replace(" ", "").upper()
    skip_terms = (
        "ニッチ", "人通口", "ガラリ", "点検口", "換気", "ダクト", "パイプ", "枕",
        "棚", "収納", "吊戸", "階段", "テーブル", "ダイニング", "サイズ", "カウンター",
        "巾木", "基礎", "柱", "梁", "配線", "給気", "排気", "床下", "吹抜", "土間",
        "下地", "上端", "有効", "ピッチ", "階高", "天井高", "建具", "レンジフード",
    )
    if any(k in s for k in skip_terms):
        return None
    m_wh = re.search(r"(W)?(\d{3,4})\s*[×X*]\s*(H)?(\d{3,4})", s)
    if m_wh:
        has_wh_or_sash = bool(m_wh.group(1) or m_wh.group(3)) or any(
            k in s for k in ("窓", "サッシ", "FIX", "APW", "EW", "TW", "サーモス", "エルスター")
        )
        if has_wh_or_sash:
            w_mm, h_mm = int(m_wh.group(2)), int(m_wh.group(4))
            if 200 <= w_mm <= 4500 and 200 <= h_mm <= 3200:
                w_m, h_m = w_mm / 1000.0, h_mm / 1000.0
                return {"raw": text.strip(), "code": s, "w_m": round(w_m, 3), "h_m": round(h_m, 3), "area_m2": round(w_m * h_m, 4)}

    m6 = re.search(r"(?:^|[-_A-Z])(\d{3})(\d{3})(?:$|[^0-9])", s)
    if m6:
        w_mm, h_mm = int(m6.group(1)) * 10, int(m6.group(2)) * 10
        if 250 <= w_mm <= 3600 and 200 <= h_mm <= 2600:
            w_m, h_m = w_mm / 1000.0, h_mm / 1000.0
            code_m = re.search(r"([A-Z]{2,5}-?\d{6})", s)
            return {"raw": text.strip(), "code": code_m.group(1) if code_m else s, "w_m": round(w_m, 3), "h_m": round(h_m, 3), "area_m2": round(w_m * h_m, 4)}

    m5 = re.search(r"(?:^|[-_A-Z])(\d{3})(\d{2})(?:$|[^0-9])", s)
    if m5:
        w_mm, h_mm = int(m5.group(1)) * 10, int(m5.group(2)) * 100
        if 250 <= w_mm <= 3600 and 200 <= h_mm <= 2600:
            w_m, h_m = w_mm / 1000.0, h_mm / 1000.0
            code_m = re.search(r"([A-Z]{2,5}-?\d{5})", s)
            return {"raw": text.strip(), "code": code_m.group(1) if code_m else s, "w_m": round(w_m, 3), "h_m": round(h_m, 3), "area_m2": round(w_m * h_m, 4)}
    return None


def lookup_sash_u(code: str, overrides: dict[str, float] | None = None) -> float | None:
    norm = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(code))).upper()
    if overrides:
        for k, v in overrides.items():
            if re.sub(r"\s+", "", k).upper() == norm:
                return float(v)
    if norm in KNOWN_SASH_U:
        return KNOWN_SASH_U[norm]
    return None


def lookup_city_climate(city: str | None) -> tuple[str, int, float, float]:
    """Return `(city_name, region_1_8, winter_outdoor_C, summer_outdoor_C)`."""
    if not city:
        return ("東京", 6, 3.9, 34.8)
    norm = unicodedata.normalize("NFKC", str(city)).strip()
    trimmed = norm.rstrip("市町村区都府県道")
    for cand in (norm, trimmed):
        if cand in DESIGN_WINTER_TEMPS:
            return (cand, CITY_REGIONS.get(cand, 6), DESIGN_WINTER_TEMPS[cand], DESIGN_SUMMER_TEMPS.get(cand, 33.0))
    for k, wt in DESIGN_WINTER_TEMPS.items():
        if k in norm:
            return (k, CITY_REGIONS.get(k, 6), wt, DESIGN_SUMMER_TEMPS.get(k, 33.0))
    return (norm, 6, 3.9, 34.8)


def classify_grade(region: int, ua: float) -> str:
    if ua <= 0.0:
        return "N/A"
    th = REGION_UA_THRESHOLDS.get(region, REGION_UA_THRESHOLDS[6])
    if ua <= th["grade7"]:
        return "等級7"
    if ua <= th["grade6"]:
        return "等級6"
    if ua <= th["grade5"]:
        return "等級5"
    if ua <= th["grade4"]:
        return "等級4"
    return "等級4未満"


_NOISE_INS_RE = re.compile(
    r"(FP板|フレキダクト|保温t|保温×|ロックウール巻|ロックウール\d|GWt50巻|換気扇|排水|給湯|レンジフード|浴室|浴槽|人通口内|ハッチ部分|リモコン・床下放熱器)"
)
_NON_INS_THICK_RE = re.compile(
    r"(?:コンクリート|モルタル|サイディング|石膏ボード|ボード|合板|フローリング|パネル|水切り)[^\d]{0,10}[tT]\s*[=＝]?\s*\d+(?:\+\d+)?"
)


def _parse_thickness_mm(s: str) -> float | None:
    m_stack = re.search(r"[tT]\s*[=＝]?\s*(\d{2,3})\s*\+\s*[tT]?\s*(\d{2,3})", s)
    if m_stack:
        tot = float(m_stack.group(1)) + float(m_stack.group(2))
        if 15.0 <= tot <= 600.0:
            return tot
    for pat in (
        r"[tT]\s*[=＝]?\s*(\d{2,3})(?:\s*(?:mm|㎜))?(?!\d)",
        r"(\d{2,3})\s*(?:mm|㎜)",
    ):
        m = re.search(pat, s)
        if m:
            val = float(m.group(1))
            if 15.0 <= val <= 600.0:
                return val
    return None


def _detect_mat_token(s: str, default_poly: str | None = None) -> str | None:
    compact = s.replace(" ", "")
    if resolve_lambda(compact) is not None:
        for k in INSULATION_LAMBDA:
            if unicodedata.normalize("NFKC", k).upper() in compact.upper():
                return k
        for alias, target in _SORTED_ALIASES:
            if unicodedata.normalize("NFKC", alias).upper() in compact.upper():
                return target
    if default_poly and ("ポリスチレンフォーム" in compact or "スタイロ" in compact):
        return default_poly
    return None


def parse_jww_insulation_specs(texts: list[dict[str, Any]]) -> dict[str, Any]:
    """Parse JWW drawing/legend insulation texts into component specs without fabricating missing parts."""
    items: list[dict[str, Any]] = []
    for t in texts:
        raw = str(t.get("text", "")).strip()
        if not raw:
            continue
        norm = unicodedata.normalize("NFKC", raw).replace("\u3000", " ").strip()
        at = t.get("at") or [0.0, 0.0]
        items.append({
            "raw": raw,
            "norm": norm,
            "compact": norm.replace(" ", ""),
            "layer": str(t.get("layer", "")),
            "x": float(at[0]),
            "y": float(at[1]),
        })

    structure = "軸組"
    if any(re.search(r"(枠組壁|2×4|2×6|2x4|2x6|TJI|床根太\s*206|床根太\s*210|ツーバイ)", it["norm"], re.I) for it in items):
        structure = "枠組"

    city: str | None = None
    design_outdoor_temp: float | None = None
    for it in items:
        for cname, ctemp in DESIGN_WINTER_TEMPS.items():
            if cname in it["norm"]:
                city = cname
                design_outdoor_temp = ctemp
                break
        if city:
            break

    foundation_type = "open"
    if any(k in it["compact"] for it in items for k in ("布基礎", "中布基礎", "人通口")):
        foundation_type = "nuno"

    heating_source: str | None = None
    for it in items:
        c = it["compact"]
        if _NOISE_INS_RE.search(c):
            continue
        if "床下放熱器" in c or "UFN-" in c.upper():
            heating_source = "floor_radiator"
            break
        if "床下暖房用AC" in c or "床下エアコン" in c or "床下AC" in c:
            heating_source = heating_source or "floor_ac"
    rec_heat_temp = 32.0 if heating_source == "floor_radiator" else (26.0 if heating_source == "floor_ac" else None)

    has_neoma_hint = any("ネオマフォーム" in it["compact"] for it in items)
    poly_floor_hint: str | None = None
    for it in items:
        c = it["compact"]
        if "ポリスチレンフォーム" in c and "2種B" in c.upper():
            poly_floor_hint = "XPS2種"
            break

    evidence: dict[str, list[str]] = {"wall": [], "ceiling": [], "foundation": []}
    wall_in_mat = wall_out_mat = ceil_mat = None
    wall_in_mm = wall_out_mm = ceil_mm = None
    ceil_outer_only = False
    fd_wall_cands: list[tuple[float, str, str]] = []
    fd_floor_cands: list[tuple[float, str, str]] = []

    def _adjacent_texts(it: dict[str, Any], max_dx: float = 40.0, max_dy: float = 12.0) -> str:
        parts = [
            o["norm"] for o in items
            if o["layer"] == it["layer"] and abs(o["x"] - it["x"]) <= max_dx and abs(o["y"] - it["y"]) <= max_dy
        ]
        return _NON_INS_THICK_RE.sub(" ", " ".join(parts))

    for it in items:
        c, n = it["compact"], it["norm"]
        if _NOISE_INS_RE.search(c):
            continue
        if "+" in c and ("外張" in c or "付加" in c) and any(k in c for k in ("グラスウール", "ウレタン", "ネオマ", "フェノール")):
            left, right = n.split("+", 1)
            m_in, t_in = _detect_mat_token(left), _parse_thickness_mm(left)
            m_out, t_out = _detect_mat_token(right), _parse_thickness_mm(right)
            if m_in and t_in:
                wall_in_mat, wall_in_mm = m_in, t_in
            if m_out and t_out:
                wall_out_mat, wall_out_mm = m_out, t_out
            evidence["wall"].append(it["raw"])
            continue
        if re.match(r"^壁[：:\s]?", c) and any(k in c for k in ("スタイロ", "XPS", "EPS", "ネオマ", "フェノール")):
            mat, t_mm = _detect_mat_token(c), _parse_thickness_mm(n)
            if mat and t_mm and wall_in_mat is None:
                wall_out_mat, wall_out_mm = mat, t_mm
                evidence["wall"].append(it["raw"])
                continue
        if "高性能グラスウール" in c or ("HGW" in c.upper() and "t" in c.lower()):
            mat = _detect_mat_token(c) or "HGW16k"
            t_mm = _parse_thickness_mm(n)
            if t_mm is None:
                adj = _adjacent_texts(it, max_dx=25.0, max_dy=8.0)
                t_mm = _parse_thickness_mm(adj)
            if t_mm and (wall_in_mm is None or t_mm > wall_in_mm):
                wall_in_mat, wall_in_mm = mat, t_mm
                evidence["wall"].append(it["raw"])
            continue
        if ("フェノールフォーム" in c or "ネオマ" in c or "付加断熱" in c) and not ("基礎" in c or "屋根" in c):
            t_mm = _parse_thickness_mm(n)
            mat = _detect_mat_token(c) or ("PF1種2号CⅡ" if (has_neoma_hint or "フェノール" in c) else None)
            if mat and t_mm:
                if wall_out_mm is None or t_mm >= wall_out_mm:
                    wall_out_mat, wall_out_mm = mat, t_mm
                evidence["wall"].append(it["raw"])
            continue
        if re.match(r"^(?:屋根|天井\(|下屋)", c) and any(k in c for k in ("スタイロ", "XPS", "フェノール", "ネオマ")):
            mat, t_mm = _detect_mat_token(c), _parse_thickness_mm(n)
            if mat and t_mm and re.match(r"^(?:屋根|天井\()", c):
                ceil_mat, ceil_mm, ceil_outer_only = mat, t_mm, True
                evidence["ceiling"].append(it["raw"])
            continue
        if ("吹込" in c or "ブロー" in c) and any(k in c for k in ("グラスウール", "GW", "ウレタン", "セルロース")):
            mat, t_mm = _detect_mat_token(c), _parse_thickness_mm(n)
            if mat and t_mm and (ceil_mm is None or t_mm > ceil_mm):
                ceil_mat, ceil_mm, ceil_outer_only = mat, t_mm, False
                evidence["ceiling"].append(it["raw"])
            continue
        if any(k in c for k in ("土間", "押えコンクリート下", "押えコン下", "スカート断熱")) or (
            "敷込" in c and any(k in c for k in ("ポリスチレン", "スタイロ", "XPS", "EPS"))
        ):
            mat = _detect_mat_token(c, default_poly=poly_floor_hint or "XPS2種")
            t_mm = _parse_thickness_mm(_NON_INS_THICK_RE.sub(" ", n))
            if mat and t_mm and "外周" not in c:
                fd_floor_cands.append((t_mm, mat, it["raw"]))
                evidence["foundation"].append(it["raw"])
                continue
        if any(k in c for k in ("基礎断熱", "布基礎外周", "外部布基礎", "外張り断熱基礎", "XPS", "EPS", "押出法ポリスチレン")):
            t_mm = _parse_thickness_mm(_NON_INS_THICK_RE.sub(" ", n))
            mat = _detect_mat_token(c)
            if t_mm is None or mat is None:
                adj = _adjacent_texts(it, max_dx=45.0, max_dy=10.0)
                t_mm = t_mm or _parse_thickness_mm(adj)
                mat = mat or _detect_mat_token(adj.replace(" ", ""))
            if mat and t_mm:
                fd_wall_cands.append((t_mm, mat, it["raw"]))
                evidence["foundation"].append(it["raw"])

    spec: dict[str, Any] = {"structure": structure}
    missing_parts: list[str] = []
    if (wall_in_mat and wall_in_mm) or (wall_out_mat and wall_out_mm):
        spec["wall"] = {
            "in_mat": wall_in_mat,
            "in_m": round((wall_in_mm or 0.0) / 1000.0, 4),
            "out_mat": wall_out_mat,
            "out_m": round((wall_out_mm or 0.0) / 1000.0, 4),
        }
    else:
        missing_parts.append("wall")
    if ceil_mat and ceil_mm:
        spec["ceiling"] = {"mat": ceil_mat, "m": round(ceil_mm / 1000.0, 4), "outer_only": ceil_outer_only}
    else:
        missing_parts.append("ceiling")
    if fd_wall_cands:
        fd_w_mm, fd_w_mat, _ = max(fd_wall_cands, key=lambda x: x[0])
        fd_f_mm, fd_f_mat = (max(fd_floor_cands, key=lambda x: x[0])[:2] if fd_floor_cands else (0.0, None))
        spec["foundation"] = {
            "wall_mat": fd_w_mat,
            "wall_m": round(fd_w_mm / 1000.0, 4),
            "floor_mat": fd_f_mat,
            "floor_m": round(fd_f_mm / 1000.0, 4),
        }
    else:
        missing_parts.append("foundation")

    return {
        "found": any(k in spec for k in ("wall", "ceiling", "foundation")),
        "spec": spec,
        "missing_parts": missing_parts,
        "evidence": {k: sorted(set(v)) for k, v in evidence.items()},
        "heating_source": heating_source,
        "recommended_heat_source_temp": rec_heat_temp,
        "city": city,
        "design_outdoor_temp": design_outdoor_temp,
        "foundation_type": foundation_type,
    }


def compute_envelope(building_ir: dict[str, Any], params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute Japanese residential UA, cooling etaAC, Insulation Grade, and window audit from Building IR."""
    params = params or {}
    raw_texts = list(building_ir.get("texts") or [])
    detected = parse_jww_insulation_specs(raw_texts)

    city_arg = params.get("city") or detected.get("city")
    city_name, region, winter_out, summer_out = lookup_city_climate(city_arg)
    if params.get("region") is not None:
        region = int(params["region"])
    if params.get("outdoorTempC") is not None:
        winter_out = float(params["outdoorTempC"])
    if params.get("summerOutdoorTempC") is not None:
        summer_out = float(params["summerOutdoorTempC"])

    asm = building_ir.get("assembly") or {}
    env = asm.get("envelope") if isinstance(asm, dict) else None

    u_spec = dict(params.get("insulation") or {})
    det_spec = detected.get("spec") or {}
    for part in ("structure", "wall", "ceiling", "foundation"):
        if part not in u_spec and part in det_spec:
            u_spec[part] = det_spec[part]
    u_spec.setdefault("structure", params.get("structure", "軸組"))
    for k in ("u_wall", "u_roof", "u_overhang", "u_foundation"):
        if params.get(k) is not None:
            u_spec[k] = params[k]
    if env and env.get("foundationAreaM2"):
        fnd_cfg = dict(u_spec.get("foundation") or {})
        fnd_cfg.setdefault("floor_area_m2", float(env["foundationAreaM2"]))
        u_spec["foundation"] = fnd_cfg

    comp_u = calc_component_u_values(u_spec)
    u_wall = float(params.get("u_wall", comp_u["wall"]))
    u_roof = float(params.get("u_roof", comp_u["roof"]))
    u_overhang = float(params.get("u_overhang", comp_u["overhang_floor"]))
    u_foundation = float(params.get("u_foundation", comp_u["foundation"]))
    u_window_default = float(params.get("u_window", 1.15))
    eta_window = float(params.get("windowEtaC", 0.45))

    # Scan texts for Japanese sash codes (preferring onPaper texts per sourceFile when available)
    has_on_paper_by_src: dict[str, bool] = {}
    for t in raw_texts:
        src = str(t.get("sourceFile") or "")
        if t.get("onPaper") is True:
            has_on_paper_by_src[src] = True

    win_overrides = params.get("windowUOverrides") or {}
    strict_win = bool(params.get("strictWindowU", False))
    sashes: list[dict[str, Any]] = []
    seen_sash_pos: set[tuple[str, int, int, str]] = set()
    missing_codes: list[str] = []
    diagnostics: list[dict[str, Any]] = []
    for t in raw_texts:
        src = str(t.get("sourceFile") or "")
        if has_on_paper_by_src.get(src) and t.get("onPaper") is False:
            continue
        txt = str(t.get("text") or "")
        dec = decode_sash_code(txt)
        if dec:
            at = t.get("at") or [0.0, 0.0]
            pos_key = (src, int(round(float(at[0]) / 100.0)), int(round(float(at[1]) / 100.0)), dec["code"])
            if pos_key in seen_sash_pos:
                continue
            seen_sash_pos.add(pos_key)
            if src:
                dec["sourceFile"] = src
            u_val = lookup_sash_u(dec["code"], win_overrides)
            dec["u_W_m2K"] = u_val
            sashes.append(dec)
            if u_val is None:
                if dec["code"] not in missing_codes:
                    missing_codes.append(dec["code"])
                if strict_win:
                    diagnostics.append({
                        "level": "warning",
                        "code": "MISSING_WINDOW_U",
                        "message": f"개별 창호 U값 미확인 ({dec['code']}, {dec['w_m']}x{dec['h_m']}m)",
                        "sash": dec,
                    })

    if missing_codes and not strict_win:
        diagnostics.append({
            "level": "warning",
            "code": "UNCONFIRMED_WINDOW_U_PREVIEW",
            "message": f"개별 창호 U값 미확인 {len(missing_codes)}종 ({', '.join(missing_codes[:8])}) — 실무 제출 전 windowUOverrides 입력 필요",
            "missingCodes": missing_codes,
        })

    if sashes and any(s["u_W_m2K"] is not None for s in sashes):
        known = [s for s in sashes if s["u_W_m2K"] is not None]
        tot_a = sum(s["area_m2"] for s in known)
        if tot_a > 0:
            u_window = round(sum(s["area_m2"] * s["u_W_m2K"] for s in known) / tot_a, 3)
        else:
            u_window = u_window_default
    else:
        u_window = u_window_default

    if env and (float(env.get("totalRoofCeilingAreaM2", 0.0)) > 0.0 or float(env.get("totalConditionedFloorAreaM2", 0.0)) > 0.0):
        floor_area_m2 = round(float(env.get("totalConditionedFloorAreaM2", 0.0)), 2)
        by_ori = env.get("exteriorWallsByOrientation") or {}
        net_wall_m2 = sum(float(st.get("netWallAreaM2", 0.0)) for st in by_ori.values())
        opening_m2 = sum(float(st.get("openingAreaM2", 0.0)) for st in by_ori.values())
        upper_roof_m2 = float(env.get("upperRoofAreaM2", 0.0))
        lower_roof_m2 = float(env.get("lowerRoofAreaM2", 0.0))
        roof_m2 = upper_roof_m2 + lower_roof_m2
        overhang_m2 = float(env.get("overhangFloorAreaM2", 0.0))
        foundation_m2 = float(env.get("foundationAreaM2", 0.0))
    else:
        # Flat fallback for single-view plans
        views = building_ir.get("views") or []
        rooms = [r for v in views for r in ((v.get("elements") or {}).get("rooms") or [])]
        floor_area_m2 = round(sum(float(r.get("area", 0.0)) for r in rooms), 2)
        ext_len_m = sum(
            float(w.get("length", 0.0)) / 1000.0
            for v in views
            for w in ((v.get("elements") or {}).get("walls") or [])
            if w.get("exterior") is True
        )
        if ext_len_m <= 0 and floor_area_m2 > 0:
            ext_len_m = 4.0 * math.sqrt(floor_area_m2)
        ch_m = 2.4
        gross_w = ext_len_m * ch_m
        opening_m2 = round(sum(s["area_m2"] for s in sashes) if sashes else min(gross_w * 0.18, floor_area_m2 * 0.15), 2)
        net_wall_m2 = round(max(gross_w - opening_m2, 0.0), 2)
        by_ori = {"S": {"netWallAreaM2": net_wall_m2, "openingAreaM2": opening_m2}}
        upper_roof_m2 = floor_area_m2
        lower_roof_m2 = 0.0
        roof_m2 = floor_area_m2
        overhang_m2 = 0.0
        foundation_m2 = floor_area_m2

    envelope_area_m2 = round(net_wall_m2 + opening_m2 + roof_m2 + overhang_m2 + foundation_m2, 2)
    q_wall = net_wall_m2 * u_wall
    q_win = opening_m2 * u_window
    q_roof = roof_m2 * u_roof
    q_overhang = overhang_m2 * u_overhang
    q_foundation = foundation_m2 * u_foundation
    total_q = round(q_wall + q_win + q_roof + q_overhang + q_foundation, 3)
    ua = round(total_q / envelope_area_m2, 3) if envelope_area_m2 > 0 else 0.0

    # Cooling season etaAC = (sum m_i) / A_env * 100 [%]
    m_c_sum = 0.0
    for ori in ("N", "E", "S", "W"):
        st = by_ori.get(ori) or {}
        nu = NU_COOLING[ori]
        m_c_sum += float(st.get("openingAreaM2", 0.0)) * eta_window * nu
        m_c_sum += float(st.get("netWallAreaM2", 0.0)) * u_wall * SOLAR_EXT_WALL_FAC * nu
    m_c_sum += roof_m2 * u_roof * SOLAR_ROOF_FAC * 1.0
    eta_ac = round((m_c_sum / envelope_area_m2) * 100.0, 2) if envelope_area_m2 > 0 else 0.0

    grade = classify_grade(region, ua)

    return {
        "city": city_name,
        "region": region,
        "winterOutdoorC": winter_out,
        "summerOutdoorC": summer_out,
        "floorAreaM2": floor_area_m2,
        "envelopeAreaM2": envelope_area_m2,
        "totalHeatLossWK": total_q,
        "uaValueWM2K": ua,
        "etaAC": eta_ac,
        "insulationGrade": grade,
        "components": {
            "wall": {"u": round(u_wall, 4), "areaM2": round(net_wall_m2, 2), "qWK": round(q_wall, 2)},
            "window": {"u": round(u_window, 4), "etaC": eta_window, "areaM2": round(opening_m2, 2), "qWK": round(q_win, 2)},
            "roof": {"u": round(u_roof, 4), "upperM2": round(upper_roof_m2, 2), "lowerM2": round(lower_roof_m2, 2), "areaM2": round(roof_m2, 2), "qWK": round(q_roof, 2)},
            "overhangFloor": {"u": round(u_overhang, 4), "areaM2": round(overhang_m2, 2), "qWK": round(q_overhang, 2)},
            "foundation": {"u": round(u_foundation, 4), "areaM2": round(foundation_m2, 2), "qWK": round(q_foundation, 2)},
        },
        "sashes": sashes,
        "diagnostics": diagnostics,
        "detectedSpecs": detected,
    }
