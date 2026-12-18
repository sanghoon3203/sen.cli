//! Jw_cad drawing commands from the command bar (engine/jw-step.mjs commandOps, core/jw-commands.mjs) -> Patch v2 ops (JSON, model
//! mm), as `run --cmd jw` sends them. Canvas tools (paper-mm clicks) belong to the Studio canvas and are not part of the CLI.

use sen_codec::header::Header;
use sen_codec::record::Rec;
use crate::engine::plan::text_width;
use crate::Document;
use sen_core::error::{fail_with, Fail, R};
use sen_core::jsmath as m;
use sen_core::json::{Obj, Value};
use unicode_normalization::UnicodeNormalization;

const EPS: f64 = 1e-9;
type P = [f64; 2];
fn sub(a: P, b: P) -> P { [a[0] - b[0], a[1] - b[1]] }
fn cross(a: P, b: P) -> f64 { a[0] * b[1] - a[1] * b[0] }
fn pv(p: P) -> Value { Value::Arr(vec![p[0].into(), p[1].into()]) }
fn jfail<T>(code: &str, detail: impl Into<String>) -> R<T> { fail_with(code, detail) }

#[derive(Clone, Debug)]
pub enum Cmd {
    Offset { distance: f64 },
    Stretch { point: Option<P> },
    Corner,
    Dimension { angle: f64, leader: P, line: P, points: Vec<P> },
    Chamfer { round: bool, distance: f64 },
    Center,
    Double { left: f64, right: f64 },
}

/// A selected entity as the commands see it (model mm).
#[derive(Clone, Debug)]
pub struct Sel { pub id: String, pub kind: &'static str, pub layer: String, pub pen: Value, pub start: P, pub end: P, pub center: P, pub radius: f64,
    pub start_angle: f64, pub sweep_angle: f64, pub flatness: f64, pub tilt: f64, pub pick: Option<P> }

fn num_at(s: &str) -> Option<(f64, usize)> {
    // -?\d+(?:\.\d+)? at the start of s; returns the value and the byte length
    let b = s.as_bytes();
    let mut i = 0;
    if b.first() == Some(&b'-') { i += 1; }
    let d0 = i;
    while i < b.len() && b[i].is_ascii_digit() { i += 1; }
    if i == d0 { return None; }
    if i < b.len() && b[i] == b'.' {
        let f0 = i + 1;
        let mut j = f0;
        while j < b.len() && b[j].is_ascii_digit() { j += 1; }
        if j > f0 { i = j; }
    }
    s[..i].parse().ok().map(|v| (v, i))
}
fn exact_num(s: &str, signed: bool) -> Option<f64> {
    if !signed && s.starts_with('-') { return None; }
    num_at(s).filter(|(_, n)| *n == s.len()).map(|x| x.0)
}
fn strip_kw<'a>(s: &'a str, kws: &[&str]) -> Option<&'a str> {
    for k in kws {
        if s.len() >= k.len() && s.is_char_boundary(k.len()) && s[..k.len()].eq_ignore_ascii_case(k) { return Some(&s[k.len()..]); }
    }
    None
}
fn ws_split(s: &str) -> Vec<&str> { s.split(char::is_whitespace).filter(|t| !t.is_empty()).collect() }

