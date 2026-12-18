//! Master BAQOOL parametric CAD symbol synthesizer (`line` + `arc` + `CDataSolid` + `text`)
//! with strict CP932 encoding safety.

use super::anchor::PlacedItem;
use super::intent::{EquipKind, GrammarRules, LayerTargets};
use sen_codec::archive::encode_cp932;
use sen_core::json::{Obj, Value};

pub fn sanitize_cp932(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for ch in input.chars() {
        match ch {
            '\0' | '\r' | '\n' | '\t' => out.push(' '),
            '²' => out.push('2'),
            '³' => out.push('3'),
            '㎡' => out.push_str("m2"),
            '㎥' => out.push_str("m3"),
            'Ø' | '∅' => out.push('φ'),
            '〜' => out.push('～'),
            '℃' => out.push('℃'),
            _ => {
                let mut buf = [0u8; 4];
                let s = ch.encode_utf8(&mut buf);
                if encode_cp932(s).is_some() {
                    out.push(ch);
                } else {
                    out.push(' ');
                }
            }
        }
    }
    let trimmed = out.split_whitespace().collect::<Vec<_>>().join(" ");
    if trimmed.is_empty() {
        "-".to_owned()
    } else {
        trimmed
    }
}

pub fn line_op(layer: &str, a: [f64; 2], b: [f64; 2], color: i64, style: i64) -> Value {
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

pub fn arc_op(
    layer: &str,
    center: [f64; 2],
    radius: f64,
    start_deg: f64,
    sweep_deg: f64,
    color: i64,
    style: i64,
) -> Value {
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "arc")
                .with("layer", layer)
                .with("center", Value::Arr(vec![center[0].into(), center[1].into()]))
                .with("radius", (radius * 100.0).round() / 100.0)
                .with("startAngle", start_deg)
                .with("sweepAngle", sweep_deg)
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

pub fn solid_op(layer: &str, pts: &[[f64; 2]], color: i64) -> Value {
    let arr: Vec<Value> = pts
        .iter()
        .map(|p| Value::Arr(vec![((p[0] * 100.0).round() / 100.0).into(), ((p[1] * 100.0).round() / 100.0).into()]))
        .collect();
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "solid")
                .with("layer", layer)
                .with("points", arr)
                .with(
                    "pen",
                    Obj::new()
                        .with("color", color)
                        .with("style", 1)
                        .with("width", Value::Null),
                ),
        )
        .into()
}

pub fn text_op(layer: &str, at: [f64; 2], text: &str, paper_h: f64, color: i64) -> Value {
    let clean = sanitize_cp932(text);
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "text")
                .with("layer", layer)
                .with("at", Value::Arr(vec![((at[0] * 10.0).round() / 10.0).into(), ((at[1] * 10.0).round() / 10.0).into()]))
                .with("text", clean)
                .with("height", paper_h)
                .with("width", paper_h)
                .with("spacing", 0.0)
                .with("angle", 0.0)
                .with("style", Value::Null)
                .with("color", color),
        )
        .into()
}

pub fn solid_arrowhead_ops(
    layer: &str,
    tip: [f64; 2],
    dir_into_tip: [f64; 2],
    len_mm: f64,
    half_wid_mm: f64,
    color: i64,
) -> Value {
    let l = dir_into_tip[0].hypot(dir_into_tip[1]).max(1e-6);
    let ux = dir_into_tip[0] / l;
    let uy = dir_into_tip[1] / l;
    let nx = -uy;
    let ny = ux;
    let bx = tip[0] - ux * len_mm;
    let by = tip[1] - uy * len_mm;
    let p1 = [bx + nx * half_wid_mm, by + ny * half_wid_mm];
    let p2 = [bx - nx * half_wid_mm, by - ny * half_wid_mm];
    solid_op(layer, &[tip, p1, p2], color)
}

#[inline]
fn xf(center: [f64; 2], angle_deg: f64, local: [f64; 2]) -> [f64; 2] {
    let r = angle_deg.to_radians();
    let (c, s) = (r.cos(), r.sin());
    [center[0] + local[0] * c - local[1] * s, center[1] + local[0] * s + local[1] * c]
}

