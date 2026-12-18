//! 断熱材 (グラスウール) in a plan (core/insulation-hatch.mjs insulationOps): the coil mark between the two faces of each exterior
//! wall, as Patch v2 add ops in model mm. Rules R1 (never over an existing hatch), R2 (the empty band inside a hatched one),
//! R6 (defaults from the reference drawings), R7 (style variants by layer names), R8 (stop at columns).

use sen_codec::record::Rec;
use crate::Document;
use sen_core::error::{fail_with, Fail, R};
use sen_core::jsmath as m;
use sen_core::json::{Obj, Value};
use sen_core::roles::role_from_name;
use std::collections::{HashMap, HashSet};

type P = [f64; 2];
const COLUMN_PIECE: f64 = 150.0;
const COLUMN_MIN: f64 = 80.0;
const CLUSTER_GAP: f64 = 3000.0;
const MIN_CLUSTER: usize = 10;
const FILLED: f64 = 4.0;
fn parallel() -> f64 { m::sin(0.5 * std::f64::consts::PI / 180.0) }
fn sub(a: P, b: P) -> P { [a[0] - b[0], a[1] - b[1]] }
fn dot(a: P, b: P) -> f64 { a[0] * b[0] + a[1] * b[1] }
fn cross(a: P, b: P) -> f64 { a[0] * b[1] - a[1] * b[0] }
fn deg(v: P) -> f64 { m::atan2(v[1], v[0]) * 180.0 / std::f64::consts::PI }

#[derive(Debug)]
pub struct Seg { pub idx: usize, pub id: String, pub layer: String, pub color: Option<u16>, pub a: P, pub b: P, pub len: f64, pub u: P }
/// point t along s, off to its left
fn at(s: &Seg, t: f64, off: f64) -> P { [s.a[0] + s.u[0] * t - s.u[1] * off, s.a[1] + s.u[1] * t + s.u[0] * off] }

struct Drawn { points: Vec<P>, sorted: bool }
impl Drawn {
    fn new(mut points: Vec<P>) -> Self {
        let sorted = points.iter().all(|p| p[0].is_finite());
        if sorted { points.sort_unstable_by(|a, b| a[0].total_cmp(&b[0])); }
        Drawn { points, sorted }
    }
    fn candidates(&self, s: &Seg, d: f64, t0: f64, t1: f64) -> &[P] {
        if !self.sorted || !s.a[0].is_finite() || !d.is_finite() || !t0.is_finite() || !t1.is_finite() { return &self.points; }
        // For exactly axial walls, one existing predicate is monotone in x. Use its original subtraction,
        // not a rounded world-space bbox. Diagonal walls keep the full scan.
        let horizontal = s.u[1] == 0.0 && s.u[0].abs() == 1.0;
        let vertical = s.u[0] == 0.0 && s.u[1].abs() == 1.0;
        if !horizontal && !vertical { return &self.points; }
        let (lo, hi) = if horizontal { (t0, t1) } else { (1.0, d.abs() - 1.0) };
        if lo >= hi { return &[]; }
        let sg = m::sign(d);
        let value = |p: &P| if horizontal { (p[0] - s.a[0]) * s.u[0] } else { (0.0 - s.u[1] * (p[0] - s.a[0])) * sg };
        let increasing = if horizontal { s.u[0] > 0.0 } else { -s.u[1] * sg > 0.0 };
        let (start, end) = if increasing {
            (self.points.partition_point(|p| value(p) <= lo), self.points.partition_point(|p| value(p) < hi))
        } else {
            (self.points.partition_point(|p| value(p) >= hi), self.points.partition_point(|p| value(p) > lo))
        };
        &self.points[start..end]
    }
}

/// Distance along `dir` from `p` to the nearest segment of `segs` (skipping `skip`), Infinity when the ray leaves the plan.
fn hit(p: P, dir: P, segs: &[&Seg], skip: usize) -> f64 {
    let mut best = f64::INFINITY;
    for s in segs {
        if s.idx == skip { continue; }
        let e = sub(s.b, s.a);
        let den = cross(dir, e);
        if den.abs() < 1e-12 { continue; }
        let w = sub(s.a, p);
        let (d, r) = (cross(w, e) / den, cross(w, dir) / den);
        if d > 1e-6 && (0.0..=1.0).contains(&r) && d < best { best = d; }
    }
    best
}