/// parseJwCommand: None when the text is not a Jw command.
pub fn parse(text: &str) -> Option<Cmd> {
    let s: String = text.trim().nfkc().collect();
    let s = s.as_str();
    if let Some(rest) = strip_kw(s, &["複線", "fukusen", "offset"]) {
        if rest.starts_with(char::is_whitespace) { if let Some(v) = exact_num(rest.trim_start(), true) { return Some(Cmd::Offset { distance: v }); } }
    }
    if let Some(rest) = strip_kw(s, &["伸縮", "nobi", "stretch"]) {
        if rest.is_empty() { return Some(Cmd::Stretch { point: None }); }
        if rest.starts_with(char::is_whitespace) {
            if let Some((a, b)) = rest.trim_start().split_once(',') {
                if let (Some(x), Some(y)) = (exact_num(a.trim_end(), true), exact_num(b.trim_start(), true)) { return Some(Cmd::Stretch { point: Some([x, y]) }); }
            }
        }
    }
    if ["コーナー", "コーナー処理"].contains(&s) || s.eq_ignore_ascii_case("corner") { return Some(Cmd::Corner); }
    if let Some(rest) = strip_kw(s, &["寸法", "sunpou", "dim"]) {
        if rest.starts_with(char::is_whitespace) && !rest.trim().is_empty() {
            let mut tokens = ws_split(rest.trim());
            let angle = if let Some(a) = exact_num(tokens[0], true) { tokens.remove(0); a } else { 0.0 };
            let pts: Option<Vec<P>> = tokens.iter().map(|t| { let (a, b) = t.split_once(',')?; Some([exact_num(a, true)?, exact_num(b, true)?]) }).collect();
            let pts = pts?;
            if pts.len() < 4 { return None; }
            return Some(Cmd::Dimension { angle, leader: pts[0], line: pts[1], points: pts[2..].to_vec() });
        }
    }
    if let Some(rest) = strip_kw(s, &["面取", "mentori", "chamfer"]) {
        if rest.starts_with(char::is_whitespace) {
            let r = rest.trim_start();
            let (round, r) = match strip_kw(r, &["丸", "round", "r"]) {
                Some(after) if exact_num(after.trim_start(), false).is_some() => (true, after.trim_start()),
                _ => (false, r),
            };
            if let Some(v) = exact_num(r, false) { return Some(Cmd::Chamfer { round, distance: v }); }
        }
    }
    if s == "中心線" || s.eq_ignore_ascii_case("chuushinsen") || s.eq_ignore_ascii_case("centerline") { return Some(Cmd::Center); }
    if let Some(rest) = strip_kw(s, &["2線", "nisen", "double"]) {
        if rest.starts_with(char::is_whitespace) {
            let t = ws_split(rest);
            if let Some(l) = t.first().and_then(|x| exact_num(x, false)) {
                if t.len() == 1 { return Some(Cmd::Double { left: l, right: l }); }
                if t.len() == 2 { if let Some(r) = exact_num(t[1], false) { return Some(Cmd::Double { left: l, right: r }); } }
            }
        }
    }
    None
}