pub fn emit_symbol_ops(
    item: &PlacedItem,
    layers: &LayerTargets,
    grammar: &GrammarRules,
    scale: f64,
    ops: &mut Vec<Value>,
) {
    let ly = layers.vent_layer.as_str();
    let c = item.center;
    let ang = item.angle_deg;
    let col = grammar.equip_color;
    let arrow_col = 2;

    match item.kind {
        EquipKind::FloorGrille => {
            let hl = (item.size_mm[0] * 0.5).max(180.0);
            let hw = (item.size_mm[1] * 0.5).max(55.0);
            let p0 = xf(c, ang, [-hl, -hw]);
            let p1 = xf(c, ang, [hl, -hw]);
            let p2 = xf(c, ang, [hl, hw]);
            let p3 = xf(c, ang, [-hl, hw]);
            ops.push(line_op(ly, p0, p1, col, 1));
            ops.push(line_op(ly, p1, p2, col, 1));
            ops.push(line_op(ly, p2, p3, col, 1));
            ops.push(line_op(ly, p3, p0, col, 1));

            // Inner flange rectangle + louver slats along long axis (matches BAQOOL slottedGrilles motif)
            let il = hl - 25.0;
            let iw = hw - 22.0;
            if il > 60.0 && iw > 20.0 {
                let q0 = xf(c, ang, [-il, -iw]);
                let q1 = xf(c, ang, [il, -iw]);
                let q2 = xf(c, ang, [il, iw]);
                let q3 = xf(c, ang, [-il, iw]);
                ops.push(line_op(ly, q0, q1, col, 1));
                ops.push(line_op(ly, q2, q3, col, 1));
                let n_bars = ((il * 2.0) / 55.0).round() as isize;
                for k in -n_bars / 2..=n_bars / 2 {
                    let lx = (k as f64) * 55.0;
                    if lx.abs() <= il {
                        ops.push(line_op(ly, xf(c, ang, [lx, -iw]), xf(c, ang, [lx, iw]), col, 1));
                    }
                }
            }
        }
        EquipKind::ReturnGrille => {
            let hs = (item.size_mm[0] * 0.5).max(250.0);
            let p0 = [c[0] - hs, c[1] - hs];
            let p1 = [c[0] + hs, c[1] - hs];
            let p2 = [c[0] + hs, c[1] + hs];
            let p3 = [c[0] - hs, c[1] + hs];
            ops.push(line_op(ly, p0, p1, col, 1));
            ops.push(line_op(ly, p1, p2, col, 1));
            ops.push(line_op(ly, p2, p3, col, 1));
            ops.push(line_op(ly, p3, p0, col, 1));
            // 45-degree diagonal louver hatch at 75mm step (exact BAQOOL リタンガラリ motif)
            let step = 75.0;
            let mut t = -hs * 2.0 + step;
            while t < hs * 2.0 {
                let mut pts = Vec::new();
                let y_left = t - (-hs);
                if y_left >= -hs && y_left <= hs {
                    pts.push([-hs, y_left]);
                }
                let x_bot = t + hs;
                if x_bot > -hs && x_bot <= hs {
                    pts.push([x_bot, -hs]);
                }
                let y_right = t - hs;
                if y_right >= -hs && y_right <= hs {
                    pts.push([hs, y_right]);
                }
                let x_top = t - hs;
                if x_top >= -hs && x_top < hs {
                    pts.push([x_top, hs]);
                }
                if pts.len() >= 2 {
                    ops.push(line_op(
                        ly,
                        [c[0] + pts[0][0], c[1] + pts[0][1]],
                        [c[0] + pts[1][0], c[1] + pts[1][1]],
                        col,
                        1,
                    ));
                }
                t += step;
            }
        }
        EquipKind::PipeFan | EquipKind::ExhaustGrille | EquipKind::SupplyVent => {
            let r = 75.0;
            ops.push(arc_op(ly, c, r, 0.0, 360.0, col, 1));
            if item.kind == EquipKind::SupplyVent {
                ops.push(arc_op(ly, c, 52.0, 0.0, 360.0, col, 1));
            } else {
                // Impeller / X cross
                let d = r * 0.707;
                ops.push(line_op(ly, [c[0] - d, c[1] - d], [c[0] + d, c[1] + d], col, 1));
                ops.push(line_op(ly, [c[0] - d, c[1] + d], [c[0] + d, c[1] - d], col, 1));
            }
            // Wall penetration sleeve + exterior hood arc + solid flow arrow
            let out = item.outward_normal;
            let ol = out[0].hypot(out[1]).max(1e-6);
            let ox = out[0] / ol;
            let oy = out[1] / ol;
            let tx = -oy;
            let ty = ox;
            let sleeve_r = 55.0;
            let hood_pt = [c[0] + ox * 240.0, c[1] + oy * 240.0];
            ops.push(line_op(
                ly,
                [c[0] + tx * sleeve_r, c[1] + ty * sleeve_r],
                [hood_pt[0] + tx * sleeve_r, hood_pt[1] + ty * sleeve_r],
                col,
                1,
            ));
            ops.push(line_op(
                ly,
                [c[0] - tx * sleeve_r, c[1] - ty * sleeve_r],
                [hood_pt[0] - tx * sleeve_r, hood_pt[1] - ty * sleeve_r],
                col,
                1,
            ));
            let hood_ang = oy.atan2(ox).to_degrees();
            ops.push(arc_op(ly, hood_pt, 75.0, hood_ang - 90.0, 180.0, col, 1));
            // Flow arrow: outward for exhaust/pipefan, inward for supply
            if item.kind == EquipKind::SupplyVent {
                let tail = [hood_pt[0] + ox * 140.0, hood_pt[1] + oy * 140.0];
                let tip = [c[0] - ox * 110.0, c[1] - oy * 110.0];
                ops.push(line_op(ly, tail, tip, arrow_col, 2));
                ops.push(solid_arrowhead_ops(
                    ly,
                    tip,
                    [-ox, -oy],
                    (grammar.arrow_len_mm).max(scale * 1.6),
                    (grammar.arrow_half_width_mm).max(scale * 0.65),
                    arrow_col,
                ));
            } else {
                let tail = c;
                let tip = [hood_pt[0] + ox * 260.0, hood_pt[1] + oy * 260.0];
                ops.push(line_op(ly, tail, tip, arrow_col, 1));
                ops.push(solid_arrowhead_ops(
                    ly,
                    tip,
                    [ox, oy],
                    (grammar.arrow_len_mm).max(scale * 1.6),
                    (grammar.arrow_half_width_mm).max(scale * 0.65),
                    arrow_col,
                ));
            }
        }
        EquipKind::VentGrille => {
            let hl = (item.size_mm[0] * 0.5).max(200.0);
            let hw = (item.size_mm[1] * 0.5).max(30.0);
            let p0 = xf(c, ang, [-hl, -hw]);
            let p1 = xf(c, ang, [hl, -hw]);
            let p2 = xf(c, ang, [hl, hw]);
            let p3 = xf(c, ang, [-hl, hw]);
            ops.push(line_op(ly, p0, p1, col, 1));
            ops.push(line_op(ly, p1, p2, col, 1));
            ops.push(line_op(ly, p2, p3, col, 1));
            ops.push(line_op(ly, p3, p0, col, 1));
            let n_bars = ((hl * 2.0) / 80.0).round() as isize;
            for k in -n_bars / 2..=n_bars / 2 {
                let lx = (k as f64) * 80.0;
                if lx.abs() <= hl {
                    ops.push(line_op(ly, xf(c, ang, [lx, -hw]), xf(c, ang, [lx, hw]), col, 1));
                }
            }
        }
        EquipKind::FurringWall => {
            let hl = (item.size_mm[0] * 0.5).max(300.0);
            let depth = item.size_mm[1].max(117.5);
            let p0 = xf(c, ang, [-hl, 0.0]);
            let p1 = xf(c, ang, [hl, 0.0]);
            let p2 = xf(c, ang, [hl, depth]);
            let p3 = xf(c, ang, [-hl, depth]);
            ops.push(line_op(ly, p0, p1, 6, 1));
            ops.push(line_op(ly, p1, p2, 6, 1));
            ops.push(line_op(ly, p2, p3, 6, 1));
            ops.push(line_op(ly, p3, p0, 6, 1));
            let mut lx = -hl + 90.0;
            while lx < hl - depth {
                ops.push(line_op(ly, xf(c, ang, [lx, 0.0]), xf(c, ang, [lx + depth, depth]), 6, 1));
                lx += 90.0;
            }
        }
        EquipKind::AirflowArrow => {
            let a = item.arrow_from.unwrap_or([c[0] - 350.0, c[1]]);
            let b = item.arrow_to.unwrap_or([c[0] + 350.0, c[1]]);
            let dx = b[0] - a[0];
            let dy = b[1] - a[1];
            let len = dx.hypot(dy).max(1.0);
            let ux = dx / len;
            let uy = dy / len;
            let flow_col = 3;
            ops.push(line_op(ly, a, b, flow_col, 2));
            ops.push(solid_arrowhead_ops(
                ly,
                b,
                [ux, uy],
                (grammar.arrow_len_mm).max(scale * 1.8),
                (grammar.arrow_half_width_mm).max(scale * 0.7),
                flow_col,
            ));
        }
    }
}
