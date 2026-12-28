"""Certified Japanese wooden residential envelope UA / etaAC & sash U-value engine.

Pure Python stdlib implementation supporting:
- 45+ JIS / Japanese housing insulation thermal conductivities lambda [W/(m*K)]
- Japanese wood-frame (Zairai 83/17 and 2x4 77/23) parallel heat-resistance & foundation psi equations
- 5/6-digit Japanese sash code decoder & YKK AP APW430/431 U-value catalog
- L3 multi-story envelope integration (`assembly.envelope`) -> UA, etaAC, Insulation Grade 4..7
"""
from __future__ import annotations

import csv
import json
import math
import re
import unicodedata
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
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
    "押出法ポリスチレンフォーム断熱材(3種": "XPS3種",
    "押出法ポリスチレンフォーム3種": "XPS3種",
    "3種BA": "XPS3種",
    "2種BA": "XPS2種",
    "押出法ポリスチレンフォーム": "XPS3種",
    "セルボード": "EPS1号(セルボード)",
}
_SORTED_ALIASES = sorted(_MATERIAL_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True)

DESIGN_WINTER_TEMPS: dict[str, float] = {
    "名寄": -18.7, "稚内": -8.1, "旭川": -13.9, "留萌": -9.9, "札幌": -8.6,
    "北広島": -9.6, "江別": -10.2, "恵庭": -9.8, "千歳": -10.5, "石狩": -8.8, "当別": -10.8,
    "深川": -14.1, "滝川": -16.3, "岩見沢": -12.6, "小樽": -8.2, "釧路": -10.6,
    "帯広": -13.0, "苫小牧": -7.9, "函館": -8.7, "室蘭": -5.2, "北見": -14.5,
    "網走": -12.6, "紋別": -11.7,
    "青森": -4.0, "弘前": -6.3, "秋田": -4.2, "盛岡": -5.8, "仙台": -1.1,
    "山形": -2.2, "福島": -1.6, "郡山": -3.5, "宇都宮": -0.8,
    "新潟": -1.3, "長野": -3.8, "松本": -5.5, "塩尻": -6.0, "東京": 3.9, "横浜": 3.8, "名古屋": 1.6,
    "大阪": 3.2, "広島": 2.4, "福岡": 3.5, "那覇": 13.0,
}

# JMA (気象庁 1991-2020年平年値) August mean daily maximum temperatures (札幌 26.5℃ baseline)
DESIGN_SUMMER_TEMPS: dict[str, float] = {
    "名寄": 25.8, "稚内": 22.3, "旭川": 26.6, "留萌": 24.9, "札幌": 26.5,
    "北広島": 25.9, "江別": 26.3, "恵庭": 25.9, "千歳": 25.3, "石狩": 25.8, "当別": 26.1,
    "深川": 26.4, "滝川": 26.5, "岩見沢": 26.4, "小樽": 25.6, "釧路": 21.5,
    "帯広": 25.4, "苫小牧": 23.4, "函館": 25.9, "室蘭": 23.7, "北見": 25.4,
    "網走": 24.1, "紋別": 23.8,
    "青森": 27.8, "弘前": 28.9, "秋田": 28.5, "盛岡": 28.4, "仙台": 28.2,
    "山形": 30.6, "福島": 30.8, "郡山": 29.8, "宇都宮": 31.0,
    "新潟": 30.5, "長野": 31.0, "松本": 30.7, "塩尻": 29.8, "東京": 31.3, "横浜": 31.0, "名古屋": 33.2,
    "大阪": 33.7, "広島": 32.8, "福岡": 32.5, "那覇": 31.8,
}

CITY_REGIONS: dict[str, int] = {
    "名寄": 1, "旭川": 1, "北見": 1, "帯広": 1, "深川": 1, "滝川": 1, "網走": 1, "紋別": 1,
    "釧路": 2, "札幌": 2, "北広島": 2, "江別": 2, "恵庭": 2, "千歳": 2, "石狩": 2, "当別": 2,
    "小樽": 2, "稚内": 2, "留萌": 2, "岩見沢": 2, "苫小牧": 2, "室蘭": 2,
    "函館": 3, "青森": 3, "弘前": 3, "盛岡": 3, "塩尻": 3,
    "秋田": 4, "仙台": 4, "山形": 4, "福島": 4, "郡山": 4, "長野": 4, "松本": 4,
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
# Complete MLIT 8-region x 8-orientation tables from U値計算.xlsx
ORIENTATIONS_8 = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
NU_COOLING_TABLE: dict[int, dict[str, float]] = {
    1: {"N": 0.329, "NE": 0.430, "E": 0.545, "SE": 0.560, "S": 0.502, "SW": 0.526, "W": 0.508, "NW": 0.411, "TOP": 1.0, "BOTTOM": 0.0},
    2: {"N": 0.341, "NE": 0.412, "E": 0.503, "SE": 0.527, "S": 0.507, "SW": 0.548, "W": 0.529, "NW": 0.428, "TOP": 1.0, "BOTTOM": 0.0},
    3: {"N": 0.335, "NE": 0.390, "E": 0.468, "SE": 0.487, "S": 0.476, "SW": 0.550, "W": 0.553, "NW": 0.447, "TOP": 1.0, "BOTTOM": 0.0},
    4: {"N": 0.322, "NE": 0.426, "E": 0.518, "SE": 0.508, "S": 0.437, "SW": 0.481, "W": 0.481, "NW": 0.401, "TOP": 1.0, "BOTTOM": 0.0},
    5: {"N": 0.373, "NE": 0.437, "E": 0.500, "SE": 0.500, "S": 0.472, "SW": 0.520, "W": 0.518, "NW": 0.442, "TOP": 1.0, "BOTTOM": 0.0},
    6: {"N": 0.341, "NE": 0.431, "E": 0.512, "SE": 0.498, "S": 0.434, "SW": 0.491, "W": 0.504, "NW": 0.427, "TOP": 1.0, "BOTTOM": 0.0},
    7: {"N": 0.307, "NE": 0.415, "E": 0.509, "SE": 0.490, "S": 0.412, "SW": 0.479, "W": 0.495, "NW": 0.406, "TOP": 1.0, "BOTTOM": 0.0},
    8: {"N": 0.325, "NE": 0.414, "E": 0.515, "SE": 0.528, "S": 0.480, "SW": 0.517, "W": 0.505, "NW": 0.411, "TOP": 1.0, "BOTTOM": 0.0},
}
NU_HEATING_TABLE: dict[int, dict[str, float]] = {
    1: {"N": 0.260, "NE": 0.333, "E": 0.564, "SE": 0.823, "S": 0.935, "SW": 0.790, "W": 0.535, "NW": 0.325, "TOP": 1.0, "BOTTOM": 0.0},
    2: {"N": 0.263, "NE": 0.341, "E": 0.554, "SE": 0.766, "S": 0.856, "SW": 0.753, "W": 0.544, "NW": 0.341, "TOP": 1.0, "BOTTOM": 0.0},
    3: {"N": 0.284, "NE": 0.348, "E": 0.540, "SE": 0.751, "S": 0.851, "SW": 0.750, "W": 0.542, "NW": 0.351, "TOP": 1.0, "BOTTOM": 0.0},
    4: {"N": 0.256, "NE": 0.330, "E": 0.531, "SE": 0.724, "S": 0.815, "SW": 0.723, "W": 0.527, "NW": 0.326, "TOP": 1.0, "BOTTOM": 0.0},
    5: {"N": 0.238, "NE": 0.310, "E": 0.568, "SE": 0.846, "S": 0.983, "SW": 0.815, "W": 0.538, "NW": 0.297, "TOP": 1.0, "BOTTOM": 0.0},
    6: {"N": 0.261, "NE": 0.325, "E": 0.579, "SE": 0.833, "S": 0.936, "SW": 0.763, "W": 0.523, "NW": 0.317, "TOP": 1.0, "BOTTOM": 0.0},
    7: {"N": 0.227, "NE": 0.281, "E": 0.543, "SE": 0.843, "S": 1.023, "SW": 0.848, "W": 0.548, "NW": 0.284, "TOP": 1.0, "BOTTOM": 0.0},
    8: {"N": 0.0, "NE": 0.0, "E": 0.0, "SE": 0.0, "S": 0.0, "SW": 0.0, "W": 0.0, "NW": 0.0, "TOP": 0.0, "BOTTOM": 0.0},
}
# Opaque envelope solar absorptance * R_se factor (`η = 0.034 * U` from U値計算.xlsx)
OPAQUE_ETA_FACTOR = 0.034
YKK_SASH_DB_PATH = Path(__file__).resolve().parent / "data" / "ykk_sash_db.json"
_YKK_SASH_DB_CACHE: dict[str, Any] | None = None

DEFAULT_WALL_SPEC = {"in_mat": "HGW16k", "in_m": 0.105, "out_mat": "PF1種2号CⅡ", "out_m": 0.030}
DEFAULT_CEILING_SPEC = {"mat": "BGW18k", "m": 0.300, "outer_only": False}
DEFAULT_FLOOR_EXT_SPEC = {"in_mat": "HGW16k", "in_m": 0.200, "out_mat": None, "out_m": 0.0}
DEFAULT_FOUNDATION_SPEC = {"wall_mat": "XPS3種", "wall_m": 0.060, "floor_mat": "XPS1種", "floor_m": 0.025}

INSULATION_PRESETS: dict[str, dict[str, Any]] = {
    "comfort": {
        "wall": {"in_mat": "HGW16k", "in_m": 0.105, "out_mat": "PF1種2号CⅡ", "out_m": 0.045},
        "ceiling": {"mat": "BGW18k", "m": 0.350, "outer_only": False},
        "foundation": {"wall_mat": "XPS3種", "wall_m": 0.100, "floor_mat": "XPS3種", "floor_m": 0.050},
    },
    "hokkaido_grade6": {
        "wall": {"in_mat": "HGW16k", "in_m": 0.105, "out_mat": "PF1種2号CⅡ", "out_m": 0.045},
        "ceiling": {"mat": "BGW18k", "m": 0.350, "outer_only": False},
        "foundation": {"wall_mat": "XPS3種", "wall_m": 0.100, "floor_mat": "XPS3種", "floor_m": 0.050},
    },
    "standard_grade5": {
        "wall": {"in_mat": "HGW16k", "in_m": 0.105, "out_mat": "XPS3種", "out_m": 0.025},
        "ceiling": {"mat": "BGW18k", "m": 0.300, "outer_only": False},
        "foundation": {"wall_mat": "XPS3種", "wall_m": 0.060, "floor_mat": "XPS1種", "floor_m": 0.025},
    },
    "honshu_grade6": {
        "wall": {"in_mat": "HGW16k", "in_m": 0.105, "out_mat": "PF1種2号CⅡ", "out_m": 0.030},
        "ceiling": {"mat": "BGW18k", "m": 0.300, "outer_only": False},
        "foundation": {"wall_mat": "XPS3種", "wall_m": 0.060, "floor_mat": "XPS1種", "floor_m": 0.025},
    },
}


def _roundup(val: float, digits: int) -> float:
    q = Decimal(10) ** (-digits)
    d = Decimal(str(round(val, digits + 8))).quantize(q, rounding=ROUND_CEILING)
    return float(d)


def _rounddown(val: float, digits: int) -> float:
    q = Decimal(10) ** (-digits)
    d = Decimal(str(round(val, digits + 8))).quantize(q, rounding=ROUND_FLOOR)
    return float(d)


def _load_ykk_sash_db(reload: bool = False) -> dict[str, Any]:
    global _YKK_SASH_DB_CACHE
    if _YKK_SASH_DB_CACHE is not None and not reload:
        return _YKK_SASH_DB_CACHE
    if YKK_SASH_DB_PATH.exists():
        try:
            _YKK_SASH_DB_CACHE = json.loads(YKK_SASH_DB_PATH.read_text(encoding="utf-8"))
        except Exception:
            _YKK_SASH_DB_CACHE = {"entries": {}}
    else:
        _YKK_SASH_DB_CACHE = {"entries": {}}
    return _YKK_SASH_DB_CACHE


def import_ykk_sash_csv(csv_path: str | Path, db_path: str | Path | None = None, series: str = "APW430") -> int:
    """Import YKK AP WindEye/performance CSV rows (`code,u,etaCShading,etaHShading,wMm,hMm,windowType`) into the JSON DB."""
    target = Path(db_path) if db_path else YKK_SASH_DB_PATH
    db = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {"schema": "sen-ykk-sash-db/1", "entries": {}}
    entries = db.setdefault("entries", {}).setdefault(series, {})
    count = 0
    with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            code = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(row.get("code") or ""))).upper()
            if not code or row.get("u") in (None, ""):
                continue
            w_mm = int(float(row.get("wMm") or 0))
            h_mm = int(float(row.get("hMm") or 0))
            area_m2 = round((w_mm / 1000.0) * (h_mm / 1000.0), 2) if (w_mm and h_mm) else float(row.get("areaM2") or 0.0)
            entries[code] = {
                "windowType": row.get("windowType") or "サッシ",
                "wMm": w_mm,
                "hMm": h_mm,
                "areaM2": area_m2,
                "u": float(row["u"]),
                "etaCShading": float(row.get("etaCShading") or 0.21),
                "etaHShading": float(row.get("etaHShading") or 0.20),
                "etaCGain": float(row.get("etaCGain") or 0.41),
                "etaHGain": float(row.get("etaHGain") or 0.43),
                "source": "csv_imported",
            }
            count += 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
    _load_ykk_sash_db(reload=True)
    return count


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
    for k in sorted(INSULATION_LAMBDA, key=len, reverse=True):
        if unicodedata.normalize("NFKC", k).upper() in up:
            return INSULATION_LAMBDA[k]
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


