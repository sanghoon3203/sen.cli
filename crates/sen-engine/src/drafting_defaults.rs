//! core/drafting-defaults.mjs: each drawing votes once; ties keep Object.entries / Map order.

use sen_codec::{record::Rec, Doc};
use sen_core::error::{Fail, R};
use sen_core::jsmath as m;
use sen_core::json::{js_number, Obj, Value};

pub(crate) const TYPES: [&str; 3] = ["plan", "section", "elevation"];
pub(crate) fn truthy(v: Option<&Value>) -> bool {
    match v { None | Some(Value::Null | Value::Bool(false)) => false, Some(Value::Num(n)) => *n != 0.0 && !n.is_nan(), Some(Value::Str(s)) => !s.is_empty(), _ => true }
}
pub(crate) fn index(k: &str) -> Option<u32> { k.parse::<u32>().ok().filter(|n| *n != u32::MAX && n.to_string() == k) }
pub(crate) fn ordered(v: Value) -> Value {
    match v {
        Value::Obj(mut o) => {
            o.0.sort_by_key(|(k, _)| index(k).map(|n| (0, n)).unwrap_or((1, 0)));
            for (_, v) in &mut o.0 { *v = ordered(std::mem::replace(v, Value::Null)); }
            o.into()
        }
        Value::Arr(a) => a.into_iter().map(ordered).collect::<Vec<_>>().into(), v => v,
    }
}
pub(crate) fn string(v: &Value) -> String {
    match v {
        Value::Str(s) => s.clone(), Value::Obj(_) => "[object Object]".into(),
        Value::Arr(a) => a.iter().map(|v| if v.is_null() { String::new() } else { string(v) }).collect::<Vec<_>>().join(","),
        Value::Num(n) => js_number(*n), _ => v.stringify(),
    }
}
fn number(v: Option<&Value>) -> f64 {
    match v { None => f64::NAN, Some(Value::Null) => 0.0, Some(Value::Num(n)) => *n, Some(Value::Bool(b)) => if *b { 1.0 } else { 0.0 },
        Some(v) => { let s = string(v); if s.trim().is_empty() { 0.0 } else { s.trim().parse().unwrap_or(f64::NAN) } } }
}
pub(crate) fn unnamed(n: &str) -> bool { let b = n.as_bytes(); b.len() == 3 && b[1] == b'-' && b[0].is_ascii_hexdigit() && b[2].is_ascii_hexdigit() }
fn inc(h: &mut Obj, k: impl Into<String>) { let k = k.into(); let n = h.get(&k).and_then(Value::as_f64).unwrap_or(0.0); h.set(k, n + 1.0); }
fn top(h: &Obj) -> Option<&str> {
    let mut entries: Vec<_> = h.0.iter().collect();
    entries.sort_by_key(|(k, _)| index(k).map(|n| (0, n)).unwrap_or((1, 0)));
    entries.into_iter().fold(None::<&(String, Value)>, |best, x| match best {
        Some(b) if number(Some(&b.1)) >= number(Some(&x.1)) => Some(b), _ => Some(x),
    }).map(|(k, _)| k.as_str())
}

struct Line { layer: String, color: u16, a: [f64; 2], b: [f64; 2], len: f64, ang: f64, mid: [f64; 2] }
fn distance(p: [f64; 2], l: &Line) -> f64 {
    let t = (((p[0] - l.a[0]) * (l.b[0] - l.a[0]) + (p[1] - l.a[1]) * (l.b[1] - l.a[1])) / (l.len * l.len)).clamp(0.0, 1.0);
    m::hypot(p[0] - l.a[0] - t * (l.b[0] - l.a[0]), p[1] - l.a[1] - t * (l.b[1] - l.a[1]))
}

pub fn observe_plan(bytes: &[u8]) -> R<Value> { observe_decoded(&sen_codec::decode(bytes, None)?) }