fn modify(id: &str, start: Option<P>, end: Option<P>) -> Value {
    let mut set = Obj::new();
    for k in ["start", "end", "at", "center", "radius", "startAngle", "sweepAngle", "text", "height", "width", "angle"] { set.set(k, Value::Null); }
    if let Some(p) = start { set.set("start", pv(p)); }
    if let Some(p) = end { set.set("end", pv(p)); }
    Obj::new().with("op", "modify").with("id", id).with("set", set).into()
}
fn add(entity: Obj) -> Value { Obj::new().with("op", "add").with("tempId", Value::Null).with("entity", entity).into() }
fn line_op(l: &Sel, start: P, end: P) -> Value {
    add(Obj::new().with("kind", "line").with("layer", l.layer.as_str()).with("start", pv(start)).with("end", pv(end)).with("pen", l.pen.clone()))
}
fn dir(l: &Sel) -> R<P> { let d = sub(l.end, l.start); if m::hypot(d[0], d[1]) < EPS { return jfail("E_JW_ZERO_LENGTH", l.id.as_str()); } Ok(d) }
fn param(l: &Sel, p: P) -> R<f64> { let d = dir(l)?; let v = sub(p, l.start); Ok((v[0] * d[0] + v[1] * d[1]) / (d[0] * d[0] + d[1] * d[1])) }
fn at(l: &Sel, t: f64) -> P { [l.start[0] + (l.end[0] - l.start[0]) * t, l.start[1] + (l.end[1] - l.start[1]) * t] }
fn meet(a: &Sel, b: &Sel) -> R<f64> {
    let (da, db) = (dir(a)?, dir(b)?);
    let den = cross(da, db);
    if den.abs() < EPS * m::hypot(da[0], da[1]) * m::hypot(db[0], db[1]) { return jfail("E_JW_PARALLEL", format!("{} {}", a.id, b.id)); }
    Ok(cross(sub(b.start, a.start), db) / den)
}
fn stretch_to(l: &Sel, t: f64, pick: Option<P>) -> R<Value> {
    let k = match pick { Some(p) => Some(param(l, p)?), None => None };
    let move_end = if t > 1.0 { true } else if t < 0.0 { false } else if let Some(k) = k { k < t } else { t >= 0.5 };
    let (s, e) = if move_end { (None, Some(at(l, t))) } else { (Some(at(l, t)), None) };
    let d = sub(e.unwrap_or(l.end), s.unwrap_or(l.start));
    if m::hypot(d[0], d[1]) < EPS { return jfail("E_JW_ZERO_LENGTH", l.id.as_str()); }
    Ok(modify(&l.id, s, e))
}
fn offset_line(l: &Sel, d: f64) -> R<Value> {
    if !d.is_finite() || d == 0.0 { return jfail("E_JW_VALUE", "distance"); }
    let v = dir(l)?;
    let n = m::hypot(v[0], v[1]);
    let left = [-v[1] / n, v[0] / n];
    let s = d.abs() * 1.0 * m::sign(d);
    let off = |p: P| [p[0] + left[0] * s, p[1] + left[1] * s];
    Ok(line_op(l, off(l.start), off(l.end)))
}
fn offset_arc(a: &Sel, d: f64) -> R<Value> {
    if (a.flatness - 1.0).abs() > EPS { return jfail("E_JW_VALUE", "ellipse"); }
    let r = a.radius + d;
    if !r.is_finite() || r <= EPS { return jfail("E_JW_VALUE", "radius"); }
    Ok(add(Obj::new().with("kind", "arc").with("layer", a.layer.as_str()).with("center", pv(a.center)).with("radius", r).with("startAngle", a.start_angle)
        .with("sweepAngle", a.sweep_angle).with("flatness", 1.0).with("tilt", a.tilt).with("pen", a.pen.clone())))
}
fn meet_circle(l: &Sel, c: &Sel) -> R<[f64; 2]> {
    if (c.flatness - 1.0).abs() > EPS { return jfail("E_JW_VALUE", "ellipse"); }
    let d = dir(l)?;
    let f = sub(l.start, c.center);
    let (a, b, cc) = (d[0] * d[0] + d[1] * d[1], 2.0 * (f[0] * d[0] + f[1] * d[1]), f[0] * f[0] + f[1] * f[1] - c.radius * c.radius);
    let disc = b * b - 4.0 * a * cc;
    if disc < 0.0 { return jfail("E_JW_PARALLEL", format!("{} {}", l.id, c.id)); }
    Ok([(-b - disc.sqrt()) / (2.0 * a), (-b + disc.sqrt()) / (2.0 * a)])
}
fn stretch_line(l: &Sel, point: Option<P>, base: Option<&Sel>, pick: Option<P>) -> R<Value> {
    if point.is_none() == base.is_none() { return jfail("E_JW_VALUE", "point or base"); }
    if let Some(b) = base.filter(|b| b.kind == "arc") {
        let ts = meet_circle(l, b)?;
        let k = match pick { Some(p) => Some(param(l, p)?), None => None };
        let out = |t: f64| if t < 0.0 { -t } else if t > 1.0 { t - 1.0 } else { t.min(1.0 - t) };
        let t = if match k { Some(k) => (ts[1] - k).abs() < (ts[0] - k).abs(), None => out(ts[1]) < out(ts[0]) } { ts[1] } else { ts[0] };
        return stretch_to(l, t, pick);
    }
    let t = match base { Some(b) => meet(l, b)?, None => param(l, point.unwrap())? };
    stretch_to(l, t, pick)
}
fn unit(v: P) -> P { let n = m::hypot(v[0], v[1]); [v[0] / n, v[1] / n] }
fn chamfer(a: &Sel, b: &Sel, d: f64, round: bool) -> R<Vec<Value>> {
    if !d.is_finite() || d <= 0.0 { return jfail("E_JW_VALUE", "distance"); }
    let ta = meet(a, b)?;
    let i = at(a, ta);
    let far = |l: &Sel| -> R<P> {
        Ok(match l.pick {
            Some(p) => if param(l, p)? < param(l, i)? { l.start } else { l.end },
            None => { let (s, e) = (sub(l.start, i), sub(l.end, i)); if m::hypot(s[0], s[1]) > m::hypot(e[0], e[1]) { l.start } else { l.end } }
        })
    };
    let (fa, fb) = (far(a)?, far(b)?);
    let (ua, ub) = (unit(sub(fa, i)), unit(sub(fb, i)));
    let cos = (ua[0] * ub[0] + ua[1] * ub[1]).clamp(-1.0, 1.0);
    let th = m::acos(cos);
    let t = if round { d / m::tan(th / 2.0) } else { d };
    let (la, lb) = (sub(fa, i), sub(fb, i));
    if t >= m::hypot(la[0], la[1]) - EPS || t >= m::hypot(lb[0], lb[1]) - EPS { return jfail("E_JW_VALUE", "too large for the lines"); }
    let pa = [i[0] + ua[0] * t, i[1] + ua[1] * t];
    let pb = [i[0] + ub[0] * t, i[1] + ub[1] * t];
    let trim = |l: &Sel, keep: P, p: P| -> R<Value> {
        let k = sub(keep, p);
        if m::hypot(k[0], k[1]) < EPS { return jfail("E_JW_ZERO_LENGTH", l.id.as_str()); }
        Ok(if keep == l.start { modify(&l.id, None, Some(p)) } else { modify(&l.id, Some(p), None) })
    };
    let mut ops = vec![trim(a, fa, pa)?, trim(b, fb, pb)?];
    if !round { ops.push(line_op(a, pa, pb)); return Ok(ops); }
    let bis = unit([ua[0] + ub[0], ua[1] + ub[1]]);
    let k = d / m::sin(th / 2.0);
    let c = [i[0] + bis[0] * k, i[1] + bis[1] * k];
    let s = m::atan2(pa[1] - c[1], pa[0] - c[0]);
    let e = m::atan2(pb[1] - c[1], pb[0] - c[0]);
    let mut sweep = e - s;
    while sweep > std::f64::consts::PI { sweep -= 2.0 * std::f64::consts::PI; }
    while sweep < -std::f64::consts::PI { sweep += 2.0 * std::f64::consts::PI; }
    let deg = |r: f64| r * 180.0 / std::f64::consts::PI;
    ops.push(add(Obj::new().with("kind", "arc").with("layer", a.layer.as_str()).with("center", pv(c)).with("radius", d).with("startAngle", deg(s)).with("sweepAngle", deg(sweep))
        .with("flatness", 1.0).with("tilt", 0.0).with("pen", a.pen.clone())));
    Ok(ops)
}
fn center_line(a: &Sel, b: &Sel) -> R<Value> {
    let (da, db) = (dir(a)?, dir(b)?);
    let (bs, be) = if da[0] * db[0] + da[1] * db[1] < 0.0 { (b.end, b.start) } else { (b.start, b.end) };
    let mid = |p: P, q: P| [(p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0];
    let (s, e) = (mid(a.start, bs), mid(a.end, be));
    let d = sub(e, s);
    if m::hypot(d[0], d[1]) < EPS { return jfail("E_JW_ZERO_LENGTH", "center line"); }
    Ok(line_op(a, s, e))
}

pub fn format_dimension(v: f64) -> String {
    let r = m::round(v.abs() * 10.0) / 10.0;
    let s = sen_core::json::js_number(r);
    let (i, f) = match s.split_once('.') { Some((i, f)) => (i.to_owned(), Some(f.to_owned())), None => (s, None) };
    let mut grouped = String::new();
    for (k, ch) in i.chars().enumerate() { if k > 0 && (i.len() - k) % 3 == 0 { grouped.push(','); } grouped.push(ch); }
    match f { Some(f) => format!("{grouped}.{f}"), None => grouped }
}

struct DimTextSpec<'a> { layer: &'a str, scale: f64, size_x: f64, kankaku: f64 }