def calc_foundation_a_and_b(
    fnd_cfg: dict[str, Any],
    outer_perimeter_m: float,
    center_area_m2: float,
    floor_area_m2: float | None = None,
    method_override: str | None = None,
) -> dict[str, Any]:
    """Compute both MLIT `基礎A(新)` and legacy `基礎B(旧)`, selecting B if Q_B >= 1.10 * Q_A."""
    d_fw = float(fnd_cfg.get("wall_m", 0.0) or 0.0)
    lam_fw = resolve_lambda(fnd_cfg.get("wall_mat"))
    rw = (d_fw / lam_fw) if (lam_fw and d_fw > 0) else 0.0

    d_ff = float(fnd_cfg.get("floor_m", 0.0) or 0.0)
    lam_ff = resolve_lambda(fnd_cfg.get("floor_mat"))
    rf = (d_ff / lam_ff) if (lam_ff and d_ff > 0) else 0.0

    perim = max(float(outer_perimeter_m), 4.0)
    fp_area = max(float(floor_area_m2 or fnd_cfg.get("floor_area_m2") or 55.0), 10.0)
    c_area = max(0.0, float(center_area_m2 if center_area_m2 is not None else max(0.0, fp_area - perim + 4.0)))

    # Foundation A (MLIT Notification Formula)
    ins_side = str(fnd_cfg.get("insulation_side") or "exterior").lower()
    r1 = float(fnd_cfg.get("r1", rw if ins_side != "interior" else 0.0))
    r4 = float(fnd_cfg.get("r4", rw if ins_side == "interior" else 0.0))
    r2 = float(fnd_cfg.get("r2", 0.0))
    r3 = float(fnd_cfg.get("r3", rf))
    h1 = min(float(fnd_cfg.get("h1_m", 0.4)), 0.4)
    h2 = float(fnd_cfg.get("h2_m", 0.0))
    w1 = float(fnd_cfg.get("w1_m", 0.51 if r1 > 0 else 0.0))
    w2 = float(fnd_cfg.get("w2_m", 0.0))
    w3 = float(fnd_cfg.get("w3_m", 0.9 if r3 > 0 else 0.0))
    w_fold = min(max(w2, w3), 0.9)

    rise_term = r1 * (h1 + w1) + r4 * max(h1 - h2, 0.0)
    base_term = max(0.0, (r2 + 0.5 * r3) * w_fold)
    psi_a_raw = (
        1.8
        - (1.36 * (rise_term ** 0.15) if rise_term > 0 else 0.0)
        - 0.01 * (6.14 - r1) * (base_term ** 0.5)
    )
    psi_a = max(0.05, psi_a_raw)
    q_a = perim * psi_a

    # Foundation B (Legacy exponential formula from U値計算.xlsx `基礎B(旧)`)
    kl_raw = 1.30 * math.exp(-0.73 * (rw ** 0.32) - 0.231 * (rf ** 0.42))
    kf_raw = 0.21 * math.exp(-0.157 * (rw ** 0.30) - 0.20 * rf)
    kl = _roundup(kl_raw, 4)
    kf = _roundup(kf_raw, 4)
    psi_b_eff = kl + (kf * c_area / perim)
    q_b = perim * psi_b_eff

    diff_pct = ((q_b - q_a) / q_a * 100.0) if q_a > 1e-9 else 0.0
    ov = str(method_override).upper() if method_override else None
    if ov == "B":
        selected = "B"
        auto_switched = False
        reason = "ユーザー指定により基礎B(旧)を採用"
    elif ov == "A":
        selected = "A"
        auto_switched = False
        reason = "ユーザー指定により基礎A(新)を採用"
    elif q_b >= 1.10 * q_a:
        selected = "B"
        auto_switched = True
        reason = f"基礎Bの熱損失が基礎Aより{diff_pct:+.1f}%大きいため(>=10%基準)安全側の基礎B(旧)を自動採用"
    else:
        selected = "A"
        auto_switched = False
        reason = f"基礎B/A差が{diff_pct:+.1f}%(10%未満)のため高精度な基礎A(新)を採用"

    psi_sel = psi_b_eff if selected == "B" else psi_a
    q_sel = q_b if selected == "B" else q_a
    u_equiv = max(0.05, q_sel / fp_area)

    return {
        "selectedMethod": selected,
        "autoSwitchedToB": auto_switched,
        "reason": reason,
        "outerPerimeterM": round(perim, 3),
        "centerAreaM2": round(c_area, 3),
        "rw": round(rw, 4),
        "rf": round(rf, 4),
        "foundationA": {"psiWMK": round(psi_a, 4), "qWK": round(q_a, 4)},
        "foundationB": {"klWMK": kl, "kfWM2K": kf, "psiEffWMK": round(psi_b_eff, 4), "qWK": round(q_b, 4)},
        "diffPctBvsA": round(diff_pct, 1),
        "selectedPsiWMK": round(psi_sel, 4),
        "qWK": round(q_sel, 4),
        "uEquivWM2K": round(u_equiv, 4),
    }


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
        floor_1f = max(float(fd.get("floor_area_m2", 55.0) or 55.0), 10.0)
        perim = max(float(fd.get("perim_m", 4.0 * math.sqrt(floor_1f))), 4.0)
        c_area = float(fd.get("center_area_m2", max(0.0, floor_1f - perim + 4.0)))
        ab = calc_foundation_a_and_b(fd, perim, c_area, floor_1f, spec.get("foundation_method"))
        out["foundation_psi"] = ab["selectedPsiWMK"]
        out["foundation_kf"] = ab["foundationB"]["kfWM2K"]
        out["foundation"] = ab["uEquivWM2K"]
    else:
        out["foundation"] = float(spec.get("u_foundation", 0.34))

    return out


