//! Unified Building IR (`sen-building-ir/1`) combining views, plan elements, levels, layers,
//! visible texts, Japanese module grid (`通り芯`), and L3 multi-story 2.5D/3D building assembly.

use crate::understand;
use crate::understand::assembly::assemble_models;
use crate::understand::prim::{flatten, Prim, Shape};
use sen_codec::record::Rec;
use sen_codec::view;
use sen_core::error::{fail_with, R};
use sen_core::fsx::sha256_hex;
use sen_core::json::{Obj, Value};

fn r1(v: f64) -> f64 {
    if v.is_finite() { (v * 10.0).round() / 10.0 } else { 0.0 }
}

fn r3_rad(v: f64) -> f64 {
    if v.is_finite() { (v * 1000.0).round() / 1000.0 } else { 0.0 }
}

fn clean_jww_ctrl(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '^' {
            match chars.peek().copied() {
                Some('$') => {
                    chars.next();
                    if chars.peek().is_some_and(|n| n.is_ascii_alphanumeric()) {
                        chars.next();
                    }
                    continue;
                }
                Some('!') => {
                    chars.next();
                    continue;
                }
                Some('@') => {
                    chars.next();
                    while chars.peek().is_some_and(|n| n.is_ascii_alphanumeric()) {
                        chars.next();
                    }
                    continue;
                }
                _ => {}
            }
        }
        out.push(c);
    }
    out.trim().to_owned()
}

