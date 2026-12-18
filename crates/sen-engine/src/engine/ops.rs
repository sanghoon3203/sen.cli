//! Mutations of decoded records (native/codec/jww-ops.mjs). Model mm = file coordinate x group scale; text sizes paper mm;
//! angles degrees CCW. This is the writer side; engine/plan.rs is the independent planner L2 compares it with.

use sen_codec::archive::{encode_cp932, JStr};
use sen_codec::header::Header;
use sen_codec::record::{Base, Cls, Enko, Moji, Rec, Sen, Solid, Ten};
use sen_core::error::{fail_with, Fail, R};
use crate::patch::{ModSet, NewEnt, Pen, Pt};

const DEG: f64 = std::f64::consts::PI / 180.0;
const TAU: f64 = 2.0 * std::f64::consts::PI;
pub const DEFAULT_FONT: &str = "ＭＳ ゴシック";

pub fn scale_of(h: &Header, g: u16) -> R<f64> {
    let s = h.scale(g as usize);
    if s.is_finite() && s > 0.0 { Ok(s) } else { fail_with("E_CODEC_SCALE", format!("group {:X}", g)) }
}
pub fn parse_layer(layer: &str) -> R<(u16, u16)> {
    let b = layer.as_bytes();
    let hex = |c: u8| match c { b'0'..=b'9' => Some((c - b'0') as u16), b'A'..=b'F' => Some((c - b'A' + 10) as u16), _ => None };
    if b.len() == 3 && b[1] == b':' { if let (Some(g), Some(l)) = (hex(b[0]), hex(b[2])) { return Ok((g, l)); } }
    fail_with("E_CODEC_LAYER", layer)
}

/// Every point of a record (eachPoint): a dimension's parts too; a block definition has none (E_CODEC_KIND).
fn each_point(rec: &mut Rec, f: &mut dyn FnMut(f64, f64) -> (f64, f64)) -> R<()> {
    let mut p = |pt: &mut [f64; 2]| { let (x, y) = f(pt[0], pt[1]); *pt = [x, y]; };
    match rec {
        Rec::Sen(s) => { p(&mut s.start); p(&mut s.end); }
        Rec::Enko(e) => p(&mut e.center),
        Rec::Ten(t) => p(&mut t.at),
        Rec::Moji(m) => { p(&mut m.start); p(&mut m.end); }
        Rec::Solid(s) => for q in s.p.iter_mut() { p(q) },
        Rec::Block(b) => p(&mut b.at),
        Rec::Sunpou(s) => {
            p(&mut s.sen.start); p(&mut s.sen.end); p(&mut s.moji.start); p(&mut s.moji.end);
            if let Some(x) = &mut s.sxf {
                for sen in [&mut x.sen_ho1, &mut x.sen_ho2] { p(&mut sen.start); p(&mut sen.end); }
                for t in [&mut x.ten1, &mut x.ten2, &mut x.ten_ho1, &mut x.ten_ho2] { p(&mut t.at); }
            }
        }
        Rec::List(_) => return fail_with("E_CODEC_KIND", "CDataList"),
    }
    Ok(())
}

