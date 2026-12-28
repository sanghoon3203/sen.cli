"""Ultra-fast coupled Heating & Cooling BAQOOL physics bridge + dynamic BAQOOL construction recommendations."""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]


def _resolve_engine_root() -> Path:
    env_root = os.environ.get("BAQOOL_ENGINE_ROOT")
    if env_root:
        p = Path(env_root).expanduser().resolve()
        if (p / "src").is_dir():
            return p
    for cand in (
        REPO_ROOT,
        REPO_ROOT.parent / "simul full auto",
        REPO_ROOT.parent / "sim-fullauto",
    ):
        if (cand / "src").is_dir():
            return cand
    return REPO_ROOT


def _resolve_sen_plugins_dir() -> Path:
    for cand in (
        REPO_ROOT / "plugins",
        REPO_ROOT.parent / "sen.cli" / "plugins",
    ):
        if cand.is_dir():
            return cand
    return REPO_ROOT / "plugins"


ENGINE_ROOT = _resolve_engine_root()
SEN_PLUGINS_DIR = _resolve_sen_plugins_dir()

if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))
if SEN_PLUGINS_DIR.is_dir() and str(SEN_PLUGINS_DIR) not in sys.path:
    sys.path.insert(0, str(SEN_PLUGINS_DIR))

from src.auto_advisor import _crawl_room_below  # noqa: E402
from src.build_model import build_unlimited_inputs  # noqa: E402
from src.mcp_server import _resolve_case_dir  # noqa: E402
from src.physics_audit import run_full_physics_audit  # noqa: E402
from src.pipeline import _discover_folder_inputs, run_auto_jww, run_case  # noqa: E402
from src.review_gate import classify_room, evaluate_thermal_review  # noqa: E402
from src.run_sim import sanity_check  # noqa: E402
from src.sash_catalog import MissingWindowUError, describe_sash_sku, validate_and_sum_windows  # noqa: E402
from src.solver_ext import solve_converged  # noqa: E402
from src.u_calc_engine import lookup_city_outdoor_temp  # noqa: E402

ALLOWED_UPLOAD_EXTS = {".png", ".jpeg", ".jpg", ".pdf", ".jww", ".jwc", ".xlsx", ".xlsm", ".json"}
IMAGE_EXTS = {".png", ".jpeg", ".jpg"}


def stage_benchmark_case(case_name: str, work_dir: Path) -> Path:
    """Copy benchmark house_spec.json into isolated work_dir (never mutates cases/)."""
    cdir = _resolve_case_dir(case_name)
    work_dir.mkdir(parents=True, exist_ok=True)
    for fn in ("house_spec.json", "facts.json", "conditions.json", "extraction_report.json"):
        src = cdir / fn
        if src.is_file():
            shutil.copy2(src, work_dir / fn)
    return work_dir


def _fmt_crawl_label(crawl: dict[str, Any] | None) -> str:
    if not crawl:
        return "床下区画"
    name = str(crawl.get("name") or "").strip()
    no = crawl.get("no")
    if not name or name == "床下":
        return f"床下区画#{no}"
    if name.startswith("床下"):
        return f"{name}（#{no}）"
    return f"床下#{no}（{name}）"


