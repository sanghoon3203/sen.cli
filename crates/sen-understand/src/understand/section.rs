//! The heights of a section or elevation: its level lines (設計GL, 1FL, 2FL, 軒高, 最高の高さ, ceiling heights) and the
//! roof pitches, each tied to the line it labels, with the stated height checked against where the line is drawn.

use super::prim::{Flat, Shape, P};
use super::view::View;

pub struct Level { pub name: String, pub stated: Option<f64>, pub measured: Option<f64>, pub y: f64, pub text: usize, pub line: Option<usize>, x0: f64, x1: f64 }
pub struct Pitch { pub text: String, pub rise_per_10: f64, pub at: P, pub prim: usize }
pub struct CeilingNote { pub story: Option<String>, pub ch_mm: f64, pub text: String, pub prim: usize }
pub struct Section { pub levels: Vec<Level>, pub pitches: Vec<Pitch>, pub ceiling_heights: Vec<CeilingNote>, pub gl: Option<f64>, pub mismatch: Vec<usize> }

/// Extract ceiling height annotations such as `"CH=2,400"`, `"1F CH2400"`, `"天井高=2,500"`.
pub fn extract_ch_notes(flat: &Flat, prims: &[usize]) -> Vec<CeilingNote> {
    let mut notes = Vec::new();
    for &i in prims {
        let Shape::Text { text, .. } = &flat.prims[i].shape else { continue };
        let compact: String = text.chars().filter(|c| !c.is_whitespace()).collect();
        let story = if compact.contains("1F") || compact.contains("1階") {
            Some("1F".to_owned())
        } else if compact.contains("2F") || compact.contains("2階") {
            Some("2F".to_owned())
        } else if compact.contains("3F") || compact.contains("3階") {
            Some("3F".to_owned())
        } else {
            None
        };
        let pos = compact.find("CH").map(|p| p + 2).or_else(|| compact.find("天井高").map(|p| p + "天井高".len()));
        let Some(p) = pos else { continue };
        let rest = compact[p..].trim_start_matches(|c| c == '=' || c == ':' || c == '：');
        let digits: String = rest
            .chars()
            .take_while(|c| c.is_ascii_digit() || *c == ',' || *c == '.')
            .filter(|c| *c != ',')
            .collect();
        if let Ok(val) = digits.parse::<f64>() {
            let mm = if (1.8..=5.0).contains(&val) { val * 1000.0 } else { val };
            if (1800.0..=5000.0).contains(&mm) {
                notes.push(CeilingNote {
                    story,
                    ch_mm: mm.round(),
                    text: text.clone(),
                    prim: i,
                });
            }
        }
    }
    notes
}

/// "GL+545" → 545, "GL-100" → -100, "GL±0" → 0 (millimetres above the design GL).
pub fn gl_value(t: &str) -> Option<f64> {
    let p = t.find("GL")?;
    let rest = t[p + 2..].trim_start();
    let (sign, rest) = match rest.chars().next()? { '+' => (1.0, &rest[1..]), '-' | '−' => (-1.0, &rest[rest.chars().next()?.len_utf8()..]), '±' => return Some(0.0), _ => return None };
    let num: String = rest.chars().take_while(|c| c.is_ascii_digit() || *c == ',' || *c == '.').filter(|c| *c != ',').collect();
    num.parse::<f64>().ok().map(|v| sign * v)
}

/// The name a level text gives its line: "1FL", "2FL", "設計GL", "軒高", "最高の高さ", "GL", "CH".
fn level_name(t: &str) -> Option<String> {
    let t = t.replace(' ', "");
    for k in ["設計GL", "最高の高さ", "最高高さ", "軒高", "基礎天端", "棟高"] { if t.contains(k) { return Some(k.to_owned()); } }
    if let Some(p) = t.find("FL") {
        let head: String = t[..p].chars().rev().take_while(|c| c.is_ascii_digit()).collect::<Vec<_>>().into_iter().rev().collect();
        if !head.is_empty() { return Some(format!("{}FL", head)); }
        if t.starts_with("FL") { return Some("FL".into()); }
    }
    if t.starts_with("CH") { return Some("CH".into()); }
    if t.starts_with("GL") || t.contains("GL+") || t.contains("GL±") { return Some("GL".into()); }
    None
}

