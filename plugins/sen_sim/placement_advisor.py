"""Practical BAQOOL Preliminary-Design Decision Engine (`仮提案` Placement & Dead-Zone Advisor).

Answers the 4 questions BAQOOL designers actually need at the architectural `意匠図` stage:
1. Where will warm/cool air FAIL to circulate (`BAQOOL範囲対象外` 2F rooms over `玄関土間` lacking
   1F `ふかし壁` paths, 2F `外気に接する床` overhangs, and multi-hop crawlspace cold pockets)?
2. Where is the BEST wall/bay to place the `床下暖房用エアコン (6.0kW)` (comparing Top 3 candidate
   spots + any architect-sketched spot in <20 ms)?
3. Where should the `冷房メイン用エアコン (2.8kW)` sit, and does 1F LDK require an additional
   `1F補助冷房エアコン (2.0kW以上)`?
4. Where must `基礎開口希望部 (人通口)` be requested on foundation lines so crawlspace air circulates?
"""
from __future__ import annotations

import copy
import math
import os
import unicodedata
from collections import deque
from typing import Any

from .baqool_solver import solve_house_spec
from .physics import BuildingModel, RoomZone, solve_scenario

DOMA_EXCL_KWS = ("玄関", "土間", "シューズクローク", "SCL", "SIC", "ポーチ", "風除室")


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _bbox_ov_m2(a: list[float], b: list[float]) -> float:
    ox = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    oy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return (ox * oy) / 1.0e6


def _dist_pt_to_bb(px: float, py: float, bb: list[float]) -> float:
    dx = max(bb[0] - px, 0.0, px - bb[2])
    dy = max(bb[1] - py, 0.0, py - bb[3])
    return math.hypot(dx, dy)


def _block_bbox(b: dict[str, Any]) -> list[float]:
    bb = b.get("bbox")
    if bb and len(bb) == 4:
        return [float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])]
    at = b.get("at") or b.get("centroid") or [0.0, 0.0]
    cx, cy = float(at[0]), float(at[1])
    half = max(455.0, math.sqrt(max(float(b.get("area_m2") or 4.0), 1.0)) * 500.0)
    return [cx - half, cy - half, cx + half, cy + half]


def story_inner_bbox(story_meta: dict[str, Any] | None) -> list[float] | None:
    if not story_meta:
        return None
    bbs: list[list[float]] = []
    for rm in story_meta.get("rooms") or []:
        if str(rm.get("zoneKind") or "") == "exterior":
            continue
        nms = "".join(str(x) for x in (rm.get("names") or []))
        if any(k in nms for k in ("ポーチ", "バルコニー", "ベランダ", "テラス")) and not any(
            k in nms for k in ("玄関", "LDK", "洋室", "和室", "ホール")
        ):
            continue
        bb = rm.get("bbox")
        if bb and len(bb) == 4:
            bbs.append([float(v) for v in bb])
    if not bbs:
        return None
    return [
        min(b[0] for b in bbs),
        min(b[1] for b in bbs),
        max(b[2] for b in bbs),
        max(b[3] for b in bbs),
    ]