struct Pair { d: f64, gap: f64, t0: f64, t1: f64 }
fn pair_of(s: &Seg, o: &Seg, min_gap: f64, max_gap: f64, min_length: f64) -> Option<Pair> {
    if cross(s.u, o.u).abs() > parallel() { return None; }
    let d = cross(s.u, sub(o.a, s.a));
    let gap = d.abs();
    if gap < min_gap || gap > max_gap || (cross(s.u, sub(o.b, s.a)) - d).abs() > 1.0 { return None; }
    let (ta, tb) = (dot(sub(o.a, s.a), s.u), dot(sub(o.b, s.a), s.u));
    let t0 = 0f64.max(ta.min(tb));
    let t1 = s.len.min(ta.max(tb));
    if t1 - t0 < min_length { None } else { Some(Pair { d, gap, t0, t1 }) }
}

/// The left-most / right-most cluster of lines by x.
fn pick(lines: &[Seg], left: bool) -> R<HashSet<usize>> {
    let mut sorted: Vec<&Seg> = lines.iter().collect();
    sorted.sort_by(|p, q| { let d = p.a[0].min(p.b[0]) - q.a[0].min(q.b[0]); d.partial_cmp(&0.0).unwrap_or(std::cmp::Ordering::Equal) });
    let mut groups: Vec<(f64, Vec<usize>)> = Vec::new();
    for s in sorted {
        let (lo, hi) = (s.a[0].min(s.b[0]), s.a[0].max(s.b[0]));
        match groups.last_mut() { Some(g) if lo <= g.0 + CLUSTER_GAP => { g.1.push(s.idx); g.0 = g.0.max(hi); } _ => groups.push((hi, vec![s.idx])) }
    }
    let big: Vec<&(f64, Vec<usize>)> = groups.iter().filter(|g| g.1.len() >= MIN_CLUSTER).collect();
    if big.is_empty() { return fail_with("E_INSULATION_NO_WALL", "no plan-sized group of lines"); }
    Ok((if left { big[0] } else { big[big.len() - 1] }).1.iter().copied().collect())
}

enum Mark { Arc { center: P, radius: f64, start: f64 }, Line(P, P) }

fn coil(s: &Seg, d: f64, t0: f64, t1: f64, ratio: f64, out: &mut Vec<Mark>) {
    let sg = m::sign(d);
    let r = d.abs() * ratio;
    let n = [-s.u[1] * sg, s.u[0] * sg];
    let (ya, yb) = (sg * r, d - sg * r);
    let near_start = deg([-n[0], -n[1]]) - 90.0;
    let far_start = deg(n) - 90.0;
    let mut c = t0 + r;
    while c + r <= t1 + 1e-6 {
        out.push(Mark::Arc { center: at(s, c, ya), radius: r, start: near_start });
        out.push(Mark::Line(at(s, c - r, ya), at(s, c, yb)));
        out.push(Mark::Line(at(s, c, yb), at(s, c + r, ya)));
        if c + 2.0 * r <= t1 + 1e-6 { out.push(Mark::Arc { center: at(s, c + r, yb), radius: r, start: far_start }); }
        c += 2.0 * r;
    }
}

