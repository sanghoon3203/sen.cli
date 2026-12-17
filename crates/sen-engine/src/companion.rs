//! Companion sheet drafting (`clone`, `blank` with optional extracted building geometry + `通り芯`,
//! or `overlay` multi-story 1F/2F superimposition & wall directness check).

use crate::draft::apply_ops_bytes;
use sen_codec::builder::blank_jww;
use sen_codec::record::Rec;
use sen_core::error::{fail_with, R};
use sen_core::fsx::{self, sha256_hex};
use sen_core::json::{Obj, Value};
use sen_understand::ir::build_building_ir_with_extras;
use std::path::Path;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CompanionMode {
    Clone,
    Blank,
    Overlay,
}

impl CompanionMode {
    pub fn parse(s: &str) -> R<Self> {
        match s.to_ascii_lowercase().as_str() {
            "clone" => Ok(CompanionMode::Clone),
            "blank" => Ok(CompanionMode::Blank),
            "overlay" => Ok(CompanionMode::Overlay),
            _ => fail_with(
                "E_CLI_USAGE",
                format!("unknown companion mode: {s} (expected clone, blank, or overlay)"),
            ),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            CompanionMode::Clone => "clone",
            CompanionMode::Blank => "blank",
            CompanionMode::Overlay => "overlay",
        }
    }
}

fn line_op(layer: &str, a: [f64; 2], b: [f64; 2], color: i64, style: i64) -> Value {
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "line")
                .with("layer", layer)
                .with("start", Value::Arr(vec![a[0].into(), a[1].into()]))
                .with("end", Value::Arr(vec![b[0].into(), b[1].into()]))
                .with(
                    "pen",
                    Obj::new()
                        .with("color", color)
                        .with("style", style)
                        .with("width", Value::Null),
                ),
        )
        .into()
}

fn arc_op(layer: &str, center: [f64; 2], radius: f64, color: i64, style: i64) -> Value {
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "arc")
                .with("layer", layer)
                .with("center", Value::Arr(vec![center[0].into(), center[1].into()]))
                .with("radius", radius)
                .with("startAngle", 0.0)
                .with("sweepAngle", 360.0)
                .with("flatness", Value::Null)
                .with("tilt", Value::Null)
                .with(
                    "pen",
                    Obj::new()
                        .with("color", color)
                        .with("style", style)
                        .with("width", Value::Null),
                ),
        )
        .into()
}

fn text_op(layer: &str, at: [f64; 2], text: &str, height: f64, color: i64) -> Value {
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "text")
                .with("layer", layer)
                .with("at", Value::Arr(vec![at[0].into(), at[1].into()]))
                .with("text", text)
                .with("height", height)
                .with("width", height)
                .with("spacing", 0)
                .with("angle", 0)
                .with("style", Value::Null)
                .with("color", color),
        )
        .into()
}

fn primary_scale(bytes: &[u8]) -> f64 {
    if let Ok(doc) = sen_codec::decode(bytes, None) {
        for g in 0..16 {
            let s = doc.header.scale(g);
            if s.is_finite() && s > 1.0 {
                return s;
            }
        }
    }
    100.0
}

fn pt_of(v: Option<&Value>) -> Option<[f64; 2]> {
    let arr = v?.as_arr()?;
    if arr.len() != 2 {
        return None;
    }
    Some([arr[0].as_f64()?, arr[1].as_f64()?])
}

fn draft_grid_axes(ops: &mut Vec<Value>, axes: &[Value], scale: f64) {
    let r = (3.5 * scale).clamp(150.0, 600.0);
    for ax in axes {
        let (Some(pa), Some(pb)) = (pt_of(ax.get("a")), pt_of(ax.get("b"))) else {
            continue;
        };
        if (pa[0] - pb[0]).abs() <= 1e-3 && (pa[1] - pb[1]).abs() <= 1e-3 {
            continue;
        }
        ops.push(line_op("0:0", pa, pb, 9, 5));
        if let Some(lbl) = ax.get("label").and_then(Value::as_str).filter(|s| !s.is_empty()) {
            ops.push(arc_op("0:0", pb, r, 9, 1));
            ops.push(text_op(
                "0:0",
                [pb[0] - r * 0.45, pb[1] - r * 0.35],
                lbl,
                3.0,
                9,
            ));
        }
    }
}