/// Top-level double fields of a record by JS prop name (what checkFinite walks).
pub fn floats(rec: &Rec) -> Vec<(&'static str, f64)> {
    match rec {
        Rec::Sen(s) => vec![("m_start_x", s.start[0]), ("m_start_y", s.start[1]), ("m_end_x", s.end[0]), ("m_end_y", s.end[1])],
        Rec::Enko(e) => vec![("m_start_x", e.center[0]), ("m_start_y", e.center[1]), ("m_dHankei", e.radius), ("m_radKaishiKaku", e.start), ("m_radEnkoKaku", e.sweep),
            ("m_radKatamukiKaku", e.tilt), ("m_dHenpeiRitsu", e.flatness)],
        Rec::Ten(t) => { let mut v = vec![("m_start_x", t.at[0]), ("m_start_y", t.at[1])]; if let Some((_, r, s)) = t.symbol { v.push(("m_radKaitenKaku", r)); v.push(("m_dBairitsu", s)); } v }
        Rec::Moji(m) => vec![("m_start_x", m.start[0]), ("m_start_y", m.start[1]), ("m_end_x", m.end[0]), ("m_end_y", m.end[1]), ("m_dSizeX", m.size_x), ("m_dSizeY", m.size_y),
            ("m_dKankaku", m.kankaku), ("m_degKakudo", m.degrees)],
        Rec::Solid(s) => vec![("m_start_x", s.p[0][0]), ("m_start_y", s.p[0][1]), ("m_end_x", s.p[1][0]), ("m_end_y", s.p[1][1]), ("m_DPoint2_x", s.p[2][0]), ("m_DPoint2_y", s.p[2][1]),
            ("m_DPoint3_x", s.p[3][0]), ("m_DPoint3_y", s.p[3][1])],
        Rec::Block(b) => vec![("m_DPKijunTen_x", b.at[0]), ("m_DPKijunTen_y", b.at[1]), ("m_dBairitsuX", b.scale_x), ("m_dBairitsuY", b.scale_y), ("m_radKaitenKaku", b.rotation)],
        Rec::Sunpou(_) | Rec::List(_) => vec![],
    }
}

/// NaN fields decoded from the file are allowed (they keep their bytes); any other non-finite value is a mutation bug.
fn check_finite(rec: &Rec, source: Option<&Rec>, id: &str) -> R<()> {
    let src = source.map(floats).unwrap_or_default();
    for (k, v) in floats(rec) {
        if v.is_finite() { continue; }
        if v.is_nan() && src.iter().any(|(n, s)| *n == k && s.is_nan()) { continue; }
        return fail_with("E_CODEC_VALUE", format!("{id}.{k}"));
    }
    Ok(())
}

/// Jw_cad text run length in paper mm: full-width = width, CP932 single-byte = width/2, plus spacing between characters.
pub fn text_length(text: &str, width: f64, spacing: f64) -> f64 {
    let (mut length, mut n) = (0.0, 0usize);
    let mut buf = [0u8; 4];
    for ch in text.chars() {
        let single = encode_cp932(ch.encode_utf8(&mut buf)).map(|b| b.len() == 1).unwrap_or(false);
        length += if single { width / 2.0 } else { width };
        n += 1;
    }
    length + spacing * n.saturating_sub(1) as f64
}
fn update_text_end(m: &mut Moji) {
    let length = text_length(&m.text.text, m.size_x, m.kankaku);
    let a = m.degrees * DEG;
    m.end = [m.start[0] + length * sen_core::jsmath::cos(a), m.start[1] + length * sen_core::jsmath::sin(a)];
}
fn arc_angles(e: &mut Enko, mut start_deg: f64, mut sweep_deg: f64) {
    if sweep_deg.abs() >= 360.0 { e.start = start_deg * DEG; e.sweep = TAU; e.full = 1; return; }
    if sweep_deg < 0.0 { start_deg += sweep_deg; sweep_deg = -sweep_deg; }
    e.start = (((start_deg % 360.0) + 360.0) % 360.0) * DEG; e.sweep = sweep_deg * DEG; e.full = 0;
}

pub fn translate(h: &Header, rec: &mut Rec, dx: f64, dy: f64) -> R<()> {
    let s = scale_of(h, rec.base().glayer)?;
    each_point(rec, &mut |x, y| (x + dx / s, y + dy / s))
}

