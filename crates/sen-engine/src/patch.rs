//! Patch v2 (core/patch-v2.mjs validatePatchV2): JSON ops -> typed, normalized ops, with the same codes and detail paths.
//! Coordinates are model mm on drawing XY; text sizes paper mm; angles degrees CCW.

use sen_core::error::{fail_with, Fail, R};
use sen_core::json::{Obj, Value};
use std::collections::HashSet;

pub const LIMIT_OPS: usize = 200;
pub const LIMIT_IDS: usize = 20000;
pub const LIMIT_TEXT: usize = 2000;
pub const LIMIT_COORD: f64 = 1e8;

pub type Pt = [f64; 2];

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Pen { pub color: Option<i64>, pub style: Option<i64>, pub width: Option<i64> }
impl Pen { pub fn is_empty(&self) -> bool { self.color.is_none() && self.style.is_none() && self.width.is_none() } }

#[derive(Clone, Debug, PartialEq)]
pub enum NewEnt {
    Line { layer: String, start: Pt, end: Pt, pen: Pen },
    Text { layer: String, at: Pt, text: String, height: Option<f64>, width: Option<f64>, spacing: Option<f64>, angle: Option<f64>, style: Option<i64>, color: Option<i64> },
    Arc { layer: String, center: Pt, radius: f64, start_angle: f64, sweep_angle: f64, flatness: Option<f64>, tilt: Option<f64>, pen: Pen },
    Point { layer: String, at: Pt, pen: Pen },
    Solid { layer: String, points: [Pt; 4], pen: Pen },
}
impl NewEnt {
    pub fn layer(&self) -> &str { match self { NewEnt::Line { layer, .. } | NewEnt::Text { layer, .. } | NewEnt::Arc { layer, .. } | NewEnt::Point { layer, .. } | NewEnt::Solid { layer, .. } => layer } }
    pub fn is_text(&self) -> bool { matches!(self, NewEnt::Text { .. }) }
}

/// `set` of a modify op, compacted (null fields dropped); `keys` keeps the given key order (errors name the first bad key).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct ModSet {
    pub keys: Vec<&'static str>,
    pub start: Option<Pt>, pub end: Option<Pt>, pub at: Option<Pt>, pub center: Option<Pt>,
    pub radius: Option<f64>, pub start_angle: Option<f64>, pub sweep_angle: Option<f64>,
    pub text: Option<String>, pub height: Option<f64>, pub width: Option<f64>, pub angle: Option<f64>,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Op {
    Add { temp_id: Option<String>, entity: NewEnt },
    Delete { ids: Vec<String> },
    Translate { ids: Vec<String>, dx: f64, dy: f64 },
    Modify { id: String, set: ModSet },
    SetLayer { ids: Vec<String>, layer: String },
    SetPen { ids: Vec<String>, pen: Pen },
}
impl Op {
    /// The ids an op names (planStep's targets).
    pub fn named(&self) -> Vec<&str> {
        match self { Op::Delete { ids } | Op::Translate { ids, .. } | Op::SetLayer { ids, .. } | Op::SetPen { ids, .. } => ids.iter().map(String::as_str).collect(),
            Op::Modify { id, .. } => vec![id.as_str()], Op::Add { .. } => vec![] }
    }
}

pub fn is_layer(s: &str) -> bool { let b = s.as_bytes(); b.len() == 3 && b[1] == b':' && is_hex_up(b[0]) && is_hex_up(b[2]) }
fn is_hex_up(c: u8) -> bool { c.is_ascii_digit() || (b'A'..=b'F').contains(&c) }

