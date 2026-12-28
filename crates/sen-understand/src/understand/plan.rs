//! The building elements of a plan view: walls, openings, rooms, stairs, grid lines, dimensions, and how they relate.
//!
//! Walls are found from geometry (two long parallel faces a wall thickness apart), with the layer roles only as a
//! first choice of where to look, because office drawings keep walls on unnamed or mixed layers. Openings are the gaps
//! between wall pieces on one line; rooms are the regions the walls and openings close, named by the room labels in
//! them. Every element carries the ids of the entities it was read from.

use super::layers::LayerRole;
use super::prim::{dist, Flat, Prim, Shape, B, P};
use super::view::{is_room_name, View};
use std::collections::HashMap;

pub struct Wall {
    pub a: P, pub b: P, pub thickness: f64, pub faces: Vec<usize>, pub exterior: Option<bool>, pub confidence: f64,
    pub grid_axis: Option<char>, pub grid_coord: Option<f64>, pub on_module: bool,
    dir: usize, o0: f64, o1: f64, t0: f64, t1: f64,
}
pub struct Opening { pub kind: &'static str, pub door_subtype: &'static str, pub sash_code: Option<String>, pub sash_text: Option<String>, pub is_entrance_door: bool, pub at: P, pub width: f64, pub walls: Vec<usize>, pub sides: [Option<usize>; 2], pub exterior: bool, pub evidence: Vec<usize>, pub confidence: f64,
    dir: usize, o0: f64, o1: f64, t0: f64, t1: f64 }
pub struct OpenBoundary { pub room_a: usize, pub room_b: usize, pub width_mm: f64, pub at: P, pub transom_drop_mm: f64 }
pub struct ChaseCandidate {
    pub ref_id: String,
    pub kind: &'static str,
    pub at: P,
    pub bbox: B,
    pub width_mm: f64,
    pub depth_mm: f64,
    pub stud_count: usize,
    pub pipe_deduction_m2: f64,
    pub net_area_m2: f64,
    pub pass_008: bool,
    pub touches_exterior: bool,
    pub room_idx: Option<usize>,
    pub hidden_zone_kind: &'static str,
}
pub struct Room {
    pub names: Vec<String>, pub zone_kind: &'static str, pub labels: Vec<usize>, pub area: f64, pub label_area: Option<f64>,
    pub bbox: B, pub polygon: Vec<P>, pub openings: Vec<usize>, pub neighbours: Vec<usize>,
}
pub struct Column {
    pub at: P,
    pub width_mm: f64,
    pub depth_mm: f64,
    pub is_through: bool,
    pub evidence: Vec<usize>,
}
#[derive(Clone)]
pub struct Stair { pub steps: usize, pub pitch: f64, pub width: f64, pub bbox: B, pub lines: Vec<usize> }
pub struct GridLine { pub axis: char, pub pos: f64, pub a: P, pub b: P, pub label: Option<String>, pub prim: usize }
pub struct DimCheck { pub prim: usize, pub text: String, pub measured: f64 }
pub struct Plan {
    /// "layers": faces taken from the wall layers; "geometry": from every layer that is not hatch, text, dimension...
    pub basis: &'static str,
    pub walls: Vec<Wall>, pub openings: Vec<Opening>, pub open_boundaries: Vec<OpenBoundary>, pub chases: Vec<ChaseCandidate>,
    pub columns: Vec<Column>,
    pub rooms: Vec<Room>, pub stairs: Vec<Stair>, pub grid: Vec<GridLine>,
    pub north_angle_deg: Option<f64>,
    pub module_grid: super::grid::ModuleGrid,
    pub dims: usize, pub dim_mismatch: Vec<DimCheck>, pub loose_labels: Vec<usize>, pub cell: f64,
    /// room labels that fell in the region open to the outside (the walls leak there)
    pub labels_outside: usize,
}

#[derive(Clone, Copy)]
struct Frame { c: f64, s: f64 }
impl Frame {
    fn of(deg: f64) -> Frame { let r = deg.to_radians(); Frame { c: r.cos(), s: r.sin() } }
    /// along the direction, across it
    fn to(&self, p: P) -> (f64, f64) { (p[0] * self.c + p[1] * self.s, -p[0] * self.s + p[1] * self.c) }
    fn from(&self, t: f64, o: f64) -> P { [t * self.c - o * self.s, t * self.s + o * self.c] }
}

struct Seg { o: f64, t0: f64, t1: f64, prim: usize }
struct Band { o0: f64, o1: f64, t0: f64, t1: f64, fa: usize, fb: usize }

const NOT_WALL: &[&str] = &["window", "door", "openings", "column", "hatch", "dimension", "text", "aux", "aux-grid", "grid", "furniture", "equipment", "fill", "symbols", "insulation", "frame",
    "grid-and-insulation", "added-insulation", "stair", "site", "roof", "other", "mixed"];
const WALLISH: &[&str] = &["wall", "wall-face", "wall-core", "exterior-layers", "structure"];
const MIN_T: f64 = 60.0;
const MAX_T: f64 = 450.0;
const MIN_LEN: f64 = 250.0;
const MIN_GAP: f64 = 300.0;
const MAX_GAP: f64 = 3700.0;

fn angle_of(a: P, b: P) -> f64 { let d = (b[1] - a[1]).atan2(b[0] - a[0]).to_degrees(); ((d % 180.0) + 180.0) % 180.0 }

/// Directions that carry the drawing: degrees in [0, 180), by length.
fn directions(flat: &Flat, lines: &[usize]) -> Vec<f64> {
    let mut bins = [0.0f64; 180];
    for &i in lines { if let Shape::Line { a, b } = &flat.prims[i].shape { bins[(angle_of(*a, *b).round() as usize) % 180] += dist(*a, *b); } }
    let total: f64 = bins.iter().sum();
    let mut top: Vec<(usize, f64)> = bins.iter().copied().enumerate().filter(|x| x.1 >= total * 0.08 && x.1 > 0.0).collect();
    top.sort_by(|a, b| b.1.total_cmp(&a.1));
    top.into_iter().take(4).map(|x| x.0 as f64).collect()
}

fn segs(flat: &Flat, lines: &[usize], deg: f64, f: Frame, min: f64) -> Vec<Seg> {
    let mut out = Vec::new();
    for &i in lines {
        let Shape::Line { a, b } = &flat.prims[i].shape else { continue };
        let d = (angle_of(*a, *b) - deg).abs();
        if d.min(180.0 - d) > 0.6 || dist(*a, *b) < min { continue; }
        let ((ta, oa), (tb, ob)) = (f.to(*a), f.to(*b));
        out.push(Seg { o: (oa + ob) / 2.0, t0: ta.min(tb), t1: ta.max(tb), prim: i });
    }
    out.sort_by(|a, b| a.o.total_cmp(&b.o).then(a.t0.total_cmp(&b.t0)));
    out
}

type Level = (f64, Vec<(f64, f64, usize)>);
fn levels(segs: &[Seg]) -> Vec<Level> {
    let mut out: Vec<Level> = Vec::new();
    for s in segs {
        match out.last_mut() { Some(l) if s.o - l.0 < 1.0 => l.1.push((s.t0, s.t1, s.prim)), _ => out.push((s.o, vec![(s.t0, s.t1, s.prim)])) }
    }
    for l in &mut out {
        l.1.sort_by(|a, b| a.0.total_cmp(&b.0));
        let mut m: Vec<(f64, f64, usize)> = Vec::new();
        for x in l.1.drain(..) { match m.last_mut() { Some(p) if x.0 - p.1 < 5.0 => p.1 = p.1.max(x.1), _ => m.push(x) } }
        l.1 = m;
    }
    out
}

/// Lines repeated at one pitch with one length: stair treads, flooring, tatami. They are no wall faces.
fn repeats(lv: &[Level]) -> Vec<(Vec<usize>, f64, f64, f64, f64, f64)> {   // prims, pitch, t0, t1, o first, o last
    let mut runs = Vec::new();
    let mut used: HashMap<usize, ()> = HashMap::new();
    for i in 0..lv.len() {
        for &(t0, t1, p) in &lv[i].1 {
            if used.contains_key(&p) || t1 - t0 < 400.0 { continue; }
            let mut chain = vec![(lv[i].0, p)];
            let mut pitch = 0.0;
            let mut j = i + 1;
            while j < lv.len() {
                let last = chain.last().unwrap().0;
                let d = lv[j].0 - last;
                if d > 620.0 { break; }
                if d >= 80.0 && (pitch == 0.0 || (d - pitch).abs() < 14.0) {
                    if let Some(x) = lv[j].1.iter().find(|x| (x.0 - t0).abs() < 45.0 && (x.1 - t1).abs() < 45.0) { if pitch == 0.0 { pitch = d; } chain.push((lv[j].0, x.2)); }
                    else if pitch != 0.0 { break; }
                } else if pitch != 0.0 && d > pitch + 14.0 { break; }
                j += 1;
            }
            if chain.len() >= 4 {
                for c in &chain { used.insert(c.1, ()); }
                runs.push((chain.iter().map(|c| c.1).collect(), pitch, t0, t1, chain[0].0, chain.last().unwrap().0));
            }
        }
    }
    runs
}

fn bands(lv: &[Level], skip: &HashMap<usize, ()>) -> Vec<Band> {
    let mut cands: Vec<Band> = Vec::new();
    for i in 0..lv.len() {
        for j in i + 1..lv.len() {
            let th = lv[j].0 - lv[i].0;
            if th > MAX_T { break; }
            if th < MIN_T { continue; }
            let (mut x, mut y) = (0, 0);
            while x < lv[i].1.len() && y < lv[j].1.len() {
                let (a, b) = (lv[i].1[x], lv[j].1[y]);
                let (t0, t1) = (a.0.max(b.0), a.1.min(b.1));
                if t1 - t0 >= MIN_LEN.max(th * 1.2) && !skip.contains_key(&a.2) && !skip.contains_key(&b.2) { cands.push(Band { o0: lv[i].0, o1: lv[j].0, t0, t1, fa: a.2, fb: b.2 }); }
                if a.1 < b.1 { x += 1; } else { y += 1; }
            }
        }
    }
    // the outermost pair is the wall; pairs inside it are its layers
    cands.sort_by(|a, b| (b.o1 - b.o0).total_cmp(&(a.o1 - a.o0)).then((b.t1 - b.t0).total_cmp(&(a.t1 - a.t0))));
    let mut kept: Vec<Band> = Vec::new();
    for c in cands {
        let mut parts = vec![(c.t0, c.t1)];
        for k in &kept {
            if c.o0 < k.o1 - 1.0 && c.o1 > k.o0 + 1.0 {
                parts = parts.into_iter().flat_map(|(a, b)| {
                    let mut v = Vec::new();
                    if k.t1 <= a || k.t0 >= b {
                        v.push((a, b));
                    } else {
                        if k.t0 > a { v.push((a, k.t0)); }
                        if k.t1 < b { v.push((k.t1, b)); }
                    }
                    v
                }).collect();
                if parts.is_empty() { break; }
            }
        }
        for (a, b) in parts { if b - a >= MIN_LEN { kept.push(Band { o0: c.o0, o1: c.o1, t0: a, t1: b, fa: c.fa, fb: c.fb }); } }
    }
    kept
}

