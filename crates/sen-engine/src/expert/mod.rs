//! Holistic BAQOOL Master CAD Drafting Expert (`sen compose` + `sen-engine::expert`).
//! Turns rough / forgiving user requests into context-aware, collision-free, builder-faithful
//! residential CAD drawings using empirical rules learned from BAQOOL drawings.

pub mod anchor;
pub mod grid;
pub mod intent;
pub mod layout;
pub mod symbols;
pub mod verify;

use crate::draft::apply_ops_bytes;
use sen_codec::Doc;
use sen_core::error::{fail_with, R};
use sen_core::fsx::{self, sha256_hex};
use sen_core::json::{Obj, Value};
use sen_understand::understand::{self, plan, prim};
use std::path::Path;

fn select_plan_view_index(model: &understand::Model, request: &Value) -> Option<usize> {
    if let Some(vh) = request.get("view").and_then(Value::as_f64).filter(|v| *v >= 1.0) {
        let idx = (vh as usize).saturating_sub(1);
        if model.views.get(idx).is_some_and(|v| matches!(v.kind, "plan" | "foundation")) {
            return Some(idx);
        }
    }
    if let Some(st) = request.get("story").and_then(Value::as_str) {
        let needle = if st.contains('2') { "2階" } else { "1階" };
        if let Some((i, _)) = model.views.iter().enumerate().find(|(_, v)| {
            v.kind == "plan" && v.title.as_deref().is_some_and(|t| t.contains(needle))
        }) {
            return Some(i);
        }
    }
    model
        .views
        .iter()
        .enumerate()
        .filter(|(_, v)| v.kind == "plan")
        .max_by_key(|(_, v)| v.prims.len())
        .map(|(i, _)| i)
        .or_else(|| {
            model
                .views
                .iter()
                .enumerate()
                .max_by_key(|(_, v)| v.prims.len())
                .map(|(i, _)| i)
        })
}

pub fn compose_ops(doc: &Doc, file_name: Option<&str>, request: &Value) -> R<(Vec<Value>, Value)> {
    let model = understand::build(doc, file_name);
    let Some(pv_idx) = select_plan_view_index(&model, request) else {
        return fail_with("E_UNDERSTAND_VIEW", "no drawing view found for compose");
    };
    let pv = &model.views[pv_idx];
    let scale = if pv.scale.is_finite() && pv.scale > 0.0 { pv.scale } else { 50.0 };
    let pl = plan::plan(&model.flat, pv, &model.roles[pv_idx]);

    let compose_plan = intent::parse_request(request, doc, &pl, model.views.len());
    let layers = intent::resolve_target_layers(doc, pv.group as usize, scale);

    let plan_box = if !pl.walls.is_empty() {
        prim::bbox(pl.walls.iter().flat_map(|w| [w.a, w.b])).unwrap_or(pv.bbox)
    } else {
        pv.bbox
    };

    let mut grid = grid::InkOccupancyGrid::build(&model.flat, &pl, plan_box, scale, &layers.vent_layer);
    let verified = verify::run_compose_with_repair(&compose_plan, &pl, &mut grid, &layers, scale);

    let placed_json: Vec<Value> = verified
        .placed
        .iter()
        .map(|it| {
            Obj::new()
                .with("kind", it.kind.as_str())
                .with("room", it.room_name.as_str())
                .with("center", Value::Arr(vec![((it.center[0] * 10.0).round() / 10.0).into(), ((it.center[1] * 10.0).round() / 10.0).into()]))
                .with("angleDeg", it.angle_deg)
                .into()
        })
        .collect();

    let report = Obj::new()
        .with("schema", "sen-compose/1")
        .with("builderStyle", compose_plan.style.as_str())
        .with("autoCompleted", compose_plan.auto_completed)
        .with("planScale", scale)
        .with("targetView", format!("view:{}", pv_idx + 1))
        .with("targetLayers", Obj::new()
            .with("ventilationLayer", layers.vent_layer.as_str())
            .with("annotationLayer", layers.annotation_layer.as_str())
            .with("heatingLayer", layers.heat_layer.as_str())
            .with("strategy", layers.strategy))
        .with("opsCount", verified.ops.len())
        .with("placedCount", verified.placed.len())
        .with("placedItems", placed_json)
        .with("calloutGroups", layout::groups_to_json(&verified.groups))
        .with("audit", verified.audit.to_json())
        .into();

    Ok((verified.ops, report))
}

pub fn compose_bytes(bytes: &[u8], file_name: Option<&str>, request: &Value) -> R<(Vec<u8>, Value)> {
    let norm = sen_codec::jwc::normalize_to_jww_cow(bytes)?;
    let doc = sen_codec::decode(&norm, None)?;
    if let Some(p) = &doc.partial {
        return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
    }
    let (ops, mut report) = compose_ops(&doc, file_name, request)?;
    let (out_jww, ent_count) = apply_ops_bytes(&norm, &ops, "sen compose (expert drafting)")?;
    if let Value::Obj(o) = &mut report {
        o.set("entities", ent_count);
    }
    Ok((out_jww, report))
}

pub fn compose_file(file: &str, out: &str, request: &Value, svg_out: Option<&str>) -> R<Value> {
    let input = fsx::realpath(&fsx::cad_path(file)?)?;
    let target = fsx::cad_path(out)?;
    if target == input {
        return fail_with("E_OUTPUT_PATH", "never overwrite the input drawing");
    }
    let source_bytes = fsx::read(&fsx::path_buf(&input))?;
    let source_hash = sha256_hex(&source_bytes);
    let file_name = Path::new(&input).file_name().and_then(|n| n.to_str());
    let (out_jww, mut report) = compose_bytes(&source_bytes, file_name, request)?;
    let final_bytes = sen_codec::jwc::encode_jww_for_target(&out_jww, &target)?;
    fsx::write_new(&fsx::path_buf(&target), &final_bytes)?;
    let out_hash = sha256_hex(&final_bytes);

    if let Some(svg_path) = svg_out {
        if !svg_path.to_ascii_lowercase().ends_with(".svg") {
            return fail_with("E_CLI_OUT", "--svg must write a .svg file");
        }
        let args = request
            .get("view")
            .cloned()
            .map(|v| Obj::new().with("view", v))
            .unwrap_or_default();
        let (_, svg) = understand::render_file(&out_jww, file_name, &args)?;
        fsx::write_new(&fsx::path_buf(&fsx::resolve(svg_path)), svg.as_bytes())?;
        if let Value::Obj(o) = &mut report {
            o.set("svgOut", svg_path);
        }
    }

    if let Value::Obj(o) = &mut report {
        o.set("input", input);
        o.set("out", target);
        o.set("sourceHash", source_hash);
        o.set("outputHash", out_hash);
        o.set(
            "verifiedLevels",
            Value::Arr(vec!["L1".into(), "L2".into(), "codec-reread".into(), "readability-gate".into()]),
        );
    }
    Ok(report)
}