fn extract_base_ops(
    source_bytes: &[u8],
    file_name: Option<&str>,
    extras: &[(&[u8], Option<&str>)],
    scale: f64,
) -> R<Vec<Value>> {
    let ir = build_building_ir_with_extras(source_bytes, file_name, extras)?;
    let mut ops = Vec::new();
    let Some(views) = ir.get("views").and_then(Value::as_arr) else {
        return Ok(ops);
    };
    for v in views {
        let Some(el) = v.get("elements").filter(|x| !x.is_null()) else {
            continue;
        };
        if let Some(mg) = el.get("moduleGrid").filter(|x| !x.is_null()) {
            if let Some(ax) = mg.get("axesX").and_then(Value::as_arr) {
                draft_grid_axes(&mut ops, ax, scale);
            }
            if let Some(ay) = mg.get("axesY").and_then(Value::as_arr) {
                draft_grid_axes(&mut ops, ay, scale);
            }
        } else if let Some(grids) = el.get("grid").and_then(Value::as_arr) {
            for g in grids {
                if let (Some(pa), Some(pb)) = (pt_of(g.get("a")), pt_of(g.get("b"))) {
                    if (pa[0] - pb[0]).abs() > 1e-3 || (pa[1] - pb[1]).abs() > 1e-3 {
                        ops.push(line_op("0:0", pa, pb, 9, 5));
                    }
                }
            }
        }
        if let Some(rooms) = el.get("rooms").and_then(Value::as_arr) {
            for r in rooms {
                let mut pts: Vec<[f64; 2]> = Vec::new();
                if let Some(poly) = r.get("polygon").and_then(Value::as_arr) {
                    for p in poly {
                        if let Some(q) = pt_of(Some(p)) {
                            pts.push(q);
                        }
                    }
                }
                if pts.len() >= 3 {
                    for i in 0..pts.len() {
                        let a = pts[i];
                        let b = pts[(i + 1) % pts.len()];
                        if (a[0] - b[0]).abs() > 1e-3 || (a[1] - b[1]).abs() > 1e-3 {
                            ops.push(line_op("0:1", a, b, 2, 1));
                        }
                    }
                }
                if let Some(bb) = r.get("bbox").and_then(Value::as_arr) {
                    if bb.len() == 4 {
                        let cx = (bb[0].as_f64().unwrap_or(0.0) + bb[2].as_f64().unwrap_or(0.0)) / 2.0;
                        let cy = (bb[1].as_f64().unwrap_or(0.0) + bb[3].as_f64().unwrap_or(0.0)) / 2.0;
                        let label = r
                            .get("names")
                            .and_then(Value::as_arr)
                            .and_then(|ns| ns.first())
                            .and_then(Value::as_str)
                            .unwrap_or("Room");
                        ops.push(text_op("0:2", [cx, cy], label, 3.0, 2));
                    }
                }
            }
        }
    }
    Ok(ops)
}