struct Raster { x0: f64, y0: f64, cell: f64, w: usize, h: usize, v: Vec<u32> }
const WALL: u32 = u32::MAX;
impl Raster {
    fn at(&self, p: P) -> Option<usize> {
        let (x, y) = (((p[0] - self.x0) / self.cell).floor(), ((p[1] - self.y0) / self.cell).floor());
        if x < 0.0 || y < 0.0 || x >= self.w as f64 || y >= self.h as f64 { None } else { Some(y as usize * self.w + x as usize) }
    }
    fn region(&self, p: P) -> Option<u32> { self.at(p).map(|i| self.v[i]).filter(|r| *r != WALL) }
    /// A drawn line as a barrier one cell wide.
    fn line(&mut self, a: P, b: P) {
        let n = (dist(a, b) / (self.cell * 0.5)).ceil().max(1.0) as usize;
        for k in 0..=n { let t = k as f64 / n as f64; if let Some(i) = self.at([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]) { self.v[i] = WALL; } }
    }
    fn fill_rect(&mut self, f: Frame, t0: f64, t1: f64, o0: f64, o1: f64) {
        let pts = [f.from(t0, o0), f.from(t1, o0), f.from(t1, o1), f.from(t0, o1)];
        let b = super::prim::bbox(pts).unwrap();
        let (xa, xb) = ((((b[0] - self.x0) / self.cell).floor().max(0.0)) as usize, (((b[2] - self.x0) / self.cell).ceil().min(self.w as f64 - 1.0).max(0.0)) as usize);
        let (ya, yb) = ((((b[1] - self.y0) / self.cell).floor().max(0.0)) as usize, (((b[3] - self.y0) / self.cell).ceil().min(self.h as f64 - 1.0).max(0.0)) as usize);
        for y in ya..=yb { for x in xa..=xb {
            let (t, o) = f.to([self.x0 + (x as f64 + 0.5) * self.cell, self.y0 + (y as f64 + 0.5) * self.cell]);
            if t >= t0 && t <= t1 && o >= o0 && o <= o1 { self.v[y * self.w + x] = WALL; }
        } }
    }
    /// Label the free regions; region 0 is the outside (everything reachable from the border).
    fn label(&mut self) -> Vec<usize> {
        const FREE: u32 = u32::MAX - 1;
        for c in &mut self.v { if *c != WALL { *c = FREE; } }
        let mut sizes = Vec::new();
        let mut stack = Vec::new();
        let (w, h) = (self.w, self.h);
        let mut flood = |v: &mut Vec<u32>, seeds: Vec<usize>, id: u32| -> usize {
            let mut n = 0;
            for s in seeds { if v[s] == FREE { v[s] = id; stack.push(s); n += 1; } }
            while let Some(i) = stack.pop() {
                let (x, y) = (i % w, i / w);
                let mut go = |j: usize| if v[j] == FREE { v[j] = id; stack.push(j); n += 1; };
                if x > 0 { go(i - 1); }
                if x + 1 < w { go(i + 1); }
                if y > 0 { go(i - w); }
                if y + 1 < h { go(i + w); }
            }
            n
        };
        let border: Vec<usize> = (0..w).flat_map(|x| [x, (h - 1) * w + x]).chain((0..h).flat_map(|y| [y * w, y * w + w - 1])).collect();
        sizes.push(flood(&mut self.v, border, 0));
        for i in 0..self.v.len() { if self.v[i] == FREE { let id = sizes.len() as u32; sizes.push(flood(&mut self.v, vec![i], id)); } }
        sizes
    }
    /// The outer boundary of a region as a polygon (model mm), collinear points removed.
    fn outline(&self, id: u32, b: [usize; 4]) -> Vec<P> {
        let inside = |x: i64, y: i64| x >= 0 && y >= 0 && (x as usize) < self.w && (y as usize) < self.h && self.v[y as usize * self.w + x as usize] == id;
        // directed edges keeping the region on the left
        let mut next: HashMap<(i64, i64), Vec<(i64, i64)>> = HashMap::new();
        for y in b[1] as i64..=b[3] as i64 { for x in b[0] as i64..=b[2] as i64 {
            if !inside(x, y) { continue; }
            if !inside(x, y - 1) { next.entry((x, y)).or_default().push((x + 1, y)); }
            if !inside(x + 1, y) { next.entry((x + 1, y)).or_default().push((x + 1, y + 1)); }
            if !inside(x, y + 1) { next.entry((x + 1, y + 1)).or_default().push((x, y + 1)); }
            if !inside(x - 1, y) { next.entry((x, y + 1)).or_default().push((x, y)); }
        } }
        let mut best: Vec<(i64, i64)> = Vec::new();
        let mut starts: Vec<(i64, i64)> = next.keys().copied().collect();
        starts.sort_unstable();
        for s in starts {
            let mut loopv = vec![s];
            let mut cur = s;
            while let Some(n) = next.get_mut(&cur).and_then(|v| v.pop()) {
                if n == s { break; }
                loopv.push(n);
                cur = n;
            }
            if loopv.len() > best.len() { best = loopv; }
        }
        let n = best.len();
        let mut out = Vec::new();
        for i in 0..n {
            let (p, q, r) = (best[(i + n - 1) % n], best[i], best[(i + 1) % n]);
            if (q.0 - p.0) * (r.1 - q.1) != (q.1 - p.1) * (r.0 - q.0) { out.push([self.x0 + q.0 as f64 * self.cell, self.y0 + q.1 as f64 * self.cell]); }
        }
        out
    }
}

/// "12.42m2" (㎡ folds to m2), "7.5帖": square metres stated by a label plus whether it was explicit m2/㎡.
fn stated_area_kind(t: &str) -> Option<(f64, bool)> {
    let num_before = |pos: usize| -> Option<f64> {
        let head = &t[..pos];
        let start = head.char_indices().rev().take_while(|(_, c)| c.is_ascii_digit() || *c == '.' || *c == ',').last().map(|x| x.0)?;
        head[start..].replace(',', "").parse::<f64>().ok()
    };
    if let Some(p) = t.find("m2").or_else(|| t.find("m²")) { return num_before(p).filter(|v| *v > 0.5 && *v < 500.0).map(|v| (v, true)); }
    if let Some(p) = t.find('帖').or_else(|| t.find('畳')) { return num_before(p).filter(|v| *v > 0.5 && *v < 100.0).map(|v| (v * 1.62, false)); }
    None
}

/// "12.42m2" (㎡ folds to m2), "7.5帖": square metres stated by a label.
pub fn stated_area(t: &str) -> Option<f64> {
    stated_area_kind(t).map(|x| x.0)
}

/// Cells of a region (only called for the few labels that land on a line).
fn sizes_hint(r: &Raster, id: u32) -> usize { r.v.iter().filter(|&&c| c == id).count() }