def map_text_to_story(
    tv: dict[str, Any],
    story_1f: dict[str, Any] | None,
    story_2f: dict[str, Any] | None,
    bb_1f: list[float] | None = None,
    bb_2f: list[float] | None = None,
    max_pad_mm: float = 3400.0,
) -> tuple[str, tuple[float, float], float] | None:
    """Attribute a CAD text entity to `1F` or `2F` in BOTH multi-file and all-in-one `.jww` sheets."""
    at = tv.get("at") or []
    if len(at) < 2:
        return None
    sf = os.path.basename(str(tv.get("sourceFile") or ""))
    if any(k in sf for k in ("凡例", "配置", "基礎", "立面", "断面")):
        return None
    s1_src = os.path.basename(str((story_1f or {}).get("sourceFile") or "")) if story_1f else ""
    s2_src = os.path.basename(str((story_2f or {}).get("sourceFile") or "")) if story_2f else ""
    s1_off = ((story_1f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
    s2_off = ((story_2f or {}).get("registration") or {}).get("offset") or [0.0, 0.0]
    b1 = bb_1f if bb_1f is not None else story_inner_bbox(story_1f)
    b2 = bb_2f if bb_2f is not None else story_inner_bbox(story_2f)

    rx, ry = float(at[0]), float(at[1])
    cands: list[tuple[float, str, tuple[float, float]]] = []

    if story_1f is not None and (not s1_src or not sf or sf == s1_src):
        p1 = (rx + float(s1_off[0]), ry + float(s1_off[1]))
        d1 = _dist_pt_to_bb(p1[0], p1[1], b1) if b1 else 0.0
        if d1 <= max_pad_mm:
            cands.append((d1, "1F", p1))
    if story_2f is not None and (not s2_src or not sf or sf == s2_src):
        p2 = (rx + float(s2_off[0]), ry + float(s2_off[1]))
        d2 = _dist_pt_to_bb(p2[0], p2[1], b2) if b2 else 0.0
        if d2 <= max_pad_mm:
            # When 1F and 2F live in different files, exact sourceFile match wins immediately
            if s1_src and s2_src and s1_src != s2_src and sf == s2_src:
                return ("2F", p2, d2)
            cands.append((d2, "2F", p2))

    if s1_src and s2_src and s1_src != s2_src and sf == s1_src and cands:
        for d, sid, pt in cands:
            if sid == "1F":
                return ("1F", pt, d)

    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    d_best, sid_best, pt_best = cands[0]
    return (sid_best, pt_best, d_best)


def apply_physical_chase_constraints(
    building_ir: dict[str, Any],
    model: BuildingModel,
    spec: dict[str, Any],
    audit: dict[str, Any],
) -> list[dict[str, Any]]:
    """Enforce real construction constraints on 2F vertical `ふかし壁` ducts BEFORE solving.

    If a 2F room sits exclusively over `玄関 / 土間収納 / ポーチ` (no heated crawlspace underneath
    and no shared interior wall with a 1F room over a warm crawlspace block), or CAD notes mark it
    `BAQOOL範囲対象外 / 天井通気ガラリ`, replace its impossible crawlspace duct with a passive
    1F->2F `天井通気ガラリ` (`alpha_a = 0.009 m²`) so the simulation honestly reveals the cold room.
    """
    r1_rooms = [r for r in model.rooms if r.story == "1F"]
    r2_rooms = [r for r in model.rooms if r.story != "1F"]
    if not r2_rooms or not r1_rooms:
        return []

    asm = building_ir.get("assembly") or {}
    stories = asm.get("stories") or [] if isinstance(asm, dict) else []
    st1 = next((s for s in stories if s.get("id") == "1F"), stories[0] if stories else None)
    st2 = next((s for s in stories if s.get("id") == "2F"), None)
    b1_env = story_inner_bbox(st1)
    b2_env = story_inner_bbox(st2)

    room_no_by_ref: dict[str, int] = audit.get("roomNoByRef") or {}
    hg_geom: dict[str, dict[str, Any]] = audit.get("hashiraRoomGeom") or {}
    crawl_blocks: list[dict[str, Any]] = audit.get("crawlspaceBlocks") or []
    warm_blocks = [b for b in crawl_blocks if int(b["no"]) >= 2]

    # Scan CAD texts for explicit `BAQOOL範囲対象外` / `天井通気ガラリ` / `ふかし壁が設けられない` warnings
    cad_excl_pts_2f: list[tuple[float, float, str]] = []
    cad_ceil_grille_pts_1f: list[tuple[float, float, str]] = []
    for tv in building_ir.get("texts") or []:
        txt = unicodedata.normalize("NFKC", str(tv.get("text") or "")).strip()
        if not txt:
            continue
        mapped = map_text_to_story(tv, st1, st2, b1_env, b2_env, max_pad_mm=4500.0)
        if not mapped:
            continue
        sid, pt, _ = mapped
        if any(k in txt for k in ("BAQOOL範囲対象外", "BAQOOL対象外", "ふかし壁が設けられない")):
            if sid == "2F":
                cad_excl_pts_2f.append((pt[0], pt[1], txt))
            else:
                cad_ceil_grille_pts_1f.append((pt[0], pt[1], txt))
        elif "天井面" in txt and "ガラリ" in txt or "天井通気ガラリ" in txt or "天井ガラリ" in txt:
            if len(txt) <= 28 and "60×910" not in txt and "IM-BSS" not in txt:
                cad_ceil_grille_pts_1f.append((pt[0], pt[1], txt))

    def _r_bb(rz: RoomZone) -> list[float]:
        g = hg_geom.get(rz.ref)
        return list(g["bbox"]) if (g and g.get("bbox")) else list(rz.bbox_mm)

    excluded_2f: list[dict[str, Any]] = []
    ducts = list((spec.get("openings") or {}).get("ducts") or [])
    kept_ducts: list[dict[str, Any]] = []
    fl2_m = float((spec.get("levels") or {}).get("fl2_m", 3.45))

    r2_by_no = {room_no_by_ref[r.ref]: r for r in r2_rooms if r.ref in room_no_by_ref}
    for d in ducts:
        r2_no = int(d["to"])
        r2 = r2_by_no.get(r2_no)
        if r2 is None:
            kept_ducts.append(d)
            continue
        bb2 = _r_bb(r2)
        # Measure how much of r2 sits directly over warm crawlspace blocks vs excluded 玄関/土間
        warm_ov = sum(_bbox_ov_m2(bb2, _block_bbox(b)) for b in warm_blocks)
        doma_1f_ov = sum(
            _bbox_ov_m2(bb2, _r_bb(r1))
            for r1 in r1_rooms
            if any(k in r1.name.upper() or k in r1.name for k in DOMA_EXCL_KWS)
        )
        non_doma_1f = [
            r1 for r1 in r1_rooms
            if not any(k in r1.name.upper() or k in r1.name for k in DOMA_EXCL_KWS)
            and r1.zone_kind != "bath"
        ]
        usable_1f_ov = sum(_bbox_ov_m2(bb2, _r_bb(r1)) for r1 in non_doma_1f)

        near_cad_excl = any(_dist_pt_to_bb(px, py, bb2) <= 1800.0 for px, py, _ in cad_excl_pts_2f)
        over_ceil_grille_only = (
            bool(cad_ceil_grille_pts_1f)
            and any(_dist_pt_to_bb(px, py, bb2) <= 1200.0 for px, py, _ in cad_ceil_grille_pts_1f)
            and warm_ov < r2.area_m2 * 0.35
        )
        no_warm_crawl_below = (
            doma_1f_ov >= max(0.40, r2.area_m2 * 0.30)
            and warm_ov < 0.85
            and usable_1f_ov < 0.85
        )

        if no_warm_crawl_below or near_cad_excl or over_ceil_grille_only:
            # Find nearest 1F room below for passive 天井通気ガラリ fallback
            r1_below = max(r1_rooms, key=lambda r1: (_bbox_ov_m2(bb2, _r_bb(r1)), -_dist(r1.centroid_mm, r2.centroid_mm)))
            r1_no = room_no_by_ref.get(r1_below.ref)
            if r1_no:
                spec.setdefault("openings", {}).setdefault("other", []).append({
                    "name": f"天井通気ガラリ({r2.name})",
                    "from": r1_no,
                    "to": r2_no,
                    "alpha_a": 0.0085,
                    "z": fl2_m,
                })
            reason = (
                "直下1階が玄関・土間等で床下空間がなく、ふかし壁を立ち上げられないため天井通気ガラリ代替（BAQOOL対象外リスク）"
                if no_warm_crawl_below
                else "図面上でふかし壁設置不可（レンジフード干渉または天井通気ガラリ代替）のためBAQOOL対象外リスク"
            )
            excluded_2f.append({
                "roomRef": r2.ref,
                "roomNo": r2_no,
                "roomName": r2.name,
                "story": r2.story,
                "kind": "no_fukashi_path",
                "warmCrawlOverlapM2": round(warm_ov, 2),
                "domaOverlapM2": round(doma_1f_ov, 2),
                "reason": reason,
                "remedy": "1階玄関ホール下部の床下空間を確保してふかし壁(有効0.08㎡)を新設するか、個別暖房機器を併用してください。",
            })
        else:
            kept_ducts.append(d)

    spec["openings"]["ducts"] = kept_ducts
    for ch in audit.get("chaseAudit") or []:
        if any(e["roomRef"] == ch.get("toRoomRef") for e in excluded_2f):
            ch["pass008"] = False
            ch["blockedNoCrawlspace"] = True
            ch["throatWarning"] = "※ふかし壁設置不可（天井通気ガラリ代替・BAQOOL範囲対象外リスク）"
    return excluded_2f


def _crawlspace_bfs_and_jintsuko(
    crawl_blocks: list[dict[str, Any]],
    fnd_openings: list[dict[str, Any]],
    temp_by_no: dict[int, float],
) -> tuple[dict[int, int], list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute BFS hop depth from ② 熱源室, cold crawlspace pockets, and recommended `基礎開口希望部`."""
    b_by_no = {int(b["no"]): b for b in crawl_blocks if int(b["no"]) >= 2}
    adj: dict[int, list[int]] = {no: [] for no in b_by_no}
    for fo in fnd_openings:
        u, v = int(fo["from"]), int(fo["to"])
        if u in adj and v in adj:
            adj[u].append(v)
            adj[v].append(u)

    hops: dict[int, int] = {}
    parent: dict[int, int] = {}
    if 2 in b_by_no:
        hops[2] = 0
        q: deque[int] = deque([2])
        while q:
            cur = q.popleft()
            for nb in adj.get(cur, []):
                if nb not in hops:
                    hops[nb] = hops[cur] + 1
                    parent[nb] = cur
                    q.append(nb)

    # Recommended `基礎開口希望部` along the spanning tree edges out of ② 熱源室 (top priority openings)
    jintsuko_recs: list[dict[str, Any]] = []
    seen_edges: set[tuple[int, int]] = set()
    for fo in fnd_openings:
        u, v = int(fo["from"]), int(fo["to"])
        if u not in b_by_no or v not in b_by_no:
            continue
        ek = (min(u, v), max(u, v))
        if ek in seen_edges:
            continue
        is_spine = (parent.get(v) == u) or (parent.get(u) == v) or (2 in (u, v))
        if not is_spine:
            continue
        seen_edges.add(ek)
        bu, bv = _block_bbox(b_by_no[u]), _block_bbox(b_by_no[v])
        ox0, ox1 = max(bu[0], bv[0]), min(bu[2], bv[2])
        oy0, oy1 = max(bu[1], bv[1]), min(bu[3], bv[3])
        mx = round((ox0 + ox1) * 0.5, 1) if ox1 >= ox0 - 400.0 else round((bu[0] + bu[2] + bv[0] + bv[2]) * 0.25, 1)
        my = round((oy0 + oy1) * 0.5, 1) if oy1 >= oy0 - 400.0 else round((bu[1] + bu[3] + bv[1] + bv[3]) * 0.25, 1)
        orient = "H" if (ox1 - ox0) >= (oy1 - oy0) else "V"
        jintsuko_recs.append({
            "fromBlock": u,
            "toBlock": v,
            "xy": [mx, my],
            "orientation": orient,
            "minWidthMm": max(760, int(round(float(fo.get("width", 0.9)) * 1000.0))),
            "priority": "essential" if 2 in (u, v) else "recommended",
            "note": "土間天端〜基礎天端まで全開の人通口（基礎開口希望部）を確保",
        })

    cold_bays: list[dict[str, Any]] = []
    for bno, b in sorted(b_by_no.items()):
        tb = temp_by_no.get(bno, 22.0)
        hp = hops.get(bno, 99)
        bb_cb = _block_bbox(b)
        if tb < 17.5 or hp >= 4:
            cold_bays.append({
                "blockNo": bno,
                "name": b["name"],
                "tempC": round(tb, 2),
                "hopsFromHeatSource": hp,
                "xy": b.get("centroid") or b.get("at") or [round((bb_cb[0] + bb_cb[2]) * 0.5, 1), round((bb_cb[1] + bb_cb[3]) * 0.5, 1)],
                "reason": f"熱源室②から基礎区画 {hp}ホップ経過により床下温度が {tb:.1f}℃ まで減衰",
                "remedy": "中間布基礎への人通口追加、床下送風ファン/ダクト新設、または床下ACの中央寄り配置を推奨",
            })
    return hops, jintsuko_recs, cold_bays


def _recommend_underfloor_ac_spots(
    model: BuildingModel,
    base_spec: dict[str, Any],
    crawl_blocks: list[dict[str, Any]],
    room_no_by_ref: dict[str, int],
    cad_hints: dict[str, Any],
    preview: bool,
) -> dict[str, Any]:
    """Evaluate 3~4 constructible `床下暖房用エアコン` positions and rank by whole-house circulation."""
    warm_blocks = [b for b in crawl_blocks if int(b["no"]) >= 2]
    sup_block = next((b for b in crawl_blocks if int(b["no"]) == 1), None)
    if not warm_blocks:
        return {"recommended": None, "candidates": []}

    r1_rooms = [r for r in model.rooms if r.story == "1F"]
    ldk_rooms = [r for r in r1_rooms if any(k in r.name.upper() for k in ("LDK", "リビング", "ダイニング", "LD", "DK"))] or r1_rooms
    ldk_main = max(ldk_rooms, key=lambda r: r.area_m2)
    lbb = ldk_main.bbox_mm
    all_bb = [
        min(_block_bbox(b)[0] for b in warm_blocks),
        min(_block_bbox(b)[1] for b in warm_blocks),
        max(_block_bbox(b)[2] for b in warm_blocks),
        max(_block_bbox(b)[3] for b in warm_blocks),
    ]
    sup_bb = _block_bbox(sup_block) if sup_block else all_bb
    sup_xy = (
        tuple(sup_block.get("centroid") or sup_block.get("at") or ((sup_bb[0] + sup_bb[2]) * 0.5, (sup_bb[1] + sup_bb[3]) * 0.5))
        if sup_block
        else (all_bb[0], all_bb[3])
    )

    raw_spots: list[tuple[str, str, tuple[float, float]]] = [
        ("ldk_south_center", "LDK南側中央外壁（標準推奨）", ((lbb[0] + lbb[2]) * 0.5, lbb[1] + 450.0)),
        ("house_center_spine", "建物中央寄り（東西バランス重視）", ((all_bb[0] + all_bb[2]) * 0.5, (all_bb[1] + all_bb[3]) * 0.42)),
        ("ldk_east_side", "LDK東側外壁（キッチン・ダイニング脇）", (lbb[2] - 500.0, (lbb[1] + lbb[3]) * 0.45)),
        ("ldk_west_side", "LDK西側外壁", (lbb[0] + 500.0, (lbb[1] + lbb[3]) * 0.45)),
    ]
    for ap in (cad_hints.get("underfloorAcPts") or [])[:1]:
        if ap.get("story") == "1F" and len(ap.get("xy") or []) >= 2:
            raw_spots.insert(0, ("cad_sketched", "図面記載の床下AC希望位置", (float(ap["xy"][0]), float(ap["xy"][1]))))

    # Map each candidate point to its nearest warm crawlspace block; deduplicate by block while keeping best label
    picked_by_bno: dict[int, tuple[str, str, tuple[float, float]]] = {}
    for key, label, pt in raw_spots:
        best_b = min(
            warm_blocks,
            key=lambda b: (
                _dist_pt_to_bb(pt[0], pt[1], _block_bbox(b)),
                _dist(pt, ((_block_bbox(b)[0] + _block_bbox(b)[2]) * 0.5, (_block_bbox(b)[1] + _block_bbox(b)[3]) * 0.5)),
            ),
        )
        bno = int(best_b["no"])
        bb = _block_bbox(best_b)
        clamped = (
            round(max(bb[0] + 350.0, min(bb[2] - 350.0, pt[0])), 1),
            round(max(bb[1] + 350.0, min(bb[3] - 350.0, pt[1])), 1),
        )
        if bno not in picked_by_bno or key == "cad_sketched":
            picked_by_bno[bno] = (key, label, clamped)

    # If fewer than 3 distinct crawlspace bays were hit and more bays exist, add largest central warm bay
    if len(picked_by_bno) < 3:
        for b in sorted(warm_blocks, key=lambda x: -float(x.get("area_m2", 0.0))):
            bno = int(b["no"])
            if bno not in picked_by_bno and float(b.get("area_m2", 0.0)) >= 4.0:
                bb = _block_bbox(b)
                picked_by_bno[bno] = (
                    f"bay_{bno}",
                    f"床下区画{bno}（面積{b.get('area_m2')}㎡）",
                    (round((bb[0] + bb[2]) * 0.5, 1), round(bb[1] + 450.0, 1)),
                )
            if len(picked_by_bno) >= 3:
                break

    hab_nos = [room_no_by_ref[r.ref] for r in model.rooms if r.zone_kind == "habitable" and r.ref in room_no_by_ref]
    name_by_no = {int(r["no"]): str(r["name"]) for r in base_spec.get("rooms") or []}

    evaluated: list[dict[str, Any]] = []
    for target_bno, (key, label, xy) in picked_by_bno.items():
        sp_try = copy.deepcopy(base_spec)
        # Move heat source setpoint to `target_bno` by swapping block `2` <-> `target_bno` in set_temps & supply_room_opening
        hs_temp = float((sp_try.get("conditions") or {}).get("heat_source_temp", 30.0))
        if target_bno == 2:
            cond_ov: dict[str, Any] | None = None
        else:
            # Turn off node 2 fixed temp via heat_source_temp=0 and set target_bno=hs_temp; route ①給気室 -> target_bno
            cond_ov = {"heat_source_temp": 0.0, "set_temps": {str(target_bno): hs_temp}}
            sp_try["openings"]["supply_room_opening"]["to"] = target_bno

        try:
            res_try, _ = solve_house_spec(sp_try, cond_ov, allow_average_window_u=True)
        except Exception:
            continue

        t_map = {int(r["no"]): float(r["temp"]) for r in res_try.get("rooms") or []}
        h_temps = [(no, t_map[no]) for no in hab_nos if no in t_map]
        if not h_temps:
            continue
        min_no, min_t = min(h_temps, key=lambda x: x[1])
        max_t = max(t for _, t in h_temps)
        avg_t = sum(t for _, t in h_temps) / len(h_temps)
        spread_t = max_t - min_t
        cold_rooms = [name_by_no.get(no, f"室{no}") for no, t in h_temps if t < 18.5]
        dist_sup_m = _dist(xy, (float(sup_xy[0]), float(sup_xy[1]))) / 1000.0
        short_circuit_pen = 6.0 if dist_sup_m < 1.3 else 0.0

        score = round(
            max(
                0.0,
                min(
                    100.0,
                    72.0
                    + (min_t - 19.0) * 6.5
                    + (avg_t - 20.0) * 3.0
                    - spread_t * 3.2
                    - len(cold_rooms) * 7.5
                    - short_circuit_pen,
                ),
            ),
            1,
        )
        evaluated.append({
            "key": key,
            "label": label,
            "crawlBlockNo": target_bno,
            "xy": [xy[0], xy[1]],
            "minHabitableC": round(min_t, 2),
            "coldestRoom": name_by_no.get(min_no, ""),
            "avgHabitableC": round(avg_t, 2),
            "maxHabitableC": round(max_t, 2),
            "spreadC": round(spread_t, 2),
            "coldRooms": cold_rooms,
            "coldRoomCount": len(cold_rooms),
            "heatingLoadKw": round(float(res_try.get("heatingLoad", 0.0)) / 1000.0, 2),
            "distFromReturnM": round(dist_sup_m, 2),
            "score": score,
        })

    evaluated.sort(key=lambda c: (-c["score"], -c["minHabitableC"], c["spreadC"]))
    for rank, item in enumerate(evaluated[:3], start=1):
        item["rank"] = rank
        if rank == 1:
            if item["coldRoomCount"] == 0:
                item["verdict"] = f"★推奨1位：全居室 {item['minHabitableC']:.1f}〜{item['maxHabitableC']:.1f}℃ で死角なく循環"
            else:
                item["verdict"] = f"★推奨1位：最低室温 {item['minHabitableC']:.1f}℃（{', '.join(item['coldRooms'][:2])}は基礎開口拡大/補助対策推奨）"
        else:
            d_min = item["minHabitableC"] - evaluated[0]["minHabitableC"]
            item["verdict"] = f"候補{rank}：推奨1位比 最低室温 {d_min:+.1f}℃（最冷室: {item['coldestRoom']} {item['minHabitableC']:.1f}℃）"

    top3 = evaluated[:3]
    return {
        "recommended": top3[0] if top3 else None,
        "candidates": top3,
    }


def _pt_in_poly_2d(px: float, py: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _suggest_room_wall_ac_xy(
    ac_rm: RoomZone,
    story_rooms: list[RoomZone],
    prefer_blow_dir: str | None = None,
) -> tuple[list[float], str, str]:
    """Pick an exterior-wall mounting point strictly inside `ac_rm.polygon_mm` (L-polygon safe)."""
    bb = ac_rm.bbox_mm
    polys = list(ac_rm.sub_polygons_mm) if ac_rm.sub_polygons_mm else [
        ac_rm.polygon_mm if len(ac_rm.polygon_mm) >= 3 else [
            [bb[0], bb[1]], [bb[2], bb[1]], [bb[2], bb[3]], [bb[0], bb[3]],
        ]
    ]
    pref_b = (prefer_blow_dir or "").strip().upper()

    def _in_this_room(qx: float, qy: float) -> bool:
        return any(_pt_in_poly_2d(qx, qy, pl) for pl in polys if len(pl) >= 3)

    def _in_any_story_room(qx: float, qy: float) -> bool:
        for sr in story_rooms:
            sbb = sr.bbox_mm
            if not (sbb[0] - 5.0 <= qx <= sbb[2] + 5.0 and sbb[1] - 5.0 <= qy <= sbb[3] + 5.0):
                continue
            spolys = list(sr.sub_polygons_mm) if sr.sub_polygons_mm else ([sr.polygon_mm] if len(sr.polygon_mm) >= 3 else [])
            if spolys:
                if any(_pt_in_poly_2d(qx, qy, pl) for pl in spolys if len(pl) >= 3):
                    return True
            else:
                return True
        return False

    best: tuple[float, list[float], str, str] | None = None
    for pl in polys:
        m = len(pl)
        if m < 3:
            continue
        for i in range(m):
            ax, ay = float(pl[i][0]), float(pl[i][1])
            bx, by = float(pl[(i + 1) % m][0]), float(pl[(i + 1) % m][1])
            slen = math.hypot(bx - ax, by - ay)
            if slen < 700.0:
                continue
            ux, uy = (bx - ax) / slen, (by - ay) / slen
            mx, my = 0.5 * (ax + bx), 0.5 * (ay + by)
            inward: tuple[float, float] | None = None
            for nx, ny in ((-uy, ux), (uy, -ux)):
                if _in_this_room(mx + 180.0 * nx, my + 180.0 * ny):
                    inward = (nx, ny)
                    break
            if inward is None:
                continue
            inx, iny = inward
            if abs(inx) >= abs(iny):
                b_dir = "E" if inx > 0 else "W"
                w_side = "W" if inx > 0 else "E"
            else:
                b_dir = "N" if iny > 0 else "S"
                w_side = "S" if iny > 0 else "N"
            is_ext = not _in_any_story_room(mx - 120.0 * inx, my - 120.0 * iny)
            sc = (1000.0 if is_ext else 0.0) + (500.0 if pref_b and pref_b == b_dir else 0.0) + min(slen, 4000.0) * 0.05
            pt_in = [round(mx + 180.0 * inx, 1), round(my + 180.0 * iny, 1)]
            if best is None or sc > best[0]:
                best = (sc, pt_in, w_side, b_dir)

    if best is not None:
        return best[1], best[2], best[3]
    return [round(float(ac_rm.centroid_mm[0]), 1), round(float(ac_rm.centroid_mm[1]), 1)], "N", "S"


def _recommend_cooling_ac_spots(
    model: BuildingModel,
    upper_ac_audit: dict[str, Any],
    cool_params: dict[str, Any],
) -> dict[str, Any]:
    """Compare main cooling AC locations (2.8kW) and decide whether 1F LDK needs a 2.0kW aux AC."""
    r2_rooms = [r for r in model.rooms if r.story != "1F"]
    r1_rooms = [r for r in model.rooms if r.story == "1F"]
    has_2f = len(r2_rooms) > 0
    ldk_1f = max(
        ([r for r in r1_rooms if r.zone_kind == "habitable"] or r1_rooms),
        key=lambda r: (1 if "LDK" in r.name.upper() or "リビング" in r.name else 0, r.area_m2),
    ) if r1_rooms else None

    cands_meta: list[tuple[str, str, RoomZone, bool]] = []
    if has_2f:
        hall2 = next((r for r in r2_rooms if any(k in r.name for k in ("階段", "ホール", "廊下"))), None)
        if hall2:
            cands_meta.append(("2f_stair_hall", f"2F {hall2.name}（階段吹下ろし・全室開放推奨）", hall2, False))
        beds2 = sorted([r for r in r2_rooms if r.zone_kind == "habitable"], key=lambda r: -r.area_m2)
        if beds2:
            cands_meta.append(("2f_bedroom_closed", f"2F {beds2[0].name}内（個室設置・他室冷え不足比較）", beds2[0], True))
    elif ldk_1f:
        cands_meta.append(("1f_ldk_main", f"1F {ldk_1f.name}（平屋メイン冷房）", ldk_1f, False))

    det_main = (upper_ac_audit or {}).get("mainCoolingAc") or {}
    if det_main.get("detected") and det_main.get("roomRef"):
        rm_det = next((r for r in model.rooms if r.ref == det_main["roomRef"]), None)
        if rm_det and all(rm_det.ref != cm[2].ref for cm in cands_meta):
            is_closed = det_main.get("placementGrade") == "warning_closed_room"
            cands_meta.insert(0, ("cad_detected", f"図面記載位置（{rm_det.story} {rm_det.name}）", rm_det, is_closed))

    evaluated: list[dict[str, Any]] = []
    for key, label, ac_rm, closed_flag in cands_meta[:3]:
        p_single = dict(cool_params)
        p_single["coolingMainRoomRef"] = ac_rm.ref
        p_single["coolingCapacityW"] = float(cool_params.get("coolingCapacityW") or 2800.0)
        p_single["auxCooling1FW"] = 0.0
        p_single["closedRoomCooling"] = closed_flag
        res_s = solve_scenario(model, "cooling", {}, p_single)
        hab_rs = [r for r in res_s["rooms"] if r["zoneKind"] == "habitable"]
        ldk_t = next((float(r["macroTempC"]) for r in res_s["rooms"] if ldk_1f and r["ref"] == ldk_1f.ref), 26.5)
        max_2f = max((float(r["macroTempC"]) for r in hab_rs if r["story"] != "1F"), default=ldk_t)
        hot_cnt = sum(1 for r in hab_rs if float(r["macroTempC"]) > 27.3)
        score = round(max(0.0, min(100.0, 92.0 - max(0.0, max_2f - 26.2) * 11.0 - max(0.0, ldk_t - 26.5) * 8.0 - hot_cnt * 7.0 - (14.0 if closed_flag else 0.0))), 1)
        story_rms = r2_rooms if ac_rm.story != "1F" else r1_rooms
        pref_bdir = str(cool_params.get("coolingMainBlowDir") or "")
        auto_xy, w_side, b_dir = _suggest_room_wall_ac_xy(ac_rm, story_rms, pref_bdir)
        if cool_params.get("coolingMainAt") and cool_params.get("coolingMainRoomRef") == ac_rm.ref:
            xy_suggest = [round(float(cool_params["coolingMainAt"][0]), 1), round(float(cool_params["coolingMainAt"][1]), 1)]
            if pref_bdir in ("E", "W", "N", "S"):
                b_dir = pref_bdir
                w_side = {"E": "W", "W": "E", "N": "S", "S": "N"}[b_dir]
        elif det_main.get("roomRef") == ac_rm.ref and det_main.get("unitXy"):
            xy_suggest = det_main.get("unitXy")
        else:
            xy_suggest = auto_xy
        evaluated.append({
            "key": key,
            "label": label,
            "story": ac_rm.story,
            "roomRef": ac_rm.ref,
            "roomName": ac_rm.name,
            "xy": xy_suggest,
            "wallSide": w_side,
            "blowDir": b_dir,
            "closedRoom": closed_flag,
            "singleAc1FLdkC": round(ldk_t, 2),
            "singleAc2FMaxC": round(max_2f, 2),
            "hotRoomCount": hot_cnt,
            "score": score,
        })

    evaluated.sort(key=lambda x: -x["score"])
    best_cool = evaluated[0] if evaluated else None

    # Evaluate whether 1F LDK needs a 2.0kW+ Auxiliary Cooling AC (Kaito Shokai Kimura rule!)
    aux_verdict: dict[str, Any] = {"needed": False}
    if has_2f and best_cool and ldk_1f:
        ldk_alone_c = best_cool["singleAc1FLdkC"]
        needs_aux = ldk_alone_c >= 26.8 or ldk_1f.area_m2 >= 28.0
        p_dual = dict(cool_params)
        p_dual["coolingMainRoomRef"] = best_cool["roomRef"]
        p_dual["coolingAux1FRoomRef"] = ldk_1f.ref
        p_dual["auxCooling1FW"] = 2200.0
        p_dual["closedRoomCooling"] = False
        res_dual = solve_scenario(model, "cooling", {}, p_dual)
        ldk_dual_c = next((float(r["macroTempC"]) for r in res_dual["rooms"] if r["ref"] == ldk_1f.ref), ldk_alone_c)
        det_aux = (upper_ac_audit or {}).get("auxCoolingAc1F") or {}
        lbb = ldk_1f.bbox_mm
        aux_xy = det_aux.get("unitXy") if det_aux.get("unitXy") else [round(lbb[2] - 200.0, 1), round((lbb[1] + lbb[3]) * 0.5, 1)]
        aux_verdict = {
            "needed": needs_aux,
            "roomRef": ldk_1f.ref,
            "roomName": ldk_1f.name,
            "recommendedKw": 2.2 if ldk_1f.area_m2 >= 33.0 else 2.0,
            "xy": aux_xy,
            "ldkTempWithoutAuxC": round(ldk_alone_c, 2),
            "ldkTempWithAuxC": round(ldk_dual_c, 2),
            "message": (
                f"1F {ldk_1f.name}（{ldk_1f.area_m2:.1f}㎡）は2Fメイン冷房(2.8kW)単独では約 {ldk_alone_c:.1f}℃ となるため、"
                f"1F冷房AC追加（定格2.0kW以上）を推奨します（併用時 約 {ldk_dual_c:.1f}℃）。"
                if needs_aux
                else f"2Fメイン冷房(2.8kW・居室ドア開放)のみで1F {ldk_1f.name}も約 {ldk_alone_c:.1f}℃ に維持可能です。"
            ),
        }

    return {
        "recommendedMain": best_cool,
        "candidates": evaluated,
        "aux1FCoolingVerdict": aux_verdict,
    }


def build_placement_and_deadzone_advice(
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    model: BuildingModel,
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    upper_ac_audit: dict[str, Any],
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run holistic BAQOOL practical placement & dead-zone (`BAQOOL範囲対象外`) diagnostics."""
    params = params or {}
    spec = (winter_res or {}).get("baqoolSpec") or {}
    raw_res = (winter_res or {}).get("baqoolRawResult") or {}
    crawl_blocks = list((winter_res or {}).get("crawlspaceBlocks") or [])
    room_no_by_ref = {str(k): int(v) for k, v in ((winter_res or {}).get("globalNoByRef") or {}).items()}
    cad_hints = (winter_res or {}).get("existingCadHints") or {}
    excluded_2f = list((winter_res or {}).get("excluded2FChases") or [])

    temp_by_no = {int(r["no"]): float(r["temp"]) for r in (raw_res.get("rooms") or [])}
    fnd_ops = list((spec.get("openings") or {}).get("foundation") or [])
    hops, jintsuko_recs, cold_bays = _crawlspace_bfs_and_jintsuko(crawl_blocks, fnd_ops, temp_by_no)

    # Collect 2F overhang warnings (`外気に接する床・床ガラリ設置不可範囲`)
    overhang_warnings: list[dict[str, Any]] = []
    for rz in model.rooms:
        if rz.story != "1F" and rz.overhang_m2 >= 0.75:
            overhang_warnings.append({
                "roomRef": rz.ref,
                "roomName": rz.name,
                "story": rz.story,
                "overhangAreaM2": round(rz.overhang_m2, 2),
                "note": f"{rz.story} {rz.name}: 外気に接する床（オーバーハング {rz.overhang_m2:.1f}㎡）は床ガラリ設置不可・床表面温度低下に注意",
            })

    # Per-room traffic-light circulation status (`good` 🟢 / `mild_cool` 🟡 / `poor` 🔴)
    excl_refs = {e["roomRef"] for e in excluded_2f}
    room_status: list[dict[str, Any]] = []
    c_by_ref = {r["ref"]: r for r in (summer_res or {}).get("rooms") or []}
    for wr in (winter_res or {}).get("rooms") or []:
        rref = wr["ref"]
        wt = float(wr.get("macroTempC", wr.get("coreLowerTempC", 20.0)))
        ct = float((c_by_ref.get(rref) or {}).get("macroTempC", 26.0))
        zk = wr.get("zoneKind", "habitable")
        is_excl = rref in excl_refs
        if is_excl or (zk == "habitable" and wt < 18.0) or (zk != "habitable" and zk != "bath" and wt < 16.0):
            light = "red"
            badge = "要対策/対象外リスク" if is_excl else "循環不足(低温)"
        elif (zk == "habitable" and wt < 20.0) or (zk != "habitable" and zk != "bath" and wt < 18.0):
            light = "yellow"
            badge = "やや低温"
        else:
            light = "green"
            badge = "良好"
        room_status.append({
            "roomRef": rref,
            "roomName": wr["name"],
            "story": wr["story"],
            "zoneKind": zk,
            "winterTempC": round(wt, 1),
            "summerTempC": round(ct, 1),
            "trafficLight": light,
            "badge": badge,
            "baqoolExcludedRisk": is_excl,
        })

    uf_ac_rec = (
        _recommend_underfloor_ac_spots(model, spec, crawl_blocks, room_no_by_ref, cad_hints, True)
        if spec and crawl_blocks
        else {"recommended": None, "candidates": []}
    )
    cool_ac_rec = _recommend_cooling_ac_spots(model, upper_ac_audit, params)

    return {
        "roomTrafficLights": room_status,
        "deadZones": {
            "excluded2FRooms": excluded_2f,
            "overhangFloorRooms": overhang_warnings,
            "coldCrawlspaceBays": cold_bays,
            "totalDeadZoneCount": len(excluded_2f) + sum(1 for r in room_status if r["trafficLight"] == "red" and not r["baqoolExcludedRisk"]),
        },
        "recommendedJintsuko": jintsuko_recs,
        "underfloorAcPlacement": uf_ac_rec,
        "coolingAcPlacement": cool_ac_rec,
    }