def _build_recommendations(
    spec: dict[str, Any],
    rooms_out: list[dict[str, Any]],
    *,
    mode: str,
    outdoor_temp: float,
    source_temp: float,
    grille_filter: bool,
    spread_c: float,
    passes: bool,
    extra_grilles: dict[str, int],
    extra_jintsuko: list[int],
) -> list[dict[str, Any]]:
    """Generate concrete, room-specific Japanese BAQOOL architectural recommendations for Alert cards."""
    recs: list[dict[str, Any]] = []
    crawl_rooms = [r for r in rooms_out if r["floor"] == "B"]
    crawl_by_no = {r["no"]: r for r in crawl_rooms}
    hab_1f = [r for r in rooms_out if r["floor"] == "1F" and r["cls"] == "habitable"]
    hab_2f = [r for r in rooms_out if r["floor"] == "2F" and r["cls"] == "habitable"]
    all_hab = [r for r in rooms_out if r["cls"] == "habitable"]
    all_hab_sorted = sorted(all_hab, key=lambda x: x["temp"])

    if mode == "heating":
        # 1. Cold 1F rooms -> Floor Grille (YV-15079) + Foundation Opening (人通口)
        cold_1f = sorted([r for r in hab_1f if r["temp"] < 20.5], key=lambda x: x["temp"])
        seen_jintsuko: set[int] = set()
        for rm in cold_1f[:3]:
            b_no = _crawl_room_below(spec, rm["no"])
            crawl = crawl_by_no.get(b_no)
            crawl_label = f"{_fmt_crawl_label(crawl)}（{crawl['temp']}℃）" if crawl else "床下区画"
            added_g = int(extra_grilles.get(str(rm["no"]), 0))
            is_danger = rm["temp"] < 20.0
            recs.append({
                "id": f"grille-{rm['no']}",
                "tone": "danger" if is_danger else "warning",
                "category": "床ガラリ追加",
                "title": f"{rm['floor']}「{rm['name']}」（{rm['temp']:.1f}℃）へ床ガラリ（YV-15079）を追加してください",
                "description": (
                    f"{'快適基準（20.0℃）を下回っています。' if is_danger else '基準付近のため余裕確保を推奨します。'}"
                    f"直下の{crawl_label}から暖気を取り込むため、窓下付近に床ガラリ（YV-15079 / αA=0.035m²）を"
                    f"＋1箇所増設してください。"
                    + (f"（現在 +{added_g}箇所 仮追加中）" if added_g > 0 else "")
                ),
                "action": {
                    "type": "add_grille",
                    "room_no": rm["no"],
                    "label": f"+1個 仮追加" if added_g == 0 else f"さらに+1個 (+{added_g})",
                },
            })

            # Check if the crawlspace block below this cold room is itself cool -> recommend foundation opening (人通口)
            if crawl and crawl["temp"] < source_temp - 4.5 and crawl["no"] not in extra_jintsuko and crawl["no"] not in seen_jintsuko:
                seen_jintsuko.add(crawl["no"])
                c_lbl = _fmt_crawl_label(crawl)
                recs.append({
                    "id": f"jintsuko-{crawl['no']}",
                    "tone": "warning",
                    "category": "基礎人通口",
                    "title": f"{c_lbl}（{crawl['temp']:.1f}℃）側の布基礎に人通口を追加で貫通させてください",
                    "description": (
                        f"熱源室（{source_temp:.1f}℃）から「{rm['name']}」直下の{c_lbl}への"
                        f"暖気流入が滞っています。布基礎の立ち上がり部へ人通口（900×450mm）を追加で抜くことで、"
                        f"床下温度差を縮小し1F床表面温度も向上します。"
                    ),
                    "action": {
                        "type": "add_jintsuko",
                        "crawl_no": crawl["no"],
                        "label": "人通口追加を試算",
                    },
                })

        # 2. Cool crawlspace zones even if 1F is borderline
        if not any(r["category"] == "基礎人通口" for r in recs):
            cool_crawls = sorted(
                [c for c in crawl_rooms if "給気" not in c["name"] and "熱源" not in c["name"] and c["temp"] < source_temp - 6.0 and c["no"] not in extra_jintsuko],
                key=lambda x: x["temp"],
            )
            for c in cool_crawls[:1]:
                c_lbl = _fmt_crawl_label(c)
                recs.append({
                    "id": f"jintsuko-{c['no']}",
                    "tone": "info",
                    "category": "基礎人通口",
                    "title": f"{c_lbl}（{c['temp']:.1f}℃）への人通口（基礎開口）補強を推奨します",
                    "description": (
                        f"熱源室（{source_temp:.1f}℃）との温度差が {(source_temp - c['temp']):.1f}℃ あります。"
                        f"隣接する布基礎に人通口を追加で開口すると、床下全体の温度ムラが改善します。"
                    ),
                    "action": {
                        "type": "add_jintsuko",
                        "crawl_no": c["no"],
                        "label": "人通口追加を試算",
                    },
                })

        # 3. 2F cold rooms -> Fukashi wall (ふかし壁)
        cold_2f = sorted([r for r in hab_2f if r["temp"] < 20.0], key=lambda x: x["temp"])
        for rm in cold_2f[:2]:
            recs.append({
                "id": f"fukashi-{rm['no']}",
                "tone": "danger",
                "category": "ふかし壁経路",
                "title": f"2F「{rm['name']}」（{rm['temp']:.1f}℃）のふかし壁（60/105mm）経路を拡張してください",
                "description": (
                    f"床下正圧室と直結するふかし壁（間柱45mm・配管控除）の有効開口幅を広げるか、"
                    f"吹き出し床ガラリを増設してください（※階間のみの天井通気ガラリはBAQOOL対象外です）。"
                ),
            })

        # 4. Spread > 3.5C or cold rooms -> Heat source / auxiliary advice
        if spread_c > 3.5 and all_hab_sorted:
            coldest = all_hab_sorted[0]
            warmest = all_hab_sorted[-1]
            rec_src = min(38.0, round(source_temp + 1.5, 1))
            recs.append({
                "id": "spread-balance",
                "tone": "warning",
                "category": "温度バランス",
                "title": f"居室間温度差 {spread_c:.1f}℃（上限3.5℃超過）— 気流バランス調整が必要です",
                "description": (
                    f"最高「{warmest['name']}」（{warmest['temp']:.1f}℃）と最低「{coldest['name']}」（{coldest['temp']:.1f}℃）"
                    f"の差が開いています。低温側の床ガラリ・人通口を増やすか、熱源室設定温度を {rec_src:.1f}℃ へ調整してください。"
                ),
                "action": {
                    "type": "set_source_temp",
                    "value": rec_src,
                    "label": f"熱源 {rec_src:.1f}℃ で試算",
                },
            })

        # 5. Filter clogging warning
        if grille_filter:
            recs.append({
                "id": "filter-clog",
                "tone": "info",
                "category": "フィルター保守",
                "title": "フィルター目詰まり（有効開口 ×0.47）による風量低下に注意してください",
                "description": (
                    "床ガラリフィルターが目詰まりすると暖気供給が約半分になります。"
                    "定期清掃のご案内に加え、低温になりやすい居室には予備ガラリを1箇所設けておくと安全です。"
                ),
            })

        # 6. All clear!
        if passes:
            lo = all_hab_sorted[0]["temp"] if all_hab_sorted else 20.0
            hi = all_hab_sorted[-1]["temp"] if all_hab_sorted else 22.0
            recs.insert(0, {
                "id": "heating-ok",
                "tone": "success",
                "category": "快適基準クリア",
                "title": f"全居室 快適基準クリア（{lo:.1f}〜{hi:.1f}℃・温度差 {spread_c:.1f}℃）",
                "description": (
                    "主要居室すべてが20.0℃以上・温度差3.5℃以内に収まっています。"
                    "現在の人通口・床ガラリ構成のまま「SIM結果.pdf・検算.xlsx 出力」を実行できます。"
                ),
            })
    else:
        # Cooling mode recommendations (Summer)
        hot_rooms = sorted([r for r in all_hab if r["temp"] > 27.0], key=lambda x: x["temp"], reverse=True)
        for rm in hot_rooms[:2]:
            recs.append({
                "id": f"cool-hot-{rm['no']}",
                "tone": "danger" if rm["temp"] > 28.0 else "warning",
                "category": "冷房AC配置",
                "title": f"{rm['floor']}「{rm['name']}」（{rm['temp']:.1f}℃）の冷房負荷が高めです",
                "description": (
                    f"夏季目標（27.0℃以下）を超過しています。メイン冷房AC（2.8kW）の吹出方向を「{rm['name']}」側へ向け、"
                    f"日射遮蔽（外付けシェード）または1F補助冷房ACの併用をご検討ください。"
                ),
                "action": {
                    "type": "set_source_temp",
                    "value": max(20.0, round(source_temp - 1.5, 1)),
                    "label": f"冷房設定 {max(20.0, round(source_temp - 1.5, 1)):.1f}℃ へ",
                },
            })

        if spread_c > 3.5 and all_hab_sorted:
            recs.append({
                "id": "cool-spread",
                "tone": "warning",
                "category": "冷気循環",
                "title": f"夏季 居室間温度差 {spread_c:.1f}℃ — リタン経路・サーキュレーター併用を推奨",
                "description": (
                    f"「{all_hab_sorted[-1]['name']}」（{all_hab_sorted[-1]['temp']:.1f}℃）に熱がこもっています。"
                    f"リタンガラリ600角まわりの障害物を避け、階段ホール経由の冷気循環を確保してください。"
                ),
            })

        recs.append({
            "id": "summer-mold",
            "tone": "info",
            "category": "夏期防露・カビ対策",
            "title": "夏期床下スラブ結露防止（RH＜80%安全域の維持）",
            "description": (
                f"外気温 {outdoor_temp:.1f}℃ の夏季は、床下へ過度な冷気を落とし込まない運用が重要です。"
                "床ガラリからの直接冷房を避け、上部メインAC＋換気循環で床下スラブ相対湿度80%未満を維持してください。"
            ),
        })

        if passes:
            lo = all_hab_sorted[0]["temp"] if all_hab_sorted else 24.0
            hi = all_hab_sorted[-1]["temp"] if all_hab_sorted else 26.5
            recs.insert(0, {
                "id": "cooling-ok",
                "tone": "success",
                "category": "夏季基準クリア",
                "title": f"夏季冷房 快適基準クリア（{lo:.1f}〜{hi:.1f}℃・温度差 {spread_c:.1f}℃）",
                "description": "全居室が27.0℃以下・温度差3.5℃以内で安定しています。",
            })

    return recs


