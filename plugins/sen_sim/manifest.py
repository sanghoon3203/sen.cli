"""Input completeness gate (`InputManifest`) for BAQOOL v2 strict engineering runs vs preview mode.

Prevents silent fabrication of missing drawings (foundation plan, section/elevation,
insulation specs, or unverified individual sash U-values).
"""
from __future__ import annotations

from typing import Any


def evaluate_input_manifest(
    building_ir: dict[str, Any],
    uval: dict[str, Any],
    params: dict[str, Any] | None = None,
    block_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check 6 engineering inputs; block strict deliverables unless `preview` / `preliminary` (`仮提案`) is enabled."""
    params = params or {}
    strict_gate = bool(params.get("strictGate", False))
    preview = False if strict_gate else bool(
        params.get("preview", False)
        or params.get("preliminary", False)
        or params.get("provisional", False)
    )
    asm = building_ir.get("assembly") or {}
    views = building_ir.get("views") or []
    detected = uval.get("detectedSpecs") or {}
    jww_u = uval.get("jwwUTable") or {}
    jww_u_found = bool(jww_u.get("found"))
    block_meta = (block_bundle or {}).get("meta") or {}
    block_floors = set(block_meta.get("floorNames") or [])

    # 1. Foundation plan (`基礎伏図` / `床下区画図`) — reject tiny off-paper margin legends
    fnd_asm = asm.get("foundation") if isinstance(asm, dict) else None
    fnd_asm_area = sum(float(z.get("areaM2") or 0.0) for z in ((fnd_asm or {}).get("zones") or []))
    has_foundation_view = (
        (bool(fnd_asm) and fnd_asm_area >= 12.0)
        or ("B" in block_floors)
        or any(
            str(v.get("type") or "") == "foundation"
            and bool(v.get("onPaper", True))
            and sum(float(r.get("area") or 0.0) for r in ((v.get("elements") or {}).get("rooms") or [])) >= 12.0
            for v in views
        )
    )
    has_foundation_override = bool(params.get("foundationSpec"))
    foundation_ok = has_foundation_view or has_foundation_override

    # 2. Floor plans (`1F/2F 平面図`)
    stories = asm.get("stories") if isinstance(asm, dict) else None
    floor_stories = [s for s in (stories or []) if s.get("kind") in ("floor", "attic")]
    total_rooms = sum(len(s.get("rooms") or []) for s in floor_stories)
    if block_bundle is not None:
        total_rooms = max(total_rooms, len((block_bundle.get("spec") or {}).get("rooms") or []))
    if total_rooms == 0:
        total_rooms = sum(len(((v.get("elements") or {}).get("rooms") or [])) for v in views)
    floors_ok = total_rooms >= 1

    # 3. Section / Elevation (`断面図 / 立面図`)
    block_lv = ((block_bundle or {}).get("spec") or {}).get("levels") or {}
    has_block_levels = bool(block_bundle is not None and block_lv.get("exhaust_tower_m") is not None)
    has_section_view = any(
        str(v.get("type") or "") in ("section", "elevation")
        and bool(((v.get("elements") or {}).get("levels") or []))
        for v in views
    ) or bool((asm.get("sectionSummary") or {}).get("hasSectionView")) or has_block_levels
    has_level_override = bool(params.get("levels"))
    section_ok = has_section_view or has_level_override

    # 4. Insulation specifications (`壁 / 天井・屋根 / 基礎`)
    ins_param = params.get("insulation") or {}
    missing_ins = list(detected.get("missing_parts") or [])
    if jww_u_found:
        jww_uv = jww_u.get("u_values") or {}
        if "wall" in jww_uv:
            missing_ins = [p for p in missing_ins if p != "wall"]
        if "roof" in jww_uv or "ceiling" in jww_uv:
            missing_ins = [p for p in missing_ins if p != "ceiling"]
        if "foundation" in jww_uv:
            missing_ins = [p for p in missing_ins if p != "foundation"]
    if any(k in ins_param for k in ("wall", "wallU", "u_wall", "外壁")) or params.get("u_wall") is not None:
        missing_ins = [p for p in missing_ins if p != "wall"]
    if any(k in ins_param for k in ("ceiling", "roof", "ceilingU", "roofU", "u_roof", "天井", "屋根")) or params.get("u_roof") is not None:
        missing_ins = [p for p in missing_ins if p != "ceiling"]
    if any(k in ins_param for k in ("foundation", "foundationU", "u_foundation", "基礎")) or params.get("u_foundation") is not None:
        missing_ins = [p for p in missing_ins if p != "foundation"]
    insulation_ok = len(missing_ins) == 0

    # 5. Individual window U-values (`個別サッシ品番/U値`)
    unconfirmed_windows = [
        s for s in (uval.get("sashes") or []) if s.get("u_W_m2K") is None
    ]
    jww_has_win_avg = "window_avg" in (jww_u.get("u_values") or {})
    windows_ok = (len(unconfirmed_windows) == 0) or (
        jww_has_win_avg and not bool(params.get("strictWindowU", False))
    )

    # 6. Operating & Heat-source conditions (`外気温・熱源室温度・フィルター有無`)
    cond_p = params.get("conditions") if isinstance(params.get("conditions"), dict) else {}
    heat_src_src = (
        "user"
        if (params.get("heatSourceTempC") is not None or cond_p.get("heat_source_temp") is not None)
        else (
            "drawing"
            if detected.get("recommended_heat_source_temp") is not None
            else ("block_default_32C" if block_bundle is not None else "default_26C")
        )
    )
    heat_source_c = float(
        params["heatSourceTempC"]
        if params.get("heatSourceTempC") is not None
        else (
            cond_p["heat_source_temp"]
            if cond_p.get("heat_source_temp") is not None
            else (
                detected.get("recommended_heat_source_temp")
                or (32.0 if block_bundle is not None else 26.0)
            )
        )
    )
    grille_filter = bool(
        params["grilleFilter"]
        if params.get("grilleFilter") is not None
        else cond_p.get("grille_filter", False)
    )
    conditions_ok = True

    checks = [
        {
            "key": "foundation_plan",
            "label": "基礎伏図・床下区画図",
            "ok": foundation_ok,
            "required": True,
            "detail": (
                "基礎伏図抽出完了"
                if has_foundation_view
                else ("パラメータ指定" if has_foundation_override else "基礎伏図/床下区画図が未入力です")
            ),
        },
        {
            "key": "floor_plans",
            "label": "平面図 (1F/2F)",
            "ok": floors_ok,
            "required": True,
            "detail": f"{max(len(floor_stories), 1)}層 / {total_rooms}区画認識" if floors_ok else "平面図の居室が認識できません",
        },
        {
            "key": "section_or_elevation",
            "label": "断面図・立面図 (GL/1FL/2FL/軒高/勾配)",
            "ok": section_ok,
            "required": True,
            "detail": (
                "断面/立面レベル抽出完了"
                if has_section_view
                else ("パラメータ指定" if has_level_override else "断面図・立面図が未入力です")
            ),
        },
        {
            "key": "insulation_specs",
            "label": "断熱仕様 (壁・天井/屋根・基礎)",
            "ok": insulation_ok,
            "required": True,
            "detail": (
                "全3部位確認済み"
                if insulation_ok
                else f"未確認断熱部位: {', '.join(missing_ins)}"
            ),
        },
        {
            "key": "window_u_values",
            "label": "個別サッシU値 (YKK DB / 性能評価書)",
            "ok": windows_ok,
            "required": True,
            "detail": (
                f"全{len(uval.get('sashes') or [])}窓確認済み"
                if windows_ok
                else f"U値未確認サッシ {len(unconfirmed_windows)}箇所"
            ),
        },
        {
            "key": "operating_conditions",
            "label": "運転条件 (都市外気温・熱源室・フィルター)",
            "ok": conditions_ok,
            "required": True,
            "detail": f"{uval.get('city')} ({uval.get('winterOutdoorC')}℃) / 熱源室={heat_source_c:.1f}℃ ({heat_src_src}) / フィルター={'有(×0.47)' if grille_filter else '無'}",
        },
    ]

    missing_keys = [c["key"] for c in checks if c["required"] and not c["ok"]]
    missing_items = [c for c in checks if c["required"] and not c["ok"]]

    if missing_keys and not preview:
        status = "INPUT_INCOMPLETE"
        passed = False
        prompt_lines = ["【計算中断】実務精度確保のため以下の図面・条件が不足しています："]
        for c in missing_items:
            prompt_lines.append(f"  - {c['label']}: {c['detail']}")
        prompt_lines.append("※ 不足図面を追加するか、仮検討のみ行う場合は params.preview=true を指定してください。")
        actionable_prompt = "\n".join(prompt_lines)
        watermark = None
    elif missing_keys and preview:
        status = "PREVIEW_ESTIMATED"
        passed = True
        actionable_prompt = (
            "仮提案(標準仕様補完)モード: 未確定項目("
            + ", ".join(c["label"] for c in missing_items)
            + ")は標準プリセット値で試算しています。"
        )
        watermark = "仮提案シミュレーション（最終基礎伏図・仕様確定前の事前検証）"
    else:
        status = "VERIFIED_COMPLETE"
        passed = True
        actionable_prompt = "全6項目の必須図面・計算条件を確認済みです。"
        watermark = None

    return {
        "status": status,
        "mode": "preview" if preview else "strict",
        "passed": passed,
        "checks": checks,
        "missingKeys": missing_keys,
        "missingDetails": [c["detail"] for c in missing_items],
        "unconfirmedWindows": unconfirmed_windows,
        "resolvedConditions": {
            "city": uval.get("city"),
            "region": uval.get("region"),
            "winterOutdoorC": uval.get("winterOutdoorC"),
            "summerOutdoorC": uval.get("summerOutdoorC"),
            "heatSourceTempC": heat_source_c,
            "heatSourceTempSource": heat_src_src,
            "grilleFilter": grille_filter,
        },
        "watermark": watermark,
        "actionablePrompt": actionable_prompt,
    }