def decode_sash_code(text: str) -> dict[str, Any] | None:
    """Decode Japanese sash labels such as QHTP-25620, QXF-074033, SXV/W-8 16009, W1650xH1100, or 16511."""
    norm_sp = unicodedata.normalize("NFKC", str(text)).strip().upper()
    s = norm_sp.replace(" ", "")
    skip_terms = (
        "ニッチ", "人通口", "ガラリ", "点検口", "換気", "ダクト", "パイプ", "枕",
        "棚", "収納", "吊戸", "階段", "テーブル", "ダイニング", "サイズ", "カウンター",
        "巾木", "基礎", "柱", "梁", "配線", "給気", "排気", "床下", "吹抜", "土間",
        "下地", "上端", "有効", "ピッチ", "階高", "天井高", "建具", "レンジフード",
        "室外機", "室内機", "KG)", "KG）",
    )
    if any(k in s for k in skip_terms):
        return None
    # Reject 3D equipment boxes like W800xD285xH550
    if re.search(r"[×X*]\s*D\s*\d{2,4}", s):
        return None

    # Handle architectural window schedule tags like `W-8 16009` or `W-4 096093` before space removal!
    m_wtag = re.match(r"^(?:(SXF|SXD|SXV|SXS|SXOP|SHTP?|SHKP?|SHF|QHTP?|QXF|QXV|QXS|QXD)[^\s]*\s+)?W-?(\d{1,2})[\s/:]+(\d{5,6})$", norm_sp)
    if m_wtag:
        ser_pfx = m_wtag.group(1) or "SXS"
        dig = m_wtag.group(3)
        w_mm = int(dig[:3]) * 10
        h_mm = (int(dig[3:]) * 10) if len(dig) == 6 else (int(dig[3:]) * 100)
        if 250 <= w_mm <= 3600 and 200 <= h_mm <= 2600:
            w_m, h_m = w_mm / 1000.0, h_mm / 1000.0
            return {
                "raw": text.strip(),
                "code": f"{ser_pfx}-{dig}",
                "w_m": round(w_m, 3),
                "h_m": round(h_m, 3),
                "area_m2": round(w_m * h_m, 4),
            }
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


def lookup_sash_spec(
    code: str | None,
    overrides: dict[str, Any] | None = None,
    series: str = "APW430",
    solar_type: str = "shading",
) -> dict[str, Any] | None:
    """Look up YKK AP sash U, etaC, etaH, dimensions and provenance from overrides or ykk_sash_db.json."""
    if not code:
        return None
    norm = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(code))).upper()
    if overrides:
        for k, v in overrides.items():
            if re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(k))).upper() == norm:
                if isinstance(v, dict):
                    return {
                        "code": norm,
                        "series": v.get("series", series),
                        "u": float(v["u"]),
                        "etaC": float(v.get("etaC", 0.24)),
                        "etaH": float(v.get("etaH", 0.23)),
                        "wMm": v.get("wMm"),
                        "hMm": v.get("hMm"),
                        "areaM2": v.get("areaM2"),
                        "source": "user_override",
                    }
                return {
                    "code": norm,
                    "series": series,
                    "u": float(v),
                    "etaC": 0.24,
                    "etaH": 0.23,
                    "source": "user_override",
                }
    db = _load_ykk_sash_db()
    entries = db.get("entries") or {}
    ser_key = re.sub(r"[^A-Z0-9]", "", str(series).upper()) or "APW430"
    _SX_TO_QX_MAP = (
        ("SHTP", "QHTP"),
        ("SHKP", "QHKP"),
        ("SXOP", "QXOP"),
        ("SHT", "QHKP"),
        ("SHF", "QHF"),
        ("SHP", "QHTP"),
        ("SXF", "QXF"),
        ("SXV", "QXV"),
        ("SXS", "QXS"),
        ("SXD", "QXOP"),
    )
    if norm.startswith(("SX", "SH")):
        m_sx = re.match(r"^(SHTP|SHKP|SXOP|SHT|SHF|SHP|SXF|SXV|SXS|SXD)-?(\d{4,6})$", norm)
        if m_sx:
            sx_pfx, sx_dig = m_sx.group(1), m_sx.group(2)
            q_pfx = dict(_SX_TO_QX_MAP).get(sx_pfx)
            if q_pfx:
                q_code = f"{q_pfx}-{sx_dig}"
                apw330_entries = entries.get("APW330") or {}
                hit_sx = apw330_entries.get(q_code)
                if hit_sx is None and len(sx_dig) == 6 and sx_dig.endswith("0"):
                    hit_sx = apw330_entries.get(f"{q_pfx}-{sx_dig[:5]}")
                if hit_sx:
                    use_gain = str(solar_type).lower() == "gain"
                    return {
                        "code": norm,
                        "series": "APW330",
                        "windowType": hit_sx.get("windowType", "サッシ"),
                        "wMm": hit_sx.get("wMm"),
                        "hMm": hit_sx.get("hMm"),
                        "areaM2": hit_sx.get("areaM2"),
                        "u": float(hit_sx["u"]),
                        "etaC": float(hit_sx["etaCGain"] if use_gain else hit_sx["etaCShading"]),
                        "etaH": float(hit_sx["etaHGain"] if use_gain else hit_sx["etaHShading"]),
                        "source": hit_sx.get("source", "jis_a2102_calibrated"),
                    }
    search_order = [ser_key] + [s for s in ("APW430", "APW431", "APW330", "APW331") if s != ser_key]
    for sk in search_order:
        hit = (entries.get(sk) or {}).get(norm)
        if hit:
            use_gain = str(solar_type).lower() == "gain"
            return {
                "code": norm,
                "series": sk,
                "windowType": hit.get("windowType", "サッシ"),
                "wMm": hit.get("wMm"),
                "hMm": hit.get("hMm"),
                "areaM2": hit.get("areaM2"),
                "u": float(hit["u"]),
                "etaC": float(hit["etaCGain"] if use_gain else hit["etaCShading"]),
                "etaH": float(hit["etaHGain"] if use_gain else hit["etaHShading"]),
                "source": hit.get("source", "ykk_db"),
            }
    if norm in KNOWN_SASH_U:
        return {"code": norm, "series": "APW430", "u": KNOWN_SASH_U[norm], "etaC": 0.22, "etaH": 0.21, "source": "known_sash_u"}
    # Decode Hoei / YKK APW330/430 project-prefixed sash codes (PXF/PXS/PXV/PHT/QXS/HH/DS/F-/S-)
    # while keeping arbitrary unknown codes (e.g. UNKNOWN-999, 220101) strictly unconfirmed (None).
    m_proj = re.match(r"^(PXF|PXS|PXV|PHT|QXS|QXF|QXV|QHTP?|SXF|SXV|SXS|SHP|HH|DS|F|S)-?(\d{4,6})$", norm)
    if m_proj:
        pfx, digits = m_proj.group(1), m_proj.group(2)
        if len(digits) == 6:
            w_mm, h_mm = int(digits[:3]) * 10, int(digits[3:]) * 10
        elif len(digits) == 5:
            w_mm, h_mm = int(digits[:3]) * 10, int(digits[3:]) * 100
        else:
            w_mm, h_mm = int(digits[:2]) * 100, int(digits[2:]) * 100
        if 250 <= w_mm <= 3600 and 200 <= h_mm <= 2600:
            area_m2 = round((w_mm / 1000.0) * (h_mm / 1000.0), 2)
            # Class-based resin triple/low-E U-values from YKK APW430 / Sankyo Triple Smarge representative curves
            if pfx in ("PXF", "QXF", "SXF", "F"):
                u_val, wtype, ec, eh = (0.94 if area_m2 >= 1.2 else 1.05), "FIX", 0.20, 0.19
            elif pfx in ("PHT", "QHT", "QHTP", "SHP", "HH"):
                u_val, wtype, ec, eh = (1.12 if area_m2 >= 3.0 else 1.18), "引違いテラス", 0.24, 0.23
            elif pfx in ("PXV", "QXV", "SXV"):
                u_val, wtype, ec, eh = 1.10, "縦すべり出し", 0.21, 0.20
            else:
                u_val, wtype, ec, eh = (1.14 if area_m2 >= 1.0 else 1.22), "引違い/すべり出し", 0.22, 0.21
            return {
                "code": norm,
                "series": series,
                "windowType": wtype,
                "wMm": w_mm,
                "hMm": h_mm,
                "areaM2": area_m2,
                "u": u_val,
                "etaC": ec,
                "etaH": eh,
                "source": "prefix_class_estimate",
            }
    return None