fn is_num(v: &Value) -> Option<f64> { v.as_f64().filter(|n| n.is_finite() && n.abs() <= LIMIT_COORD) }
fn point(v: Option<&Value>) -> Option<Pt> {
    let a = v?.as_arr()?;
    if a.len() != 2 { return None; }
    Some([is_num(&a[0])?, is_num(&a[1])?])
}
fn keys_are(v: &Value, keys: &[&str]) -> bool {
    let Some(o) = v.as_obj() else { return false };
    let mut a: Vec<&str> = o.0.iter().map(|(k, _)| k.as_str()).collect();
    let mut b: Vec<&str> = keys.to_vec();
    a.sort_unstable(); b.sort_unstable();
    a == b
}
/// null or absent
fn absent(v: Option<&Value>) -> bool { matches!(v, None | Some(Value::Null)) }
fn int_in(v: &Value, lo: i64, hi: i64) -> Option<i64> {
    let n = v.as_f64()?;
    if n.fract() == 0.0 && n.is_finite() && n >= lo as f64 && n <= hi as f64 { Some(n as i64) } else { None }
}
fn opt_int(v: Option<&Value>, lo: i64, hi: i64) -> Result<Option<i64>, ()> {
    if absent(v) { return Ok(None); }
    int_in(v.unwrap(), lo, hi).map(Some).ok_or(())
}
fn opt_num(v: Option<&Value>, test: impl Fn(f64) -> bool) -> Result<Option<f64>, ()> {
    if absent(v) { return Ok(None); }
    match is_num(v.unwrap()) { Some(n) if test(n) => Ok(Some(n)), _ => Err(()) }
}
/// UTF-16 length (JS string.length)
pub fn js_len(s: &str) -> usize { s.encode_utf16().count() }
fn bad_text(s: &str) -> bool { s.is_empty() || js_len(s) > LIMIT_TEXT || s.contains('\0') || s.contains('\r') }

fn check_pen(p: Option<&Value>, at: &str) -> R<Pen> {
    if absent(p) { return Ok(Pen::default()); }
    let p = p.unwrap();
    if !keys_are(p, &["color", "style", "width"]) { return fail_with("E_PATCH_SCHEMA", format!("{at}.pen")); }
    let bad = || Fail::with("E_PATCH_VALUE", format!("{at}.pen"));
    Ok(Pen { color: opt_int(p.get("color"), 0, 255).map_err(|_| bad())?, style: opt_int(p.get("style"), 0, 255).map_err(|_| bad())?,
        width: opt_int(p.get("width"), 0, 0xffff).map_err(|_| bad())? })
}

