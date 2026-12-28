"""Pure-Python OOXML (.xlsx) BAQOOL verification workbook exporter (`検算.xlsx`).

Generates valid Microsoft Excel / LibreOffice / Numbers `.xlsx` files using only Python stdlib
(`zipfile` + `xml.sax.saxutils`), requiring zero `openpyxl` dependency.

Sheets produced:
1. `室温確認`: Conditions, heating/cooling totals, design review gate, and room temperature table
2. `開口リスト`: All simulated inter-zone and exterior airflow paths (`m3/h`)
3. `伝熱リスト`: Component UA breakdown and room-by-room heat loss coefficients (`W/K`)
4. `外皮U値計算`: UA, etaAC, Insulation Grade, and Individual Window (Sash) U-value Audit Table
"""
from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape


def _col_letter(idx1: int) -> str:
    s = ""
    c = idx1
    while c > 0:
        s = chr(ord("A") + (c - 1) % 26) + s
        c = (c - 1) // 26
    return s


def _make_sheet_xml(rows: list[list[Any]], header_rows: set[int] | None = None, col_widths: list[float] | None = None) -> str:
    header_rows = header_rows or {1}
    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
    ]
    if col_widths:
        lines.append("  <cols>")
        for idx, w in enumerate(col_widths, start=1):
            lines.append(f'    <col min="{idx}" max="{idx}" width="{w:.1f}" customWidth="1"/>')
        lines.append("  </cols>")
    lines.append("  <sheetData>")
    for r_idx, row in enumerate(rows, start=1):
        style_id = "1" if r_idx in header_rows else "0"
        lines.append(f'    <row r="{r_idx}">')
        for c_idx, val in enumerate(row, start=1):
            if val is None or val == "":
                continue
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, bool):
                s = "TRUE" if val else "FALSE"
                lines.append(f'      <c r="{ref}" s="{style_id}" t="inlineStr"><is><t>{s}</t></is></c>')
            elif isinstance(val, (int, float)):
                lines.append(f'      <c r="{ref}" s="{style_id}" t="n"><v>{val}</v></c>')
            else:
                txt = escape(str(val))
                lines.append(f'      <c r="{ref}" s="{style_id}" t="inlineStr"><is><t>{txt}</t></is></c>')
        lines.append("    </row>")
    lines.append("  </sheetData>")
    lines.append("</worksheet>")
    return "\n".join(lines)