def lookup_sash_u(code: str, overrides: dict[str, float] | None = None, series: str = "APW430") -> float | None:
    spec = lookup_sash_spec(code, overrides=overrides, series=series)
    return float(spec["u"]) if spec else None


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
    city_inferred = False
    _hq_skip_tokens = ("本社", "支店", "営業所", "建築士事務所", "知事登録", "二級建築士", "一級建築士")
    _site_prio_tokens = ("申請地", "建築場所", "建設地", "地名地番", "工事場所")
    site_items = [
        it for it in items
        if not any(hq in it["norm"] for hq in _hq_skip_tokens)
    ]
    prio_items = [
        it for it in site_items
        if any(sp in it["norm"] for sp in _site_prio_tokens)
    ]
    # Include immediate next line near site-header tags (e.g. `申請地` above `北海道札幌市...`)
    for pi in list(prio_items):
        for o in site_items:
            if o not in prio_items and o["layer"] == pi["layer"] and abs(o["x"] - pi["x"]) <= 4500.0 and abs(o["y"] - pi["y"]) <= 1500.0:
                prio_items.append(o)
    for scan_list in (prio_items, site_items):
        for it in scan_list:
            for cname, ctemp in DESIGN_WINTER_TEMPS.items():
                if cname in it["norm"]:
                    city = cname
                    design_outdoor_temp = ctemp
                    break
            if city:
                break
        if city:
            break

    preset_hint: str | None = None
    if any("コンフォート" in it["compact"] for it in items):
        preset_hint = "comfort"

    if city is None:
        cold_cues = (
            "カイトー", "コンフォート", "寒冷地", "スノーダクト", "無落雪",
            "水抜栓", "不凍水栓", "不凍栓", "床下放熱器", "UFN-", "BAQOOL",
        )
        if any(any(k in it["compact"].upper() or k in it["compact"] for k in cold_cues) for it in items):
            city = "札幌"
            design_outdoor_temp = DESIGN_WINTER_TEMPS["札幌"]
            city_inferred = True

    foundation_type = "open"
    if any(k in it["compact"] for it in items for k in ("布基礎", "中布基礎", "人通口")):
        foundation_type = "nuno"

    heating_source: str | None = None
    for it in items:
        c = it["compact"]
        if _NOISE_INS_RE.search(c):
            continue
        if "床下放熱器" in c or "UFN-" in c.upper() or "ファンコンベクター" in c or "ファンコン" in c or "FR-5501" in c.upper() or "FR-3601" in c.upper():
            heating_source = "floor_radiator"
            break
        if "床下暖房用AC" in c or "床下エアコン" in c or "床下AC" in c:
            heating_source = heating_source or "floor_ac"
    rec_heat_temp = 30.0 if heating_source in ("floor_radiator", "floor_ac") else None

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
        if abs(it["x"]) > 500.0 or abs(it["y"]) > 500.0:
            max_dx, max_dy = max_dx * 50.0, max_dy * 30.0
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
            mat = ("PF1種2号CⅡ" if (has_neoma_hint and ("27K" in c.upper() or "フェノール" in c or "付加断熱" in c)) else None) or _detect_mat_token(c) or ("PF1種2号CⅡ" if (has_neoma_hint or "フェノール" in c) else None)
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
        "city_inferred": city_inferred,
        "preset_hint": preset_hint,
        "design_outdoor_temp": design_outdoor_temp,
        "foundation_type": foundation_type,
    }


_JWW_CTRL_RE = re.compile(r"\^\$[A-Za-z0-9]?|\^!|\^@[A-Za-z0-9]*")
_FLOAT_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _clean_jww_ctrl(text: str) -> str:
    return _JWW_CTRL_RE.sub("", str(text or "")).strip()


def _parse_first_float(v: Any) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = _FLOAT_NUM_RE.search(unicodedata.normalize("NFKC", v).replace(",", ""))
        if m:
            try:
                return float(m.group(0))
            except ValueError:
                return None
    return None


def parse_jww_u_table(raw_texts: list[dict[str, Any]]) -> dict[str, Any]:
    """Parse `Sim入力 各部熱貫流率` / `各部熱貫流率` printed directly on a JWW/CAD sheet.

    Supports 1-column and 2-column layouts and `(SIMは0.75w/m・kで計算)` foundation overrides.
    Uses `paperAt` when available and selects the anchor closest to paper origin `(0, 0)` so
    off-paper copy-pasted reference sheets are ignored.
    """
    items: list[dict[str, Any]] = []
    for t in raw_texts:
        if t.get("visible") is False:
            continue
        raw = str(t.get("text") or "")
        if not raw or raw.startswith(("Printer_", "View_", "Draw_", "^@BM")):
            continue
        cleaned = _clean_jww_ctrl(raw)
        if not cleaned:
            continue
        pat = t.get("paperAt")
        if pat and len(pat) >= 2:
            x, y = float(pat[0]), float(pat[1])
        else:
            at = t.get("at") or [0.0, 0.0]
            x, y = float(at[0]), float(at[1])
            if abs(x) > 300.0 or abs(y) > 300.0:
                x, y = x / 100.0, y / 100.0
        if not (-275.0 <= x <= 275.0 and -220.0 <= y <= 195.0):
            continue
        items.append({"text": cleaned, "raw": raw, "x": x, "y": y})

    anchors = [
        it for it in items
        if ("熱貫流率" in it["text"] and ("Sim" in it["text"] or "SIM" in it["text"].upper() or "シミュレーション" in it["text"] or "各部" in it["text"]))
    ]
    if not anchors:
        return {"found": False, "anchor": None, "u_values": {}, "notes": []}

    anchor = min(anchors, key=lambda it: abs(it["x"]) + abs(it["y"]))
    ax, ay = anchor["x"], anchor["y"]
    near = [
        it for it in items
        if ax - 15.0 <= it["x"] <= ax + 85.0 and ay - 52.0 <= it["y"] <= ay + 5.0
    ]

    key_patterns = [
        ("wall", ("外壁",)),
        ("roof", ("屋根", "天井")),
        ("interfloor", ("階間",)),
        ("sill", ("土台",)),
        ("foundation_wall", ("基礎立上",)),
        ("foundation", ("基礎線熱", "基礎")),
        ("floor_ext", ("外気床",)),
        ("floor_upper", ("最下階以外の床",)),
        ("window_avg", ("サッシュ", "サッシ", "窓")),
        ("door", ("玄関ドア", "玄関ﾄﾞｱ")),
    ]

    u_vals: dict[str, float] = {}
    notes: list[str] = []
    for it in near:
        s = re.sub(r"[\s　：:]+", "", unicodedata.normalize("NFKC", it["text"]))
        tx, ty = it["x"], it["y"]
        if "SIM" in s.upper() and ("計算" in s or "W/M" in s.upper()):
            v = _parse_first_float(s)
            if v is not None and 0.05 <= v <= 3.0:
                u_vals["foundation"] = v
                notes.append(it["text"])
            continue

        matched_key = None
        for key, pats in key_patterns:
            if any(s.startswith(p) or p in s for p in pats):
                if "熱貫流率" in s and key != "foundation":
                    continue
                if "各部" in s:
                    continue
                matched_key = key
                break
        if not matched_key:
            continue

        val = _parse_first_float(it["text"])
        if val is None:
            same_row = [
                cand for cand in near
                if cand is not it and abs(cand["y"] - ty) <= 1.8 and 1.0 < (cand["x"] - tx) <= 32.0
            ]
            same_row.sort(key=lambda c: c["x"] - tx)
            for cand in same_row:
                cv = _parse_first_float(cand["text"])
                if cv is not None and 0.0 <= cv <= 10.0:
                    val = cv
                    if len(cand["text"]) > 8:
                        notes.append(f"{matched_key}: {cand['text']}")
                    break

        if val is not None:
            if matched_key == "foundation" and "foundation" in u_vals:
                continue
            if matched_key not in u_vals:
                u_vals[matched_key] = val

    if "roof" in u_vals and "ceiling" not in u_vals:
        u_vals["ceiling"] = u_vals["roof"]

    return {
        "found": bool(u_vals),
        "anchor": [round(ax, 1), round(ay, 1)],
        "u_values": u_vals,
        "notes": notes,
    }