fn dimension_ops(angle: f64, leader: P, line: P, points: &[P], spec: &DimTextSpec<'_>) -> R<Vec<Value>> {
    if points.len() < 2 { return jfail("E_JW_VALUE", "leader, line and 2+ points"); }
    let a = angle * std::f64::consts::PI / 180.0;
    let u = [m::cos(a), m::sin(a)];
    let n = [-u[1], u[0]];
    let dot = |p: P, q: P| p[0] * q[0] + p[1] * q[1];
    let (sl, sd) = (dot(leader, n), dot(line, n));
    let pt = |t: f64, s: f64| [u[0] * t + n[0] * s, u[1] * t + n[1] * s];
    let pen: Value = Obj::new().with("color", 1.0).with("style", 1.0).with("width", 0.0).into();
    let ent = |kind: &str| Obj::new().with("layer", spec.layer).with("pen", pen.clone()).with("kind", kind);
    let ts: Vec<f64> = points.iter().map(|p| dot(*p, u)).collect();
    let mut ops = Vec::new();
    for (i, t) in ts.iter().enumerate() {
        if (sl - sd).abs() > EPS { ops.push(add(ent("line").with("start", pv(pt(*t, sl))).with("end", pv(pt(*t, sd))))); }
        if i == 0 || (t - ts[i - 1]).abs() > EPS { ops.push(add(ent("point").with("at", pv(pt(*t, sd))))); }
    }
    for i in 1..ts.len() {
        let (t0, t1) = (ts[i - 1].min(ts[i]), ts[i - 1].max(ts[i]));
        if t1 - t0 < EPS { return jfail("E_JW_ZERO_LENGTH", format!("points {}-{}", i - 1, i)); }
        ops.push(add(ent("line").with("start", pv(pt(t0, sd))).with("end", pv(pt(t1, sd)))));
        let value = format_dimension(t1 - t0);
        let w = text_width(&value, spec.size_x, spec.kankaku, false) * spec.scale;
        // { layer, (pen removed), kind, at, text, height, width, spacing, angle, style, color }
        let t = Obj::new().with("layer", spec.layer).with("kind", "text").with("at", pv(pt((t0 + t1) / 2.0 - w / 2.0, sd + 0.5 * spec.scale))).with("text", value)
            .with("height", Value::Null).with("width", Value::Null).with("spacing", Value::Null).with("angle", angle).with("style", 2.0).with("color", 1.0);
        ops.push(add(t));
    }
    Ok(ops)
}

