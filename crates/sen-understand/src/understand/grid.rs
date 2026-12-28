//! Japanese wooden residential `通り芯` (module grid) extraction and structural module inference.
//!
//! Recognizes explicit `通り芯` bubbles/chain lines (`X1..`, `Y1..`, `A..`, `いろは..`) and infers the
//! underlying Japanese residential module (`910mm` 尺 / `1000mm` メーター / `955mm` 京間 / `900mm`)
//! plus alignment basis (`壁芯` centerline vs `外面` outer face) and wall-to-grid snapping.

use super::layers::LayerRole;
use super::plan::{GridLine, Wall};
use super::prim::{dist, inside, Flat, Prim, Shape, B, P};
use super::view::View;
use std::collections::HashMap;
use std::f64::consts::TAU;

#[derive(Clone, Debug)]
pub struct GridAxis {
    pub axis: char,
    pub pos: f64,
    pub label: String,
    /// `"explicit"` when read from drawing `通り芯` geometry/bubbles, `"inferred"` when synthesized from walls.
    pub source: &'static str,
    pub a: P,
    pub b: P,
    pub prim: Option<usize>,
}

#[derive(Clone, Debug)]
pub struct ModuleGrid {
    pub kind: &'static str,
    pub module_mm: f64,
    pub half_module_mm: f64,
    /// `"centerline"` (壁芯) or `"outer-face"` (外面).
    pub alignment_basis: &'static str,
    pub origin: P,
    pub span_modules: [f64; 2],
    pub confidence: f64,
    pub pitches_x: Vec<f64>,
    pub pitches_y: Vec<f64>,
    pub axes_x: Vec<GridAxis>,
    pub axes_y: Vec<GridAxis>,
    pub off_grid_walls: Vec<usize>,
}

#[derive(Clone, Copy, Debug)]
pub struct WallSnap {
    pub axis: Option<char>,
    pub grid_coord: Option<f64>,
    pub on_module: bool,
}

fn is_grid_label(raw: &str) -> bool {
    let t = raw.trim();
    if t.is_empty() || t.chars().count() > 5 {
        return false;
    }
    let b = t.as_bytes();
    // X1, X12, Y1, A1, B2, etc.
    if (b[0].eq_ignore_ascii_case(&b'X') || b[0].eq_ignore_ascii_case(&b'Y') || b[0].is_ascii_alphabetic())
        && (t.len() == 1 || t[1..].chars().all(|c| c.is_ascii_digit() || c == '\'' || c == '-'))
    {
        return true;
    }
    // 1..99 or い/ろ/は...
    if t.chars().all(|c| c.is_ascii_digit()) && t.len() <= 2 {
        return true;
    }
    const IROHA: &[char] = &[
        'い', 'ろ', 'は', 'に', 'ほ', 'へ', 'と', 'ち', 'り', 'ぬ', 'る', 'を',
        'イ', 'ロ', 'ハ', 'ニ', 'ホ', 'ヘ', 'ト', 'チ', 'リ', 'ヌ',
    ];
    t.chars().count() == 1 && IROHA.contains(&t.chars().next().unwrap())
}