/// observeStyle uses the same decode for style and layer names.
pub(crate) fn observe_decoded(doc: &Doc) -> R<Value> {
    if let Some(p) = &doc.partial { return Err(Fail::with("E_ENGINE_PARTIAL", p.message.clone())); }
    let (mut arcs, mut lines, mut counts) = (Vec::new(), Vec::new(), Obj::new());
    for e in &doc.entities {
        let base = e.rec.base();
        let k = doc.header.scale(base.glayer as usize);
        let k = if k == 0.0 || k.is_nan() { 1.0 } else { k };
        let layer = e.layer();
        match &e.rec {
            Rec::Enko(g) if g.full == 0 && g.radius * k >= 5.0 && (g.sweep.abs() - std::f64::consts::PI).abs() < 1e-3 => {
                let key = format!("{}|{}|{}|{}", layer, base.pen_color, base.pen_style, js_number(m::round(g.radius * k * 10.0) / 10.0));
                inc(&mut counts, &key); arcs.push((key, [g.center[0] * k, g.center[1] * k]));
            }
            Rec::Sen(g) => {
                let (a, b) = ([g.start[0] * k, g.start[1] * k], [g.end[0] * k, g.end[1] * k]);
                let len = m::hypot(b[0] - a[0], b[1] - a[1]);
                if len < 1.0 { continue; }
                let ang = m::round((m::atan2(b[1] - a[1], b[0] - a[0]) * 180.0 / std::f64::consts::PI).abs()) % 180.0;
                lines.push(Line { layer, color: base.pen_color, a, b, len, ang, mid: [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0] });
            }
            _ => {}
        }
    }
    let Some(key) = top(&counts) else { return Ok(Value::Null) };
    let coils: Vec<_> = arcs.iter().filter(|x| x.0 == key).map(|x| x.1).collect();
    if coils.len() < 50 { return Ok(Value::Null); }
    let parts: Vec<_> = key.split('|').collect();
    let (layer, color, style, radius) = (parts[0], parts[1], parts[2], parts[3]);
    let (mut hatch, mut faces) = (Obj::new(), Obj::new());
    for c in coils.iter().step_by((coils.len() / 300).max(1)) {
        for l in &lines {
            if l.layer == layer && l.color.to_string() == color { continue; }
            if m::hypot(l.mid[0] - c[0], l.mid[1] - c[1]) > 160.0 && !(l.len > 300.0 && distance(*c, l) < 160.0) { continue; }
            let axis = l.ang % 90.0 == 0.0;
            if !axis && l.len < 200.0 { inc(&mut hatch, format!("{}|{}|{}", l.layer, l.color, js_number(l.ang % 90.0))); }
            if axis && l.len > 300.0 { inc(&mut faces, format!("{}|{}", l.layer, l.color)); }
        }
    }
    let face = top(&faces).map(|k| k.split('|').collect::<Vec<_>>());
    let set: Vec<_> = lines.iter().filter(|l| face.as_ref().is_some_and(|f| l.layer == f[0] && l.color.to_string() == f[1]) && l.len > 300.0).collect();
    let mut gaps = Obj::new();
    for (i, s) in set.iter().enumerate() { for o in &set[i + 1..] {
        if s.ang % 180.0 != o.ang % 180.0 { continue; }
        let u = [(s.b[0] - s.a[0]) / s.len, (s.b[1] - s.a[1]) / s.len];
        let d = (u[0] * (o.a[1] - s.a[1]) - u[1] * (o.a[0] - s.a[0])).abs();
        if (60.0..=300.0).contains(&d) { inc(&mut gaps, js_number(m::round(d))); }
    } }
    let hatch = top(&hatch).map(|k| k.split('|').map(str::to_owned).collect::<Vec<_>>());
    let mut names = Obj::new();
    for id in std::iter::once(layer).chain(hatch.as_ref().map(|h| h[0].as_str())) {
        if let Some((g, l)) = id.split_once(':').and_then(|(g, l)| Some((usize::from_str_radix(g, 16).ok()?, usize::from_str_radix(l, 16).ok()?))) {
            let n = doc.header.layer_name(g, l);
            if !n.is_empty() && !unnamed(n) { names.set(id, n); }
        }
    }
    Ok(Obj::new().with("coils", coils.len()).with("names", names)
        .with("insulation", Obj::new().with("layer", layer).with("pen", Obj::new().with("color", color.parse::<f64>().unwrap()).with("style", style.parse::<f64>().unwrap())).with("radius", radius.parse::<f64>().unwrap()))
        .with("exteriorHatch", hatch.map(|h| Obj::new().with("layer", h[0].as_str()).with("color", h[1].parse::<f64>().unwrap()).with("angle", h[2].parse::<f64>().unwrap())))
        .with("wall", face.map(|f| Obj::new().with("layer", f[0]).with("color", f[1].parse::<f64>().unwrap()).with("thickness", top(&gaps).and_then(|s| s.parse::<f64>().ok()).unwrap_or(0.0)))).into())
}