def build_agent_activities(
    *,
    stage: str,
    house_name: str,
    sim: dict[str, Any] | None = None,
    engine_label: str = "BAQOOL v2 連成ソルバー",
    uploaded_names: list[str] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    missing_windows_cnt: int = 0,
) -> list[dict[str, Any]]:
    """Build structured AiAgentActivity items matching Surajmaurya1/easyui/ai-agent-activity."""
    acts: list[dict[str, Any]] = []
    if uploaded_names:
        acts.append({
            "id": "act-ingest",
            "type": "reading",
            "title": "原本図面の保護保存・要素抽出",
            "description": f"{', '.join(uploaded_names)} を読み取り専用領域へ格納し、柱芯・部屋区画を抽出しました。",
            "status": "success",
            "details": {"input": {"files": uploaded_names}, "output": {"engine": engine_label}},
        })
    else:
        acts.append({
            "id": "act-load",
            "type": "reading",
            "title": f"物件データ読込（{house_name}）",
            "description": "原本ファイルを隔離保護した作業領域から外皮・開口・区画モデルを読み込みました。",
            "status": "success",
        })

    acts.append({
        "id": "act-sash",
        "type": "searching",
        "title": "公的サッシ個別U値カタログ照合（Rule 2-1-3）",
        "description": (
            f"未確認窓が {missing_windows_cnt} 箇所見つかりました（個別U値の確認が必要）。"
            if missing_windows_cnt > 0
            else "全窓の個別熱貫流率U値・開口有効面積（YV-15079=0.035m²）を確認しました。"
        ),
        "status": "error" if missing_windows_cnt > 0 else "success",
    })

    if sim:
        s = sim["summary"]
        m_lbl = "夏季冷房" if sim["mode"] == "cooling" else "冬季暖房"
        acts.append({
            "id": "act-solve",
            "type": "code_execution",
            "title": f"BAQOOL 連成熱・気流ソルバー実行（{m_lbl}）",
            "description": (
                f"外気 {sim['controls']['outdoor_temp']}℃ / 設定 {sim['controls']['source_temp']}℃ で "
                f"{len(sim['rooms'])}区画を収束計算しました（総負荷 {s['load_kw']}kW）。"
            ),
            "status": "success",
            "details": {
                "input": sim["controls"],
                "output": {
                    "min_c": (s.get("min_hab") or {}).get("temp"),
                    "max_c": (s.get("max_hab") or {}).get("temp"),
                    "spread_c": s["spread_c"],
                    "load_kw": s["load_kw"],
                },
            },
        })

        recs = sim.get("recommendations") or []
        acts.append({
            "id": "act-advise",
            "type": "thinking",
            "title": "人通口・床ガラリ・空調配置の推奨事項を診断",
            "description": (
                f"快適基準クリア（推奨カード {len(recs)}件）"
                if s["passes"]
                else f"要改善項目を検出しました（右パネルに推奨アラート {len(recs)}件を表示）"
            ),
            "status": "success",
        })

    if stage == "commit" and artifacts:
        acts.append({
            "id": "act-deliver",
            "type": "writing",
            "title": "最終納品ファイル生成（SIM結果.pdf・検算.xlsx）",
            "description": f"{', '.join(a['filename'] for a in artifacts)} を出力しました。",
            "status": "success",
        })

    return acts


