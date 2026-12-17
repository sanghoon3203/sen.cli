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

    let mut extra_models: Vec<(Option<&str>, understand::Model)> = Vec::with_capacity(extras.len());
    for &(ebytes, ename) in extras {
        let enorm = sen_codec::jwc::normalize_to_jww_cow(ebytes)?;
        let edoc = sen_codec::decode(&enorm, None)?;
        if let Some(p) = &edoc.partial {
            return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
        }
        extra_models.push((ename, understand::build(&edoc, ename)));
    }

    let mut inputs: Vec<(Option<&str>, &understand::Model)> = Vec::with_capacity(1 + extra_models.len());
    inputs.push((file_name, &primary_model));
    for (ename, em) in &extra_models {
        inputs.push((*ename, em));
    }
    let assembly = assemble_models(&inputs);
    let asm_json = assembly.as_ref().map(|a| a.to_json()).unwrap_or(Value::Null);

    let mut texts = Vec::new();
    for e in &doc.entities {
        if let Rec::Moji(m) = &e.rec {
            let g = m.b.glayer as usize;
            let s = doc.header.scale(g);
            let scale = if s.is_finite() && s > 0.0 { s } else { 1.0 };
            texts.push(
                Obj::new()
                    .with("id", e.id.as_str())
                    .with("layer", e.layer())
                    .with("text", m.text.text.as_str())
                    .with("paperAt", Value::Arr(vec![m.start[0].into(), m.start[1].into()]))
                    .with("at", Value::Arr(vec![(m.start[0] * scale).into(), (m.start[1] * scale).into()]))
                    .with("height", m.size_y)
                    .into(),
            );
        }
    }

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

    let active_layers: Vec<Value> = view::layers(&doc)
        .into_iter()
        .filter(|ly| {
            let lid = ly.get("id").and_then(Value::as_str).unwrap_or("");
            let name = ly.get("name").and_then(Value::as_str).unwrap_or("");
            !name.is_empty() || doc.entities.iter().any(|e| e.layer() == lid)
        })
        .collect();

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