fn check_entity(e: &Value, at: &str, has_layer: &dyn Fn(&str) -> bool) -> R<NewEnt> {
    if e.as_obj().is_none() { return fail_with("E_PATCH_SCHEMA", at); }
    let layer = match e.get("layer").and_then(Value::as_str) { Some(l) if is_layer(l) && has_layer(l) => l.to_owned(), _ => return fail_with("E_PATCH_LAYER", format!("{at}.layer")) };
    let kind = e.get("kind").and_then(Value::as_str).unwrap_or("");
    let keys: &[&str] = match kind {
        "line" => &["kind", "layer", "start", "end", "pen"],
        "text" => &["kind", "layer", "at", "text", "height", "width", "spacing", "angle", "style", "color"],
        "arc" => &["kind", "layer", "center", "radius", "startAngle", "sweepAngle", "flatness", "tilt", "pen"],
        "point" => &["kind", "layer", "at", "pen"],
        "solid" => &["kind", "layer", "points", "pen"],
        _ => return fail_with("E_PATCH_SCHEMA", format!("{at}.kind")),
    };
    if !keys_are(e, keys) { return fail_with("E_PATCH_SCHEMA", format!("{at}.kind")); }
    let value = || Fail::with("E_PATCH_VALUE", at);
    match kind {
        "line" => {
            let (Some(start), Some(end)) = (point(e.get("start")), point(e.get("end"))) else { return Err(value()) };
            if start == end { return fail_with("E_PATCH_ZERO_LENGTH", at); }
            Ok(NewEnt::Line { layer, start, end, pen: check_pen(e.get("pen"), at)? })
        }
        "text" => {
            let at_pt = point(e.get("at"));
            let text = e.get("text").and_then(Value::as_str);
            let (Some(p), Some(text)) = (at_pt, text) else { return Err(value()) };
            if bad_text(text) { return Err(value()); }
            let mut sizes = [None; 3];
            for (i, k) in ["height", "width", "spacing"].iter().enumerate() {
                sizes[i] = opt_num(e.get(k), |v| (0.0..=1000.0).contains(&v)).map_err(|_| Fail::with("E_PATCH_VALUE", format!("{at}.{k}")))?;
            }
            let angle = opt_num(e.get("angle"), |_| true).map_err(|_| value())?;
            let style = opt_int(e.get("style"), 0, 10).map_err(|_| value())?;
            let color = opt_int(e.get("color"), 0, 255).map_err(|_| value())?;
            Ok(NewEnt::Text { layer, at: p, text: text.to_owned(), height: sizes[0], width: sizes[1], spacing: sizes[2], angle, style, color })
        }
        "arc" => {
            let c = point(e.get("center"));
            let r = e.get("radius").and_then(is_num);
            let s = e.get("startAngle").and_then(is_num);
            let w = e.get("sweepAngle").and_then(is_num);
            let (Some(center), Some(radius), Some(sa), Some(sw)) = (c, r, s, w) else { return Err(value()) };
            if radius <= 0.0 || sw == 0.0 || sw.abs() > 360.0 { return Err(value()); }
            let flatness = opt_num(e.get("flatness"), |v| v > 0.0 && v <= 1000.0).map_err(|_| value())?;
            let tilt = opt_num(e.get("tilt"), |_| true).map_err(|_| value())?;
            Ok(NewEnt::Arc { layer, center, radius, start_angle: sa, sweep_angle: sw, flatness, tilt, pen: check_pen(e.get("pen"), at)? })
        }
        "solid" => {
            let Some(arr) = e.get("points").and_then(Value::as_arr) else { return Err(value()) };
            if arr.len() != 3 && arr.len() != 4 { return Err(value()); }
            let mut pts = [[0.0, 0.0]; 4];
            for (idx, v) in arr.iter().enumerate() {
                pts[idx] = point(Some(v)).ok_or_else(value)?;
            }
            if arr.len() == 3 {
                pts[3] = pts[2];
            }
            if pts.iter().all(|p| *p == pts[0]) {
                return Err(value());
            }
            let pen = check_pen(e.get("pen"), at)?;
            if pen.color == Some(10) {
                return fail_with("E_PATCH_VALUE", format!("{at}.pen.color"));
            }
            Ok(NewEnt::Solid { layer, points: pts, pen })
        }
        _ => {
            let Some(p) = point(e.get("at")) else { return Err(value()) };
            Ok(NewEnt::Point { layer, at: p, pen: check_pen(e.get("pen"), at)? })
        }
    }
}

const MODIFY_KEYS: [&str; 11] = ["start", "end", "at", "center", "radius", "startAngle", "sweepAngle", "text", "height", "width", "angle"];

/// What validation looks up: live entity ids and layer ids of the revision the patch was made for.
pub trait Resolver { fn source_hash(&self) -> &str; fn has(&self, id: &str) -> bool; fn has_layer(&self, id: &str) -> bool; }

