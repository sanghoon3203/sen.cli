//! A view as SVG, with the recognised elements drawn over it and labelled by their refs ("wall:3", "room:2"), so a
//! person or a vision model can check the reading against the drawing and answer by ref.

use super::plan::Plan;
use super::prim::{Flat, Shape, B, P};
use super::view::View;
use std::fmt::Write;

fn esc(s: &str) -> String { s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;").replace('"', "&quot;") }

pub fn svg(flat: &Flat, v: &View, plan: Option<&Plan>, refs: bool, px: f64) -> String {
    let b: B = v.bbox;
    let pad = (b[2] - b[0]).max(b[3] - b[1]) * 0.02;
    let (x0, y1) = (b[0] - pad, b[3] + pad);
    let (w, h) = (b[2] - b[0] + 2.0 * pad, b[3] - b[1] + 2.0 * pad);
    let k = px / w.max(h);
    let q = |p: P| ((p[0] - x0) * k, (y1 - p[1]) * k);
    let mut s = String::new();
    let _ = write!(s, r##"<svg xmlns="http://www.w3.org/2000/svg" width="{:.0}" height="{:.0}" viewBox="0 0 {:.0} {:.0}"><rect width="100%" height="100%" fill="white"/><g stroke="#888" stroke-width="0.6" fill="none">"##, w * k, h * k, w * k, h * k);
    for &i in &v.prims {
        let p = &flat.prims[i];
        match &p.shape {
            Shape::Line { a, b } | Shape::Dim { a, b, .. } => { let (a, b) = (q(*a), q(*b)); let _ = write!(s, r#"<path d="M{:.1} {:.1}L{:.1} {:.1}"/>"#, a.0, a.1, b.0, b.1); }
            Shape::Arc { c, r, start, sweep, full } => {
                if *full { let c = q(*c); let _ = write!(s, r#"<circle cx="{:.1}" cy="{:.1}" r="{:.1}"/>"#, c.0, c.1, r * k); continue; }
                let n = ((sweep.abs() * 8.0).ceil() as usize).clamp(2, 64);
                let pts: Vec<String> = (0..=n).map(|j| { let t = start + sweep * j as f64 / n as f64; let p = q([c[0] + r * t.cos(), c[1] + r * t.sin()]); format!("{:.1} {:.1}", p.0, p.1) }).collect();
                let _ = write!(s, r#"<path d="M{}"/>"#, pts.join("L"));
            }
            Shape::Solid { p } => { let pts: Vec<String> = p.iter().map(|x| { let x = q(*x); format!("{:.1},{:.1}", x.0, x.1) }).collect(); let _ = write!(s, r##"<polygon points="{}" fill="#ccc"/>"##, pts.join(" ")); }
            Shape::Text { at, text, h, .. } => { let a = q(*at); let _ = write!(s, r##"<text x="{:.1}" y="{:.1}" font-size="{:.1}" fill="#666" stroke="none">{}</text>"##, a.0, a.1, (h * k).max(4.0), esc(text)); }
            Shape::Point { .. } => {}
        }
    }
    s.push_str("</g>");
    if let Some(pl) = plan {
        s.push_str(r##"<g fill="none" stroke-width="2">"##);
        for (i, r) in pl.rooms.iter().enumerate() {
            let pts: Vec<String> = r.polygon.iter().map(|x| { let x = q(*x); format!("{:.1},{:.1}", x.0, x.1) }).collect();
            let _ = write!(s, r##"<polygon points="{}" fill="#2a2" fill-opacity="0.12" stroke="#2a2" stroke-width="1"/>"##, pts.join(" "));
            if refs { let c = q([(r.bbox[0] + r.bbox[2]) / 2.0, (r.bbox[1] + r.bbox[3]) / 2.0]); let _ = write!(s, r##"<text x="{:.1}" y="{:.1}" font-size="11" fill="#060" stroke="none">room:{}</text>"##, c.0, c.1 + 14.0, i + 1); }
        }
        for (i, w) in pl.walls.iter().enumerate() {
            let (a, b) = (q(w.a), q(w.b));
            let _ = write!(s, r##"<path d="M{:.1} {:.1}L{:.1} {:.1}" stroke="{}" stroke-width="{:.1}" stroke-opacity="0.45"/>"##, a.0, a.1, b.0, b.1, if w.exterior == Some(true) { "#15c" } else { "#59f" }, (w.thickness * k).max(2.0));
            if refs { let _ = write!(s, r##"<text x="{:.1}" y="{:.1}" font-size="9" fill="#15c" stroke="none">wall:{}</text>"##, (a.0 + b.0) / 2.0, (a.1 + b.1) / 2.0, i + 1); }
        }
        for (i, o) in pl.openings.iter().enumerate() {
            let c = q(o.at);
            let col = match o.kind { "door" => "#d22", "window" => "#e80", "sliding-door" => "#a2a", _ => "#555" };
            let _ = write!(s, r##"<circle cx="{:.1}" cy="{:.1}" r="{:.1}" stroke="{}"/>"##, c.0, c.1, (o.width * k / 2.0).max(3.0), col);
            if refs { let _ = write!(s, r##"<text x="{:.1}" y="{:.1}" font-size="9" fill="{}" stroke="none">opening:{} {}</text>"##, c.0 + 3.0, c.1 - 3.0, col, i + 1, o.kind); }
        }
        for (i, g) in pl.grid.iter().enumerate() {
            let (a, b) = (q(g.a), q(g.b));
            let _ = write!(s, r##"<path d="M{:.1} {:.1}L{:.1} {:.1}" stroke="#c0c" stroke-width="1" stroke-dasharray="6 3"/>"##, a.0, a.1, b.0, b.1);
            if refs { let _ = write!(s, r##"<text x="{:.1}" y="{:.1}" font-size="9" fill="#c0c" stroke="none">grid:{}</text>"##, a.0 + 2.0, a.1 - 2.0, i + 1); }
        }
        s.push_str("</g>");
    }
    s.push_str("</svg>");
    s
}