/// "4/10", "4寸", "3.5寸勾配": rise per 10 of run.
fn pitch_of(t: &str) -> Option<f64> {
    if let Some(p) = t.find("/10") {
        let head: String = t[..p].chars().rev().take_while(|c| c.is_ascii_digit() || *c == '.').collect::<Vec<_>>().into_iter().rev().collect();
        return head.parse::<f64>().ok().filter(|v| *v > 0.0 && *v <= 20.0);
    }
    if let Some(p) = t.find('寸') {
        let head: String = t[..p].chars().rev().take_while(|c| c.is_ascii_digit() || *c == '.').collect::<Vec<_>>().into_iter().rev().collect();
        if t.contains("勾配") || t.len() <= 12 { return head.parse::<f64>().ok().filter(|v| *v > 0.0 && *v <= 20.0); }
    }
    None
}

pub fn section(flat: &Flat, v: &View) -> Section {
    // horizontal lines long enough to be a level line
    let horiz: Vec<(usize, f64, f64, f64)> = v.prims.iter().filter_map(|&i| match &flat.prims[i].shape {
        Shape::Line { a, b } if (a[1] - b[1]).abs() < 1.0 && (a[0] - b[0]).abs() >= 900.0 => Some((i, (a[1] + b[1]) / 2.0, a[0].min(b[0]), a[0].max(b[0]))),
        _ => None,
    }).collect();
    let mut levels: Vec<Level> = Vec::new();
    let mut pitches = Vec::new();
    for &i in &v.prims {
        let Shape::Text { at, end, text, h } = &flat.prims[i].shape else { continue };
        if text.chars().count() > 30 { continue; }
        if let Some(r) = pitch_of(text) { pitches.push(Pitch { text: text.clone(), rise_per_10: r, at: *at, prim: i }); continue; }
        let Some(name) = level_name(text) else { continue };
        if name == "CH" { continue; }
        // the labelled line: the nearest horizontal line just under the text (or through it), reaching under its start
        let (x0, x1) = (at[0].min(end[0]), at[0].max(end[0]));
        let line = horiz.iter().filter(|(_, y, la, lb)| *y <= at[1] + h * 0.6 && *y >= at[1] - h * 2.5 && *la <= x1 + h * 6.0 && *lb >= x0 - h * 6.0)
            .min_by(|a, b| (at[1] - a.1).abs().partial_cmp(&(at[1] - b.1).abs()).unwrap());
        let y = line.map_or(at[1], |l| l.1);
        let (lx0, lx1) = line.map_or((x0, x1), |l| (l.2, l.3));
        levels.push(Level { name, stated: gl_value(text), measured: None, y, text: i, line: line.map(|l| l.0), x0: lx0, x1: lx1 });
    }
    // the design GL: a line named 設計GL, else one stated as GL±0
    // A sheet can hold two sections side by side, each with its own GL: a level is measured from the GL line nearest to it
    // across the sheet.
    let mut gls: Vec<(f64, f64, f64)> = levels.iter().filter(|l| l.name == "設計GL" && l.line.is_some()).map(|l| (l.y, l.x0, l.x1)).collect();
    if gls.is_empty() { gls = levels.iter().filter(|l| l.stated == Some(0.0) && l.line.is_some()).map(|l| (l.y, l.x0, l.x1)).collect(); }
    let gap = |a0: f64, a1: f64, b0: f64, b1: f64| (a0 - b1).max(b0 - a1).max(0.0);
    for l in levels.iter_mut() {
        if l.line.is_none() { continue; }
        if let Some(g) = gls.iter().min_by(|a, b| gap(l.x0, l.x1, a.1, a.2).partial_cmp(&gap(l.x0, l.x1, b.1, b.2)).unwrap().then((l.y - a.0).abs().partial_cmp(&(l.y - b.0).abs()).unwrap())) {
            l.measured = Some(l.y - g.0);
        }
    }
    let gl = gls.first().map(|g| g.0);
    // drawn to a quarter of a paper millimetre: closer than that is the same height
    let tol = (v.scale * 0.25).max(10.0);
    levels.sort_by(|a, b| a.y.partial_cmp(&b.y).unwrap());
    // the same level labelled twice (left and right of the section) is one
    let mut out: Vec<Level> = Vec::new();
    for l in levels { if !out.iter().any(|o| o.name == l.name && (o.y - l.y).abs() < 5.0) { out.push(l); } }
    let mismatch = out.iter().enumerate().filter(|(_, l)| matches!((l.stated, l.measured), (Some(s), Some(m)) if (s - m).abs() > tol)).map(|(k, _)| k).collect();
    let ceiling_heights = extract_ch_notes(flat, &v.prims);
    Section { levels: out, pitches, ceiling_heights, gl, mismatch }
}
