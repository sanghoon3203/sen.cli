"""1:1 Pure-Python BAQOOL Coupled Ventilation & Heat-Balance Solver (`MainFuka` + `MainKanki`).

Ports the verified BAQOOL cell-formula compiler and f32-matched Newton-Raphson / linear-balance
solver (`solver_ext`) into `sen_sim` with zero `openpyxl` or external binary dependency.
Enforces strict Rule 2-1-3 individual window U-value validation (`MissingWindowUError`).
"""
from __future__ import annotations

import json
import math
import struct
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .uvalue import lookup_sash_u

MAX_PASSES = 100
SETTLED = 0.005

FILTER_FACTOR = 0.47

DEFAULT_CONDITIONS: dict[str, Any] = {
    "outdoor_temp": -10.0,
    "heat_source_temp": 32.0,
    "internal_gains": {},
    "grille_filter": False,
}

GRILLE_ALPHA_MAP: dict[str, float] = {
    "150x800": 0.0339,
    "150x800_joto": 0.0339,
    "75x600": 0.0086,
    "75x600_joto": 0.0086,
    "1700_open": 0.0750,
    "yv-15079": 0.0350,
    "yv15079": 0.0350,
    "yv-n15079": 0.0340,
    "yvn15079": 0.0340,
    "yv-7530": 0.0045,
    "yv7530": 0.0045,
    "yv-7560": 0.0086,
    "yv7560": 0.0086,
    "yv-7590": 0.0129,
    "yv7590": 0.0129,
    "yv-150170": 0.0750,
    "yv150170": 0.0750,
    "yv-n150170": 0.0760,
    "yvn150170": 0.0760,
    "1700_half": 0.0570,
    "800_half": 0.0270,
}

DUCT_A_MAP: dict[str, float] = {
    "D45": 0.0201,
    "D60": 0.0328,
    "D75": 0.0800,
    "D105": 0.0575,
    "D140": 0.0747,
}

INTER_H_MAP: dict[str, float] = {"h30": 0.0073, "h40": 0.0097, "h50": 0.0121}


class MissingWindowUError(ValueError):
    """Raised when individual window U-values are missing and fallback is not allowed."""

    def __init__(self, missing: list[dict[str, Any]]):
        self.missing = missing
        lines = [
            "個別窓U値が未確認のため計算を中断します (推測禁止ルール):",
        ]
        for m in missing:
            lines.append(
                f"  - Room {m['room_no']} | {m.get('tag') or '?'} | code={m.get('code') or '?'} | area={m.get('area')} m2"
            )
        super().__init__("\n".join(lines))


def _f32(v: float) -> float:
    return struct.unpack("f", struct.pack("f", float(v)))[0]


@dataclass
class Opening:
    from_room: int
    to_room: int
    area: float
    z: float
    name: str
    n_value: float = 0.0


@dataclass
class HeatInput:
    n: int
    outdoor: float
    watts: bool
    names: list[str]
    set_temp: list[float]
    gain: list[float]
    ka: list[list[float]]


@dataclass
class AirInput:
    n: int
    outdoor: float
    names: list[str]
    openings: list[Opening]
    dummy: int = 0
    faces: int = 1
    fans: int = 0
    n_law: bool = False
    pressure: list[float] | None = None


def validate_spec_windows(
    spec: dict[str, Any],
    *,
    allow_average_fallback: bool = False,
) -> tuple[dict[int, float], list[dict[str, Any]]]:
    """Validate individual window U-values across all rooms in a BAQOOL `house_spec`."""
    u_cfg = spec.get("u_values") or {}
    mode = u_cfg.get("window_mode", "individual")
    if mode != "individual" and not allow_average_fallback:
        raise MissingWindowUError([{"room_no": "*", "tag": "ALL", "code": f"window_mode={mode}", "area": "-"}])

    ext_heat = (spec.get("heat") or {}).get("exterior") or {}
    missing: list[dict[str, Any]] = []
    totals: dict[int, float] = {}
    audit: list[dict[str, Any]] = []

    for rno_key, parts in ext_heat.items():
        rno = int(rno_key)
        win_list = parts.get("windows")
        if win_list is None:
            continue
        room_ua = 0.0
        for w in win_list:
            area = float(w["area"])
            u_val = w.get("u")
            source = "spec"
            if u_val is None and w.get("code"):
                u_val = lookup_sash_u(str(w["code"]))
                source = "catalog"
            if u_val is None:
                missing.append({"room_no": rno, "tag": w.get("tag"), "code": w.get("code"), "area": area})
                continue
            u_f = float(u_val)
            room_ua += area * u_f
            audit.append({
                "room_no": rno,
                "tag": w.get("tag"),
                "code": w.get("code"),
                "area": area,
                "u": u_f,
                "ua": round(area * u_f, 4),
                "source": source,
            })
        totals[rno] = round(room_ua, 5)

    if missing and not allow_average_fallback:
        raise MissingWindowUError(missing)

    if missing and allow_average_fallback:
        avg_u = float((u_cfg.get("table") or {}).get("サッシュ", 1.1))
        for m in missing:
            rno = int(m["room_no"])
            ua = float(m["area"]) * avg_u
            totals[rno] = round(totals.get(rno, 0.0) + ua, 5)
            audit.append({
                "room_no": rno,
                "tag": m.get("tag"),
                "code": m.get("code"),
                "area": m["area"],
                "u": avg_u,
                "ua": round(ua, 4),
                "source": "average_fallback",
            })

    return totals, audit