fn overlay_ops(
    source_bytes: &[u8],
    file_name: Option<&str>,
    extras: &[(&[u8], Option<&str>)],
    scale: f64,
) -> R<Vec<Value>> {
    let ir = build_building_ir_with_extras(source_bytes, file_name, extras)?;
    let asm = ir
        .get("assembly")
        .filter(|v| !v.is_null())
        .ok_or_else(|| sen_core::error::Fail::with("E_COMPANION_ASSEMBLY", "no floor stories detected for overlay"))?;

    let mut ops = Vec::new();
    let stories = asm
        .get("stories")
        .and_then(Value::as_arr)
        .unwrap_or(&[]);
    let unsupported: Vec<String> = asm
        .get("structuralCheck")
        .and_then(|sc| sc.get("unsupportedUpperWalls"))
        .and_then(Value::as_arr)
        .map(|arr| {
            arr.iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();

    let mut max_y = 0.0f64;
    let mut min_x = 0.0f64;
    let mut have_box = false;

    if let Some(first) = stories.first() {
        if let Some(ax) = first.get("axesX").and_then(Value::as_arr) {
            draft_grid_axes(&mut ops, ax, scale);
        }
        if let Some(ay) = first.get("axesY").and_then(Value::as_arr) {
            draft_grid_axes(&mut ops, ay, scale);
        }
    }

    for st in stories {
        let sid = st.get("id").and_then(Value::as_str).unwrap_or("1F");
        let is_lower = sid == "1F" || sid == "FND";
        let wall_layer = if is_lower { "0:1" } else { "0:3" };
        let wall_color = if is_lower { 2 } else { 3 };

        if let Some(walls) = st.get("walls").and_then(Value::as_arr) {
            for w in walls {
                let (Some(pa), Some(pb)) = (pt_of(w.get("a")), pt_of(w.get("b"))) else {
                    continue;
                };
                if (pa[0] - pb[0]).abs() <= 1e-3 && (pa[1] - pb[1]).abs() <= 1e-3 {
                    continue;
                }
                min_x = if have_box { min_x.min(pa[0]).min(pb[0]) } else { pa[0].min(pb[0]) };
                max_y = if have_box { max_y.max(pa[1]).max(pb[1]) } else { pa[1].max(pb[1]) };
                have_box = true;

                let wref = w.get("ref").and_then(Value::as_str).unwrap_or("");
                if !is_lower && unsupported.iter().any(|u| u == wref) {
                    ops.push(line_op("0:4", pa, pb, 6, 2));
                } else {
                    ops.push(line_op(wall_layer, pa, pb, wall_color, 1));
                }
            }
        }

        if let Some(rooms) = st.get("rooms").and_then(Value::as_arr) {
            for r in rooms {
                if let Some(bb) = r.get("bbox").and_then(Value::as_arr) {
                    if bb.len() == 4 {
                        let cx = (bb[0].as_f64().unwrap_or(0.0) + bb[2].as_f64().unwrap_or(0.0)) / 2.0;
                        let cy = (bb[1].as_f64().unwrap_or(0.0) + bb[3].as_f64().unwrap_or(0.0)) / 2.0;
                        let offset_y = if is_lower { -120.0 } else { 120.0 };
                        let rname = r
                            .get("names")
                            .and_then(Value::as_arr)
                            .and_then(|ns| ns.first())
                            .and_then(Value::as_str)
                            .unwrap_or("Room");
                        ops.push(text_op(
                            "0:2",
                            [cx, cy + offset_y],
                            &format!("{sid} {rname}"),
                            2.5,
                            wall_color,
                        ));
                    }
                }
            }
        }
    }

    let mod_mm = asm
        .get("module")
        .and_then(|m| m.get("moduleMm"))
        .and_then(Value::as_f64)
        .unwrap_or(910.0);
    let area_m2 = asm
        .get("envelope")
        .and_then(|e| e.get("totalConditionedFloorAreaM2"))
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    let direct_pct = asm
        .get("structuralCheck")
        .and_then(|sc| sc.get("wallDirectRatio"))
        .and_then(Value::as_f64)
        .map(|r| format!("{:.1}%", r * 100.0))
        .unwrap_or_else(|| "N/A".into());
    let story_list: String = stories
        .iter()
        .filter_map(|s| s.get("id").and_then(Value::as_str))
        .collect::<Vec<_>>()
        .join("+");
    let banner = format!(
        "[L3 OVERLAY] Module: {:.0}mm | Stories: {} | Wall Direct Ratio: {} | Floor Area: {:.2}m2",
        mod_mm, story_list, direct_pct, area_m2
    );
    ops.push(text_op("0:2", [min_x, max_y + 1100.0], &banner, 3.5, 2));

    Ok(ops)
}

pub struct CompanionResult {
    pub bytes: Vec<u8>,
    pub entities: usize,
    pub ops_applied: usize,
    pub source_hash: String,
    pub output_hash: String,
}

pub fn create_companion_bytes(
    source_bytes: &[u8],
    file_name: Option<&str>,
    mode: CompanionMode,
    extract_base: bool,
    title: Option<&str>,
    extra_ops: &[Value],
) -> R<CompanionResult> {
    create_companion_bytes_with_extras(
        source_bytes,
        file_name,
        &[],
        mode,
        extract_base,
        title,
        extra_ops,
    )
}

pub fn create_companion_bytes_with_extras(
    source_bytes: &[u8],
    file_name: Option<&str>,
    extras: &[(&[u8], Option<&str>)],
    mode: CompanionMode,
    extract_base: bool,
    title: Option<&str>,
    extra_ops: &[Value],
) -> R<CompanionResult> {
    let source_hash = sha256_hex(source_bytes);
    let norm = sen_codec::jwc::normalize_to_jww_cow(source_bytes)?;
    let scale = primary_scale(&norm);
    let mut ops: Vec<Value> = Vec::new();
    let mut base_bytes = match mode {
        CompanionMode::Clone => norm.as_ref().to_vec(),
        CompanionMode::Blank => {
            if extract_base {
                ops.extend(extract_base_ops(&norm, file_name, extras, scale)?);
            }
            blank_jww(700, scale)
        }
        CompanionMode::Overlay => {
            ops.extend(overlay_ops(&norm, file_name, extras, scale)?);
            blank_jww(700, scale)
        }
    };

    if let Some(t) = title.filter(|s| !s.trim().is_empty()) {
        if mode == CompanionMode::Clone {
            let doc = sen_codec::decode(&base_bytes, None)?;
            if let Some(title_ent) = doc.entities.iter().find(|e| {
                matches!(&e.rec, Rec::Moji(m) if m.text.text.contains("平面図") || m.text.text.contains("ブロック割図") || m.text.text.contains("図"))
            }) {
                let mut set = Obj::new();
                for k in ["start", "end", "at", "center", "radius", "startAngle", "sweepAngle", "text", "height", "width", "angle"] {
                    set.set(k, Value::Null);
                }
                set.set("text", t);
                ops.push(Obj::new().with("op", "modify").with("id", title_ent.id.as_str()).with("set", set).into());
            } else {
                ops.push(text_op("0:2", [0.0, 0.0], t, 4.0, 2));
            }
        } else {
            ops.push(text_op("0:2", [0.0, -500.0], t, 4.0, 2));
        }
    }

    ops.extend(extra_ops.iter().cloned());
    let ops_applied = ops.len();
    let (out_bytes, count) = apply_ops_bytes(&base_bytes, &ops, "sen companion")?;
    base_bytes = out_bytes;
    let output_hash = sha256_hex(&base_bytes);
    Ok(CompanionResult {
        bytes: base_bytes,
        entities: count,
        ops_applied,
        source_hash,
        output_hash,
    })
}

pub fn create_companion_file(
    file: &str,
    out: &str,
    mode: CompanionMode,
    extract_base: bool,
    title: Option<&str>,
    extra_ops: &[Value],
) -> R<Value> {
    create_companion_file_with_extras(file, out, &[], mode, extract_base, title, extra_ops)
}

pub fn create_companion_file_with_extras(
    file: &str,
    out: &str,
    extra_files: &[String],
    mode: CompanionMode,
    extract_base: bool,
    title: Option<&str>,
    extra_ops: &[Value],
) -> R<Value> {
    let input = fsx::realpath(&fsx::cad_path(file)?)?;
    let target = fsx::cad_path(out)?;
    if target == input {
        return fail_with("E_OUTPUT_PATH", "never overwrite the input drawing");
    }
    let bytes = fsx::read(&fsx::path_buf(&input))?;

    let mut loaded_extras: Vec<(String, Vec<u8>)> = Vec::with_capacity(extra_files.len());
    for ef in extra_files {
        let ep = fsx::realpath(&fsx::cad_path(ef)?)?;
        let ebytes = fsx::read(&fsx::path_buf(&ep))?;
        let ename = Path::new(&ep)
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("extra.jww")
            .to_owned();
        loaded_extras.push((ename, ebytes));
    }
    let extra_refs: Vec<(&[u8], Option<&str>)> = loaded_extras
        .iter()
        .map(|(n, b)| (b.as_slice(), Some(n.as_str())))
        .collect();

    let res = create_companion_bytes_with_extras(
        &bytes,
        Some(&input),
        &extra_refs,
        mode,
        extract_base,
        title,
        extra_ops,
    )?;
    let out_bytes = sen_codec::jwc::encode_jww_for_target(&res.bytes, &target)?;
    let out_hash = sha256_hex(&out_bytes);
    fsx::write_new(&fsx::path_buf(&target), &out_bytes)?;
    Ok(Obj::new()
        .with("schema", "sen-companion/1")
        .with("input", input)
        .with("out", target)
        .with("mode", mode.as_str())
        .with("extractBase", extract_base)
        .with("sourceHash", res.source_hash)
        .with("outputHash", out_hash)
        .with("opsApplied", res.ops_applied)
        .with("entities", res.entities)
        .with("verifiedLevels", Value::Arr(vec!["L1".into(), "L2".into(), "codec-reread".into()]))
        .into())
}