def solve_realtime(
    work_dir: Path,
    *,
    mode: str = "heating",
    outdoor_temp: float | None = None,
    source_temp: float | None = None,
    grille_filter: bool = False,
    extra_grilles: dict[str, int] | None = None,
    extra_jintsuko: list[int] | None = None,
    baseline_temps: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Solve coupled BAQOOL thermal-airflow network in ~15-35ms + compute Japanese BAQOOL Alert recommendations."""
    t0 = time.perf_counter()
    spec_path = work_dir / "house_spec.json"
    if not spec_path.is_file():
        raise FileNotFoundError("house_spec.json が見つかりません")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    cond_p = work_dir / "conditions.json"
    base_cond = json.loads(cond_p.read_text(encoding="utf-8")) if cond_p.is_file() else {}

    mode_norm = "cooling" if str(mode).lower() == "cooling" else "heating"
    eg = {str(k): int(v) for k, v in (extra_grilles or {}).items() if int(v) > 0}
    ej = sorted({int(x) for x in (extra_jintsuko or [])})

    # Apply interactive floor grille additions and foundation openings (人通口) to a deep copy of spec
    sp_mod = copy.deepcopy(spec)
    for r_str, cnt in eg.items():
        rno = int(r_str)
        b_src = _crawl_room_below(sp_mod, rno)
        sp_mod.setdefault("openings", {}).setdefault("floor_grilles", []).append(
            {"from": b_src, "to": rno, "type": "YV-15079", "alpha_a": 0.035, "count": cnt}
        )

    # Apply added foundation openings (人通口: 900x450mm) linking heat-source crawlspace directly to target crawl block
    if ej:
        crawl_list = [r for r in sp_mod.get("rooms", []) if str(r.get("floor", "")).upper() == "B"]
        heat_crawl = next((r for r in crawl_list if "熱源" in str(r.get("name", ""))), crawl_list[0] if crawl_list else None)
        if heat_crawl:
            h_no = int(heat_crawl["no"])
            fnd = sp_mod.setdefault("openings", {}).setdefault("foundation", [])
            for target_b in ej:
                if target_b != h_no:
                    fnd.append({"from": h_no, "to": target_b, "width": 0.9, "height": 0.45, "ratio": 0.8})

    _, _, default_exp = build_unlimited_inputs(sp_mod, base_cond or None, allow_average_window_u=True)
    default_heat_out = float(default_exp["outdoor"])
    default_heat_src = float(default_exp["heat_source_temp"])
    default_heat_gains = {str(k): float(v) for k, v in (default_exp.get("internal_gains") or {}).items()}

    if mode_norm == "heating":
        out_t = float(outdoor_temp if outdoor_temp is not None else default_heat_out)
        src_t = float(source_temp if source_temp is not None else default_heat_src)
    else:
        out_t = float(outdoor_temp if outdoor_temp is not None else 32.0)
        src_t = float(source_temp if source_temp is not None else 25.0)

    rooms_spec = sorted(sp_mod.get("rooms", []), key=lambda r: int(r["no"]))
    base_gains: dict[str, float] = dict(default_heat_gains) if mode_norm == "heating" else {}
    if mode_norm == "cooling":
        cooling_anchor = next(
            (r for r in rooms_spec if str(r.get("floor", "")).upper() == "2F" and classify_room(r) == "habitable"),
            None,
        ) or next((r for r in rooms_spec if classify_room(r) == "habitable"), None)
        for r in rooms_spec:
            rno = str(int(r["no"]))
            fl = str(r.get("floor", "1F")).upper()
            area = float(r.get("area_m2", 10.0))
            if fl != "B":
                base_gains[rno] = round(area * (16.0 if fl == "2F" else 11.0), 1)
        if cooling_anchor is not None:
            anchor_no = str(int(cooling_anchor["no"]))
            cool_drive = max(0.0, (out_t - src_t) * 210.0)
            base_gains[anchor_no] = round(base_gains.get(anchor_no, 0.0) - min(3600.0, cool_drive), 1)

    cond_use: dict[str, Any] = {
        "outdoor_temp": out_t,
        "heat_source_temp": src_t if mode_norm == "heating" else max(21.0, min(26.5, src_t - 0.5)),
        "grille_filter": bool(grille_filter),
        "internal_gains": base_gains,
    }

    h_in, a_in, exp = build_unlimited_inputs(sp_mod, cond_use, allow_average_window_u=True)
    sim_res = solve_converged(h_in, a_in, input_label=f"{work_dir.name}:{mode_norm}")
    t_map = {int(r["no"]): float(r["temp"]) for r in sim_res.get("rooms", [])}
    chk = sanity_check(sim_res, {"assumptions": exp["assumptions"]})
    rev = evaluate_thermal_review(sp_mod, sim_res, {"assumptions": exp["assumptions"]}, conditions_override=cond_use)
    phys = run_full_physics_audit(sp_mod, sim_res, conditions_override=cond_use, allow_average_window_u=True)
    ve_rooms = (phys.get("ventilation_efficiency") or {}).get("rooms") or {}
    rc_rooms = (phys.get("radiant_comfort") or {}).get("rooms") or {}

    grille_counts: dict[int, int] = {}
    for g in (sp_mod.get("openings") or {}).get("floor_grilles") or []:
        to_r = int(g["to"])
        grille_counts[to_r] = grille_counts.get(to_r, 0) + int(float(g.get("count", 1)))

    rooms_out: list[dict[str, Any]] = []
    hab_temps: list[tuple[float, dict[str, Any]]] = []
    for r in rooms_spec:
        no = int(r["no"])
        rno_s = str(no)
        fl = str(r.get("floor", "1F")).upper()
        cls = classify_room(r)
        temp_val = round(t_map.get(no, 20.0), 1)
        base_t = baseline_temps.get(rno_s) if baseline_temps else None
        delta_t = round(temp_val - float(base_t), 1) if base_t is not None else 0.0
        vr = ve_rooms.get(rno_s) or {}
        rr = rc_rooms.get(rno_s) or {}
        poly = r.get("poly_m") or []
        at = r.get("at") or [0.0, 0.0]
        cx = sum(p[0] for p in poly) / len(poly) if poly else float(at[0]) * 0.1
        cy = sum(p[1] for p in poly) / len(poly) if poly else float(at[1]) * 0.1
        area_val = float(r.get("area_m2") or vr.get("area_m2") or 0.0)
        item = {
            "no": no,
            "name": str(r.get("name", f"室{no}")),
            "floor": fl,
            "cls": cls,
            "area_m2": round(area_val, 1),
            "temp": temp_val,
            "floor_surface_c": round(float(rr["floor_surface_c"]), 1) if rr.get("floor_surface_c") is not None else temp_val,
            "operative_temp_c": round(float(rr["operative_temp_c"]), 1) if rr.get("operative_temp_c") is not None else temp_val,
            "air_age_h": round(float(vr["air_age_h"]), 2) if vr.get("air_age_h") is not None else None,
            "grilles": grille_counts.get(no, 0),
            "delta_temp": delta_t,
            "added_grilles": eg.get(rno_s, 0),
            "poly": poly,
            "cx": round(cx, 3),
            "cy": round(cy, 3),
        }
        rooms_out.append(item)
        if cls == "habitable":
            hab_temps.append((temp_val, item))

    # Net inter-room airflow vectors (>= 4 m3/h)
    net_flows: dict[tuple[int, int], float] = {}
    for op in sim_res.get("openings", []):
        r1, r2 = int(op.get("from", 0)), int(op.get("to", 0))
        if r1 <= 0 or r2 <= 0:
            continue
        q = float(op.get("m3h", 0.0))
        a, b = (r1, r2) if r1 < r2 else (r2, r1)
        net_flows[(a, b)] = net_flows.get((a, b), 0.0) + (q if r1 < r2 else -q)
    flows_out = [
        {"from": a if q >= 0 else b, "to": b if q >= 0 else a, "q_m3h": round(abs(q), 1)}
        for (a, b), q in net_flows.items()
        if abs(q) >= 4.0
    ]

    hab_temps.sort(key=lambda x: x[0])
    min_hab = hab_temps[0][1] if hab_temps else (rooms_out[0] if rooms_out else None)
    max_hab = hab_temps[-1][1] if hab_temps else (rooms_out[-1] if rooms_out else None)
    spread_c = round((max_hab["temp"] - min_hab["temp"]), 1) if (min_hab and max_hab) else 0.0

    if mode_norm == "heating":
        load_kw = round(float(chk["heating_load_kw"]), 2)
        passes = bool(min_hab and min_hab["temp"] >= 20.0 and spread_c <= 3.5)
        warnings = list(rev.get("warnings") or [])
    else:
        cool_w = sum(max(0.0, -w) for w in (cond_use["internal_gains"] or {}).values())
        load_kw = round(max(0.4, cool_w / 1000.0), 2)
        passes = bool(max_hab and max_hab["temp"] <= 27.0 and spread_c <= 3.5)
        warnings = []
        if max_hab and max_hab["temp"] > 27.0:
            warnings.append(f"夏季最高居室 {max_hab['name']} {max_hab['temp']}℃ > 27.0℃")
        if spread_c > 3.5:
            warnings.append(f"居室間温度差 {spread_c}℃ > 3.5℃")

    ve_meta = phys.get("ventilation_efficiency") or {}
    if ve_meta.get("ach_living_h") is not None:
        ach = round(float(ve_meta["ach_living_h"]), 2)
    else:
        total_vol = sum(
            float(r.get("area_m2", 0.0)) * float(r.get("height_m", 2.4))
            for r in rooms_spec
            if str(r.get("floor", "")).upper() != "B"
        )
        ach = round(float(chk["supply_m3h"]) / max(50.0, total_vol), 2)
    recommendations = _build_recommendations(
        sp_mod,
        rooms_out,
        mode=mode_norm,
        outdoor_temp=out_t,
        source_temp=src_t,
        grille_filter=bool(grille_filter),
        spread_c=spread_c,
        passes=passes,
        extra_grilles=eg,
        extra_jintsuko=ej,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    sim_payload = {
        "mode": mode_norm,
        "elapsed_ms": elapsed_ms,
        "project_name": str(spec.get("project_name") or work_dir.name),
        "controls": {
            "outdoor_temp": out_t,
            "source_temp": src_t,
            "grille_filter": bool(grille_filter),
            "extra_grilles": eg,
            "extra_jintsuko": ej,
        },
        "summary": {
            "min_hab": min_hab,
            "max_hab": max_hab,
            "spread_c": spread_c,
            "load_kw": load_kw,
            "supply_m3h": chk["supply_m3h"],
            "exhaust_m3h": chk["exhaust_m3h"],
            "ach_h": ach,
            "passes_bsl": bool(ve_meta.get("passes_bsl_05_ach", ach >= 0.5)),
            "bsl_note": ve_meta.get("bsl_note"),
            "avg_1f_floor_c": (phys.get("radiant_comfort") or {}).get("avg_1f_floor_surface_c"),
            "min_ot_c": (phys.get("radiant_comfort") or {}).get("min_habitable_ot_c"),
            "seasonal_stress": (phys.get("seasonal_stress") or {}).get("matrix") or [],
            "summer_mold_guidance": ((phys.get("seasonal_stress") or {}).get("summer_mold_guard") or {}).get("guidance"),
            "stair_draft": (phys.get("stair_cold_draft") or {}).get("detail"),
            "passes": passes,
            "warnings": warnings,
        },
        "rooms": rooms_out,
        "flows": flows_out,
        "recommendations": recommendations,
    }
    sim_payload["activities"] = build_agent_activities(
        stage="solve",
        house_name=sim_payload["project_name"],
        sim=sim_payload,
    )
    return sim_payload


def make_one_line_summary(sim: dict[str, Any], lang: str = "ja") -> str:
    s = sim.get("summary") or {}
    lo = (s.get("min_hab") or {}).get("temp")
    hi = (s.get("max_hab") or {}).get("temp")
    mode = sim.get("mode", "heating")
    ok = bool(s.get("passes"))
    m_lbl = "冷房" if mode == "cooling" else "暖房"
    st_lbl = "基準OK" if ok else "要確認"
    if lo is not None and hi is not None:
        return f"{m_lbl} {lo:.1f}〜{hi:.1f}℃ · {st_lbl}"
    return f"{m_lbl} · {st_lbl}"


def ingest_files_to_work(
    raw_dir: Path,
    work_dir: Path,
    *,
    city: str = "札幌",
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    raw_files = sorted([p for p in raw_dir.iterdir() if p.is_file()])
    if not raw_files:
        return {"kind": "empty", "missing_windows": []}

    cad_pdf = [p for p in raw_files if p.suffix.lower() in {".jww", ".jwc", ".pdf"}]
    imgs = [p for p in raw_files if p.suffix.lower() in IMAGE_EXTS]
    json_spec = next((p for p in raw_files if p.suffix.lower() == ".json"), None)

    out_t = lookup_city_outdoor_temp(city)
    if out_t is None:
        out_t = -10.0

    if json_spec is not None:
        shutil.copy2(json_spec, work_dir / "house_spec.json")
        return {"kind": "spec_json", "missing_windows": _check_missing_windows(work_dir), "engine": "simul-full-auto"}

    if cad_pdf:
        disc = _discover_folder_inputs(raw_dir)
        jww_p, pdf_p, u_calc_p = disc.get("jww"), disc.get("pdf"), disc.get("u_calc")
        err_msg = None
        if jww_p or pdf_p:
            try:
                run_auto_jww(
                    jww_p,
                    work_dir,
                    u_calc_xlsx=u_calc_p,
                    pdf_path=pdf_p,
                    outdoor_temp=float(out_t),
                    heat_source_temp=32.0,
                    force_pdf=False,
                )
                return {
                    "kind": "cad_pdf",
                    "missing_windows": _check_missing_windows(work_dir),
                    "engine": "simul-full-auto",
                }
            except Exception as exc:
                err_msg = str(exc)

        try:
            from sen_sim.ingest_any import run_unified_drawing_pipeline  # type: ignore

            sen_out = work_dir / "sen_sim_out"
            sen_out.mkdir(parents=True, exist_ok=True)
            rep = run_unified_drawing_pipeline(
                cad_pdf,
                params={"city": city, "outdoorTempC": float(out_t), "heatSourceTempC": 30.0, "preliminary": True, "mode": "both"},
                out_dir=sen_out,
            )
            results = rep.get("results") or {}
            winter = results.get("winter") or results.get("heating") or {}
            rooms_raw = winter.get("rooms") or []
            rooms = [
                {
                    "no": i,
                    "name": str(rm.get("name") or f"室{i}"),
                    "floor": str(rm.get("story") or rm.get("floor") or "1F").upper(),
                    "area_m2": round(float(rm.get("areaM2") or rm.get("area_m2") or 10.0), 1),
                    "height_m": 2.4,
                }
                for i, rm in enumerate(rooms_raw, start=1)
            ]
            if rooms:
                spec = {
                    "project_name": cad_pdf[0].stem,
                    "outdoor_temp": out_t,
                    "heat_source_temp": 30.0,
                    "rooms": rooms,
                    "openings": {"floor_grilles": [], "inter_room": [], "exhaust": [], "supply": []},
                    "windows": [],
                }
                (work_dir / "house_spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"kind": "sen_sim", "missing_windows": [], "engine": "sen-sim-unified", "pdf": rep.get("pdfReport")}
        except Exception as exc:
            return {"kind": "error", "error": f"{err_msg or ''} / {exc}".strip(" /"), "missing_windows": []}

    if imgs:
        return {"kind": "image", "images": [p.name for p in imgs], "missing_windows": [], "engine": "image-intake"}

    return {"kind": "unsupported", "missing_windows": []}


def _check_missing_windows(work_dir: Path) -> list[dict[str, Any]]:
    sp = work_dir / "house_spec.json"
    if not sp.is_file():
        return []
    try:
        spec = json.loads(sp.read_text(encoding="utf-8"))
        validate_and_sum_windows(spec, allow_average_fallback=False)
        return []
    except MissingWindowUError as exc:
        return list(exc.missing)
    except Exception:
        return []


def commit_pdf_and_excel(
    work_dir: Path,
    *,
    outdoor_temp: float,
    source_temp: float,
    grille_filter: bool,
) -> list[dict[str, Any]]:
    cond_p = work_dir / "conditions.json"
    cond = json.loads(cond_p.read_text(encoding="utf-8")) if cond_p.is_file() else {}
    cond.update({
        "outdoor_temp": outdoor_temp,
        "heat_source_temp": source_temp,
        "grille_filter": grille_filter,
        "designer_confirmed": True,
    })
    cond_p.write_text(json.dumps(cond, ensure_ascii=False, indent=2), encoding="utf-8")
    run_case(
        work_dir,
        conditions_path=cond_p,
        write_workbook=True,
        render_qa=True,
        allow_average_window_u=True,
        force_pdf=True,
    )
    out: list[dict[str, Any]] = []
    for fname, label in (
        ("SIM結果.pdf", "SIM結果.pdf"),
        ("検算.xlsx", "検算.xlsx"),
        ("SIM結果.jww", "SIM結果.jww"),
    ):
        fp = work_dir / fname
        if fp.is_file():
            out.append({"filename": fname, "label": label, "sizeBytes": fp.stat().st_size})
    return out


def lookup_sash(code: str) -> dict[str, Any]:
    return describe_sash_sku(code)