pub fn modify(h: &Header, rec: &mut Rec, source: &Rec, id: &str, set: &ModSet) -> R<()> {
    let s = scale_of(h, rec.base().glayer)?;
    let allowed: &[&str] = match rec.cls() {
        Cls::Sen => &["start", "end"], Cls::Moji => &["at", "text", "height", "width", "angle"], Cls::Enko => &["center", "radius", "startAngle", "sweepAngle"], Cls::Ten => &["at"],
        c => return fail_with("E_CODEC_KIND", format!("{id}:{}", c.kind())),
    };
    for k in &set.keys { if !allowed.contains(k) { return fail_with("E_CODEC_MODIFY_FIELD", format!("{id}.{k}")); } }
    let file = |v: Pt| [v[0] / s, v[1] / s];
    match rec {
        Rec::Sen(l) => {
            if let Some(p) = set.start { l.start = file(p); }
            if let Some(p) = set.end { l.end = file(p); }
        }
        Rec::Ten(t) => { if let Some(p) = set.at { t.at = file(p); } }
        Rec::Enko(e) => {
            if let Some(p) = set.center { e.center = file(p); }
            if let Some(r) = set.radius { e.radius = r / s; }
            if set.start_angle.is_some() || set.sweep_angle.is_some() {
                let start = set.start_angle.unwrap_or(e.start / DEG);
                let sweep = set.sweep_angle.unwrap_or(if e.full != 0 { 360.0 } else { e.sweep / DEG });
                arc_angles(e, start, sweep);
            }
        }
        Rec::Moji(m) => {
            if let Some(p) = set.at { let [x, y] = file(p); m.end[0] += x - m.start[0]; m.end[1] += y - m.start[1]; m.start = [x, y]; }
            if let Some(t) = &set.text { m.text.set(t); }
            if let Some(v) = set.height { m.size_y = v; }
            if let Some(v) = set.width { m.size_x = v; }
            if let Some(v) = set.angle { m.degrees = v; }
            // Explicit sizes make the text 任意サイズ (type 0); keep the +10000/+20000 bold/italic flags.
            if set.height.is_some() || set.width.is_some() { m.shu -= m.shu % 10000; }
            if set.text.is_some() || set.width.is_some() || set.angle.is_some() { update_text_end(m); }
        }
        _ => unreachable!(),
    }
    check_finite(rec, Some(source), id)
}

/// A group change keeps model-mm geometry by rescaling file coordinates; blocks/dimensions are refused then.
pub fn set_layer(h: &Header, rec: &mut Rec, id: &str, layer: &str) -> R<()> {
    let (g, l) = parse_layer(layer)?;
    let from = scale_of(h, rec.base().glayer)?;
    let to = scale_of(h, g)?;
    if from != to {
        if !matches!(rec.cls(), Cls::Sen | Cls::Enko | Cls::Ten | Cls::Moji | Cls::Solid) { return fail_with("E_CODEC_SETLAYER_SCALE", format!("{id}:{}", rec.cls().kind())); }
        let k = from / to;
        each_point(rec, &mut |x, y| (x * k, y * k))?;
        if let Rec::Enko(e) = rec { e.radius *= k; }
    }
    let b = rec.base_mut();
    b.glayer = g; b.layer = l;
    Ok(())
}

pub fn set_pen(version: u32, rec: &mut Rec, id: &str, pen: &Pen) -> R<()> {
    let b = rec.base();
    if rec.cls() == Cls::Moji && (pen.style.is_some() || pen.width.is_some()) { return fail_with("E_CODEC_PEN", format!("{id}: text accepts color only")); }
    if rec.cls() == Cls::Ten && pen.style.is_some() && (pen.style == Some(100)) != (b.pen_style == 100) { return fail_with("E_CODEC_PEN", format!("{id}: point style 100")); }
    if rec.cls() == Cls::Solid && pen.color.is_some() && (pen.color == Some(10)) != (b.pen_color == 10) { return fail_with("E_CODEC_PEN", format!("{id}: solid color 10")); }
    if pen.width.is_some() && version < 351 { return fail_with("E_CODEC_PEN", format!("{id}: width needs version 351+")); }
    let b = rec.base_mut();
    if let Some(c) = pen.color { b.pen_color = c as u16; }
    if let Some(s) = pen.style { b.pen_style = s as u8; }
    if let Some(w) = pen.width { b.pen_width = Some(w as u16); }
    Ok(())
}

