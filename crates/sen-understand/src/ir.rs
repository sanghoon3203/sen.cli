//! Unified Building IR (`sen-building-ir/1`) combining views, plan elements, levels, layers,
//! visible texts, Japanese module grid (`通り芯`), and L3 multi-story 2.5D/3D building assembly.

use crate::understand;
use crate::understand::assembly::assemble_models;
use sen_codec::record::Rec;
use sen_codec::view;
use sen_core::error::{fail_with, R};
use sen_core::fsx::sha256_hex;
use sen_core::json::{Obj, Value};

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
