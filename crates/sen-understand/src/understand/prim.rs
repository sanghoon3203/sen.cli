//! Flat primitives of a drawing in model mm: every entity, with block instances expanded into their children.
//! The recognisers of this module read these and never the codec records, so a line inside a block and a loose line look alike.

use sen_codec::record::Rec;
use sen_codec::{Doc, Entity};
use std::collections::HashMap;
use unicode_normalization::UnicodeNormalization;

pub type P = [f64; 2];
/// x1, y1, x2, y2
pub type B = [f64; 4];

#[derive(Clone, Debug)]
pub enum Shape {
    Line { a: P, b: P },
    /// angles in radians; `sweep` is signed
    Arc { c: P, r: f64, start: f64, sweep: f64, full: bool },
    Point { at: P },
    Text { at: P, end: P, text: String, h: f64 },
    Solid { p: [P; 4] },
    /// a dimension entity: its line, its value text and where the text sits
    Dim { a: P, b: P, text: String, at: P, h: f64 },
}

#[derive(Clone, Debug)]
pub struct Prim {
    /// entity id; a block child is `<block entity id>/<child index>`
    pub id: String,
    /// index of the top-level entity this primitive belongs to
    pub ent: usize,
    pub group: u8,
    pub layer: u8,
    pub color: u16,
    pub style: u8,
    /// block definition number when the primitive comes from a block instance
    pub block: Option<i32>,
    pub shape: Shape,
}

impl Prim {
    pub fn kind(&self) -> &'static str {
        match self.shape { Shape::Line { .. } => "line", Shape::Arc { .. } => "arc", Shape::Point { .. } => "point", Shape::Text { .. } => "text",
            Shape::Solid { .. } => "solid", Shape::Dim { .. } => "dimension" }
    }
    pub fn layer_id(&self) -> String { format!("{:X}:{:X}", self.group, self.layer) }
    pub fn text(&self) -> Option<&str> {
        match &self.shape { Shape::Text { text, .. } | Shape::Dim { text, .. } => Some(text), _ => None }
    }
    pub fn points(&self) -> Vec<P> {
        match &self.shape {
            Shape::Line { a, b } => vec![*a, *b],
            Shape::Arc { c, r, start, sweep, full } => {
                if *full { return vec![[c[0] - r, c[1] - r], [c[0] + r, c[1] + r]]; }
                (0..=8).map(|k| { let t = start + sweep * k as f64 / 8.0; [c[0] + r * t.cos(), c[1] + r * t.sin()] }).collect()
            }
            Shape::Point { at } => vec![*at],
            Shape::Text { at, end, .. } => vec![*at, *end],
            Shape::Solid { p } => p.to_vec(),
            Shape::Dim { a, b, at, .. } => vec![*a, *b, *at],
        }
    }
    pub fn bbox(&self) -> Option<B> { bbox(self.points()) }
    pub fn mid(&self) -> P {
        let p = self.points();
        let n = p.len().max(1) as f64;
        [p.iter().map(|q| q[0]).sum::<f64>() / n, p.iter().map(|q| q[1]).sum::<f64>() / n]
    }
    pub fn length(&self) -> f64 { if let Shape::Line { a, b } = &self.shape { dist(*a, *b) } else { 0.0 } }
}

pub fn dist(a: P, b: P) -> f64 { (a[0] - b[0]).hypot(a[1] - b[1]) }
pub fn bbox(pts: impl IntoIterator<Item = P>) -> Option<B> {
    let mut b: Option<B> = None;
    for p in pts {
        if !(p[0].is_finite() && p[1].is_finite()) { continue; }
        b = Some(match b { None => [p[0], p[1], p[0], p[1]], Some(b) => [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])] });
    }
    b
}
pub fn union(a: B, b: B) -> B { [a[0].min(b[0]), a[1].min(b[1]), a[2].max(b[2]), a[3].max(b[3])] }
pub fn box_gap(a: B, b: B) -> f64 {
    let dx = (a[0] - b[2]).max(b[0] - a[2]).max(0.0);
    let dy = (a[1] - b[3]).max(b[1] - a[3]).max(0.0);
    dx.hypot(dy)
}
pub fn inside(b: B, p: P) -> bool { p[0] >= b[0] && p[0] <= b[2] && p[1] >= b[1] && p[1] <= b[3] }

/// NFKC, trimmed: the text as the recognisers compare it (全角/半角 folded).
pub fn fold(s: &str) -> String {
    let folded: String = s.nfkc().collect();
    folded
        .replace("^u2", "2")
        .replace("^U2", "2")
        .replace("^u3", "3")
        .replace("^U3", "3")
        .trim()
        .to_owned()
}

type M = [f64; 6];
fn compose(a: M, b: M) -> M {
    [a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1], a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
        a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5]]
}
fn tf(m: M, p: P) -> P { [m[0] * p[0] + m[2] * p[1] + m[4], m[1] * p[0] + m[3] * p[1] + m[5]] }
fn ok(p: P) -> bool { p[0].is_finite() && p[1].is_finite() && p[0].abs() <= 1e7 && p[1].abs() <= 1e7 }

