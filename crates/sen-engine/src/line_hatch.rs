//! Line hatch port of core/line-hatch.mjs. Regions and holes are Vec<Vec<[f64; 2]>> in model mm; selected solid vertices
//! are scaled from their source layer before joining the regions. Intervals are [t0, t1] along o + u*t; emitted segments
//! become ordered Patch v2 add-line ops (null tempId, target layer, rounded endpoints, color/style/width pen) plus count info.
//! JS isPoly -> polygons, inside -> inside, union -> union, minus -> minus, lineHatchOps -> line_hatch_ops, round -> round3.
//! Keep JS traversal, stable sorting, clipping, arithmetic order and final rounding; use jsmath for V8 sin/cos/hypot/round.

use sen_codec::record::Rec;
use crate::drafting_defaults::{string, truthy};
use crate::Document;
use sen_core::error::{fail, fail_with, Fail, R};
use sen_core::jsmath as m;
use sen_core::json::{Obj, Value};

type P = [f64; 2];
type Interval = [f64; 2];

fn polygons(v: Option<&Value>) -> Option<Vec<Vec<P>>> {
    let Some(v) = v else { return Some(vec![]) };
    v.as_arr()?.iter().map(|p| {
        let a = p.as_arr().filter(|a| a.len() >= 3)?;
        a.iter().map(|q| {
            let q = q.as_arr().filter(|q| q.len() == 2)?;
            Some([q[0].as_f64().filter(|n| n.is_finite())?, q[1].as_f64().filter(|n| n.is_finite())?])
        }).collect()
    }).collect()
}

/// JS arithmetic coerces pitch, spacing and minLength; lines, angles and color use strict numeric predicates.
fn number(v: Option<&Value>) -> f64 {
    match v {
        None => f64::NAN, Some(Value::Null) => 0.0, Some(Value::Num(n)) => *n,
        Some(Value::Bool(b)) => if *b { 1.0 } else { 0.0 },
        Some(v) => {
            let s = string(v);
            let s = s.trim_matches(|c: char| c.is_whitespace() || c == '\u{feff}');
            if s.is_empty() { return 0.0; }
            for (prefix, radix) in [("0x", 16), ("0X", 16), ("0b", 2), ("0B", 2), ("0o", 8), ("0O", 8)] {
                if let Some(digits) = s.strip_prefix(prefix) {
                    if digits.is_empty() { return f64::NAN; }
                    return digits.chars().try_fold(0.0, |n, c| c.to_digit(radix).map(|d| n * radix as f64 + d as f64)).unwrap_or(f64::NAN);
                }
            }
            if matches!(s, "Infinity" | "+Infinity") { return f64::INFINITY; }
            if s == "-Infinity" { return f64::NEG_INFINITY; }
            if !s.bytes().all(|c| c.is_ascii_digit() || b"+-.eE".contains(&c)) { return f64::NAN; }
            s.parse().unwrap_or(f64::NAN)
        }
    }
}

/// `value && new Set(value)`: arrays compare strictly; strings iterate characters; other truthy JSON values throw.
fn filter(v: Option<&Value>) -> R<Option<Vec<Value>>> {
    if !truthy(v) { return Ok(None); }
    match v.unwrap() {
        Value::Arr(a) => Ok(Some(a.clone())),
        Value::Str(s) => Ok(Some(s.chars().map(|c| Value::from(c.to_string())).collect())),
        _ => fail("E_CLI_OPERATION"),
    }
}
fn matches_filter(set: &Option<Vec<Value>>, v: Option<Value>) -> bool { set.as_ref().is_none_or(|s| v.is_some_and(|v| s.contains(&v))) }

/// Parameter intervals along p(t) = o + u*t inside one polygon (even-odd).
fn inside(poly: &[P], o: P, u: P, n: P, off: f64) -> Vec<Interval> {
    let mut ts = Vec::new();
    for i in 0..poly.len() {
        let (a, b) = (poly[i], poly[(i + 1) % poly.len()]);
        let (da, db) = (a[0] * n[0] + a[1] * n[1] - off, b[0] * n[0] + b[1] * n[1] - off);
        if (da > 0.0) == (db > 0.0) { continue; }
        let f = da / (da - db);
        let (x, y) = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f);
        ts.push((x - o[0]) * u[0] + (y - o[1]) * u[1]);
    }
    ts.sort_by(|p, q| p.partial_cmp(q).unwrap_or(std::cmp::Ordering::Equal));
    ts.as_chunks::<2>().0.to_vec()
}

fn union(mut list: Vec<Interval>) -> Vec<Interval> {
    list.sort_by(|p, q| p[0].partial_cmp(&q[0]).unwrap_or(std::cmp::Ordering::Equal));
    let mut merged: Vec<Interval> = Vec::new();
    for s in list {
        match merged.last_mut() { Some(last) if s[0] <= last[1] + 1e-6 => last[1] = last[1].max(s[1]), _ => merged.push(s) }
    }
    merged
}

fn minus(keep: Vec<Interval>, cut: &[Interval]) -> Vec<Interval> {
    keep.into_iter().flat_map(|s| {
        let mut out = vec![s];
        for &[c, d] in cut {
            out = out.into_iter().flat_map(|[p, q]| {
                if d <= p || c >= q { vec![[p, q]] } else { [[p, c], [d, q]].into_iter().filter(|[x, y]| y > x).collect() }
            }).collect();
        }
        out
    }).collect()
}