def _resolve_grille_alpha(item: dict[str, Any], grille_filter: bool) -> float:
    if "alpha_a" in item and item["alpha_a"] is not None:
        base = float(item["alpha_a"])
    else:
        gtype = str(item.get("type", "150x800")).lower().replace("×", "x").strip()
        base = GRILLE_ALPHA_MAP.get(gtype, 0.0339)
    apply_filter = item.get("filter_affected", True) and grille_filter
    return round(base * FILTER_FACTOR, 6) if apply_filter else base


def compile_house_spec(
    spec: dict[str, Any],
    conditions_override: dict[str, Any] | None = None,
    *,
    allow_average_window_u: bool = False,
) -> tuple[HeatInput, AirInput, dict[str, Any]]:
    """Compile BAQOOL `house_spec.json` (+ optional conditions) into `(HeatInput, AirInput, meta)`."""
    window_ua_map, window_audit = validate_spec_windows(spec, allow_average_fallback=allow_average_window_u)

    cond = dict(DEFAULT_CONDITIONS)
    spec_cond = spec.get("conditions") or {}
    cond.update({k: v for k, v in spec_cond.items() if v is not None})
    assumptions = list(spec.get("assumptions") or [])
    if conditions_override:
        cond.update({k: v for k, v in conditions_override.items() if v is not None})
        assumptions.append(f"条件オーバーライド: {json.dumps(conditions_override, ensure_ascii=False)}")

    outdoor = float(cond["outdoor_temp"])
    heat_source_temp = float(cond["heat_source_temp"])
    grille_filter = bool(cond.get("grille_filter", False))
    internal_gains = {int(k): float(v) for k, v in (cond.get("internal_gains") or {}).items() if float(v) != 0.0}
    extra_set_temps = {int(k): float(v) for k, v in (cond.get("set_temps") or {}).items() if float(v) > 0.0}

    rooms = sorted(spec["rooms"], key=lambda r: int(r["no"]))
    n_base = len(rooms)
    if n_base < 1:
        raise ValueError("At least 1 room is required")

    op = spec["openings"]
    duct_specs = list(op.get("ducts") or [])
    ext_chase_ducts = [di for di, d in enumerate(duct_specs) if float(d.get("chase_ua_wk") or 0.0) > 0.0]
    n = n_base + len(ext_chase_ducts)

    lv = spec["levels"]
    fl1 = float(lv.get("fl1_m", 0.545))
    inter_1f_z = float(lv.get("inter_1f_m", round(fl1 + 2.2, 4)))
    has_2f = bool(lv.get("has_2f", False))
    fl2 = float(lv["fl2_m"]) if lv.get("fl2_m") is not None else fl1
    inter_2f_z = float(lv["inter_2f_m"]) if lv.get("inter_2f_m") is not None else inter_1f_z
    if not has_2f and lv.get("fl2_m") is None:
        fl2 = fl1
        inter_2f_z = inter_1f_z

    heights = {
        "O2": float(lv.get("supply_m", 0.1)),
        "O3": float(lv["exhaust_tower_m"]),
        "O4": float(lv.get("supply_out_top_m", 0.3)),
        "O5": float(lv.get("supply_out_bot_m", 0.1)),
        "O6": float(lv.get("foundation_top_m", 0.3)),
        "O7": float(lv.get("foundation_bot_m", 0.1)),
        "O8": fl1,
        "O9": inter_1f_z,
        "O10": fl2,
        "O11": inter_2f_z,
        "return_heights": [float(x) for x in (lv.get("return_heights_m") or [])],
    }

    op = spec["openings"]
    doorless_expanded: list[dict[str, Any]] = []
    for b in op.get("doorless_boundaries") or []:
        strips = int(b.get("strips", 4))
        w = float(b["width"])
        h_total = float(b["height"])
        z_base = float(b.get("z_base", fl1))
        ratio = float(b.get("ratio", 0.7))
        factor = float(b.get("factor", 1.0))
        hs = [float(x) for x in b["strip_heights"]] if b.get("strip_heights") else [h_total / strips] * strips
        z_cur = z_base
        for sh in hs:
            z_mid = round(z_cur + sh / 2.0, 5)
            z_cur += sh
            doorless_expanded.append({
                "name": b.get("name", f"{b['from']}～{b['to']}"),
                "from": int(b["from"]),
                "to": int(b["to"]),
                "alpha_a": round(w * sh * ratio * factor, 6),
                "z": z_mid,
            })

    other_direct: list[dict[str, Any]] = []
    for o in op.get("other") or []:
        aa = (
            float(o["alpha_a"])
            if o.get("alpha_a") is not None
            else float(o["width"]) * float(o["height"]) * float(o.get("ratio", 0.7)) * float(o.get("factor", 1.0))
        )
        other_direct.append({
            "name": o.get("name", "その他開口"),
            "from": int(o["from"]),
            "to": int(o["to"]),
            "alpha_a": aa,
            "z": float(o["z"]),
        })

    return_expanded: list[dict[str, Any]] = []
    for ret in op.get("return_openings") or []:
        if ret.get("kind") == "stair_risers":
            riser_zs = ret.get("heights_m") or heights["return_heights"]
            w = float(ret.get("width", 0.75))
            h = float(ret.get("height", 0.1))
            open_ratio = float(ret.get("opening_ratio", 0.5))
            eff_ratio = float(ret.get("eff_ratio", 0.7))
            for idx, rz in enumerate(riser_zs, start=1):
                return_expanded.append({
                    "name": ret.get("name", f"リタン{idx}段目"),
                    "from": int(ret["from"]),
                    "to": int(ret["to"]),
                    "alpha_a": round(w * h * open_ratio * eff_ratio, 6),
                    "z": float(rz),
                })
        else:
            aa = (
                float(ret["alpha_a"])
                if ret.get("alpha_a") is not None
                else float(ret["width"]) * float(ret["height"]) * float(ret.get("opening_ratio", 0.5)) * float(ret.get("eff_ratio", 0.7))
            )
            return_expanded.append({
                "name": ret.get("name", "リタン開口"),
                "from": int(ret["from"]),
                "to": int(ret["to"]),
                "alpha_a": aa,
                "z": float(ret.get("z", fl1)),
            })

    names = ["外気"] + [r["name"] for r in rooms] + [
        f"風道_{d.get('to', di)}" for di, d in enumerate(duct_specs) if di in ext_chase_ducts
    ]
    set_temp = [0.0] * (n + 1)
    set_temp[2] = heat_source_temp
    for rno, t in extra_set_temps.items():
        if 1 <= rno <= n_base:
            set_temp[rno] = t
    gain = [0.0] * (n + 1)
    for rno, w in internal_gains.items():
        if 1 <= rno <= n_base:
            gain[rno] = w

    u_tbl = spec["u_values"]["table"]
    u_found = float(u_tbl.get("基礎", 0.0))
    u_sill = float(u_tbl.get("土台", 0.286))
    u_wall = float(u_tbl.get("外壁", 0.132))
    u_inter = float(u_tbl.get("階間", 0.0))
    u_win = 1.0 if (spec["u_values"].get("window_mode", "individual") == "individual" or window_ua_map) else float(u_tbl.get("サッシュ", 1.1))
    u_door = float(u_tbl.get("玄関ドア", 1.5))
    u_efl = float(u_tbl.get("外気床", 0.0))
    u_ceil = float(u_tbl.get("天井", 0.146))

    ka = [[0.0] * (n + 1) for _ in range(n + 1)]
    ext_heat = spec["heat"].get("exterior") or {}

    def _eg(val: Any) -> tuple[float, float]:
        if isinstance(val, dict):
            return (
                float(val.get("e", val.get("length", val.get("area", 0.0)))),
                float(val.get("g", val.get("height", val.get("count", 1.0)))),
            )
        if isinstance(val, (list, tuple)) and len(val) == 2:
            return float(val[0]), float(val[1])
        return float(val), 1.0

    for rno_key, parts in ext_heat.items():
        rno = int(rno_key)
        k_sum = 0.0
        if "foundation" in parts:
            e, g = _eg(parts["foundation"])
            k_sum += (e * g) * u_found
        if "sill" in parts:
            e, g = _eg(parts["sill"])
            k_sum += round(e * g * u_sill, 4)
        win_eg = (window_ua_map[rno], 1.0) if rno in window_ua_map else (_eg(parts["window"]) if "window" in parts else (0.0, 1.0))
        door_eg = _eg(parts["door"]) if "door" in parts else (0.0, 1.0)
        if "wall" in parts:
            e, g = _eg(parts["wall"])
            k_sum += round(((e * g) - (win_eg[0] * win_eg[1]) - (door_eg[0] * door_eg[1])) * u_wall, 4)
        if "interfloor" in parts:
            e, g = _eg(parts["interfloor"])
            k_sum += round(e * g * u_inter, 4)
        if win_eg[0] > 0:
            k_sum += round(win_eg[0] * win_eg[1] * u_win, 4)
        if door_eg[0] > 0:
            k_sum += round(door_eg[0] * door_eg[1] * u_door, 4)
        if "ext_floor" in parts:
            e, g = _eg(parts["ext_floor"])
            k_sum += round(e * g * u_efl, 4)
        if "ceiling" in parts:
            e, g = _eg(parts["ceiling"])
            k_sum += round(e * g * u_ceil, 4)
        ka[0][rno] = k_sum

    pair_totals: dict[tuple[int, int], float] = defaultdict(float)
    pair_u: dict[tuple[int, int], float] = {}
    for item in spec["heat"].get("pairs") or []:
        a, b = sorted((int(item["a"]), int(item["b"])))
        area = float(item["area"]) if ("area" in item and item["area"] is not None) else float(item["e"]) * float(item["g"])
        pair_totals[(a, b)] += area
        pair_u[(a, b)] = float(item.get("u", 2.0))
    for (a, b), area in pair_totals.items():
        ka[a][b] = round(area * pair_u[(a, b)], 4)

    outside = n + 1
    openings: list[Opening] = [
        Opening(int(op["supply"].get("from", 1)), outside, float(op["supply"].get("alpha_a", 0.0104)), heights["O2"], "給気口"),
        Opening(int(op["exhaust"]["from"]), outside, float(op["exhaust"].get("alpha_a", 0.0111)), heights["O3"], "排気口"),
    ]
    sro = op["supply_room_opening"]
    sro_aa = float(sro["width"]) * float(sro["height"]) * float(sro.get("ratio", 0.7)) * float(sro.get("count", 1))
    openings.append(Opening(int(sro.get("from", 1)), int(sro.get("to", 2)), sro_aa, heights["O4"], "給気室開口"))
    openings.append(Opening(int(sro.get("from", 1)), int(sro.get("to", 2)), sro_aa, heights["O5"], "給気室開口"))

    for f in op.get("foundation") or []:
        ratio = float(f.get("ratio", 0.8))
        fh = float(f.get("height", 0.2))
        if not f.get("bottom_only"):
            aa = float(f.get("width_top", f["width"])) * fh * ratio * float(f.get("count_top", f.get("count", 1)))
            if aa > 0:
                openings.append(Opening(int(f["from"]), int(f["to"]), aa, heights["O6"], "基礎開口"))
        if not f.get("top_only"):
            aa = float(f.get("width_bot", f["width"])) * fh * ratio * float(f.get("count_bot", f.get("count", 1)))
            if aa > 0:
                openings.append(Opening(int(f["from"]), int(f["to"]), aa, heights["O7"], "基礎開口"))

    for g in op.get("floor_grilles") or []:
        aa = _resolve_grille_alpha(g, grille_filter) * float(g.get("count", 1))
        openings.append(Opening(int(g["from"]), int(g["to"]), aa, heights["O8"], "床ガラリ(1F)"))

    for items, z_top, z_bot, lbl in [
        (op.get("inter_room_1f") or [], heights["O9"], heights["O8"], "室間開口(1F)"),
        (op.get("inter_room_2f") or [], heights["O11"], heights["O10"], "室間開口(2F)"),
    ]:
        for it in items:
            hc = float(it.get("h_count", 1))
            uc = float(it.get("uc_count", 1))
            if hc > 0:
                openings.append(Opening(int(it["from"]), int(it["to"]), INTER_H_MAP.get(str(it.get("h_type", "h50")), 0.0121) * hc, z_top, lbl))
            if uc > 0:
                openings.append(Opening(int(it["from"]), int(it["to"]), 0.0098 * uc, z_bot, "UC20"))

    duct_audit: list[dict[str, Any]] = []
    ext_chase_cursor = n_base + 1
    for di, d in enumerate(duct_specs):
        loss_f = float(d.get("loss_factor", 0.7))
        if d.get("net_area_m2") is not None:
            a_net = max(0.005, float(d["net_area_m2"]))
            l1 = a_net * 0.7
            l2 = a_net * 0.7
        elif d.get("fukashi_width_m") is not None and d.get("fukashi_depth_m") is not None:
            fw = float(d["fukashi_width_m"])
            fd = float(d["fukashi_depth_m"])
            studs = float(d.get("stud_count", max(0, int(fw / 0.91))))
            p_ded = float(d.get("pipe_deduction_m2", 0.0))
            a_net = max(0.005, fw * fd - 0.045 * fd * studs - p_ded)
            l1 = a_net * 0.7
            l2 = a_net * 0.7
        else:
            d_aa = DUCT_A_MAP.get(str(d.get("duct_code", "D105")), 0.0575)
            l1 = d_aa * float(d.get("count_a1", 1))
            l2 = d_aa * float(d.get("count_a2", 1))
            a_net = round(l1 / 0.7, 4)

        l3 = _resolve_grille_alpha({"type": d.get("grille_type", "150x800"), "alpha_a": d.get("alpha_a3")}, grille_filter)
        tot = (1.0 / math.sqrt(1.0 / max(l1 * l1, 1e-12) + 1.0 / max(l2 * l2, 1e-12) + 1.0 / max(l3 * l3, 1e-12))) * loss_f
        c_ua = float(d.get("chase_ua_wk") or 0.0)
        chase_node = None
        if c_ua > 0.0 and di in ext_chase_ducts:
            chase_node = ext_chase_cursor
            ext_chase_cursor += 1
            ka[0][chase_node] = round(c_ua, 4)
            # Two series legs each sqrt(2)*tot keep net airflow resistance identical to single opening `tot`
            seg_aa = tot * math.sqrt(2.0)
            z_mid = (heights["O8"] + heights["O10"]) * 0.5
            openings.append(Opening(int(d["from"]), chase_node, seg_aa, z_mid, "風道(外皮側入口)"))
            openings.append(Opening(chase_node, int(d["to"]), seg_aa, heights["O10"], "風道(外皮側出口)"))
        else:
            openings.append(Opening(int(d["from"]), int(d["to"]), tot, heights["O10"], "風道"))

        duct_audit.append({
            "from": int(d["from"]),
            "to": int(d["to"]),
            "ductCode": str(d.get("duct_code", "D105")),
            "netAreaM2": round(a_net, 4),
            "pass008": a_net >= 0.08,
            "lossFactor": loss_f,
            "effAlphaA": round(tot, 5),
            "chaseUaWK": round(c_ua, 4),
            "chaseNode": chase_node,
        })

    for e in doorless_expanded + other_direct + return_expanded:
        openings.append(Opening(int(e["from"]), int(e["to"]), round(float(e["alpha_a"]), 4), float(e["z"]), e.get("name", "その他開口")))

    meta = {
        "project_name": spec.get("project_name"),
        "rooms": n_base,
        "total_nodes": n,
        "conditions_used": {
            "outdoor_temp": outdoor,
            "heat_source_temp": heat_source_temp,
            "internal_gains": internal_gains,
            "grille_filter": grille_filter,
        },
        "window_audit": window_audit,
        "duct_audit": duct_audit,
        "assumptions": assumptions,
    }
    return (
        HeatInput(n=n, outdoor=outdoor, watts=True, names=names, set_temp=set_temp, gain=gain, ka=ka),
        AirInput(n=n, outdoor=outdoor, names=names + ["屋外"], openings=openings),
        meta,
    )