fn write_layer(h: &Header) -> String { let g = h.write_group(); format!("{:X}:{:X}", g, h.write_layer(g as usize)) }

/// commandOps(doc, { command, ids }) for command-bar text.
pub fn command_ops(doc: &Document, command: &str, ids: &[String]) -> R<Vec<Value>> {
    let cmd = parse(command).ok_or_else(|| Fail::new("E_JW_COMMAND"))?;
    let h = &doc.doc.header;
    let scale = |layer: &str| -> f64 {
        let g = usize::from_str_radix(&layer[..1], 16).unwrap_or(0);
        h.scale(g)
    };
    if let Cmd::Dimension { angle, leader, line, points } = &cmd {
        let layer = write_layer(h);
        return dimension_ops(*angle, *leader, *line, points, &DimTextSpec { layer: &layer, scale: scale(&layer), size_x: h.f64("m_adMojiX", 1), kankaku: h.f64("m_adMojiD", 1) });
    }
    let mut lines = Vec::with_capacity(ids.len());
    for id in ids {
        let e = doc.entity(id).ok_or_else(|| Fail::new("E_ENTITY_MISSING"))?;
        let layer = e.layer();
        let k = scale(&layer);
        let pen = sen_codec::view::pen(&e.rec);
        let mut sel = Sel { id: e.id.clone(), kind: e.cls().kind(), layer, pen, start: [0.0; 2], end: [0.0; 2], center: [0.0; 2], radius: 0.0, start_angle: 0.0, sweep_angle: 0.0, flatness: 1.0, tilt: 0.0, pick: None };
        let deg = |r: f64| r * 180.0 / std::f64::consts::PI;
        match &e.rec {
            Rec::Enko(a) => {
                sel.center = [a.center[0] * k, a.center[1] * k]; sel.radius = a.radius * k; sel.start_angle = deg(a.start);
                sel.sweep_angle = if a.full != 0 { 360.0 } else { deg(a.sweep) }; sel.flatness = a.flatness; sel.tilt = deg(a.tilt);
            }
            Rec::Sen(s) => { sel.start = [s.start[0] * k, s.start[1] * k]; sel.end = [s.end[0] * k, s.end[1] * k]; }
            _ => {}
        }
        lines.push(sel);
    }
    let only_lines = |lines: &[Sel]| -> R<()> { if lines.iter().any(|l| l.kind != "line") { jfail("E_JW_SELECTION", "lines only") } else { Ok(()) } };
    match cmd {
        Cmd::Offset { distance } => {
            if lines.is_empty() || lines.iter().any(|l| l.kind != "line" && l.kind != "arc") { return jfail("E_JW_SELECTION", "lines or arcs"); }
            lines.iter().map(|l| if l.kind == "arc" { offset_arc(l, distance) } else { offset_line(l, distance) }).collect()
        }
        Cmd::Stretch { point: None } if lines.len() == 2 && lines[0].kind == "line" && lines[1].kind == "arc" => Ok(vec![stretch_line(&lines[0], None, Some(&lines[1]), lines[0].pick)?]),
        Cmd::Chamfer { round, distance } => { only_lines(&lines)?; if lines.len() != 2 { return jfail("E_JW_SELECTION", "2 lines"); } chamfer(&lines[0], &lines[1], distance, round) }
        Cmd::Center => { only_lines(&lines)?; if lines.len() != 2 { return jfail("E_JW_SELECTION", "2 lines"); } Ok(vec![center_line(&lines[0], &lines[1])?]) }
        Cmd::Double { left, right } => {
            only_lines(&lines)?;
            if lines.is_empty() { return jfail("E_JW_SELECTION", "1+ lines"); }
            let mut out = Vec::new();
            for l in &lines { out.push(offset_line(l, left)?); out.push(offset_line(l, -right)?); }
            Ok(out)
        }
        Cmd::Stretch { point } => {
            only_lines(&lines)?;
            if let Some(p) = point {
                if lines.is_empty() { return jfail("E_JW_SELECTION", "1+ lines"); }
                return lines.iter().map(|l| stretch_line(l, Some(p), None, l.pick)).collect();
            }
            if lines.len() != 2 { return jfail("E_JW_SELECTION", "2 lines: target then base"); }
            Ok(vec![stretch_line(&lines[0], None, Some(&lines[1]), lines[0].pick)?])
        }
        Cmd::Corner => {
            only_lines(&lines)?;
            if lines.len() != 2 { return jfail("E_JW_SELECTION", "2 lines"); }
            Ok(vec![stretch_to(&lines[0], meet(&lines[0], &lines[1])?, lines[0].pick)?, stretch_to(&lines[1], meet(&lines[1], &lines[0])?, lines[1].pick)?])
        }
        Cmd::Dimension { .. } => unreachable!(),
    }
}
