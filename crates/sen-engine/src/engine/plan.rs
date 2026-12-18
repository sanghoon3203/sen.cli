//! L1/L2 of one transaction (engine/chain-plan.mjs planStep, engine/plan.mjs planNativeOps, engine/verify-core.mjs verifyRewrite):
//! the ops are planned again over the entities they name, by a second implementation that works on the JwwHelper DLL's view of
//! a record (signed widths, NaN as null), and the engine's staged records must match that plan.

use super::ops::DEFAULT_FONT;
use sen_codec::archive::decode_cp932;
use sen_codec::header::Header;
use sen_codec::record::{Cls, Rec};
use sen_core::error::{fail_with, Fail, R};
use crate::patch::{ModSet, NewEnt, Op, Pen};
use std::collections::HashMap;

const LIMIT: f64 = 1e9;
fn rad(d: f64) -> f64 { d * std::f64::consts::PI / 180.0 }
fn snap(v: f64) -> f64 { if v.abs() < 1e-12 { 0.0 } else { v } }

// ---- the DLL reader's view of a record (codecDocument / convertEntity) ------------------------------------------------------

#[derive(Clone, Debug, PartialEq)]
pub enum PV { Num(f64), Null, Str(String) }
impl PV {
    pub fn num(&self) -> f64 { match self { PV::Num(n) => *n, _ => 0.0 } }   // JS arithmetic on null is 0
    fn json(&self) -> String { match self { PV::Num(n) => sen_core::json::js_number(*n), PV::Null => "null".into(), PV::Str(s) => { let mut o = String::new(); sen_core::json::quote(s, &mut o); o } } }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Props(pub Vec<(&'static str, PV)>);
impl Props {
    pub fn get(&self, k: &str) -> Option<&PV> { self.0.iter().find(|(n, _)| *n == k).map(|x| &x.1) }
    pub fn n(&self, k: &str) -> f64 { self.get(k).map(PV::num).unwrap_or(0.0) }
    pub fn s(&self, k: &str) -> &str { match self.get(k) { Some(PV::Str(s)) => s, _ => "" } }
    pub fn set(&mut self, k: &'static str, v: PV) { match self.0.iter_mut().find(|(n, _)| *n == k) { Some(x) => x.1 = v, None => self.0.push((k, v)) } }
    pub fn setn(&mut self, k: &'static str, v: f64) { self.set(k, PV::Num(v)); }
    pub fn has(&self, k: &str) -> bool { self.0.iter().any(|(n, _)| *n == k) }
}

const I16: &[&str] = &["m_sFlg", "m_nGLayer", "m_nLayer", "m_nPenWidth", "m_nPenColor", "m_bSxfMode"];
const I32: &[&str] = &["m_lGroup", "m_nMojiShu", "m_bZenEnFlg", "m_bKariten", "m_nCode", "m_Color", "m_nNumber"];

fn conv(name: &'static str, v: f64) -> PV {
    if !v.is_finite() { return PV::Null; }
    if I16.contains(&name) { return PV::Num((v as i64) as i16 as f64); }
    if I32.contains(&name) { return PV::Num((v as i64) as i32 as f64); }
    PV::Num(if v == 0.0 { 0.0 } else { v })
}

/// convertEntity: the props the DLL reader reports, in record field order.
pub fn dll_props(rec: &Rec) -> Props {
    let mut p = Vec::with_capacity(24);
    let b = rec.base();
    let num = |p: &mut Vec<(&'static str, PV)>, k: &'static str, v: f64| p.push((k, conv(k, v)));
    num(&mut p, "m_lGroup", b.group as f64); num(&mut p, "m_nPenStyle", b.pen_style as f64); num(&mut p, "m_nPenColor", b.pen_color as f64);
    match (rec, b.pen_width) {
        (Rec::Sunpou(_), w) => num(&mut p, "m_nPenWidth", w.unwrap_or(0) as f64),   // undefined -> 0 for the listed names
        (_, Some(w)) => num(&mut p, "m_nPenWidth", w as f64),
        _ => {}
    }
    num(&mut p, "m_nLayer", b.layer as f64); num(&mut p, "m_nGLayer", b.glayer as f64); num(&mut p, "m_sFlg", b.sflg as f64);
    match rec {
        Rec::Sen(s) => for (k, v) in [("m_start_x", s.start[0]), ("m_start_y", s.start[1]), ("m_end_x", s.end[0]), ("m_end_y", s.end[1])] { num(&mut p, k, v) },
        Rec::Enko(e) => for (k, v) in [("m_start_x", e.center[0]), ("m_start_y", e.center[1]), ("m_dHankei", e.radius), ("m_radKaishiKaku", e.start), ("m_radEnkoKaku", e.sweep),
            ("m_radKatamukiKaku", e.tilt), ("m_dHenpeiRitsu", e.flatness), ("m_bZenEnFlg", e.full as f64)] { num(&mut p, k, v) },
        Rec::Ten(t) => {
            for (k, v) in [("m_start_x", t.at[0]), ("m_start_y", t.at[1]), ("m_bKariten", t.kariten as f64)] { num(&mut p, k, v) }
            if let Some((c, r, s)) = t.symbol { if b.pen_style == 100 { num(&mut p, "m_nCode", c as f64); num(&mut p, "m_radKaitenKaku", r); num(&mut p, "m_dBairitsu", s); } }
        }
        Rec::Moji(m) => {
            for (k, v) in [("m_start_x", m.start[0]), ("m_start_y", m.start[1]), ("m_end_x", m.end[0]), ("m_end_y", m.end[1]), ("m_nMojiShu", m.shu as f64), ("m_dSizeX", m.size_x),
                ("m_dSizeY", m.size_y), ("m_dKankaku", m.kankaku), ("m_degKakudo", m.degrees)] { num(&mut p, k, v) }
            p.push(("m_strFontName", PV::Str(m.font.text.clone()))); p.push(("m_string", PV::Str(m.text.text.clone())));
        }
        Rec::Sunpou(s) => num(&mut p, "m_bSxfMode", s.sxf.as_ref().map(|x| x.mode as f64).unwrap_or(0.0)),
        Rec::Solid(s) => {
            for (k, v) in [("m_start_x", s.p[0][0]), ("m_start_y", s.p[0][1]), ("m_end_x", s.p[1][0]), ("m_end_y", s.p[1][1]), ("m_DPoint2_x", s.p[2][0]), ("m_DPoint2_y", s.p[2][1]),
                ("m_DPoint3_x", s.p[3][0]), ("m_DPoint3_y", s.p[3][1])] { num(&mut p, k, v) }
            if let (Some(c), 10) = (s.color, b.pen_color) { num(&mut p, "m_Color", c as f64); }
        }
        Rec::Block(k) => for (n, v) in [("m_DPKijunTen_x", k.at[0]), ("m_DPKijunTen_y", k.at[1]), ("m_dBairitsuX", k.scale_x), ("m_dBairitsuY", k.scale_y), ("m_radKaitenKaku", k.rotation),
            ("m_nNumber", k.number as f64)] { num(&mut p, n, v) },
        Rec::List(l) => { num(&mut p, "m_nNumber", l.number as f64); num(&mut p, "m_bReffered", l.reffered as f64); num(&mut p, "m_time", l.time as f64); p.push(("m_strName", PV::Str(l.name.text.clone()))); }
    }
    Props(p)
}

// ---- CP932 representability (the native writer re-encodes strings as ANSI) -----------------------------------------------------

fn cp932_chars() -> &'static std::collections::HashSet<char> {
    static SET: std::sync::OnceLock<std::collections::HashSet<char>> = std::sync::OnceLock::new();
    SET.get_or_init(|| {
        let mut set: std::collections::HashSet<char> = ['\t', '\n', '\r'].into_iter().collect();
        for b in 0x20u8..=0x7e { set.insert(b as char); }
        let strict = |b: &[u8]| encoding_rs::SHIFT_JIS.decode_without_bom_handling_and_without_replacement(b).map(|c| c.into_owned());
        for b in 0xa1u8..=0xdf { if let Some(s) = strict(&[b]) { set.extend(s.chars()); } }
        for lead in 0x81u8..=0xfc {
            if lead > 0x9f && lead < 0xe0 { continue; }
            for trail in 0x40u8..=0xfc {
                if trail == 0x7f { continue; }
                if let Some(s) = strict(&[lead, trail]) { let mut it = s.chars(); if let (Some(c), None) = (it.next(), it.next()) { set.insert(c); } }
            }
        }
        let _ = decode_cp932;
        set
    })
}
fn check_text(text: &str, at: &str) -> R<()> {
    if text.contains('\n') { return fail_with("E_JWW_TEXT_MULTILINE", format!("{at}: one JwwMoji holds one line")); }
    let set = cp932_chars();
    let mut bad: Vec<String> = Vec::new();
    for ch in text.chars() {
        if !set.contains(&ch) { let u = format!("U+{:04X}", ch as u32); if !bad.contains(&u) { bad.push(u); } }
    }
    bad.truncate(5);
    if !bad.is_empty() { return fail_with("E_JWW_TEXT_CHAR", format!("{at}: {} is not representable in CP932 (the native writer would corrupt it)", bad.join(","))); }
    Ok(())
}

/// Jw_cad text extent: half-width chars are sizeX/2 and get half the spacing; `uniform` = full spacing everywhere.
pub fn text_width(s: &str, size_x: f64, kankaku: f64, uniform: bool) -> f64 {
    let chars: Vec<char> = s.chars().collect();
    let (mut width, mut gaps) = (0.0, 0.0);
    for (i, ch) in chars.iter().enumerate() {
        let c = *ch as u32;
        let half = c < 0x80 || (0xff61..=0xff9f).contains(&c);
        width += if half { size_x / 2.0 } else { size_x };
        if i + 1 < chars.len() { gaps += if half && !uniform { 0.5 } else { 1.0 }; }
    }
    width + kankaku * gaps
}

// ---- planning ----------------------------------------------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub struct Item { pub id: Option<String>, pub temp: Option<String>, pub index: Option<usize>, pub ty: &'static str, pub before: Option<Props>, pub props: Props, pub end_approx: bool, pub added: bool, pub deleted: bool }

#[derive(Clone, Debug)]
pub struct Expected { pub from: Option<String>, pub ty: &'static str, pub props: Props, pub touched: bool, pub end_approx: bool }

fn finite(v: f64, what: &str) -> R<f64> { if !v.is_finite() || v.abs() > LIMIT { fail_with("E_JWW_VALUE", what) } else { Ok(v) } }
fn lid(p: &Props) -> String { format!("{:X}:{:X}", p.n("m_nGLayer") as i64, p.n("m_nLayer") as i64) }
fn arc_fields(p: &mut Props, start_deg: f64, sweep_deg: f64) {
    let norm = |d: f64| ((d % 360.0) + 360.0) % 360.0;
    if sweep_deg.abs() >= 360.0 { p.setn("m_bZenEnFlg", 1.0); p.setn("m_radKaishiKaku", rad(norm(start_deg))); p.setn("m_radEnkoKaku", rad(360.0)); return; }
    p.setn("m_bZenEnFlg", 0.0);
    if sweep_deg > 0.0 { p.setn("m_radKaishiKaku", rad(norm(start_deg))); p.setn("m_radEnkoKaku", rad(sweep_deg)); }
    else { p.setn("m_radKaishiKaku", rad(norm(start_deg + sweep_deg))); p.setn("m_radEnkoKaku", rad(-sweep_deg)); }
}
fn set_text_end(p: &mut Props) {
    let width = text_width(p.s("m_string"), p.n("m_dSizeX"), p.n("m_dKankaku"), false);
    let a = rad(p.n("m_degKakudo"));
    let (sx, sy) = (p.n("m_start_x"), p.n("m_start_y"));
    p.setn("m_end_x", sx + width * snap(sen_core::jsmath::cos(a))); p.setn("m_end_y", sy + width * snap(sen_core::jsmath::sin(a)));
}
fn pen_of(pen: &Pen) -> R<(f64, f64, f64)> {
    if pen.style == Some(100) { return fail_with("E_JWW_PEN_STYLE", "style 100 is the symbol-point style and needs symbol fields"); }
    if matches!(pen.width, Some(w) if w > 32767) { return fail_with("E_JWW_VALUE", "pen.width exceeds Int16"); }
    Ok((pen.color.unwrap_or(1) as f64, pen.style.unwrap_or(1) as f64, pen.width.unwrap_or(0) as f64))
}
fn base(layer: &str, pen: &Pen) -> R<Props> {
    let g = i64::from_str_radix(&layer[..1], 16).unwrap_or(0) as f64;
    let l = i64::from_str_radix(&layer[2..], 16).unwrap_or(0) as f64;
    let (c, s, w) = pen_of(pen)?;
    Ok(Props(vec![("m_lGroup", PV::Num(0.0)), ("m_sFlg", PV::Num(0.0)), ("m_nGLayer", PV::Num(g)), ("m_nLayer", PV::Num(l)), ("m_nPenColor", PV::Num(c)), ("m_nPenStyle", PV::Num(s)), ("m_nPenWidth", PV::Num(w))]))
}

pub struct Planner<'a> {
    pub header: &'a Header,
    pub scales: [f64; 16],
    pub next: u64,
    pub has: &'a dyn Fn(&str) -> bool,
}

pub struct Plan { pub expected: Vec<Expected>, pub entity_ids: Vec<Option<String>>, pub next: u64 }

impl Planner<'_> {
    fn scale_of(&self, id: &str) -> R<f64> {
        let g = id.split(':').next().and_then(|g| usize::from_str_radix(g, 16).ok()).filter(|g| *g < 16);
        let s = g.map(|g| self.scales[g]).unwrap_or(f64::NAN);
        if !s.is_finite() || s <= 0.0 { return fail_with("E_JWW_SCALE", id); }
        Ok(s)
    }
    fn build(&self, e: &NewEnt, font: &str) -> R<(&'static str, Props, bool)> {
        let layer = e.layer();
        let scale = self.scale_of(layer)?;
        let xy = |p: &[f64; 2], what: &str| -> R<[f64; 2]> { Ok([finite(p[0] / scale, what)?, finite(p[1] / scale, what)?]) };
        match e {
            NewEnt::Line { start, end, pen, .. } => {
                let (s, t) = (xy(start, "line.start")?, xy(end, "line.end")?);
                let mut p = base(layer, pen)?;
                p.setn("m_start_x", s[0]); p.setn("m_start_y", s[1]); p.setn("m_end_x", t[0]); p.setn("m_end_y", t[1]);
                Ok(("JwwSen", p, false))
            }
            NewEnt::Point { at, pen, .. } => {
                let a = xy(at, "point.at")?;
                let mut p = base(layer, pen)?;
                p.setn("m_bKariten", 0.0); p.setn("m_start_x", a[0]); p.setn("m_start_y", a[1]);
                Ok(("JwwTen", p, false))
            }
            NewEnt::Arc { center, radius, start_angle, sweep_angle, flatness, tilt, pen, .. } => {
                let c = xy(center, "arc.center")?;
                let mut p = base(layer, pen)?;
                p.setn("m_start_x", c[0]); p.setn("m_start_y", c[1]); p.setn("m_dHankei", finite(radius / scale, "arc.radius")?);
                arc_fields(&mut p, *start_angle, *sweep_angle);
                p.setn("m_dHenpeiRitsu", flatness.unwrap_or(1.0)); p.setn("m_radKatamukiKaku", rad(tilt.unwrap_or(0.0)));
                Ok(("JwwEnko", p, false))
            }
            NewEnt::Text { at, text, height, width, spacing, angle, style, color, .. } => {
                check_text(text, "text")?;
                let h = self.header;
                let a = xy(at, "text.at")?;
                if let Some(st) = style { if *st < 1 || *st > 10 { return fail_with("E_JWW_VALUE", format!("text.style {st}")); } }
                let (shu, sx, sy, kk, col) = match style {
                    None => (h.u32("m_nMojiShu", 0) as f64, h.f64("m_dMojiSizeX", 0), h.f64("m_dMojiSizeY", 0), h.f64("m_dMojiKankaku", 0), h.u32("m_nMojiColor", 0) as f64),
                    Some(st) => { let k = (*st - 1) as usize; (*st as f64, h.f64("m_adMojiX", k), h.f64("m_adMojiY", k), h.f64("m_adMojiD", k), h.u32("m_anMojiCol", k) as f64) }
                };
                let sized = height.is_some() || width.is_some();
                let mut p = base(layer, &Pen { color: Some(color.map(|c| c as f64).unwrap_or(col) as i64), style: Some(1), width: None })?;
                p.set("m_string", PV::Str(text.clone())); p.set("m_strFontName", PV::Str(font.to_owned())); p.setn("m_degKakudo", angle.unwrap_or(0.0));
                p.setn("m_dKankaku", spacing.unwrap_or(kk)); p.setn("m_dSizeY", height.unwrap_or(sy)); p.setn("m_dSizeX", width.unwrap_or(sx));
                p.setn("m_nMojiShu", if sized { 0.0 } else { shu }); p.setn("m_start_x", a[0]); p.setn("m_start_y", a[1]);
                set_text_end(&mut p);
                Ok(("JwwMoji", p, true))
            }
            NewEnt::Solid { points, pen, .. } => {
                if pen.color == Some(10) { return fail_with("E_JWW_PEN_COLOR", "solid color 10"); }
                let mut p = base(layer, pen)?;
                let pts = [
                    xy(&points[0], "solid.points")?,
                    xy(&points[1], "solid.points")?,
                    xy(&points[2], "solid.points")?,
                    xy(&points[3], "solid.points")?,
                ];
                p.setn("m_start_x", pts[0][0]); p.setn("m_start_y", pts[0][1]);
                p.setn("m_end_x", pts[1][0]); p.setn("m_end_y", pts[1][1]);
                p.setn("m_DPoint2_x", pts[2][0]); p.setn("m_DPoint2_y", pts[2][1]);
                p.setn("m_DPoint3_x", pts[3][0]); p.setn("m_DPoint3_y", pts[3][1]);
                Ok(("JwwSolid", p, false))
            }
        }
    }

    fn unsupported<T>(item: &Item, what: &str) -> R<T> {
        let name = item.id.clone().or(item.temp.clone()).unwrap_or_default();
        fail_with("E_JWW_UNSUPPORTED_ENTITY", format!("{name}:{} cannot {what}{}", item.ty, if item.ty == "JwwSunpou" { " (dimension auxiliary geometry is not exposed by the native wrapper)" } else { "" }))
    }

    fn mv(&self, item: &mut Item, dx: f64, dy: f64) -> R<()> {
        let scale = self.scale_of(&lid(&item.props))?;
        let (fx, fy) = (finite(dx / scale, "dx")?, finite(dy / scale, "dy")?);
        let p = &mut item.props;
        let pairs: &[&str] = match item.ty { "JwwSen" | "JwwMoji" => &["start", "end"], "JwwTen" | "JwwEnko" => &["start"], _ => &[] };
        if !pairs.is_empty() {
            for k in pairs {
                let (kx, ky): (&'static str, &'static str) = if *k == "start" { ("m_start_x", "m_start_y") } else { ("m_end_x", "m_end_y") };
                let x = finite(p.n(kx) + fx, "x")?; p.setn(kx, x);
                let y = finite(p.n(ky) + fy, "y")?; p.setn(ky, y);
            }
        } else if item.ty == "JwwSolid" {
            for (kx, ky) in [("m_start_x", "m_start_y"), ("m_end_x", "m_end_y"), ("m_DPoint2_x", "m_DPoint2_y"), ("m_DPoint3_x", "m_DPoint3_y")] {
                let (x, y) = (p.n(kx) + fx, p.n(ky) + fy); p.setn(kx, x); p.setn(ky, y);
            }
        } else if item.ty == "JwwBlock" {
            let (x, y) = (p.n("m_DPKijunTen_x") + fx, p.n("m_DPKijunTen_y") + fy); p.setn("m_DPKijunTen_x", x); p.setn("m_DPKijunTen_y", y);
        } else { return Self::unsupported(item, "translate"); }
        if item.props.0.iter().any(|(_, v)| matches!(v, PV::Num(n) if !n.is_finite())) {
            return fail_with("E_JWW_VALUE", format!("{} translate", item.id.clone().or(item.temp.clone()).unwrap_or_default()));
        }
        Ok(())
    }

    fn modify(&self, item: &mut Item, set: &ModSet) -> R<()> {
        let scale = self.scale_of(&lid(&item.props))?;
        let allowed: &[&str] = match item.ty { "JwwSen" => &["start", "end"], "JwwMoji" => &["at", "text", "height", "width", "angle"], "JwwEnko" => &["center", "radius", "startAngle", "sweepAngle"], "JwwTen" => &["at"], _ => return Self::unsupported(item, "modify") };
        let name = item.id.clone().or(item.temp.clone()).unwrap_or_default();
        for k in &set.keys { if !allowed.contains(k) { return fail_with("E_JWW_MODIFY_FIELD", format!("{name}.{k} is not valid for {}", item.ty)); } }
        let p = &mut item.props;
        let put = |p: &mut Props, kx: &'static str, ky: &'static str, pt: &[f64; 2], what: &str| -> R<()> { p.setn(kx, finite(pt[0] / scale, what)?); p.setn(ky, finite(pt[1] / scale, what)?); Ok(()) };
        match item.ty {
            "JwwSen" => {
                if let Some(s) = &set.start { put(p, "m_start_x", "m_start_y", s, "start")?; }
                if let Some(e) = &set.end { put(p, "m_end_x", "m_end_y", e, "end")?; }
                if p.get("m_start_x") == p.get("m_end_x") && p.get("m_start_y") == p.get("m_end_y") { return fail_with("E_JWW_VALUE", "modify makes a zero-length line"); }
            }
            "JwwTen" => { let a = set.at.ok_or_else(|| Fail::new("E_JWW_VALUE"))?; put(p, "m_start_x", "m_start_y", &a, "start")?; }
            "JwwEnko" => {
                if let Some(c) = &set.center { put(p, "m_start_x", "m_start_y", c, "start")?; }
                if let Some(r) = set.radius { p.setn("m_dHankei", finite(r / scale, "radius")?); }
                if let Some(sw) = set.sweep_angle { let st = set.start_angle.unwrap_or(p.n("m_radKaishiKaku") * 180.0 / std::f64::consts::PI); arc_fields(p, st, sw); }
                else if let Some(st) = set.start_angle { p.setn("m_radKaishiKaku", rad(((st % 360.0) + 360.0) % 360.0)); }
            }
            _ => {
                let shape = set.text.is_some() || set.width.is_some() || set.angle.is_some();
                if let Some(t) = &set.text { check_text(t, "set.text")?; p.set("m_string", PV::Str(t.clone())); }
                if let Some(v) = set.height { p.setn("m_dSizeY", finite(v, "height")?); }
                if let Some(v) = set.width { p.setn("m_dSizeX", finite(v, "width")?); }
                if let Some(v) = set.angle { p.setn("m_degKakudo", finite(v, "angle")?); }
                if let Some(a) = &set.at {
                    let (dx, dy) = (a[0] / scale - p.n("m_start_x"), a[1] / scale - p.n("m_start_y"));
                    put(p, "m_start_x", "m_start_y", a, "start")?;
                    let (ex, ey) = (p.n("m_end_x") + dx, p.n("m_end_y") + dy); p.setn("m_end_x", ex); p.setn("m_end_y", ey);
                }
                if set.height.is_some() || set.width.is_some() { let s = p.n("m_nMojiShu"); p.setn("m_nMojiShu", s - s % 10000.0); }
                if shape { set_text_end(p); item.end_approx = true; }
            }
        }
        Ok(())
    }

    fn set_layer(&self, item: &mut Item, layer: &str) -> R<()> {
        if item.ty == "JwwSunpou" { return Self::unsupported(item, "change layer"); }
        let from = self.scale_of(&lid(&item.props))?;
        let to = self.scale_of(layer)?;
        let g = i64::from_str_radix(&layer[..1], 16).unwrap_or(0) as f64;
        let l = i64::from_str_radix(&layer[2..], 16).unwrap_or(0) as f64;
        if from != to {
            if !matches!(item.ty, "JwwSen" | "JwwMoji" | "JwwTen" | "JwwEnko" | "JwwSolid") {
                let name = item.id.clone().or(item.temp.clone()).unwrap_or_default();
                return fail_with("E_JWW_SETLAYER_SCALE", format!("{name}:{} cannot move between groups of different scale ({} -> {})", item.ty, sen_core::json::js_number(from), sen_core::json::js_number(to)));
            }
            let f = from / to;
            let p = &mut item.props;
            if item.ty == "JwwMoji" {
                let (ex, ey) = (p.n("m_end_x") - p.n("m_start_x"), p.n("m_end_y") - p.n("m_start_y"));
                let (sx, sy) = (p.n("m_start_x") * f, p.n("m_start_y") * f);
                p.setn("m_start_x", sx); p.setn("m_start_y", sy); p.setn("m_end_x", sx + ex); p.setn("m_end_y", sy + ey);
            } else {
                for k in ["m_start_x", "m_start_y", "m_end_x", "m_end_y", "m_DPoint2_x", "m_DPoint2_y", "m_DPoint3_x", "m_DPoint3_y"] { if p.has(k) { let v = p.n(k) * f; p.setn(k, v); } }
                if item.ty == "JwwEnko" { let v = p.n("m_dHankei") * f; p.setn("m_dHankei", v); }
            }
        }
        item.props.setn("m_nGLayer", g); item.props.setn("m_nLayer", l);
        Ok(())
    }

    fn set_pen(&self, item: &mut Item, pen: &Pen) -> R<()> {
        if !matches!(item.ty, "JwwSen" | "JwwEnko" | "JwwTen" | "JwwMoji") { return Self::unsupported(item, "setPen"); }
        if item.ty == "JwwMoji" && (pen.style.is_some() || pen.width.is_some()) {
            return fail_with("E_JWW_PEN_UNSUPPORTED", format!("{}: text takes color only", item.id.clone().or(item.temp.clone()).unwrap_or_default()));
        }
        let (c, s, w) = pen_of(pen)?;
        if pen.color.is_some() { item.props.setn("m_nPenColor", c); }
        if pen.style.is_some() { item.props.setn("m_nPenStyle", s); }
        if pen.width.is_some() { item.props.setn("m_nPenWidth", w); }
        Ok(())
    }

    /// planNativeOps over `targets` (id, record) with `carriers` font carriers in front (planStep). Puts are not part of `run`.
    pub fn plan(&self, targets: &[(String, &Rec)], carrier_font: Option<&str>, ops: &[Op]) -> R<Plan> {
        let n_carriers = if carrier_font.is_some() { targets.len() + 1 } else { 0 };
        let mut items: Vec<Item> = Vec::with_capacity(n_carriers + targets.len());
        for k in 0..n_carriers {
            let p = Props(vec![("m_strFontName", PV::Str(carrier_font.unwrap().to_owned()))]);
            items.push(Item { id: Some(format!("\u{0}font{k}")), temp: None, index: Some(k), ty: "JwwMoji", before: Some(p.clone()), props: p, end_approx: false, added: false, deleted: false });
        }
        for (id, rec) in targets {
            let p = dll_props(rec);
            items.push(Item { id: Some(id.clone()), temp: None, index: Some(items.len()), ty: rec.cls().type_name(), before: Some(p.clone()), props: p, end_approx: false, added: false, deleted: false });
        }
        // font of new text: the most common among the planned entities (stable by first appearance), else the default
        let mut fonts: Vec<(String, usize)> = Vec::new();
        for it in &items {
            if it.ty != "JwwMoji" { continue; }
            let f = it.props.s("m_strFontName");
            if f.is_empty() { continue; }
            match fonts.iter_mut().find(|x| x.0 == f) { Some(x) => x.1 += 1, None => fonts.push((f.to_owned(), 1)) }
        }
        let font = fonts.iter().fold(None::<&(String, usize)>, |b, x| match b { Some(b) if b.1 >= x.1 => Some(b), _ => Some(x) }).map(|x| x.0.clone()).unwrap_or_else(|| DEFAULT_FONT.to_owned());
        let mut by_id: HashMap<String, usize> = items.iter().enumerate().map(|(i, it)| (it.id.clone().unwrap(), i)).collect();
        let mut temps: HashMap<String, usize> = HashMap::new();
        let mut adds: Vec<usize> = Vec::new();
        let mut next = self.next;
        for op in ops {
            let target = |id: &str, by_id: &HashMap<String, usize>, temps: &HashMap<String, usize>, items: &Vec<Item>| -> R<usize> {
                match temps.get(id).or_else(|| by_id.get(id)) { Some(&i) if !items[i].deleted => Ok(i), _ => fail_with("E_JWW_TARGET", id) }
            };
            match op {
                Op::Add { temp_id, entity } => {
                    let id = format!("e{next}");
                    if (self.has)(&id) || by_id.contains_key(&id) { return fail_with("E_IDS_ADD", format!("{id} already used")); }
                    next += 1;
                    let (ty, props, end_approx) = self.build(entity, &font)?;
                    items.push(Item { id: Some(id.clone()), temp: temp_id.clone(), index: None, ty, before: None, props, end_approx, added: true, deleted: false });
                    let i = items.len() - 1;
                    adds.push(i); by_id.insert(id, i);
                    if let Some(t) = temp_id { temps.insert(t.clone(), i); }
                }
                Op::Delete { ids } => for id in ids {
                    let i = target(id, &by_id, &temps, &items)?;
                    items[i].deleted = true;
                    if items[i].added { adds.retain(|&a| a != i); }
                },
                Op::Translate { ids, dx, dy } => for id in ids { let i = target(id, &by_id, &temps, &items)?; let mut it = items[i].clone(); self.mv(&mut it, *dx, *dy)?; items[i] = it; },
                Op::Modify { id, set } => { let i = target(id, &by_id, &temps, &items)?; let mut it = items[i].clone(); self.modify(&mut it, set)?; items[i] = it; }
                Op::SetLayer { ids, layer } => for id in ids { let i = target(id, &by_id, &temps, &items)?; let mut it = items[i].clone(); self.set_layer(&mut it, layer)?; items[i] = it; },
                Op::SetPen { ids, pen } => for id in ids { let i = target(id, &by_id, &temps, &items)?; let mut it = items[i].clone(); self.set_pen(&mut it, pen)?; items[i] = it; },
            }
        }
        let kept: Vec<usize> = (0..items.len()).filter(|&i| !items[i].added && !items[i].deleted).collect();
        let mut expected = Vec::new();
        let mut entity_ids = Vec::new();
        for &i in kept.iter().chain(adds.iter()) {
            let it = &items[i];
            let touched = it.added || it.before.as_ref().map(|b| it.props.0.iter().any(|(k, v)| b.get(k) != Some(v))).unwrap_or(true);
            expected.push(Expected { from: if it.added { None } else { it.id.clone() }, ty: it.ty, props: it.props.clone(), touched, end_approx: it.end_approx });
            entity_ids.push(it.id.clone());
        }
        expected.drain(..n_carriers);
        entity_ids.drain(..n_carriers);
        Ok(Plan { expected, entity_ids, next })
    }
}

// ---- verifyRewrite in codec mode, on the entities a transaction names ----------------------------------------------------------

fn close(a: &PV, b: &PV, tol: f64) -> bool {
    a == b || matches!((a, b), (PV::Num(x), PV::Num(y)) if (x - y).abs() <= tol * 1f64.max(y.abs()))
}
fn same_angle(a: &PV, b: &PV) -> bool {
    const TAU: f64 = 2.0 * std::f64::consts::PI;
    match (a, b) { (PV::Num(a), PV::Num(b)) => (((((a - b) % TAU) + TAU + 1e-9) % TAU) - 1e-9).abs() <= 1e-9, _ => false }
}
fn end_ok(g: &Props) -> bool {
    let (dx, dy) = (g.n("m_end_x") - g.n("m_start_x"), g.n("m_end_y") - g.n("m_start_y"));
    let a = rad(g.n("m_degKakudo"));
    let len = sen_core::jsmath::hypot(dx, dy);
    let (c, s) = (sen_core::jsmath::cos(a), sen_core::jsmath::sin(a));
    let along = dx * c + dy * s;
    let across = -dx * s + dy * c;
    let (s, x, k) = (g.s("m_string"), g.n("m_dSizeX"), g.n("m_dKankaku"));
    let (w1, w2) = (text_width(s, x, k, false), text_width(s, x, k, true));
    let (lo, hi) = (w1.min(w2), w1.max(w2));
    let tol = 1e-9 * 1f64.max(g.n("m_start_x").abs()).max(g.n("m_start_y").abs()).max(len);
    across.abs() <= tol && along >= lo - tol && along <= hi + tol
}

/// Problems of the staged entities `after` ([id, type, props] in plan order) against the plan (at most 12, JS wording).
pub fn verify_rewrite(expected: &[Expected], after: &[(String, &'static str, Props)]) -> Vec<String> {
    let mut problems = Vec::new();
    let mut add = |t: String| if problems.len() < 12 { problems.push(t) };
    if after.len() != expected.len() { add(format!("entity count {}, expected {}", after.len(), expected.len())); }
    for (i, item) in expected.iter().enumerate() {
        let Some((oid, ty, got)) = after.get(i) else { continue };
        let at = format!("{}{}", oid, item.from.as_ref().map(|f| format!("(was {f})")).unwrap_or_else(|| "(added)".into()));
        if *ty != item.ty { add(format!("{at} type {ty}, expected {}", item.ty)); continue; }
        let loose = item.touched;
        let mut names: Vec<&'static str> = item.props.0.iter().map(|x| x.0).collect();
        for (k, _) in &got.0 { if !names.contains(k) { names.push(k); } }
        for name in names {
            let (ga, gb) = (got.get(name), item.props.get(name));
            if ga.is_some() != gb.is_some() { add(format!("{at}.{name} present={}, expected {}", ga.is_some(), gb.is_some())); continue; }
            let (a, b) = (ga.unwrap(), gb.unwrap());
            if a == b { continue; }
            if loose && item.end_approx && (name == "m_end_x" || name == "m_end_y") { continue; }
            if loose && close(a, b, 1e-12) { continue; }
            if loose && item.ty == "JwwEnko" && name == "m_radKaishiKaku" && same_angle(a, b) { continue; }
            add(format!("{at}.{name} = {}, expected {}", a.json(), b.json()));
        }
        if loose && item.end_approx && !end_ok(got) {
            add(format!("{at} text end ({}, {}) is not on the baseline with a Jw_cad-like length", got.get("m_end_x").map(PV::json).unwrap_or_default(), got.get("m_end_y").map(PV::json).unwrap_or_default()));
        }
    }
    problems
}

pub fn cls_type(c: Cls) -> &'static str { c.type_name() }