def solve_heat(h: HeatInput, qr: list[list[float]]) -> tuple[list[float], list[float], float]:
    n = h.n
    k = 0.86 if h.watts else 1.0
    tr = [0.0] * (n + 1)
    tr[0] = h.outdoor
    ka0 = [[0.0] * (n + 1) for _ in range(n + 1)]
    ht = [0.0] * (n + 1)
    si = [0] * (n + 1)
    si[0] = 1
    pp = [0]
    for i in range(1, n + 1):
        tr[i] = h.set_temp[i]
        ht[i] = _f32(h.gain[i] * k)
        si[i] = 1 if tr[i] > 0.0 else 0
        if si[i] == 0:
            pp.append(i)
    nn = len(pp) - 1
    for i in range(n):
        for j in range(i + 1, n + 1):
            v = _f32(h.ka[i][j] * k)
            ka0[i][j] = v
            ka0[j][i] = v

    ak = [[0.0] * (n + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        for j in range(n + 1):
            if i != j:
                ak[i][j] = ka0[i][j] + qr[i][j] * 0.3

    bb = [[0.0] * (nn + 1) for _ in range(nn + 1)]
    cc = [0.0] * (nn + 1)
    for ii in range(1, nn + 1):
        i = pp[ii]
        for j in range(n + 1):
            bb[ii][ii] += ak[i][j]
            cc[ii] += ak[j][i] * tr[j] * si[j]
        cc[ii] += ht[i]
    for ii in range(1, nn + 1):
        for ij in range(1, nn + 1):
            if ii != ij:
                bb[ii][ij] = -ak[pp[ij]][pp[ii]]

    if nn > 0:
        for i in range(1, nn + 1):
            big = max(abs(bb[i][j]) for j in range(1, nn + 1))
            if big == 0.0:
                raise RuntimeError(f"E_SIM_SINGULAR: room {pp[i]} has no heat path")
            cc[i] /= big
            for j in range(1, nn + 1):
                bb[i][j] /= big
        for kk in range(1, nn):
            piv = bb[kk][kk]
            if piv == 0.0:
                raise RuntimeError("E_SIM_SINGULAR: heat balance")
            for j in range(kk, nn + 1):
                bb[kk][j] /= piv
            cc[kk] /= piv
            for i in range(kk + 1, nn + 1):
                qf = _f32(bb[i][kk])
                for j in range(kk + 1, nn + 1):
                    bb[i][j] -= qf * bb[kk][j]
                cc[i] -= qf * cc[kk]
        if bb[nn][nn] == 0.0:
            raise RuntimeError("E_SIM_SINGULAR: heat balance")
        cc[nn] /= bb[nn][nn]
        for l in range(1, nn):
            kk = nn - l
            for i in range(1, kk + 1):
                cc[i] -= cc[kk + 1] * bb[i][kk + 1]
        for i in range(1, nn + 1):
            tr[pp[i]] = cc[i]

    loads = [0.0] * (n + 1)
    total = 0.0
    for i in range(1, n + 1):
        if si[i] != 0:
            ld = 0.0
            for j in range(n + 1):
                ld = _f32(ld - ak[j][i] * tr[j] + ak[i][j] * tr[i])
            ld = _f32(ld - ht[i])
            loads[i] = ld
            total = _f32(total + ld)

    return tr[1 : n + 1], [loads[i] / k for i in range(1, n + 1)], total / k


def _gausu(b: list[list[float]], n: int) -> None:
    for i in range(1, n + 1):
        piv = b[i][i]
        if piv == 0.0:
            raise RuntimeError(f"E_SIM_SINGULAR: room {i} has no opening with pressure difference")
        for j in range(1, n + 2):
            if i != j:
                b[i][j] /= piv
        b[i][i] = 1.0
        for l in range(1, n + 1):
            if l != i:
                w = b[l][i]
                for j in range(1, n + 2):
                    b[l][j] -= b[i][j] * w


def solve_airflow(a: AirInput, temps: list[float]) -> tuple[list[list[float]], list[dict[str, Any]], int]:
    n = a.n + a.dummy
    faces = max(a.faces, 1)
    m = faces + a.fans
    nm = n + m
    tr0 = [0.0] * (nm + 2)
    tr0[0] = a.outdoor
    for i in range(1, a.n + 1):
        tr0[i] = temps[i - 1]
    p = [0.0] * (nm + 2)
    if a.pressure:
        for j in range(n + 1, min(nm + 1, len(a.pressure))):
            p[j] = a.pressure[j]

    no: list[int] = [0]
    nk: list[int] = [0]
    ll: list[int] = [0]
    ar: list[float] = [0.0]
    zv: list[float] = [0.0]
    nnv: list[float] = [0.0]
    names: list[str] = [""]
    twins: list[bool] = [False]
    for o in a.openings:
        li = len(no)
        no.append(o.from_room); nk.append(o.to_room); ar.append(o.area); zv.append(o.z); names.append(o.name)
        if o.from_room > n or o.to_room > n:
            ll.append(0); nnv.append(_f32(o.n_value)); twins.append(False)
        else:
            ll.append(li + 1); nnv.append(_f32(o.n_value + 1.0)); twins.append(False)
            no.append(o.to_room); nk.append(o.from_room); ar.append(o.area); zv.append(o.z); names.append(o.name)
            ll.append(li); nnv.append(_f32(o.n_value)); twins.append(True)
    kabe = len(no) - 1

    pt = [0.0] * (kabe + 1)
    for l in range(1, kabe + 1):
        if tr0[0] != tr0[no[l]]:
            pt[l] = 353.25 * zv[l] * (1.0 / (tr0[0] + 273.16) - 1.0 / (tr0[no[l]] + 273.16))

    q = [0.0] * (kabe + 1)
    count = 0
    while True:
        count += 1
        qx = [0.0] * (nm + 2)
        b = [[0.0] * (nm + 2) for _ in range(nm + 2)]
        for l in range(1, kabe + 1):
            i, j = no[l], nk[l]
            nnt = 2.0 if nnv[l] == 0.0 else float(nnv[l])
            pj = p[j] + pt[ll[l]]
            pi = p[i] + pt[l]
            ss = 1.0 if pj > pi else -1.0
            dp = abs(pj - pi)
            if dp != 0.0:
                if a.n_law:
                    al = 4.0 * ar[l] * ss * (dp ** (1.0 / nnt))
                    al2 = _f32(4.0 * ar[l] / nnt * (dp ** (1.0 / nnt - 1.0)))
                else:
                    sq = math.sqrt(dp)
                    al = 4.0 * ar[l] * ss * sq
                    al2 = _f32(4.0 * ar[l] / 2.0 / sq)
                q[l] = _f32(3600.0 * al)
                qx[i] += q[l]
                b[i][n + 1] -= q[l]
                g = _f32(3600.0 * al2)
                b[i][i] += g
                if j <= n and j != i:
                    b[i][j] -= g
            else:
                q[l] = 0.0
                # Laminar zero-dP regularization keeps dead-end crawlspace nodes non-singular with zero flow
                g_reg = _f32(3600.0 * 4.0 * ar[l] * 0.05)
                b[i][i] += g_reg
                if j <= n and j != i:
                    b[i][j] -= g_reg
        again = any(
            (abs(qx[i]) > 0.3 and count < 10)
            or (abs(qx[i]) > 0.5 and count < 15)
            or (abs(qx[i]) > 0.8 and count < 20)
            for i in range(1, n + 1)
        )
        if not again:
            break
        _gausu(b, a.n)
        for i in range(1, n + 1):
            p[i] -= 0.5 * b[i][n + 1]

    qr = [[0.0] * (n + 1) for _ in range(n + 1)]
    flows = []
    idx_out = 0
    for l in range(1, kabe + 1):
        i, j = no[l], nk[l]
        if q[l] > 0.0 and j <= n and i <= n:
            qr[j][i] = _f32(qr[j][i] + q[l])
        if q[l] > 0.0 and j > n and i <= n:
            qr[0][i] = _f32(qr[0][i] + q[l])
        if q[l] < 0.0 and j > n and i <= n:
            qr[i][0] = _f32(qr[i][0] - q[l])
        if not twins[l]:
            idx_out += 1
            src, dst = (j, i) if q[l] >= 0.0 else (i, j)
            r_src = 0 if src > n else src
            r_dst = 0 if dst > n else dst
            flows.append({
                "index": idx_out,
                "name": names[l],
                "from": r_src,
                "fromName": a.names[src] if src < len(a.names) else "外気",
                "to": r_dst,
                "toName": a.names[dst] if dst < len(a.names) else "外気",
                "m3h": round(abs(q[l]), 1),
            })
    return qr, flows, count


def solve_converged(
    h: HeatInput,
    a: AirInput,
    *,
    input_label: str = "baqool_solver",
    max_passes: int = MAX_PASSES,
    settled: float = SETTLED,
) -> dict[str, Any]:
    """Run coupled MainFuka + MainKanki passes until max room temperature change < settled."""
    qr = [[0.0] * (h.n + 1) for _ in range(h.n + 1)]
    prev: list[float] | None = None
    change = math.inf
    passes = 0
    temps, loads, total, flows, air_iter = [], [], 0.0, [], 0
    while passes < max_passes:
        temps, loads, total = solve_heat(h, qr)
        qr_new, flows, air_iter = solve_airflow(a, temps)
        passes += 1
        if prev is not None:
            change = max(abs(x - y) for x, y in zip(temps, prev))
        prev = list(temps)
        if change < settled:
            qr = qr_new
            break
        if passes >= 18:
            qr = [[0.5 * qr[i][j] + 0.5 * qr_new[i][j] for j in range(h.n + 1)] for i in range(h.n + 1)]
        else:
            qr = qr_new

    rooms_out = []
    for i in range(1, h.n + 1):
        entry: dict[str, Any] = {"no": i, "name": h.names[i], "temp": round(temps[i - 1], 2)}
        if h.set_temp[i] > 0.0:
            entry["heated"] = True
            entry["load"] = round(loads[i - 1], 1)
        rooms_out.append(entry)

    return {
        "schema": "baqool-sim/1",
        "solver": "sen_sim_baqool_solver",
        "input": input_label,
        "units": "W" if h.watts else "kcal/h",
        "outdoorTemp": h.outdoor,
        "passes": passes,
        "converged": change < settled,
        "lastChange": round(change, 4) if math.isfinite(change) else None,
        "airflowIterations": air_iter,
        "heatingLoad": round(total, 1),
        "rooms": rooms_out,
        "openings": flows,
    }


def solve_house_spec(
    spec: dict[str, Any],
    conditions_override: dict[str, Any] | None = None,
    *,
    allow_average_window_u: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compile and solve a BAQOOL `house_spec.json` cleanly, returning `(sim_result, meta)`."""
    h_in, a_in, meta = compile_house_spec(
        spec, conditions_override, allow_average_window_u=allow_average_window_u
    )
    res = solve_converged(h_in, a_in, input_label=str(spec.get("project_name") or "house_spec"))
    base_n = int(meta.get("rooms") or len(res["rooms"]))
    if len(res["rooms"]) > base_n:
        res["chaseNodes"] = res["rooms"][base_n:]
        res["rooms"] = res["rooms"][:base_n]
    return res, meta


def solve_required_heat_source_temp(
    spec: dict[str, Any],
    *,
    target_habitable_c: float = 23.0,
    target_nonhab_c: float = 20.0,
    min_c: float = 26.0,
    max_c: float = 36.0,
    allow_average_window_u: bool = False,
) -> dict[str, Any]:
    """Find minimum heat-source setpoint (0.5C precision) achieving `target_habitable_c`."""
    hab_nos = {
        int(r["no"]) for r in spec.get("rooms") or []
        if r.get("floor") in ("1F", "2F", "3F") and r.get("zone_kind", "habitable") == "habitable"
    }
    nonhab_nos = {
        int(r["no"]) for r in spec.get("rooms") or []
        if r.get("floor") in ("1F", "2F", "3F") and r.get("zone_kind") in ("non-habitable", "bath", "stair")
    }

    def _eval(t_set: float) -> tuple[float, float, float, float, dict[str, Any]]:
        sim, _ = solve_house_spec(
            spec,
            {"heat_source_temp": round(t_set, 1)},
            allow_average_window_u=allow_average_window_u,
        )
        t_map = {int(r["no"]): float(r["temp"]) for r in sim["rooms"]}
        h_temps = [t_map[no] for no in hab_nos if no in t_map]
        nh_temps = [t_map[no] for no in nonhab_nos if no in t_map]
        h_min = min(h_temps) if h_temps else 0.0
        h_spread = (max(h_temps) - h_min) if h_temps else 0.0
        nh_min = min(nh_temps) if nh_temps else h_min
        return h_min, nh_min, h_spread, float(sim["heatingLoad"]), sim

    lo_step = int(round(min_c * 2))
    hi_step = int(round(max_c * 2))
    best = None
    best_max = _eval(hi_step / 2.0)
    if best_max[0] < target_habitable_c:
        req_c = max_c
        res_tuple = best_max
        achievable = False
    else:
        achievable = True
        l_idx, r_idx = lo_step, hi_step
        res_tuple = best_max
        while l_idx <= r_idx:
            mid = (l_idx + r_idx) // 2
            cur = _eval(mid / 2.0)
            if cur[0] >= target_habitable_c:
                best = (mid / 2.0, cur)
                r_idx = mid - 1
            else:
                l_idx = mid + 1
        req_c, res_tuple = best if best is not None else (max_c, best_max)

    h_min, nh_min, h_spread, load_w, _ = res_tuple
    if load_w <= 5200.0:
        ac_class = "6.0 kW以上 (三菱製・寒冷地用・ワイヤードリモコン)"
    else:
        ac_class = "6.0 kW×2台増設 または 7.1 kW以上 (三菱製・寒冷地用)"

    return {
        "targetHabitableC": target_habitable_c,
        "targetNonHabitableC": target_nonhab_c,
        "requiredHeatSourceTempC": round(req_c, 1),
        "achievableAtMax": achievable,
        "habitableMinC": round(h_min, 2),
        "nonHabitableMinC": round(nh_min, 2),
        "habitableSpreadC": round(h_spread, 2),
        "heatingLoadW": round(load_w, 1),
        "suggestedAcCapacity": ac_class,
    }