/// Extract a compact on-paper CAD vector backdrop (coordinates in paper mm)
/// for rendering official BAQOOL `SIM結果.pdf` overlays with real architectural linework.
pub fn extract_cad_backdrop(bytes: &[u8], file_name: Option<&str>) -> R<Value> {
    let norm = sen_codec::jwc::normalize_to_jww_cow(bytes)?;
    let doc = sen_codec::decode(&norm, None)?;
    if let Some(p) = &doc.partial {
        return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
    }
    let flat = flatten(&doc);
    let model = understand::build(&doc, file_name);

    let pbox = flat
        .paper
        .map(|(_, b)| b)
        .unwrap_or([-210.0, -148.5, 210.0, 148.5]);
    let (pw, ph) = ((pbox[2] - pbox[0]) * 0.06, (pbox[3] - pbox[1]) * 0.06);
    let p_frame = [pbox[0] - pw, pbox[1] - ph, pbox[2] + pw, pbox[3] + ph];
    let in_frame = |px: f64, py: f64| -> bool {
        px >= p_frame[0] && px <= p_frame[2] && py >= p_frame[1] && py <= p_frame[3]
    };

    let best_plan = model
        .views
        .iter()
        .filter(|v| v.kind == "plan")
        .max_by_key(|v| (usize::from(v.on_paper), v.prims.len()));
    let plan_group = best_plan.map(|v| v.group).unwrap_or(0);
    let plan_scale = best_plan
        .map(|v| v.scale)
        .filter(|s| s.is_finite() && *s > 0.0)
        .unwrap_or_else(|| {
            let s = flat.scales[plan_group as usize];
            if s.is_finite() && s > 0.0 { s } else { 100.0 }
        });

    let is_visible_prim = |p: &Prim| -> bool {
        let g = p.group as usize;
        let l = p.layer as usize;
        if g >= 16 || l >= 16 {
            return false;
        }
        if doc.header.group_state(g) == 0 || doc.header.layer_state(g, l) == 0 {
            return false;
        }
        // Hide BAQOOL plot-only layers (D:* and C:D) and Jw_cad non-printing aux pen 9
        if g == 13 || (g == 12 && l == 13) || p.color == 9 {
            return false;
        }
        let s = flat.scales[g];
        !(plan_scale >= 10.0 && s < 10.0)
    };

    let mut lines: Vec<(f64, [f64; 4], u16, u8)> = Vec::new();
    let mut foundation_lines: Vec<(f64, [f64; 4], u16, u8, String)> = Vec::new();
    let mut arcs: Vec<[f64; 6]> = Vec::new();
    let mut texts: Vec<(f64, f64, f64, f64, u16, String)> = Vec::new();

    let fnd_groups: std::collections::HashSet<u8> = model
        .views
        .iter()
        .filter(|v| v.kind == "foundation")
        .map(|v| v.group)
        .collect();

    for p in &flat.prims {
        let g = p.group as usize;
        let is_fnd_grp = g < 16
            && (doc.header.group_name(g).contains("基礎") || fnd_groups.contains(&p.group));
        if is_fnd_grp && p.color != 9 {
            let s = flat.scales[g];
            if s.is_finite() && s >= 10.0 {
                if let Shape::Line { a, b } = &p.shape {
                    let (ax, ay, bx, by) = (a[0] / s, a[1] / s, b[0] / s, b[1] / s);
                    if in_frame(ax, ay) || in_frame(bx, by) {
                        let len_mm = (bx - ax).hypot(by - ay);
                        if len_mm >= 0.08 {
                            foundation_lines.push((
                                len_mm,
                                [r1(ax), r1(ay), r1(bx), r1(by)],
                                p.color,
                                p.style,
                                p.layer_id(),
                            ));
                        }
                    }
                }
            }
        }
        if !is_visible_prim(p) {
            continue;
        }
        let s = flat.scales[p.group as usize].max(1e-6);
        match &p.shape {
            Shape::Line { a, b } => {
                let (ax, ay, bx, by) = (a[0] / s, a[1] / s, b[0] / s, b[1] / s);
                if !(in_frame(ax, ay) || in_frame(bx, by)) {
                    continue;
                }
                let len_mm = (bx - ax).hypot(by - ay);
                if len_mm < 0.05 {
                    continue;
                }
                lines.push((len_mm, [r1(ax), r1(ay), r1(bx), r1(by)], p.color, p.style));
            }
            Shape::Dim { a, b, text, at, h } => {
                let (ax, ay, bx, by) = (a[0] / s, a[1] / s, b[0] / s, b[1] / s);
                if in_frame(ax, ay) || in_frame(bx, by) {
                    let len_mm = (bx - ax).hypot(by - ay);
                    if len_mm >= 0.05 {
                        lines.push((len_mm, [r1(ax), r1(ay), r1(bx), r1(by)], p.color, p.style));
                    }
                }
                let (tx, ty) = (at[0] / s, at[1] / s);
                if in_frame(tx, ty) && texts.len() < 2000 {
                    let cleaned = clean_jww_ctrl(text);
                    if !cleaned.is_empty() && !cleaned.starts_with("Printer_") {
                        let ang = (by - ay).atan2(bx - ax).to_degrees();
                        texts.push((r1(tx), r1(ty), r1((*h / s).clamp(1.0, 12.0)), r1(ang), p.color, cleaned));
                    }
                }
            }
            Shape::Arc { c, r, start, sweep, full } => {
                let (cx, cy, rm) = (c[0] / s, c[1] / s, *r / s);
                if rm < 0.05 || !in_frame(cx, cy) {
                    continue;
                }
                if arcs.len() < 4000 {
                    let sw = if *full { std::f64::consts::TAU } else { *sweep };
                    arcs.push([r1(cx), r1(cy), r1(rm), r3_rad(*start), r3_rad(sw), p.color as f64]);
                }
            }
            Shape::Solid { p: quad } => {
                // Draw quad outline if visible
                let q0 = [quad[0][0] / s, quad[0][1] / s];
                if in_frame(q0[0], q0[1]) {
                    for k in 0..4 {
                        let pa = quad[k];
                        let pb = quad[(k + 1) % 4];
                        let (ax, ay, bx, by) = (pa[0] / s, pa[1] / s, pb[0] / s, pb[1] / s);
                        let len_mm = (bx - ax).hypot(by - ay);
                        if len_mm >= 0.08 {
                            lines.push((len_mm, [r1(ax), r1(ay), r1(bx), r1(by)], p.color, 1));
                        }
                    }
                }
            }
            Shape::Text { at, end, text, h } => {
                if texts.len() >= 2000 {
                    continue;
                }
                let (tx, ty) = (at[0] / s, at[1] / s);
                if !in_frame(tx, ty) {
                    continue;
                }
                if text.starts_with("Printer_")
                    || text.starts_with("View_")
                    || text.starts_with("Draw_")
                    || text.starts_with("^@BM")
                {
                    continue;
                }
                let cleaned = clean_jww_ctrl(text);
                if cleaned.is_empty() {
                    continue;
                }
                let (ex, ey) = (end[0] / s, end[1] / s);
                let ang = if (ex - tx).hypot(ey - ty) > 0.2 {
                    (ey - ty).atan2(ex - tx).to_degrees()
                } else {
                    0.0
                };
                texts.push((r1(tx), r1(ty), r1((*h / s).clamp(1.0, 12.0)), r1(ang), p.color, cleaned));
            }
            Shape::Point { .. } => {}
        }
    }

    if lines.len() > 18_000 {
        lines.sort_by(|a, b| b.0.total_cmp(&a.0));
        lines.truncate(18_000);
    }
    if foundation_lines.len() > 5_000 {
        foundation_lines.sort_by(|a, b| b.0.total_cmp(&a.0));
        foundation_lines.truncate(5_000);
    }

    let lines_v: Vec<Value> = lines
        .into_iter()
        .map(|(_, coords, col, sty)| {
            Value::Arr(vec![
                coords[0].into(),
                coords[1].into(),
                coords[2].into(),
                coords[3].into(),
                (col as usize).into(),
                (sty as usize).into(),
            ])
        })
        .collect();
    let foundation_lines_v: Vec<Value> = foundation_lines
        .into_iter()
        .map(|(_, coords, col, sty, lid)| {
            Value::Arr(vec![
                coords[0].into(),
                coords[1].into(),
                coords[2].into(),
                coords[3].into(),
                (col as usize).into(),
                (sty as usize).into(),
                lid.into(),
            ])
        })
        .collect();
    let arcs_v: Vec<Value> = arcs
        .into_iter()
        .map(|a| {
            Value::Arr(vec![
                a[0].into(),
                a[1].into(),
                a[2].into(),
                a[3].into(),
                a[4].into(),
                (a[5] as usize).into(),
            ])
        })
        .collect();
    let texts_v: Vec<Value> = texts
        .into_iter()
        .map(|(x, y, h, ang, col, txt)| {
            Value::Arr(vec![x.into(), y.into(), h.into(), ang.into(), (col as usize).into(), txt.into()])
        })
        .collect();

    Ok(Obj::new()
        .with("schema", "sen-cad-backdrop/1")
        .with("fileName", file_name.unwrap_or("drawing.jww"))
        .with("planGroup", format!("{:X}", plan_group))
        .with("scale", plan_scale)
        .with(
            "paperMm",
            Value::Arr(vec![r1(pbox[0]).into(), r1(pbox[1]).into(), r1(pbox[2]).into(), r1(pbox[3]).into()]),
        )
        .with("lines", lines_v)
        .with("foundationLines", foundation_lines_v)
        .with("arcs", arcs_v)
        .with("texts", texts_v)
        .into())
}