fn base(version: u32, layer: &str, color: Option<i64>, style: Option<i64>, width: Option<i64>) -> R<Base> {
    let (g, l) = parse_layer(layer)?;
    Ok(Base { group: 0, pen_style: style.unwrap_or(1) as u8, pen_color: color.unwrap_or(1) as u16, pen_width: if version < 351 { None } else { Some(width.unwrap_or(0) as u16) },
        layer: l, glayer: g, sflg: 0 })
}

/// A record from a normalized Patch v2 entity (model mm). `font`: the font of a new text (the drawing's most common one).
pub fn make(version: u32, h: &Header, entity: &NewEnt, id: &str, font: &str) -> R<Rec> {
    let rec = match entity {
        NewEnt::Line { layer, start, end, pen } => {
            let b = base(version, layer, pen.color, pen.style, pen.width)?;
            let s = scale_of(h, b.glayer)?;
            Rec::Sen(Sen { b, start: [start[0] / s, start[1] / s], end: [end[0] / s, end[1] / s] })
        }
        NewEnt::Point { layer, at, pen } => {
            if pen.style == Some(100) { return fail_with("E_CODEC_PEN", "point style 100"); }
            let b = base(version, layer, pen.color, pen.style, pen.width)?;
            let s = scale_of(h, b.glayer)?;
            Rec::Ten(Ten { b, at: [at[0] / s, at[1] / s], kariten: 0, symbol: None })
        }
        NewEnt::Arc { layer, center, radius, start_angle, sweep_angle, flatness, tilt, pen } => {
            let b = base(version, layer, pen.color, pen.style, pen.width)?;
            let s = scale_of(h, b.glayer)?;
            let mut e = Enko { b, center: [center[0] / s, center[1] / s], radius: radius / s, start: 0.0, sweep: 0.0, tilt: tilt.unwrap_or(0.0) * DEG, flatness: flatness.unwrap_or(1.0), full: 0 };
            arc_angles(&mut e, *start_angle, *sweep_angle);
            Rec::Enko(e)
        }
        NewEnt::Text { layer, at, text, height, width, spacing, angle, style, color } => {
            let mut b = base(version, layer, *color, None, None)?;
            let s = scale_of(h, b.glayer)?;
            let k = match style { Some(st) if *st >= 1 => Some((*st - 1) as usize), _ => None };
            let shu = match style { Some(st) => *st as u32, None => if height.is_some() || width.is_some() { 0 } else { h.u32("m_nMojiShu", 0) } };
            let pick = |given: Option<f64>, arr: &str, one: &str| given.unwrap_or_else(|| match k { Some(k) => h.f64(arr, k), None => h.f64(one, 0) });
            b.pen_color = color.map(|c| c as u32).unwrap_or_else(|| match k { Some(k) => h.u32("m_anMojiCol", k), None => h.u32("m_nMojiColor", 0) }) as u16;
            let mut m = Moji { b, start: [at[0] / s, at[1] / s], end: [0.0, 0.0], shu, size_x: pick(*width, "m_adMojiX", "m_dMojiSizeX"), size_y: pick(*height, "m_adMojiY", "m_dMojiSizeY"),
                kankaku: pick(*spacing, "m_adMojiD", "m_dMojiKankaku"), degrees: angle.unwrap_or(0.0), font: JStr::new(font), text: JStr::new(text.as_str()) };
            update_text_end(&mut m);
            Rec::Moji(m)
        }
        NewEnt::Solid { layer, points, pen } => {
            if pen.color == Some(10) { return fail_with("E_CODEC_PEN", "solid color 10"); }
            let b = base(version, layer, pen.color, pen.style, pen.width)?;
            let s = scale_of(h, b.glayer)?;
            Rec::Solid(Solid {
                b,
                p: [
                    [points[0][0] / s, points[0][1] / s],
                    [points[1][0] / s, points[1][1] / s],
                    [points[2][0] / s, points[2][1] / s],
                    [points[3][0] / s, points[3][1] / s],
                ],
                color: None,
            })
        }
    };
    check_finite(&rec, None, id)?;
    Ok(rec)
}

pub fn not_found(id: &str) -> Fail { Fail::with("E_CODEC_ENTITY", id) }