struct Layer { id: String, group: usize, name: String, scale: f64, role: Option<&'static str> }

/// A drawing type's defaults, or the style variant (rule R7) whose named coil/hatch layers this drawing names the same way.
fn style_for(layers: &[Layer], t: &Value) -> Value {
    let Some(variants) = t.get("variants").and_then(Value::as_arr) else { return t.clone() };
    let found = variants.iter().find(|v| {
        let Some(names) = v.get("names").and_then(Value::as_obj) else { return false };
        !names.0.is_empty() && names.0.iter().all(|(id, n)| layers.iter().find(|l| &l.id == id).map(|l| Value::Str(l.name.clone())) == Some(n.clone()))
    });
    let Some(v) = found else { return t.clone() };
    let mut out = t.as_obj().cloned().unwrap_or_default();
    let mut ins = t.get("insulation").and_then(Value::as_obj).cloned().unwrap_or_default();
    if let Some(vi) = v.get("insulation").and_then(Value::as_obj) { for (k, x) in &vi.0 { ins.set(k.clone(), x.clone()); } }
    out.set("insulation", ins);
    out.set("exteriorHatch", v.get("exteriorHatch").cloned().unwrap_or(Value::Null));
    out.set("style", v.get("from").cloned().unwrap_or(Value::Null));
    Value::Obj(out)
}

fn round3(v: f64) -> f64 { m::round(v * 1000.0) / 1000.0 }
fn pt(p: P) -> Value { Value::Arr(vec![round3(p[0]).into(), round3(p[1]).into()]) }
fn is_layer(s: &str) -> bool { crate::patch::is_layer(s) }

/// insulationOps(doc, params): { ops, info } (info: counts only).
pub fn insulation_ops(doc: &Document, params: &Obj) -> R<(Vec<Value>, Obj)> {
    let prepare = sen_core::timing::phase("hatch.prepare");
    let get = |k: &str| params.get(k);
    let defaults = get("defaults").cloned().unwrap_or(Value::Null);
    let ty = get("type").and_then(Value::as_str).unwrap_or("plan").to_owned();
    let hdr = &doc.doc.header;
    let layers: Vec<Layer> = (0..16).flat_map(|g| (0..16).map(move |l| (g, l))).map(|(g, l)| {
        let name = hdr.layer_name(g, l).to_owned();
        let role = role_from_name(&name, hdr.group_name(g));
        Layer { id: sen_codec::view::layer_key(g, l), group: g, name, scale: hdr.scale(g), role }
    }).collect();
    let t = defaults.get(&ty).or_else(|| defaults.get("plan")).cloned().unwrap_or_else(|| Value::Obj(Obj::new()));
    let dd = style_for(&layers, &t);
    let num_param = |k: &str, d: f64| -> Option<f64> { match get(k) { None => Some(d), Some(Value::Num(n)) => Some(*n), _ => None } };
    let pen = match get("pen") { Some(p) if !p.is_null() => p.clone(), _ => dd.get("insulation").and_then(|i| i.get("pen")).filter(|p| !p.is_null()).cloned()
        .unwrap_or_else(|| Obj::new().with("color", 8.0).with("style", 1.0).with("width", Value::Null).into()) };
    let columns = match get("columns") { None => "skip".to_owned(), Some(v) => v.as_str().unwrap_or("").to_owned() };
    if columns != "skip" && columns != "fill" { return fail_with("E_INSULATION_PARAMS", "columns"); }
    let walls = match get("walls") { None => "exterior".to_owned(), Some(v) => v.as_str().unwrap_or("").to_owned() };
    let (min_gap, max_gap, min_length) = (num_param("minGap", 75.0), num_param("maxGap", 200.0), num_param("minLength", 300.0));
    let ok = |v: Option<f64>| v.filter(|x| x.is_finite() && *x > 0.0);
    let (Some(min_gap), Some(max_gap), Some(min_length)) = (ok(min_gap), ok(max_gap), ok(min_length)) else { return Err(Fail::new("E_INSULATION_PARAMS")) };
    if (walls != "exterior" && walls != "all") || min_gap >= max_gap { return Err(Fail::new("E_INSULATION_PARAMS")); }
    let truthy = |v: Option<&Value>| match v { None | Some(Value::Null) | Some(Value::Bool(false)) => false, Some(Value::Num(n)) => *n != 0.0 && !n.is_nan(), Some(Value::Str(s)) => !s.is_empty(), _ => true };
    let wall_layers: Option<Vec<String>> = if truthy(get("wallLayers")) {
        let a = get("wallLayers").and_then(Value::as_arr).filter(|a| !a.is_empty() && a.iter().all(|x| x.as_str().map(is_layer).unwrap_or(false)))
            .ok_or_else(|| Fail::with("E_INSULATION_PARAMS", "wallLayers"))?;
        Some(a.iter().map(|x| x.as_str().unwrap().to_owned()).collect())
    } else { None };
    let wall_colors: Option<Vec<f64>> = if truthy(get("wallColors")) {
        let a = get("wallColors").and_then(Value::as_arr).filter(|a| !a.is_empty() && a.iter().all(|x| x.as_f64().map(|n| n.fract() == 0.0 && n.is_finite()).unwrap_or(false)))
            .ok_or_else(|| Fail::with("E_INSULATION_PARAMS", "wallColors"))?;
        Some(a.iter().map(|x| x.as_f64().unwrap()).collect())
    } else { None };
    let scale_of: HashMap<&str, f64> = layers.iter().map(|l| (l.id.as_str(), if l.scale == 0.0 || l.scale.is_nan() { 1.0 } else { l.scale })).collect();
    let role_of: HashMap<&str, Option<&'static str>> = layers.iter().map(|l| (l.id.as_str(), l.role)).collect();

    let mut lines: Vec<Seg> = Vec::new();
    let mut content: Vec<(&str, P)> = Vec::new();
    let column_layers: HashSet<&str> = if columns == "skip" { layers.iter().filter(|l| l.name.contains('柱')).map(|l| l.id.as_str()).collect() } else { HashSet::new() };
    let mut column_boxes: Vec<Vec<P>> = Vec::new();
    for e in doc.entities() {
        let b = e.rec.base();
        let unusual;
        // Reuse the 256 layer keys; only candidate lines need owned keys.
        let layer = if b.glayer < 16 && b.layer < 16 { layers[b.glayer as usize * 16 + b.layer as usize].id.as_str() }
            else { unusual = e.layer(); unusual.as_str() };
        let k = scale_of[layer];
        let sc = |p: P| [p[0] * k, p[1] * k];
        if column_layers.contains(layer) {
            let pts: Vec<P> = match &e.rec {
                Rec::Sen(s) => vec![s.start, s.end],
                Rec::Enko(a) => vec![[a.center[0] - a.radius, a.center[1] - a.radius], [a.center[0] + a.radius, a.center[1] + a.radius]],
                Rec::Ten(t) => vec![t.at], Rec::Moji(t) => vec![t.start], Rec::Block(b) => vec![b.at],
                _ => vec![],
            };
            let bx: Vec<P> = pts.iter().map(|p| sc(*p)).collect();
            let size = if bx.len() > 1 { (bx[1][0] - bx[0][0]).abs().max((bx[1][1] - bx[0][1]).abs()) } else { 0.0 };
            if !pts.is_empty() && size <= COLUMN_PIECE { column_boxes.push(bx); }
        }
        match &e.rec {
            Rec::Enko(a) => content.push((e.id.as_str(), sc(a.center))),
            Rec::Ten(t) => content.push((e.id.as_str(), sc(t.at))),
            _ => {}
        }
        let Rec::Sen(s) = &e.rec else { continue };
        let (a, b) = (sc(s.start), sc(s.end));
        let len = m::hypot(b[0] - a[0], b[1] - a[1]);
        content.push((e.id.as_str(), [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0]));
        if matches!(role_of[layer], Some("grid" | "dimension" | "hatch" | "frame")) { continue; }
        if len >= 1.0 {
            lines.push(Seg { idx: lines.len(), id: e.id.clone(), layer: layer.to_owned(), color: Some(s.b.pen_color), a, b, len, u: [(b[0] - a[0]) / len, (b[1] - a[1]) / len] });
        }
    }
    let region = get("region").cloned().unwrap_or_else(|| Value::from("all"));
    match &region {
        Value::Arr(r) => {
            let v: Vec<f64> = r.iter().filter_map(Value::as_f64).filter(|x| x.is_finite()).collect();
            if r.len() != 4 || v.len() != 4 { return fail_with("E_INSULATION_PARAMS", "region"); }
            let (x1, y1, x2, y2) = (v[0], v[1], v[2], v[3]);
            let inside = |p: P| p[0] >= x1.min(x2) && p[0] <= x1.max(x2) && p[1] >= y1.min(y2) && p[1] <= y1.max(y2);
            lines.retain(|s| inside(s.a) && inside(s.b));
        }
        Value::Str(s) if s == "left" || s == "right" => { let keep = pick(&lines, s == "left")?; lines.retain(|l| keep.contains(&l.idx)); }
        Value::Str(s) if s == "all" => {}
        _ => return fail_with("E_INSULATION_PARAMS", "region"),
    }
    for (i, l) in lines.iter_mut().enumerate() { l.idx = i; }

    drop(prepare);
    let walls_phase = sen_core::timing::phase("hatch.walls");
    // the wall line set: as given, else layers named as walls, else the (layer, colour) set with the longest wall-like pairs
    let named: Vec<&str> = layers.iter().filter(|l| l.role == Some("wall")).map(|l| l.id.as_str()).collect();
    let d_wall = dd.get("wall").filter(|w| !w.is_null()).map(|w| (w.get("layer").and_then(Value::as_str).unwrap_or("").to_owned(), w.get("color").and_then(Value::as_f64)));
    let is_wall: Box<dyn Fn(&Seg) -> bool>;
    let (chosen_layers, chosen_colors, source): (Vec<String>, Value, &str);
    if wall_layers.is_some() || wall_colors.is_some() || !named.is_empty() {
        let lset: Option<HashSet<String>> = match (&wall_layers, &wall_colors) { (Some(w), _) => Some(w.iter().cloned().collect()), (None, Some(_)) => None, _ => Some(named.iter().map(|s| s.to_string()).collect()) };
        let cset = wall_colors.clone();
        let f = move |s: &Seg| lset.as_ref().is_none_or(|l| l.contains(&s.layer)) && cset.as_ref().is_none_or(|c| s.color.is_some_and(|x| c.contains(&(x as f64))));
        let mut seen = Vec::new();
        for s in lines.iter().filter(|s| f(s)) { if !seen.contains(&s.layer) { seen.push(s.layer.clone()); } }
        chosen_layers = seen;
        chosen_colors = wall_colors.as_ref().map(|c| Value::Arr(c.iter().map(|x| Value::from(*x)).collect())).unwrap_or(Value::Null);
        source = if wall_layers.is_some() || wall_colors.is_some() { "params" } else { "layer-name" };
        is_wall = Box::new(f);
    } else if let Some((wl, wc)) = d_wall.clone().filter(|(wl, wc)| lines.iter().filter(|s| &s.layer == wl && s.color.map(|c| c as f64) == *wc).count() >= 4) {
        chosen_layers = vec![wl.clone()];
        chosen_colors = Value::Arr(vec![wc.map(Value::from).unwrap_or(Value::Null)]);
        source = "defaults";
        is_wall = Box::new(move |s: &Seg| s.layer == wl && s.color.map(|c| c as f64) == wc);
    } else {
        let mut sets: Vec<(String, Vec<&Seg>)> = Vec::new();
        for s in &lines {
            let key = format!("{}|{}", s.layer, s.color.map(|c| c.to_string()).unwrap_or_else(|| "null".into()));
            match sets.iter_mut().find(|x| x.0 == key) { Some(x) => x.1.push(s), None => sets.push((key, vec![s])) }
        }
        let score = |segs: &[&Seg]| { let mut v = 0.0; for i in 0..segs.len() { for j in i + 1..segs.len() { if let Some(p) = pair_of(segs[i], segs[j], min_gap, max_gap, min_length) { v += p.t1 - p.t0; } } } v };
        let mut scored: Vec<(String, f64)> = sets.iter().filter(|(_, s)| s.len() >= 4).map(|(k, s)| (k.clone(), score(s))).collect();
        scored.sort_by(|p, q| q.1.partial_cmp(&p.1).unwrap_or(std::cmp::Ordering::Equal));
        let best = scored.first().filter(|b| b.1 >= 4.0 * min_length).ok_or_else(|| Fail::with("E_INSULATION_NO_WALL_LAYER", "no wall lines found: name the layer 壁/躯体, or pass wallLayers / wallColors"))?;
        let (id, color) = best.0.split_once('|').map(|(a, b)| (a.to_owned(), b.to_owned())).unwrap();
        chosen_layers = vec![id.clone()];
        chosen_colors = Value::Arr(vec![if color == "null" { Value::Null } else { Value::from(color.parse::<f64>().unwrap_or(f64::NAN)) }]);
        source = "inferred";
        is_wall = Box::new(move |s: &Seg| s.layer == id && s.color.map(|c| c.to_string()).unwrap_or_else(|| "null".into()) == color);
    }
    let segs: Vec<&Seg> = lines.iter().filter(|s| is_wall(s)).collect();
    if segs.is_empty() { return fail_with("E_INSULATION_NO_WALL", "no wall line in the region"); }
    let mut bx = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
    for s in &segs { bx = [bx[0].min(s.a[0]).min(s.b[0]), bx[1].min(s.a[1]).min(s.b[1]), bx[2].max(s.a[0]).max(s.b[0]), bx[3].max(s.a[1]).max(s.b[1])]; }
    let near = |s: &Seg| [s.a, s.b].iter().any(|p| p[0] >= bx[0] - max_gap && p[0] <= bx[2] + max_gap && p[1] >= bx[1] - max_gap && p[1] <= bx[3] + max_gap);
    let blockers: Vec<&Seg> = segs.iter().copied().chain(lines.iter().filter(|s| role_of[s.layer.as_str()] == Some("opening") && near(s))).collect();

    drop(walls_phase);
    let bands_phase = sen_core::timing::phase("hatch.bands");
    let wall_ids: HashSet<&str> = segs.iter().map(|s| s.id.as_str()).collect();
    let drawn = Drawn::new(content.iter().filter(|(id, _)| !wall_ids.contains(id)).map(|x| x.1).collect());
    let fill_of = |s: &Seg, d: f64, t0: f64, t1: f64| {
        let mut n = 0usize;
        let sg = m::sign(d);
        for p in drawn.candidates(s, d, t0, t1) {
            let w = sub(*p, s.a);
            let (t, off) = (dot(w, s.u), cross(s.u, w) * sg);
            if t > t0 && t < t1 && off > 1.0 && off < d.abs() - 1.0 { n += 1; }
        }
        n as f64 / ((t1 - t0) / 300.0)
    };
    struct Band<'a> { s: &'a Seg, o: &'a Seg, d: f64, gap: f64, t0: f64, t1: f64, toward: P, filled: bool }
    let mut bands: Vec<Band> = Vec::new();
    for i in 0..segs.len() {
        for j in i + 1..segs.len() {
            let (s, o) = (segs[i], segs[j]);
            let Some(p) = pair_of(s, o, min_gap, max_gap, min_length) else { continue };
            let toward = [-s.u[1] * m::sign(p.d), s.u[0] * m::sign(p.d)];
            if hit(at(s, (p.t0 + p.t1) / 2.0, 0.0), toward, &segs, s.idx) < p.gap - 1.0 { continue; }
            let filled = fill_of(s, p.d, p.t0, p.t1) >= FILLED;
            bands.push(Band { s, o, d: p.d, gap: p.gap, t0: p.t0, t1: p.t1, toward, filled });
        }
    }
    drop(bands_phase);
    let _emit = sen_core::timing::phase("hatch.emit");
    let faces: Vec<&Seg> = bands.iter().filter(|b| b.filled).flat_map(|b| [b.s, b.o]).collect();
    let par = parallel();
    let collinear = |x: &Seg, f: &Seg| x.idx == f.idx || (cross(x.u, f.u).abs() <= par && cross(x.u, sub(f.a, x.a)).abs() < 1.0 && cross(x.u, sub(f.b, x.a)).abs() < 1.0
        && x.len.min(dot(sub(f.a, x.a), x.u).max(dot(sub(f.b, x.a), x.u))) - 0f64.max(dot(sub(f.a, x.a), x.u).min(dot(sub(f.b, x.a), x.u))) > 1.0);
    let free_from = |t0: f64, t1: f64, q: &dyn Fn(f64) -> P, dir: P, own: usize| [0.25, 0.5, 0.75].iter().filter(|f| hit(q(t0 + (t1 - t0) * **f), dir, &blockers, own) == f64::INFINITY).count() >= 2;
    let outside = |b: &Band| free_from(b.t0, b.t1, &|t| at(b.s, t, 0.0), [-b.toward[0], -b.toward[1]], b.s.idx) || free_from(b.t0, b.t1, &|t| at(b.s, t, b.d), b.toward, b.o.idx);
    let middle = [(bx[0] + bx[2]) / 2.0, (bx[1] + bx[3]) / 2.0];
    let mid = |b: &Band| at(b.s, (b.t0 + b.t1) / 2.0, b.d / 2.0);
    let hatched: Vec<&Band> = bands.iter().filter(|b| b.filled).collect();
    let inside_of = |b: &Band| hatched.iter().any(|h| {
        if ![h.s, h.o].iter().any(|f| collinear(b.s, f) || collinear(b.o, f)) { return false; }
        let hm = mid(h);
        let n = [-h.s.u[1], h.s.u[0]];
        dot(sub(mid(b), hm), n) * dot(sub(middle, hm), n) > 0.0
    });
    let mut column_cuts = 0usize;
    let mut openings = |s: &Seg, d: f64, t0: f64, t1: f64| -> Vec<(f64, f64)> {
        let sg = m::sign(d);
        let mut cuts: Vec<(f64, f64)> = Vec::new();
        for bxs in &column_boxes {
            let corners: Vec<P> = if bxs.len() == 1 { bxs.clone() } else { vec![bxs[0], bxs[1], [bxs[0][0], bxs[1][1]], [bxs[1][0], bxs[0][1]]] };
            let t: Vec<f64> = corners.iter().map(|p| dot(sub(*p, s.a), s.u)).collect();
            let off: Vec<f64> = corners.iter().map(|p| cross(s.u, sub(*p, s.a)) * sg).collect();
            let (tmin, tmax) = (t.iter().copied().fold(f64::INFINITY, f64::min), t.iter().copied().fold(f64::NEG_INFINITY, f64::max));
            let (omin, omax) = (off.iter().copied().fold(f64::INFINITY, f64::min), off.iter().copied().fold(f64::NEG_INFINITY, f64::max));
            if omax > 1.0 && omin < d.abs() - 1.0 && tmax > t0 && tmin < t1 { cuts.push((tmin, tmax)); }
        }
        if columns == "skip" {
            let mut across: Vec<f64> = Vec::new();
            for l in &lines {
                if dot(l.u, s.u).abs() > 0.05 { continue; }
                let (oa, ob, t) = (cross(s.u, sub(l.a, s.a)) * sg, cross(s.u, sub(l.b, s.a)) * sg, dot(sub(l.a, s.a), s.u));
                if t < t0 - 3.0 || t > t1 + 3.0 || oa.min(ob).abs() > 3.0 || (oa.max(ob) - d.abs()).abs() > 3.0 { continue; }
                if !across.iter().any(|x| (x - t).abs() < 1.0) { across.push(t); }
            }
            across.sort_by(|p, q| p.partial_cmp(q).unwrap_or(std::cmp::Ordering::Equal));
            let mut i = 0;
            while i + 1 < across.len() {
                let w = across[i + 1] - across[i];
                if (COLUMN_MIN..=COLUMN_PIECE).contains(&w) { cuts.push((across[i], across[i + 1])); i += 1; }
                i += 1;
            }
        }
        cuts.sort_by(|p, q| p.0.partial_cmp(&q.0).unwrap_or(std::cmp::Ordering::Equal));
        let mut merged: Vec<(f64, f64)> = Vec::new();
        for c in cuts { match merged.last_mut() { Some(last) if c.0 <= last.1 + 1.0 => last.1 = last.1.max(c.1), _ => merged.push(c) } }
        column_cuts += merged.len();
        let mut out = Vec::new();
        let mut from = t0;
        for (a, b) in merged { if a > from { out.push((from, a.min(t1))); } from = from.max(b); }
        if from < t1 { out.push((from, t1)); }
        out.retain(|(a, b)| b - a > 1.0);
        out
    };
    let ratio = dd.get("insulation").and_then(|i| i.get("radiusRatio")).and_then(Value::as_f64).unwrap_or(1.0 / 6.0);
    let mut groups: Vec<(String, usize)> = Vec::new();
    let mut marks: Vec<Mark> = Vec::new();
    let (mut exterior, mut filled, mut length) = (0usize, 0usize, 0.0f64);
    for b in &bands {
        if b.filled { filled += 1; continue; }
        if walls == "exterior" {
            if !(if faces.is_empty() { outside(b) } else { inside_of(b) }) { continue; }
            exterior += 1;
        }
        for (t0, t1) in openings(b.s, b.d, b.t0, b.t1) { coil(b.s, b.d, t0, t1, ratio, &mut marks); length += t1 - t0; }
        let g = b.s.layer.split(':').next().unwrap().to_owned();
        match groups.iter_mut().find(|x| x.0 == g) { Some(x) => x.1 += 1, None => groups.push((g, 1)) }
    }
    let mut gsorted = groups.clone();
    gsorted.sort_by_key(|p| std::cmp::Reverse(p.1));
    let g = gsorted.first().map(|x| x.0.clone()).unwrap_or_else(|| segs[0].layer.split(':').next().unwrap().to_owned());
    let gi = usize::from_str_radix(&g, 16).unwrap_or(99);
    let usable = |id: &str| layers.iter().any(|l| l.id == id) && matches!(role_of.get(id), Some(None) | Some(Some("hatch")));
    let gw_layer = layers.iter().find(|l| l.group == gi && ["グラスウール", "ｸﾞﾗｽｳｰﾙ", "断熱材"].iter().any(|k| l.name.contains(k))).map(|l| l.id.clone());
    let d_layer = dd.get("insulation").and_then(|i| i.get("layer")).and_then(Value::as_str).filter(|l| l.starts_with(&format!("{g}:")) && usable(l)).map(str::to_owned);
    let target = match get("layer") {
        Some(Value::Null) | None => gw_layer.or(d_layer).or_else(|| layers.iter().find(|l| l.group == gi && l.role == Some("hatch")).map(|l| l.id.clone())).unwrap_or_else(|| format!("{g}:8")),
        Some(Value::Str(s)) => s.clone(),
        Some(_) => return fail_with("E_INSULATION_PARAMS", "layer"),
    };
    if !is_layer(&target) || !layers.iter().any(|l| l.id == target) { return fail_with("E_INSULATION_PARAMS", "layer"); }
    let (mut arcs, mut nlines) = (0usize, 0usize);
    let ops: Vec<Value> = marks.iter().map(|mk| {
        let entity = match mk {
            Mark::Arc { center, radius, start } => { arcs += 1; Obj::new().with("kind", "arc").with("layer", target.as_str()).with("center", pt(*center)).with("radius", round3(*radius))
                .with("startAngle", round3(*start)).with("sweepAngle", 180.0).with("flatness", Value::Null).with("tilt", Value::Null).with("pen", pen.clone()) }
            Mark::Line(a, b) => { nlines += 1; Obj::new().with("kind", "line").with("layer", target.as_str()).with("start", pt(*a)).with("end", pt(*b)).with("pen", pen.clone()) }
        };
        Obj::new().with("op", "add").with("tempId", Value::Null).with("entity", entity).into()
    }).collect();
    let info = Obj::new().with("wallLayers", Value::Arr(chosen_layers.into_iter().map(Value::from).collect())).with("wallColors", chosen_colors).with("wallSource", source)
        .with("wallLines", segs.len()).with("walls", bands.len()).with("alreadyFilled", filled).with("columnsSkipped", column_cuts)
        .with("style", dd.get("style").filter(|s| !s.is_null()).cloned().unwrap_or_else(|| "default".into()))
        .with("hatched", if walls == "exterior" { exterior } else { bands.len() - filled }).with("exteriorBy", if faces.is_empty() { "ray" } else { "next-to-hatched-band" })
        .with("lengthM", m::round(length) / 1000.0).with("layer", target.as_str()).with("arcs", arcs).with("lines", nlines);
    let _ = bands.iter().map(|b| b.gap).sum::<f64>();
    Ok((ops, info))
}

/// The drawing type from its file name: plan (平面), section (断面), elevation (立面).
pub fn type_of(file: &str) -> Option<&'static str> {
    if file.contains("平面") { Some("plan") } else if file.contains("断面") { Some("section") } else if file.contains("立面") { Some("elevation") } else { None }
}