pub fn build_building_ir(bytes: &[u8], file_name: Option<&str>) -> R<Value> {
    build_building_ir_with_extras(bytes, file_name, &[])
}

pub fn build_building_ir_with_extras(
    bytes: &[u8],
    file_name: Option<&str>,
    extras: &[(&[u8], Option<&str>)],
) -> R<Value> {
    let fmt = sen_codec::jwc::detect_format(bytes)?;
    let source_hash = sha256_hex(bytes);
    let norm = sen_codec::jwc::normalize_to_jww_cow(bytes)?;
    let doc = sen_codec::decode(&norm, None)?;
    if let Some(p) = &doc.partial {
        return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
    }
    let outlined = understand::outline(&norm, file_name, &Obj::new())?;
    let primary_model = understand::build(&doc, file_name);

    let collect_doc_texts = |d: &sen_codec::Doc, flat_paper: Option<(&'static str, [f64; 4])>, fname: Option<&str>, out: &mut Vec<Value>| {
        let p_frame = flat_paper.map(|(_, b)| {
            let (pw, ph) = ((b[2] - b[0]) * 0.06, (b[3] - b[1]) * 0.06);
            [b[0] - pw, b[1] - ph, b[2] + pw, b[3] + ph]
        });
        for e in &d.entities {
            if let Rec::Moji(m) = &e.rec {
                let g = m.b.glayer as usize;
                let s = d.header.scale(g);
                let scale = if s.is_finite() && s > 0.0 { s } else { 1.0 };
                let on_paper = p_frame.is_none_or(|f| {
                    m.start[0] >= f[0] && m.start[0] <= f[2] && m.start[1] >= f[1] && m.start[1] <= f[3]
                });
                let mut obj = Obj::new()
                    .with("id", e.id.as_str())
                    .with("layer", e.layer())
                    .with("text", m.text.text.as_str())
                    .with("paperAt", Value::Arr(vec![m.start[0].into(), m.start[1].into()]))
                    .with("at", Value::Arr(vec![(m.start[0] * scale).into(), (m.start[1] * scale).into()]))
                    .with("height", m.size_y)
                    .with("onPaper", on_paper);
                if let Some(fnm) = fname {
                    obj.set("sourceFile", fnm);
                }
                out.push(obj.into());
            }
        }
    };

    let mut texts: Vec<Value> = Vec::new();
    collect_doc_texts(&doc, primary_model.flat.paper, file_name, &mut texts);

    let mut extra_models: Vec<(Option<&str>, understand::Model)> = Vec::with_capacity(extras.len());
    for &(ebytes, ename) in extras {
        let enorm = sen_codec::jwc::normalize_to_jww_cow(ebytes)?;
        let edoc = sen_codec::decode(&enorm, None)?;
        if let Some(p) = &edoc.partial {
            return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
        }
        let em = understand::build(&edoc, ename);
        collect_doc_texts(&edoc, em.flat.paper, ename, &mut texts);
        extra_models.push((ename, em));
    }

    let mut inputs: Vec<(Option<&str>, &understand::Model)> = Vec::with_capacity(1 + extra_models.len());
    inputs.push((file_name, &primary_model));
    for (ename, em) in &extra_models {
        inputs.push((*ename, em));
    }
    let assembly = assemble_models(&inputs);
    let asm_json = assembly.as_ref().map(|a| a.to_json()).unwrap_or(Value::Null);

    let mut total_views = 0usize;
    let mut total_rooms = 0usize;
    let mut total_walls = 0usize;
    let mut total_openings = 0usize;
    let mut total_findings = 0usize;
    let mut total_area_m2 = 0.0f64;

    if let Some(vs) = outlined.get("views").and_then(Value::as_arr) {
        total_views = vs.len();
        for v in vs {
            if let Some(el) = v.get("elements").filter(|x| !x.is_null()) {
                if let Some(rs) = el.get("rooms").and_then(Value::as_arr) {
                    total_rooms += rs.len();
                    for r in rs {
                        total_area_m2 += r.get("area").and_then(Value::as_f64).unwrap_or(0.0);
                    }
                }
                if let Some(ws) = el.get("walls").and_then(Value::as_arr) {
                    total_walls += ws.len();
                }
                if let Some(os) = el.get("openings").and_then(Value::as_arr) {
                    total_openings += os.len();
                }
                if let Some(fs) = el.get("findings").and_then(Value::as_arr) {
                    total_findings += fs.len();
                }
            }
        }
    }

    let mut counts_by_layer: std::collections::HashMap<String, usize> = std::collections::HashMap::new();
    for e in &doc.entities {
        *counts_by_layer.entry(e.layer()).or_insert(0) += 1;
    }

    let all_layers: Vec<Value> = view::layers(&doc)
        .into_iter()
        .map(|mut ly| {
            if let Value::Obj(o) = &mut ly {
                let lid = o.get("id").and_then(Value::as_str).unwrap_or("");
                let cnt = counts_by_layer.get(lid).copied().unwrap_or(0);
                o.set("entityCount", cnt);
            }
            ly
        })
        .collect();

    let active_layers: Vec<Value> = all_layers
        .iter()
        .filter(|ly| {
            let name = ly.get("name").and_then(Value::as_str).unwrap_or("");
            let cnt = ly.get("entityCount").and_then(Value::as_f64).unwrap_or(0.0) as usize;
            !name.is_empty() || cnt > 0
        })
        .cloned()
        .collect();

    let plan_view = outlined
        .get("views")
        .and_then(Value::as_arr)
        .and_then(|vs| vs.iter().find(|v| v.get("type").and_then(Value::as_str) == Some("plan")));
    let plan_group = plan_view
        .and_then(|v| v.get("group").and_then(Value::as_str))
        .and_then(|g| usize::from_str_radix(g, 16).ok())
        .unwrap_or(0);
    let raw_scale = doc.header.scale(plan_group);
    let plan_scale = if raw_scale.is_finite() && raw_scale > 0.0 { raw_scale } else { 100.0 };

    let matches_vent_name = |s: &str| {
        ["換気", "BAQOOL", "空調", "プロット"].iter().any(|k| s.contains(k))
    };
    let matches_heat_name = |s: &str| {
        ["ＰＨ", "PH", "暖房", "床下"].iter().any(|k| s.contains(k))
    };

    let mut vent_layer: Option<(String, &'static str)> = None;
    let mut heat_layer: Option<String> = None;

    for ly in &all_layers {
        let lid = ly.get("id").and_then(Value::as_str).unwrap_or("");
        let name = ly.get("name").and_then(Value::as_str).unwrap_or("");
        let sc = ly.get("scale").and_then(Value::as_f64).unwrap_or(plan_scale);
        let prot = ly.get("protect").and_then(Value::as_f64).unwrap_or(0.0) as u32;
        if prot != 0 || (sc - plan_scale).abs() > 1e-3 {
            continue;
        }
        if vent_layer.is_none() && matches_vent_name(name) {
            vent_layer = Some((lid.to_owned(), "named-ventilation-layer"));
        }
        if heat_layer.is_none() && matches_heat_name(name) {
            heat_layer = Some(lid.to_owned());
        }
    }

    if vent_layer.is_none() {
        // Check upper groups (E, D, C, B) for an existing ventilation/IC text layer or clean empty layer at plan_scale
        for g in [14usize, 13, 12, 11, 10] {
            let gscale = doc.header.scale(g);
            if !gscale.is_finite() || (gscale - plan_scale).abs() > 1e-3 {
                continue;
            }
            let prefix = format!("{:X}:", g);
            let existing_ic = texts.iter().find(|tv| {
                let lid = tv.get("layer").and_then(Value::as_str).unwrap_or("");
                let txt = tv.get("text").and_then(Value::as_str).unwrap_or("");
                lid.starts_with(&prefix) && ["ガラリ", "ｶﾞﾗﾘ", "換気", "給気", "排気", "ふかし"].iter().any(|k| txt.contains(k))
            });
            if let Some(tv) = existing_ic {
                let lid = tv.get("layer").and_then(Value::as_str).unwrap_or("E:0");
                vent_layer = Some((lid.to_owned(), "existing-ic-group"));
                break;
            }
        }
    }

    if vent_layer.is_none() {
        // Find an empty unnamed / non-protected layer at plan_scale in upper groups (E..A) or unused layers >= 8 in plan_group
        for g in [14usize, 13, 12, 11, 10, plan_group] {
            let gscale = doc.header.scale(g);
            if !gscale.is_finite() || (gscale - plan_scale).abs() > 1e-3 {
                continue;
            }
            let layers_order: &[usize] = if g == plan_group {
                &[13, 14, 15, 8, 9, 10, 11, 12]
            } else {
                &[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
            };
            for &l in layers_order {
                let lid = format!("{:X}:{:X}", g, l);
                let cnt = counts_by_layer.get(&lid).copied().unwrap_or(0);
                let prot = doc.header.layer_protect(g, l);
                let lname = doc.header.layer_name(g, l);
                let safe_name = lname.is_empty() || lname.starts_with("ﾚｲﾔ") || matches_vent_name(lname) || ["その他", "設備", "補助"].iter().any(|k| lname.contains(k));
                if cnt == 0 && prot == 0 && safe_name {
                    vent_layer = Some((lid, "empty-same-scale-layer"));
                    break;
                }
            }
            if vent_layer.is_some() {
                break;
            }
        }
    }

    let (vent_lid, router_strategy) = vent_layer.unwrap_or_else(|| (format!("{:X}:E", plan_group), "fallback-plan-group"));
    let heat_lid = heat_layer.unwrap_or_else(|| vent_lid.clone());
    let overlay_target = Obj::new()
        .with("ventilationLayer", vent_lid.as_str())
        .with("heatingLayer", heat_lid.as_str())
        .with("annotationLayer", vent_lid.as_str())
        .with("scale", plan_scale)
        .with("strategy", router_strategy);

    let (stories_count, module_mm, wall_direct_ratio, env_floor_m2) = match &assembly {
        Some(a) => (
            a.stories.len(),
            Some(a.module_mm),
            a.structural_check.as_ref().map(|sc| sc.wall_direct_ratio),
            a.envelope.total_conditioned_floor_area_m2,
        ),
        None => (0, None, None, (total_area_m2 * 100.0).round() / 100.0),
    };

    Ok(Obj::new()
        .with("schema", "sen-building-ir/1")
        .with("format", fmt.as_str())
        .with("sourceHash", source_hash)
        .with("fileName", file_name.map(Value::from).unwrap_or(Value::Null))
        .with("version", doc.version)
        .with("units", "model-mm")
        .with("layers", active_layers)
        .with("overlayTarget", overlay_target)
        .with("views", outlined.get("views").cloned().unwrap_or_else(|| Value::Arr(vec![])))
        .with("assembly", asm_json)
        .with("blocks", outlined.get("blocks").cloned().unwrap_or(Value::Null))
        .with("texts", texts)
        .with(
            "summary",
            Obj::new()
                .with("views", total_views)
                .with("stories", stories_count)
                .with("moduleMm", module_mm)
                .with("wallDirectRatio", wall_direct_ratio)
                .with("rooms", total_rooms)
                .with("walls", total_walls)
                .with("openings", total_openings)
                .with("roomAreaM2", if stories_count > 1 { env_floor_m2 } else { (total_area_m2 * 100.0).round() / 100.0 })
                .with("findings", total_findings)
                .with("entities", doc.entities.len()),
        )
        .into())
}