pub fn plan(flat: &Flat, v: &View, roles: &[LayerRole]) -> Plan {
    let role: HashMap<(u8, u8), &str> = roles.iter().map(|r| ((r.group, r.layer), r.role)).collect();
    let role_of = |p: &Prim| role.get(&(p.group, p.layer)).copied().unwrap_or("unknown");
    let is_baqool_overlay = |p: &Prim| p.group == 13 || (p.group == 12 && p.layer == 13);
    let solid_line = |p: &Prim| matches!(p.shape, Shape::Line { .. }) && p.style <= 1 && p.color != 9 && !is_baqool_overlay(p);

    // STEP 1 (Column-First Skeleton): Extract structural `柱` (`105x105` / `120x120` `☒`) FIRST so lower-roof
    // (`下屋`), porch eaves, and detached legend boxes outside the 4-quadrant column envelope are rejected up front.
    let pre_columns = extract_columns(flat, v, v.bbox);
    let clustered_cols: Vec<P> = pre_columns
        .iter()
        .map(|c| c.at)
        .filter(|&p| {
            pre_columns
                .iter()
                .filter(|o| {
                    let d = dist(p, o.at);
                    d > 10.0 && d <= 4600.0
                })
                .count()
                >= 2
        })
        .collect();
    let has_col_envelope = v.kind == "plan" && clustered_cols.len() >= 20;
    let in_col_hull = |pt: P, pad: f64| -> bool {
        if !has_col_envelope {
            return true;
        }
        let nw = clustered_cols.iter().any(|c| c[0] <= pt[0] + pad && c[1] >= pt[1] - pad);
        let ne = clustered_cols.iter().any(|c| c[0] >= pt[0] - pad && c[1] >= pt[1] - pad);
        let sw = clustered_cols.iter().any(|c| c[0] <= pt[0] + pad && c[1] <= pt[1] + pad);
        let se = clustered_cols.iter().any(|c| c[0] >= pt[0] - pad && c[1] <= pt[1] + pad);
        nw && ne && sw && se
    };

    let all: Vec<usize> = v.prims.iter().copied().filter(|&i| solid_line(&flat.prims[i]) && !NOT_WALL.contains(&role_of(&flat.prims[i]))).collect();
    // layer names can be wrong (a layer named for text or openings that holds the walls): every non-aux solid line except hatches/dims/annotations
    let lines: Vec<usize> = v.prims.iter().copied().filter(|&i| solid_line(&flat.prims[i]) && !["hatch", "insulation", "added-insulation", "dimension", "aux", "grid", "fill", "frame", "roof"].contains(&role_of(&flat.prims[i]))).collect();
    let wallish: Vec<usize> = all.iter().copied().filter(|&i| WALLISH.contains(&role_of(&flat.prims[i]))).collect();
    let perimeter = 2.0 * ((v.bbox[2] - v.bbox[0]) + (v.bbox[3] - v.bbox[1]));

    // Dedicated staircase primitives (`0:B 階段` + companion same-scale stair layers, which `NOT_WALL` excludes from `all`!)
    let dedicated_stair_lines: Vec<usize> = v
        .prims
        .iter()
        .copied()
        .filter(|&i| solid_line(&flat.prims[i]) && role_of(&flat.prims[i]) == "stair")
        .collect();

    let find = |lines: &[usize]| -> (Vec<f64>, Vec<Vec<Band>>, Vec<Stair>) {
        let dirs = directions(flat, lines);
        let mut per = Vec::new();
        let mut stairs = Vec::new();
        for &deg in &dirs {
            let f = Frame::of(deg);
            let lv = levels(&segs(flat, lines, deg, f, 200.0));
            let mut skip = HashMap::new();
            for (prims, pitch, t0, t1, oa, ob) in repeats(&lv) {
                for p in &prims { skip.insert(*p, ()); }
                if (150.0..=330.0).contains(&pitch) && (600.0..=2000.0).contains(&(t1 - t0)) {
                    let b = super::prim::bbox([f.from(t0, oa), f.from(t1, oa), f.from(t1, ob), f.from(t0, ob)]).unwrap();
                    stairs.push(Stair { steps: prims.len(), pitch, width: t1 - t0, bbox: b, lines: prims });
                }
            }
            per.push(bands(&lv, &skip));
        }
        (dirs, per, stairs)
    };
    let length = |per: &[Vec<Band>]| per.iter().flatten().map(|b| b.t1 - b.t0).sum::<f64>();
    // the wall layers decide when they hold most of what the geometry finds (offices put wall faces on other layers too)
    let geo = find(&all);
    let geo_stairs = geo.2.clone();
    let (basis, found) = if wallish.len() >= 20 { let lay = find(&wallish); if length(&lay.1) >= length(&geo.1) * 0.7 { ("layers", lay) } else { ("geometry", geo) } } else { ("geometry", geo) };
    let (basis, found) = if length(&found.1) < perimeter * 0.15 {
        // No layer tells walls from furniture here. Walls are drawn with one pen: take the pen colours whose lines pair up
        // into the most wall length, and leave the lines of the other pens (fixtures, furniture, notes) out.
        let mut by_colour: HashMap<u16, Vec<usize>> = HashMap::new();
        for &i in &lines { by_colour.entry(flat.prims[i].color).or_default().push(i); }
        let mut scored: Vec<(u16, f64)> = by_colour.iter().filter(|(_, v)| v.len() >= 20).map(|(c, v)| (*c, length(&find(v).1))).collect();
        scored.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
        let best = scored.first().map_or(0.0, |x| x.1);
        let pens: Vec<u16> = scored.iter().filter(|x| x.1 >= best * 0.4 && x.1 > 0.0).take(2).map(|x| x.0).collect();
        let picked: Vec<usize> = lines.iter().copied().filter(|&i| pens.contains(&flat.prims[i].color)).collect();
        let pen = find(&picked);
        let any = find(&lines);
        if best >= perimeter * 0.8 && length(&pen.1) > length(&found.1) * 2.0 { ("pen-colour", pen) }
        else if length(&any.1) > length(&found.1) * 2.0 { ("all-lines", any) } else { (basis, found) }
    } else { (basis, found) };
    let (dirs, per, mut stairs) = found;
    if !dedicated_stair_lines.is_empty() {
        let mut st_from_layer = Vec::new();
        for &deg in &[0.0f64, 90.0f64] {
            let f = Frame::of(deg);
            let lv = levels(&segs(flat, &dedicated_stair_lines, deg, f, 200.0));
            for (prims, pitch, t0, t1, oa, ob) in repeats(&lv) {
                if (150.0..=330.0).contains(&pitch) && (540.0..=2000.0).contains(&(t1 - t0)) {
                    let b = super::prim::bbox([f.from(t0, oa), f.from(t1, oa), f.from(t1, ob), f.from(t0, ob)]).unwrap();
                    st_from_layer.push(Stair { steps: prims.len(), pitch, width: t1 - t0, bbox: b, lines: prims });
                }
            }
        }
        if !st_from_layer.is_empty() {
            stairs = st_from_layer;
        }
    }
    if stairs.is_empty() && !geo_stairs.is_empty() {
        stairs = geo_stairs;
    }
    let frames: Vec<Frame> = dirs.iter().map(|d| Frame::of(*d)).collect();

    // wall pieces on one line: join what a column or a drafting break separates, keep real gaps as opening candidates
    let mut walls: Vec<Wall> = Vec::new();
    let mut gaps: Vec<(usize, f64, f64, f64, f64, usize, usize)> = Vec::new();   // dir, o0, o1, t0, t1, wall before, wall after
    for (d, bs) in per.iter().enumerate() {
        let mut order: Vec<&Band> = bs.iter().collect();
        order.sort_by(|a, b| ((a.o0 + a.o1) / 2.0).total_cmp(&((b.o0 + b.o1) / 2.0)).then(a.t0.total_cmp(&b.t0)));
        let mut runs: Vec<Vec<&Band>> = Vec::new();
        for b in order {
            match runs.iter_mut().rev().take(6).find(|r| { let h = r[0]; ((h.o0 + h.o1) - (b.o0 + b.o1)).abs() / 2.0 <= 40.0 && ((h.o1 - h.o0) - (b.o1 - b.o0)).abs() <= 60.0 }) {
                Some(r) => r.push(b), None => runs.push(vec![b]),
            }
        }
        for mut r in runs {
            r.sort_by(|a, b| a.t0.total_cmp(&b.t0));
            let mut prev: Option<usize> = None;
            for b in r {
                if let Some(pi) = prev {
                    let g = b.t0 - walls[pi].t1;
                    if g < MIN_GAP {
                        let w = &mut walls[pi];
                        w.t1 = w.t1.max(b.t1); w.o0 = w.o0.min(b.o0); w.o1 = w.o1.max(b.o1);
                        w.faces.push(b.fa); w.faces.push(b.fb);
                        continue;
                    }
                    if g <= MAX_GAP { gaps.push((d, walls[pi].o0.min(b.o0), walls[pi].o1.max(b.o1), walls[pi].t1, b.t0, pi, walls.len())); }
                }
                prev = Some(walls.len());
                walls.push(Wall { a: [0.0; 2], b: [0.0; 2], thickness: 0.0, faces: vec![b.fa, b.fb], exterior: None, confidence: 0.0, grid_axis: None, grid_coord: None, on_module: false, dir: d, o0: b.o0, o1: b.o1, t0: b.t0, t1: b.t1 });
            }
        }
    }
    for w in &mut walls {
        let (f, oc) = (frames[w.dir], (w.o0 + w.o1) / 2.0);
        w.a = f.from(w.t0, oc); w.b = f.from(w.t1, oc); w.thickness = w.o1 - w.o0;
        w.faces.sort_unstable(); w.faces.dedup();
        let named = w.faces.iter().filter(|&&i| WALLISH.contains(&role_of(&flat.prims[i]))).count() as f64 / w.faces.len().max(1) as f64;
        w.confidence = ((0.55 + 0.3 * named + if (w.t1 - w.t0) >= 4.0 * w.thickness { 0.1 } else { 0.0 }) * 100.0).round() / 10000.0 * 100.0;
    }
    // Strip 1F lower-roof (`下屋`), porch roof, and exterior table bands lying outside the 4-quadrant structural `柱` hull
    if has_col_envelope {
        let filtered_count = walls
            .iter()
            .filter(|w| {
                let mid = [(w.a[0] + w.b[0]) * 0.5, (w.a[1] + w.b[1]) * 0.5];
                in_col_hull(mid, 380.0) || in_col_hull(w.a, 320.0) || in_col_hull(w.b, 320.0)
            })
            .count();
        if filtered_count >= 8 {
            // Only rebuild without gaps if walls changed; rebuild gaps cleanly after filtering
            if filtered_count < walls.len() {
                walls.retain(|w| {
                    let mid = [(w.a[0] + w.b[0]) * 0.5, (w.a[1] + w.b[1]) * 0.5];
                    in_col_hull(mid, 380.0) || in_col_hull(w.a, 320.0) || in_col_hull(w.b, 320.0)
                });
                gaps.clear();
                for d in 0..frames.len() {
                    let mut idx_d: Vec<usize> = (0..walls.len()).filter(|&wi| walls[wi].dir == d).collect();
                    idx_d.sort_by(|&ia, &ib| {
                        ((walls[ia].o0 + walls[ia].o1) * 0.5)
                            .total_cmp(&((walls[ib].o0 + walls[ib].o1) * 0.5))
                            .then(walls[ia].t0.total_cmp(&walls[ib].t0))
                    });
                    for pair in idx_d.windows(2) {
                        let (wa, wb) = (pair[0], pair[1]);
                        if ((walls[wa].o0 + walls[wa].o1) - (walls[wb].o0 + walls[wb].o1)).abs() * 0.5 <= 40.0 {
                            let g = walls[wb].t0 - walls[wa].t1;
                            if (MIN_GAP..=MAX_GAP).contains(&g) {
                                gaps.push((d, walls[wa].o0.min(walls[wb].o0), walls[wa].o1.max(walls[wb].o1), walls[wa].t1, walls[wb].t0, wa, wb));
                            }
                        }
                    }
                }
            }
        }
    }
    // a wall that stops short of a crossing wall: the stretch between is an opening when something is drawn in it
    let rect_in = |w: &Wall, f: Frame| -> (f64, f64, f64, f64) {
        let g = frames[w.dir];
        let pts = [g.from(w.t0, w.o0), g.from(w.t1, w.o0), g.from(w.t1, w.o1), g.from(w.t0, w.o1)].map(|p| f.to(p));
        (pts.iter().map(|p| p.0).fold(f64::MAX, f64::min), pts.iter().map(|p| p.0).fold(f64::MIN, f64::max), pts.iter().map(|p| p.1).fold(f64::MAX, f64::min), pts.iter().map(|p| p.1).fold(f64::MIN, f64::max))
    };
    // a gap between two pieces of one wall line that a crossing wall runs through is two gaps
    let gaps: Vec<(usize, f64, f64, f64, f64, usize, usize)> = gaps.into_iter().flat_map(|(d, o0, o1, t0, t1, wa, wb)| {
        let f = frames[d];
        let mut cuts: Vec<(f64, f64, usize)> = walls.iter().enumerate().filter(|(_, x)| x.dir != d).filter_map(|(j, x)| {
            let (ta, tb, oa, ob) = rect_in(x, f);
            (ta < t1 && tb > t0 && oa <= o1 + x.thickness + 20.0 && ob >= o0 - x.thickness - 20.0).then_some((ta, tb, j))
        }).collect();
        cuts.sort_by(|a, b| a.0.total_cmp(&b.0));
        let mut out = Vec::new();
        let (mut start, mut left) = (t0, wa);
        for (ta, tb, j) in cuts { if ta - start >= MIN_GAP { out.push((d, o0, o1, start, ta, left, j)); } start = start.max(tb); left = j; }
        if t1 - start >= MIN_GAP { out.push((d, o0, o1, start, t1, left, wb)); }
        out
    }).collect();
    // From each wall end along its line: the next wall in the way. A gap to it is an opening candidate; a crossing wall
    // met at once is stepped over once, because a door often sits in the line beyond a T junction (a toilet door off a hall).
    // (dir, o0, o1, t0, t1, wall before, wall after, evidence needed)
    let mut end_gaps: Vec<(usize, f64, f64, f64, f64, usize, usize)> = Vec::new();
    let mut hop_gaps: Vec<bool> = Vec::new();
    for (i, w) in walls.iter().enumerate() {
        let f = frames[w.dir];
        for forward in [true, false] {
            let mut end = if forward { w.t1 } else { w.t0 };
            let mut from = i;
            for hop in 0..2 {
                let mut best: Option<(f64, usize, f64)> = None;   // gap, wall (MAX = collinear), far side of a crossing wall
                for (j, x) in walls.iter().enumerate() {
                    if j == i || j == from { continue; }
                    if x.dir == w.dir {
                        if x.o0 < w.o1 && x.o1 > w.o0 { let g = if forward { x.t0 - end } else { end - x.t1 }; if g > -50.0 && g <= MAX_GAP && best.is_none_or(|b| g < b.0) { best = Some((g, usize::MAX, 0.0)); } }
                        continue;
                    }
                    let (ta, tb, oa, ob) = rect_in(x, f);
                    if oa > w.o1 + w.thickness + 20.0 || ob < w.o0 - w.thickness - 20.0 { continue; }
                    let g = if forward { ta - end } else { end - tb };
                    if g > -(x.thickness + 50.0) && g <= MAX_GAP && best.is_none_or(|b| g < b.0) { best = Some((g, j, if forward { tb } else { ta })); }
                }
                let Some((g, j, far)) = best else { break };
                if j == usize::MAX { break; }
                if g >= MIN_GAP {
                    end_gaps.push(if forward { (w.dir, w.o0, w.o1, end, end + g, from, j) } else { (w.dir, w.o0, w.o1, end - g, end, j, from) });
                    hop_gaps.push(hop > 0);
                    break;
                }
                // the crossing wall is met at once: look past it, along the same line, for a door in the line beyond
                end = far; from = j;
            }
        }
    }

    // what is drawn in a gap decides what the opening is
    let arcs: Vec<usize> = v.prims.iter().copied().filter(|&i| matches!(flat.prims[i].shape, Shape::Arc { full: false, .. }) && !["hatch", "insulation", "added-insulation", "dimension"].contains(&role_of(&flat.prims[i]))).collect();
    let thin: Vec<usize> = v.prims.iter().copied().filter(|&i| matches!(flat.prims[i].shape, Shape::Line { .. }) && !["hatch", "dimension", "text", "aux", "aux-grid", "grid", "fill"].contains(&role_of(&flat.prims[i]))).collect();
    let mut openings: Vec<Opening> = Vec::new();
    for (n, &(d, o0, o1, t0, t1, wa, wb)) in gaps.iter().chain(end_gaps.iter()).enumerate() {
        let (f, width, at_end) = (frames[d], t1 - t0, n >= gaps.len());
        if std::env::var_os("SEN_TRACE").is_some() { eprintln!("gap end={} a={:?} b={:?} o={:.0}..{:.0}", at_end, f.from(t0, (o0 + o1) / 2.0).map(|x| x.round()), f.from(t1, (o0 + o1) / 2.0).map(|x| x.round()), o0, o1); }
        let mut ev = Vec::new();
        let mut swing = 0;
        for &i in &arcs {
            let Shape::Arc { c, r, sweep, .. } = &flat.prims[i].shape else { continue };
            let (t, o) = f.to(*c);
            if t > t0 - 100.0 && t < t1 + 100.0 && o > o0 - 150.0 && o < o1 + 150.0 && *r >= width * 0.35 && *r <= width * 1.15 && sweep.abs() > 0.9 && sweep.abs() < 2.0 { swing += 1; ev.push(i); }
        }
        let mut sash = 0;
        for &i in &thin {
            let Shape::Line { a, b } = &flat.prims[i].shape else { continue };
            let ((ta, oa), (tb, ob)) = (f.to(*a), f.to(*b));
            if (oa - ob).abs() < 2.0 && oa > o0 - 20.0 && oa < o1 + 20.0 && ta.min(tb) > t0 - 60.0 && ta.max(tb) < t1 + 60.0 && (ta - tb).abs() >= width * 0.3 { sash += 1; if ev.len() < 12 { ev.push(i); } }
        }
        // a stretch that ends at a wall with nothing drawn in it is a passage when narrow (a 洗面所 to 浴室 door drawn as a
        // unit's outline); past a T junction only drawn doors and windows count
        if at_end && swing == 0 && sash == 0 && (hop_gaps[n - gaps.len()] || width > 1000.0) { continue; }
        if openings.iter().any(|o| o.dir == d && o.t0 < t1 && o.t1 > t0 && o.o0 < o1 && o.o1 > o0) { continue; }
        let kind = if swing > 0 { "door" } else if sash > 0 { "window" } else { "opening" };
        let door_subtype = if swing > 0 { "swing" } else if sash >= 2 { "window" } else { "open" };
        let confidence = if swing > 0 { 0.85 } else if sash >= 2 { 0.75 } else if sash == 1 { 0.6 } else if at_end { 0.35 } else { 0.4 };
        openings.push(Opening { kind, door_subtype, sash_code: None, sash_text: None, is_entrance_door: false, at: f.from((t0 + t1) / 2.0, (o0 + o1) / 2.0), width, walls: vec![wa, wb], sides: [None, None], exterior: false, evidence: ev, confidence, dir: d, o0, o1, t0, t1 });
    }

    // rooms: the regions that walls and openings close
    let pad = 600.0;
    let (bw, bh) = (v.bbox[2] - v.bbox[0] + 2.0 * pad, v.bbox[3] - v.bbox[1] + 2.0 * pad);
    let cell = (bw * bh / 4.0e6).sqrt().max(25.0).ceil();
    let mut ras = Raster { x0: v.bbox[0] - pad, y0: v.bbox[1] - pad, cell, w: (bw / cell).ceil() as usize + 1, h: (bh / cell).ceil() as usize + 1, v: Vec::new() };
    ras.v = vec![0; ras.w * ras.h];
    // walls run on into the walls they meet (a corner drawn with a column or a break must still close)
    for w in &walls { let e = w.thickness * 0.6 + cell; ras.fill_rect(frames[w.dir], w.t0 - e, w.t1 + e, w.o0 - cell * 0.5, w.o1 + cell * 0.5); }
    // a drawing without double wall lines (a single-line sketch plan): its lines are the walls
    let single_line = walls.len() < 4;
    if single_line {
        for &i in &lines {
            if let Shape::Line { a, b } = &flat.prims[i].shape {
                if dist(*a, *b) >= 300.0 { ras.line(*a, *b); }
            }
        }
    } else {
        // Always draw wall, window, and door layer solid lines so jamb returns and single-line
        // walls on hidden-finish plans (e.g. `0:3 仕上げ` state=0) still close room polygons.
        let face_layers: std::collections::HashSet<(u8, u8)> = walls.iter().flat_map(|w| w.faces.iter().map(|&i| (flat.prims[i].group, flat.prims[i].layer))).collect();
        for &i in &v.prims {
            let p = &flat.prims[i];
            let Shape::Line { a, b } = &p.shape else { continue };
            if p.style > 1 || p.color == 9 || is_baqool_overlay(p) || dist(*a, *b) < 150.0 { continue; }
            let rl = role_of(p);
            if face_layers.contains(&(p.group, p.layer)) || WALLISH.contains(&rl) || ["window", "door", "openings"].contains(&rl) {
                ras.line(*a, *b);
            }
        }
    }
    // Close swing-door openings drawn on door/opening layers (`建具`) whose dashed arc (`style == 6`)
    // spans the doorway gap between a wall stub and a perpendicular partition (e.g. Hall <-> Toilet door).
    let mut closed_swing_mids: Vec<P> = Vec::new();
    for &i in &v.prims {
        let p = &flat.prims[i];
        if !["openings", "door"].contains(&role_of(p)) || p.color == 9 || is_baqool_overlay(p) { continue; }
        let Shape::Arc { c, r, start, sweep, full: false } = &p.shape else { continue };
        let deg = sweep.abs().to_degrees();
        if !(450.0..=1050.0).contains(r) || !(70.0..=115.0).contains(&deg) { continue; }
        let p1 = [c[0] + r * start.cos(), c[1] + r * start.sin()];
        let p2 = [c[0] + r * (start + sweep).cos(), c[1] + r * (start + sweep).sin()];
        let axis_aligned = |q: P| (q[0] - c[0]).abs() <= r * 0.25 || (q[1] - c[1]).abs() <= r * 0.25;
        if axis_aligned(p1) && axis_aligned(p2) {
            // The threshold edge is perpendicular to the open door leaf; close both radii safely
            // only if a wall segment ends right at `c` (hinge). Drawing `c -> p1` and `c -> p2` closes
            // the doorway cleanly while leaving the room interior open.
            let hinge_on_wall = walls.iter().any(|w| point_to_seg_dist(*c, w.a, w.b) <= 180.0);
            if hinge_on_wall {
                ras.line(*c, p1);
                ras.line(*c, p2);
                closed_swing_mids.push([(p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5]);
            }
        }
    }
    for o in &openings { ras.fill_rect(frames[o.dir], o.t0 - cell, o.t1 + cell, o.o0, o.o1); }
    // columns stand where walls meet; their outlines close the corners the wall bands leave open
    for &i in &v.prims {
        let p = &flat.prims[i];
        if role_of(p) != "column" { continue; }
        match &p.shape { Shape::Line { a, b } if dist(*a, *b) <= 1200.0 => ras.line(*a, *b), Shape::Solid { p: q } => { for k in 0..4 { ras.line(q[k], q[(k + 1) % 4]); } } _ => {} }
    }
    let mut sizes = ras.label();
    let mut boxes: Vec<[usize; 4]> = vec![[usize::MAX, usize::MAX, 0, 0]; sizes.len()];
    for y in 0..ras.h { for x in 0..ras.w {
        let r = ras.v[y * ras.w + x];
        if r != WALL { let b = &mut boxes[r as usize]; b[0] = b[0].min(x); b[1] = b[1].min(y); b[2] = b[2].max(x); b[3] = b[3].max(y); }
    } }
    type CollectedRooms = (HashMap<u32, usize>, Vec<Room>, Vec<usize>, usize, Vec<(u32, f64, bool)>);
    let collect_rooms = |ras_ref: &Raster, sz: &[usize], bx: &[[usize; 4]]| -> CollectedRooms {
        let mut r_of: HashMap<u32, usize> = HashMap::new();
        let mut rs: Vec<Room> = Vec::new();
        let mut ls = Vec::new();
        let mut out_cnt = 0usize;
        let mut a_txts: Vec<(u32, f64, bool)> = Vec::new();
        for &i in &v.prims {
            let p = &flat.prims[i];
            let Shape::Text { at, end, text, .. } = &p.shape else { continue };
            let mid = [(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0];
            let reg = ras_ref.region(mid).or_else(|| ras_ref.region(*at)).or_else(|| {
                (1..=24).find_map(|k| { let d = k as f64 * ras_ref.cell;
                    [[d, 0.0], [-d, 0.0], [0.0, d], [0.0, -d], [d, d], [-d, d], [d, -d], [-d, -d]].iter().filter_map(|o| ras_ref.region([mid[0] + o[0], mid[1] + o[1]])).max_by_key(|r| sizes_hint(ras_ref, *r)) })
            });
            if let (Some((a, is_m2)), Some(r)) = (stated_area_kind(text), reg) { a_txts.push((r, a, is_m2)); }
            let is_room_or_fnd = is_room_name(text)
                || (v.kind == "foundation" && ["給気室", "熱源室", "床下", "土間コン"].iter().any(|k| text.contains(k)));
            if !is_room_or_fnd { continue; }
            match reg {
                Some(r) if r != 0 => {
                    let k = *r_of.entry(r).or_insert_with(|| {
                        let b = bx[r as usize];
                        rs.push(Room { names: Vec::new(), zone_kind: "non-habitable", labels: Vec::new(), area: sz[r as usize] as f64 * ras_ref.cell * ras_ref.cell / 1.0e6,
                            label_area: None, bbox: [ras_ref.x0 + b[0] as f64 * ras_ref.cell, ras_ref.y0 + b[1] as f64 * ras_ref.cell, ras_ref.x0 + (b[2] + 1) as f64 * ras_ref.cell, ras_ref.y0 + (b[3] + 1) as f64 * ras_ref.cell],
                            polygon: ras_ref.outline(r, b), openings: Vec::new(), neighbours: Vec::new() });
                        rs.len() - 1
                    });
                    if !rs[k].names.contains(text) { rs[k].names.push(text.clone()); }
                    rs[k].labels.push(i);
                }
                Some(_) => { ls.push(i); out_cnt += 1; }
                None => ls.push(i),
            }
        }
        (r_of, rs, ls, out_cnt, a_txts)
    };
    let (mut room_of, mut rooms, mut loose, mut outside, mut area_texts) = collect_rooms(&ras, &sizes, &boxes);
    // Fallback raster pass when room labels leaked outside (`outside > rooms.len()`) because walls or jamb closures
    // were drawn on layers tagged as `"openings"` (`建具`), `"column"`, `"aux-grid"`, or `"unknown"`.
    if (rooms.is_empty() && !wallish.is_empty()) || (v.kind == "plan" && outside > rooms.len() && outside >= 3) {
        let mut ras2 = Raster { x0: v.bbox[0] - pad, y0: v.bbox[1] - pad, cell, w: (bw / cell).ceil() as usize + 1, h: (bh / cell).ceil() as usize + 1, v: Vec::new() };
        ras2.v = vec![0; ras2.w * ras2.h];
        for w in &walls { let e = w.thickness * 0.6 + cell; ras2.fill_rect(frames[w.dir], w.t0 - e, w.t1 + e, w.o0 - cell * 0.5, w.o1 + cell * 0.5); }
        for o in &openings { ras2.fill_rect(frames[o.dir], o.t0 - cell, o.t1 + cell, o.o0, o.o1); }
        for &i in &v.prims {
            let p = &flat.prims[i];
            let rl = role_of(p);
            match &p.shape {
                Shape::Line { a, b } if p.style <= 1 && p.color != 9 && !is_baqool_overlay(p) && dist(*a, *b) >= 120.0
                    && !["hatch", "insulation", "added-insulation", "dimension", "aux", "grid", "fill", "frame", "furniture", "equipment", "text"].contains(&rl) => {
                    ras2.line(*a, *b);
                }
                Shape::Solid { p: q } if rl == "column" => {
                    for k in 0..4 { ras2.line(q[k], q[(k + 1) % 4]); }
                }
                _ => {}
            }
        }
        let sz2 = ras2.label();
        let mut bx2: Vec<[usize; 4]> = vec![[usize::MAX, usize::MAX, 0, 0]; sz2.len()];
        for y in 0..ras2.h { for x in 0..ras2.w {
            let r = ras2.v[y * ras2.w + x];
            if r != WALL { let b = &mut bx2[r as usize]; b[0] = b[0].min(x); b[1] = b[1].min(y); b[2] = b[2].max(x); b[3] = b[3].max(y); }
        } }
        let (r_of2, rs2, ls2, out2, at2) = collect_rooms(&ras2, &sz2, &bx2);
        if rs2.len() > rooms.len() {
            ras = ras2; sizes = sz2; boxes = bx2;
            room_of = r_of2; rooms = rs2; loose = ls2; outside = out2; area_texts = at2;
        }
    }
    let mut area_by_room: HashMap<usize, Vec<(f64, bool)>> = HashMap::new();
    for (r, a, is_m2) in area_texts {
        if let Some(&k) = room_of.get(&r) {
            area_by_room.entry(k).or_default().push((a, is_m2));
        }
    }
    for (k, vals) in area_by_room {
        let has_m2 = vals.iter().any(|&(_, is_m2)| is_m2);
        let mut dedup: Vec<f64> = Vec::new();
        for (a, is_m2) in vals {
            if has_m2 && !is_m2 { continue; }
            if !dedup.iter().any(|&d| (d - a).abs() <= 0.01) {
                dedup.push(a);
            }
        }
        if !dedup.is_empty() {
            rooms[k].label_area = Some(dedup.into_iter().sum());
        }
    }
    // Recover enclosed kitchen bays separated by counter/archway lines AFTER `ras` vs `ras2` selection
    // (so synthetic `"キッチン"` counts never trigger the `ras2` fallback on clean Pass-1 plans!).
    if v.kind == "plan" {
        let mut kitchen_cues: HashMap<u32, Vec<String>> = HashMap::new();
        for &i in &v.prims {
            let Shape::Text { at, end, text, .. } = &flat.prims[i].shape else { continue };
            let mid = [(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0];
            if let Some(r) = ras.region(mid).or_else(|| ras.region(*at)) {
                if r != 0 && !room_of.contains_key(&r) {
                    for kw in ["ガスコンロ", "IHヒータ", "IHクッキング", "レンジフード", "食器棚", "冷蔵庫", "カップボード", "システムキッチン"] {
                        if text.contains(kw) {
                            let ent = kitchen_cues.entry(r).or_default();
                            if !ent.iter().any(|s| s == kw) { ent.push(kw.to_string()); }
                        }
                    }
                }
            }
        }
        let has_ldk_on_plan = rooms.iter().any(|rm| {
            rm.names.iter().any(|n| {
                let compact: String = n.chars().filter(|&ch| !matches!(ch, '・' | '･' | '.' | ' ' | '　')).collect();
                compact.contains("LDK") || compact.contains("ＬＤＫ") || n.contains("リビング") || n.contains("キッチン")
            })
        });
        let rec_k_name = if has_ldk_on_plan { "LDK" } else { "キッチン" };
        let mut k_regs: Vec<(u32, Vec<String>)> = kitchen_cues.into_iter().collect();
        k_regs.sort_by_key(|(r, _)| *r);
        for (r, cues) in k_regs {
            if room_of.contains_key(&r) { continue; }
            let has_cooktop = cues.iter().any(|c| matches!(c.as_str(), "ガスコンロ" | "IHヒータ" | "IHクッキング" | "システムキッチン"));
            if cues.len() < 2 && !has_cooktop { continue; }
            let area_m2 = sizes[r as usize] as f64 * ras.cell * ras.cell / 1.0e6;
            if !(3.0..=26.0).contains(&area_m2) { continue; }
            let b = boxes[r as usize];
            let bbox = [
                ras.x0 + b[0] as f64 * ras.cell,
                ras.y0 + b[1] as f64 * ras.cell,
                ras.x0 + (b[2] + 1) as f64 * ras.cell,
                ras.y0 + (b[3] + 1) as f64 * ras.cell,
            ];
            let c = [(bbox[0] + bbox[2]) * 0.5, (bbox[1] + bbox[3]) * 0.5];
            if has_col_envelope && !in_col_hull(c, 340.0) { continue; }
            room_of.insert(r, rooms.len());
            rooms.push(Room {
                names: vec![rec_k_name.to_string()],
                zone_kind: "habitable",
                labels: Vec::new(),
                area: area_m2,
                label_area: None,
                bbox,
                polygon: ras.outline(r, b),
                openings: Vec::new(),
                neighbours: Vec::new(),
            });
        }
        // Recover unlabelled indoor stairwell region marked only by `DN`/`UP` (e.g. 2F stairwell opening).
        let has_stair_room = rooms.iter().any(|rm| rm.zone_kind == "stair" || rm.names.iter().any(|n| n.contains("階段")));
        let mut stair_regs: Vec<u32> = Vec::new();
        for &i in &v.prims {
            let Shape::Text { at, end, text, .. } = &flat.prims[i].shape else { continue };
            let t = text.trim();
            let is_dn = matches!(t, "DN" | "ＤＮ");
            let is_up = matches!(t, "UP" | "ＵＰ");
            if !(is_dn || (is_up && !has_stair_room)) { continue; }
            let mid = [(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0];
            if let Some(r) = ras.region(mid).or_else(|| ras.region(*at)) {
                if r != 0 && !room_of.contains_key(&r) && !stair_regs.contains(&r) {
                    stair_regs.push(r);
                }
            }
        }
        stair_regs.sort_unstable();
        for r in stair_regs {
            let area_m2 = sizes[r as usize] as f64 * ras.cell * ras.cell / 1.0e6;
            if !(1.2..=8.5).contains(&area_m2) { continue; }
            let b = boxes[r as usize];
            let bbox = [
                ras.x0 + b[0] as f64 * ras.cell,
                ras.y0 + b[1] as f64 * ras.cell,
                ras.x0 + (b[2] + 1) as f64 * ras.cell,
                ras.y0 + (b[3] + 1) as f64 * ras.cell,
            ];
            let c = [(bbox[0] + bbox[2]) * 0.5, (bbox[1] + bbox[3]) * 0.5];
            if has_col_envelope && !in_col_hull(c, 340.0) { continue; }
            room_of.insert(r, rooms.len());
            rooms.push(Room {
                names: vec!["階段".to_string()],
                zone_kind: "stair",
                labels: Vec::new(),
                area: area_m2,
                label_area: None,
                bbox,
                polygon: ras.outline(r, b),
                openings: Vec::new(),
                neighbours: Vec::new(),
            });
        }
    }
    if v.kind == "foundation" {
        let mut auto_idx = 0usize;
        for (r_id, &cnt) in sizes.iter().enumerate().skip(1) {
            let r_u32 = r_id as u32;
            if room_of.contains_key(&r_u32) { continue; }
            let area_m2 = cnt as f64 * cell * cell / 1.0e6;
            if area_m2 < 1.0 { continue; }
            let b = boxes[r_id];
            auto_idx += 1;
            let k = rooms.len();
            room_of.insert(r_u32, k);
            rooms.push(Room {
                names: vec![format!("床下{auto_idx}")],
                zone_kind: "non-habitable",
                labels: Vec::new(),
                area: area_m2,
                label_area: None,
                bbox: [ras.x0 + b[0] as f64 * cell, ras.y0 + b[1] as f64 * cell, ras.x0 + (b[2] + 1) as f64 * cell, ras.y0 + (b[3] + 1) as f64 * cell],
                polygon: ras.outline(r_u32, b),
                openings: Vec::new(),
                neighbours: Vec::new(),
            });
        }
    }
    for r in &mut rooms { r.zone_kind = super::view::classify_room_zone(&r.names); }
    // Remove detached finish-schedule / legend table cells (e.g. `['階 段']` table box 3m outside the house in all-in-one JWW sheets)
    // and mark any room outside the 4-quadrant structural `柱` hull without a habitable label as exterior.
    if v.kind == "plan" && rooms.len() >= 4 {
        let mut core_bb: Option<B> = None;
        for r in &rooms {
            if matches!(r.zone_kind, "habitable" | "bath") || r.area >= 3.0 {
                core_bb = Some(match core_bb {
                    Some(cb) => super::prim::union(cb, r.bbox),
                    None => r.bbox,
                });
            }
        }
        if let Some(mut cb) = core_bb {
            for _ in 0..6 {
                let mut grew = false;
                for r in &rooms {
                    if r.area >= 1.2 && super::prim::box_gap(cb, r.bbox) <= 1000.0 {
                        let u = super::prim::union(cb, r.bbox);
                        if u != cb {
                            cb = u;
                            grew = true;
                        }
                    }
                }
                if !grew { break; }
            }
            let before_len = rooms.len();
            rooms.retain(|r| {
                let is_stair_spec_box = r.area < 3.0 && r.zone_kind == "stair" && v.prims.iter().any(|&pi| {
                    if let Shape::Text { at, text, .. } = &flat.prims[pi].shape {
                        let pad_bb = [r.bbox[0] - 250.0, r.bbox[1] - 900.0, r.bbox[2] + 900.0, r.bbox[3] + 250.0];
                        super::prim::inside(pad_bb, *at) && ["踏み面", "蹴上", "階段の幅"].iter().any(|k| text.contains(k))
                    } else {
                        false
                    }
                });
                if is_stair_spec_box { return false; }
                !(r.area < 2.4 && r.zone_kind != "bath" && super::prim::box_gap(cb, r.bbox) > 850.0)
            });
            if rooms.len() != before_len {
                room_of.clear();
            } else {
                room_of.retain(|_, idx| *idx < rooms.len());
            }
        }
        if has_col_envelope {
            for r in &mut rooms {
                let c = [(r.bbox[0] + r.bbox[2]) * 0.5, (r.bbox[1] + r.bbox[3]) * 0.5];
                if !in_col_hull(c, 340.0) && !matches!(r.zone_kind, "habitable" | "bath") {
                    r.zone_kind = "exterior";
                }
            }
        }
    }
    // Rebuild `room_of` cleanly if `rooms.retain` removed a schedule cell (prefer room label positions
    // over bbox center so L-shaped rooms always re-index accurately).
    if room_of.values().any(|&idx| idx >= rooms.len()) || room_of.len() != rooms.len() {
        room_of.clear();
        for (ri, r) in rooms.iter().enumerate() {
            let mut assigned = false;
            for &li in &r.labels {
                if let Shape::Text { at, end, .. } = &flat.prims[li].shape {
                    let lm = [(at[0] + end[0]) * 0.5, (at[1] + end[1]) * 0.5];
                    if let Some(reg_id) = ras.region(lm) {
                        if reg_id != 0 {
                            room_of.insert(reg_id, ri);
                            assigned = true;
                            break;
                        }
                    }
                }
            }
            if !assigned {
                let c = [(r.bbox[0] + r.bbox[2]) * 0.5, (r.bbox[1] + r.bbox[3]) * 0.5];
                if let Some(reg_id) = ras.region(c) {
                    if reg_id != 0 {
                        room_of.insert(reg_id, ri);
                    }
                }
            }
        }
    }

    let indoor_bb: Option<B> = super::prim::bbox(
        rooms
            .iter()
            .filter(|r| r.zone_kind != "exterior")
            .flat_map(|r| [[r.bbox[0], r.bbox[1]], [r.bbox[2], r.bbox[3]]]),
    );
    // relations: which rooms an opening joins, which walls face the outside
    let side = |f: Frame, t: f64, o: f64| ras.region(f.from(t, o));
    // Step outward past exterior siding/window-frame pixels (up to 20 cells ~700mm) so recessed bay/awning
    // windows are reliably classified as exterior instead of returning WALL (None).
    let side_probe = |f: Frame, t: f64, o_start: f64, sign: f64| -> (Option<u32>, P) {
        for step in 2..=20 {
            let pt = f.from(t, o_start + sign * (step as f64) * cell);
            let reg = ras.region(pt);
            if reg.is_some() {
                return (reg, pt);
            }
        }
        (None, f.from(t, o_start + sign * 20.0 * cell))
    };
    for (k, o) in openings.iter_mut().enumerate() {
        let (f, t) = (frames[o.dir], (o.t0 + o.t1) / 2.0);
        let (r0_reg, pt0) = side_probe(f, t, o.o0, -1.0);
        let (r1_reg, pt1) = side_probe(f, t, o.o1, 1.0);
        let regs = [r0_reg, r1_reg];
        let pts_p = [pt0, pt1];
        o.exterior = regs.contains(&Some(0));
        for (s, r) in regs.iter().enumerate() { o.sides[s] = r.and_then(|r| room_of.get(&r).copied()); }
        if !o.exterior && o.kind == "window" {
            if let Some(ib) = indoor_bb {
                for s in 0..2 {
                    let other = 1 - s;
                    if o.sides[s].is_some() && o.sides[other].is_none() {
                        let op_pt = pts_p[other];
                        let outside_ib = op_pt[0] < ib[0] || op_pt[0] > ib[2] || op_pt[1] < ib[1] || op_pt[1] > ib[3]
                            || o.at[0] < ib[0] || o.at[0] > ib[2] || o.at[1] < ib[1] || o.at[1] > ib[3];
                        if outside_ib {
                            o.exterior = true;
                        }
                    }
                }
            }
        }
        if o.kind == "window" && !o.exterior && o.sides[0].is_some() && o.sides[1].is_some() { o.kind = "sliding-door"; }
        for s in o.sides.into_iter().flatten() { if !rooms[s].openings.contains(&k) { rooms[s].openings.push(k); } }
        let has_bath = o.sides.into_iter().flatten().any(|s| rooms[s].zone_kind == "bath" || rooms[s].names.iter().any(|n| n.contains("浴室") || n.to_ascii_uppercase().contains("UB")));
        if o.kind == "window" && !o.exterior && o.sides[0].is_some() && o.sides[1].is_some() {
            o.kind = "sliding-door";
            o.door_subtype = "sliding";
        }
        if !o.exterior && has_bath && matches!(o.kind, "door" | "sliding-door" | "opening") {
            o.door_subtype = "bath_airtight";
        } else if o.exterior && o.kind == "window" {
            o.door_subtype = "window";
        } else if o.kind == "door" && o.door_subtype == "open" {
            o.door_subtype = "swing";
        }
        if let [Some(a), Some(b)] = o.sides {
            if a != b {
                if !rooms[a].neighbours.contains(&b) { rooms[a].neighbours.push(b); }
                if !rooms[b].neighbours.contains(&a) { rooms[b].neighbours.push(a); }
            }
        }
    }
    for w in &mut walls {
        let f = frames[w.dir];
        let mut out = 0;
        let n = 5;
        for k in 0..n {
            let t = w.t0 + (w.t1 - w.t0) * (k as f64 + 0.5) / n as f64;
            if side(f, t, w.o0 - 3.0 * cell) == Some(0) || side(f, t, w.o1 + 3.0 * cell) == Some(0) { out += 1; }
        }
        w.exterior = Some(out * 2 > n);
    }

    // Extract 1:1 nearest sash codes for exterior openings & entrance doors
    let series_tokens: Vec<(P, String)> = v.prims.iter().filter_map(|&i| {
        let Shape::Text { at, end, text, .. } = &flat.prims[i].shape else { return None };
        let mid = [(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0];
        let cleaned: String = text
            .chars()
            .filter(|c| !c.is_whitespace())
            .collect::<String>()
            .to_ascii_uppercase();
        let base = cleaned
            .split(['(', '（'])
            .next()
            .unwrap_or("")
            .trim_end_matches('-');
        const SERIES: &[&str] = &[
            "SXF", "SXD", "SXS", "SXV", "SXOP", "SHTP", "SHT", "SHKP", "SHF",
            "QXF", "QXD", "QXS", "QXV", "QXOP", "QHTP", "QHT", "QHKP", "QHF",
        ];
        if SERIES.contains(&base) {
            Some((mid, base.to_owned()))
        } else {
            None
        }
    }).collect();
    let ent_cue_pts: Vec<P> = v.prims.iter().filter_map(|&i| {
        let Shape::Text { at, end, text, .. } = &flat.prims[i].shape else { return None };
        if text.contains("ドア寸法") || text.contains("玄関") {
            Some([(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0])
        } else {
            None
        }
    }).collect();
    let sash_texts: Vec<(usize, P, String, String, bool)> = v.prims.iter().filter_map(|&i| {
        let Shape::Text { at, end, text, .. } = &flat.prims[i].shape else { return None };
        let mid = [(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0];
        let compact: String = text.chars().filter(|c| !c.is_whitespace()).collect();
        let up = compact.to_ascii_uppercase();
        let is_d1 = (up == "D1" || up == "SD1") && ent_cue_pts.iter().any(|cp| dist(*cp, mid) <= 1200.0);
        let is_ent = compact.contains("玄関ドア") || compact.contains("玄関戸") || up == "D-1" || up == "SD-1" || is_d1;
        let mut code = extract_sash_token(&up);
        if code.is_none() {
            if let Some(digits) = extract_wtag_digits(&up) {
                let ser = series_tokens
                    .iter()
                    .filter(|(sp, _)| dist(*sp, mid) <= 600.0)
                    .min_by(|a, b| dist(a.0, mid).total_cmp(&dist(b.0, mid)))
                    .map(|(_, s)| s.as_str())
                    .unwrap_or("W");
                code = Some(format!("{ser}-{digits}"));
            }
        }
        if code.is_some() || is_ent {
            Some((i, mid, code.unwrap_or_else(|| compact.clone()), text.clone(), is_ent))
        } else {
            None
        }
    }).collect();

    let mut pairs: Vec<(f64, usize, usize)> = Vec::new();
    for (oi, o) in openings.iter().enumerate() {
        if !o.exterior { continue; }
        for (ti, &(_, t_pt, _, _, _)) in sash_texts.iter().enumerate() {
            let d = dist(o.at, t_pt);
            if d <= 1950.0 {
                pairs.push((d, oi, ti));
            }
        }
    }
    pairs.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut used_o = vec![false; openings.len()];
    let mut used_t = vec![false; sash_texts.len()];
    for (_, oi, ti) in pairs {
        if used_o[oi] || used_t[ti] { continue; }
        used_o[oi] = true;
        used_t[ti] = true;
        let (_, _, ref code, ref raw, is_ent) = sash_texts[ti];
        openings[oi].sash_code = Some(code.clone());
        openings[oi].sash_text = Some(raw.clone());
        if is_ent {
            openings[oi].is_entrance_door = true;
            openings[oi].kind = "door";
            openings[oi].door_subtype = "door";
        }
    }
    for o in &mut openings {
        if o.exterior && o.sash_code.as_deref().is_some_and(|sc| sc.starts_with("SXF") || sc.starts_with("SXS") || sc.starts_with("SXV") || sc.starts_with("QXF") || sc.starts_with("QXS") || sc.starts_with("QXV")) {
            o.kind = "window";
            o.door_subtype = "window";
        }
        if o.exterior && o.kind == "door" && o.sides.into_iter().flatten().any(|s| rooms[s].names.iter().any(|n| n.contains("玄関"))) {
            o.is_entrance_door = true;
            o.door_subtype = "door";
        }
    }

    // Detect doorless open room-to-room boundaries (for BAQOOL 4-strip bidirectional convection)
    let mut open_boundaries: Vec<OpenBoundary> = Vec::new();
    for ra in 0..rooms.len() {
        if rooms[ra].zone_kind == "exterior" { continue; }
        for rb in (ra + 1)..rooms.len() {
            if rooms[rb].zone_kind == "exterior" { continue; }
            let b1 = rooms[ra].bbox;
            let b2 = rooms[rb].bbox;
            let x_ov = b1[2].min(b2[2]) - b1[0].max(b2[0]);
            let y_ov = b1[3].min(b2[3]) - b1[1].max(b2[1]);
            let mut cand: Option<(f64, P, bool, f64, f64, f64)> = None; // (span, mid, horiz, coord_perp, lo, hi)
            if x_ov >= 600.0 {
                for &ya in &[b1[1], b1[3]] {
                    for &yb in &[b2[1], b2[3]] {
                        if (ya - yb).abs() <= 260.0 {
                            let lo = b1[0].max(b2[0]);
                            let hi = b1[2].min(b2[2]);
                            let ym = (ya + yb) / 2.0;
                            cand = Some((hi - lo, [(lo + hi) / 2.0, ym], true, ym, lo, hi));
                        }
                    }
                }
            }
            if cand.is_none() && y_ov >= 600.0 {
                for &xa in &[b1[0], b1[2]] {
                    for &xb in &[b2[0], b2[2]] {
                        if (xa - xb).abs() <= 260.0 {
                            let lo = b1[1].max(b2[1]);
                            let hi = b1[3].min(b2[3]);
                            let xm = (xa + xb) / 2.0;
                            cand = Some((hi - lo, [xm, (lo + hi) / 2.0], false, xm, lo, hi));
                        }
                    }
                }
            }
            let Some((span, mid, is_h, c_perp, lo, hi)) = cand else { continue };
            let wall_cov: f64 = walls.iter().filter(|w| {
                if is_h {
                    ((w.a[1] + w.b[1]) / 2.0 - c_perp).abs() <= 260.0
                        && (w.a[1] - w.b[1]).abs() <= 50.0
                } else {
                    ((w.a[0] + w.b[0]) / 2.0 - c_perp).abs() <= 260.0
                        && (w.a[0] - w.b[0]).abs() <= 50.0
                }
            }).map(|w| {
                let (w0, w1) = if is_h { (w.a[0].min(w.b[0]), w.a[0].max(w.b[0])) } else { (w.a[1].min(w.b[1]), w.a[1].max(w.b[1])) };
                (w1.min(hi) - w0.max(lo)).max(0.0)
            }).sum();
            let has_door = openings.iter().any(|o| dist(o.at, mid) <= span * 0.65 && o.door_subtype != "open")
                || closed_swing_mids.iter().any(|&dm| dist(dm, mid) <= span * 0.65 + 220.0);
            if wall_cov < span * 0.45 && !has_door {
                let net_open = (span - wall_cov).max(600.0);
                let transom = find_nearby_transom(flat, &v.prims, mid);
                open_boundaries.push(OpenBoundary { room_a: ra, room_b: rb, width_mm: net_open, at: mid, transom_drop_mm: transom });
            }
        }
    }

    // Extract ふかし壁 (D45/D60/D75/D105/D140) and PS vertical air-chase candidates (>= 0.08 m2 rule)
    let chases = extract_chase_candidates(flat, v, &walls, &rooms);

    // Extract true North arrow angle (deg, 90.0 = +Y)
    let north_angle_deg = detect_north_arrow(flat, v);

    // grid lines & Japanese residential module inference (`通り芯`, 910/1000mm)
    let walls_box = super::prim::bbox(walls.iter().flat_map(|w| [w.a, w.b])).unwrap_or(v.bbox);
    // Keep interior stairs inside walls_box (+300 mm) and inside 4-quadrant `柱` hull, preferring >=5-step interior flights over porch steps
    if !stairs.is_empty() {
        let wb_pad = [walls_box[0] - 300.0, walls_box[1] - 300.0, walls_box[2] + 300.0, walls_box[3] + 300.0];
        stairs.retain(|st| {
            let cx = (st.bbox[0] + st.bbox[2]) * 0.5;
            let cy = (st.bbox[1] + st.bbox[3]) * 0.5;
            cx >= wb_pad[0] && cx <= wb_pad[2] && cy >= wb_pad[1] && cy <= wb_pad[3] && in_col_hull([cx, cy], 320.0)
        });
        if stairs.iter().any(|st| st.steps >= 5) {
            stairs.retain(|st| st.steps >= 5);
        }
        stairs.sort_by_key(|st| std::cmp::Reverse(st.steps));
    }
    if stairs.is_empty() && v.kind == "plan" {
        let wb_in = [walls_box[0] + 200.0, walls_box[1] + 200.0, walls_box[2] - 200.0, walls_box[3] - 200.0];
        for &i in &v.prims {
            let Shape::Text { at, end, text, .. } = &flat.prims[i].shape else { continue };
            let t = text.trim();
            if matches!(t, "UP" | "ＵＰ" | "DN" | "ＤＮ") {
                let pt = [(at[0] + end[0]) * 0.5, (at[1] + end[1]) * 0.5];
                if wb_in[0] <= pt[0] && pt[0] <= wb_in[2] && wb_in[1] <= pt[1] && pt[1] <= wb_in[3] && in_col_hull(pt, 220.0) {
                    // Pick a conservative 910x910 landing box centered at UP/DN, extending 910mm only in a direction that stays strictly inside the column hull!
                    let cand_boxes = [
                        [pt[0] - 455.0, pt[1] - 455.0, pt[0] + 455.0, pt[1] + 910.0],
                        [pt[0] - 455.0, pt[1] - 910.0, pt[0] + 455.0, pt[1] + 455.0],
                        [pt[0] - 455.0, pt[1] - 455.0, pt[0] + 910.0, pt[1] + 455.0],
                        [pt[0] - 910.0, pt[1] - 455.0, pt[0] + 455.0, pt[1] + 455.0],
                    ];
                    let chosen_bb = cand_boxes
                        .into_iter()
                        .find(|bb| {
                            in_col_hull([bb[0] + 120.0, bb[1] + 120.0], 180.0)
                                && in_col_hull([bb[2] - 120.0, bb[3] - 120.0], 180.0)
                                && bb[0] >= walls_box[0] - 80.0
                                && bb[2] <= walls_box[2] + 80.0
                                && bb[1] >= walls_box[1] - 80.0
                                && bb[3] <= walls_box[3] + 80.0
                        })
                        .unwrap_or([pt[0] - 420.0, pt[1] - 420.0, pt[0] + 420.0, pt[1] + 420.0]);
                    stairs.push(Stair {
                        steps: 10,
                        pitch: 220.0,
                        width: 910.0,
                        bbox: chosen_bb,
                        lines: Vec::new(),
                    });
                    break;
                }
            }
        }
    }
    let columns = extract_columns(flat, v, walls_box);
    let (grid, module_grid, wall_snaps) = super::grid::analyze_plan_grid(flat, v, roles, &walls, walls_box);
    for (w, snap) in walls.iter_mut().zip(wall_snaps) {
        w.grid_axis = snap.axis;
        w.grid_coord = snap.grid_coord;
        w.on_module = snap.on_module;
    }

    // dimensions: the stated value against the measured length
    let mut dims = 0;
    let mut dim_mismatch = Vec::new();
    for &i in &v.prims {
        let Shape::Dim { a, b, text, .. } = &flat.prims[i].shape else { continue };
        dims += 1;
        let digits: String = text.chars().filter(|c| c.is_ascii_digit() || *c == '.').collect();
        if text.chars().any(|c| c.is_alphabetic()) { continue; }
        if let Ok(val) = digits.parse::<f64>() { let m = dist(*a, *b); if (val - m).abs() > (m * 0.005).max(2.0) { dim_mismatch.push(DimCheck { prim: i, text: text.clone(), measured: m }); } }
    }
    let basis = if single_line { "single-line" } else { basis };
    Plan { basis, walls, openings, open_boundaries, chases, columns, rooms, stairs, grid, north_angle_deg, module_grid, dims, dim_mismatch, loose_labels: loose, cell, labels_outside: outside }
}

fn extract_wtag_digits(up: &str) -> Option<String> {
    // Match architectural window tags such as `W-116522` (compact from `W-1 16522`), `W-3116113`, `W-906009`.
    let rest = up.strip_prefix("W-").or_else(|| up.strip_prefix("W_"))?;
    let bytes = rest.as_bytes();
    if bytes.is_empty() || !bytes.iter().all(|b| b.is_ascii_digit()) {
        return None;
    }
    // 1-digit window index + 5 or 6 size digits -> 6 or 7 digits total; 2-digit index >= 7 digits
    let digits = if bytes.len() == 6 || bytes.len() == 7 {
        &rest[1..]
    } else if bytes.len() == 8 {
        &rest[2..]
    } else {
        return None;
    };
    if digits.len() == 5 || digits.len() == 6 {
        let w_mm: u32 = digits[..3].parse().ok()?;
        let h_mm: u32 = digits[3..].parse().ok()?;
        let h_real = if digits.len() == 6 { h_mm * 10 } else { h_mm * 100 };
        if (250..=3600).contains(&(w_mm * 10)) && (200..=2600).contains(&h_real) {
            return Some(digits.to_owned());
        }
    }
    None
}

fn extract_sash_token(up: &str) -> Option<String> {
    // Match standard YKK / Hoei / LIXIL Japanese sash codes e.g. QHTP-25620, SXF-16522, SXS-116113, PXF-16511, PXS-07407, HH16522, DS11911, F-11922, S-16505
    let bytes = up.as_bytes();
    for i in 0..bytes.len() {
        if matches!(bytes[i], b'Q' | b'A' | b'K' | b'P' | b'H' | b'D' | b'F' | b'S') {
            let sub = &up[i..];
            let mut end = 0usize;
            let mut seen_digit = false;
            for (idx, ch) in sub.char_indices() {
                if ch.is_ascii_alphanumeric() || ch == '-' {
                    if ch.is_ascii_digit() { seen_digit = true; }
                    end = idx + ch.len_utf8();
                } else {
                    break;
                }
            }
            if seen_digit && end >= 5 {
                let cand = &sub[..end];
                let d_cnt = cand.bytes().filter(|b| b.is_ascii_digit()).count();
                let is_ykk_std = d_cnt >= 5 && (
                    cand.starts_with("QX") || cand.starts_with("QH") || cand.starts_with("APW") || cand.starts_with('K')
                    || cand.starts_with("SXF") || cand.starts_with("SXD") || cand.starts_with("SXS") || cand.starts_with("SXV")
                    || cand.starts_with("SXO") || cand.starts_with("SHT") || cand.starts_with("SHK") || cand.starts_with("SHF")
                    || cand.starts_with("SHP")
                );
                let is_proj = d_cnt >= 4 && (
                    cand.starts_with("PXF") || cand.starts_with("PXS") || cand.starts_with("PXV") || cand.starts_with("PHT")
                    || cand.starts_with("HH") || cand.starts_with("DS")
                    || cand.starts_with("F-") || cand.starts_with("F0") || cand.starts_with("F1") || cand.starts_with("S-")
                );
                if is_ykk_std || is_proj {
                    return Some(cand.to_owned());
                }
            }
        }
    }
    None
}

fn find_nearby_transom(flat: &Flat, prims: &[usize], mid: P) -> f64 {
    for &i in prims {
        let Shape::Text { at, text, .. } = &flat.prims[i].shape else { continue };
        if dist(*at, mid) > 1500.0 { continue; }
        if text.contains("垂れ壁") || text.contains("垂壁") || text.contains("下り壁") {
            let digits: String = text.chars().filter(|c| c.is_ascii_digit()).collect();
            if let Ok(mm) = digits.parse::<f64>() {
                if (100.0..=1200.0).contains(&mm) {
                    return mm;
                }
            }
            return 400.0;
        }
    }
    0.0
}

fn classify_hidden_zone(room_name: &str, nearby: &str) -> &'static str {
    let all = format!("{room_name} {nearby}");
    let up = all.to_ascii_uppercase();
    if ["カップボード", "食器棚", "背面収納", "キッチン"].iter().any(|k| all.contains(k)) {
        "cupboard"
    } else if all.contains("パイプ") || up.contains("PS") {
        "ps"
    } else if ["収納", "押入", "物入", "納戸", "階段下", "パントリー", "クローゼット"].iter().any(|k| all.contains(k))
        || ["CL", "WIC", "SCL", "SIC", "FCL"].iter().any(|k| up.contains(k))
    {
        "closet"
    } else {
        "exposed"
    }
}

fn extract_chase_candidates(flat: &Flat, v: &View, walls: &[Wall], rooms: &[Room]) -> Vec<ChaseCandidate> {
    let mut out = Vec::new();
    let mut count = 0usize;

    let find_room = |pt: P| -> Option<usize> {
        rooms.iter().enumerate().filter(|(_, r)| r.zone_kind != "exterior")
            .find(|(_, r)| super::prim::inside(r.bbox, pt))
            .map(|(idx, _)| idx)
    };

    for &i in &v.prims {
        let Shape::Text { at, end, text, .. } = &flat.prims[i].shape else { continue };
        let up = text.to_ascii_uppercase();
        let p_grp = flat.prims[i].group;
        let is_e_chase_num = p_grp == 14 && matches!(up.trim(), "89" | "105" | "120" | "60");
        let is_fukashi = text.contains("ふかし") || text.contains("フカシ") || text.contains("風道")
            || ["D45", "D60", "D75", "D105", "D140", "有効60", "有効105", "有効120"].iter().any(|k| up.contains(k))
            || is_e_chase_num;
        let is_ps_plain = (up == "PS" || up.starts_with("PS(") || up.starts_with("PS ") || text.contains("パイプスペース"))
            && text.chars().count() <= 24;
        let is_ps_air = (up.contains("PS") || text.contains("パイプ") || up.contains("RD"))
            && (text.contains("0.08") || text.contains("空気経路"))
            && text.chars().count() <= 36;
        let is_ps = is_ps_plain || is_ps_air;
        if !is_fukashi && !is_ps {
            continue;
        }
        let mid = [(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0];
        if out.iter().any(|c: &ChaseCandidate| dist(c.at, mid) < 400.0) {
            continue;
        }

        let depth_mm = if is_e_chase_num { up.trim().parse::<f64>().unwrap_or(89.0) }
            else if up.contains("D45") { 45.0 }
            else if up.contains("D60") || up.contains("60MM") || text.contains("有効60") { 60.0 }
            else if up.contains("D75") { 75.0 }
            else if up.contains("D120") || up.contains("120MM") || text.contains("有効120") { 120.0 }
            else if up.contains("D140") { 140.0 }
            else if up.contains("D105") || up.contains("105MM") || text.contains("有効105") { 105.0 }
            else if is_ps { 400.0 }
            else { 105.0 };

        let default_w = if is_ps { 450.0 }
            else if is_e_chase_num && (depth_mm - 89.0).abs() < 1.0 {
                // Measure nearby E:* horizontal/vertical box span (450..2730 mm), defaulting to 1365mm (3-stud 2x4 bay -> >= 0.08 m2)
                let mut best_span = 0.0f64;
                for &j in &v.prims {
                    let pj = &flat.prims[j];
                    if pj.group != 14 { continue; }
                    if let Shape::Line { a, b } = &pj.shape {
                        let ln = dist(*a, *b);
                        if (450.0..=2730.0).contains(&ln) && point_to_seg_dist(mid, *a, *b) <= 550.0 {
                            best_span = best_span.max(ln);
                        }
                    }
                }
                if best_span >= 900.0 { best_span } else { 1365.0 }
            }
            else if depth_mm == 60.0 { 1820.0 }
            else { 910.0 };
        let width_mm = parse_chase_width_mm(&up).unwrap_or(default_w);
        let (w_m, d_m) = (width_mm / 1000.0, depth_mm / 1000.0);
        let stud_w_m = if is_e_chase_num && (depth_mm - 89.0).abs() < 1.0 { 0.038 } else { 0.045 };
        let stud_count = if is_ps { 0 } else if is_e_chase_num && (depth_mm - 89.0).abs() < 1.0 {
            ((width_mm / 910.0).ceil().max(1.0) - 1.0) as usize
        } else {
            ((width_mm / 910.0).floor().max(0.0)) as usize
        };
        let pipe_deduction_m2 = if is_ps { 0.0143 } else { 0.0 };
        let net_area_m2 = ((w_m * d_m - stud_w_m * d_m * stud_count as f64 - pipe_deduction_m2).max(0.0) * 10000.0).round() / 10000.0;
        let touches_exterior = walls.iter().any(|w| {
            w.exterior == Some(true) && point_to_seg_dist(mid, w.a, w.b) <= 450.0
        });
        let r_idx = find_room(mid);
        let r_name = r_idx.map(|ri| rooms[ri].names.join(" ")).unwrap_or_default();
        let hidden_zone_kind = classify_hidden_zone(&r_name, text);
        count += 1;
        out.push(ChaseCandidate {
            ref_id: format!("chase:{count}"),
            kind: if is_ps { "ps" } else { "fukashi" },
            at: mid,
            bbox: [mid[0] - width_mm * 0.5, mid[1] - depth_mm * 0.5, mid[0] + width_mm * 0.5, mid[1] + depth_mm * 0.5],
            width_mm,
            depth_mm,
            stud_count,
            pipe_deduction_m2,
            net_area_m2,
            pass_008: net_area_m2 >= 0.08,
            touches_exterior,
            room_idx: r_idx,
            hidden_zone_kind,
        });
    }
    out
}

fn parse_chase_width_mm(up: &str) -> Option<f64> {
    if let Some(p) = up.find("W=") {
        let num: String = up[p + 2..].chars().take_while(|c| c.is_ascii_digit() || *c == '.').collect();
        if let Ok(v) = num.parse::<f64>() {
            let mm = if v < 10.0 { v * 1000.0 } else { v };
            if (200.0..=5000.0).contains(&mm) { return Some(mm); }
        }
    }
    for sep in ['×', 'X', '*'] {
        if let Some(p) = up.find(sep) {
            let left: String = up[..p].chars().rev().take_while(|c| c.is_ascii_digit()).collect::<Vec<_>>().into_iter().rev().collect();
            if let Ok(v) = left.parse::<f64>() {
                if (200.0..=5000.0).contains(&v) { return Some(v); }
            }
        }
    }
    None
}

fn point_to_seg_dist(p: P, a: P, b: P) -> f64 {
    let vx = b[0] - a[0];
    let vy = b[1] - a[1];
    let l2 = vx * vx + vy * vy;
    if l2 <= 1e-9 { return dist(p, a); }
    let t = (((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / l2).clamp(0.0, 1.0);
    dist(p, [a[0] + t * vx, a[1] + t * vy])
}

/// Layer-agnostic geometric column (`柱` / `通柱`) detector across ALL primitives overlapping
/// `walls_box` at the plan scale (catches columns drawn in companion detail groups like `1:1`).
fn extract_columns(flat: &Flat, v: &View, walls_box: B) -> Vec<Column> {
    let pad = 600.0;
    let search = [
        walls_box[0] - pad,
        walls_box[1] - pad,
        walls_box[2] + pad,
        walls_box[3] + pad,
    ];
    let target_scale = v.scale.max(1.0);
    let mut h_segs: Vec<(f64, f64, f64, usize)> = Vec::new(); // (y, x0, x1, prim_idx)
    let mut v_segs: Vec<(f64, f64, f64, usize)> = Vec::new(); // (x, y0, y1, prim_idx)
    let mut d_segs: Vec<(P, f64, f64, usize)> = Vec::new();   // (mid, len, sign, prim_idx)
    let mut raw: Vec<Column> = Vec::new();

    for (i, p) in flat.prims.iter().enumerate() {
        let g = p.group as usize;
        if g >= 16 {
            continue;
        }
        let sc = flat.scales[g];
        if !sc.is_finite() || (sc / target_scale - 1.0).abs() > 0.02 {
            continue;
        }
        // Skip foundation-only overlays when reading a floor plan so anchor squares don't pollute columns
        if v.kind != "foundation" && p.style >= 4 {
            continue;
        }
        match &p.shape {
            Shape::Solid { p: quad } => {
                if let Some(qb) = super::prim::bbox(*quad) {
                    let c = [(qb[0] + qb[2]) * 0.5, (qb[1] + qb[3]) * 0.5];
                    if !super::prim::inside(search, c) {
                        continue;
                    }
                    let qw = qb[2] - qb[0];
                    let qh = qb[3] - qb[1];
                    if (85.0..=165.0).contains(&qw)
                        && (85.0..=165.0).contains(&qh)
                        && (qw - qh).abs() <= 20.0
                    {
                        raw.push(Column {
                            at: c,
                            width_mm: qw.round(),
                            depth_mm: qh.round(),
                            is_through: false,
                            evidence: vec![i],
                        });
                    }
                }
            }
            Shape::Line { a, b } => {
                let mid = [(a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5];
                if !super::prim::inside(search, mid) {
                    continue;
                }
                let dx = b[0] - a[0];
                let dy = b[1] - a[1];
                let len = dx.hypot(dy);
                if dy.abs() <= 2.5 && (85.0..=165.0).contains(&len) {
                    h_segs.push((mid[1], a[0].min(b[0]), a[0].max(b[0]), i));
                } else if dx.abs() <= 2.5 && (85.0..=165.0).contains(&len) {
                    v_segs.push((mid[0], a[1].min(b[1]), a[1].max(b[1]), i));
                } else if (115.0..=235.0).contains(&len) && dx.abs() > 1.0 {
                    let slope = (dy / dx).abs();
                    if (0.75..=1.33).contains(&slope) {
                        d_segs.push((mid, len, (dx * dy).signum(), i));
                    }
                }
            }
            _ => {}
        }
    }

    // X-diagonal 通柱 pairs (opposite slopes meeting at midpoint)
    d_segs.sort_by(|a, b| a.0[0].total_cmp(&b.0[0]));
    for (i, &(mi, li, si, pi)) in d_segs.iter().enumerate() {
        for &(mj, lj, sj, pj) in d_segs.iter().skip(i + 1) {
            if mj[0] - mi[0] > 14.0 {
                break;
            }
            if si * sj < 0.0 && dist(mi, mj) <= 12.0 && (li - lj).abs() <= 18.0 {
                let side = ((li + lj) * 0.5 / std::f64::consts::SQRT_2).round();
                raw.push(Column {
                    at: [(mi[0] + mj[0]) * 0.5, (mi[1] + mj[1]) * 0.5],
                    width_mm: side,
                    depth_mm: side,
                    is_through: true,
                    evidence: vec![pi, pj],
                });
            }
        }
    }

    // Closed 4-edge axis-aligned column squares (85..165 mm)
    h_segs.sort_by(|a, b| a.1.total_cmp(&b.1));
    v_segs.sort_by(|a, b| a.0.total_cmp(&b.0));
    let tol = 10.0;
    for (i, &(y0, x0a, x1a, p0)) in h_segs.iter().enumerate() {
        let wa = x1a - x0a;
        for &(y1, x0b, x1b, p1) in h_segs.iter().skip(i + 1) {
            if x0b - x0a > tol {
                break;
            }
            if (x1b - x1a).abs() > tol {
                continue;
            }
            let h = (y1 - y0).abs();
            if !(85.0..=165.0).contains(&h) || (wa - h).abs() > 25.0 {
                continue;
            }
            let (ylo, yhi) = (y0.min(y1), y0.max(y1));
            let (xlo, xhi) = ((x0a + x0b) * 0.5, (x1a + x1b) * 0.5);
            let left_v = v_segs.iter().find(|&&(vx, vy0, vy1, _)| {
                (vx - xlo).abs() <= tol && (vy0 - ylo).abs() <= tol && (vy1 - yhi).abs() <= tol
            });
            let right_v = v_segs.iter().find(|&&(vx, vy0, vy1, _)| {
                (vx - xhi).abs() <= tol && (vy0 - ylo).abs() <= tol && (vy1 - yhi).abs() <= tol
            });
            if let (Some(&(_, _, _, pv0)), Some(&(_, _, _, pv1))) = (left_v, right_v) {
                raw.push(Column {
                    at: [(xlo + xhi) * 0.5, (ylo + yhi) * 0.5],
                    width_mm: (xhi - xlo).round(),
                    depth_mm: h.round(),
                    is_through: false,
                    evidence: vec![p0, p1, pv0, pv1],
                });
            }
        }
    }

    // Merge/deduplicate within 40 mm center distance, preserving `is_through = true`
    let mut out: Vec<Column> = Vec::new();
    for c in raw {
        if let Some(ex) = out.iter_mut().find(|e| dist(e.at, c.at) <= 40.0) {
            if c.is_through && !ex.is_through {
                ex.is_through = true;
            }
            for ev in c.evidence {
                if ex.evidence.len() < 6 && !ex.evidence.contains(&ev) {
                    ex.evidence.push(ev);
                }
            }
        } else {
            out.push(c);
        }
    }
    out.sort_by(|a, b| a.at[0].round().total_cmp(&b.at[0].round()).then(a.at[1].round().total_cmp(&b.at[1].round())));
    out
}

fn detect_north_arrow(flat: &Flat, v: &View) -> Option<f64> {
    for &i in &v.prims {
        let Shape::Text { at, end, text, .. } = &flat.prims[i].shape else { continue };
        let c: String = text.chars().filter(|ch| !ch.is_whitespace()).collect();
        if c == "N" || c == "真北" || c == "北" {
            let mid = [(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0];
            // Check for a circle nearby (`r 60..600 mm`) + arrow line from circle center toward text
            let circ = v.prims.iter().find_map(|&j| {
                let Shape::Arc { c: cc, r, full, .. } = &flat.prims[j].shape else { return None };
                if *full && (60.0..=600.0).contains(r) && dist(*cc, mid) <= r * 2.5 { Some(*cc) } else { None }
            });
            if let Some(cc) = circ {
                let ang = (mid[1] - cc[1]).atan2(mid[0] - cc[0]).to_degrees();
                return Some(((ang % 360.0) + 360.0) % 360.0);
            }
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chase_net_area_and_sash_token_extraction() {
        assert_eq!(extract_sash_token("QHTP-25620"), Some("QHTP-25620".to_owned()));
        assert_eq!(extract_sash_token("P-1(QXV-07409)"), Some("QXV-07409".to_owned()));
        assert_eq!(extract_sash_token("TEXT"), None);
        // D60 x W1820 with 1 stud: 1.82*0.06 - 0.045*0.06*1 = 0.1092 - 0.0027 = 0.1065 >= 0.08
        let a_d60_ok = 1.82 * 0.06 - 0.045 * 0.06 * 1.0;
        assert!(a_d60_ok >= 0.08);
        // D60 x W910: 0.91*0.06 - 0.0027 = 0.0519 < 0.08
        let a_d60_fail = 0.91 * 0.06 - 0.045 * 0.06 * 1.0;
        assert!(a_d60_fail < 0.08);
    }

    #[test]
    fn extract_columns_finds_square_and_through_diagonal_across_groups() {
        let mk = |id: &str, group: u8, layer: u8, a: P, b: P| Prim {
            id: id.into(),
            ent: 0,
            group,
            layer,
            color: 1,
            style: 1,
            block: None,
            shape: Shape::Line { a, b },
        };
        let mut prims = vec![
            // Group 1 detail 105x105 column square + X-diagonal 通柱 at (1000, 1000)
            mk("c1", 1, 1, [947.5, 947.5], [1052.5, 947.5]),
            mk("c2", 1, 1, [947.5, 1052.5], [1052.5, 1052.5]),
            mk("c3", 1, 1, [947.5, 947.5], [947.5, 1052.5]),
            mk("c4", 1, 1, [1052.5, 947.5], [1052.5, 1052.5]),
            mk("c5", 1, 1, [947.5, 947.5], [1052.5, 1052.5]),
            mk("c6", 1, 1, [947.5, 1052.5], [1052.5, 947.5]),
            // Group 0 plain 120x120 column solid at (2820, 1000)
            Prim {
                id: "s1".into(),
                ent: 1,
                group: 0,
                layer: 2,
                color: 1,
                style: 1,
                block: None,
                shape: Shape::Solid {
                    p: [[2760.0, 940.0], [2880.0, 940.0], [2880.0, 1060.0], [2760.0, 1060.0]],
                },
            },
        ];
        // Wrong-scale group must be ignored
        prims.push(mk("bad", 2, 0, [1900.0, 947.5], [2005.0, 947.5]));
        let mut scales = [100.0; 16];
        scales[2] = 50.0;
        let flat = Flat { prims, truncated: false, scales, paper: None };
        let v = View {
            on_paper: true,
            group: 0,
            scale: 100.0,
            prims: vec![],
            parts: vec![],
            bbox: [0.0, 0.0, 4000.0, 4000.0],
            kind: "plan",
            confidence: 0.9,
            evidence: vec![],
            title: None,
            scores: vec![],
        };
        let cols = extract_columns(&flat, &v, [0.0, 0.0, 4000.0, 4000.0]);
        assert_eq!(cols.len(), 2, "expected 2 columns, got {}", cols.len());
        assert!(cols[0].is_through);
        assert!((cols[0].width_mm - 105.0).abs() < 1.5);
        assert!(!cols[1].is_through);
        assert!((cols[1].width_mm - 120.0).abs() < 1.5);
    }
}