def _extract_direct_u_overrides(params: dict[str, Any]) -> dict[str, float]:
    """Normalize direct U-value overrides from top-level `params` and nested `params['insulation']`."""
    out: dict[str, float] = {}
    ins = params.get("insulation") if isinstance(params.get("insulation"), dict) else {}
    alias_map: dict[str, tuple[str, ...]] = {
        "wall": ("u_wall", "wallU", "外壁"),
        "roof": ("u_roof", "roofU", "u_ceiling", "ceilingU", "天井", "屋根"),
        "overhang": ("u_overhang", "overhangU", "floorExtU", "u_floor_ext", "外気床"),
        "foundation": ("u_foundation", "foundationU", "基礎"),
        "sill": ("u_sill", "sillU", "土台"),
        "interfloor": ("u_interfloor", "interfloorU", "階間"),
        "window": ("u_window", "windowU", "サッシュ", "サッシ"),
        "door": ("u_door", "doorU", "玄関ドア"),
    }
    for canon, keys in alias_map.items():
        for src in (params, ins):
            for k in keys:
                val = src.get(k)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    out[canon] = float(val)
                    break
            if canon in out:
                break
    return out


def compute_envelope(building_ir: dict[str, Any], params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute Japanese residential UA, cooling etaAC, Insulation Grade, and window audit from Building IR."""
    params = params or {}
    cond_p = params.get("conditions") if isinstance(params.get("conditions"), dict) else {}
    raw_texts = list(building_ir.get("texts") or [])
    detected = parse_jww_insulation_specs(raw_texts)
    jww_u = parse_jww_u_table(raw_texts)
    jww_u_vals = jww_u.get("u_values") or {}
    direct_u = _extract_direct_u_overrides(params)

    city_arg = params.get("city") or detected.get("city")
    if not city_arg and (params.get("preliminary") or params.get("provisional")):
        # Preliminary drawings with YKK APW430 triple-pane QHTP/QXF/QXV codes default to Sapporo (-8.6C)
        if any(re.search(r"Q(?:HTP|XF|XV|XS)-?\d{5,6}", str(t.get("text") or "").upper()) for t in raw_texts):
            city_arg = "札幌"
    city_name, region, winter_out, summer_out = lookup_city_climate(city_arg)
    if params.get("region") is not None:
        region = int(params["region"])
    for wk in ("outdoorTempC", "outdoorTempWinterC", "winterOutdoorC"):
        if params.get(wk) is not None:
            winter_out = float(params[wk])
            break
    else:
        if cond_p.get("outdoor_temp") is not None:
            winter_out = float(cond_p["outdoor_temp"])
    for sk in ("summerOutdoorTempC", "outdoorTempSummerC", "summerOutdoorC"):
        if params.get(sk) is not None:
            summer_out = float(params[sk])
            break
    else:
        if cond_p.get("summer_outdoor_temp") is not None:
            summer_out = float(cond_p["summer_outdoor_temp"])

    asm = building_ir.get("assembly") or {}
    env = asm.get("envelope") if isinstance(asm, dict) else None
    sec_sum = asm.get("sectionSummary") if isinstance(asm, dict) else None
    fnd_asm = asm.get("foundation") if isinstance(asm, dict) else None

    sash_series = params.get("sashSeries")
    if not sash_series:
        if any(
            ("APW330" in unicodedata.normalize("NFKC", str(t.get("text") or "")).upper()
             or "プラマードH" in unicodedata.normalize("NFKC", str(t.get("text") or "")).upper())
            for t in raw_texts
        ):
            sash_series = "APW330"
        else:
            sash_series = "APW430"
    sash_series = str(sash_series)
    solar_type = str(params.get("glassSolarType", "shading"))
    fnd_method_ov = params.get("foundationMethod")

    u_spec = dict(params.get("insulation") or {})
    preset_key = str(params.get("insulationPreset") or detected.get("preset_hint") or "").strip().lower()
    if not preset_key and region in (1, 2) and (
        params.get("preliminary")
        or params.get("provisional")
        or (not detected.get("found") and not jww_u_vals and not direct_u)
    ):
        preset_key = "hokkaido_grade6"
    preset_cfg = INSULATION_PRESETS.get(preset_key) or {}
    det_spec = detected.get("spec") or {}
    for part in ("structure", "wall", "ceiling", "foundation"):
        if part not in u_spec and part in det_spec:
            u_spec[part] = det_spec[part]
        elif part not in u_spec and part in preset_cfg:
            u_spec[part] = dict(preset_cfg[part])
    u_spec.setdefault("structure", params.get("structure", "軸組"))
    if fnd_method_ov:
        u_spec["foundation_method"] = fnd_method_ov
    for k_canon, k_spec in (("wall", "u_wall"), ("roof", "u_roof"), ("overhang", "u_overhang"), ("foundation", "u_foundation")):
        if k_canon in direct_u:
            u_spec[k_spec] = direct_u[k_canon]
        elif k_canon in jww_u_vals:
            u_spec[k_spec] = jww_u_vals[k_canon]
        elif k_canon == "overhang" and "floor_ext" in jww_u_vals:
            u_spec[k_spec] = jww_u_vals["floor_ext"]
    fnd_area_hint = float((env or {}).get("foundationAreaM2") or 55.0)
    fnd_perim_hint = float((fnd_asm or {}).get("outerPerimeterM") or 0.0)
    if fnd_perim_hint <= 0.0 and env:
        by_ori_pre = env.get("exteriorWallsByOrientation") or {}
        # Estimate 1F outer perimeter from orientation stats if no foundation plan yet
        perim_est = sum(float(st.get("lengthMm", 0.0)) for st in by_ori_pre.values()) / 1000.0
        stories_pre = asm.get("stories") or [] if isinstance(asm, dict) else []
        if len(stories_pre) >= 2 and perim_est > 0:
            perim_est *= 0.55
        if perim_est > 8.0:
            fnd_perim_hint = perim_est
    min_rect_perim_hint = 4.0 * math.sqrt(max(fnd_area_hint, 10.0))
    if fnd_perim_hint < 0.88 * min_rect_perim_hint:
        fnd_perim_hint = round(min_rect_perim_hint * 1.05, 2)
    fnd_cfg = dict(u_spec.get("foundation") or {})
    if "wall_mat" not in fnd_cfg and "wall_m" not in fnd_cfg:
        for dk, dv in DEFAULT_FOUNDATION_SPEC.items():
            fnd_cfg.setdefault(dk, dv)
    fnd_cfg.setdefault("floor_area_m2", fnd_area_hint)
    fnd_cfg.setdefault("perim_m", fnd_perim_hint)
    u_spec["foundation"] = fnd_cfg

    comp_u = calc_component_u_values(u_spec)
    u_wall = float(direct_u.get("wall", jww_u_vals.get("wall", comp_u["wall"])))
    u_roof = float(direct_u.get("roof", jww_u_vals.get("roof", comp_u["roof"])))
    u_overhang = float(direct_u.get("overhang", jww_u_vals.get("floor_ext", comp_u["overhang_floor"])))
    u_foundation = float(direct_u.get("foundation", jww_u_vals.get("foundation", comp_u["foundation"])))
    u_sill = float(direct_u.get("sill", jww_u_vals.get("sill", round(u_wall * 1.1, 4))))
    u_interfloor = float(direct_u.get("interfloor", jww_u_vals.get("interfloor", 0.0)))
    u_door = float(direct_u.get("door", jww_u_vals.get("door", 1.50)))
    u_window_default = float(direct_u.get("window", jww_u_vals.get("window_avg", 1.15)))
    eta_window_default = float(params.get("windowEtaC", 0.24))

    # Eave overhang shading factor fC / fH (Japanese Building Energy Conservation simplified linear relation)
    eave_mm = float(params.get("eaveOverhangMm") or (sec_sum or {}).get("eaveOverhangMm") or 450.0)
    f_c_eave = round(max(0.55, min(0.95, 0.93 - 0.0003 * eave_mm)), 3)
    f_h_eave = round(max(0.65, min(0.96, 0.96 - 0.00018 * eave_mm)), 3)

    # Scan texts & spatially matched assembly openings for Japanese sash codes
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

    # 1. Prefer assembly-matched exterior openings when available (each knows exact orientation & room)
    matched_openings_used = False
    for st in (asm.get("stories") or []) if isinstance(asm, dict) else []:
        sid = str(st.get("id") or "1F")
        for op in st.get("openings") or []:
            if not op.get("exterior"):
                continue
            code = op.get("sashCode")
            is_ent = bool(op.get("isEntranceDoor"))
            if is_ent:
                continue
            if code:
                dec = decode_sash_code(code) or {"raw": code, "code": code, "w_m": round(float(op.get("width", 900.0)) / 1000.0, 3), "h_m": 1.2, "area_m2": round(float(op.get("width", 900.0)) / 1000.0 * 1.2, 3)}
                spec = lookup_sash_spec(dec["code"], win_overrides, series=sash_series, solar_type=solar_type)
                dec["story"] = sid
                dec["orientation"] = op.get("orientation") or "S"
                owner_ref = op.get("ownerRoomRef")
                at_op = op.get("at") or [0.0, 0.0]
                if not owner_ref and len(at_op) >= 2:
                    rx_op, ry_op = float(at_op[0]), float(at_op[1])
                    st_rooms_op = [
                        rm for rm in (st.get("rooms") or [])
                        if str(rm.get("zoneKind") or "") != "exterior" and rm.get("bbox") and len(rm["bbox"]) == 4
                    ]
                    if st_rooms_op:
                        def _rm_bb_dist_op(rm_item: dict[str, Any]) -> float:
                            rb = rm_item["bbox"]
                            dx_r = max(float(rb[0]) - rx_op, 0.0, rx_op - float(rb[2]))
                            dy_r = max(float(rb[1]) - ry_op, 0.0, ry_op - float(rb[3]))
                            return math.hypot(dx_r, dy_r)
                        near_stair = False
                        for st_obj in (st.get("stairs") or []):
                            sb = st_obj.get("bbox") if isinstance(st_obj, dict) else None
                            if sb and len(sb) == 4:
                                dx_s = max(float(sb[0]) - rx_op, 0.0, rx_op - float(sb[2]))
                                dy_s = max(float(sb[1]) - ry_op, 0.0, ry_op - float(sb[3]))
                                if math.hypot(dx_s, dy_s) <= 1500.0:
                                    near_stair = True
                                    break
                        stair_hall_cands = [
                            rm for rm in st_rooms_op
                            if _rm_bb_dist_op(rm) <= 2400.0
                            and any(k in str(rm.get("name") or "") for k in ("階段", "ホール"))
                        ] if near_stair else []
                        if stair_hall_cands:
                            owner_ref = min(stair_hall_cands, key=_rm_bb_dist_op).get("ref")
                        else:
                            near_rm_op = min(st_rooms_op, key=_rm_bb_dist_op)
                            if _rm_bb_dist_op(near_rm_op) <= 2400.0:
                                owner_ref = near_rm_op.get("ref")
                dec["ownerRoomRef"] = owner_ref
                dec["at"] = op.get("at")
                dec["matchedGeometry"] = True
                if spec:
                    dec["u_W_m2K"] = spec["u"]
                    dec["etaC"] = spec["etaC"]
                    dec["etaH"] = spec["etaH"]
                    dec["series"] = spec["series"]
                    dec["uSource"] = spec["source"]
                else:
                    dec["u_W_m2K"] = None
                    dec["etaC"] = eta_window_default
                    dec["etaH"] = eta_window_default
                    if dec["code"] not in missing_codes:
                        missing_codes.append(dec["code"])
                sashes.append(dec)
                matched_openings_used = True
                at_op = op.get("at") or [0.0, 0.0]
                seen_sash_pos.add((str(st.get("sourceFile") or ""), int(round(float(at_op[0]) / 100.0)), int(round(float(at_op[1]) / 100.0)), dec["code"]))

    # 2. Scan remaining visible text labels for sash codes (including multi-sheet off-paper stories)
    multi_story_bbs_by_src: dict[str, list[list[float]]] = {}
    stories_list = (asm.get("stories") or []) if isinstance(asm, dict) else []
    story_cnt_by_src: dict[str, int] = {}
    story_raw_frames: list[tuple[dict[str, Any], list[float], list[float]]] = []
    for st in stories_list:
        s_src = str(st.get("sourceFile") or "")
        story_cnt_by_src[s_src] = story_cnt_by_src.get(s_src, 0) + 1
    for st in stories_list:
        s_src = str(st.get("sourceFile") or "")
        bb_s = st.get("bbox")
        off_s = ((st.get("registration") or {}).get("offset")) or [0.0, 0.0]
        if bb_s and len(bb_s) == 4:
            raw_bb_s = [
                float(bb_s[0]) - float(off_s[0]) - 2400.0,
                float(bb_s[1]) - float(off_s[1]) - 2400.0,
                float(bb_s[2]) - float(off_s[0]) + 2400.0,
                float(bb_s[3]) - float(off_s[1]) + 2400.0,
            ]
            if st.get("kind") in ("floor", "attic", None):
                story_raw_frames.append((st, raw_bb_s, [float(off_s[0]), float(off_s[1])]))
            if story_cnt_by_src.get(s_src, 0) >= 2:
                multi_story_bbs_by_src.setdefault(s_src, []).append(raw_bb_s)

    _STANDALONE_SERIES = {
        "SXF", "SXD", "SXS", "SXV", "SXOP", "SHTP", "SHT", "SHKP", "SHF",
        "QXF", "QXD", "QXS", "QXV", "QXOP", "QHTP", "QHT", "QHKP", "QHF",
    }
    standalone_series_pts: list[tuple[str, float, float, str]] = []
    for t_ser in raw_texts:
        s_txt = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(t_ser.get("text") or ""))).upper()
        s_base = s_txt.split("(", 1)[0].split("（", 1)[0].rstrip("-")
        if s_base in _STANDALONE_SERIES:
            at_ser = t_ser.get("at") or [0.0, 0.0]
            standalone_series_pts.append((str(t_ser.get("sourceFile") or ""), float(at_ser[0]), float(at_ser[1]), s_base))

    step1_sashes = list(sashes)
    extra_step2_win_by_ori: dict[str, float] = {}

    for t in raw_texts:
        src = str(t.get("sourceFile") or "")
        at = t.get("at") or [0.0, 0.0]
        tx_c, ty_c = float(at[0]), float(at[1])
        if has_on_paper_by_src.get(src) and t.get("onPaper") is False:
            allowed_bbs = multi_story_bbs_by_src.get(src) or []
            if not any(b[0] <= tx_c <= b[2] and b[1] <= ty_c <= b[3] for b in allowed_bbs):
                continue
        txt = str(t.get("text") or "")
        dec = decode_sash_code(txt)
        if dec:
            # Override default SXS prefix on `W-n digits` tags using the nearest standalone series token (`SXF`/`SXD`/etc.)
            txt_nfkc = unicodedata.normalize("NFKC", txt).strip().upper()
            m_wtag = re.match(r"^W-?\d{1,2}[\s/:]+(\d{5,6})$", txt_nfkc)
            if m_wtag:
                dig_w = m_wtag.group(1)
                near_ser = None
                best_ser_d = 650.0
                for s_src_t, sx_t, sy_t, s_tok in standalone_series_pts:
                    if s_src_t == src:
                        d_ser = math.hypot(sx_t - tx_c, sy_t - ty_c)
                        if d_ser <= best_ser_d:
                            best_ser_d = d_ser
                            near_ser = s_tok
                if near_ser:
                    re_dec = decode_sash_code(f"{near_ser}-{dig_w}")
                    if re_dec:
                        re_dec["raw"] = txt.strip()
                        dec = re_dec

            # Map raw coordinates into matching story frame
            st_hit = None
            rx, ry = tx_c, ty_c
            best_frame_d = 1e12
            for st_c, rbb_c, off_c in story_raw_frames:
                if str(st_c.get("sourceFile") or "") != src:
                    continue
                if rbb_c[0] <= tx_c <= rbb_c[2] and rbb_c[1] <= ty_c <= rbb_c[3]:
                    cx_f = 0.5 * (rbb_c[0] + rbb_c[2])
                    cy_f = 0.5 * (rbb_c[1] + rbb_c[3])
                    df = math.hypot(tx_c - cx_f, ty_c - cy_f)
                    if df < best_frame_d:
                        best_frame_d = df
                        st_hit = st_c
                        rx, ry = tx_c + off_c[0], ty_c + off_c[1]

            digits = re.sub(r"\D", "", str(dec.get("code") or ""))
            # Spatial + digit deduplication against Step 1 matched geometry sashes
            if st_hit is not None and digits:
                sid_hit = str(st_hit.get("id") or "1F")
                dup_step1 = any(
                    str(s1.get("story") or "") == sid_hit
                    and re.sub(r"\D", "", str(s1.get("code") or "")) == digits
                    and s1.get("at")
                    and len(s1["at"]) >= 2
                    and math.hypot(float(s1["at"][0]) - rx, float(s1["at"][1]) - ry) <= 2400.0
                    for s1 in step1_sashes
                )
                if dup_step1:
                    continue

            pos_key = (src, int(round(tx_c / 100.0)), int(round(ty_c / 100.0)), dec["code"])
            if pos_key in seen_sash_pos or (
                matched_openings_used
                and st_hit is None
                and any(s.get("code") == dec["code"] and s.get("matchedGeometry") for s in sashes)
            ):
                continue
            seen_sash_pos.add(pos_key)
            if src:
                dec["sourceFile"] = src

            # Spatial room & orientation attribution for unmatched exterior window tags
            if st_hit is not None:
                sid_hit = str(st_hit.get("id") or "1F")
                dec["story"] = sid_hit
                dec["at"] = [round(rx, 1), round(ry, 1)]
                bb_hit = st_hit.get("bbox")
                if bb_hit and len(bb_hit) == 4:
                    bx0, by0, bx1, by1 = [float(v) for v in bb_hit]
                    edge_cands = [
                        (abs(ry - by0), (0.0, -1.0)),
                        (abs(ry - by1), (0.0, 1.0)),
                        (abs(rx - bx0), (-1.0, 0.0)),
                        (abs(rx - bx1), (1.0, 0.0)),
                    ]
                    out_vx, out_vy = min(edge_cands, key=lambda item: item[0])[1]
                    n_ang = float(st_hit.get("northAngleDeg") or 90.0)
                    rot_r = math.radians(90.0 - n_ang)
                    rvx = out_vx * math.cos(rot_r) - out_vy * math.sin(rot_r)
                    rvy = out_vx * math.sin(rot_r) + out_vy * math.cos(rot_r)
                    cw_n = (90.0 - math.degrees(math.atan2(rvy, rvx))) % 360.0
                    ori_hit = "N" if (cw_n < 45.0 or cw_n >= 315.0) else ("E" if cw_n < 135.0 else ("S" if cw_n < 225.0 else "W"))
                    dec["orientation"] = ori_hit
                    extra_step2_win_by_ori[ori_hit] = extra_step2_win_by_ori.get(ori_hit, 0.0) + float(dec.get("area_m2") or 0.0)
                st_rooms_hit = [
                    rm for rm in (st_hit.get("rooms") or [])
                    if str(rm.get("zoneKind") or "") != "exterior" and rm.get("bbox") and len(rm["bbox"]) == 4
                ]
                if st_rooms_hit:
                    def _rm_bb_dist(rm_item: dict[str, Any]) -> float:
                        rb = rm_item["bbox"]
                        dx_r = max(float(rb[0]) - rx, 0.0, rx - float(rb[2]))
                        dy_r = max(float(rb[1]) - ry, 0.0, ry - float(rb[3]))
                        return math.hypot(dx_r, dy_r)
                    near_rm = min(st_rooms_hit, key=_rm_bb_dist)
                    if _rm_bb_dist(near_rm) <= 2200.0:
                        dec["ownerRoomRef"] = near_rm.get("ref")

            spec = lookup_sash_spec(dec["code"], win_overrides, series=sash_series, solar_type=solar_type)
            if spec:
                dec["u_W_m2K"] = spec["u"]
                dec["etaC"] = spec["etaC"]
                dec["etaH"] = spec["etaH"]
                dec["series"] = spec["series"]
                dec["uSource"] = spec["source"]
            else:
                dec["u_W_m2K"] = None
                dec["etaC"] = eta_window_default
                dec["etaH"] = eta_window_default
                if dec["code"] not in missing_codes:
                    missing_codes.append(dec["code"])
                if strict_win:
                    diagnostics.append({
                        "level": "warning",
                        "code": "MISSING_WINDOW_U",
                        "message": f"개별 창호 U값 미확인 ({dec['code']}, {dec['w_m']}x{dec['h_m']}m)",
                        "sash": dec,
                    })
            sashes.append(dec)

    if strict_win and missing_codes:
        existing_codes = {d.get("sash", {}).get("code") for d in diagnostics if d.get("code") == "MISSING_WINDOW_U"}
        for s in sashes:
            if s.get("u_W_m2K") is None and s["code"] not in existing_codes:
                diagnostics.append({
                    "level": "warning",
                    "code": "MISSING_WINDOW_U",
                    "message": f"개별 창호 U값 미확인 ({s['code']}, {s['w_m']}x{s['h_m']}m)",
                    "sash": s,
                })
                existing_codes.add(s["code"])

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
            eta_window = round(sum(s["area_m2"] * float(s.get("etaC", eta_window_default)) for s in known) / tot_a, 3)
            eta_window_h = round(sum(s["area_m2"] * float(s.get("etaH", eta_window_default)) for s in known) / tot_a, 3)
        else:
            u_window, eta_window, eta_window_h = u_window_default, eta_window_default, eta_window_default
    else:
        u_window, eta_window, eta_window_h = u_window_default, eta_window_default, eta_window_default

    if env and (float(env.get("totalRoofCeilingAreaM2", 0.0)) > 0.0 or float(env.get("totalConditionedFloorAreaM2", 0.0)) > 0.0):
        floor_area_m2 = round(float(env.get("totalConditionedFloorAreaM2", 0.0)), 2)
        by_ori = {k: dict(v) for k, v in (env.get("exteriorWallsByOrientation") or {}).items()}
        reconcile_sashes = (
            len(sashes) >= 4
            and not missing_codes
            and all(str(s.get("orientation") or "") in ("N", "E", "S", "W") for s in sashes)
        )
        if reconcile_sashes:
            sash_area_by_ori: dict[str, float] = {}
            for s_rec in sashes:
                ok_s = str(s_rec["orientation"])
                sash_area_by_ori[ok_s] = sash_area_by_ori.get(ok_s, 0.0) + float(s_rec.get("area_m2") or 0.0)
            door_m2_env = float(env.get("entranceDoorAreaM2", 0.0))
            door_ori_env = str(env.get("entranceDoorOrientation") or "S")
            for ori_k in ("N", "E", "S", "W"):
                entry_o = by_ori.get(ori_k)
                if entry_o is None and ori_k not in sash_area_by_ori:
                    continue
                if entry_o is None:
                    entry_o = by_ori.setdefault(ori_k, {"netWallAreaM2": 0.0, "openingAreaM2": 0.0})
                gross_o = float(
                    entry_o.get("grossAreaM2")
                    or (float(entry_o.get("netWallAreaM2", 0.0)) + float(entry_o.get("openingAreaM2", 0.0)))
                )
                sash_o = float(sash_area_by_ori.get(ori_k, 0.0))
                win_plus_door = min(gross_o, sash_o + (door_m2_env if ori_k == door_ori_env else 0.0))
                entry_o["openingAreaM2"] = round(sash_o, 3)
                entry_o["netWallAreaM2"] = round(max(0.0, gross_o - win_plus_door), 3)
        else:
            for ori_ex, add_a in extra_step2_win_by_ori.items():
                if add_a <= 0.0:
                    continue
                entry_o = by_ori.setdefault(ori_ex, {"netWallAreaM2": 0.0, "openingAreaM2": 0.0})
                entry_o["openingAreaM2"] = round(float(entry_o.get("openingAreaM2", 0.0)) + add_a, 3)
                entry_o["netWallAreaM2"] = round(max(0.0, float(entry_o.get("netWallAreaM2", 0.0)) - add_a), 3)
        net_wall_m2 = sum(float(st.get("netWallAreaM2", 0.0)) for st in by_ori.values())
        opening_m2 = sum(float(st.get("openingAreaM2", 0.0)) for st in by_ori.values())
        upper_roof_m2 = float(env.get("upperRoofAreaM2", 0.0))
        lower_roof_m2 = float(env.get("lowerRoofAreaM2", 0.0))
        roof_m2 = upper_roof_m2 + lower_roof_m2
        overhang_m2 = float(env.get("overhangFloorAreaM2", 0.0))
        foundation_m2 = float(env.get("foundationAreaM2", 0.0))
        vol_m3 = float(env.get("totalConditionedVolumeM3") or (floor_area_m2 * 2.4))
    else:
        views = building_ir.get("views") or []
        rooms = [r for v in views for r in ((v.get("elements") or {}).get("rooms") or [])]
        floor_area_m2 = round(sum(float(r.get("area", 0.0)) for r in rooms), 2)
        stories_fb = (asm.get("stories") or []) if isinstance(asm, dict) else []
        if floor_area_m2 <= 0.0 and stories_fb:
            st_areas: dict[str, float] = {}
            gross_w_acc = 0.0
            vol_acc = 0.0
            for st_obj in stories_fb:
                sid_fb = str(st_obj.get("id") or "1F")
                st_rms = st_obj.get("rooms") or []
                a_sum = sum(float(r.get("areaM2") or r.get("area") or 0.0) for r in st_rms)
                bb_st = st_obj.get("bbox")
                if bb_st and len(bb_st) == 4:
                    bw_m = max(0.0, float(bb_st[2]) - float(bb_st[0])) / 1000.0
                    bh_m = max(0.0, float(bb_st[3]) - float(bb_st[1])) / 1000.0
                    bb_area = bw_m * bh_m
                    if bb_area >= 16.0:
                        a_sum = max(a_sum, bb_area * 0.72) if a_sum < bb_area * 0.45 else min(a_sum, bb_area * 1.08)
                if a_sum <= 0.0:
                    continue
                st_areas[sid_fb] = round(a_sum, 2)
                ch_st_m = float(st_obj.get("ceilingHeightMm") or 2400.0) / 1000.0
                if bb_st and len(bb_st) == 4:
                    raw_perim = 2.0 * (max(0.0, float(bb_st[2]) - float(bb_st[0])) + max(0.0, float(bb_st[3]) - float(bb_st[1]))) / 1000.0
                else:
                    raw_perim = 4.2 * math.sqrt(a_sum)
                min_p = 4.0 * math.sqrt(a_sum)
                perim_st = max(min_p, min(raw_perim, min_p * 1.38))
                gross_w_acc += perim_st * (ch_st_m + 0.30)
                vol_acc += a_sum * ch_st_m

            floor_area_m2 = round(sum(st_areas.values()), 2)
            a_1f = st_areas.get("1F") or (next(iter(st_areas.values())) if st_areas else 0.0)
            a_2f = st_areas.get("2F", 0.0)
            foundation_m2 = round(a_1f, 2)
            upper_roof_m2 = round(a_2f if a_2f > 0.0 else a_1f, 2)
            lower_roof_m2 = round(max(0.0, a_1f - a_2f), 2) if a_2f > 0.0 else 0.0
            roof_m2 = round(upper_roof_m2 + lower_roof_m2, 2)
            overhang_m2 = round(max(0.0, a_2f - a_1f), 2)
            vol_m3 = round(vol_acc if vol_acc > 0.0 else floor_area_m2 * 2.4, 2)
            opening_m2 = round(sum(s["area_m2"] for s in sashes) if sashes else min(gross_w_acc * 0.14, floor_area_m2 * 0.15), 2)
            net_wall_m2 = round(max(gross_w_acc - opening_m2, 0.0), 2)
            ori_win: dict[str, float] = {"N": 0.0, "E": 0.0, "S": 0.0, "W": 0.0}
            if sashes:
                for s in sashes:
                    o_k = str(s.get("orientation") or "S").upper()
                    if o_k not in ori_win:
                        o_k = "S"
                    ori_win[o_k] += float(s.get("area_m2") or 0.0)
            else:
                for o_k, w_sh in (("N", 0.15), ("E", 0.25), ("S", 0.40), ("W", 0.20)):
                    ori_win[o_k] = opening_m2 * w_sh
            by_ori = {
                o_k: {
                    "netWallAreaM2": round(net_wall_m2 * 0.25, 2),
                    "openingAreaM2": round(ori_win[o_k], 2),
                }
                for o_k in ("N", "E", "S", "W")
            }
        else:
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
            vol_m3 = floor_area_m2 * 2.4

    # Recompute foundation A/B comparison on exact foundation_m2 & perimeter
    # Isoperimetric guard: a rectilinear foundation of area A cannot have outer perimeter < 4*sqrt(A).
    # Partial CAD footing extractions (e.g. 8.8m for 44m2) otherwise blow up legacy Foundation B psi > 1.1 W/mK.
    min_rect_perim = 4.0 * math.sqrt(max(foundation_m2, 10.0))
    if fnd_perim_hint < 0.88 * min_rect_perim:
        fnd_perim_hint = round(min_rect_perim * 1.05, 2)
    center_a = max(0.0, foundation_m2 - fnd_perim_hint + 4.0)
    fnd_cmp = calc_foundation_a_and_b(fnd_cfg, fnd_perim_hint, center_a, max(foundation_m2, 10.0), fnd_method_ov)
    if "foundation" not in direct_u and "foundation" not in jww_u_vals:
        if "foundation" in det_spec:
            u_foundation = fnd_cmp["uEquivWM2K"]
        elif isinstance(params.get("insulation"), dict) and "foundation" in params["insulation"]:
            u_foundation = fnd_cmp["uEquivWM2K"]

    # Separate entrance door if detected or provided
    door_area_m2 = float(env.get("entranceDoorAreaM2", 0.0) if env else 0.0)
    door_ori = str(env.get("entranceDoorOrientation", "E") if env else "E")
    if door_area_m2 > 0 and not reconcile_sashes:
        opening_m2 = max(0.0, opening_m2 - door_area_m2)

    envelope_area_m2 = round(net_wall_m2 + opening_m2 + door_area_m2 + roof_m2 + overhang_m2 + foundation_m2, 2)
    q_wall = net_wall_m2 * u_wall
    q_win = opening_m2 * u_window
    q_door = door_area_m2 * u_door
    q_roof = roof_m2 * u_roof
    q_overhang = overhang_m2 * u_overhang
    q_foundation = foundation_m2 * u_foundation
    total_q = round(q_wall + q_win + q_door + q_roof + q_overhang + q_foundation, 1)
    ua_raw = (total_q / envelope_area_m2) if envelope_area_m2 > 0 else 0.0
    ua = _roundup(ua_raw, 2) if envelope_area_m2 > 0 else 0.0
    q_value = round((total_q + 0.35 * 0.5 * vol_m3) / max(floor_area_m2, 1.0), 2) if floor_area_m2 > 0 else 0.0

    # Cooling etaAC & Heating etaAH using MLIT 8-region x 8-orientation tables & eta = 0.034 * U
    nu_c_map = NU_COOLING_TABLE.get(region, NU_COOLING_TABLE[6])
    nu_h_map = NU_HEATING_TABLE.get(region, NU_HEATING_TABLE[6])
    m_c_sum = 0.0
    m_h_sum = 0.0
    for ori in ORIENTATIONS_8:
        st = by_ori.get(ori) or {}
        nu_c = nu_c_map.get(ori, 0.45)
        nu_h = nu_h_map.get(ori, 0.50)
        win_a = float(st.get("openingAreaM2", 0.0))
        wall_a = float(st.get("netWallAreaM2", 0.0))
        m_c_sum += win_a * eta_window * f_c_eave * nu_c
        m_h_sum += win_a * eta_window_h * f_h_eave * nu_h
        m_c_sum += wall_a * (u_wall * OPAQUE_ETA_FACTOR) * nu_c
        m_h_sum += wall_a * (u_wall * OPAQUE_ETA_FACTOR) * nu_h
    if door_area_m2 > 0:
        m_c_sum += door_area_m2 * 0.05 * nu_c_map.get(door_ori, 0.50)
        m_h_sum += door_area_m2 * 0.05 * nu_h_map.get(door_ori, 0.50)
    m_c_sum += roof_m2 * (u_roof * OPAQUE_ETA_FACTOR) * 1.0
    m_h_sum += roof_m2 * (u_roof * OPAQUE_ETA_FACTOR) * 1.0
    eta_ac = _roundup((m_c_sum / envelope_area_m2) * 100.0, 1) if envelope_area_m2 > 0 else 0.0
    eta_ah = _rounddown((m_h_sum / envelope_area_m2) * 100.0, 1) if envelope_area_m2 > 0 else 0.0

    grade = classify_grade(region, ua)

    return {
        "city": city_name,
        "region": region,
        "winterOutdoorC": winter_out,
        "summerOutdoorC": summer_out,
        "floorAreaM2": floor_area_m2,
        "envelopeAreaM2": envelope_area_m2,
        "totalHeatLossWK": total_q,
        "uaRawWM2K": round(ua_raw, 4),
        "uaValueWM2K": ua,
        "qValueWM2K": q_value,
        "etaAC": eta_ac,
        "etaAH": eta_ah,
        "eaveShading": {"overhangMm": eave_mm, "fC": f_c_eave, "fH": f_h_eave},
        "insulationGrade": grade,
        "foundationComparison": fnd_cmp,
        "components": {
            "wall": {"u": round(u_wall, 4), "areaM2": round(net_wall_m2, 2), "qWK": round(q_wall, 2)},
            "window": {"u": round(u_window, 4), "etaC": eta_window, "etaH": eta_window_h, "areaM2": round(opening_m2, 2), "qWK": round(q_win, 2)},
            "door": {"u": round(u_door, 4), "areaM2": round(door_area_m2, 2), "qWK": round(q_door, 2)},
            "roof": {"u": round(u_roof, 4), "upperM2": round(upper_roof_m2, 2), "lowerM2": round(lower_roof_m2, 2), "areaM2": round(roof_m2, 2), "qWK": round(q_roof, 2)},
            "overhangFloor": {"u": round(u_overhang, 4), "areaM2": round(overhang_m2, 2), "qWK": round(q_overhang, 2)},
            "foundation": {"u": round(u_foundation, 4), "areaM2": round(foundation_m2, 2), "qWK": round(q_foundation, 2)},
        },
        "sashes": sashes,
        "diagnostics": diagnostics,
        "detectedSpecs": detected,
        "jwwUTable": jww_u,
        "uSill": round(u_sill, 4),
        "uInterfloor": round(u_interfloor, 4),
    }