def _write_xlsx_package(out_path: Path, sheets: list[tuple[str, list[list[Any]], set[int], list[float]]]) -> str:
    out_path = out_path.expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '  <Default Extension="xml" ContentType="application/xml"/>',
        '  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    for idx in range(1, len(sheets) + 1):
        content_types.append(
            f'  <Override PartName="/xl/worksheets/sheet{idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
    content_types.append("</Types>")

    root_rels = "\n".join([
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>',
        "</Relationships>",
    ])

    wb_sheets = []
    wb_rels = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    for idx, (name, _, _, _) in enumerate(sheets, start=1):
        safe_name = escape(name[:31])
        wb_sheets.append(f'    <sheet name="{safe_name}" sheetId="{idx}" r:id="rId{idx}"/>')
        wb_rels.append(
            f'  <Relationship Id="rId{idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{idx}.xml"/>'
        )
    wb_rels.append(
        f'  <Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    )
    wb_rels.append("</Relationships>")

    workbook_xml = "\n".join([
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">',
        "  <sheets>",
        *wb_sheets,
        "  </sheets>",
        "</workbook>",
    ])

    styles_xml = "\n".join([
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        '  <fonts count="2">',
        '    <font><sz val="10"/><name val="Yu Gothic"/></font>',
        '    <font><b/><sz val="10"/><color rgb="FF182A44"/><name val="Yu Gothic"/></font>',
        "  </fonts>",
        '  <fills count="3">',
        '    <fill><patternFill patternType="none"/></fill>',
        '    <fill><patternFill patternType="gray125"/></fill>',
        '    <fill><patternFill patternType="solid"><fgColor rgb="FFE8EEF6"/></patternFill></fill>',
        "  </fills>",
        '  <borders count="2">',
        '    <border><left/><right/><top/><bottom/><diagonal/></border>',
        '    <border><left style="thin"/><right style="thin"/><top style="thin"/><bottom style="thin"/><diagonal/></border>',
        "  </borders>",
        '  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>',
        '  <cellXfs count="2">',
        '    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0"/>',
        '    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>',
        "  </cellXfs>",
        "</styleSheet>",
    ])

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "\n".join(content_types))
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", "\n".join(wb_rels))
        zf.writestr("xl/styles.xml", styles_xml)
        for idx, (_, rows, h_rows, widths) in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", _make_sheet_xml(rows, h_rows, widths))

    return str(out_path)


def export_sen_sim_xlsx(
    xlsx_path: str | Path,
    building_ir: dict[str, Any],
    uvalue_res: dict[str, Any],
    model: Any,
    winter_res: dict[str, Any] | None,
    summer_res: dict[str, Any] | None,
    review_gate: dict[str, Any],
    stage: str,
    input_gate: dict[str, Any] | None = None,
) -> str:
    """Write 5-sheet BAQOOL-format verification workbook (`検算.xlsx`) for a `sen_sim` run."""
    w_by_ref = {r["ref"]: r for r in (winter_res or {}).get("rooms", [])}
    c_by_ref = {r["ref"]: r for r in (summer_res or {}).get("rooms", [])}
    fname = building_ir.get("fileName") or "drawing.jww"

    # Sheet 1: 室温確認
    w_load_w = float((winter_res or {}).get("totalLoadW", 0.0))
    c_load_w = float((summer_res or {}).get("totalLoadW", 0.0))
    s1_rows: list[list[Any]] = [
        ["BAQOOL 室温確認・温熱負荷サマリー", "", "", "", "対象図面", fname, "フェーズ", stage],
        ["項目", "値", "単位", "判定・備考", "冬季項目", "値", "夏季項目", "値"],
        ["設計地域", uvalue_res.get("city", ""), f"R{uvalue_res.get('region', 6)}", uvalue_res.get("insulationGrade", ""), "外気温(冬)", (winter_res or {}).get("outdoorTempC"), "外気温(夏)", (summer_res or {}).get("outdoorTempC")],
        ["床下温度(冬)", (winter_res or {}).get("underfloorTempC"), "℃", "熱源室/床下チャンバー", "暖房総負荷(W)", round(w_load_w, 1), "冷房総負荷(W)", round(c_load_w, 1)],
        ["居室最小温度(冬)", (winter_res or {}).get("habitableMinCoreC"), "℃", "基準 >= 20.0℃", "暖房負荷(kW)", round(w_load_w / 1000.0, 3), "冷房負荷(kW)", round(c_load_w / 1000.0, 3)],
        ["Max温度差(冬)", (winter_res or {}).get("habitableSpreadC"), "℃", "基準 <= 3.5℃", "居室最大(冬)", (winter_res or {}).get("habitableMaxCoreC"), "居室最大(夏)", (summer_res or {}).get("habitableMaxCoreC")],
        ["設計確認ゲート", "PASS" if review_gate.get("passed") else "要確認", "", "; ".join(review_gate.get("reasons") or []) or "基準適合", "", "", "", ""],
        [],
        ["室番号", "階", "室名", "種別", "面積(m2)", "冬 マクロ(℃)", "冬 3分割平均(℃)", "冬 水平最小(℃)", "水平温度差(℃)", "ショートサーキット(%)", "夏 3分割平均(℃)", "夏 水平最大(℃)", "暖房供給熱量(W)"],
    ]
    crawl_blocks = list((winter_res or {}).get("crawlspaceBlocks") or [])
    global_no = {str(k): int(v) for k, v in ((winter_res or {}).get("globalNoByRef") or {}).items()}
    raw_temp_by_no = {int(r["no"]): float(r["temp"]) for r in (((winter_res or {}).get("baqoolRawResult") or {}).get("rooms") or [])}
    for cb in crawl_blocks:
        bno = int(cb["no"])
        s1_rows.append([
            bno,
            "B(床下)",
            cb.get("name", f"床下{bno}"),
            cb.get("zone_kind", "crawlspace"),
            round(float(cb.get("area_m2", 0.0)), 2),
            round(raw_temp_by_no.get(bno, 0.0), 2),
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        ])
    for idx, r in enumerate(model.rooms, start=1):
        wr = w_by_ref.get(r.ref, {})
        cr = c_by_ref.get(r.ref, {})
        g_no = global_no.get(r.ref, idx + len(crawl_blocks))
        s1_rows.append([
            g_no,
            r.story,
            r.name,
            r.zone_kind,
            round(r.area_m2, 2),
            wr.get("macroTempC") if wr else None,
            wr.get("coreLowerTempC") if wr else None,
            wr.get("perimeterTempC") if wr else None,
            wr.get("horizontalSpreadC") if wr else None,
            wr.get("shortCircuitPct") if wr else None,
            cr.get("coreLowerTempC") if cr else None,
            cr.get("perimeterTempC") if cr else None,
            wr.get("netSupplyW") if wr else None,
        ])

    # Sheet 2: 開口リスト
    s2_rows: list[list[Any]] = [
        ["No", "運転モード", "開口・風路名", "流出元", "流入先", "風量(m3/h)"],
    ]
    flow_no = 1
    for mlabel, res_obj in (("冬季暖房", winter_res), ("夏季冷房", summer_res)):
        if not res_obj:
            continue
        for fl in res_obj.get("flows", []):
            s2_rows.append([
                flow_no,
                mlabel,
                fl.get("name", ""),
                fl.get("from", ""),
                fl.get("to", ""),
                round(float(fl.get("m3h", 0.0)), 1),
            ])
            flow_no += 1

    # Sheet 3: 伝熱リスト
    comp = uvalue_res.get("components") or {}
    s3_rows: list[list[Any]] = [
        ["部位名", "熱貫流率U(W/m2K)", "面積(m2)", "熱損失係数H(W/K)", "備考"],
    ]
    for key, label in (
        ("wall", "外壁(正味)"),
        ("window", "開口部(サッシュ)"),
        ("roof", "屋根・天井"),
        ("overhangFloor", "外気床(オーバーハング)"),
        ("foundation", "基礎(等価)"),
    ):
        c = comp.get(key) or {}
        s3_rows.append([label, c.get("u"), c.get("areaM2"), c.get("qWK"), ""])
    s3_rows.append([])
    s3_rows.append(["室Ref", "階", "室名", "種別", "外気側UA(W/K)", "基礎側UA(W/K)", "日射W係数"])
    for r in model.rooms:
        s3_rows.append([r.ref, r.story, r.name, r.zone_kind, round(r.ua_out_wk, 3), round(r.ua_gnd_wk, 3), round(r.solar_win_w_factor, 2)])
    if model.has_underfloor:
        s3_rows.append(["underfloor", "B", "床下チャンバー", "plenum", 0.0, round(model.underfloor_gnd_ua_wk, 3), 0.0])

    # Sheet 4: 外皮U値計算 (with 基礎A/B comparison, ηAH, Q値, 8-ori sash audit)
    fnd_c = uvalue_res.get("foundationComparison") or {}
    fa = fnd_c.get("foundationA") or {}
    fb = fnd_c.get("foundationB") or {}
    eave_s = uvalue_res.get("eaveShading") or {}
    s4_rows: list[list[Any]] = [
        ["外皮U値・ηAC/ηAH・基礎A/B比較・個別サッシュ監査表", "", "", "", "", "", "", "", "", ""],
        ["設計地域", uvalue_res.get("city"), "地域区分", uvalue_res.get("region"), "UA値(W/m2K)", uvalue_res.get("uaValueWM2K"), "Q値(W/m2K)", uvalue_res.get("qValueWM2K"), "断熱等級", uvalue_res.get("insulationGrade")],
        ["冷房期ηAC(%)", uvalue_res.get("etaAC"), "暖房期ηAH(%)", uvalue_res.get("etaAH"), "延床面積(m2)", uvalue_res.get("floorAreaM2"), "外皮総面積(m2)", uvalue_res.get("envelopeAreaM2"), "総熱損失Σ(UA)", uvalue_res.get("totalHeatLossWK")],
        ["基礎A(新)ψA/QA", f"{fa.get('psiWMK', '-')} / {fa.get('qWK', '-')}", "基礎B(旧)ψB/QB", f"{fb.get('psiEffWMK', '-')} / {fb.get('qWK', '-')}", "B vs A差(%)", fnd_c.get("diffPctBvsA"), "採用基礎式", f"基礎{fnd_c.get('selectedMethod', 'A')}", "庇補正fC/fH", f"{eave_s.get('fC', '-')} / {eave_s.get('fH', '-')}"],
        [],
        ["No", "シリーズ", "型番(コード)", "方位", "幅W(m)", "高H(m)", "面積(m2)", "U値(W/m2K)", "ηC / ηH", "確認状態"],
    ]
    for idx, s in enumerate(uvalue_res.get("sashes", []), start=1):
        u_val = s.get("u_W_m2K")
        area = float(s.get("area_m2", 0.0))
        status = f"確定({s.get('uSource', 'catalog')})" if u_val is not None else "未確認(要回答)"
        eta_str = f"{s.get('etaC', '-')} / {s.get('etaH', '-')}"
        s4_rows.append([
            idx,
            s.get("series", "APW430"),
            s.get("code", ""),
            s.get("orientation", "-"),
            s.get("w_m"),
            s.get("h_m"),
            round(area, 3),
            u_val,
            eta_str,
            status,
        ])

    # Sheet 5: 抽出検算・規則判定 (InputManifest, Foundation AC3640, ふかし壁/PS >= 0.08m2, Heat Source Guidance)
    ig = input_gate or {}
    fa_aud = (winter_res or {}).get("foundationAudit") or {}
    ac_aud = fa_aud.get("acPlacement") or {}
    conn_aud = fa_aud.get("connectivity") or {}
    s5_rows: list[list[Any]] = [
        ["BAQOOL v2 抽出検算・建築規則判定シート", "", "判定状態", ig.get("status", "UNKNOWN"), "モード", ig.get("mode", "-")],
        ["チェック項目", "状態", "詳細", "", "", ""],
    ]
    for chk in ig.get("checks") or []:
        s5_rows.append([chk.get("label", ""), "OK" if chk.get("ok") else "MISSING", chk.get("detail", ""), "", "", ""])
    s5_rows.append([])
    s5_rows.append(["基礎・AC 3,640mm クリアランス & BFS 接続監査", "基礎方式", fa_aud.get("method", "-"), "全区画接続", conn_aud.get("allConnected", "-"), "孤立区画", str(conn_aud.get("isolatedZones", []))])
    s5_rows.append(["AC 3,640mm 前方障害なし", ac_aud.get("clearance3640Ok", True), "障害距離(mm)", ac_aud.get("clearDistMm", 3640), "ショートサーキットリスク", ac_aud.get("shortCircuitRisk", False)])
    s5_rows.append([])
    s5_rows.append(["ふかし壁 / PS 対象室", "種別/コード", "幅(mm)×奥行(mm)", "純有効面積A_net(m2)", "0.08m2基準", "隠蔽優先区分 / 経路", "外壁側D120確認"])
    for ch in (winter_res or {}).get("chaseAudit") or []:
        s5_rows.append([
            ch.get("toRoomName", ""),
            f"{ch.get('kind', 'fukashi')} / {ch.get('ductCode', 'D105')}",
            f"{int(ch.get('widthMm', 910))}×{int(ch.get('depthMm', 105))}",
            round(float(ch.get("netAreaM2", 0.0)), 4),
            "PASS" if ch.get("pass008") else "FAIL (<0.08)",
            f"{ch.get('hiddenZone', '-')} / {'直上直下(r=0.7)' if ch.get('straightVertical') else '横引折曲(r=0.5)'}",
            ch.get("throatWarning") or "OK",
        ])
    g = (winter_res or {}).get("heatSourceGuidance")
    if g:
        s5_rows.append([])
        s5_rows.append(["熱源室設定温度ガイダンス", "目標居室最小(℃)", g.get("targetHabitableC"), "必要熱源設定(℃)", g.get("requiredHeatSourceTempC"), "必要負荷(W)", f"{g.get('heatingLoadW')}W ({g.get('suggestedAcCapacity')})"])

    return _write_xlsx_package(
        Path(xlsx_path),
        [
            ("室温確認", s1_rows, {1, 2, 9}, [18, 10, 18, 16, 12, 13, 13, 13, 12, 16, 13, 13, 15]),
            ("開口リスト", s2_rows, {1}, [8, 14, 26, 16, 16, 14]),
            ("伝熱リスト", s3_rows, {1, 8}, [20, 18, 16, 18, 16, 16, 14]),
            ("外皮U値計算", s4_rows, {1, 2, 6}, [8, 12, 18, 8, 10, 10, 12, 13, 15, 22]),
            ("抽出検算・規則判定", s5_rows, {1, 2, 9, 12}, [28, 16, 24, 18, 14, 24, 14]),
        ],
    )


def export_baqool_spec_xlsx(
    xlsx_path: str | Path,
    spec: dict[str, Any],
    sim_result: dict[str, Any],
    meta: dict[str, Any] | None = None,
) -> str:
    """Export a BAQOOL `house_spec` + `sim_result` into a 4-sheet `検算.xlsx` workbook."""
    cond = (meta or {}).get("conditions_used") or spec.get("conditions") or {}
    rooms = sim_result.get("rooms", [])
    s1_rows: list[list[Any]] = [
        ["BAQOOL 室温確認表", "", "案件名", spec.get("project_name", "")],
        ["項目", "値", "単位", "備考"],
        ["外気温", sim_result.get("outdoorTemp"), "℃", ""],
        ["熱源室温度", cond.get("heat_source_temp", 30.0), "℃", ""],
        ["フィルター有無", "有り" if cond.get("grille_filter") else "無し", "", ""],
        ["暖房負荷", sim_result.get("heatingLoad"), "W", f"{float(sim_result.get('heatingLoad', 0.0)) / 1000.0:.3f} kW"],
        ["収束パス数", sim_result.get("passes"), "回", f"converged={sim_result.get('converged')}"],
        [],
        ["室番号", "階", "室名", "室温(℃)", "熱源", "負荷(W)"],
    ]
    floor_map = {int(r["no"]): r.get("floor", "") for r in spec.get("rooms", [])}
    for r in rooms:
        no = int(r["no"])
        s1_rows.append([
            no,
            floor_map.get(no, ""),
            r.get("name", ""),
            r.get("temp"),
            "熱源室" if r.get("heated") else "",
            r.get("load"),
        ])

    s2_rows: list[list[Any]] = [["No", "開口名", "From", "From室名", "To", "To室名", "風量(m3/h)"]]
    for o in sim_result.get("openings", []):
        if float(o.get("m3h", 0.0)) <= 0.0 and o.get("from") == o.get("to"):
            continue
        s2_rows.append([o.get("index"), o.get("name"), o.get("from"), o.get("fromName"), o.get("to"), o.get("toName"), o.get("m3h")])

    u_tbl = (spec.get("u_values") or {}).get("table") or {}
    s3_rows: list[list[Any]] = [["部位", "基準U値(W/m2K)"]]
    for k, v in u_tbl.items():
        s3_rows.append([k, v])

    s4_rows: list[list[Any]] = [["室番号", "タグ", "型番", "面積(m2)", "U値(W/m2K)", "熱損失UA(W/K)"]]
    for rno, parts in sorted(((spec.get("heat") or {}).get("exterior") or {}).items(), key=lambda kv: int(kv[0])):
        for w in parts.get("windows") or []:
            area = float(w.get("area", 0.0))
            u = w.get("u")
            s4_rows.append([int(rno), w.get("tag", ""), w.get("code", ""), area, u, round(area * float(u), 4) if u is not None else None])

    return _write_xlsx_package(
        Path(xlsx_path),
        [
            ("室温確認", s1_rows, {1, 2, 9}, [14, 10, 22, 14, 12, 14]),
            ("開口リスト", s2_rows, {1}, [8, 20, 10, 18, 10, 18, 14]),
            ("伝熱リスト", s3_rows, {1}, [20, 18]),
            ("外皮U値計算", s4_rows, {1}, [10, 12, 18, 12, 14, 16]),
        ],
    )
