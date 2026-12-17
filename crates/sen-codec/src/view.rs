//! The JSON semantic view (jww-codec.mjs semanticView, layersOf, JwwEntity#toJSON): stable ids, kind, layer "G:L", pen,
//! file-unit geometry, block definitions with children.

use super::record::{Moji, Rec, Sen};
use super::{Doc, Entity};
use sen_core::json::{Obj, Value};

fn pt(p: &[f64; 2]) -> Value { Value::Arr(vec![p[0].into(), p[1].into()]) }

pub fn layer_key(g: usize, l: usize) -> String { format!("{:X}:{:X}", g, l) }

pub fn layers(doc: &Doc) -> Vec<Value> {
    header_layers(&doc.header)
}
pub fn header_layers(h: &super::header::Header) -> Vec<Value> {
    let mut out = Vec::with_capacity(256);
    for g in 0..16 {
        for l in 0..16 {
            out.push(Obj::new().with("id", layer_key(g, l)).with("group", g).with("layer", l).with("name", h.layer_name(g, l))
                .with("groupName", h.group_name(g)).with("scale", h.scale(g)).with("state", h.layer_state(g, l))
                .with("groupState", h.group_state(g)).with("protect", h.layer_protect(g, l)).into());
        }
    }
    out
}

fn sen_geometry(s: &Sen) -> Value { Obj::new().with("start", pt(&s.start)).with("end", pt(&s.end)).into() }
fn moji_geometry(m: &Moji) -> Value {
    Obj::new().with("at", pt(&m.start)).with("end", pt(&m.end)).with("text", m.text.text.as_str()).with("font", m.font.text.as_str())
        .with("style", m.shu).with("width", m.size_x).with("height", m.size_y).with("spacing", m.kankaku).with("angleDegrees", m.degrees).into()
}

pub fn geometry(rec: &Rec) -> Value {
    match rec {
        Rec::Sen(s) => sen_geometry(s),
        Rec::Enko(e) => Obj::new().with("center", pt(&e.center)).with("radius", e.radius).with("startRadians", e.start).with("sweepRadians", e.sweep)
            .with("tiltRadians", e.tilt).with("flatness", e.flatness).with("full", e.full != 0).into(),
        Rec::Ten(t) => {
            let mut o = Obj::new().with("at", pt(&t.at)).with("temporary", t.kariten != 0);
            if t.b.pen_style == 100 {
                let (code, rot, scale) = t.symbol.unwrap_or((0, f64::NAN, f64::NAN));
                o.set("code", code); o.set("rotationRadians", rot); o.set("scale", scale);
            }
            o.into()
        }
        Rec::Moji(m) => moji_geometry(m),
        Rec::Sunpou(s) => Obj::new().with("line", sen_geometry(&s.sen)).with("text", moji_geometry(&s.moji))
            .with("sxf", s.sxf.as_ref().map(|x| Value::from(x.mode))).into(),
        Rec::Solid(s) => {
            let mut o = Obj::new().with("points", Value::Arr(s.p.iter().map(pt).collect()));
            if s.b.pen_color == 10 { o.set("rgb", s.color.map(Value::from)); }
            o.into()
        }
        Rec::Block(b) => Obj::new().with("at", pt(&b.at)).with("scaleX", b.scale_x).with("scaleY", b.scale_y).with("rotationRadians", b.rotation)
            .with("number", b.number).into(),
        Rec::List(_) => Value::Null,
    }
}

pub fn pen(rec: &Rec) -> Value {
    let b = rec.base();
    Obj::new().with("style", b.pen_style).with("color", b.pen_color).with("width", b.pen_width.unwrap_or(0)).into()
}

pub fn entity_json(e: &Entity) -> Value {
    let cls = e.cls();
    let mut o = Obj::new().with("id", e.id.as_str()).with("kind", cls.kind()).with("type", cls.type_name()).with("layer", e.layer())
        .with("pen", pen(&e.rec)).with("geometry", geometry(&e.rec));
    if let (Some(children), Rec::List(l)) = (&e.children, &e.rec) {
        o.set("number", l.number);
        o.set("name", l.name.text.as_str());
        o.set("children", Value::Arr(children.iter().map(entity_json).collect()));
    }
    o.into()
}

pub fn partial_json(doc: &Doc) -> Value {
    partial_value(&doc.partial)
}
pub fn partial_value(partial: &Option<super::Partial>) -> Value {
    match partial {
        Some(p) => Obj::new().with("offset", p.offset).with("code", p.code.as_str()).with("message", p.message.as_str()).into(),
        None => Value::Null,
    }
}

pub fn semantic_view(doc: &Doc) -> Value {
    Obj::new().with("version", doc.version).with("memo", doc.header.memo()).with("layers", Value::Arr(layers(doc)))
        .with("entities", Value::Arr(doc.entities.iter().map(entity_json).collect()))
        .with("blocks", Value::Arr(doc.blocks.iter().map(entity_json).collect()))
        .with("images", Value::Arr(doc.images.iter().flatten().map(|i| Obj::new().with("name", i.name.text.as_str()).with("size", i.data.len()).into()).collect()))
        .with("partial", partial_json(doc))
        .with("diagnostics", Value::Arr(doc.diagnostics.iter().map(|d| d.to_json()).collect()))
        .into()
}