fn picked(o: &Value, key: &str) -> Value { o.get(key).cloned().unwrap_or(Value::Null) }
fn vote(set: &[&Value], name: &str, ties: &mut Vec<Value>) -> Value {
    let mut h = Obj::new();
    for o in set { if let Some(v) = o.get(name).filter(|v| !v.is_null()) { inc(&mut h, ordered(v.clone()).stringify()); } }
    let mut counts: Vec<f64> = h.0.iter().map(|(_, n)| number(Some(n))).collect();
    counts.sort_by(|a, b| b.total_cmp(a));
    if counts.len() > 1 && counts[0] == counts[1] { ties.push(name.into()); }
    top(&h).and_then(|s| sen_core::json::parse(s).ok()).unwrap_or(Value::Null)
}
fn style(o: &Value) -> String { ordered(vec![picked(o, "insulation"), picked(o, "exteriorHatch")].into()).stringify() }
fn pen_width(ins: &Value) -> Value {
    let mut ins = ins.as_obj().cloned().unwrap_or_default();
    let mut pen = ins.get("pen").and_then(Value::as_obj).cloned().unwrap_or_default();
    pen.set("width", Value::Null); ins.set("pen", pen); ins.into()
}

pub fn derive_defaults(observations: &[Value]) -> R<Value> {
    let mut out = Obj::new().with("schema", "baqool-drafting-defaults/1").with("agreement", Vec::<Value>::new());
    let mut agreement = Vec::new();
    for ty in TYPES {
        let set: Vec<_> = observations.iter().filter(|o| o.get("type").filter(|t| !t.is_null()).cloned().unwrap_or_else(||
            crate::hatch::type_of(o.get("file").and_then(Value::as_str).unwrap_or("")).unwrap_or("plan").into()) == Value::from(ty)).collect();
        if set.is_empty() { continue; }
        let mut ties = Vec::new();
        let mut ins = vote(&set, "insulation", &mut ties);
        let wall = vote(&set, "wall", &mut ties);
        let mut hatch = vote(&set, "exteriorHatch", &mut ties);
        // Map.set replaces the representative without moving its style's first position.
        let mut styles: Vec<(String, &Value)> = Vec::new();
        for o in &set { let key = style(o); match styles.iter_mut().find(|x| x.0 == key) { Some(x) => x.1 = o, None => styles.push((key, o)) } }
        let mut variants = Vec::new();
        if styles.len() > 1 {
            for (key, o) in styles {
                let mut v = Obj::new();
                if let Some(f) = o.get("file") { v.set("from", f.clone()); }
                for k in ["insulation", "exteriorHatch"] { if let Some(x) = o.get(k) { v.set(k, x.clone()); } }
                v.set("names", o.get("names").filter(|x| !x.is_null()).cloned().unwrap_or_else(|| Obj::new().into()));
                v.set("votes", set.iter().filter(|x| style(x) == key).count()); variants.push(Value::from(v));
            }
            let best = variants.iter().map(|v| number(v.get("votes"))).fold(0.0, f64::max);
            let tied: Vec<_> = variants.iter().filter(|v| number(v.get("votes")) == best).collect();
            let plan_layer = out.get("plan").and_then(|p| p.get("insulation")).and_then(|p| p.get("layer"));
            let chosen = tied.iter().find(|v| v.get("insulation").and_then(|i| i.get("layer")) == plan_layer).copied().unwrap_or(tied[0]);
            ins = picked(chosen, "insulation"); hatch = picked(chosen, "exteriorHatch");
        }
        if ins.is_null() { return Err(Fail::new("E_CLI_OPERATION")); }
        let mut insulation = Obj::new().with("mark", "coil");
        if let Some(l) = ins.get("layer") { insulation.set("layer", l.clone()); }
        insulation.set("pen", picked(&pen_width(&ins), "pen"));
        insulation.set("radiusRatio", if truthy(wall.get("thickness")) { number(ins.get("radius")) / number(wall.get("thickness")) } else { 1.0 / 6.0 });
        if let Some(r) = ins.get("radius") { insulation.set("radius", r.clone()); }
        let mut result = Obj::new().with("insulation", insulation).with("wall", wall.clone()).with("exteriorHatch", hatch.clone()).with("votes", set.len());
        if !ties.is_empty() { result.set("ties", ties); }
        if !variants.is_empty() {
            for v in &mut variants { let i = pen_width(&picked(v, "insulation")); if let Value::Obj(v) = v { v.set("insulation", i); } }
            result.set("variants", variants);
        }
        out.set(ty, result);
        for o in set {
            let mut a = Obj::new(); if let Some(f) = o.get("file") { a.set("file", f.clone()); } a.set("type", ty);
            for (k, v) in [("insulation", &ins), ("wall", &wall), ("exteriorHatch", &hatch)] { a.set(k, o.get(k).map(|x| ordered(x.clone()).stringify()) == Some(ordered(v.clone()).stringify())); }
            agreement.push(a.into());
        }
    }
    out.set("agreement", agreement); Ok(out.into())
}