pub const MAX_PRIMS: usize = 600_000;

pub struct Flat { pub prims: Vec<Prim>, pub truncated: bool, pub scales: [f64; 16], /// paper size name and its box in paper mm (the origin is the middle of the paper)
    pub paper: Option<(&'static str, B)> }

/// Jw_cad paper sizes by the header's m_nZumen (the metre sizes 12..14 have no frame worth using).
fn paper_of(zumen: u32) -> Option<(&'static str, B)> {
    let (name, w, h) = match zumen { 0 => ("A0", 1189.0, 841.0), 1 => ("A1", 841.0, 594.0), 2 => ("A2", 594.0, 420.0), 3 => ("A3", 420.0, 297.0), 4 => ("A4", 297.0, 210.0),
        8 => ("2A", 1682.0, 1189.0), 9 => ("3A", 2378.0, 1682.0), 10 => ("4A", 3364.0, 2378.0), 11 => ("5A", 4756.0, 3364.0), _ => return None };
    Some((name, [-w / 2.0, -h / 2.0, w / 2.0, h / 2.0]))
}

struct Ctx<'a> { defs: HashMap<i32, &'a Entity>, out: Vec<Prim>, truncated: bool }

impl Ctx<'_> {
    #[allow(clippy::too_many_arguments)]
    fn push(&mut self, rec: &Rec, m: M, id: String, ent: usize, group: u8, layer: u8, block: Option<i32>, depth: usize) {
        if self.out.len() >= MAX_PRIMS { self.truncated = true; return; }
        let b = rec.base();
        let lin = (m[0] * m[3] - m[1] * m[2]).abs().sqrt();
        let shape = match rec {
            Rec::Sen(s) => Shape::Line { a: tf(m, s.start), b: tf(m, s.end) },
            Rec::Enko(a) => {
                let dir = |t: f64| (m[1] * t.cos() + m[3] * t.sin()).atan2(m[0] * t.cos() + m[2] * t.sin());
                let mirrored = m[0] * m[3] - m[1] * m[2] < 0.0;
                Shape::Arc { c: tf(m, a.center), r: a.radius * lin, start: dir(a.start), sweep: if mirrored { -a.sweep } else { a.sweep }, full: a.full != 0 }
            }
            Rec::Ten(t) => Shape::Point { at: tf(m, t.at) },
            Rec::Moji(t) => Shape::Text { at: tf(m, t.start), end: tf(m, t.end), text: fold(&t.text.text), h: t.size_y * lin },
            Rec::Sunpou(d) => Shape::Dim { a: tf(m, d.sen.start), b: tf(m, d.sen.end), text: fold(&d.moji.text.text), at: tf(m, d.moji.start), h: d.moji.size_y * lin },
            Rec::Solid(s) => Shape::Solid { p: [tf(m, s.p[0]), tf(m, s.p[1]), tf(m, s.p[2]), tf(m, s.p[3])] },
            Rec::Block(k) => {
                if depth >= 8 { return; }
                let (c, s) = (k.rotation.cos(), k.rotation.sin());
                let next = compose(m, [c * k.scale_x, s * k.scale_x, -s * k.scale_y, c * k.scale_y, k.at[0], k.at[1]]);
                if !next.iter().all(|v| v.is_finite()) { return; }
                let number = k.number as i32;
                let Some(def) = self.defs.get(&number).copied() else { return };
                for (i, ch) in def.children.as_deref().unwrap_or(&[]).iter().enumerate() {
                    self.push(&ch.rec, next, format!("{}/{}", id, i), ent, group, layer, Some(number), depth + 1);
                }
                return;
            }
            Rec::List(_) => return,
        };
        let p = Prim { id, ent, group, layer, color: b.pen_color, style: b.pen_style, block, shape };
        if p.points().iter().all(|q| ok(*q)) { self.out.push(p); }
    }
}

/// Every drawable primitive in model mm (paper mm x the scale of its layer group).
pub fn flatten(doc: &Doc) -> Flat {
    let mut defs = HashMap::new();
    for b in &doc.blocks { if let Rec::List(l) = &b.rec { defs.entry(l.number).or_insert(b); } }
    let mut scales = [1.0; 16];
    for (g, s) in scales.iter_mut().enumerate() { let v = doc.header.scale(g); if v.is_finite() && v > 0.0 { *s = v; } }
    let mut c = Ctx { defs, out: Vec::with_capacity(doc.entities.len()), truncated: false };
    for (i, e) in doc.entities.iter().enumerate() {
        let b = e.rec.base();
        if b.glayer >= 16 || b.layer >= 16 { continue; }
        let s = scales[b.glayer as usize];
        c.push(&e.rec, [s, 0.0, 0.0, s, 0.0, 0.0], e.id.clone(), i, b.glayer as u8, b.layer as u8, None, 0);
    }
    Flat { prims: c.out, truncated: c.truncated, scales, paper: paper_of(doc.header.u32("m_nZumen", 0)) }
}