fn extract_explicit_grid(
    flat: &Flat,
    v: &View,
    roles: &[LayerRole],
    walls: &[Wall],
    walls_box: B,
) -> Vec<GridLine> {
    let role: HashMap<(u8, u8), &str> = roles.iter().map(|r| ((r.group, r.layer), r.role)).collect();
    let role_of = |p: &Prim| role.get(&(p.group, p.layer)).copied().unwrap_or("unknown");

    let mut grid: Vec<GridLine> = Vec::new();
    let scale = v.scale.max(1.0);
    let labels: Vec<(P, &str)> = v
        .prims
        .iter()
        .filter_map(|&i| match &flat.prims[i].shape {
            Shape::Text { at, end, text, .. } if (1..=5).contains(&text.chars().count()) => {
                Some(([(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0], text.as_str()))
            }
            _ => None,
        })
        .collect();

    let lines_all: Vec<usize> = v
        .prims
        .iter()
        .copied()
        .filter(|&i| {
            matches!(flat.prims[i].shape, Shape::Line { .. })
                && !["hatch", "insulation", "added-insulation", "dimension", "text"].contains(&role_of(&flat.prims[i]))
        })
        .collect();

    let wb_inner = [
        walls_box[0] + 10.0,
        walls_box[1] + 10.0,
        walls_box[2] - 10.0,
        walls_box[3] - 10.0,
    ];

    // 1. Circle bubble通り芯 symbols
    for &i in &v.prims {
        let Shape::Arc { c, r, full: true, .. } = &flat.prims[i].shape else {
            continue;
        };
        if *r < 1.0 * scale || *r > 14.0 * scale {
            continue;
        }
        let Some(label) = labels
            .iter()
            .filter(|(p, _)| dist(*p, *c) < r * 1.15)
            .min_by(|a, b| dist(a.0, *c).total_cmp(&dist(b.0, *c)))
            .map(|x| x.1.to_owned())
        else {
            continue;
        };
        if inside(wb_inner, *c) && !is_grid_label(&label) {
            continue;
        }

        let mut leader: Option<(usize, P, P)> = None;
        let mut best_len = 0.0;
        for &j in &lines_all {
            let Shape::Line { a, b } = &flat.prims[j].shape else {
                continue;
            };
            for (near, far) in [(*a, *b), (*b, *a)] {
                let d_edge = (dist(near, *c) - r).abs();
                let d_cen = dist(near, *c);
                let len = dist(near, far);
                if (d_edge < r * 0.4 || d_cen < r * 0.5) && dist(far, *c) > r * 1.5 && len > best_len {
                    best_len = len;
                    leader = Some((j, near, far));
                }
            }
        }
        let (axis, pos, a, b, prim) = match leader {
            Some((j, near, far)) => {
                let vertical = (far[0] - near[0]).abs() < (far[1] - near[1]).abs();
                if vertical {
                    ('X', c[0], *c, far, j)
                } else {
                    ('Y', c[1], *c, far, j)
                }
            }
            None => {
                let up_label = label.to_ascii_uppercase();
                let is_x = up_label.starts_with('X')
                    || c[1] < walls_box[1] + 5.0
                    || c[1] > walls_box[3] - 5.0;
                let is_y = up_label.starts_with('Y')
                    || c[0] < walls_box[0] + 5.0
                    || c[0] > walls_box[2] - 5.0;
                if is_x && !up_label.starts_with('Y') {
                    ('X', c[0], *c, [c[0], (walls_box[1] + walls_box[3]) / 2.0], i)
                } else if is_y {
                    ('Y', c[1], *c, [(walls_box[0] + walls_box[2]) / 2.0, c[1]], i)
                } else {
                    ('X', c[0], *c, [c[0], (walls_box[1] + walls_box[3]) / 2.0], i)
                }
            }
        };
        if let Some(existing) = grid
            .iter_mut()
            .find(|g| g.axis == axis && (g.pos - pos).abs() < 15.0)
        {
            if existing.label.is_none() {
                existing.label = Some(label);
            }
        } else {
            grid.push(GridLine {
                axis,
                pos,
                a,
                b,
                label: Some(label),
                prim,
            });
        }
    }

    // 2. Long chain / grid-layer lines + nearby endpoint labels (bubble-less plans)
    let w = (walls_box[2] - walls_box[0]).max(1000.0);
    let h = (walls_box[3] - walls_box[1]).max(1000.0);
    let cand_lines: Vec<usize> = v
        .prims
        .iter()
        .copied()
        .filter(|&i| {
            let p = &flat.prims[i];
            matches!(p.shape, Shape::Line { .. })
                && ((4..=8).contains(&p.style)
                    || (p.style == 9 && p.color == 9)
                    || ["grid", "aux-grid"].contains(&role_of(p)))
        })
        .collect();

    for &i in &cand_lines {
        let Shape::Line { a, b } = &flat.prims[i].shape else {
            continue;
        };
        let dx = (b[0] - a[0]).abs();
        let dy = (b[1] - a[1]).abs();
        let len = dx.hypot(dy);
        let (axis, pos, min_req) = if dx <= dy * 0.02 {
            ('X', (a[0] + b[0]) / 2.0, h * 0.55)
        } else if dy <= dx * 0.02 {
            ('Y', (a[1] + b[1]) / 2.0, w * 0.55)
        } else {
            continue;
        };
        if len < min_req.max(1200.0) {
            continue;
        }
        let near_label = labels
            .iter()
            .filter(|(lp, t)| is_grid_label(t) && (dist(*lp, *a).min(dist(*lp, *b)) <= 14.0 * scale))
            .min_by(|u, vv| {
dist(u.0, *a).min(dist(u.0, *b)).total_cmp(&dist(vv.0, *a).min(dist(vv.0, *b)))
            })
            .map(|x| x.1.to_owned());

        match grid
            .iter_mut()
            .find(|g| g.axis == axis && (g.pos - pos).abs() < 15.0)
        {
            Some(g) => {
                g.a = *a;
                g.b = *b;
                g.prim = i;
                if g.label.is_none() {
                    g.label = near_label;
                }
            }
            None => {
                if !walls.is_empty() || near_label.is_some() {
                    grid.push(GridLine {
                        axis,
                        pos,
                        a: *a,
                        b: *b,
                        label: near_label,
                        prim: i,
                    });
                }
            }
        }
    }

    grid.sort_by(|a, b| a.axis.cmp(&b.axis).then(a.pos.total_cmp(&b.pos)));
    grid
}

#[derive(Clone, Copy)]
struct WallObs {
    idx: usize,
    axis: char,
    center: f64,
    outer: f64,
    weight: f64,
    t0: f64,
    t1: f64,
}

fn circular_phase(samples: &[(f64, f64)], step: f64) -> f64 {
    let mut sx = 0.0f64;
    let mut cy = 0.0f64;
    for &(p, w) in samples {
        let ang = (p / step).rem_euclid(1.0) * TAU;
        sx += w * ang.sin();
        cy += w * ang.cos();
    }
    if sx.hypot(cy) < 1e-9 {
        return 0.0;
    }
    let mean_ang = sx.atan2(cy).rem_euclid(TAU);
    (mean_ang / TAU) * step
}

fn step_residual(pos: f64, phase: f64, step: f64) -> f64 {
    let k = ((pos - phase) / step).round();
    (pos - (phase + k * step)).abs()
}

fn nearest_phase(pos: f64, phase: f64, step: f64) -> f64 {
    let k = ((pos - phase) / step).round();
    phase + k * step
}

pub fn analyze_plan_grid(
    flat: &Flat,
    v: &View,
    roles: &[LayerRole],
    walls: &[Wall],
    walls_box: B,
) -> (Vec<GridLine>, ModuleGrid, Vec<WallSnap>) {
    let explicit = extract_explicit_grid(flat, v, roles, walls, walls_box);
    let mut snaps = vec![
        WallSnap {
            axis: None,
            grid_coord: None,
            on_module: false,
        };
        walls.len()
    ];

    let wb = if walls.is_empty() { v.bbox } else { walls_box };
    let cx = (wb[0] + wb[2]) / 2.0;
    let cy = (wb[1] + wb[3]) / 2.0;

    let mut obs: Vec<WallObs> = Vec::new();
    for (idx, w) in walls.iter().enumerate() {
        let dx = (w.b[0] - w.a[0]).abs();
        let dy = (w.b[1] - w.a[1]).abs();
        let len = dx.hypot(dy).max(1.0);
        if dx <= dy * 0.05 {
            let center = (w.a[0] + w.b[0]) / 2.0;
            let outer = if w.exterior == Some(true) {
                if center >= cx {
                    center + w.thickness / 2.0
                } else {
                    center - w.thickness / 2.0
                }
            } else {
                center
            };
            obs.push(WallObs {
                idx,
                axis: 'X',
                center,
                outer,
                weight: len,
                t0: w.a[1].min(w.b[1]),
                t1: w.a[1].max(w.b[1]),
            });
        } else if dy <= dx * 0.05 {
            let center = (w.a[1] + w.b[1]) / 2.0;
            let outer = if w.exterior == Some(true) {
                if center >= cy {
                    center + w.thickness / 2.0
                } else {
                    center - w.thickness / 2.0
                }
            } else {
                center
            };
            obs.push(WallObs {
                idx,
                axis: 'Y',
                center,
                outer,
                weight: len,
                t0: w.a[0].min(w.b[0]),
                t1: w.a[0].max(w.b[0]),
            });
        }
    }

    // Collect numeric dimension values as additional evidence of grid module
    let mut dim_vals: Vec<f64> = Vec::new();
    for &i in &v.prims {
        if let Shape::Dim { a, b, text, .. } = &flat.prims[i].shape {
            let d = dist(*a, *b);
            if (450.0..=20000.0).contains(&d) && !text.chars().any(|c| c.is_alphabetic()) {
                dim_vals.push(d);
            }
        }
    }

    const CANDIDATES: &[(&str, f64, f64)] = &[
        ("shaku-910", 910.0, 0.025),
        ("meter-1000", 1000.0, 0.015),
        ("kyoma-955", 955.0, 0.005),
        ("kantoma-900", 900.0, 0.0),
    ];

    let mut best_score = -1.0f64;
    let mut best_kind = "shaku-910";
    let mut best_mod = 910.0f64;
    let mut best_basis = "centerline";
    let mut best_px = 0.0f64;
    let mut best_py = 0.0f64;
    let mut best_align_frac = 0.0f64;

    for &(kind, module_mm, prior) in CANDIDATES {
        let half = module_mm / 2.0;
        let qtr = module_mm / 4.0;
        for &basis in &["centerline", "outer-face"] {
            let mut sx_samples: Vec<(f64, f64)> = obs
                .iter()
                .filter(|o| o.axis == 'X')
                .map(|o| (if basis == "centerline" { o.center } else { o.outer }, o.weight))
                .collect();
            let mut sy_samples: Vec<(f64, f64)> = obs
                .iter()
                .filter(|o| o.axis == 'Y')
                .map(|o| (if basis == "centerline" { o.center } else { o.outer }, o.weight))
                .collect();
            for g in &explicit {
                if g.axis == 'X' {
                    sx_samples.push((g.pos, 8000.0));
                } else if g.axis == 'Y' {
                    sy_samples.push((g.pos, 8000.0));
                }
            }
            let px = if sx_samples.is_empty() { 0.0 } else { circular_phase(&sx_samples, half) };
            let py = if sy_samples.is_empty() { 0.0 } else { circular_phase(&sy_samples, half) };

            let mut total_w = 0.0f64;
            let mut hit_w = 0.0f64;
            for &(pos, w) in sx_samples.iter() {
                total_w += w;
                let r_h = step_residual(pos, px, half);
                let r_q = step_residual(pos, px, qtr);
                if r_h <= 14.0 {
                    hit_w += w;
                } else if r_q <= 8.0 {
                    hit_w += w * 0.55;
                }
            }
            for &(pos, w) in sy_samples.iter() {
                total_w += w;
                let r_h = step_residual(pos, py, half);
                let r_q = step_residual(pos, py, qtr);
                if r_h <= 14.0 {
                    hit_w += w;
                } else if r_q <= 8.0 {
                    hit_w += w * 0.55;
                }
            }
            for &dv in &dim_vals {
                total_w += 2500.0;
                if step_residual(dv, 0.0, half) <= 10.0 {
                    hit_w += 2500.0;
                }
            }

            let frac = if total_w > 0.0 { hit_w / total_w } else { 0.5 };
            // Slight bias toward centerline if score tie
            let basis_bias = if basis == "centerline" { 0.005 } else { 0.0 };
            let score = frac + prior + basis_bias;
            if score > best_score {
                best_score = score;
                best_kind = kind;
                best_mod = module_mm;
                best_basis = basis;
                best_px = px;
                best_py = py;
                best_align_frac = frac;
            }
        }
    }

    let half_mod = best_mod / 2.0;
    let qtr_mod = best_mod / 4.0;
    let confidence = ((best_align_frac * 100.0).round() / 100.0).clamp(0.1, 0.99);

    // Anchor origin: explicit X0/X1 or leftmost explicit X grid line; else wall bound snapped to phase
    let find_origin = |axis: char, wb_min: f64, phase: f64| -> f64 {
        let mut ex: Vec<&GridLine> = explicit.iter().filter(|g| g.axis == axis).collect();
        ex.sort_by(|a, b| a.pos.total_cmp(&b.pos));
        for g in &ex {
            if let Some(lbl) = &g.label {
                let u = lbl.trim().to_ascii_uppercase();
                if u == "X0" || u == "X1" || u == "Y0" || u == "Y1" || u == "1" || u == "A" || lbl == "い" || lbl == "イ" {
                    return g.pos;
                }
            }
        }
        if let Some(first) = ex.iter().find(|g| g.label.is_some()).or_else(|| ex.first()) {
            return first.pos;
        }
        nearest_phase(wb_min, phase, half_mod)
    };

    let ox = find_origin('X', wb[0], best_px);
    let oy = find_origin('Y', wb[1], best_py);
    let origin = [ox, oy];
    let span_modules = [
        ((wb[2] - wb[0]).max(0.0) / best_mod * 100.0).round() / 100.0,
        ((wb[3] - wb[1]).max(0.0) / best_mod * 100.0).round() / 100.0,
    ];

    // Snap walls and detect off-grid walls
    let mut off_grid_walls = Vec::new();
    for o in &obs {
        let pos = if best_basis == "centerline" { o.center } else { o.outer };
        let orig = if o.axis == 'X' { ox } else { oy };
        let r_h = step_residual(pos, orig, half_mod);
        let r_q = step_residual(pos, orig, qtr_mod);
        let on_mod = r_h.min(r_q) <= 15.0;
        let coord = ((pos - orig) / best_mod * 1000.0).round() / 1000.0;
        snaps[o.idx] = WallSnap {
            axis: Some(o.axis),
            grid_coord: Some(coord),
            on_module: on_mod,
        };
        if !on_mod {
            off_grid_walls.push(o.idx);
        }
    }

    // Build axes_x and axes_y (explicit first; synthesize virtual axes if < 2 explicit on an axis)
    let build_axes = |axis: char, phase: f64, span_min: f64, span_max: f64| -> (Vec<GridAxis>, Vec<f64>) {
        let mut axes: Vec<GridAxis> = explicit
            .iter()
            .filter(|g| g.axis == axis)
            .enumerate()
            .map(|(k, g)| {
                let (label, source) = match &g.label {
                    Some(lbl) => (lbl.clone(), "explicit"),
                    None => (format!("_{}{}", axis, k + 1), "grid-line"),
                };
                GridAxis {
                    axis,
                    pos: g.pos,
                    label,
                    source,
                    a: g.a,
                    b: g.b,
                    prim: Some(g.prim),
                }
            })
            .collect();

        if axes.len() < 2 && !obs.is_empty() {
            let mut positions: Vec<f64> = obs
                .iter()
                .filter(|o| o.axis == axis && (o.t1 - o.t0) >= half_mod * 0.9)
                .map(|o| {
                    let p = if best_basis == "centerline" { o.center } else { o.outer };
                    let r_h = step_residual(p, phase, half_mod);
                    if r_h <= 15.0 {
                        nearest_phase(p, phase, half_mod)
                    } else {
                        p
                    }
                })
                .collect();
            positions.sort_by(|a, b| a.total_cmp(b));
            let mut uniq: Vec<f64> = Vec::new();
            for p in positions {
                if uniq.last().is_none_or(|&prev| (p - prev).abs() > 30.0)
                    && !axes.iter().any(|g| (g.pos - p).abs() < 30.0)
                {
                    uniq.push(p);
                }
            }
            for (k, p) in uniq.into_iter().enumerate() {
                let (a, b) = if axis == 'X' {
                    ([p, span_min - 600.0], [p, span_max + 600.0])
                } else {
                    ([span_min - 600.0, p], [span_max + 600.0, p])
                };
                axes.push(GridAxis {
                    axis,
                    pos: p,
                    label: format!("{}{}", axis, axes.len() + k + 1),
                    source: "inferred",
                    a,
                    b,
                    prim: None,
                });
            }
            axes.sort_by(|a, b| a.pos.total_cmp(&b.pos));
            // Re-number inferred-only sequences cleanly X1..Xn
            if axes.iter().all(|g| g.source == "inferred") {
                for (k, g) in axes.iter_mut().enumerate() {
                    g.label = format!("{}{}", axis, k + 1);
                }
            }
        }
        axes.sort_by(|a, b| a.pos.total_cmp(&b.pos));
        let pitches: Vec<f64> = axes
            .windows(2)
            .map(|w| ((w[1].pos - w[0].pos).abs() * 10.0).round() / 10.0)
            .filter(|d| *d > 10.0)
            .collect();
        (axes, pitches)
    };

    let (axes_x, pitches_x) = build_axes('X', ox, wb[1], wb[3]);
    let (axes_y, pitches_y) = build_axes('Y', oy, wb[0], wb[2]);

    let module_grid = ModuleGrid {
        kind: best_kind,
        module_mm: best_mod,
        half_module_mm: half_mod,
        alignment_basis: best_basis,
        origin,
        span_modules,
        confidence,
        pitches_x,
        pitches_y,
        axes_x,
        axes_y,
        off_grid_walls,
    };

    (explicit, module_grid, snaps)
}