/// validatePatchV2(patch, ir).ops
pub fn validate(patch: &Value, ir: &dyn Resolver) -> R<Vec<Op>> {
    if !keys_are(patch, &["schemaVersion", "sourceHash", "units", "ops", "rationale", "needsClarification"]) { return fail_with("E_PATCH_SCHEMA", "root"); }
    if patch.get("schemaVersion").and_then(Value::as_f64) != Some(2.0) || patch.get("units").and_then(Value::as_str) != Some("model-mm") { return fail_with("E_PATCH_SCHEMA", "schemaVersion/units"); }
    if patch.get("sourceHash").and_then(Value::as_str) != Some(ir.source_hash()) { return Err(Fail::new("E_PATCH_STALE")); }
    match patch.get("rationale").and_then(Value::as_str) { Some(r) if js_len(r) <= 4000 => {}, _ => return fail_with("E_PATCH_SCHEMA", "rationale") }
    let nc = patch.get("needsClarification");
    if !absent(nc) && !matches!(nc.and_then(Value::as_str), Some(s) if js_len(s) <= 2000) { return fail_with("E_PATCH_SCHEMA", "needsClarification"); }
    let ops = match patch.get("ops").and_then(Value::as_arr) { Some(o) if o.len() <= LIMIT_OPS => o, _ => return fail_with("E_PATCH_LIMIT", "ops") };
    if ops.is_empty() && !matches!(nc.and_then(Value::as_str), Some(s) if !s.is_empty()) { return Err(Fail::new("E_PATCH_EMPTY")); }
    let mut deleted: HashSet<String> = HashSet::new();
    let mut temps: HashSet<String> = HashSet::new();
    let mut id_count = 0usize;
    let has_layer = |l: &str| ir.has_layer(l);
    let mut out = Vec::with_capacity(ops.len());
    for (i, op) in ops.iter().enumerate() {
        let at = format!("ops[{i}]");
        let kind = op.get("op").and_then(Value::as_str).unwrap_or("");
        let keys: &[&str] = match kind {
            "add" => &["op", "tempId", "entity"], "delete" => &["op", "ids"], "translate" => &["op", "ids", "dx", "dy"],
            "modify" => &["op", "id", "set"], "setLayer" => &["op", "ids", "layer"], "setPen" => &["op", "ids", "pen"],
            _ => return fail_with("E_PATCH_SCHEMA", at),
        };
        if !keys_are(op, keys) { return fail_with("E_PATCH_SCHEMA", at); }
        let resolve = |id: &Value, w: &str, deleted: &HashSet<String>, temps: &HashSet<String>| -> R<String> {
            let Some(id) = id.as_str() else { return fail_with("E_PATCH_SCHEMA", w) };
            if deleted.contains(id) { return fail_with("E_PATCH_DELETED_TARGET", format!("{w}={id}")); }
            if !ir.has(id) && !temps.contains(id) { return fail_with("E_PATCH_ENTITY", format!("{w}={id}")); }
            Ok(id.to_owned())
        };
        let mut id_list = |v: Option<&Value>, w: String, deleted: &HashSet<String>, temps: &HashSet<String>| -> R<Vec<String>> {
            let Some(list) = v.and_then(Value::as_arr) else { return fail_with("E_PATCH_SCHEMA", w) };
            // new Set(list).size: strings by value, others by identity (never equal)
            let mut seen = HashSet::new();
            let unique = list.iter().all(|x| match x { Value::Str(s) => seen.insert(s.clone()), _ => true });
            if list.is_empty() || !unique { return fail_with("E_PATCH_SCHEMA", w); }
            id_count += list.len();
            if id_count > LIMIT_IDS { return fail_with("E_PATCH_LIMIT", "ids"); }
            list.iter().enumerate().map(|(k, id)| resolve(id, &format!("{w}[{k}]"), deleted, temps)).collect()
        };
        out.push(match kind {
            "add" => {
                let t = op.get("tempId").unwrap();
                let temp = match t {
                    Value::Null => None,
                    Value::Str(s) if is_temp(s) && !temps.contains(s) && !ir.has(s) => Some(s.clone()),
                    _ => return fail_with("E_PATCH_TEMP_ID", at),
                };
                let entity = check_entity(op.get("entity").unwrap(), &format!("{at}.entity"), &has_layer)?;
                // `if (op.tempId)`: an empty string is falsy (it cannot pass TEMP anyway)
                if let Some(t) = &temp { temps.insert(t.clone()); }
                Op::Add { temp_id: temp, entity }
            }
            "delete" => {
                let list = id_list(op.get("ids"), format!("{at}.ids"), &deleted, &temps)?;
                for id in &list { deleted.insert(id.clone()); }
                Op::Delete { ids: list }
            }
            "translate" => {
                let (Some(dx), Some(dy)) = (op.get("dx").and_then(is_num), op.get("dy").and_then(is_num)) else { return fail_with("E_PATCH_VALUE", at) };
                if dx == 0.0 && dy == 0.0 { return fail_with("E_PATCH_VALUE", at); }
                Op::Translate { ids: id_list(op.get("ids"), format!("{at}.ids"), &deleted, &temps)?, dx, dy }
            }
            "modify" => {
                let id = resolve(op.get("id").unwrap(), &format!("{at}.id"), &deleted, &temps)?;
                let s = op.get("set").unwrap();
                if !keys_are(s, &MODIFY_KEYS) { return fail_with("E_PATCH_SCHEMA", format!("{at}.set")); }
                let mut set = ModSet::default();
                for (k, v) in &s.as_obj().unwrap().0 {
                    if v.is_null() { continue; }
                    let key = *MODIFY_KEYS.iter().find(|m| *m == k).unwrap();
                    set.keys.push(key);
                    let pv = |v: &Value| point(Some(v)).ok_or_else(|| Fail::with("E_PATCH_VALUE", format!("{at}.set.{key}")));
                    let nv = |v: &Value| is_num(v).ok_or_else(|| Fail::with("E_PATCH_VALUE", format!("{at}.set.{key}")));
                    match key {
                        "start" => set.start = Some(pv(v)?), "end" => set.end = Some(pv(v)?), "at" => set.at = Some(pv(v)?), "center" => set.center = Some(pv(v)?),
                        "radius" => set.radius = Some(nv(v)?), "startAngle" => set.start_angle = Some(nv(v)?), "sweepAngle" => set.sweep_angle = Some(nv(v)?),
                        "height" => set.height = Some(nv(v)?), "width" => set.width = Some(nv(v)?), "angle" => set.angle = Some(nv(v)?),
                        _ => {
                            // text: JS reads set.text.length of whatever it is; a non-string has no length -> undefined, !undefined -> fails
                            match v.as_str() { Some(t) if !bad_text(t) => set.text = Some(t.to_owned()), _ => return fail_with("E_PATCH_VALUE", format!("{at}.set.text")) }
                        }
                    }
                }
                if set.keys.is_empty() { return fail_with("E_PATCH_EMPTY", format!("{at}.set")); }
                if matches!(set.radius, Some(r) if r <= 0.0) { return fail_with("E_PATCH_VALUE", format!("{at}.set.radius")); }
                Op::Modify { id, set }
            }
            "setLayer" => {
                let layer = match op.get("layer").and_then(Value::as_str) { Some(l) if is_layer(l) && ir.has_layer(l) => l.to_owned(), _ => return fail_with("E_PATCH_LAYER", format!("{at}.layer")) };
                Op::SetLayer { ids: id_list(op.get("ids"), format!("{at}.ids"), &deleted, &temps)?, layer }
            }
            _ => {
                let pen = check_pen(op.get("pen"), &at)?;
                if pen.is_empty() { return fail_with("E_PATCH_EMPTY", format!("{at}.pen")); }
                Op::SetPen { ids: id_list(op.get("ids"), format!("{at}.ids"), &deleted, &temps)?, pen }
            }
        });
    }
    Ok(out)
}

fn is_temp(s: &str) -> bool { let b = s.as_bytes(); b.len() >= 2 && b.len() <= 5 && b[0] == b'n' && b[1..].iter().all(u8::is_ascii_digit) }

/// A patch wrapper as run.mjs builds it around generated ops.
pub fn wrap(source_hash: &str, rationale: &str, ops: Vec<Value>) -> Value {
    Obj::new().with("schemaVersion", 2.0).with("sourceHash", source_hash).with("units", "model-mm").with("rationale", rationale)
        .with("needsClarification", Value::Null).with("ops", Value::Arr(ops)).into()
}