fn round3(v: f64) -> f64 { m::round(v * 1000.0) / 1000.0 }
fn pt(p: P) -> Value { Value::Arr(vec![round3(p[0]).into(), round3(p[1]).into()]) }

/// lineHatchOps(doc, params): Patch v2 ops in model mm and count-only info.
pub fn line_hatch_ops(doc: &Document, params: &Obj) -> R<(Vec<Value>, Obj)> {
    let get = |k: &str| params.get(k);
    let layer = get("layer").and_then(Value::as_str).filter(|s| crate::patch::is_layer(s))
        .ok_or_else(|| Fail::with("E_HATCH_PARAMS", "layer"))?;
    let pitch = number(get("pitch"));
    let lines = get("lines").unwrap_or(&Value::Num(1.0)).as_f64();
    let spacing = number(Some(get("spacing").unwrap_or(&Value::Num(0.3))));
    let default_angles = Value::Arr(vec![45.0.into()]);
    let angles = get("angles").unwrap_or(&default_angles).as_arr();
    let color = get("color").unwrap_or(&Value::Num(2.0)).as_f64().filter(|n| n.is_finite() && n.fract() == 0.0);
    if !pitch.is_finite() || pitch <= 0.0 || !matches!(lines, Some(1.0 | 3.0)) || !spacing.is_finite() || spacing <= 0.0
        || !angles.is_some_and(|a| !a.is_empty() && a.iter().all(|n| n.as_f64().is_some_and(f64::is_finite))) || color.is_none() {
        return fail("E_HATCH_PARAMS");
    }
    let (Some(mut regions), Some(holes)) = (polygons(get("polygons")), polygons(get("holes"))) else { return fail_with("E_HATCH_PARAMS", "polygons") };
    let scale_of = |g: usize| { let s = doc.doc.header.scale(g); if s == 0.0 || s.is_nan() { 1.0 } else { s } };
    let k = scale_of(usize::from_str_radix(&layer[..1], 16).unwrap());
    if truthy(get("solids")) {
        let solids = get("solids").unwrap();
        let (l, c, r) = (filter(solids.get("layers"))?, filter(solids.get("colors"))?, filter(solids.get("rgb"))?);
        for e in doc.entities() {
            let Rec::Solid(solid) = &e.rec else { continue };
            let rgb = if solid.b.pen_color == 10 { Some(solid.color.into()) } else { None };
            if !matches_filter(&l, Some(e.layer().into())) || !matches_filter(&c, Some(solid.b.pen_color.into())) || !matches_filter(&r, rgb) { continue; }
            let s = if solid.b.glayer < 16 && solid.b.layer < 16 { scale_of(solid.b.glayer as usize) } else { f64::NAN };
            let points: Vec<P> = solid.p.iter().map(|p| [p[0] * s, p[1] * s]).collect();
            let poly: Vec<P> = points.iter().enumerate().filter(|(i, p)| *i == 0 || m::hypot(p[0] - points[i - 1][0], p[1] - points[i - 1][1]) > 1e-6).map(|(_, p)| *p).collect();
            if poly.len() >= 3 { regions.push(poly); }
        }
    }
    if regions.is_empty() { return fail("E_HATCH_NO_REGION"); }
    let (pitch_mm, gap) = (pitch * k, spacing * k);
    let sets = if lines == Some(3.0) { vec![-gap, 0.0, gap] } else { vec![0.0] };
    let min_length = number(Some(get("minLength").unwrap_or(&Value::Num(0.2))));
    let mut out = Vec::new();
    for deg in angles.unwrap() {
        let r = deg.as_f64().unwrap() * std::f64::consts::PI / 180.0;
        let u = [m::cos(r), m::sin(r)];
        let n = [-u[1], u[0]];
        let proj: Vec<f64> = regions.iter().flatten().map(|p| p[0] * n[0] + p[1] * n[1]).collect();
        let min = proj.iter().copied().fold(f64::INFINITY, |a, b| if a.is_nan() || b.is_nan() { f64::NAN } else { a.min(b) });
        let max = proj.iter().copied().fold(f64::NEG_INFINITY, |a, b| if a.is_nan() || b.is_nan() { f64::NAN } else { a.max(b) });
        let (lo, hi) = ((min / pitch_mm).floor() - 1.0, (max / pitch_mm).ceil() + 1.0);
        let mut i = lo;
        while i <= hi {
            for s in &sets {
                let off = i * pitch_mm + s;
                let o = [n[0] * off, n[1] * off];
                let keep = union(regions.iter().flat_map(|p| inside(p, o, u, n, off)).collect());
                let cut = union(holes.iter().flat_map(|p| inside(p, o, u, n, off)).collect());
                for [a, b] in minus(keep, &cut) {
                    if b - a >= min_length * k { out.push([[o[0] + u[0] * a, o[1] + u[1] * a], [o[0] + u[0] * b, o[1] + u[1] * b]]); }
                }
            }
            i += 1.0;
        }
    }
    let pen = Obj::new().with("color", color.unwrap()).with("style", 1.0).with("width", Value::Null);
    let ops: Vec<Value> = out.into_iter().map(|[a, b]| Obj::new().with("op", "add").with("tempId", Value::Null)
        .with("entity", Obj::new().with("kind", "line").with("layer", layer).with("start", pt(a)).with("end", pt(b)).with("pen", pen.clone())).into()).collect();
    let info = Obj::new().with("regions", regions.len()).with("holes", holes.len()).with("lines", ops.len()).with("layer", layer).with("pitchMm", round3(pitch_mm));
    Ok((ops, info))
}
